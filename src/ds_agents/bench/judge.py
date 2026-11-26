"""The bench judge and its money (docs/contracts/M8.md 7.6 and 7.7, 9.3, 10's judge row; M8-5a, wired by M8-5b).

Contract:
- `judge_binding(snapshot, used_models) -> JudgeBinding{identity, same_family, banner}` (7.7 item 1): `identity` is
  `eval.judge`'s primary engine as the critic names a judge (`critic._identity`); `same_family` is true when any engine of
  `eval.judge`'s chain (primary and fallbacks) shares `engines.registry.family` with any `served_model` of the analysed run's
  `llm.call` events (`used_models`); then `banner` is `judge_same_family` (the task is still judged, the suite is `diag`).
  `second_judge(first, snapshot, used_models)` (Revision 9 item 22.9; `first` is the first judge's `EnginesSnapshot`) is the
  agreement sample's judge (7.7 item 5): None (the report says `judge_agreement_unavailable`) without a second snapshot, or
  when a family of its chain is a family of the first judge's chain (primary and fallbacks, as item 1 defines family) or one
  of the run's. `in_agreement_sample(task_id, version, rep)`
  and `in_owner_sample(...)` are the hash rule `int(sha256(f"dsa-agree-v1:{task_id}:{version}:{rep}"), 16) % 100 <
  AGREE_PCT` (`< OWNER_PCT`).
- `judge_messages(task, rubric, parts)` (7.7 item 2): system = `bench/prompts/judge.md` (`system_text()`, rubric-agnostic)
  then the rubric's judge text (`parse_rubric`'s `body`: its Output contract paragraph dropped). The user message is the fixed
  instructions and one `<data>` wrapper per part, in the step runtime's form (label and provenance scrubbed and cut, the
  text's `<data` openers' `<` written as its JSON unicode escape, and its wrapper closers by `runtime._neutral`, the whole
  scrubbed), so a part cannot forge a second part. A caller part labelled `reference` or with provenance `bench` (after
  scrubbing, trimmed, any case) is a `ValueError`: only `reference_part` builds that label. `parts` are the caller's,
  already through the data-policy filter of the analysed run's effective policy as the critic's results stage builds them
  (M8-5b wires that; nothing here filters or reads a run). Never in the prompt: engine, provider or model names, the
  snapshot, `llm.call` data, or the task's `expected` block, except for quick-qa (`reference_part`): one data part
  labelled `reference`, provenance `bench`, the canonical JSON of `{"truth": expected.truth, "abstain": expected.abstain}`.
- `score(rubric, reply)` (7.7 item 3): the critic's exact rule (`score_results`) against the rubric's `pass_score`, with every
  row the reply omits or lists `unseen` scored 0. `JudgeOutcome.component` is the result's `rubric` component: `pass` only for a
  judged `pass`. `unjudged(reason)` (7.7 item 4, 9.3: `judge_refused_policy`, `judge_budget`, `judge_unavailable`,
  `judge_suspect`) is never passed: its component is `fail`.
- `Anchor` (7.6): `Anchor.open(conn, *, purpose, bench_run_id, cap_usd, engines_profile)` inserts the one `core.runs` row
  (`run_<ULID>` from the database clock, project `bench`, tier `T0`, status `completed`, title `bench <purpose> <id>`, request
  `{"text": "", "bench": {"purpose", "bench_run_id"}}`, origin `bench`, policy `cloud_ok`, `budget {"judge_usd": cap}`), appends
  no event, and holds `pg_advisory_lock(hashtext('dsa:bench:' || run_id))` on `conn`, its own session, until `close()` sets
  `finished_at`. `conn` must be idle (outside a transaction; `ValueError` else). `anchor.call(role=..., ...)` is one call:
  `call_key(role, bench_run_id, task_id, version, rep, rater)` = sha256 of RFC 8785 `[role, bench_run_id, task_id, version,
  rep, rater]`, issue 1; `PgLedger.reserve` of `{"judge_usd": runtime.estimate_usd(...)}` in one transaction (a refusal
  raises `CapExceeded`, nothing written, no call); the call through `ds_agents.llm.acomplete` with the given `data_policy`,
  `run_id` = the anchor and a `CallCollector`; then, whatever the call did, one transaction with one `llm.call` event per
  record (`model_dump()` plus `call_key` and `issue`, as events/calls.py writes them) and `PgLedger.commit` of the records'
  USD as `judge_usd` (an unpriced record commits `max(spent, estimate)`, flagged `estimated`, as `LedgerEventHooks` does).
- `judge(anchor, *, task, rep, rater, rubric, parts, engines, data_policy)` is one judged task. `parts` are the critic's
  `_Part`s as the critic's results stage builds them (`agents.critic.ResultsCritic._parts`, which the caller reuses), each
  with exactly the mode that stage gives it; this module does not restate those modes, so they cannot drift from the
  critic's. The prompt holds their `DataPart`s. Before any call, a part that trips the
  critic's own guard is `judge_suspect` (Revision 9 item 22.5), with no call: an `INJECTION_PATTERNS` hit
  (`runtime._hits`) in any part's source or text, or a reply-shaped part (`critic._shaped`, by each part's mode). Then
  `CapExceeded` gives `judge_budget`; an `EngineError` whose every attempt the facade refused by data policy (a `local_only`
  run with no local judge engine) `judge_refused_policy`; any other `EngineError` (a reply that fails `judge_hook` after the
  facade's nudge included) `judge_unavailable`; else `score`.
- `release_stale(conn)` (7.6, at the start of every `dsa bench` command that calls a model, on a session that holds no
  anchor): each bench anchor run with `finished_at` NULL whose lock can be taken (its process is gone) gets `release_calls`
  over its open reservations and `finished_at`, then the lock is let go; returns those run ids.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable, Sequence
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, get_args

from psycopg import AsyncConnection
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb
from pydantic import model_validator

from ds_agents import llm
from ds_agents.agents.critic import (
    JUDGE_MAX_TOKENS,
    JudgeReply,
    Rubric,
    _chain,
    _family,
    _identity,
    _Part,
    _shaped,
    judge_hook,
    score_results,
)
from ds_agents.bench.models import BenchTask
from ds_agents.bench.report import BenchRunId
from ds_agents.bench.stats import AGREE_PCT, OWNER_PCT
from ds_agents.budget import CapExceeded, PgLedger
from ds_agents.checks.models import JudgeDimension, JudgeIdentity
from ds_agents.engine.runtime import DataPart, _attr, _hits, _neutral, estimate_usd
from ds_agents.engines import registry
from ds_agents.engines.schema import DataPolicy, EnginesSnapshot
from ds_agents.events.append import append_event
from ds_agents.events.calls import CallCollector, _model, _storable, _summary
from ds_agents.ids import new_ulid
from ds_agents.plan.canonical import CanonicalizationError, jcs
from ds_agents.plan.ir import Frozen, Json
from ds_agents.redact import scrub_text

if TYPE_CHECKING:
    from ds_agents.artifacts.cas import BlobStore

__all__ = ["INSTRUCTIONS", "PROMPT", "Anchor", "JudgeBinding", "JudgeOutcome", "JudgeReply", "UnjudgedReason", "call_key",
           "in_agreement_sample", "in_owner_sample", "judge", "judge_binding", "judge_messages", "reference_part",
           "release_stale", "score", "second_judge", "system_text", "unjudged"]

ROLES = ("eval.judge", "util.extract")
UnjudgedReason = Literal["judge_refused_policy", "judge_budget", "judge_unavailable", "judge_suspect"]
PROMPT = Path(__file__).resolve().parent / "prompts" / "judge.md"
INSTRUCTIONS = ("Score the rubric in the system message against the data parts below. "
                "Reply with the one JSON object the system message describes.")
_REFUSED = "refused by data policy"                      # the facade's error text of an attempt the policy refused
_NOW_MS = "SELECT (extract(epoch FROM now()) * 1000)::bigint"
_INSERT = ("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile, budget) "
           "VALUES (%s, 'bench', 'T0', 'completed', %s, %s, 'bench', 'cloud_ok', %s, %s)")
_LOCK = "SELECT pg_advisory_lock(hashtext('dsa:bench:' || %s))"
_TRY = "SELECT pg_try_advisory_lock(hashtext('dsa:bench:' || %s))"
_UNLOCK = "SELECT pg_advisory_unlock(hashtext('dsa:bench:' || %s))"
_FINISH = "UPDATE core.runs SET finished_at = now() WHERE id = %s AND finished_at IS NULL"
_STALE = ("SELECT id FROM core.runs WHERE origin = 'bench' AND tier = 'T0' AND status = 'completed' AND finished_at IS NULL "
          "AND request -> 'bench' ? 'purpose' ORDER BY created_at, id")
_OPEN_KEYS = "SELECT DISTINCT call_key FROM core.ledger_open WHERE run_id = %s"
_TOKENS = ("prompt_tokens", "completion_tokens", "reasoning_tokens", "cache_read_tokens", "cache_write_tokens")
_OPENER = re.compile(r"(?i)<(?=\s*data\b)")                # a wrapper opener inside a part's text (a forged part)
_LT = "\\u003c"                                             # its '<' as a JSON escape, so JSON text still parses


def system_text() -> str:
    return PROMPT.read_text(encoding="utf-8").strip()


# --- 7.7 item 1: the binding -----------------------------------------------------------------------------------------------


class JudgeBinding(Frozen):
    identity: JudgeIdentity
    same_family: bool
    banner: Literal["judge_same_family"] | None


def _families(snapshot: EnginesSnapshot) -> set[str]:
    if "eval.judge" not in snapshot.roles:
        raise ValueError(f"role eval.judge is not bound in the engines snapshot (profile {snapshot.profile})")
    return {_family(engine) for engine in _chain(snapshot.roles["eval.judge"])}


def _used(used_models: Iterable[str]) -> set[str]:
    return {registry.family(m) for m in used_models if m}


def judge_binding(snapshot: EnginesSnapshot, used_models: Iterable[str]) -> JudgeBinding:
    shared = bool(_families(snapshot) & _used(used_models))
    return JudgeBinding(identity=_identity(snapshot, "eval.judge"), same_family=shared,
                        banner="judge_same_family" if shared else None)


def second_judge(first: EnginesSnapshot, snapshot: EnginesSnapshot | None, used_models: Iterable[str]) -> JudgeBinding | None:
    if snapshot is None:
        return None
    used = list(used_models)
    if _families(snapshot) & (_families(first) | _used(used)):
        return None
    return judge_binding(snapshot, used)


# --- 7.7 item 5 and 7.6: the samples and the call key ----------------------------------------------------------------------


def _bucket(task_id: str, version: int, rep: int) -> int:
    return int(hashlib.sha256(f"dsa-agree-v1:{task_id}:{version}:{rep}".encode()).hexdigest(), 16) % 100


def in_agreement_sample(task_id: str, version: int, rep: int) -> bool:
    return _bucket(task_id, version, rep) < AGREE_PCT


def in_owner_sample(task_id: str, version: int, rep: int) -> bool:
    return _bucket(task_id, version, rep) < OWNER_PCT


def call_key(role: str, bench_run_id: str, task_id: str, version: int, rep: int, rater: str) -> str:
    if role not in ROLES:
        raise ValueError(f"a bench call is one of {', '.join(ROLES)}, not {role!r}")
    return hashlib.sha256(jcs([role, bench_run_id, task_id, version, rep, rater])).hexdigest()


# --- 7.7 item 2: the input -------------------------------------------------------------------------------------------------


def reference_part(task: BenchTask) -> DataPart | None:
    """Quick-qa's one labelled reference part (7.7 items 2 and 7); None for every other suite."""
    if task.suite != "quick-qa":
        return None
    abstain = getattr(task.expected, "abstain", False)   # 7.3's field and default; M8-5b adds it to `Expected`
    return DataPart("reference", "bench", None, jcs({"truth": task.expected.truth, "abstain": abstain}).decode("utf-8"))


