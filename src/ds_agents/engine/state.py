"""The run state the scheduler reads, its ids and helpers (docs/contracts/M3a.md sections 6.1 and 6.4; M3a-D25 to D27).

Contract:
- `RunState` is everything `schedule()` reads about a run besides its plan: every revision's attempts per step, the run's gates
  (`schedule()` reads only the ids it derives) and `AskOwner` questions, the run-scope budget left, a memo limited to the run
  and its fork ancestors, the facts that late conditions and the lock read, the substrate refs this driver runs a task for,
  the first locked pre-registration, and the owner-resolved knowledge conflicts (`owner_resolved`, M6 §3.4: sorted unique
  (bundle_sha256, conflict_id) pairs, left out of the serialised form when empty so every earlier golden is byte-equal).
  The model validators check formats, sort orders, uniqueness and at most one live
  (`running` or `waiting_gate`) attempt per step across revisions (the `step_one_live` index). There is no
  `running_by_resource`: it derives from the live attempts.
- `OutputRef.producer` (M6 §3.6, additive): the `Producer` that stamped an `evidence.json` output, copied from the attempt row's
  `OutputEntry`; null for every other output, and a null one is not serialised, so every earlier snapshot, digest and golden is
  byte-equal. Only `engine/runtime.py` sets it on an entry.
- Attempt numbers are unique per `(run, step)` across revisions (ADR-0011). `failure` is set exactly for failed and cancelled
  attempts, `degradation` exactly for degraded ones, and only succeeded and degraded attempts have outputs.
- Scheduler gate ids and question ids are ULID-shaped hashes of their slot (`gate_id`, `question_id`), so the appliers insert them
  with `ON CONFLICT DO NOTHING`; a skipped row's step key is `skip_key`. `step_image`, `late_bound_reads` and `lock_revision` are
  the plan helpers `schedule()` and M3-7 share. A `$steps.` string is a whole-string reference of section 2.3's `REF` grammar
  with the root `steps`; a `steps.` path names the plan step whose id is its dot-prefix (V002 makes that step unique).
- `apply_action` and `finish_attempt` are the reference bookkeeping (tests, M8's simulation). Every change goes through the
  models' validators, and an action on an attempt or a gate that is not in the state it needs raises `ValueError`. Both keep
  one fact per (step, output): a degraded row's late reads get its synthetic body, whose digest is the row's sha256 (F4S5).

Pure: no I/O, no clock, no randomness, no environment reads, no LLM; no output order depends on set or dict iteration."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from datetime import timedelta
from fnmatch import fnmatchcase
from itertools import pairwise
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import AwareDatetime, Field, TypeAdapter, ValidationError, model_validator

from ds_agents.checks.models import GroundingVerdict
from ds_agents.plan.canonical import digest, substrate_ref
from ds_agents.plan.conditions import paths
from ds_agents.plan.ir import (
    NAME,
    RUN_ID,
    SHA256,
    STEP_ID,
    Frozen,
    GateDecision,
    GateState,
    Hypothesis,
    Json,
    PlanRevision,
    Preregistration,
    ResourceClass,
    Step,
)

if TYPE_CHECKING:
    from .actions import Action

AttemptStatus = Literal["running", "waiting_gate", "succeeded", "degraded", "failed", "skipped", "cancelled"]
Failure = Literal["transient", "acceptance_failed", "timeout", "oom",      # RetryPolicy.on members
                  "budget", "error",                                       # never retried: straight to on_exhausted
                  "drained", "superseded", "cancelled", "rejected"]        # cancellations; never counted
                  # "rejected": a gate-kind step's own ask was rejected, or expired with reject (section 6.3)
Producer = Literal["evidence.write", "argus.research", "knowledge.program"]    # M6 §3.6: who stamped an evidence.json output

LIVE = ("running", "waiting_gate")
LOCK_REASON = "preregistration locked"
BUDGET_KINDS = ("llm_usd", "tool_calls", "sandbox_seconds")
QUESTION_ID = r"^q_[0-9A-HJKMNP-TV-Z]{26}$"
STEPS_REF = re.compile(r"\$steps(?:\.[a-z_][a-z0-9_]*)+")          # section 2.3's REF with the root "steps", as a whole string

_StepId = Annotated[str, Field(pattern=STEP_ID, max_length=128)]
_Name = Annotated[str, Field(pattern=NAME)]
_Sha256 = Annotated[str, Field(pattern=SHA256)]
_Count = Annotated[int, Field(ge=1)]
_Finite = Annotated[float, Field(allow_inf_nan=False)]


def _sorted_unique(keys: Sequence[Any], what: str) -> None:
    if any(a >= b for a, b in pairwise(keys)):
        raise ValueError(f"{what} must be sorted and unique")


# --- section 6.1 ------------------------------------------------------------------------------------------------------------


class OutputRef(Frozen):
    name: _Name
    sha256: _Sha256
    producer: Annotated[Producer | None, Field(exclude_if=lambda v: v is None)] = None   # M6 §3.6; not serialised when null


class Attempt(Frozen):
    revision: _Count
    attempt: _Count                    # unique per (run, step) across revisions (ADR-0011)
    status: AttemptStatus
    step_key: _Sha256
    resource: ResourceClass
    outputs: tuple[OutputRef, ...] = ()   # sorted by name, unique; only for succeeded and degraded
    failure: Failure | None = None     # set exactly for failed and cancelled
    degradation: _Name | None = None   # set exactly for degraded

    @model_validator(mode="after")
    def _status_fields(self) -> Attempt:
        _sorted_unique([o.name for o in self.outputs], "outputs (by name)")
        if self.outputs and self.status not in ("succeeded", "degraded"):
            raise ValueError("only a succeeded or degraded attempt has outputs")
        if (self.failure is not None) != (self.status in ("failed", "cancelled")):
            raise ValueError("failure is set exactly for a failed or cancelled attempt")
        if (self.degradation is not None) != (self.status == "degraded"):
            raise ValueError("degradation is set exactly for a degraded attempt")
        return self


class StepState(Frozen):
    step_id: _StepId                   # may name a step absent from the current revision
    attempts: Annotated[tuple[Attempt, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _one_live(self) -> StepState:
        _sorted_unique([a.attempt for a in self.attempts], "attempts (by attempt number)")
        if sum(a.status in LIVE for a in self.attempts) > 1:
            raise ValueError(f"step {self.step_id} has more than one live attempt (step_one_live)")
        return self


class MemoEntry(Frozen):
    step_key: str
    source_ref: str                    # substrate_ref of the succeeded attempt (this run or a fork ancestor)
    outputs: tuple[OutputRef, ...]


class Fact(Frozen):
    step_id: str
    output: str
    value: Json                        # the artifact's JSON body; the loader checked its sha256


class QuestionState(Frozen):
    question_id: Annotated[str, Field(pattern=QUESTION_ID)]
    status: Literal["open", "answered", "defaulted", "cancelled"]
    option: Literal["retry", "skip", "abort"] | None = None   # set for answered and defaulted

    @model_validator(mode="after")
    def _option_when_decided(self) -> QuestionState:
        if (self.option is not None) != (self.status in ("answered", "defaulted")):
            raise ValueError("option is set exactly for an answered or defaulted question")
        return self


class RunState(Frozen):
    run_id: Annotated[str, Field(pattern=RUN_ID)]
    revision: _Count                   # the approved revision schedule() runs
    now: AwareDatetime                 # database clock
    draining: bool = False
    replan_pending: bool = False       # a RequestReplan was applied for this revision
    steps: tuple[StepState, ...] = ()  # sorted by step_id, unique; steps with no attempt are absent
    gates: tuple[GateState, ...] = ()  # the run's gates, any revision; schedule() reads only the ids it derives
                                       # (section 6.4); sorted by gate_id
    questions: tuple[QuestionState, ...] = ()   # AskOwner questions; sorted by question_id
    budget_left: dict[str, _Finite]    # llm_usd, tool_calls, sandbox_seconds required; finite
    memo: tuple[MemoEntry, ...] = ()   # sorted by step_key, unique
    facts: tuple[Fact, ...] = ()       # sorted by (step_id, output), unique
    attached: tuple[str, ...] = ()     # substrate refs this driver runs a task for; sorted, unique
    locked: Preregistration | None = None   # the run's first locked block with no $steps. string (section 6.5)
    owner_resolved: Annotated[tuple[tuple[_Sha256, str], ...], Field(exclude_if=lambda v: not v)] = ()
        # (bundle_sha256, conflict_id) of the owner-resolved conflicts (M6 §3.4); sorted, unique; not serialised when empty

    @model_validator(mode="after")
    def _orders_and_kinds(self) -> RunState:
        _sorted_unique([s.step_id for s in self.steps], "steps (by step_id)")
        _sorted_unique([g.gate_id for g in self.gates], "gates (by gate_id)")
        _sorted_unique([q.question_id for q in self.questions], "questions (by question_id)")
        _sorted_unique([m.step_key for m in self.memo], "memo (by step_key)")
        _sorted_unique([(f.step_id, f.output) for f in self.facts], "facts (by step_id and output)")
        _sorted_unique(list(self.attached), "attached")
        _sorted_unique(list(self.owner_resolved), "owner_resolved")
        missing = [kind for kind in BUDGET_KINDS if kind not in self.budget_left]
        if missing:
            raise ValueError(f"budget_left lacks {missing}")
        return self


# --- section 6.4: ids -------------------------------------------------------------------------------------------------------

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _ulid_shaped(text: str) -> str:
    """26 Crockford symbols of the first 128 bits of sha256(text), most significant first; the first symbol is 0-7."""
    n = int.from_bytes(hashlib.sha256(text.encode("ascii")).digest()[:16], "big")
    return "".join(CROCKFORD[(n >> (5 * i)) & 31] for i in reversed(range(26)))


def gate_id(run_id: str, slot: str) -> str:
    return "gate_" + _ulid_shaped(f"{run_id}|{slot}")


def question_id(run_id: str, slot: str) -> str:
    return "q_" + _ulid_shaped(f"{run_id}|{slot}")


def skip_key(run_id: str, revision: int, step_id: str) -> str:
    return digest({"run_id": run_id, "revision": revision, "step_id": step_id, "status": "skipped"})


# --- section 6.4: plan helpers ----------------------------------------------------------------------------------------------


def step_image(plan: PlanRevision, step: Step) -> str | None:
    """The `ds-py` image pin for a step granted `sandbox.exec*` (V019 makes it present), else None."""
    if any(fnmatchcase(grant.name, "sandbox.exec*") for grant in step.tools):
        return dict(plan.pins.images).get("ds-py")
    return None


def _strings(value: Any) -> Iterator[str]:
    """Every str value of a JSON-like tree, dict members in sorted key order."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key in sorted(value):
            yield from _strings(value[key])
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def _steps_refs(prereg: Preregistration | None) -> tuple[str, ...]:
    """The whole `$steps.` strings of a pre-registration, in sorted-key traversal order."""
    if prereg is None:
        return ()
    return tuple(s for s in _strings(prereg.model_dump()) if STEPS_REF.fullmatch(s))


