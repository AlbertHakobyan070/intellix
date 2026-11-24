"""The recorded event logs behind the studio's golden snapshots (docs/AGENT_STUDIO.md section 12; M7-8).

Each scenario is a list of `EventRow`s (ids in commit order, `seq` per run), the plan revisions its runs name, a scope and
the event counts at which a golden snapshot is taken. Example data only: nothing here is read from a database."""
from __future__ import annotations

import itertools
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from ds_agents.events.listen import EventRow
from ds_agents.plan.ir import ArtifactContract, Budget, GatePolicy, GateSpec, InputBinding, Pins, PlanRevision, Step
from ds_agents.studio.models import StudioScope

T = datetime(2026, 11, 18, 9, 0, tzinfo=UTC)
RUN_A = "run_01JAAAAAAAAAAAAAAAAAAAAAAA"
RUN_B = "run_01JBBBBBBBBBBBBBBBBBBBBBBB"
GATE_1 = "gate_01JAAAAAAAAAAAAAAAAAAAAAAA"
GATE_2 = "gate_01JBBBBBBBBBBBBBBBBBBBBBBB"
SHA = "0" * 64
PlanIndex = dict[str, dict[int, PlanRevision]]


def alias(run: str, step: str, name: str, project: str = "demo-proj") -> str:
    return f"art://{project}/{run}/{step}/{name}"


def step(id: str, agent: str | None, kind: str = "agent_task", *, title: str | None = None, desk: str | None = None,
         inputs: tuple[str, ...] = (), outputs: tuple[tuple[str, str], ...] = (), depends_on: tuple[str, ...] = (),
         tool: str | None = None, gate: GateSpec | None = None, max_level: str = "L1") -> Step:
    return Step(id=id, title=title or id, kind=kind, agent=agent, desk=desk, tool=tool, depends_on=depends_on, gate=gate,
                inputs=tuple(InputBinding(name=source.rpartition(".")[2], source=source) for source in inputs),
                outputs=tuple(ArtifactContract(name=name, kind=kind_) for name, kind_ in outputs),
                budget=Budget(usd=1.0, tokens=1000, wall_s=60), side_effect_max=max_level)


def plan(run: str, steps: tuple[Step, ...], *, tier: str = "T2", policy: str = "cloud_ok", revision: int = 1,
         project: str = "demo-proj", usd: float = 3.0, goal: str = "goal") -> PlanRevision:
    return PlanRevision(
        run_id=run, project=project, revision=revision, parent_revision=None if revision == 1 else revision - 1,
        reason="initial", tier=tier, goal=goal, success_criteria=(), data_policy=policy,
        pins=Pins(engines_snapshot=SHA, cookbooks=(), skills=(), tables=(), images=(), seed_root=0), params={}, inputs=(),
        budgets=Budget(usd=usd, tokens=100_000, wall_s=3600), policy=GatePolicy(auto_approve_max_usd=0.0),
        preregistration=None, steps=steps)


def index(*plans: PlanRevision) -> PlanIndex:
    out: PlanIndex = defaultdict(dict)
    for revision in plans:
        out[revision.run_id][revision.revision] = revision
    return dict(out)


class Log:
    """Events as `core.append_event` would number them: `id` across runs, `seq` within one."""

    def __init__(self) -> None:
        self.rows: list[EventRow] = []
        self._ids = itertools.count(101)
        self._seqs: dict[str, int] = defaultdict(int)

    def add(self, run: str, t: float, kind: str, step_id: str | None = None, /, *, actor: str = "orchestrator", **data) -> None:
        self._seqs[run] += 1
        if "actor_" in data:                 # the data's own `actor` field (RunCreatedData)
            data["actor"] = data.pop("actor_")
        self.rows.append(EventRow(
            id=next(self._ids), run_id=run, seq=self._seqs[run], ts=T + timedelta(seconds=t), kind=kind, step_id=step_id,
            attempt=data.get("attempt"), call_seq=data.get("call_seq"), actor=actor, level="info", summary="", data=data,
            cost=None, trace_id=None, span_id=None, schema_v=1))

    def start(self, run: str, t: float, tier: str, *, title: str, project: str = "demo-proj") -> None:
        self.add(run, t, "run.created", actor="owner:1", tier=tier, origin="telegram", project_id=project, title=title,
                 actor_="owner:1")
        self.add(run, t + 2, "run.classified", tier=tier, confidence=0.9)


@dataclass(frozen=True)
class Scenario:
    name: str
    events: tuple[EventRow, ...]
    checkpoints: tuple[int, ...]            # a golden snapshot after this many events, at the latest ts among them
    plans: PlanIndex
    scope: StudioScope = StudioScope()