def _wrapped(part: DataPart) -> str:
    sha = part.sha256 if part.sha256 is not None else hashlib.sha256(part.text.encode("utf-8")).hexdigest()
    return (f'<data source="{_attr(scrub_text(part.source))}" provenance="{_attr(scrub_text(part.provenance))}" sha256="{sha}">\n'
            f"{_neutral(_OPENER.sub(lambda _: _LT, part.text))}\n</data>")


def _label(value: str) -> str:
    return _attr(scrub_text(value)).strip().casefold()


def judge_messages(task: BenchTask, rubric: Rubric, parts: Sequence[DataPart]) -> list[dict[str, str]]:
    posing = [p.source for p in parts if _label(p.source) == "reference" or _label(p.provenance) == "bench"]
    if posing:
        raise ValueError("only reference_part builds the reference part (source reference, provenance bench); "
                         f"{len(posing)} caller part(s) pose as it")
    ref = reference_part(task)
    data = [*parts, *([ref] if ref is not None else [])]
    return [{"role": "system", "content": f"{system_text()}\n\n{rubric.body}"},
            {"role": "user", "content": scrub_text("\n\n".join([INSTRUCTIONS, *(_wrapped(p) for p in data)]))}]


# --- 7.7 items 3 and 4: the outcome ----------------------------------------------------------------------------------------


