"""The span exporter (docs/contracts/M8.md sections 5.2 to 5.4, 9.6; M8-D24 to M8-D27).

Contract:
- `build_spans` is pure: the events of one pass of one run, the opening rows they close and the step facts give the run, step,
  `llm.call` and `tool.call` spans of section 5.2, with the ids of `obs/ids.py` (the same ids `core.append_event` stored, so a
  restart re-exports at most the last batch with identical ids). Every attribute name is in `ATTRIBUTES` and every string value
  passes a pattern guard (a failing value becomes `other`): no prompt, message, error text, title, project id or raw row ever
  reaches a span. Every span carries `openinference.span.kind` (run CHAIN, step AGENT for an `agent_task` else CHAIN,
  `llm.call` LLM, `tool.call` TOOL); an `llm.call` also carries the GenAI names (the provider as `gen_ai.provider.name`) and
  OpenInference's model, lowercase provider (only when OpenInference has a value for it) and token counts; a tool span its
  `tool.name` (= `dsa.tool`). Verified names: semantic-conventions 0.66b2, OpenInference 0.1.42 (M8 21.10 item 3).
- `export_once` reads each run whose `last_seq` is above its cursor (`core.export_cursors`), builds the spans, drops them for a
  `local_only` run when the sink's endpoint is not local (M8-D26), hands the rest to `SpanSink.export` in a thread and moves the
  cursor only when the sink returns True. A False or an exception keeps the cursor, is counted and stops the pass. It never locks
  a `core.runs` or `core.events` row, so it never blocks `append_event`; database errors propagate to the loop.
- `serve_exporter` holds `pg_try_advisory_lock(hashtext('dsa:otel'))`, runs a pass every `OTEL_POLL_S` s (doubling to
  `OTEL_BACKOFF_MAX_S` while a pass fails) and ends only by cancellation. `run_exporter` is
  `await serve_exporter(pool, OtlpSink(url))` with `url` the stripped `DSA_OTEL_TRACES_URL` (R7-9.4).
- `COUNTERS` go to the orchestrator heartbeat through `obs/tasks.py`; `otel_failures_since_ok` feeds the
  `tracing_export_failing` banner."""
from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, Protocol
from urllib.parse import urlsplit

from psycopg.rows import tuple_row

from ds_agents.api.policy import strictest
from ds_agents.db.pool import connect
from ds_agents.obs import ids
from ds_agents.obs.sink import OtlpSink
from ds_agents.plan.ir import NAME, TOOL_NAME

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

log = logging.getLogger(__name__)

OTEL_POLL_S: float = 5
OTEL_BACKOFF_MAX_S = 300
LOCAL_HOSTS = frozenset({"phoenix", "localhost", "127.0.0.1", "::1"})
ATTRIBUTES = frozenset({
    "dsa.run_id", "dsa.tier", "dsa.status", "dsa.origin", "dsa.engines_profile", "dsa.data_policy", "dsa.revision",
    "dsa.step_id", "dsa.attempt", "dsa.step_kind", "dsa.agent", "dsa.resource", "dsa.failure", "dsa.degradation",
    "dsa.eta.p50_s", "dsa.eta.p80_s", "dsa.eta.basis", "dsa.work_s",
    "dsa.role", "dsa.profile", "dsa.call_key", "dsa.issue", "dsa.fallback_rank", "dsa.usd", "dsa.cache_read_tokens",
    "dsa.cache_write_tokens", "dsa.reasoning_tokens", "dsa.retry_reason",
    "dsa.tool", "dsa.level", "dsa.call_seq", "dsa.digested", "dsa.tool.unfinished",
    "dsa.data_offloaded",
    "error.type",
    "gen_ai.operation.name", "gen_ai.provider.name", "gen_ai.request.model", "gen_ai.response.model",
    "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "gen_ai.response.finish_reasons",
    "openinference.span.kind", "llm.model_name", "llm.provider", "llm.token_count.prompt", "llm.token_count.completion",
    "llm.token_count.total", "tool.name",
})
# OpenInferenceLLMProviderValues (openinference-semantic-conventions 0.1.42, trace/__init__.py:718-740), and the engines
# registry's provider names that map to one of them under another name
_OI_PROVIDERS = frozenset({"openai", "anthropic", "cohere", "mistralai", "google", "azure", "aws", "xai", "deepseek", "groq",
                           "fireworks", "moonshot", "cerebras", "perplexity", "together", "ollama", "meta", "zai", "minimax",
                           "oracle", "typesafe"})
