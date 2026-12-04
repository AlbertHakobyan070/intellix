"""The Noetrix wrapper (docs/contracts/M6.md section 5; M6-3): ``NoetrixGate`` and the ``noetrix.*`` tools.

One ``NoetrixGate`` per orchestrator process holds the state every Noetrix call shares: one ``asyncio.Semaphore(4)`` (a permit
covers a whole ladder, a probe and a classification probe; role grounding takes one too), one breaker per provider, and a per-run
LRU cache plus the run's one-time ``/schema`` and ``/health`` probe. The gate keeps no client: every call builds one through
``NoetrixClient.from_provider(prov, data_policy=..., purpose="retrieval", timeout_s=...)``, so the data policy is checked on
EVERY call, before the cache (M6-D12). Only client calls run in a worker thread; all state is mutated on the event loop.

Readings fixed here (the blockers of the M6-3 brief): the provider spec comes from the live engines config
(``engines.registry.provider``; the snapshot has no providers); the tools raise ``NoetrixCallError`` whose message is
``"<code>: <detail>"`` so the loop's error text starts with the code; the result ``data`` holds the frozen keys of section 4 plus
the additive ``tool``, ``vault`` and ``warnings``; ``search`` takes ``profile`` ``fast`` or none, ``evidence_pack`` no profile,
and nothing ever calls ``/query`` or passes ``min_score`` (M6-D11).

Responses (5.4): a timeout is ``noetrix_timeout`` (not counted); a connection error is ``noetrix_unavailable`` (counted); a
503 is probed with ``GET /health``: "loading" is ``noetrix_loading`` (not counted), anything else ``noetrix_unavailable``
(counted); 409 is ``noetrix_conflict``; a 400 naming the host or origin is ``noetrix_host_refused``; anything else (a 200
with ``error``, another status, a non-JSON body) is ``noetrix_error``. Never retried, never cached. Three counted failures open
the
breaker for 60 s with
one ``service.degraded``; after that one ``GET /health`` probe runs and ``ok`` closes it with one ``service.recovered``. Events
travel on the ``GateReply`` (or the raised error) and the tool's ledger hooks append them, so they are journaled with the call.

Ledger (5.1): ``noetrix_queries`` counts each ``/search`` and ``/evidence_pack`` request actually sent; a cache hit,
``/chunks``, ``/health`` and ``/schema`` count 0. A chunk id is only read when an earlier ``noetrix.search`` or
``noetrix.evidence_pack`` result of the same attempt returned it, and only when it matches ``CHUNK_ID`` with no ``..`` (M6-D50).
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ds_agents.engines import grounding, registry
from ds_agents.engines.noetrix_client import Evidence, NoetrixClient, NoetrixError
from ds_agents.engines.schema import ProviderSpec
from ds_agents.events.append import append_event
from ds_agents.knowledge import evidence, require_pool
from ds_agents.knowledge.query_guard import query_guard
from ds_agents.knowledge.router import NoetrixPreset
from ds_agents.plan.canonical import digest
from ds_agents.plan.ir import DataPolicy, Json
from ds_agents.redact import scrub_text
from ds_agents.tools import registry as tool_registry
from ds_agents.tools.builtin import ToolError

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

TOOLS: tuple[str, ...] = ("noetrix.search", "noetrix.evidence_pack", "noetrix.chunk")

SEMAPHORE = 4
BREAKER_FAILURES = 3
BREAKER_OPEN_S = 60.0
TIMEOUT_S = {"search": 60.0, "evidence_pack": 60.0, "chunk": 15.0, "probe": 5.0}
NOETRIX_CACHE_ENTRIES = 512
CACHE_RUNS = 32          # ponytail: no run-end hook exists, so the least recently used run's cache is dropped; drop at run end
                         # when W0k-b's orchestrator has a hook
NOETRIX_CALLS_PER_QUESTION = 6                      # M6-1's knowledge.ask budget per sub-question
CHUNK_ID = r"^[A-Za-z0-9_.:-]{1,128}$"
_RESERVE = {"noetrix.search": 3, "noetrix.evidence_pack": 1, "noetrix.chunk": 0}


class NoetrixCallError(ToolError):
    """A named failure of a Noetrix call. ``code``: noetrix_unavailable | noetrix_loading | noetrix_timeout |
    noetrix_host_refused | noetrix_refused_policy (WarningCodes), noetrix_conflict, noetrix_error, bad_args. ``sent`` and
    ``events`` are
    set by the gate: the requests already sent and the breaker events the call produced."""

    def __init__(self, code: str, detail: str, *, sent: int = 0, events: tuple = ()) -> None:
        super().__init__(scrub_text(f"{code}: {detail}"))
        self.code, self.sent, self.events = code, sent, events


@dataclass(frozen=True)
class GateReply:
    data: dict
    sent: int                                       # the /search and /evidence_pack requests actually sent
    events: tuple[tuple[str, dict, str], ...]       # (kind, data, level): service.degraded | service.recovered


class _Wire(httpx.BaseTransport):
    """Counts the data requests of one gate call and keeps the last response's Date header (retrieved_at, section 2.3)."""

    def __init__(self, inner: httpx.BaseTransport) -> None:
        self.inner, self.count, self.date = inner, 0, None

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.path in ("/search", "/evidence_pack"):
            self.count += 1
        response = self.inner.handle_request(request)
        self.date = response.headers.get("date")
        return response

    def close(self) -> None:
        self.inner.close()


