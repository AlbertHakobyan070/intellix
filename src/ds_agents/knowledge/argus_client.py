"""The ARGUS link: the client, relay mode and the importer (docs/contracts/M6.md §7, M6-D18 to D22, D29, D35; 19.5, 19.9).

M6-5 part 1. ``argus.research`` (L2, reach ``cloud``) is one durable tool call whose thunk is safe to re-issue:

- Policy first: under ``redacted`` (and ``local_only``, which ``check_call`` already refuses by reach) the call fails
  ``argus_refused_policy`` before any request and reserves nothing (M6-D29). The topic passes ``query_guard``.
- Mode (§7.1): ``knowledge.argus.mode`` ``off`` is ``argus_off``. ``ARGUS_LINK_TOKEN`` unset, or a 401 to the Bearer, selects
  ``relay`` when ``ARGUS_REPORTS_ROOT`` is set and ``argus_off`` otherwise (M6-D22). Both variables are read by name at call
  time; the token goes only into the ``Authorization`` header and is never logged, journaled or put in a body.
- Ledger (M6-D35): ``on_issue`` reserves ``argus_runs: 1`` and ``argus_usd: reserve_usd`` before the first request. A finished
  or failed ARGUS run commits ``argus_runs: 1`` and ``argus_usd`` from the run's ``exa_usd`` (the whole reservation when it is
  null); a call that started no run, a relay answer and a transient one release. A ``done`` call commits zeros when an earlier
  ok call of the DS run already reached ``done`` for that ARGUS run (the journal's bodies): one ARGUS run is charged once.
  ``exa_usd`` is read only as a JSON number the ledger accepts (finite, not negative); anything else in the run record is a
  malformed record, in ``evidence.json`` ``argus_evidence_schema``.
- Start (§7.2, 19.9): ``POST /api/runs`` with the topic, ``length``/``depth`` from ``knowledge.argus.by_tier`` (a T2 depth never
  above ``standard``), ``recency`` when given, ``notify_chat: false``, ``external_ref`` (M6-D18: no attempt in it, so every
  attempt of the step attaches to one ARGUS run), ``auto_approve_plan`` (true only when the revision's plan gate was decided by
  ``owner:<id>``, M6-D19) and ``auto_send_report: true``; never ``origin`` and no engines field. Outcomes ``started`` and
  ``existing`` both give the run id. ``409 busy`` retries every 30 s up to ``wait_busy_s`` with ``knowledge.argus_progress
  {stage: "queued", eta_s}`` (the median wall time of the install's ok ``argus.research`` calls, null when none), then
  ``argus_busy_timeout``. A connect error or connect timeout on start is ``argus_down`` and opens the breaker for 60 s with one
  ``service.degraded {service: "argus", reason: "argus_down"}``; while open no request is sent; the first success after it
  appends ``service.recovered``. Any other transport error on start (a read timeout: ARGUS may have started the run) is
  ``transient``, so the next attempt attaches through ``external_ref`` (a reading of §7.4's "timeout on start", for the
  lead). A run id that is not ``[A-Za-z0-9_-]{1,64}`` is ``argus_failed`` (started) before it enters a path.
- Follow (M6-D17): ``GET /api/runs/{id}`` every 3 s is the record; ``events?after=`` is best effort and only moves the cursor,
  which resets with ``stage: "events_reset"`` when ``last_seq`` falls below it. ``knowledge.argus_progress`` is appended live
  (its own transaction) when the stage or status changes. A transport error or a 5xx while following ends the attempt
  ``transient`` (an ok body with ``status: "transient"``; ``after`` raises ``ToolAttemptEnd``), so the next attempt attaches.
  Every status but ``done``, ``error`` and ``cancelled`` waits up to the step's wall budget, then cancels the ARGUS run:
  ``argus_quota`` when ``paused`` (ARGUS's quota pause), else ``argus_failed``. ``error`` or ``cancelled`` is ``argus_failed``;
  a run record that does not parse cancels the run and is ``argus_failed``. A cancelled follow posts ``POST .../cancel`` only
  for a DS cancel (the attempt row reads ``cancelled``, or the read fails); a worker stop leaves the run for the reissue to
  attach (M6-D18). A run resting at its plan gate without owner approval is cancelled and fails ``argus_failed`` until part 2
  relays it as an ``argus_plan`` gate; with ``auto_approve_plan`` it is followed on (ARGUS approves it itself, M6-D19).
- Result: ``GET .../evidence`` and ``GET .../report?format=html`` are stored in the CAS; the evidence is imported (§7.6) into a
  bundle stored as canonical JSON; ``knowledge.evidence_added`` is appended with the call.

``import_evidence`` is pure (§7.6, M6-D21): one ``argus_finding`` item per verified note claim (``quote_verified`` a JSON
``true``, a quote that is not blank) whose source a kept, unflagged finding cites, in ``(source_id, claim index)`` order; a
source whose url or canonical url fails ``HTTP_URL`` (or whose host is not under its registrable domain) is dropped with
``source_url_refused``; ``not argus_judged`` caps every item at 0.5
(``argus_unjudged``). ``relay_import`` (§7.8) finds the one ``evidence.json`` at most two directory levels under
``ARGUS_REPORTS_ROOT`` whose ``run.run_id`` is the id, never resolving outside the root.

Readings of this package (reported to the lead): the bundle needs a context the frozen signatures do not carry, so
``import_evidence`` and ``relay_import`` take ``context: ImportContext`` and the tool takes one additive argument ``kind``
(``literature``, the default, or ``current_fact``: the two kinds whose routes reach ARGUS, §2.2), which credibility's freshness
needs. The import bundle's ``routes_tried`` holds one ``argus`` decision ``classified_by: "declared"``; the knowledge program
(M6-1) builds the sub-question's final bundle. ``data`` adds ``tool``, ``evidence_sha256`` and ``source_urls`` (the field
§6.6's ``fetch_permitted`` can read) to §4's keys. ARGUS's quota status is ``paused`` (library.py), the contract's
``paused_quota``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

import httpx
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from ds_agents.budget.reservation import quantity
from ds_agents.events.append import append_event
from ds_agents.knowledge import evidence, light_web, require_pool
from ds_agents.knowledge.credibility import assess
from ds_agents.knowledge.query_guard import query_guard
from ds_agents.knowledge.router import RouteDecision
from ds_agents.plan.canonical import digest, jcs, nfc
from ds_agents.plan.ir import Json, NonNegFloat
from ds_agents.redact import scrub_text
from ds_agents.tools import registry as tool_registry
from ds_agents.tools.builtin import ToolError

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

    from ds_agents.knowledge.noetrix import NoetrixGate

TOOLS: tuple[str, ...] = ("argus.research",)

POLL_S = 3.0
BUSY_RETRY_S = 30.0
BREAKER_OPEN_S = 60.0
HTTP_TIMEOUT_S = 30.0
TOKEN_ENV, URL_ENV, ROOT_ENV = "ARGUS_LINK_TOKEN", "ARGUS_API_URL", "ARGUS_REPORTS_ROOT"
DEFAULT_URL = "http://host.docker.internal:8787"
DEPTHS = ("quick", "standard", "deep", "exhaustive")                # ARGUS graph/run_config.py Depth, in order
RELAY_PATTERNS = ("*/evidence.json", "*/*/evidence.json")           # at most two directory levels under the root
_T2_DEPTH = "standard"                                              # M6-D35
_RUN_ID = r"[A-Za-z0-9_-]{1,64}"                                    # ARGUS ids are uuid4().hex[:8] (library.py); it enters paths

logger = logging.getLogger("ds_agents.knowledge.argus")


class ArgusCallError(ToolError):
    """A named failure of ``argus.research``. ``code``: argus_off | argus_down | argus_busy_timeout | argus_quota |
    argus_failed | argus_refused_policy (WarningCodes, §7.7's fallback names), argus_evidence_schema, argus_relay_ambiguous.
    ``started``: an ARGUS run exists for the call (it is charged); ``exa_usd`` its spend when known; ``events`` the breaker's."""

    def __init__(self, code: str, detail: str, *, started: bool = False, exa_usd: float | None = None,
                 events: tuple = ()) -> None:
        super().__init__(scrub_text(f"{code}: {detail}"))
        self.code, self.started, self.exa_usd, self.events = code, started, exa_usd, events


# --- pure: the ref, the judged rule, the import ------------------------------------------------------------------------------


def external_ref(run_id: str, step_key: str, args: Mapping[str, Json]) -> str:
    """M6-D18: ``sha256(jcs([run_id, step_key, "argus.research", args]))``; no attempt, no call sequence."""
    return digest([run_id, step_key, "argus.research", dict(args)])


def argus_judged(panel: Mapping[str, Json], n_findings: int) -> bool:
    g = (panel.get("judge_verdicts") or {}).get("grounding")
    return g in ("pass", "revise") and n_findings > 0 and int(panel.get("judged") or 0) == int(panel.get("total") or 0) > 0


class _Read(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


def _spend(x: float) -> float:
    quantity(x)                       # what pg_ledger's commit accepts: finite, not negative, under 1e20 (ValueError otherwise)
    return x


ExaUsd = Annotated[float, Field(strict=True), AfterValidator(_spend)] | None     # a JSON number; never a bool or a string
RunId = Annotated[str, StringConstraints(pattern=f"^{_RUN_ID}$")]


class _Source(_Read):
    id: int
    url: str
    canonical_url: str = ""
    registrable_domain: str = ""
    title: str = ""
    published: str = ""
    credibility_score: Annotated[float, Field(ge=0, le=1)] | None = None


class _Claim(_Read):
    text: str = ""
    quote: str = ""
    quote_verified: Any = None        # compared ``is True``: only a JSON true counts (a lax bool reads "true", 1 or "yes")


class _Note(_Read):
    source_id: int
    claims: list[_Claim]


class _Finding(_Read):
    id: str
    source_ids: list[int]
    status: Literal["kept", "cut", "unlocated"]


class _Run(_Read):
    run_id: RunId


class _Engines(_Read):
    exa_usd: ExaUsd = None


class _Doc(_Read):                  # the parts of ARGUS's ``Evidence`` (schema 1, graph/evidence_export.py) the import reads
    schema_: Literal[1] = Field(alias="schema")
    run: _Run
    engines: _Engines
    degraded: bool
    degradations: list = []
    sources: list[_Source]
    notes: list[_Note]
    findings: list[_Finding]
    panel: dict


@dataclass(frozen=True)
class ImportContext:
    run_id: str
    step_id: str
    sub_question: str                                     # the bundle's sub-question id (NAME)
    topic: str                                            # the bundle's sub_question text
    kind: Literal["literature", "current_fact"] = "literature"


@dataclass(frozen=True)
class Imported:
    bundle: evidence.EvidenceBundle
    dropped: dict[str, int]          # the event's counts: source_url_refused, findings_without_quote, items_truncated,
                                     # argus_degraded


def _url_ok(s: _Source) -> bool:
    return all(u == "" or re.fullmatch(evidence.HTTP_URL, u) is not None for u in (s.url, s.canonical_url)) and bool(s.url)


def _host(url: str) -> str | None:
    try:
        return light_web.domain(url)
    except ValueError:
        return None


def imported(doc: Any, *, retrieved_at: str, context: ImportContext, relay: bool = False) -> Imported:
    """§7.6 with the event's counts. ``relay``: the bundle carries ``argus_relay_mode`` and no cost (the owner ran it)."""
    try:
        d = _Doc.model_validate(doc)
    except ValidationError as error:
        raise ArgusCallError("argus_evidence_schema",
                             f"evidence.json is not ARGUS schema 1 ({error.error_count()} problems)") from error
    flagged = {str(x) for x in d.panel.get("flagged_finding_ids") or ()}
    kept = [f for f in d.findings if f.status == "kept" and f.id not in flagged]
    sources = {s.id: s for s in d.sources}
    refused = {s.id for s in d.sources if not _url_ok(s)}
    judged = argus_judged(d.panel, len(d.findings))
    verified = {n.source_id for n in d.notes if any(c.quote_verified is True and c.quote.strip() for c in n.claims)}
    dropped: dict[str, int] = {}
    if without := sum(1 for f in kept if not any(sid in verified for sid in f.source_ids)):
        dropped["findings_without_quote"] = without
    candidates: list[dict] = []
    for note in sorted(d.notes, key=lambda n: n.source_id):
        src = sources.get(note.source_id)
        citing = [f for f in kept if note.source_id in f.source_ids]
        claims = [c for c in note.claims if c.quote_verified is True and c.quote.strip()]
        if src is None or not citing or not claims:
            continue
        domains = {sources[s].registrable_domain for f in citing for s in f.source_ids
                   if s in sources and s not in refused and sources[s].registrable_domain}
        facts = {"source_kind": "argus_finding", "provenance": "web", "registrable_domain": src.registrable_domain or None,
                 "host": _host(src.url), "published": src.published or None, "retrieved_at": retrieved_at,
                 "argus_score": src.credibility_score, "argus_domains": len(domains), "argus_judged": judged}
        try:
            if note.source_id in refused:
                raise ValueError("url")
            a = assess(facts, context.kind)              # a host outside its registrable domain fails closed (L1)
        except ValueError:                               # pydantic's ValidationError is a ValueError
            dropped["source_url_refused"] = dropped.get("source_url_refused", 0) + 1
            continue
        locator = {"argus_run_id": d.run.run_id, "finding_ids": sorted(f.id for f in citing), "source_id": src.id,
                   "url": src.url, "canonical_url": src.canonical_url or None, "title": src.title[:evidence.TITLE_MAX] or None,
                   "published": src.published or None}
        for c in claims:
            candidates.append({"source_kind": "argus_finding", "locator": locator, "provenance": "web",
                               "quote": c.quote[:evidence.QUOTE_MAX], "quote_verified": True, "authority": a.authority,
                               "credibility": a.credibility, "retrieved_at": retrieved_at,
                               "content_sha256": digest([c.text, c.quote]), "flags": a.flags})
    warnings: set[str] = set()
    if len(candidates) > evidence.MAX_ITEMS:
        dropped["items_truncated"] = len(candidates) - evidence.MAX_ITEMS
        warnings.add("items_truncated")
    items = tuple(evidence.EvidenceItem.model_validate({"id": f"ar{n:03d}", **c})
                  for n, c in enumerate(candidates[:evidence.MAX_ITEMS], start=1))
    if "source_url_refused" in dropped:
        warnings.add("source_url_refused")
    if not judged:
        warnings.add("argus_unjudged")
    if d.degraded:
        warnings.add("argus_degraded")
        dropped["argus_degraded"] = len(d.degradations)
    if relay:
        warnings.add("argus_relay_mode")
    coverage = "partial" if any(evidence.citable(i) for i in items) else "gap"
    if coverage == "partial":
        warnings.add("coverage_unjudged")                # the knowledge program judges coverage (§2.3 step 5), not the import
    exa = d.engines.exa_usd
    cost: dict[str, float] = {} if relay else {"argus_runs": 1.0, **({"argus_usd": float(exa)} if exa is not None else {})}
    decision = RouteDecision(sub_question=context.sub_question, kind=context.kind, route="argus", reason="argus.research",
                             classified_by="declared", attempt_index=0)
    bundle = evidence.EvidenceBundle(
        id=evidence.bundle_id(context.run_id, context.step_id, context.sub_question), run_id=context.run_id,
        step_id=context.step_id, sub_question=context.topic, kind=context.kind, route="argus",
        route_reason=f"ARGUS run {d.run.run_id}"[:200], routes_tried=(decision,), coverage=coverage,
        confidence=evidence.confidence(coverage, items, ()), items=items, conflicts=(), warnings=tuple(sorted(warnings)),
        cost=cost)
    return Imported(bundle, dict(sorted(dropped.items())))


def import_evidence(doc: Any, *, retrieved_at: str, context: ImportContext) -> evidence.EvidenceBundle:
    return imported(doc, retrieved_at=retrieved_at, context=context).bundle


def relay_import(argus_run_id: str, *, retrieved_at: str, context: ImportContext,
                 root: str | Path | None = None) -> evidence.EvidenceBundle | None:
    """§7.8: the bundle of the one ``evidence.json`` at most two levels under the root whose ``run.run_id`` is the id; None
    when there is none. The id is only compared, never put in a path. An unset root is ``argus_off``."""
    raw = root if root is not None else os.environ.get(ROOT_ENV, "")
    if not raw:
        raise ArgusCallError("argus_off", f"{ROOT_ENV} is unset: relay mode is off")
    base = Path(raw).resolve(strict=True)
    hits: list[Any] = []
    for pattern in RELAY_PATTERNS:
        for path in base.glob(pattern):
            real = path.resolve()
            if not real.is_relative_to(base) or not real.is_file():
                continue
            try:
                doc = json.loads(real.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue                                 # another run's unreadable file: it cannot be the one asked for
            if isinstance(doc, dict) and isinstance(doc.get("run"), dict) and doc["run"].get("run_id") == argus_run_id:
                hits.append(doc)
    if len(hits) > 1:
        raise ArgusCallError("argus_relay_ambiguous", f"{len(hits)} evidence.json files under the root name that run id")
    return imported(hits[0], retrieved_at=retrieved_at, context=context, relay=True).bundle if hits else None


# --- settings and the database reads ---------------------------------------------------------------------------------------


class _Knobs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    length: Literal["tldr", "short", "medium", "long", "lecture"]
    depth: Literal["quick", "standard", "deep", "exhaustive"]


class ArgusSettings(BaseModel):                  # core.settings knowledge.argus (§12.2)
    model_config = ConfigDict(extra="forbid")
    mode: Literal["auto", "off"]
    by_tier: dict[str, _Knobs]
    wait_busy_s: NonNegFloat
    reserve_usd: NonNegFloat


async def argus_settings(pool: AsyncConnectionPool | None) -> ArgusSettings:
    async with require_pool(pool).connection() as conn:
        row = await (await conn.execute("SELECT value FROM core.settings WHERE key = 'knowledge.argus'")).fetchone()
    if row is None:
        raise LookupError("knowledge.argus is not seeded (0060)")
    return ArgusSettings.model_validate(row[0])


async def owner_approved_plan(pool: AsyncConnectionPool | None, run_id: str, revision: int) -> bool:
    """M6-D19: the revision's plan gate was approved by ``owner:<id>`` (not ``auto:*``, not ``timeout``)."""
    async with require_pool(pool).connection() as conn:
        row = await (await conn.execute(
            "SELECT decided_by FROM core.gates WHERE run_id = %s AND revision = %s AND kind = 'plan' AND status = 'approved' "
            "ORDER BY decided_at DESC LIMIT 1", (run_id, revision))).fetchone()
    return row is not None and isinstance(row[0], str) and row[0].startswith("owner:")


async def median_wall_s(pool: AsyncConnectionPool | None) -> float | None:
    """§7.4's ``eta_s``. ponytail: every ok ``argus.research`` call counts, relay and transient answers included; filter by the
    body's status when the card's estimate is visibly off."""
    async with require_pool(pool).connection() as conn:
        row = await (await conn.execute(
            "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM finished_at - started_at)) "
            "FROM core.journal WHERE name = 'argus.research' AND status = 'ok'")).fetchone()
    return None if row is None or row[0] is None else float(row[0])


async def attempt_cancelled(pool: AsyncConnectionPool | None, substrate_ref: str) -> bool:
    """A DS cancel ends the attempt ``cancelled`` in the database before its task is cancelled (the substrate's
    ``cancel_step``); a stopping worker cancels the task and leaves the row live. A missing row reads as cancelled."""
    async with require_pool(pool).connection() as conn:
        row = await (await conn.execute("SELECT status FROM core.step_attempts WHERE substrate_ref = %s",
                                        (substrate_ref,))).fetchone()
    return row is None or row[0] == "cancelled"


async def charged_before(pool: AsyncConnectionPool | None, blobs: Any, run_id: str, call_key: str, argus_run_id: str) -> bool:
    """An earlier ok ``argus.research`` call of this DS run reached ``done`` for the same ARGUS run (M6-D18: the step's attempts
    and its identical calls attach to one run), so that call charged it. ponytail: reads each such body from the CAS; a run
    holds a handful."""
    async with require_pool(pool).connection() as conn:
        rows = await (await conn.execute(
            "SELECT response_sha256 FROM core.journal WHERE run_id = %s AND name = 'argus.research' AND status = 'ok' "
            "AND call_key <> %s", (run_id, call_key))).fetchall()
    for (sha,) in rows:
        data = json.loads(await blobs.get_bytes(sha)).get("data")
        if isinstance(data, dict) and data.get("status") == "done" and data.get("argus_run_id") == argus_run_id:
            return True
    return False


def start_body(*, topic: str, recency: str | None, knobs: _Knobs, tier: str, ref: str, auto_approve_plan: bool) -> dict:
    depth = knobs.depth
    if tier == "T2" and DEPTHS.index(depth) > DEPTHS.index(_T2_DEPTH):
        depth = _T2_DEPTH
    return {"topic": topic, "length": knobs.length, "depth": depth, **({"recency": recency} if recency is not None else {}),
            "notify_chat": False, "external_ref": ref, "auto_approve_plan": auto_approve_plan, "auto_send_report": True}


# --- the link (one per process: the breaker) ---------------------------------------------------------------------------------


@dataclass
class Outcome:
    mode: Literal["service", "relay"]
    status: Literal["done", "relay", "transient"]
    argus_run_id: str | None = None
    evidence: bytes | None = None
    report: bytes | None = None
    exa_usd: float | None = None
    date: str | None = None
    detail: str = ""
    events: tuple = ()


Emit = Callable[[dict], Awaitable[None]]


def _progress(run_id: str | None, stage: str | None, status: str | None, seq: int, *, eta_s: float | None = None,
              exa_usd: float | None = None) -> dict:
    return {"argus_run_id": run_id, "stage": stage, "status": status, "seq": seq, "eta_s": eta_s, "exa_usd": exa_usd}


def _code(response: httpx.Response) -> str:
    try:
        return str(response.json()["error"]["code"])
    except (ValueError, KeyError, TypeError):
        return f"http_{response.status_code}"


class _RunRecord(_Read):              # GET /api/runs/{id}'s ``run``: the parts the follow reads
    status: str
    stage: str | None = None
    awaiting: str | None = None
    exa_usd: ExaUsd = None


class _RunAnswer(_Read):
    run: _RunRecord


class _Seq(_Read):
    seq: int


class _Events(_Read):                 # GET .../events?after=
    events: list[_Seq] = []
    last_seq: int = 0


class ArgusLink:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep, monotonic: Callable[[], float] = time.monotonic,
                 env: Mapping[str, str] | None = None) -> None:
        self.transport, self.sleep, self.monotonic = transport, sleep, monotonic
        self.env = env if env is not None else os.environ
        self.open_until: float | None = None

    async def research(self, *, body: dict, wait_busy_s: float, wall_s: float, emit: Emit,
                       eta: Callable[[], Awaitable[float | None]],
                       cancelled: Callable[[], Awaitable[bool]] | None = None) -> Outcome:
        """``cancelled`` tells a DS cancel (true: the ARGUS run is cancelled) from a worker stop (false: it is left for the
        reissue to attach, M6-D18) when the follow is cancelled; without it every cancel is a DS cancel."""
        token = self.env.get(TOKEN_ENV, "")
        if not token:
            return await self._relay_or_off(emit, f"{TOKEN_ENV} is unset")
        events: list = []
        if self.open_until is not None and self.monotonic() < self.open_until:
            raise ArgusCallError("argus_down", "breaker open")
        client = httpx.AsyncClient(base_url=self.env.get(URL_ENV) or DEFAULT_URL, headers={"Authorization": f"Bearer {token}"},
                                   timeout=HTTP_TIMEOUT_S, trust_env=False, transport=self.transport)
        async with client:
            run_id = await self._start(client, body, wait_busy_s, emit, eta, events)
            if run_id is None:
                return await self._relay_or_off(emit, "ARGUS answered 401 to the service token", events)
            if isinstance(run_id, Outcome):
                run_id.events = tuple(events)
                return run_id
            try:
                outcome = await self._follow(client, run_id, wall_s, emit, body.get("auto_approve_plan") is True)
            except ArgusCallError as error:
                error.events = (*events, *error.events)
                raise
            except asyncio.CancelledError:
                await asyncio.shield(self._stop(client, run_id, cancelled))
                raise
        outcome.events = tuple(events)
        return outcome

    async def _relay_or_off(self, emit: Emit, why: str, events: list | tuple = ()) -> Outcome:
        if not self.env.get(ROOT_ENV, ""):
            raise ArgusCallError("argus_off", f"{why} and {ROOT_ENV} is unset", events=tuple(events))
        logger.info("argus: relay mode (%s)", why)
        await emit(_progress(None, "relay", "relay", 0))
        return Outcome("relay", "relay", detail=why, events=tuple(events))

    async def _start(self, client: httpx.AsyncClient, body: dict, wait_busy_s: float, emit: Emit,
                     eta: Callable[[], Awaitable[float | None]], events: list) -> str | Outcome | None:
        began = self.monotonic()
        while True:
            try:
                r = await client.post("/api/runs", json=body)
            except (httpx.ConnectError, httpx.ConnectTimeout) as error:          # nothing reached ARGUS
                if self.open_until is None:
                    events.append(("service.degraded", {"service": "argus", "reason": "argus_down"}, "warn"))
                self.open_until = self.monotonic() + BREAKER_OPEN_S
                raise ArgusCallError("argus_down", type(error).__name__, events=tuple(events)) from error
            except httpx.TransportError as error:       # sent, the answer lost: ARGUS may hold the run, the next attempt attaches
                return Outcome("service", "transient", detail=f"start: {type(error).__name__}")
            if self.open_until is not None:
                self.open_until = None
                events.append(("service.recovered", {"service": "argus", "reason": "argus_down"}, "info"))
            if r.status_code == 401:
                logger.info("argus: start refused 401 (%s)", _code(r))
                return None
            if r.status_code == 409 and _code(r) == "busy":
                if self.monotonic() - began >= wait_busy_s:
                    raise ArgusCallError("argus_busy_timeout", f"ARGUS stayed busy for {wait_busy_s:g} s", events=tuple(events))
                await emit(_progress(None, "queued", "busy", 0, eta_s=await eta()))
                await self.sleep(BUSY_RETRY_S)
                continue
            try:
                data = r.json()
            except ValueError:
                data = None
            if r.status_code == 200 and isinstance(data, dict) and data.get("outcome") in ("started", "existing"):
                run_id = data.get("run_id")
                if isinstance(run_id, str) and re.fullmatch(_RUN_ID, run_id):
                    return run_id
                raise ArgusCallError("argus_failed", "start answered a malformed run id", started=True, events=tuple(events))
            raise ArgusCallError("argus_failed", f"start answered {r.status_code} {_code(r)}", events=tuple(events))

    async def _cancel(self, client: httpx.AsyncClient, run_id: str) -> None:
        try:
            await client.post(f"/api/runs/{run_id}/cancel")
        except httpx.TransportError as error:
            logger.warning("argus: cancel of run %s failed: %s", run_id, type(error).__name__)

    async def _stop(self, client: httpx.AsyncClient, run_id: str, cancelled: Callable[[], Awaitable[bool]] | None) -> None:
        """The follow was cancelled. A failed read of the attempt cancels too: an ARGUS run nobody follows spends unbilled."""
        try:
            ds_cancel = cancelled is None or await cancelled()
        except Exception as error:
            logger.warning("argus: the attempt read failed (%s); cancelling run %s", type(error).__name__, run_id)
            ds_cancel = True
        if ds_cancel:
            await self._cancel(client, run_id)
        else:
            logger.info("argus: the worker stops; run %s is left for the reissue to attach", run_id)

    async def _follow(self, client: httpx.AsyncClient, run_id: str, wall_s: float, emit: Emit, auto_approve: bool) -> Outcome:
        began, cursor, last = self.monotonic(), 0, None
        while True:
            try:
                r = await client.get(f"/api/runs/{run_id}")
            except httpx.TransportError as error:
                return Outcome("service", "transient", run_id, detail=f"GET run: {type(error).__name__}")
            if r.status_code >= 500:
                return Outcome("service", "transient", run_id, detail=f"GET run answered {r.status_code}")
            if r.status_code != 200:
                raise ArgusCallError("argus_failed", f"GET run answered {r.status_code} {_code(r)}", started=True)
            try:
                run = _RunAnswer.model_validate_json(r.content).run
            except ValidationError as error:
                await self._cancel(client, run_id)
                raise ArgusCallError("argus_failed", f"GET run answered a malformed run record ({error.error_count()} problems)",
                                     started=True) from error
            status, stage, exa = run.status, run.stage, run.exa_usd
            cursor = await self._events(client, run_id, cursor, emit, exa)
            if (stage, status) != last:
                last = (stage, status)
                await emit(_progress(run_id, stage, status, cursor, exa_usd=exa))
            if status == "done":
                return await self._result(client, run_id, exa)
            if status in ("error", "cancelled"):
                raise ArgusCallError("argus_failed", f"the ARGUS run ended {status}", started=True, exa_usd=exa)
            if run.awaiting == "plan" and not auto_approve:          # an owner-approved run waits for ARGUS's own approval
                await self._cancel(client, run_id)
                raise ArgusCallError("argus_failed", "the ARGUS run waits at its plan gate; the argus_plan gate is M6-5 part 2",
                                     started=True, exa_usd=exa)
            if self.monotonic() - began >= wall_s:
                await self._cancel(client, run_id)
                if status == "paused":
                    raise ArgusCallError("argus_quota", "ARGUS stayed paused on quota for the step's wall budget", started=True,
                                         exa_usd=exa)
                raise ArgusCallError("argus_failed", f"the ARGUS run was still {status} at the step's wall budget", started=True,
                                     exa_usd=exa)
            await self.sleep(POLL_S)

    async def _events(self, client: httpx.AsyncClient, run_id: str, cursor: int, emit: Emit, exa: float | None) -> int:
        """M6-D17: best effort; a failed read leaves the cursor, the run record decides."""
        try:
            r = await client.get(f"/api/runs/{run_id}/events", params={"after": cursor})
            if r.status_code != 200:
                return cursor
            body = _Events.model_validate_json(r.content)
        except (httpx.TransportError, ValidationError):
            return cursor
        if body.last_seq < cursor:
            await emit(_progress(run_id, "events_reset", None, body.last_seq, exa_usd=exa))
            return 0
        return max([cursor, *(e.seq for e in body.events)])

    async def _result(self, client: httpx.AsyncClient, run_id: str, exa: float | None) -> Outcome:
        try:
            ev = await client.get(f"/api/runs/{run_id}/evidence")
            rep = await client.get(f"/api/runs/{run_id}/report", params={"format": "html"})
        except httpx.TransportError as error:
            return Outcome("service", "transient", run_id, detail=f"result: {type(error).__name__}")
        for name, r in (("evidence", ev), ("report", rep)):
            if r.status_code != 200:
                raise ArgusCallError("argus_failed", f"GET {name} answered {r.status_code} {_code(r)}", started=True,
                                     exa_usd=exa)
        return Outcome("service", "done", run_id, evidence=ev.content, report=rep.content, exa_usd=exa,
                       date=ev.headers.get("date"))


def _retrieved_at(date: str | None) -> str:
    if date:
        try:
            return parsedate_to_datetime(date).isoformat()
        except (TypeError, ValueError):
            pass                                        # an unparseable Date is no Date: the thunk's clock (§2.3)
    return datetime.now(UTC).isoformat()


# --- the tool --------------------------------------------------------------------------------------------------------------


class ResearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")        # no length, depth, overrides or engines field (M6-D35)
    topic: Annotated[str, StringConstraints(min_length=1, max_length=evidence.TITLE_MAX)]
    recency: Literal["d", "w", "m", "y", "any"] | None = None
    kind: Literal["literature", "current_fact"] = "literature"      # additive (module docstring): credibility's freshness


class _Hooks:
    def __init__(self, call: tool_registry.ToolCall, pool: AsyncConnectionPool | None) -> None:
        self.call, self.pool = call, pool
        self.settings: ArgusSettings | None = None
        self.reserved: dict[str, float] = {}
        self.started, self.exa_usd = False, None
        self.first = True                                 # no earlier call of the DS run charged this ARGUS run
        self.events: tuple = ()
        self.added: dict | None = None

    async def on_issue(self, conn: Any, spec: Any, issue: int) -> None:
        if self.call.ctx.run.data_policy != "cloud_ok":
            return
        self.settings = await argus_settings(self.pool)
        if self.settings.mode == "off":
            return
        self.reserved = {"argus_runs": 1, "argus_usd": self.settings.reserve_usd}
        await self.call.ctx.ledger.reserve(conn, run_id=spec.run_id, step_id=spec.step_id, call_key=spec.call_key, issue=issue,
                                           estimate=self.reserved)

    async def on_reissue(self, conn: Any, spec: Any, prior_issue: int, uncommitted: bool) -> None:
        """Nothing: the runtime's ``tool_calls`` hooks, chained first, release every open reservation of the prior issue."""

    async def _settle(self, conn: Any, spec: Any, issue: int, charged: bool) -> None:
        """Commit a started run's spend. An uncharged call needs no release here: the runtime's ``tool_calls`` hooks run first
        and their commit or release closes every open reservation of the issue (budget/pg_ledger.py ``commit``), ours too."""
        if charged:
            usd = self.exa_usd if self.exa_usd is not None else self.reserved.get("argus_usd", 0.0)
            actual = {"argus_runs": 1, "argus_usd": usd} if self.first else {"argus_runs": 0, "argus_usd": 0.0}
            await self.call.ctx.ledger.commit(conn, run_id=spec.run_id, step_id=spec.step_id, call_key=spec.call_key,
                                              issue=issue, actual=actual)
        added = (("knowledge.evidence_added", self.added, "info"),) if self.added is not None else ()
        for kind, data, level in (*self.events, *added):
            await append_event(conn, spec.run_id, kind, actor="system", data=data, step_id=spec.step_id,
                               attempt=spec.attempt, call_seq=spec.call_seq, level=level)

    async def on_commit(self, conn: Any, spec: Any, issue: int, result: Json) -> None:
        data = result.get("data") if isinstance(result, dict) else None
        await self._settle(conn, spec, issue, isinstance(data, dict) and data.get("status") == "done")

    async def on_error(self, conn: Any, spec: Any, issue: int, exc: Exception) -> None:
        await self._settle(conn, spec, issue, self.started)


def _after(body: Json) -> None:
    data = body.get("data") if isinstance(body, dict) else None
    if isinstance(data, dict) and data.get("status") == "transient":
        raise tool_registry.ToolAttemptEnd("transient", f"argus_follow_lost: {data.get('detail') or 'the follow was cut'}")


def _text(bundle: evidence.EvidenceBundle) -> str:
    blocks = [f"[A{n}] {i.locator.get('title') or i.locator['url']} ({i.locator['url']})\n{i.quote}"
              for n, i in enumerate(bundle.items, start=1)]
    return "\n\n".join(blocks) or "ARGUS returned no citable quote"


_default_link: ArgusLink | None = None


def register(*, gate: NoetrixGate | None = None, pool: AsyncConnectionPool | None = None, link: ArgusLink | None = None) -> None:
    """Registers ``argus.research`` when missing (§4). ``link`` is for tests; by default one process-wide link."""
    if tool_registry.implementation("argus.research") is not None:
        return

    async def run(call: tool_registry.ToolCall) -> tool_registry.ToolOutput:
        global _default_link
        ctx, args = call.ctx, call.args
        hooks: _Hooks = call.hooks  # type: ignore[assignment]
        policy = ctx.run.data_policy
        if policy != "cloud_ok":
            raise ArgusCallError("argus_refused_policy", f"ARGUS is not used under data_policy {policy} (M6-D29)")
        verdict = query_guard(args.topic, data_policy=policy, flagged=())
        if not isinstance(verdict, str):
            raise ToolError(f"query_blocked: {verdict.message}")
        settings = hooks.settings or await argus_settings(pool)
        if settings.mode == "off":
            raise ArgusCallError("argus_off", "knowledge.argus.mode is off")
        knobs = settings.by_tier.get(ctx.run.tier)
        if knobs is None:
            raise ArgusCallError("argus_off", f"knowledge.argus.by_tier has no {ctx.run.tier}")
        ref = external_ref(ctx.run.run_id, ctx.step_key, args.model_dump(mode="json"))
        body = start_body(topic=args.topic, recency=args.recency, knobs=knobs, tier=ctx.run.tier, ref=ref,
                          auto_approve_plan=await owner_approved_plan(pool, ctx.run.run_id, ctx.plan.revision))

        async def emit(data: dict) -> None:
            async with require_pool(pool).connection() as conn:
                await append_event(conn, ctx.run.run_id, "knowledge.argus_progress", actor="system", data=data,
                                   step_id=ctx.step.id, attempt=ctx.attempt, call_seq=call.call_seq)

        lk = link
        if lk is None:
            lk = _default_link = _default_link or ArgusLink()
        try:
            out = await lk.research(body=body, wait_busy_s=settings.wait_busy_s, wall_s=float(ctx.step.budget.wall_s),
                                    emit=emit, eta=lambda: median_wall_s(pool),
                                    cancelled=lambda: attempt_cancelled(pool, ctx.substrate_ref))
        except ArgusCallError as error:
            hooks.started, hooks.exa_usd, hooks.events = error.started, error.exa_usd, error.events
            logger.info("argus: %s", error.code)
            raise
        hooks.events = out.events
        common = {"tool": "argus.research", "mode": out.mode, "argus_run_id": out.argus_run_id, "status": out.status,
                  "bundle_sha256": None, "report_sha256": None, "evidence_sha256": None, "exa_usd": out.exa_usd,
                  "degraded": False, "retrieved_at": None, "source_urls": []}
        if out.status == "relay":
            text = ("ARGUS relay mode: the owner runs the topic in ARGUS and gives the run id; its evidence.json is then "
                    "imported from the reports folder")
            return tool_registry.ToolOutput(text=text, data={**common, "warnings": ["argus_relay_mode"], "detail": out.detail})
        if out.status == "transient":
            return tool_registry.ToolOutput(text=f"argus_follow_lost: {out.detail}",
                                            data={**common, "warnings": [], "detail": out.detail})
        hooks.started, hooks.exa_usd = True, out.exa_usd
        hooks.first = not await charged_before(pool, ctx.blobs, ctx.run.run_id, call.call_key, str(out.argus_run_id))
        at = _retrieved_at(out.date)
        try:
            doc = json.loads(out.evidence)
        except ValueError as error:
            raise ArgusCallError("argus_evidence_schema", "evidence.json is not JSON", started=True,
                                 exa_usd=out.exa_usd) from error
        context = ImportContext(run_id=ctx.run.run_id, step_id=ctx.step.id, sub_question=f"argus_{ref[:16]}", topic=args.topic,
                                kind=args.kind)
        imp = imported(doc, retrieved_at=at, context=context)              # hooks.started is set: a failure here is charged
        b = imp.bundle
        hooks.exa_usd = b.cost.get("argus_usd", out.exa_usd)              # evidence.json's exa_usd, validated by the import
        sha = await ctx.blobs.put_bytes(jcs(nfc(b.model_dump(mode="json"))))
        data = {**common, "bundle_sha256": sha, "report_sha256": await ctx.blobs.put_bytes(out.report),
                "evidence_sha256": await ctx.blobs.put_bytes(out.evidence), "exa_usd": hooks.exa_usd,
                "degraded": bool(doc.get("degraded")), "warnings": list(b.warnings), "retrieved_at": at,
                "source_urls": sorted({str(i.locator["url"]) for i in b.items})}
        hooks.added = {"bundle_id": b.id, "bundle_sha256": sha, "sub_question": context.sub_question, "route": "argus",
                       "coverage": b.coverage, "confidence": b.confidence, "items": len(b.items),
                       "citable": sum(1 for i in b.items if evidence.citable(i)), "warnings": list(b.warnings),
                       "dropped": imp.dropped}
        return tool_registry.ToolOutput(text=_text(b), data=data)

    tool_registry.register(tool_registry.ToolImpl("argus.research", ResearchArgs, run, hooks=lambda call: _Hooks(call, pool),
                                                  after=_after))