def _named(step_ids: Sequence[str], rest: str) -> list[tuple[str, str]]:
    """The (plan step, output) pairs a `steps.` path names, given the path after `steps.`: the step whose id is a dot-prefix of
    the path, and the segment that follows it. V002 leaves at most one; the list is in plan order."""
    segments = rest.split(".")
    found = []
    for sid in step_ids:
        parts = sid.split(".")
        if len(segments) > len(parts) and segments[:len(parts)] == parts:
            found.append((sid, segments[len(parts)]))
    return found


def late_bound_reads(plan: PlanRevision) -> tuple[tuple[str, str], ...]:
    """(step id, output) pairs whose JSON the facts must carry: every steps. path of a Step.when, every $steps. string in
    plan.preregistration, and critic.grounding's `grounding` when the plan has that step (M5a 10.4); sorted."""
    ids = [s.id for s in plan.steps]
    rests = [p.removeprefix("steps.") for s in plan.steps if s.when is not None for p in paths(s.when) if p.startswith("steps.")]
    rests += [ref.removeprefix("$steps.") for ref in _steps_refs(plan.preregistration)]
    pairs = {pair for rest in rests for pair in _named(ids, rest)}
    if "critic.grounding" in ids:
        pairs.add(("critic.grounding", "grounding"))
    return tuple(sorted(pairs))