@dataclass
class _Breaker:
    failures: int = 0
    open_until: float | None = None
    probing: bool = False


@dataclass
class _Run:
    cache: OrderedDict = field(default_factory=OrderedDict)
    probe: tuple[bool, str | None] | None = None   # (has_profiles, the other vault's name)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class _Call:
    provider: str
    prov: ProviderSpec
    data_policy: DataPolicy
    events: list = field(default_factory=list)


def _event(kind: str, reason: str) -> tuple[str, dict, str]:
    return (kind, {"service": "noetrix", "reason": reason}, "warn" if kind == "service.degraded" else "info")


def _hit(e: Evidence) -> dict:
    return {"id": e.id, "origin_id": e.origin_id, "label": e.label, "source_file": e.source_file, "pages": e.pages,
            "heading": e.heading, "provenance": e.provenance, "lookup_available": e.lookup_available, "score": e.score,
            "text": e.text}


def _items(found: list[Evidence]) -> tuple[list[dict], int]:
    return [_hit(e) for e in found if e.is_evidence], sum(1 for e in found if not e.is_evidence)


async def _held(fn: Callable[..., Any], *args: Any, **kw: Any) -> Any:
    """Run ``fn`` in a worker thread; on cancellation wait for the thread to end so the semaphore permit is held while the
    request is still in flight (5.1: at most four requests ever in flight)."""
    fut = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kw))
    try:
        return await asyncio.shield(fut)
    except asyncio.CancelledError:
        await asyncio.wait({fut})
        raise


