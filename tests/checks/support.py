"""Builders for the platform-check tests (M5-2 stage 2; docs/contracts/M5a.md 6.4 as Revision 16 amends it): a plan revision, a
step context over an in-memory CAS, the `PlatformInputs` a check reads, the real decision tables and their records, and the
planted-value filter. Hermetic: no database, no network, no model."""
from __future__ import annotations

import hashlib
import json
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ds_agents.checks.models import CheckResult, DeviationRef
from ds_agents.checks.registry import PLATFORM_CHECKS, PlatformInputs
from ds_agents.engine.program import AttemptRow
from ds_agents.events.models import OutputEntry
from ds_agents.plan.canonical import jcs
from ds_agents.plan.catalogue import Catalogue
from ds_agents.plan.ir import (
    ArtifactContract,
    Budget,
    CheckSpec,
    GatePolicy,
    InputBinding,
    MethodChoice,
    Pins,
    PlanRevision,
    Preregistration,
    Step,
)
from ds_agents.plan.tables import DecisionTable, evaluate_table, load_table
from ds_agents.policy.data_policy import DataPolicyFilter

ROOT = Path(__file__).resolve().parents[2]
RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BD"
PROJECT = "demo"
GATE = "gate_01JC000000000000000000000G"
GATE2 = "gate_01JC000000000000000000000H"
SENTINELS = ("alice@example.com", "ZQX-SENTINEL-41", "7319.8642")
EMPTY_CATALOGUE = Catalogue(cookbooks={}, packs={}, tables={}, checks={}, schema_ids=frozenset(), issues=())


class Blobs:
    """The CAS methods a check uses, in memory. `put` stores bytes as they are, a str as UTF-8 and any other value as its jcs."""

    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def put(self, value: Any) -> str:
        data = value if isinstance(value, bytes) else value.encode("utf-8") if isinstance(value, str) else jcs(value)
        sha = hashlib.sha256(data).hexdigest()
        self.data[sha] = data
        return sha

    async def put_bytes(self, data: bytes) -> str:
        return self.put(data)

    async def get_bytes(self, sha256: str) -> bytes:
        return self.data[sha256]


def alias(step_id: str, name: str) -> str:
    return f"art://{PROJECT}/{RUN}/{step_id}/{name}"


def out(name: str, kind: str, *, optional: bool = False) -> ArtifactContract:
    return ArtifactContract(name=name, kind=kind, optional=optional)


def make_step(step_id: str, *, kind: str = "agent_task", tool: str | None = None, args: dict[str, Any] | None = None,
              inputs: tuple[tuple[str, str], ...] = (), outputs: tuple[ArtifactContract, ...] = (),
              confirmatory: bool = False) -> Step:
    return Step(id=step_id, title=step_id, kind=kind, agent=None if kind == "tool" else "analyst", tool=tool, args=args or {},
                inputs=tuple(InputBinding(name=n, source=s) for n, s in inputs), outputs=outputs, confirmatory=confirmatory,
                budget=Budget(usd=0.1, tokens=1000, wall_s=60))


def make_plan(steps: list[Step], *, prereg: Preregistration | None = None, params: dict[str, Any] | None = None,
              skills: tuple[tuple[str, str], ...] = (), tables: tuple[tuple[str, str], ...] = ()) -> PlanRevision:
    return PlanRevision(run_id=RUN, project=PROJECT, revision=1, parent_revision=None, reason="test", tier="T2", goal="g",
                        success_criteria=(), data_policy="cloud_ok",
                        pins=Pins(engines_snapshot="0" * 64, cookbooks=(), skills=tuple(sorted(skills)),
                                  tables=tuple(sorted(tables)), images=(), seed_root=1),
                        params=params or {}, inputs=(), budgets=Budget(usd=1, tokens=10_000, wall_s=600),
                        policy=GatePolicy(auto_approve_max_usd=0), preregistration=prereg, steps=tuple(steps))