_OI_PROVIDER_ALIASES = {"gemini": "google"}
_KIND = "openinference.span.kind"
COUNTERS: dict[str, int] = {"otel_export_failures": 0, "otel_failures_since_ok": 0, "otel_skipped_policy": 0,
                            "otel_pass_failures": 0}

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_GENERIC = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_REASON = re.compile(r"[a-z][a-z0-9_:.-]{0,63}")
_NAME = re.compile(NAME)
_TOOL = re.compile(TOOL_NAME)
_STEP_CLOSERS = {"step.completed": "completed", "step.failed": "failed", "step.cancelled": "cancelled",
                 "step.degraded": "degraded"}
_RUN_CLOSERS = {"run.completed": "completed", "run.failed": "failed", "run.cancelled": "cancelled"}
_Attr = str | int | float | bool | tuple[str, ...]


@dataclass(frozen=True)
class SpanRecord:
    name: Literal["run", "step", "llm.call", "tool.call"]
    trace_id: str
    span_id: str
    parent_id: str | None
    start_ns: int
    end_ns: int
    status: Literal["unset", "error"]
    attributes: dict[str, _Attr]


@dataclass(frozen=True)
class ExportReport:
    runs: int = 0
    events: int = 0
    exported: int = 0
    skipped_policy: int = 0
    failed: int = 0


class SpanSink(Protocol):
    endpoint: str

    def export(self, spans: Sequence[SpanRecord]) -> bool:
        """True when the endpoint accepted the whole batch."""
        ...


@dataclass(frozen=True)
class EventRow:
    seq: int
    ts: datetime
    kind: str
    step_id: str | None
    attempt: int | None
    call_seq: int | None
    data: Mapping[str, Any]


@dataclass(frozen=True)
class RunRow:
    id: str
    tier: str
    origin: str
    engines_profile: str
    data_policy: str                    # already effective: strictest of the run's and the project's
    revision: int | None
    created_at: datetime


@dataclass(frozen=True)
class StepFacts:
    step_kind: str | None = None
    agent: str | None = None
    p50_s: float | None = None
    p80_s: float | None = None
    basis: str | None = None
    work_s: float | None = None


def is_local_endpoint(url: str) -> bool:
    p = urlsplit(url)  # fail closed: urllib3 reads '\' and userinfo differently from urlsplit
    return "@" not in p.netloc and "\\" not in url and p.hostname in LOCAL_HOSTS


def _ns(ts: datetime) -> int:
    return (ts - _EPOCH) // timedelta(microseconds=1) * 1000


def _put(attrs: dict[str, _Attr], name: str, value: Any, guard: re.Pattern[str] | None = None) -> None:
    """Set `name` from `value`: None and "" are omitted, a string failing its guard becomes `other`, only str, int, float and
    bool are accepted (anything else is dropped, never stringified)."""
    if value is None or value == "":
        return
    if isinstance(value, str):
        attrs[name] = value if (guard or _GENERIC).fullmatch(value) else "other"
    elif isinstance(value, bool | int | float):
        attrs[name] = value


def _num(value: Any) -> int | float | None:
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _data(e: EventRow) -> Mapping[str, Any]:
    return e.data if isinstance(e.data, Mapping) else {}


def _offloaded(*rows: EventRow) -> bool:
    """True when a row's data was moved to the CAS (events/append.py: the `$blob` stub); R7-1."""
    return any(isinstance(e.data, Mapping) and "$blob" in e.data for e in rows)


def _tool(attrs: dict[str, _Attr]) -> dict[str, _Attr]:
    """A tool span's OpenInference kind, and its tool name = `dsa.tool`'s (already guarded) value."""
    attrs[_KIND] = "TOOL"
    if "dsa.tool" in attrs:
        attrs["tool.name"] = attrs["dsa.tool"]
    return attrs