class JudgeOutcome(Frozen):
    judged: Literal["judged", "unjudged"]
    reason: UnjudgedReason | None = None
    status: Literal["pass", "revise", "fail"] | None = None
    rubric_score: float | None = None

    @model_validator(mode="after")
    def _shape(self) -> JudgeOutcome:
        if (self.judged == "unjudged") != (self.reason is not None):
            raise ValueError("an unjudged outcome names its reason, a judged one none")
        if (self.judged == "judged") != (self.status is not None):
            raise ValueError("a judged outcome has a status, an unjudged one none")
        return self

    @property
    def component(self) -> Literal["pass", "fail"]:
        return "pass" if self.judged == "judged" and self.status == "pass" else "fail"


def unjudged(reason: str) -> JudgeOutcome:
    if reason not in get_args(UnjudgedReason):
        raise ValueError(f"{reason!r} is not one of {', '.join(get_args(UnjudgedReason))}")
    return JudgeOutcome(judged="unjudged", reason=reason)  # type: ignore[arg-type]


def score(rubric: Rubric, reply: JudgeReply) -> JudgeOutcome:
    rows = range(1, len(rubric.weights) + 1)
    given = {int(d.id[1:]): d for d in reply.dimensions}
    filled = tuple(given.get(r) or JudgeDimension(id=f"d{r}", score=0, evidence="") for r in rows)
    scored = score_results(rubric, reply.model_copy(update={"dimensions": filled, "unseen": ()}), min_score=0.0)
    return JudgeOutcome(judged="judged", status=scored.status, rubric_score=scored.score)  # type: ignore[arg-type]