# --- M5a sections 7.5, 10.3 and 10.4: deviation diffs and the report prompt ------

SHOWN_ALPHAS = (0.001, 0.005, 0.01, 0.025, 0.05, 0.1)
_CLOSED = {name: TypeAdapter(Preregistration.model_fields[name].annotation)
           for name in ("multiplicity", "stop_rule", "exploratory_allowed", "outcome_blind_profile")}
_SIDED = TypeAdapter(Hypothesis.model_fields["sided"].annotation)
_HYPOTHESIS_FIELD = re.compile(r"hypotheses\.(H[0-9]+)\.(sided|alpha)")
_HYPOTHESIS_ID = re.compile(r"H[0-9]+")


def shown_under_local_only(field: str, value: Json, *, locked_ids: Collection[str]) -> bool:
    """M5a 7.5 and Revision 10 (4): whether a pre-registration value may reach a Telegram card under `local_only`. True for a
    closed-set field (`multiplicity`, `stop_rule`, `exploratory_allowed`, `outcome_blind_profile`, or `hypotheses.<id>.sided`
    where <id> is in `locked_ids`, the ids of the locked pre-registration) whose value validates (strictly) as its Literal or
    bool type; for `alpha` or `hypotheses.<id>.alpha` (same <id> rule) that is null or in SHOWN_ALPHAS; and for the path
    `hypotheses` holding a non-empty list of ids. False for every other path (a bare `sided`, an unknown id), because a free
    float or string can carry a data value. A str `locked_ids` is a TypeError (`in` on a str is a substring test)."""
    if isinstance(locked_ids, str):
        raise TypeError("locked_ids is a collection of hypothesis ids, not a str")
    if field == "hypotheses":                      # the id sequence of a reorder (see _flat): ids hold no data value
        return isinstance(value, list) and bool(value) and all(isinstance(v, str) and _HYPOTHESIS_ID.fullmatch(v) for v in value)
    hit = _HYPOTHESIS_FIELD.fullmatch(field)
    if hit:
        if hit.group(1) not in locked_ids:
            return False
        field = hit.group(2)
    elif field == "sided":
        return False
    if field == "alpha":
        return value is None or (not isinstance(value, bool) and isinstance(value, int | float) and value in SHOWN_ALPHAS)
    adapter = _SIDED if hit else _CLOSED.get(field)
    if adapter is None:
        return False
    try:
        adapter.validate_python(value, strict=True)
    except ValidationError:
        return False
    return True


