"""The recorded side of a run, read for replay (docs/contracts/M3b.md §11.3; M3b-D34).

Contract:
- `Journal` is what a replay is served from: the run snapshot as it ended, every plan revision, the journal rows of the calls
  (by `(revision, step, attempt, call_seq)`), the decided gate rows, the settled question rows, the orchestrator's outbox rows and
  the `budget.exhausted` events. It is plain data: `load_journal` fills it in one read-only, repeatable-read transaction, and a
  hermetic test builds one without a database.
- Reading never writes. A row that is not there is absent here; `engine/replay.py` decides what that means.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ds_agents.engine.program import AttemptRow, QuestionAnswer, RunSnapshot
from ds_agents.events.models import AttemptError, OutputEntry
from ds_agents.plan.canonical import jcs
from ds_agents.plan.ir import GateDecision, PlanRevision

if TYPE_CHECKING:
    from collections.abc import Mapping

    from psycopg import AsyncConnection

    from ds_agents.plan.ir import Json

__all__ = ["CallRow", "GateRow", "Journal", "OutboxRow", "load_journal"]


@dataclass(frozen=True)
class CallRow:
    call_key: str
    status: str                           # issued | ok | error | retryable
    request_sha256: str
    response_sha256: str | None
    error: Mapping[str, str] | None
    seconds: float | None                 # finished_at - started_at (database clock); None while unfinished


@dataclass(frozen=True)
class GateRow:
    payload_sha256: str
    decision: GateDecision | None         # None: open or cancelled


@dataclass(frozen=True)
class OutboxRow:
    dedupe_key: str
    kind: str
    side_effect: str
    status: str                           # pending | in_flight | done | failed | unknown
    result: Json
    payload: Json                         # {"write", "step_key", "occurrence"} (M3b section 11.1)


@dataclass(frozen=True)
class Journal:
    run: RunSnapshot
    plans: Mapping[int, PlanRevision]
    calls: Mapping[tuple[int, str, int, int], CallRow]
    gates: Mapping[str, GateRow]
    answers: Mapping[str, QuestionAnswer]            # settled questions by id
    outbox: tuple[OutboxRow, ...]                    # in insertion order
    exhausted: Mapping[tuple[int, str, int], tuple[str, float, float]]   # (revision, step, attempt) -> (kind, used, cap)

    def outbox_by_identity(self, kind: str, side_effect: str, payload: Json) -> tuple[OutboxRow, ...]:
        """The rows of one write across attempts (M3b-D36): the same kind, level and payload, in insertion order."""
        want = jcs(payload)
        return tuple(r for r in self.outbox if r.kind == kind and r.side_effect == side_effect and jcs(r.payload) == want)


_RUN = ("SELECT project_id, tier, title, status, drain_requested, data_policy, engines_profile, engines_snapshot, request, "
        "last_seq, driver_epoch, now() FROM core.runs WHERE id = %s")
_PLANS = "SELECT revision, ir, status FROM core.plan_revisions WHERE run_id = %s ORDER BY revision"
_ATTEMPTS = ("SELECT revision, step_id, attempt, status, step_key, resource, substrate_ref, outputs, error, started_at, "
             "finished_at FROM core.step_attempts WHERE run_id = %s ORDER BY revision, step_id, attempt")
_CALLS = ("SELECT revision, step_id, attempt, call_seq, call_key, status, request_sha256, response_sha256, error, "
          "extract(epoch FROM finished_at - started_at)::float8 FROM core.journal WHERE run_id = %s")
_GATES = "SELECT id, payload_sha256, decision FROM core.gates WHERE run_id = %s"
_QUESTIONS = "SELECT id, status, answer FROM core.questions WHERE run_id = %s AND status IN ('answered', 'defaulted')"
_OUTBOX = ("SELECT dedupe_key, kind, side_effect, status, result, payload FROM core.outbox "
           "WHERE run_id = %s AND consumer = 'orchestrator' ORDER BY id")
_EXHAUSTED = "SELECT step_id, data FROM core.events WHERE run_id = %s AND kind = 'budget.exhausted' ORDER BY seq"


async def _rows(conn: AsyncConnection, query: str, run_id: str) -> list[tuple[Any, ...]]:
    return await (await conn.execute(query, (run_id,))).fetchall()


async def load_journal(conn: AsyncConnection, run_id: str) -> Journal:
    """Everything a replay of `run_id` needs, in one read-only repeatable-read transaction on `conn` (not in autocommit)."""
    async with conn.transaction():
        await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        run_rows = await _rows(conn, _RUN, run_id)
        if not run_rows:
            raise LookupError(f"run {run_id} does not exist")
        (project, tier, title, status, drain, policy, profile, engines, request, last_seq, epoch, now) = run_rows[0]
        plan_rows = await _rows(conn, _PLANS, run_id)
        attempt_rows = await _rows(conn, _ATTEMPTS, run_id)
        call_rows = await _rows(conn, _CALLS, run_id)
        gate_rows = await _rows(conn, _GATES, run_id)
        question_rows = await _rows(conn, _QUESTIONS, run_id)
        outbox_rows = await _rows(conn, _OUTBOX, run_id)
        exhausted_rows = await _rows(conn, _EXHAUSTED, run_id)
    plans = {rev: PlanRevision.model_validate(ir) for rev, ir, _ in plan_rows}
    approved = [rev for rev, _, st in plan_rows if st == "approved"]
    attempts = tuple(
        AttemptRow(rev, step, n, st, key, res, ref, tuple(OutputEntry.model_validate(o) for o in outs),
                   None if err is None else AttemptError.model_validate(err), started, finished)
        for (rev, step, n, st, key, res, ref, outs, err, started, finished) in attempt_rows)
    run = RunSnapshot(run_id=run_id, project_id=project, tier=tier, title=title, status=status, drain_requested=drain,
                      draining_mode=None, data_policy=policy, engines_profile=profile, engines_snapshot=engines, request=request,
                      last_seq=last_seq, driver_epoch=epoch, now=now, revision=plans[max(approved)] if approved else None,
                      attempts=attempts, attached=frozenset())
    return Journal(
        run=run, plans=plans,
        calls={(rev, step, n, seq): CallRow(key, st, req, resp, err, secs)
               for (rev, step, n, seq, key, st, req, resp, err, secs) in call_rows},
        gates={gid: GateRow(sha, None if dec is None else GateDecision.model_validate(dec)) for gid, sha, dec in gate_rows},
        answers={qid: QuestionAnswer(qid, st, ans.get("option"), ans.get("value")) for qid, st, ans in question_rows},
        outbox=tuple(OutboxRow(*row) for row in outbox_rows),
        exhausted={(int(d["revision"]), step, int(d["attempt"])): (d["kind"], float(d["used"]), float(d["cap"]))
                   for step, d in exhausted_rows})