# --- 7.6: the anchor run -----------------------------------------------------------------------------------------------------


def _idle(conn: AsyncConnection) -> None:
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("the anchor's session must be outside a transaction: each step commits its own")


class Anchor:
    """One invocation's ledger anchor run: see the module docstring. Not for concurrent use (one call at a time)."""

    def __init__(self, conn: AsyncConnection, run_id: str, bench_run_id: str, ledger: PgLedger, blobs: BlobStore | None) -> None:
        self.conn, self.run_id, self.bench_run_id, self.ledger, self.blobs = conn, run_id, bench_run_id, ledger, blobs

    @classmethod
    async def open(cls, conn: AsyncConnection, *, purpose: Literal["judge", "mine"], bench_run_id: BenchRunId,
                   cap_usd: Decimal, engines_profile: str, ledger: PgLedger | None = None,
                   blobs: BlobStore | None = None) -> Anchor:
        _idle(conn)
        if purpose not in ("judge", "mine"):
            raise ValueError(f"an anchor's purpose is judge or mine, not {purpose!r}")
        if not isinstance(bench_run_id, str) or not bench_run_id.startswith("bench_") or len(bench_run_id) != 32:
            raise ValueError("bench_run_id is bench_<ULID>")
        request = {"text": "", "bench": {"purpose": purpose, "bench_run_id": bench_run_id}}
        async with conn.transaction():
            ms = (await (await conn.execute(_NOW_MS)).fetchone())[0]
            run_id = "run_" + new_ulid(int(ms))
            await conn.execute(_INSERT, (run_id, f"bench {purpose} {bench_run_id}", Jsonb(request), engines_profile,
                                         Jsonb({"judge_usd": float(cap_usd)})))
            await conn.execute(_LOCK, (run_id,))           # a session lock: it outlives this transaction, until close()
        return cls(conn, run_id, bench_run_id, ledger if ledger is not None else PgLedger(), blobs)

    async def close(self) -> None:
        _idle(self.conn)
        async with self.conn.transaction():
            await self.conn.execute(_FINISH, (self.run_id,))
        await self.conn.execute(_UNLOCK, (self.run_id,))
        await self.conn.commit()

    async def call(self, *, role: str, task_id: str, version: int, rep: int, rater: str, messages: list[dict[str, str]],
                   engines: EnginesSnapshot, data_policy: DataPolicy, validate: Callable[[str], Any] | None,
                   max_tokens: int) -> llm.LLMResult:
        key = call_key(role, self.bench_run_id, task_id, version, rep, rater)
        estimate = Decimal(str(estimate_usd(role, messages, max_tokens, engines)))
        _idle(self.conn)
        async with self.conn.transaction():              # CapExceeded rolls it back: nothing reserved, no call
            await self.ledger.reserve(self.conn, run_id=self.run_id, step_id=None, call_key=key, issue=1,
                                      estimate={"judge_usd": estimate})
        collector = CallCollector()
        try:
            return await llm.acomplete(role, messages, engines=engines, data_policy=data_policy, run_id=self.run_id,
                                       observer=collector, validate=validate, max_tokens=max_tokens, skip_grounding=True)
        finally:
            async with self.conn.transaction():
                await self._settle(key, collector.drain(), estimate)

    async def _settle(self, key: str, records: list[llm.CallRecord], estimate: Decimal) -> None:
        for rec in records:
            append = partial(append_event, self.conn, self.run_id, "llm.call", actor="system", summary=_summary(rec),
                             blobs=self.blobs)
            data: dict[str, Json] = {**rec.model_dump(), "call_key": key, "issue": 1}
            try:
                await append(data=data)
            except CanonicalizationError:                 # raised before any SQL, so the transaction is intact
                await append(data=_storable(data))
        spent = sum((Decimal(str(rec.usd)) for rec in records), Decimal(0))
        unpriced = any(registry.price_for(rec.provider, _model(rec)) is None for rec in records)
        last = records[-1] if records else None
        await self.ledger.commit(
            self.conn, run_id=self.run_id, step_id=None, call_key=key, issue=1,
            actual={"judge_usd": max(spent, estimate) if unpriced else spent},
            provider=last.provider if last else None, model=_model(last) if last else None, role=last.role if last else None,
            usage={name: sum(getattr(rec, name) for rec in records) for name in _TOKENS} if records else None,
            estimated=unpriced)