def _flat(prereg: Preregistration | None, other: Preregistration | None) -> dict[str, Json]:
    """The changeable paths of a pre-registration: one per top-level field, per `locked` key and, for a hypothesis the other
    side also has, per field (`hypotheses.<id>.<field>`); a hypothesis only this side has is one path; and `hypotheses`, the id
    sequence, whenever the two sides' sequences differ (so a reorder shows, next to an added or removed id too)."""
    if prereg is None:
        return {}
    ids = [h.id for h in prereg.hypotheses]
    other_ids = [h.id for h in other.hypotheses] if other is not None else []
    both = set(other_ids)
    flat: dict[str, Json] = {}
    if ids != other_ids:                           # ids are unique (ir.py), so a reorder would otherwise diff to nothing
        flat["hypotheses"] = ids
    for name, value in prereg.model_dump(mode="json").items():
        if name == "locked":
            flat.update({f"locked.{k}": v for k, v in value.items()})
        elif name == "hypotheses":
            for h in value:
                if h["id"] in both:
                    flat.update({f"hypotheses.{h['id']}.{k}": v for k, v in h.items() if k != "id"})
                else:
                    flat[f"hypotheses.{h['id']}"] = h
        else:
            flat[name] = value
    return flat


def prereg_diff(locked: Preregistration | None, proposed: Preregistration | None, *, limit: int | None = 20,
                withhold: bool = False) -> str:
    """M5a 10.3: one line per changed path, `<path>: <locked json> -> <proposed json>`, sorted, at most `limit` lines and then
    `… <n> more` (`limit=None` gives all). `withhold` prints a side as `withheld` unless `shown_under_local_only` (with the
    locked side's hypothesis ids)."""
    a, b = _flat(locked, proposed), _flat(proposed, locked)
    locked_ids = {h.id for h in locked.hypotheses} if locked is not None else set()
    lines = []
    for path in sorted({*a, *b}):
        x, y = a.get(path), b.get(path)
        if x == y:
            continue
        side = [json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                if not withhold or shown_under_local_only(path, v, locked_ids=locked_ids) else "withheld" for v in (x, y)]
        lines.append(f"{path}: {side[0]} -> {side[1]}")
    if limit is not None and len(lines) > limit:
        lines = [*lines[:limit], f"… {len(lines) - limit} more"]
    return "\n".join(lines)


