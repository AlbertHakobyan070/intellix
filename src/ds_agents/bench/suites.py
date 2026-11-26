"""Suite manifests (docs/contracts/M8.md section 7.2; EVALUATION section 1; section 13 Q1 B for the nightly k).

Contract:
- `SuiteManifest` is 7.2's model; `SuiteManifest.model_json_schema()` is contracts/schemas/bench_suite.v1.json. Beyond 7.2's
  field types: `tier` is None exactly for `ops`; an `external` manifest is never `gating` (EVALUATION section 9: "reported,
  never gated"); a task id is listed once.
- The repository's `bench/` folder (`bench_root()`): the checkout's `bench/` in the host view, `<DS_AGENTS_HOME>/app-bench` (the
  read-only `./bench` mount, `/srv/dsa/app-bench`) in the container view (`paths().view`, section 7.4).
- `load_manifests(root)` reads every `root/suites/*.yaml` by file stem (`traps` and `traps-live` are both suite `traps`, 7.2);
  an unreadable or invalid file is `BenchSetupError("suite_invalid")`.
- `suite_tasks(manifest, root)` resolves `manifest.tasks`, in order, against `root/tasks/<suite>/*.yaml` (`models.load_tasks`,
  so a task's id, not its file name, is what matches); an id with no file of that suite is `BenchSetupError("task_missing")`
  (exit 2). Mined tasks (`private_tasks`) live outside the repository (7.9) and are resolved by the runner, not here.
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import ValidationError, model_validator

from ds_agents.bench.gates import GateId
from ds_agents.bench.models import BenchSetupError, BenchTask, load_tasks, read_yaml
from ds_agents.plan.ir import Frozen, PosInt, Tier

__all__ = ["Cadence", "SuiteManifest", "bench_root", "load_manifest", "load_manifests", "suite_tasks"]

Cadence = Literal["every_pr", "nightly", "weekly", "quarterly", "release", "continuous"]


class SuiteManifest(Frozen):
    suite: Literal["quick-qa", "single-step", "workflow", "project", "traps", "external", "ops"]
    version: PosInt
    tier: Tier | None                        # None for ops
    target_n: PosInt                         # EVALUATION section 1's "Target n" column (ops: 1, it is continuous)
    layer: Literal["hermetic", "replay", "live"]
    cadence: Cadence
    k: PosInt                                # live repetitions (EVALUATION section 7: 3; section 13 Q1 B: nightly k = 1)
    gating: bool                             # external: false (EVALUATION section 9: "reported, never gated")
    gates: tuple[GateId, ...]                # the gates of bench/gates.yaml this suite feeds
    tasks: tuple[str, ...]                   # explicit ids; a file missing on disk is a setup error (exit 2)
    private_tasks: bool = False              # quick-qa: mined tasks live under <DS_AGENTS_HOME>/bench/private (7.9)

    @model_validator(mode="after")
    def _rules(self) -> SuiteManifest:
        if (self.tier is None) != (self.suite == "ops"):
            raise ValueError("tier is None exactly for the ops suite")
        if self.suite == "external" and self.gating:
            raise ValueError("an external suite is reported, never gated")
        if len(set(self.tasks)) != len(self.tasks):
            raise ValueError("a task id is listed twice")
        return self


def bench_root() -> Path:
    from ds_agents.bench.smoke import checkout
    from ds_agents.config import paths

    p = paths()
    return p.home / "app-bench" if p.view == "container" else checkout() / "bench"


def load_manifest(path: Path) -> SuiteManifest:
    try:
        return SuiteManifest.model_validate(read_yaml(path))
    except BenchSetupError as error:
        raise BenchSetupError("suite_invalid", error.message) from None
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "manifest"
        raise BenchSetupError("suite_invalid", f"{Path(path).name}: {where}: {first['msg']}") from None


def load_manifests(root: Path) -> dict[str, SuiteManifest]:
    return {path.stem: load_manifest(path) for path in sorted(Path(root).glob("suites/*.yaml"))}


def suite_tasks(manifest: SuiteManifest, root: Path) -> tuple[BenchTask, ...]:
    tasks = {i: t for i, t in load_tasks(Path(root) / "tasks").items() if t.suite == manifest.suite}
    missing = [i for i in manifest.tasks if i not in tasks]
    if missing:
        raise BenchSetupError("task_missing", f"suite {manifest.suite}: no task file for {', '.join(missing)} under "
                                              f"bench/tasks/{manifest.suite}")
    return tuple(tasks[i] for i in manifest.tasks)