class Fixture:
    """One step under check: its plan, its context and the CAS. `produce` records an upstream attempt's outputs, `written`
    stores the checked step's own outputs, and `inputs` builds what the runner hands a platform check."""

    def __init__(self, plan: PlanRevision, step_id: str, *, request: str = "") -> None:
        self.plan, self.blobs, self.attempts = plan, Blobs(), []
        self.step = next(s for s in plan.steps if s.id == step_id)
        self.request = {"text": request}

    def produce(self, step_id: str, **outputs: Any) -> None:
        entries = tuple(OutputEntry(name=n, alias=alias(step_id, n), sha256=self.blobs.put(v)) for n, v in outputs.items())
        self.attempts.append(AttemptRow(revision=1, step_id=step_id, attempt=1, status="succeeded", step_key="5" * 64,
                                        resource="batch", substrate_ref="ref", outputs=entries, error=None, started_at=None,
                                        finished_at=None))

    def written(self, **outputs: Any) -> tuple[OutputEntry, ...]:
        return tuple(OutputEntry(name=n, alias=alias(self.step.id, n), sha256=self.blobs.put(v)) for n, v in outputs.items())

    @property
    def ctx(self) -> Any:
        run = SimpleNamespace(run_id=RUN, attempts=tuple(self.attempts), request=self.request, data_policy=self.plan.data_policy)
        return SimpleNamespace(run=run, plan=self.plan, step=self.step, attempt=1, blobs=self.blobs)

    def inputs(self, check_id: str, args: dict[str, Any] | None = None, *, outputs: tuple[OutputEntry, ...] = (),
               claims: tuple = (), deviations: tuple[DeviationRef, ...] = (), catalogue: Catalogue | None = None,
               tool_results: tuple[tuple[str, str], ...] | None = None, resolved: dict[str, Any] | None = None) -> PlatformInputs:
        """`resolved` is what the runner's resolution gives (rulings 11 and 12); by default the args as written."""
        return PlatformInputs(spec=CheckSpec(id=check_id, args=args or {}), ctx=self.ctx, outputs=tuple(outputs),
                              claims=tuple(claims), deviations=tuple(deviations),
                              args=dict(args or {}) if resolved is None else dict(resolved),
                              catalogue=catalogue or EMPTY_CATALOGUE, tool_results=tool_results)

    async def run(self, check_id: str, args: dict[str, Any] | None = None, **kw: Any) -> CheckResult:
        return await PLATFORM_CHECKS[check_id](self.inputs(check_id, args, **kw))


def dev(field: str, proposed: Any, gate: str = GATE) -> DeviationRef:
    return DeviationRef(gate_id=gate, field=field, decision="approved", proposed=proposed)


@cache
def table(pack: str, key: str) -> DecisionTable:
    return load_table(ROOT / f"skills/{pack}/tables/{key}", root=ROOT, pack=pack)


# rule -> (outcome type, groups, paired, n_min, skew_severe): inputs that reach the row of test_selector.csv (record() asserts it)
TEST_ROWS = {"cont1": ("continuous", 1, False, 50, False), "ord_tie": ("ordinal", 1, False, 50, False),
             "contk": ("continuous", 3, False, 50, False), "ord2": ("ordinal", 2, False, 50, False),
             "default": ("multivariate", 2, False, 50, False), "count": ("count", 2, False, 50, False),
             "cont2_tiny_skew": ("continuous", 2, False, 5, True), "ord2_small": ("ordinal", 2, False, 5, False),
             "bin_tie": ("binary", 1, False, 50, False), "cont2": ("continuous", 2, False, 50, False),
             "cont2_paired": ("continuous", 2, True, 12, False)}


def selector_record(rule: str, chosen: str | None = None, *, resolved: bool = False) -> dict[str, Any]:
    """`evaluate_table`'s record of `rule` completed to a valid `MethodChoice`, as docs/contracts/evidence/M5a-rev16/
    run_rev16_checks.py builds it: M3a's T1 shape (a tie keeps `selected.test` `tie`), or `resolved`'s (it holds `chosen`)."""
    kind, groups, paired, n_min, skew = TEST_ROWS[rule]
    given = {"profile": {"outcome": {"type": kind}, "n_min": n_min, "skew_severe": skew, "min_expected_count": 10},
             "design": {"groups": groups, "paired": paired}}
    record = evaluate_table(table("stats.test_selection", "test_selector.csv"), given)
    assert record["rule_id"] == rule, (rule, record["rule_id"])
    record.update(choice_id="ht.select:test_selector.csv", inputs=given, decided_by="owner" if chosen else "table", chosen=chosen)
    if resolved:
        record["selected"] = {**record["selected"], "test": chosen}
    return MethodChoice.model_validate(record).model_dump(mode="json")


def plain(value: Any) -> Any:
    """A `details` value as its JSON reads back: `CheckResult` keeps a Json array as a tuple, and the tests write lists."""
    return json.loads(json.dumps(value))


def shown(result: CheckResult) -> str:
    """The text a prompt sees of `result` under `cloud_ok`: the runtime's `checks.run` filter over the stored blob's jcs."""
    return DataPolicyFilter().filter_text(jcs(result.model_dump(mode="json")).decode("utf-8"), data_policy="cloud_ok",
                                          source="checks.run")


def leaks(result: CheckResult) -> list[str]:
    text = shown(result)
    return [s for s in SENTINELS if s in text]