def report_prompt(verdict: GroundingVerdict) -> str:
    """M5a 10.4: the report gate's one-line prompt. When the grounding pass found a hidden conflict or an unstated banner (M6
    §3.4, M6-D47), both counts follow the citations, so the gate says why it did not auto-approve; otherwise the line is as
    before."""
    def n(name: str) -> int:
        return sum(len(getattr(r, name)) for r in verdict.reports)
    hidden, unstated = n("conflicts_hidden"), n("banners_unstated")
    evidence = f", {hidden} conflicts hidden, {unstated} banners unstated" if hidden or unstated else ""
    return (f"Report: {n('untraced')} numbers cut, {n('unsupported')} claims unsupported, {n('unjudged')} unjudged, "
            f"{n('citations_unresolved')} citations unresolved{evidence}; status {verdict.status}")


def lock_revision(plan: PlanRevision, facts: Sequence[Fact], *, revision: int) -> PlanRevision:
    """A copy of `plan` with every whole `$steps.<...>` string of the pre-registration replaced by the fact value at that path,
    `revision=revision`, `parent_revision=plan.revision` and `reason="preregistration locked"`. `KeyError(<the string as
    written>)` when no fact has that path; M1's model validators run (holdout_fingerprint's SHA256 check among them), so a value
    of the wrong shape is a `ValidationError`. Strings are resolved in sorted-key order, so the first error does not depend on
    dict order."""
    values = {(f.step_id, f.output): f.value for f in facts}

    def resolve(ref: str) -> Json:
        segments = ref.removeprefix("$steps.").split(".")
        hits = []
        for (sid, output), value in values.items():
            head = [*sid.split("."), output]
            if segments[:len(head)] == head:
                hits.append((head, value))
        if len(hits) > 1:
            raise ValueError(f"{ref} matches the facts of more than one step: no step id may be a dot-prefix of another (V002)")
        if not hits:
            raise KeyError(ref)
        head, node = hits[0]
        for segment in segments[len(head):]:
            if not isinstance(node, Mapping) or segment not in node:
                raise KeyError(ref)
            node = node[segment]
        return node

    def replace(node: Any) -> Any:
        if isinstance(node, str):
            return resolve(node) if STEPS_REF.fullmatch(node) else node
        if isinstance(node, Mapping):
            return {key: replace(node[key]) for key in sorted(node)}
        if isinstance(node, list | tuple):
            return [replace(item) for item in node]
        return node

    data = plan.model_dump()
    if data["preregistration"] is not None:
        data["preregistration"] = replace(data["preregistration"])
    data.update(revision=revision, parent_revision=plan.revision, reason=LOCK_REASON)
    return PlanRevision.model_validate(data)


# --- the reference bookkeeping ----------------------------------------------------------------------------------------------


def _rebuild(state: RunState, **changes: Any) -> RunState:
    return RunState(**{**dict(state), **changes})


def _with_step(state: RunState, step_id: str, attempts: Sequence[Attempt]) -> RunState:
    steps = [s for s in state.steps if s.step_id != step_id]
    steps.append(StepState(step_id=step_id, attempts=tuple(sorted(attempts, key=lambda a: a.attempt))))
    return _rebuild(state, steps=tuple(sorted(steps, key=lambda s: s.step_id)))


