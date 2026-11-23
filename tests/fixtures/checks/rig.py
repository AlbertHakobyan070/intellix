"""The checks runner's test rig (M5-2; docs/contracts/M5a.md 6.2 and 6.3, Revision 16's M5-2 N4, N5 and S4): the fixture pack's
content root, a fake `KernelChecks`, and the split-step plans of Revisions 6 and 7. Hermetic: no kernel, no database, no model."""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from ds_agents.checks.binds import resolve_binds
from ds_agents.checks.models import CheckResult
from ds_agents.plan.catalogue import Catalogue, load_catalogue
from tests.checks.support import Fixture, make_plan, make_step, out

HERE = Path(__file__).resolve().parent
PACK = "ml.validation_design"
# the split step's upstream steps: the platform-built profile and method record, and their agent-written twins
UPSTREAM = {
    "ml.profile": ("tool", "profiler.profile", "profile", "profile.json"),
    "ml.profile_agent": ("agent_task", None, "profile", "profile.json"),
    "ml.cv_select": ("tool", "tables.evaluate", "cv_choice", "method_choice.json"),
    "ml.cv_agent": ("agent_task", None, "cv_choice", "method_choice.json"),
    "ml.feature_agent": ("agent_task", None, "label_time", "result.json"),
}


def content(root: Path, edits: dict[str, str] | None = None) -> Catalogue:
    """The fixture pack under `root/skills`, each `old -> new` of `edits` applied once to its checks.yaml, loaded whole."""
    shutil.copytree(HERE / "skills", root / "skills", dirs_exist_ok=True)
    for name in ("cookbooks", "contracts"):
        (root / name).mkdir(parents=True, exist_ok=True)
    path = root / "skills" / PACK / "checks" / "checks.yaml"
    text = path.read_text(encoding="utf-8")
    for old, new in (edits or {}).items():
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    path.write_text(text, encoding="utf-8", newline="\n")
    catalogue = load_catalogue(root)
    assert catalogue.issues == (), catalogue.issues
    return catalogue


def split(pin: str | None, **inputs: str) -> Fixture:
    """The split step `ml.split` (outputs `split_spec` and `holdout_keys`, Revision 7) of a plan that pins the fixture pack at
    `pin` (None: no pin). Each keyword is an input of the step, by the upstream step that produces it (`UPSTREAM`), e.g.
    `profile="ml.profile"` (platform-built) or `cv_choice="ml.cv_agent"` (agent-written, Revision 6)."""
    upstream = [make_step(sid, kind=kind, tool=tool, outputs=(out(name, kind_),)) for sid, (kind, tool, name, kind_)
                in UPSTREAM.items()]
    bound = tuple((name, f"{sid}.{UPSTREAM[sid][2]}") for name, sid in inputs.items())
    step = make_step("ml.split", inputs=bound, outputs=(out("split_spec", "spec.json"), out("holdout_keys", "result.json"),
                                                       out("result", "result.json"), out("rows", "dataset.tabular")))
    return Fixture(make_plan([*upstream, step], skills=() if pin is None else ((PACK, pin),)), "ml.split")


class FakeKernel:
    """A fake `KernelChecks` (6.3), as M5b's `SandboxChecks` will stand: it records each call's check ids, resolves each entry's
    bindings through `resolve_binds` (N5), over the `outputs` it is given and `{**entry.args, **spec.args}`, and returns
    `returns[spec.id]` when given (a `CheckResult`, or a tuple of them), else its own verdict: `leak.temporal_split` fails when a
    train time is at or after the first test time, and every other check passes."""

    def __init__(self, *, outputs: tuple = (), returns: dict[str, Any] | None = None) -> None:
        self.outputs, self.returns = tuple(outputs), dict(returns or {})
        self.calls: list[tuple[str, ...]] = []
        self.binds: dict[str, dict] = {}
        self.received: list[tuple[Any, Any]] = []

    async def run(self, entries: Any, *, ctx: Any, calls: Any, outputs: tuple = (),
                  args: Any = None) -> tuple[CheckResult, ...]:
        self.received.append((outputs, args))
        self.calls.append(tuple(spec.id for spec, _, _ in entries))
        results: list[CheckResult] = []
        for spec, entry, _pack in entries:
            if spec.id in self.returns:
                given = self.returns[spec.id]
                results.extend(given if isinstance(given, tuple) else (given,))
                continue
            binds = self.binds[spec.id] = await resolve_binds(spec, entry, ctx=ctx, outputs=self.outputs,
                                                              args={**entry.args, **spec.args})
            overlap = spec.id == "leak.temporal_split" and max(binds["train_times"]) >= min(binds["test_times"])
            results.append(CheckResult(check_id=spec.id, status="fail" if overlap else "pass",
                                       message="train and test times overlap" if overlap else "no leakage"))
        return tuple(results)