def _cut(log: Log, *marks: str | tuple[str, int]) -> tuple[tuple[EventRow, ...], tuple[int, ...]]:
    """The log's events and its checkpoints: after the (nth) event of each marked kind, and at the end."""
    pairs = [(m, 0) if isinstance(m, str) else m for m in marks]
    counts = [[i for i, e in enumerate(log.rows, 1) if e.kind == kind][nth] for kind, nth in pairs]
    return tuple(log.rows), (*counts, len(log.rows))


ONE_STEP = (step("stats.describe", "analyst", desk="analyst.stats", title="Describe the table",
                 outputs=(("result", "result.json"),)),)


def _t1(log: Log, run: str, t: float, *, title: str, project: str = "demo-proj") -> None:
    log.start(run, t, "T1", title=title, project=project)
    log.add(run, t + 3, "run.planned", revision=1, digest=SHA, reason="initial")
    log.add(run, t + 3, "run.started", status="running")
    log.add(run, t + 4, "step.ready", "stats.describe", revision=1, attempt=1)


def t0_question() -> Scenario:
    log = Log()
    log.start(RUN_A, 0, "T0", title="What is a p-value?")
    log.add(RUN_A, 3, "llm.call", role="chat.answer", served_model="claude-sonnet-5-5", provider="anthropic", usd=0.01)
    log.add(RUN_A, 9, "run.completed", status="completed")
    return Scenario("t0_question", *_cut(log, "run.classified"), {})


def t1_step() -> Scenario:
    log, s = Log(), "stats.describe"
    _t1(log, RUN_A, 0, title="Describe sales.csv")
    log.add(RUN_A, 5, "step.started", s, revision=1, attempt=1, resource="batch")
    log.add(RUN_A, 6, "llm.call", s, role="specialist.reason", served_model="claude-sonnet-5-5", provider="anthropic",
            usd=0.02)
    log.add(RUN_A, 7, "tool.call", s, revision=1, attempt=1, call_seq=1, tool="sandbox.exec", level="L1", args_sha256=SHA)
    log.add(RUN_A, 7, "sandbox.kernel_started", s, kernel_id="k1", profile="small", mem=1024)
    log.add(RUN_A, 8, "step.progress", s, revision=1, attempt=1, note="running a cell")
    log.add(RUN_A, 12, "tool.result", s, revision=1, attempt=1, call_seq=1, tool="sandbox.exec", status="ok",
            output_sha256=SHA)
    log.add(RUN_A, 13, "artifact.registered", s, alias=alias(RUN_A, s, "result"), sha256=SHA, kind="result.json", size=10,
            revision=1, attempt=1, previous_sha256=None)
    log.add(RUN_A, 14, "step.completed", s, revision=1, attempt=1, resource="batch", duration_ms=9000,
            outputs=[{"name": "result", "alias": alias(RUN_A, s, "result"), "sha256": SHA}])
    log.add(RUN_A, 15, "run.completed", status="completed")
    return Scenario("t1_step", *_cut(log, "tool.call", "step.completed"), index(plan(RUN_A, ONE_STEP, tier="T1")))


AB_STEPS = (
    step("data.load", "data_engineer", title="Load the experiment table", outputs=(("table", "table.parquet"),)),
    step("stats.test", "analyst", desk="analyst.stats", title="Two-sample test", inputs=("data.load.table",),
         outputs=(("result", "result.json"),)),
    step("critic.results", "critic", title="Review the results", inputs=("stats.test.result",),
         outputs=(("verdict", "result.json"),)),
    step("report.write", "reporter", title="Write the report", inputs=("stats.test.result",),
         depends_on=("critic.results",), outputs=(("report", "report.md"),)),
)


def _run_step(log: Log, run: str, t: float, s: str, output: str, kind: str) -> None:
    log.add(run, t, "step.ready", s, revision=1, attempt=1)
    log.add(run, t + 1, "step.started", s, revision=1, attempt=1, resource="batch")
    log.add(run, t + 2, "llm.call", s, role="specialist.reason", served_model="claude-sonnet-5-5", provider="anthropic",
            usd=0.05)
    log.add(run, t + 6, "artifact.registered", s, alias=alias(run, s, output), sha256=SHA, kind=kind, size=10, revision=1,
            attempt=1, previous_sha256=None)


def _complete(log: Log, run: str, t: float, s: str, output: str) -> None:
    log.add(run, t, "step.completed", s, revision=1, attempt=1, resource="batch", duration_ms=7000,
            outputs=[{"name": output, "alias": alias(run, s, output), "sha256": SHA}])