def _attempts(state: RunState, step_id: str) -> tuple[Attempt, ...]:
    return next((s.attempts for s in state.steps if s.step_id == step_id), ())


def _live_attempt(state: RunState, step_id: str, attempt: int) -> Attempt:
    found = next((a for a in _attempts(state, step_id) if a.attempt == attempt), None)
    if found is None:
        raise ValueError(f"the state has no attempt {attempt} of step {step_id}")
    if found.status not in LIVE:
        raise ValueError(f"attempt {attempt} of step {step_id} is {found.status}, not live")
    return found


def _replace_attempt(state: RunState, step_id: str, new: Attempt) -> RunState:
    return _with_step(state, step_id, [new if a.attempt == new.attempt else a for a in _attempts(state, step_id)])


def _add_attempt(state: RunState, step_id: str, new: Attempt) -> RunState:
    return _with_step(state, step_id, [*_attempts(state, step_id), new])


def _set_facts(state: RunState, step_id: str, values: Mapping[str, Json]) -> tuple[Fact, ...]:
    """`state.facts` with `Fact(step_id, o, value)` for each entry of `values`, replacing any fact of that (step_id, o): one fact
    per (step, output), sorted."""
    known = {(f.step_id, f.output): f for f in state.facts}
    for output, value in values.items():
        known[(step_id, output)] = Fact(step_id=step_id, output=output, value=value)
    return tuple(known[k] for k in sorted(known))


def _plan_step(plan: PlanRevision, step_id: str) -> Step:
    step = next((s for s in plan.steps if s.id == step_id), None)
    if step is None:
        raise ValueError(f"the plan has no step {step_id!r}")
    return step


_CANCEL_FAILURE: dict[str, Failure] = {"superseded": "superseded", "drained": "drained", "run_failed": "cancelled"}


