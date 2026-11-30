"""The hermetic gates in one run (ADR-0019 C1 item 3; docs/contracts/M8.md 8.1, 21.2 and 22.4): `dsa bench hermetic`.

Contract:
- `run(root, *, without_pg)` applies every gate of `bench/gates.yaml` whose layers hold `hermetic` and returns a
  `GateReport(layer="hermetic")`; `exit_of(report, *, without_pg)` is `gates.exit_code` with `replay_goldens` allowed to be
  `not_run` only under `--without-pg` (21.2 item 1: the Mac job has no Postgres).
- `cookbook_goldens` and `plan_determinism` come from one child round per `hash_seeds` entry (`python -m ds_agents.bench.hermetic
  <root>` with `PYTHONHASHSEED` set): the child runs `dsa cookbook test`'s pure half (`cli_cookbook.run_pure`, which also compiles
  each golden `COMPILES` times in-process and asserts one digest) for every `stable` cookbook of the catalogue (a draft is never
  run: the owner's ruling of 2026-12-01, L-167; a cookbook that does not load still fails). `cookbook_goldens` passes
  when every golden passed in every round and every cookbook could be tested (a cookbook that does not load, lists no goldens or
  is refused counts as a failure, never skipped); `plan_determinism` passes when each golden's digest is the same in every round.
- `security_injection` runs the gate's files under pytest in a child; any non-zero exit (a missing file included) fails.
- `trap_recall` scores `bench/tasks/traps` with the hermetic observer (the `smoke --suite traps --hermetic` path, nothing
  written) and applies `gates.trap_recall_gate`; an unreadable input (`held_out.txt` absent, content invalid) is
  `fail(missing_input)`, its code and message on stderr.
- `replay_goldens` needs Postgres. Under `--without-pg`, or with no `DSA_TEST_PG_URL`, it is `not_run(pg_unavailable)`, never a
  pass. With a database, the replay runner and its `bench/replays` fixtures are not built: it is `fail(missing_input)`.
- A child round that cannot be run or read is `BenchSetupError("hermetic_child_failed")`, not a verdict.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from ds_agents.bench import gates, smoke
from ds_agents.bench import traps as t
from ds_agents.bench.models import BenchSetupError, held_out

__all__ = ["exit_of", "run"]

Goldens = dict[str, dict[str, tuple[str, str | None]]]       # cookbook id -> golden -> (status, digest)
CHILD_WALL_S = 1800


def _child_main(root: Path) -> int:
    from ds_agents.cli_cookbook import CookbookTestError, run_pure
    from ds_agents.plan.catalogue import load_catalogue
    from ds_agents.plan.content import ContentError

    out: dict[str, dict[str, list]] = {}
    errors: dict[str, str] = {}
    try:
        catalogue = load_catalogue(root)
    except ContentError as error:
        errors["catalogue"] = f"content_invalid: {error}"
        catalogue = None
    for issue in catalogue.issues if catalogue else ():
        if issue.path.startswith("cookbooks/"):
            errors[issue.path] = f"{issue.code}: {issue.message}"
    stable = sorted(cid for cid, cb in catalogue.cookbooks.items() if cb.spec.status == "stable") if catalogue else []
    for cookbook_id in stable:
        try:
            reports = run_pure(root, cookbook_id, checkout=root)
        except CookbookTestError as error:
            errors[cookbook_id] = f"{error.code}: {error.message}"
        except ContentError as error:
            errors[cookbook_id] = f"content_invalid: {error}"
        else:
            out[cookbook_id] = {r.golden: [r.status, r.digest] for r in reports}
    sys.stdout.write(json.dumps({"goldens": out, "errors": errors}, sort_keys=True))
    return 0


def _child(root: Path, seed: int) -> tuple[Goldens, dict[str, str]]:
    env = {**os.environ, "PYTHONHASHSEED": str(seed)}
    try:
        done = subprocess.run([sys.executable, "-m", "ds_agents.bench.hermetic", str(root)], cwd=root, env=env,
                              capture_output=True, text=True, timeout=CHILD_WALL_S, encoding="utf-8")
        if done.returncode != 0:
            raise BenchSetupError("hermetic_child_failed", f"seed {seed}: exit {done.returncode}: {done.stderr[-300:]}")
        data = json.loads(done.stdout)
        return {c: {g: (v[0], v[1]) for g, v in gs.items()} for c, gs in data["goldens"].items()}, dict(data["errors"])
    except (subprocess.TimeoutExpired, json.JSONDecodeError, KeyError, TypeError, IndexError) as error:
        raise BenchSetupError("hermetic_child_failed", f"seed {seed}: {type(error).__name__}") from None


def _pytest(root: Path, files: tuple[str, ...], *, pg: bool) -> int:
    marks = "not live and not kernel and not posix and not ui and not e2e" + ("" if pg else " and not pg")
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", marks, *files], cwd=root,
                          timeout=CHILD_WALL_S).returncode


def _trap_counts(root: Path) -> tuple[int, int]:
    """(k scored, n counted) of the hermetic trap rows; `BenchSetupError` when the inputs cannot be read."""
    from ds_agents.cli_cookbook import CookbookTestError
    from ds_agents.plan.content import ContentError

    traps_dir = root / "bench" / "tasks" / "traps"
    held = held_out(traps_dir / "held_out.txt")
    tasks = smoke._trap_tasks(traps_dir)
    try:
        observer = t.Observer(root)
        observer.catalogue()
    except (CookbookTestError, ContentError) as error:
        raise BenchSetupError("content_invalid", str(error)) from None
    outcomes = t.score_rows(tasks, rows=set(t.ROWS), held_out=held, cut=smoke.smoke_config(root)["cookbook_cut"],
                            known=observer.known, observe=observer)
    rec = t.recall(outcomes)
    return rec.k, rec.n


def _r(gate: str, ok: bool, reason: str, **numbers: float | int) -> gates.GateResult:
    return gates._r(gate, "pass" if ok else "fail", None if ok else reason, **numbers)


def run(root: Path, *, without_pg: bool) -> gates.GateReport:
    root = Path(root)
    spec = gates.load_gates(root / "bench" / "gates.yaml")
    rounds = [_child(root, seed) for seed in spec.plan_determinism.hash_seeds]
    results = []

    errors = {k: v for _, errs in rounds for k, v in errs.items()}
    cells = {(c, g): [r[0].get(c, {}).get(g, ("fail", None)) for r in rounds] for c in rounds[0][0] for g in rounds[0][0][c]}
    bad = [f"{c}.{g}" for (c, g), seen in cells.items() if any(s != "pass" for s, _ in seen)]
    total = len(cells) + len(errors)
    failing = len(bad) + len(errors)
    first = next(iter(errors.items()), None)
    why = f"{first[0]}: {first[1].split(':')[0]}" if first else (bad[0] if bad else "no cookbook goldens found")
    ok = total > 0 and (total - failing) / total >= spec.cookbook_goldens.min_share
    results.append(_r("cookbook_goldens", ok, why, goldens=total, failing=failing))

    unstable = [f"{c}.{g}" for (c, g), seen in cells.items() if len({d for _, d in seen}) != 1 or seen[0][1] is None]
    results.append(_r("plan_determinism", bool(cells) and not unstable, unstable[0] if unstable else "no goldens compiled",
                      goldens=len(cells), unstable=len(unstable), seeds=len(rounds)))

    results.append(_r("security_injection", _pytest(root, spec.security_injection.files, pg=False) == 0, "pytest_failed"))

    try:
        results.append(gates.trap_recall_gate(*_trap_counts(root), spec))
    except BenchSetupError as error:
        print(f"trap_recall: {error.code}: {error.message}", file=sys.stderr)
        results.append(gates._r("trap_recall", "fail", "missing_input", suite="traps"))

    if without_pg or not os.environ.get("DSA_TEST_PG_URL"):
        results.append(gates._r("replay_goldens", "not_run", "pg_unavailable"))
    else:
        print("replay_goldens: no replay runner or bench/replays fixtures are built", file=sys.stderr)
        results.append(gates._r("replay_goldens", "fail", "missing_input"))
    order = {g: i for i, g in enumerate(gates.GATE_IDS)}
    return gates.GateReport(layer="hermetic", results=tuple(sorted(results, key=lambda r: order[r.gate])))


def exit_of(report: gates.GateReport, *, without_pg: bool) -> int:
    return gates.exit_code(report, allow_not_run=("replay_goldens",) if without_pg else ())


if __name__ == "__main__":
    sys.exit(_child_main(Path(sys.argv[1])))