def t2_ab_test() -> Scenario:
    log = Log()
    log.start(RUN_A, 0, "T2", title="A/B test: checkout button")
    log.add(RUN_A, 8, "run.planned", revision=1, digest=SHA, reason="initial")
    log.add(RUN_A, 8, "gate.opened", gate_id=GATE_1, gate_kind="plan", revision=1, owner_attempt=None, payload_sha256=SHA,
            default_action="reject", deadline_at=None)
    log.add(RUN_A, 30, "gate.decided", actor="owner:1", gate_id=GATE_1, gate_kind="plan", action="approve",
            decided_by="owner:1", payload_sha256=SHA)
    log.add(RUN_A, 30, "plan.locked", revision=1, digest=SHA)
    log.add(RUN_A, 30, "run.started", status="running")
    _run_step(log, RUN_A, 31, "data.load", "table", "table.parquet")
    _complete(log, RUN_A, 38, "data.load", "table")
    _run_step(log, RUN_A, 38, "stats.test", "result", "result.json")
    log.add(RUN_A, 44.5, "eta.updated", p50_s=40.0, p80_s=70.0, n=12, basis="history")
    _complete(log, RUN_A, 45, "stats.test", "result")
    _run_step(log, RUN_A, 45, "critic.results", "verdict", "result.json")
    log.add(RUN_A, 52, "critic.verdict", "critic.results", revision=1, attempt=1, stage="results", status="pass", score=0.9,
            rubric="results", verdict_sha256=SHA)
    _complete(log, RUN_A, 52, "critic.results", "verdict")
    _run_step(log, RUN_A, 53, "report.write", "report", "report.md")
    _complete(log, RUN_A, 60, "report.write", "report")
    log.add(RUN_A, 61, "artifact.published", alias=alias(RUN_A, "report.write", "report"), sha256=SHA,
            published_path="reports/report.md")
    log.add(RUN_A, 62, "run.completed", status="completed")
    return Scenario("t2_ab_test", *_cut(log, "gate.opened", ("step.started", 1), ("step.started", 2), "artifact.published"),
                    index(plan(RUN_A, AB_STEPS)))


def retry_then_fail() -> Scenario:
    log, s = Log(), "stats.describe"
    _t1(log, RUN_A, 0, title="Describe sales.csv")
    log.add(RUN_A, 5, "step.started", s, revision=1, attempt=1, resource="batch")
    log.add(RUN_A, 65, "step.failed", s, revision=1, attempt=1, resource="batch", duration_ms=60000,
            error={"failure": "timeout", "message": "the cell ran out of time"})
    log.add(RUN_A, 65, "step.retry", s, revision=1, attempt=2, previous_attempt=1, failure="timeout")
    log.add(RUN_A, 66, "step.ready", s, revision=1, attempt=2)
    log.add(RUN_A, 67, "step.started", s, revision=1, attempt=2, resource="batch")
    log.add(RUN_A, 127, "step.failed", s, revision=1, attempt=2, resource="batch", duration_ms=60000,
            error={"failure": "timeout", "message": "the cell ran out of time"})
    log.add(RUN_A, 128, "run.failed", status="failed", reason="stats.describe failed: timeout")
    return Scenario("retry_then_fail", *_cut(log, "step.failed", "step.retry", ("step.failed", 1)),
                    index(plan(RUN_A, ONE_STEP, tier="T1")))


def quota_pause_resume() -> Scenario:
    log, s = Log(), "stats.describe"
    _t1(log, RUN_A, 0, title="Describe sales.csv")
    log.add(RUN_A, 5, "step.started", s, revision=1, attempt=1, resource="batch")
    log.add(RUN_A, 6, "step.quota_wait", s, revision=1, attempt=1, call_seq=1, role="specialist.reason", retry_in_s=300)
    log.add(RUN_A, 6, "run.paused_quota", status="paused_quota", reason="the provider's quota is used up")
    log.add(RUN_A, 306, "run.resumed", status="running", reason="quota_returned")
    _complete(log, RUN_A, 320, s, "result")
    log.add(RUN_A, 321, "run.completed", status="completed")
    return Scenario("quota_pause_resume", *_cut(log, "run.paused_quota", "run.resumed"),
                    index(plan(RUN_A, ONE_STEP, tier="T1")))


KNOWLEDGE_STEPS = (
    step("lit.search", "researcher", "knowledge", title="Find prior work", outputs=(("evidence", "evidence.json"),)),
    step("stats.plan", "analyst", desk="analyst.stats", title="Choose the method", inputs=("lit.search.evidence",),
         outputs=(("choice", "method_choice.json"),)),
)