def apply_action(plan: PlanRevision, state: RunState, action: Action) -> RunState:
    """Section 6.4's reference bookkeeping of one action, for tests and M8's simulation (M3-7 is the real applier). StartStep adds
    a running attempt, or a waiting_gate one for a gate-kind step (resume: no change); CancelAttempt cancels a live attempt;
    OpenGate adds an open gate with deadline now + timeout_s; ExpireGate expires an open gate with its default; the Mark actions
    add their row (a degraded row gets one OutputRef per non-optional output o, the digest of {"degradation", "step_id",
    "output"}, and that body as its Fact for each o that late_bound_reads(plan) lists, replacing an older fact of o); AskOwner
    adds an open question; RequestReplan sets replan_pending; LockPreregistration sets locked (when None) and the next revision.
    ReadyStep and the terminal actions change nothing."""
    kind = action.kind
    if kind in ("ready_step", "complete_run", "fail_run"):
        return state
    if kind == "start_step":
        if action.resume:
            return state
        status = "waiting_gate" if _plan_step(plan, action.step_id).kind == "gate" else "running"
        return _add_attempt(state, action.step_id, Attempt(revision=action.revision, attempt=action.attempt, status=status,
                                                           step_key=action.step_key, resource=action.resource))
    if kind == "cancel_attempt":
        live = _live_attempt(state, action.step_id, action.attempt)
        if live.revision != action.revision:
            raise ValueError(f"attempt {action.attempt} of step {action.step_id} is of revision {live.revision}, not "
                             f"{action.revision}")
        cancelled = Attempt(**{**dict(live), "status": "cancelled", "failure": _CANCEL_FAILURE[action.reason]})
        return _replace_attempt(state, action.step_id, cancelled)
    if kind == "open_gate":
        deadline = None if action.timeout_s is None else state.now + timedelta(seconds=action.timeout_s)
        opened = GateState(gate_id=action.gate_id, kind=action.gate_kind, step_id=action.step_id, status="open",
                           deadline_at=deadline)
        return _rebuild(state, gates=tuple(sorted((*state.gates, opened), key=lambda g: g.gate_id)))
    if kind == "expire_gate":
        old = next((g for g in state.gates if g.gate_id == action.gate_id), None)
        if old is None or old.status != "open":
            raise ValueError(f"gate {action.gate_id} is {'absent' if old is None else old.status}, not open")
        decision = GateDecision(gate_id=old.gate_id, action=action.action, decided_by="timeout",
                                payload_sha256=digest({"gate_id": old.gate_id}))
        expired = GateState(gate_id=old.gate_id, kind=old.kind, step_id=old.step_id, status="expired",
                            deadline_at=old.deadline_at, decision=decision)
        return _rebuild(state, gates=tuple(expired if g.gate_id == old.gate_id else g for g in state.gates))
    if kind in ("mark_succeeded", "mark_skipped", "mark_degraded"):
        row: dict[str, Any] = {"revision": action.revision, "attempt": action.attempt, "step_key": action.step_key,
                               "resource": action.resource}
        bodies: dict[str, Json] = {}
        if kind == "mark_succeeded":
            row.update(status="succeeded", outputs=action.outputs)
        elif kind == "mark_skipped":
            row.update(status="skipped")
        else:
            bodies = {o.name: {"degradation": action.degradation, "step_id": action.step_id, "output": o.name}
                      for o in _plan_step(plan, action.step_id).outputs if not o.optional}
            row.update(status="degraded", degradation=action.degradation,
                       outputs=tuple(OutputRef(name=o, sha256=digest(body)) for o, body in sorted(bodies.items())))
        state = _add_attempt(state, action.step_id, Attempt(**row))
        if not bodies:
            return state
        reads = late_bound_reads(plan)
        late = {o: body for o, body in bodies.items() if (action.step_id, o) in reads}
        return _rebuild(state, facts=_set_facts(state, action.step_id, late))
    if kind == "ask_owner":
        asked = QuestionState(question_id=action.question_id, status="open")
        return _rebuild(state, questions=tuple(sorted((*state.questions, asked), key=lambda q: q.question_id)))
    if kind == "request_replan":
        return _rebuild(state, replan_pending=True)
    if kind == "lock_preregistration":
        locked = state.locked
        if locked is None:
            locked = lock_revision(plan, state.facts, revision=action.revision + 1).preregistration
        return _rebuild(state, revision=action.revision + 1, locked=locked)
    raise ValueError(f"unknown action kind {kind!r}")


def finish_attempt(state: RunState, step_id: str, attempt: int, *, status: AttemptStatus,
                   outputs: Sequence[OutputRef] = (), failure: Failure | None = None,
                   degradation: str | None = None, facts: Mapping[str, Json] = {}) -> RunState:  # noqa: B006 - never mutated
    """A test and simulation helper: ends a live attempt with `status`, records `Fact(step_id, o, value)` for each entry of
    `facts` (replacing an older fact of the same output) and, for a success, `MemoEntry(step_key, substrate_ref(...), outputs)`
    unless the memo already holds that step key from this run (a fork ancestor's entry is replaced: the nearest run wins,
    section 6.1), as M3-7 builds the memo from succeeded attempts (section 6.5). apply_action's
    MarkSucceeded adds no fact, so a test that brings back, through the memo, an attempt whose fact a later attempt replaced
    sets that fact again (M3-7 reads it from the bytes)."""
    live = _live_attempt(state, step_id, attempt)
    ended = Attempt(revision=live.revision, attempt=live.attempt, status=status, step_key=live.step_key, resource=live.resource,
                    outputs=tuple(sorted(outputs, key=lambda o: o.name)), failure=failure, degradation=degradation)
    state = _replace_attempt(state, step_id, ended)
    memo = state.memo
    own = f"{state.run_id}:"
    if status == "succeeded" and not any(m.step_key == ended.step_key and m.source_ref.startswith(own) for m in memo):
        entry = MemoEntry(step_key=ended.step_key, source_ref=substrate_ref(state.run_id, ended.revision, step_id, ended.attempt),
                          outputs=ended.outputs)
        memo = tuple(sorted((*(m for m in memo if m.step_key != ended.step_key), entry), key=lambda m: m.step_key))
    return _rebuild(state, facts=_set_facts(state, step_id, facts), memo=memo)