def _llm(attrs: dict[str, _Attr], d: Mapping[str, Any]) -> None:
    """An `llm.call` span's GenAI and OpenInference attributes (R7-9.4; 21.10 item 3), every string guarded."""
    attrs[_KIND] = "LLM"
    attrs["gen_ai.operation.name"] = "chat"
    provider = d.get("provider")
    _put(attrs, "gen_ai.provider.name", provider)
    if isinstance(provider, str):
        oi = _OI_PROVIDER_ALIASES.get(provider.lower(), provider.lower())
        if oi in _OI_PROVIDERS:
            attrs["llm.provider"] = oi
    _put(attrs, "gen_ai.request.model", d.get("requested_model"))
    _put(attrs, "gen_ai.response.model", d.get("served_model"))
    _put(attrs, "llm.model_name", d.get("served_model"))
    prompt, completion = _num(d.get("prompt_tokens")), _num(d.get("completion_tokens"))
    for name, value in (("gen_ai.usage.input_tokens", prompt), ("llm.token_count.prompt", prompt),
                        ("gen_ai.usage.output_tokens", completion), ("llm.token_count.completion", completion)):
        _put(attrs, name, value)
    if prompt is not None and completion is not None:
        attrs["llm.token_count.total"] = prompt + completion
    finish = d.get("finish_reason")
    if isinstance(finish, str) and finish:
        attrs["gen_ai.response.finish_reasons"] = (finish if _GENERIC.fullmatch(finish) else "other",)


