"""The Agent Studio's presence models (docs/AGENT_STUDIO.md section 6; docs/contracts/M7.md section 9.1; M7-8).

Contract:
- The aliases and classes below are AGENT_STUDIO.md:198-279's block as written, then section 9.1's new models: the same
  names, fields, annotations and defaults (`tests/studio/test_models.py` compares this module with both blocks). Section
  9.1's amendment: `StudioSnapshot.cursor: str = ""` replaces `cursor: int` (M7-D21); it is the service's opaque
  `<epoch>.<n>`, never `core.events.id`, and the pure `project()` leaves it "".
- `StudioScope` is the one class neither block spells out: its two fields are AGENT_STUDIO.md:273's comment.
- Every model is a `plan.ir.Frozen` (frozen, `extra="forbid"`, NFC).
- Each model has `contracts/schemas/studio_<snake name>.v1.json` and a golden `contracts/golden/studio_<snake name>.v1.json`,
  written and compared by `tests/studio/test_models.py` (ADR-0007).
- `Activity.note` is None for a run whose effective policy is `local_only` (section 4's "studio activity notes" row). The
  model only has the nullable field: the projector and the service decide.
- `StudioDelta`'s validator: exactly the field of its kind is set.

Pure: no I/O, no clock, no randomness."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, model_validator

from ds_agents.plan.ir import AgentId, ArtifactKind, Frozen, Json, RunIdStr, Tier

__all__ = [
    "Activity", "AgentPresence", "ArtifactChip", "Flag", "Keyframe", "PresenceState", "RunChip", "StationId",
    "StationState", "StudioDelta", "StudioPoll", "StudioScope", "StudioSnapshot", "StudioTimeline", "Transient"]

PresenceState = Literal["waiting_owner", "blocked", "paused", "handing_off", "reviewing", "working",
                        "thinking", "queued", "waiting", "done", "idle"]          # precedence order
StationId = Literal["door", "dag_board", "vault", "window", "kernels", "ledger", "clock", "outbox", "owner"]


class Activity(Frozen):
    run_id: str
    run_tag: str                          # "A", "B" ... within the scope; the title in single-run scope
    step_id: str | None                   # None for run phases (classify, plan draft)
    title: str                            # Step.title or the phase label
    state: PresenceState
    since: datetime                       # ts of the event that entered this state (database clock)
    desk: str | None = None               # Step.desk, e.g. "analyst.stats"
    tool: str | None = None               # the open tool call
    model: str | None = None              # served model of the step's latest llm.call
    note: str | None = None               # latest step.progress note (<= 140); None under local_only (section 4)
    attempt: int = 1
    reason: str | None = None             # gate:<kind> | question | by_owner | quota | <error class>
    gate_id: str | None = None
    targets: tuple[str, ...] = ()         # agents or stations: under review / waited for / receiving
    eta_p50_s: float | None = None
    eta_p80_s: float | None = None


class Flag(Frozen):
    kind: Literal["degraded", "retrying", "provider_degraded", "check_failed", "check_warned", "injection_suspect"]
    label: str
    run_id: str | None
    step_id: str | None
    since: datetime


class ArtifactChip(Frozen):
    alias: str                            # art:// alias
    kind: ArtifactKind
    run_tag: str


class AgentPresence(Frozen):
    agent: AgentId
    state: PresenceState                  # highest precedence over activities, else "idle"
    since: datetime
    activities: tuple[Activity, ...]      # precedence order, then since
    flags: tuple[Flag, ...]
    desk: tuple[ArtifactChip, ...]        # the last five artifacts it registered in scope


class Transient(Frozen):
    id: str                               # f"{event_id}:{n}", deterministic
    kind: Literal["handoff", "verdict", "delivery", "gate_decided", "envelope", "check_flag"]
    run_id: str
    source: str | None                    # AgentId or StationId
    target: str | None
    artifact_kinds: tuple[ArtifactKind, ...] = ()
    label: str
    at: datetime
    duration_ms: int


class StationState(Frozen):
    station: StationId
    state: Literal["idle", "busy", "attention", "degraded", "down"]
    label: str                            # e.g. "Kernels 2/4", "ARGUS · judging", "$0.84 / $3.00"
    detail: dict[str, Json] = {}          # kernels [{id, state, egress_host?}], ledger {used, cap},
                                          # clock {p50_s, p80_s, owner_wait}


class RunChip(Frozen):
    run_id: str
    tag: str
    title: str
    status: str
    tier: Tier
    eta_p50_s: float | None
    eta_p80_s: float | None
    usd: float
    cap_usd: float | None


class StudioScope(Frozen):                # AGENT_STUDIO.md:273; both None: every run in scope
    run_id: str | None = None
    project: str | None = None


class StudioSnapshot(Frozen):
    v: Literal[1] = 1
    at: datetime                          # the projection instant (database clock)
    cursor: str = ""                      # M7-D21: the service's <epoch>.<n>; project() leaves it ""
    scope: StudioScope                    # {run_id: str | None, project: str | None}
    agents: tuple[AgentPresence, ...]     # all seven, catalogue order
    stations: tuple[StationState, ...]
    transients: tuple[Transient, ...]     # those active at `at`
    runs: tuple[RunChip, ...]
    banners: tuple[str, ...]              # named degradations in scope


class StudioDelta(Frozen):                   # the data of every studio SSE frame but "snapshot"
    cursor: str                              # the stream position after this delta
    at: AwareDatetime
    kind: Literal["presence", "station", "transient", "run", "run_removed", "banner"]
    presence: AgentPresence | None = None    # replaces that agent's presence
    station: StationState | None = None      # replaces that station
    transient: Transient | None = None       # added; gone at at + duration_ms
    run: RunChip | None = None               # added or replaced
    run_id: RunIdStr | None = None           # run_removed
    banners: tuple[str, ...] | None = None   # banner: the whole list

    @model_validator(mode="after")
    def _of_its_kind(self) -> StudioDelta:             # exactly the field of its kind is set
        field = {"run_removed": "run_id", "banner": "banners"}.get(self.kind, self.kind)
        names = ("presence", "station", "transient", "run", "run_id", "banners")
        extra = [name for name in names if name != field and getattr(self, name) is not None]
        if getattr(self, field) is None or extra:
            raise ValueError(f"a {self.kind} delta sets {field} and nothing else; also set: {', '.join(extra) or 'none'}")
        return self


class StudioPoll(Frozen):
    cursor: str
    snapshot: StudioSnapshot | None          # set when the cursor is outside the window or from another epoch
    deltas: tuple[StudioDelta, ...]


class Keyframe(Frozen):
    at: AwareDatetime
    seq: int                                 # the run's last folded seq
    agents: tuple[AgentPresence, ...]        # changed only
    stations: tuple[StationState, ...]       # changed only
    transients: tuple[Transient, ...]        # active at `at`


class StudioTimeline(Frozen):
    run_id: RunIdStr
    start: AwareDatetime
    end: AwareDatetime
    keyframes: tuple[Keyframe, ...]