async def judge(anchor: Anchor, *, task: BenchTask, rep: int, rater: str, rubric: Rubric, parts: Sequence[_Part],
                engines: EnginesSnapshot, data_policy: DataPolicy) -> JudgeOutcome:
    messages = judge_messages(task, rubric, [p.part for p in parts])
    if any(_hits(p.part.source) or _hits(p.part.text) for p in parts) or _shaped(parts):
        return unjudged("judge_suspect")                  # the critic's own guard: planted text never writes a verdict
    try:
        result = await anchor.call(role="eval.judge", task_id=task.id, version=task.version, rep=rep, rater=rater,
                                   messages=messages, engines=engines, data_policy=data_policy,
                                   validate=judge_hook(len(rubric.weights)), max_tokens=JUDGE_MAX_TOKENS)
    except CapExceeded:
        return unjudged("judge_budget")
    except llm.EngineError as error:
        refused = bool(error.attempts) and all(a.error.startswith(_REFUSED) for a in error.attempts)
        return unjudged("judge_refused_policy" if refused else "judge_unavailable")
    return score(rubric, JudgeReply.model_validate(result.parsed))


async def release_stale(conn: AsyncConnection, *, ledger: PgLedger | None = None) -> tuple[str, ...]:
    _idle(conn)
    ledger = ledger if ledger is not None else PgLedger()
    candidates = [row[0] for row in await (await conn.execute(_STALE)).fetchall()]
    await conn.commit()
    released: list[str] = []
    for run_id in candidates:
        taken = (await (await conn.execute(_TRY, (run_id,))).fetchone())[0]
        await conn.commit()
        if not taken:                                     # its process holds the lock: a live invocation
            continue
        try:
            async with conn.transaction():
                keys = [row[0] for row in await (await conn.execute(_OPEN_KEYS, (run_id,))).fetchall()]
                await ledger.release_calls(conn, call_keys=keys)
                await conn.execute(_FINISH, (run_id,))
            released.append(run_id)
        finally:
            await conn.execute(_UNLOCK, (run_id,))
            await conn.commit()
    return tuple(released)