def noetrix_degraded() -> Scenario:
    log, s = Log(), "lit.search"
    log.start(RUN_A, 0, "T2", title="Which test fits skewed revenue?")
    log.add(RUN_A, 8, "run.planned", revision=1, digest=SHA, reason="initial")
    log.add(RUN_A, 8, "run.started", status="running")
    log.add(RUN_A, 9, "step.ready", s, revision=1, attempt=1)
    log.add(RUN_A, 10, "step.started", s, revision=1, attempt=1, resource="batch")
    log.add(RUN_A, 11, "knowledge.route_decided", s, route="noetrix")
    log.add(RUN_A, 11, "tool.call", s, revision=1, attempt=1, call_seq=1, tool="noetrix.search", level="L0",
            args_sha256=SHA)
    log.add(RUN_A, 20, "service.degraded", service="noetrix", reason="the vault did not answer in time")
    log.add(RUN_A, 20, "tool.result", s, revision=1, attempt=1, call_seq=1, tool="noetrix.search", status="error",
            output_sha256=None)
    log.add(RUN_A, 21, "step.degraded", s, revision=1, attempt=1, degradation="no_vault_evidence")
    log.add(RUN_A, 22, "step.completed", s, revision=1, attempt=1, resource="batch", duration_ms=12000, outputs=[])
    log.add(RUN_A, 23, "step.ready", "stats.plan", revision=1, attempt=1)
    log.add(RUN_A, 40, "service.recovered", service="noetrix", reason="the vault did not answer in time")
    return Scenario("noetrix_degraded", *_cut(log, "service.degraded", "step.degraded"),
                    index(plan(RUN_A, KNOWLEDGE_STEPS)))


PUSH_STEPS = (
    step("report.publish", "reporter", title="Push the report", outputs=(("report", "report.md"),), max_level="L3",
         gate=GateSpec(when="before", kind="approve_l3", prompt="Push the report to the repository?")),)


def l3_gate_outbox() -> Scenario:
    log, s = Log(), "report.publish"
    log.start(RUN_A, 0, "T1", title="Publish the weekly report")
    log.add(RUN_A, 3, "run.planned", revision=1, digest=SHA, reason="initial")
    log.add(RUN_A, 3, "run.started", status="running")
    log.add(RUN_A, 4, "step.ready", s, revision=1, attempt=1)
    log.add(RUN_A, 4, "gate.opened", s, gate_id=GATE_2, gate_kind="approve_l3", revision=1, owner_attempt=1,
            payload_sha256=SHA, default_action="reject", deadline_at=None)
    log.add(RUN_A, 40, "gate.decided", s, actor="owner:1", gate_id=GATE_2, gate_kind="approve_l3", action="approve",
            decided_by="owner:1", payload_sha256=SHA)
    log.add(RUN_A, 41, "step.started", s, revision=1, attempt=1, resource="batch")
    log.add(RUN_A, 42, "tool.call", s, revision=1, attempt=1, call_seq=1, tool="git.push", level="L3", args_sha256=SHA)
    log.add(RUN_A, 45, "tool.result", s, revision=1, attempt=1, call_seq=1, tool="git.push", status="ok",
            output_sha256=SHA)
    log.add(RUN_A, 46, "artifact.registered", s, alias=alias(RUN_A, s, "report"), sha256=SHA, kind="report.md", size=10,
            revision=1, attempt=1, previous_sha256=None)
    _complete(log, RUN_A, 46, s, "report")
    log.add(RUN_A, 46.5, "artifact.published", alias=alias(RUN_A, s, "report"), sha256=SHA, published_path="r/report.md")
    log.add(RUN_A, 47, "run.completed", status="completed")
    return Scenario("l3_gate_outbox", *_cut(log, "gate.opened", "tool.call", "artifact.published"),
                    index(plan(RUN_A, PUSH_STEPS, tier="T1")))


def two_concurrent_runs() -> Scenario:
    log, s = Log(), "stats.describe"
    _t1(log, RUN_A, 0, title="Describe sales.csv")
    _t1(log, RUN_B, 1, title="Describe churn.csv", project="other-proj")
    log.add(RUN_A, 6, "step.started", s, revision=1, attempt=1, resource="batch")
    log.add(RUN_B, 7, "step.queued", s, revision=1, attempt=1, resource="batch", reason="per_class")
    log.add(RUN_A, 8, "tool.call", s, revision=1, attempt=1, call_seq=1, tool="sandbox.exec", level="L1", args_sha256=SHA)
    log.add(RUN_B, 9, "step.started", s, revision=1, attempt=1, resource="batch")
    log.add(RUN_B, 10, "check.warn", s, revision=1, attempt=1, check_id="stats.sample_size", detail="n is small")
    _complete(log, RUN_A, 11, s, "result")
    log.add(RUN_A, 12, "run.completed", status="completed")
    plans = index(plan(RUN_A, ONE_STEP, tier="T1"), plan(RUN_B, ONE_STEP, tier="T1", project="other-proj", usd=5.0))
    return Scenario("two_concurrent_runs", *_cut(log, ("step.started", 1), "check.warn"), plans)


SCENARIOS: dict[str, Scenario] = {s.name: s for s in (
    t0_question(), t1_step(), t2_ab_test(), retry_then_fail(), quota_pause_resume(), noetrix_degraded(), l3_gate_outbox(),
    two_concurrent_runs())}