def build_spans(run: RunRow, batch: Sequence[EventRow], opened: Sequence[EventRow],
                facts: Mapping[tuple[str, int], StepFacts]) -> list[SpanRecord]:
    """The spans `batch` closes. A span id is exported once, by the first row in `seq` order that closes it (R7-4), so the
    result does not depend on how a run's events were cut into batches; `opened` supplies the earlier rows."""
    trace = ids.trace_id(run.id)
    rows = sorted({e.seq: e for e in (*opened, *batch)}.values(), key=lambda e: e.seq)
    started = {(e.step_id, e.attempt): e for e in rows if e.kind == "step.started"}
    calls = {(e.step_id, e.attempt, e.call_seq): e for e in rows if e.kind == "tool.call"}
    in_batch = {e.seq for e in batch}
    finished: set[tuple[str | None, int | None, int | None]] = set()
    done: set[str] = set()
    run_sid = ids.span_id(run.id, kind="run.completed", seq=0, step_id=None, attempt=None, call_seq=None)

    def step_sid(step_id: str, attempt: int) -> str:
        return ids.span_id(run.id, kind="step.started", seq=0, step_id=step_id, attempt=attempt, call_seq=None)

    def tool_sid(e: EventRow) -> str:
        return ids.span_id(run.id, kind="tool.call", seq=e.seq, step_id=e.step_id, attempt=e.attempt, call_seq=e.call_seq)

    def tool_attrs(source: Mapping[str, Any], e: EventRow) -> dict[str, _Attr]:
        attrs: dict[str, _Attr] = {}
        _put(attrs, "dsa.tool", source.get("tool"), _TOOL)
        _put(attrs, "dsa.level", source.get("level"))
        _put(attrs, "dsa.call_seq", _num(e.call_seq))
        return attrs

    out: list[SpanRecord] = []

    def emit(span: SpanRecord, seq: int) -> None:
        if span.span_id not in done:
            done.add(span.span_id)
            if seq in in_batch:
                out.append(span)

    for e in rows:
        d = _data(e)
        if e.kind == "llm.call":
            end = _ns(e.ts)
            latency = _num(d.get("latency_ms"))
            parent = step_sid(e.step_id, e.attempt) if e.step_id is not None and e.attempt is not None else run_sid
            attrs: dict[str, _Attr] = {}
            _put(attrs, "dsa.role", d.get("role"))
            _put(attrs, "dsa.tier", d.get("tier"))
            _put(attrs, "dsa.profile", d.get("profile"))
            _put(attrs, "dsa.call_key", d.get("call_key"))
            _put(attrs, "dsa.retry_reason", d.get("retry_reason"), _REASON)
            for name in ("issue", "fallback_rank", "usd", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens"):
                _put(attrs, f"dsa.{name}", _num(d.get(name)))
            _llm(attrs, d)
            failed = d.get("ok") is False
            if failed:
                attrs["error.type"] = "llm_error"
            if _offloaded(e):
                attrs["dsa.data_offloaded"] = True
            emit(SpanRecord("llm.call", trace, ids.span_id(run.id, kind=e.kind, seq=e.seq, step_id=e.step_id,
                            attempt=e.attempt, call_seq=e.call_seq), parent,
                            end - int(latency) * 1_000_000 if latency is not None else end, end,
                            "error" if failed else "unset", attrs), e.seq)
        elif e.kind == "tool.result":
            finished.add((e.step_id, e.attempt, e.call_seq))
            call = calls.get((e.step_id, e.attempt, e.call_seq))
            if call is None or e.step_id is None or e.attempt is None:
                continue
            attrs = tool_attrs(_data(call), e)
            _put(attrs, "dsa.tool", d.get("tool"), _TOOL)
            _put(attrs, "dsa.digested", _bool(d.get("digested")))
            status = d.get("status")
            _put(attrs, "dsa.status", status)
            failed = status == "error"
            if failed:
                attrs["error.type"] = "tool_error"
            if _offloaded(call, e):
                attrs["dsa.data_offloaded"] = True
            emit(SpanRecord("tool.call", trace, tool_sid(e), step_sid(e.step_id, e.attempt), _ns(call.ts), _ns(e.ts),
                            "error" if failed else "unset", _tool(attrs)), e.seq)
        elif e.kind == "tool.refused":
            if e.step_id is None or e.attempt is None or e.call_seq is None:
                continue
            finished.add((e.step_id, e.attempt, e.call_seq))
            attrs = tool_attrs(d, e)
            _put(attrs, "dsa.status", "refused")
            _put(attrs, "error.type", d.get("code"))
            if _offloaded(e):
                attrs["dsa.data_offloaded"] = True
            emit(SpanRecord("tool.call", trace, tool_sid(e), step_sid(e.step_id, e.attempt), _ns(e.ts), _ns(e.ts),
                            "error", _tool(attrs)), e.seq)
        elif e.kind in _STEP_CLOSERS:
            if e.step_id is None or e.attempt is None:
                continue
            opener = started.get((e.step_id, e.attempt))
            if opener is None:
                continue
            pending = (k for k in calls if k[:2] == (e.step_id, e.attempt) and k not in finished)
            for key in sorted(pending, key=lambda k: k[2] or 0):
                call = calls[key]
                attrs = tool_attrs(_data(call), call)
                attrs["dsa.tool.unfinished"] = True
                if _offloaded(call):
                    attrs["dsa.data_offloaded"] = True
                emit(SpanRecord("tool.call", trace, tool_sid(call), step_sid(e.step_id, e.attempt), _ns(call.ts),
                                _ns(e.ts), "unset", _tool(attrs)), e.seq)
            attrs = {}
            _put(attrs, "dsa.run_id", run.id)
            _put(attrs, "dsa.step_id", e.step_id)
            _put(attrs, "dsa.revision", _num(d.get("revision")))
            _put(attrs, "dsa.attempt", e.attempt)
            _put(attrs, "dsa.resource", d.get("resource"))
            _put(attrs, "dsa.status", _STEP_CLOSERS[e.kind])
            error = d.get("error")
            _put(attrs, "dsa.failure", error.get("failure") if isinstance(error, Mapping) else None)
            _put(attrs, "dsa.degradation", d.get("degradation"), _NAME)
            f = facts.get((e.step_id, e.attempt))
            if f is not None:
                _put(attrs, "dsa.step_kind", f.step_kind)
                _put(attrs, "dsa.agent", f.agent)
                _put(attrs, "dsa.eta.p50_s", f.p50_s)
                _put(attrs, "dsa.eta.p80_s", f.p80_s)
                _put(attrs, "dsa.eta.basis", f.basis)
                _put(attrs, "dsa.work_s", f.work_s)
            attrs[_KIND] = "AGENT" if f is not None and f.step_kind == "agent_task" else "CHAIN"
            if _offloaded(e):
                attrs["dsa.data_offloaded"] = True
            emit(SpanRecord("step", trace, step_sid(e.step_id, e.attempt), run_sid, _ns(opener.ts), _ns(e.ts),
                            "error" if e.kind == "step.failed" else "unset", attrs), e.seq)
        elif e.kind in _RUN_CLOSERS:
            attrs = {}
            _put(attrs, "dsa.run_id", run.id)
            _put(attrs, "dsa.tier", run.tier)
            _put(attrs, "dsa.status", _RUN_CLOSERS[e.kind])
            _put(attrs, "dsa.origin", run.origin)
            _put(attrs, "dsa.engines_profile", run.engines_profile)
            _put(attrs, "dsa.data_policy", run.data_policy)
            _put(attrs, "dsa.revision", run.revision)
            attrs[_KIND] = "CHAIN"
            emit(SpanRecord("run", trace, run_sid, None, _ns(run.created_at), _ns(e.ts),
                            "error" if e.kind == "run.failed" else "unset", attrs), e.seq)
    return out


# --- the pass -----------------------------------------------------------------------------------------------------------------

_RUNS = ("SELECT r.id, r.tier, r.origin, r.engines_profile, r.data_policy, p.data_policy, r.current_revision, r.created_at, "
         "coalesce(c.last_seq, 0) FROM core.runs r JOIN core.projects p ON p.id = r.project_id "
         "LEFT JOIN core.export_cursors c ON c.run_id = r.id WHERE r.last_seq > coalesce(c.last_seq, 0) "
         "ORDER BY r.updated_at, r.id")
_COLS = "seq, ts, kind, step_id, attempt, call_seq, data"
_EVENTS = f"SELECT {_COLS} FROM core.events WHERE run_id = %s AND seq > %s ORDER BY seq LIMIT %s"
_OPENED = (f"SELECT {_COLS} FROM core.events WHERE run_id = %s AND seq <= %s AND kind IN ('step.started', 'tool.call', "
           "'tool.result', 'tool.refused', 'step.completed', 'step.failed', 'step.cancelled', 'step.degraded') "
           "AND (step_id, attempt) IN (SELECT * FROM unnest(%s::text[], %s::int[])) ORDER BY seq")
_RUN_CLOSED = (f"SELECT {_COLS} FROM core.events WHERE run_id = %s AND seq <= %s AND kind IN ('run.completed', "
               "'run.failed', 'run.cancelled') ORDER BY seq")
_KINDS = ("SELECT pr.revision, s->>'id', s->>'kind', s->>'agent' FROM core.plan_revisions pr, jsonb_array_elements("
          "CASE WHEN jsonb_typeof(pr.ir->'steps') = 'array' THEN pr.ir->'steps' ELSE '[]'::jsonb END) s "
          "WHERE pr.run_id = %s AND pr.revision = ANY(%s)")
_ETA = ("SELECT step_id, attempt, p50_s, p80_s, basis, CASE WHEN outcome = 'observed' THEN actual_s END "
        "FROM core.eta_predictions WHERE run_id = %s AND step_id = ANY(%s)")
_CURSOR = ("INSERT INTO core.export_cursors (run_id, last_seq) VALUES (%s, %s) ON CONFLICT (run_id) DO UPDATE SET "
           "last_seq = GREATEST(core.export_cursors.last_seq, excluded.last_seq), updated_at = now()")


def _rows(raw: Sequence[tuple]) -> list[EventRow]:
    return [EventRow(*r[:6], r[6] if isinstance(r[6], Mapping) else {}) for r in raw]


async def _read_run(pool: AsyncConnectionPool, run: RunRow, cursor: int, batch: int) -> tuple[list[EventRow], list[SpanRecord]]:
    async with pool.connection() as conn, conn.cursor(row_factory=tuple_row) as cur:
        events = _rows(await (await cur.execute(_EVENTS, (run.id, cursor, batch))).fetchall())
        if not events:
            return events, []
        closers = [e for e in events if e.kind in _STEP_CLOSERS and e.step_id is not None and e.attempt is not None]
        pairs = {(e.step_id, e.attempt) for e in closers}
        pairs |= {(e.step_id, e.attempt) for e in events if e.kind == "tool.result" and e.step_id and e.attempt is not None}
        opened: list[EventRow] = []
        facts: dict[tuple[str, int], StepFacts] = {}
        if pairs:
            ordered = sorted(pairs)
            opened = _rows(await (await cur.execute(
                _OPENED, (run.id, events[-1].seq, [p[0] for p in ordered], [p[1] for p in ordered]))).fetchall())
        if any(e.kind in _RUN_CLOSERS for e in events):          # an earlier run closer closes the run span first (R7-4)
            opened += _rows(await (await cur.execute(_RUN_CLOSED, (run.id, events[-1].seq))).fetchall())
        if closers:
            revisions = sorted({r for r in (_num(e.data.get("revision")) for e in closers) if r is not None})
            kinds = {(rev, sid): (kind, agent) for rev, sid, kind, agent in await (await cur.execute(
                _KINDS, (run.id, revisions))).fetchall()}
            eta = {(sid, att): rest for sid, att, *rest in await (await cur.execute(
                _ETA, (run.id, sorted({e.step_id for e in closers})))).fetchall()}
            for e in closers:
                kind, agent = kinds.get((_num(e.data.get("revision")), e.step_id), (None, None))
                p50, p80, basis, work = eta.get((e.step_id, e.attempt), (None, None, None, None))
                facts[(e.step_id, e.attempt)] = StepFacts(kind, agent, p50, p80, basis, work)
    return events, build_spans(run, events, opened, facts)


async def export_once(pool: AsyncConnectionPool, exporter: SpanSink, *, batch: int = 500) -> ExportReport:
    runs = events = exported = skipped = 0
    async with pool.connection() as conn, conn.cursor(row_factory=tuple_row) as cur:
        todo = await (await cur.execute(_RUNS)).fetchall()
    for rid, tier, origin, profile, run_policy, project_policy, revision, created_at, cursor in todo:
        run = RunRow(rid, tier, origin, profile, strictest(run_policy, project_policy), revision, created_at)
        read, spans = await _read_run(pool, run, cursor, batch)
        if not read:
            continue
        runs += 1
        events += len(read)
        if spans and run.data_policy == "local_only" and not is_local_endpoint(exporter.endpoint):
            COUNTERS["otel_skipped_policy"] += len(spans)
            skipped += len(spans)
            spans = []
        if spans:
            try:
                ok = await asyncio.to_thread(exporter.export, spans)
            except Exception as error:
                log.error("otel: the sink raised %s", type(error).__name__)
                ok = False
            if not ok:
                COUNTERS["otel_export_failures"] += 1
                COUNTERS["otel_failures_since_ok"] += 1
                return ExportReport(runs, events, exported, skipped, 1)
            exported += len(spans)
        async with pool.connection() as conn:
            await conn.execute(_CURSOR, (run.id, read[-1].seq))
    COUNTERS["otel_failures_since_ok"] = 0                   # a pass that fails nothing leaves nothing unsent (R7-8a)
    return ExportReport(runs, events, exported, skipped, 0)


def next_delay(delay: float, failed: bool) -> float:
    return min(delay * 2, OTEL_BACKOFF_MAX_S) if failed else OTEL_POLL_S


async def serve_exporter(pool: AsyncConnectionPool, sink: SpanSink) -> None:
    announced = False
    while True:
        lock = None
        try:
            lock = await connect(pool.conninfo, autocommit=True, application_name="dsa-otel")
            got = (await (await lock.execute("SELECT pg_try_advisory_lock(hashtext('dsa:otel'))")).fetchone())[0]
            if not got:
                if not announced:
                    log.info("otel: another exporter holds the lock dsa:otel; waiting")
                    announced = True
            else:
                announced = False
                delay = OTEL_POLL_S
                while not (lock.broken or lock.closed):
                    await lock.execute("SELECT 1")        # a dead lock session raises here: the lock is gone, so take it anew
                    failed = True
                    try:
                        failed = bool((await export_once(pool, sink)).failed)
                    except Exception as error:
                        COUNTERS["otel_pass_failures"] += 1
                        COUNTERS["otel_failures_since_ok"] += 1
                        log.error("otel: the export pass failed: %s", type(error).__name__)
                    delay = next_delay(delay, failed)
                    await asyncio.sleep(delay)
                continue
        except Exception as error:
            COUNTERS["otel_pass_failures"] += 1
            COUNTERS["otel_failures_since_ok"] += 1
            log.error("otel: the lock session failed: %s", type(error).__name__)
        finally:
            if lock is not None:
                await lock.close()
        await asyncio.sleep(OTEL_POLL_S)


async def run_exporter(pool: AsyncConnectionPool) -> None:
    """`serve_exporter` with the OTLP sink of the stripped `DSA_OTEL_TRACES_URL` (`obs/tasks.py` starts it only when set)."""
    await serve_exporter(pool, OtlpSink(os.environ.get("DSA_OTEL_TRACES_URL", "").strip()))