class NoetrixGate:
    def __init__(self, *, transport: httpx.BaseTransport | None = None,
                 providers: Callable[[str], ProviderSpec] = registry.provider,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self.transport, self.providers, self.monotonic = transport, providers, monotonic
        self.sem = asyncio.Semaphore(SEMAPHORE)
        self.breakers: dict[str, _Breaker] = {}
        self.runs: OrderedDict[str, _Run] = OrderedDict()

    # --- public API (M6-1's knowledge.ask calls the same methods) ---------------------------------------------------------

    async def search(self, *, run_id: str, provider: str, vault: str, data_policy: DataPolicy, q: str,
                     preset: str | None = None, scope_words: str = "", profile: str | None = None, top_k: int = 6) -> GateReply:
        knobs = {k: v for k, v in {"scope_words": scope_words, "top_k": top_k}.items() if v not in (None, "")}

        def do(client: NoetrixClient, has_profiles: bool) -> Any:
            extra = {"profile": profile} if profile and has_profiles else {}
            return client.ladder_search(q, preset=preset, scope_words=scope_words, top_k=top_k, **extra)

        def shape(res: Any, has_profiles: bool, at: str) -> dict:
            items, dropped = _items(res.evidence)
            return {"tool": "noetrix.search", "vault": vault, "rung": res.rung, "cache": "miss", "retrieved_at": at,
                    "items": items, "dropped_generated": dropped, "warnings": _warn(has_profiles)}
        return await self._call("search", run_id, provider, vault, data_policy, digest(["search", q, preset, profile, knobs]),
                                do, shape)

    async def evidence_pack(self, *, run_id: str, provider: str, vault: str, data_policy: DataPolicy, q: str,
                            sub_questions: list[str], top_k: int = 6) -> GateReply:
        def do(client: NoetrixClient, has_profiles: bool) -> Any:
            return client.evidence_pack(q, sub_questions, top_k=top_k)

        def shape(res: Any, has_profiles: bool, at: str) -> dict:
            items, dropped = _items(res.evidence)
            return {"tool": "noetrix.evidence_pack", "vault": vault, "cache": "miss", "retrieved_at": at, "items": items,
                    "coverage": res.coverage, "gaps": res.gaps, "generated_only": res.generated_only,
                    "dropped_generated": dropped, "warnings": _warn(has_profiles)}
        return await self._call("evidence_pack", run_id, provider, vault, data_policy,
                                digest(["evidence_pack", q, None, None, {"sub_questions": sub_questions, "top_k": top_k}]),
                                do, shape)

    async def chunk(self, *, run_id: str, provider: str, vault: str, data_policy: DataPolicy, chunk_id: str) -> GateReply:
        if re.fullmatch(CHUNK_ID, chunk_id) is None or ".." in chunk_id:
            raise NoetrixCallError("bad_args", f"{chunk_id[:40]!r} is not a chunk id")

        def do(client: NoetrixClient, has_profiles: bool) -> Any:
            return client.chunk(chunk_id)

        def shape(res: Any, has_profiles: bool, at: str) -> dict:
            if not isinstance(res, dict) or not isinstance(res.get("text"), str):
                raise NoetrixCallError("noetrix_error", "noetrix /chunks: the response holds no text")
            # Noetrix 0.34 nests these under "metadata" (and sends no provenance); older replies had them at top level.
            meta = res.get("metadata") if isinstance(res.get("metadata"), dict) else {}
            pages = res.get("pages")
            if pages is None and isinstance(meta.get("page_start"), int):
                pages = sorted({meta["page_start"], meta.get("page_end", meta["page_start"])})
            return {"tool": "noetrix.chunk", "vault": vault, "id": chunk_id, "text": res["text"],
                    "source_file": res.get("source_file", meta.get("source_file")), "pages": pages,
                    "heading": res.get("heading", meta.get("heading")),
                    "provenance": res.get("provenance", meta.get("provenance")),
                    "lookup_available": bool(res.get("lookup_available", True)),
                    "content_sha256": hashlib.sha256(res["text"].encode("utf-8")).hexdigest(), "retrieved_at": at,
                    "warnings": _warn(has_profiles)}
        return await self._call("chunk", run_id, provider, vault, data_policy, digest(["chunks", chunk_id]), do, shape)

    async def ground(self, *, spec: Any, query: str, data_policy: DataPolicy) -> Json:
        """Role grounding (5.7): the engines' grounding exactly as before, inside the semaphore and behind the breaker. Its own
        failures are not counted: it is behind the breaker, not part of it."""
        b = self.breakers.get(spec.provider)
        if b is not None and b.open_until is not None and self.monotonic() < b.open_until:
            if getattr(spec, "required", False):
                raise grounding.GroundingUnavailable("grounding required but Noetrix failed: noetrix_unavailable: breaker open")
            return {"status": "unavailable", "text": "", "info": {"provider": spec.provider, "status": "unavailable",
                                                                  "error": "noetrix_unavailable: breaker open"}}
        async with self.sem:
            msgs, info = await _held(grounding.ground, [{"role": "user", "content": query}], spec,
                                     data_policy=data_policy, query=query)
        block = next((m["content"] for m in msgs if m["role"] == "system"), "")
        return {"status": info.get("status"), "text": block, "info": {k: v for k, v in info.items() if k != "labels"}}

    # --- one call ----------------------------------------------------------------------------------------------------------

    def _wire(self) -> httpx.BaseTransport:
        return self.transport or httpx.HTTPTransport()

    def _client(self, prov: ProviderSpec, data_policy: DataPolicy, timeout_s: float,
                transport: httpx.BaseTransport) -> NoetrixClient:
        try:
            return NoetrixClient.from_provider(prov, data_policy=data_policy, purpose="retrieval", timeout_s=timeout_s,
                                               transport=transport)
        except NoetrixError as error:                    # kind "config": the data policy refuses this provider
            raise NoetrixCallError("noetrix_refused_policy", str(error)) from error
        except registry.EngineConfigError as error:      # e.g. the token's env var is unset
            raise NoetrixCallError("noetrix_unavailable", f"provider {prov.name} is not usable: {error}") from error

    def _run(self, run_id: str) -> _Run:
        run = self.runs.get(run_id)
        if run is None:
            run = self.runs[run_id] = _Run()
            while len(self.runs) > CACHE_RUNS:
                self.runs.popitem(last=False)
        self.runs.move_to_end(run_id)
        return run

    async def _call(self, endpoint: str, run_id: str, provider: str, vault: str, data_policy: DataPolicy, key: str,
                    do: Callable[[NoetrixClient, bool], Any], shape: Callable[[Any, bool, str], dict]) -> GateReply:
        wire = _Wire(self._wire())
        events: list = []
        try:
            try:
                prov = self.providers(provider)
            except registry.EngineConfigError as error:
                raise NoetrixCallError("noetrix_unavailable", f"provider {provider!r} is not configured") from error
            client = self._client(prov, data_policy, TIMEOUT_S[endpoint], wire)         # (1) policy, before the cache
            c = _Call(provider, prov, data_policy, events)
            await self._admit(c)                                                         # (2) breaker
            run = self._run(run_id)
            if key in run.cache:                                                         # (3) cache
                run.cache.move_to_end(key)
                data = copy.deepcopy(run.cache[key])
                if "cache" in data:
                    data["cache"] = "hit"
                return GateReply(data, 0, tuple(events))
            async with self.sem:                                                         # (4) one permit for the sequence
                has_profiles = await self._probe(c, run, vault)
                raw = await self._io(c, do, client, has_profiles)
                self._breaker(provider).failures = 0
                data = shape(raw, has_profiles, self._retrieved_at(wire))
            run.cache[key] = copy.deepcopy(data)
            while len(run.cache) > NOETRIX_CACHE_ENTRIES:
                run.cache.popitem(last=False)
            return GateReply(data, wire.count, tuple(events))
        except NoetrixCallError as error:
            error.sent, error.events = wire.count, tuple(events)
            raise

    @staticmethod
    def _retrieved_at(wire: _Wire) -> str:
        if wire.date:
            try:
                return parsedate_to_datetime(wire.date).isoformat()
            except (TypeError, ValueError):
                pass                                    # an unparseable Date is no Date: the thunk's clock (section 2.3)
        return datetime.now(UTC).isoformat()

    def _breaker(self, provider: str) -> _Breaker:
        return self.breakers.setdefault(provider, _Breaker())

    async def _health_state(self, c: _Call) -> str:
        """ok | loading | failed, by one ``GET /health`` (5 s)."""
        client = self._client(c.prov, c.data_policy, TIMEOUT_S["probe"], self._wire())
        try:
            body = await asyncio.to_thread(client.health)
        except NoetrixError as error:
            return "loading" if "loading" in str(error).casefold() else "failed"
        if isinstance(body, dict) and body.get("status") == "ok":
            return "ok"
        return "loading" if "loading" in json.dumps(body, default=str).casefold() else "failed"

    async def _admit(self, c: _Call) -> None:
        b = self._breaker(c.provider)
        if b.open_until is None:
            return
        if self.monotonic() < b.open_until or b.probing:
            raise NoetrixCallError("noetrix_unavailable", "breaker open")
        b.probing = True                                # half-open: one probe, the other calls fail fast
        try:
            async with self.sem:
                state = await self._health_state(c)
        finally:
            b.probing = False
        if state == "ok":
            b.open_until, b.failures = None, 0
            c.events.append(_event("service.recovered", "noetrix_unavailable"))
            return
        b.open_until = self.monotonic() + BREAKER_OPEN_S
        raise NoetrixCallError("noetrix_unavailable", f"breaker open (health probe: {state})")

    async def _probe(self, c: _Call, run: _Run, vault: str) -> bool:
        """The run's one ``/schema`` and ``/health`` read (5.6, M6-D39); counts 0. Returns whether the server lists profiles."""
        async with run.lock:
            if run.probe is None:
                client = self._client(c.prov, c.data_policy, TIMEOUT_S["probe"], self._wire())
                schema = await self._io(c, client._call, "GET", "/schema")
                health = await self._io(c, client.health)
                names = [b[k] for b in (schema, health) if isinstance(b, dict) for k in ("vault", "collection")
                         if isinstance(b.get(k), str)]
                wrong = next((n for n in names if n != vault), None)
                run.probe = (isinstance(schema, dict) and "profiles" in schema, wrong)
                if wrong is not None:
                    c.events.append(_event("service.degraded", "wrong_vault"))
        has_profiles, wrong = run.probe
        if wrong is not None:
            raise NoetrixCallError("noetrix_unavailable", f"wrong_vault: server names {wrong}, settings say {vault}")
        return has_profiles

    async def _io(self, c: _Call, fn: Callable[..., Any], *args: Any) -> Any:
        try:
            return await _held(fn, *args)
        except NoetrixError as error:
            raise await self._classify(c, error) from error
        except (AttributeError, TypeError) as error:                       # a 200 whose body is not a JSON object
            raise NoetrixCallError("noetrix_error", f"unusable response: {type(error).__name__}") from error

    async def _classify(self, c: _Call, error: NoetrixError) -> NoetrixCallError:
        text = str(error)
        counts = False
        if error.kind == "timeout":
            code = "noetrix_timeout"
        elif error.kind == "connection":
            code, counts = "noetrix_unavailable", True
        elif error.kind == "status" and error.code == 503:
            if await self._health_state(c) == "loading":
                code = "noetrix_loading"
            else:
                code, counts = "noetrix_unavailable", True
        elif error.kind == "status" and error.code == 409:
            code = "noetrix_conflict"
        elif error.kind == "status" and error.code == 400 and ("host" in text.casefold() or "origin" in text.casefold()):
            code, text = "noetrix_host_refused", f"{text} (add the host to security.allowed_hosts; ADR-0004)"
        else:
            code = "noetrix_error"
        if counts:
            b = self._breaker(c.provider)
            b.failures += 1
            if b.failures >= BREAKER_FAILURES and b.open_until is None:
                b.open_until = self.monotonic() + BREAKER_OPEN_S
                c.events.append(_event("service.degraded", "noetrix_unavailable"))
        return NoetrixCallError(code, text)


def _warn(has_profiles: bool) -> list[str]:
    return [] if has_profiles else ["noetrix_pre_033"]


async def noetrix_settings(pool: AsyncConnectionPool | None) -> tuple[str, str]:
    """``(provider, vault)`` of ``core.settings`` ``knowledge.noetrix`` (M6-D13)."""
    pool = require_pool(pool)
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT value FROM core.settings WHERE key = 'knowledge.noetrix'")).fetchone()
    if row is None:
        raise LookupError("knowledge.noetrix is not seeded (0060)")
    return row[0]["provider"], row[0]["vault"]


def hit_quote(text: str) -> str | None:
    """A search hit's text as an item quote. Noetrix cuts it at ``include_text`` chars and ends it with an ellipsis, often
    inside a word; the word part before that ellipsis goes, since the quote check matches whole tokens (L-168)."""
    return re.sub(r"\w+…$", "…", text)[:evidence.QUOTE_MAX] or None


def chunk_verified(hit: Mapping[str, Any], quote: str | None, chunk: Mapping[str, Any] | None) -> bool:
    """5.5: a quote is verified only when the item can be looked up, the chunk was read, it is authored or source, and the
    quote is found in the chunk's own text. Short-circuits in that order."""
    # The chunk read carries no provenance on Noetrix 0.34; the hit (same id, same server, this attempt) does.
    provenance = chunk["provenance"] if chunk is not None and chunk["provenance"] is not None else hit.get("provenance")
    return (hit["lookup_available"] is True and chunk is not None and provenance in ("authored", "source")
            and evidence.quote_verified(quote, evidence.QuoteIndex(chunk["text"])) is True)


# --- the tools -------------------------------------------------------------------------------------------------------------

_Q = Annotated[str, StringConstraints(min_length=1, max_length=400)]


class SearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    q: _Q
    preset: NoetrixPreset | None = None
    scope_words: Annotated[str, StringConstraints(max_length=120)] = ""
    profile: Literal["fast"] | None = None            # never strict, never balanced (M6-D11)
    top_k: Annotated[int, Field(ge=1, le=10)] = 6


class PackArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")         # no profile: grounding never runs `fast`
    q: _Q
    sub_questions: Annotated[list[_Q], Field(min_length=2, max_length=4)]
    top_k: Annotated[int, Field(ge=1, le=10)] = 6


class ChunkArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Annotated[str, Field(pattern=CHUNK_ID)]

    @field_validator("id")
    @classmethod
    def _no_dot_dot(cls, value: str) -> str:
        if ".." in value:
            raise ValueError("a chunk id has no '..'")
        return value


class _Hooks:
    """``noetrix_queries``: reserve at issue, commit what was sent (also when the call failed after a request went out)."""

    def __init__(self, call: tool_registry.ToolCall, reserve: int) -> None:
        self.call, self.reserve = call, reserve
        self.sent = 0
        self.events: tuple = ()

    async def on_issue(self, conn: Any, spec: Any, issue: int) -> None:
        if self.reserve > 0:
            await self.call.ctx.ledger.reserve(conn, run_id=spec.run_id, step_id=spec.step_id, call_key=spec.call_key,
                                               issue=issue, estimate={"noetrix_queries": self.reserve})

    async def on_reissue(self, conn: Any, spec: Any, prior_issue: int, uncommitted: bool) -> None:
        if uncommitted and self.reserve > 0:
            await self.call.ctx.ledger.release(conn, call_key=spec.call_key, issue=prior_issue)

    async def _settle(self, conn: Any, spec: Any, issue: int) -> None:
        if self.sent > 0:
            await self.call.ctx.ledger.commit(conn, run_id=spec.run_id, step_id=spec.step_id, call_key=spec.call_key,
                                              issue=issue, actual={"noetrix_queries": self.sent})
        for kind, data, level in self.events:
            await append_event(conn, spec.run_id, kind, actor="system", data=data, step_id=spec.step_id,
                               attempt=spec.attempt, call_seq=spec.call_seq, level=level)

    async def on_commit(self, conn: Any, spec: Any, issue: int, result: Json) -> None:
        await self._settle(conn, spec, issue)

    async def on_error(self, conn: Any, spec: Any, issue: int, exc: Exception) -> None:
        await self._settle(conn, spec, issue)


_default_gate: NoetrixGate | None = None


def _returned_ids(call: tool_registry.ToolCall) -> set[str]:
    ids: set[str] = set()
    for body in call.results.values():
        data = body.get("data") if isinstance(body, dict) else None
        if isinstance(data, dict) and data.get("tool") in ("noetrix.search", "noetrix.evidence_pack"):
            ids.update(i["id"] for i in data.get("items") or () if isinstance(i, dict) and "id" in i)
    return ids


def _guard(call: tool_registry.ToolCall, flagged: frozenset[str], *texts: str) -> None:
    for text in texts:
        verdict = query_guard(text, data_policy=call.ctx.run.data_policy, flagged=flagged)
        if not isinstance(verdict, str):
            raise ToolError(f"query_blocked: {verdict.message}")


def register(*, gate: NoetrixGate | None = None, pool: AsyncConnectionPool | None = None) -> None:
    """Registers the three ``noetrix.*`` tools that are missing (section 4)."""
    global _default_gate

    def make(name: str) -> tool_registry.ToolImpl:
        args_model = {"noetrix.search": SearchArgs, "noetrix.evidence_pack": PackArgs, "noetrix.chunk": ChunkArgs}[name]

        async def run(call: tool_registry.ToolCall) -> tool_registry.ToolOutput:
            global _default_gate
            g = gate
            if g is None:
                g = _default_gate = _default_gate or NoetrixGate()
            provider, vault = await noetrix_settings(pool)
            args = call.args
            flagged: frozenset[str] = frozenset()
            if call.ctx.run.data_policy == "redacted":
                from ds_agents.engine.runtime import _flag_sets
                columns, labels, cause = await _flag_sets(call.ctx)
                if cause is not None:
                    raise ToolError(f"query_blocked: the data profile is not readable ({cause}), so redaction cannot be checked")
                flagged = frozenset(columns | labels)
            if name == "noetrix.chunk":
                if args.id not in _returned_ids(call):
                    raise ToolError(f"bad_args: tool noetrix.chunk: id {args.id!r} came from no noetrix.search or "
                                    "noetrix.evidence_pack result of this attempt")
            elif name == "noetrix.search":
                _guard(call, flagged, args.q, *([args.scope_words] if args.scope_words else []))
            else:
                _guard(call, flagged, args.q, *args.sub_questions)
            common = {"run_id": call.ctx.run.run_id, "provider": provider, "vault": vault,
                      "data_policy": call.ctx.run.data_policy}
            try:
                if name == "noetrix.search":
                    reply = await g.search(**common, q=args.q, preset=args.preset, scope_words=args.scope_words,
                                           profile=args.profile, top_k=args.top_k)
                elif name == "noetrix.evidence_pack":
                    reply = await g.evidence_pack(**common, q=args.q, sub_questions=args.sub_questions, top_k=args.top_k)
                else:
                    reply = await g.chunk(**common, chunk_id=args.id)
            except NoetrixCallError as error:
                call.hooks.sent, call.hooks.events = error.sent, error.events           # type: ignore[union-attr]
                raise
            call.hooks.sent, call.hooks.events = reply.sent, reply.events               # type: ignore[union-attr]
            if name == "noetrix.chunk":
                text = reply.data["text"]
            else:
                text = grounding.render([Evidence.from_json(h) for h in reply.data["items"]]) or "no results"
            return tool_registry.ToolOutput(text=text, data=reply.data)

        reserve = _RESERVE[name]
        return tool_registry.ToolImpl(name, args_model, run, hooks=lambda call: _Hooks(call, reserve))

    for name in TOOLS:
        if tool_registry.implementation(name) is None:
            tool_registry.register(make(name))
