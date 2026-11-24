"""The JavaScript `applyDelta` (`static/studio/ui/delta.js`) equals the Python `apply_delta` (docs/contracts/M7.md section
9.1, section 30.5's S1 acceptance: "the JS applyDelta equals the Python one on every consecutive checkpoint pair of M7-8's
goldens (node; skipped without node)").

For every consecutive checkpoint pair of every `contracts/golden/studio_scenario_*.v1.json`, `projector.diff` gives the
deltas from the first snapshot to the second; each gets a cursor `<epoch>.<n>`, as the service numbers them. Python folds
them with `apply_delta`, node folds the same JSON with `applyDelta`, and every snapshot along the way is compared as
canonical JSON (RFC 8785, `plan.canonical.jcs`). The goldens' pairs carry no `run_removed`, so one more case takes run A
out of the two-run scenario's last checkpoint and puts it back: every branch of the function is walked, and the test
asserts that it was (each delta kind, and a transient dropped because its window ended)."""
from __future__ import annotations

import json
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest

from ds_agents.api import server
from ds_agents.plan.canonical import jcs
from ds_agents.studio import projector
from ds_agents.studio.models import StudioDelta, StudioSnapshot

GOLDEN = Path(__file__).resolve().parents[2] / "contracts" / "golden"
DELTA_JS = server.STATIC_DIR / "studio" / "ui" / "delta.js"
EPOCH = "0a1b2c3d"
KINDS = {"presence", "station", "transient", "run", "run_removed", "banner"}
PROBE = """\
import { readFileSync } from "node:fs";
const { applyDelta } = await import(process.argv[2]);
const cases = JSON.parse(readFileSync(process.argv[3], "utf8"));
const out = cases.map(({ before, deltas }) => {
  let snapshot = before;
  return deltas.map((delta) => (snapshot = applyDelta(snapshot, delta)));
});
process.stdout.write(JSON.stringify(out));
"""


def _numbered(deltas: tuple[StudioDelta, ...], start: int) -> list[StudioDelta]:
    return [d.model_copy(update={"cursor": f"{EPOCH}.{start + n}"}) for n, d in enumerate(deltas, start=1)]


def _cases() -> list[tuple[str, StudioSnapshot, list[StudioDelta]]]:
    cases, n = [], 0
    for path in sorted(GOLDEN.glob("studio_scenario_*.v1.json")):
        points = [StudioSnapshot.model_validate(c["snapshot"]) for c in json.loads(path.read_text("utf-8"))["checkpoints"]]
        for i, (before, after) in enumerate(zip(points, points[1:], strict=False)):
            deltas = _numbered(projector.diff(before, after), n)
            n += len(deltas)
            cases.append((f"{path.stem} {i}->{i + 1}", before.model_copy(update={"cursor": f"{EPOCH}.{n - len(deltas)}"}),
                          deltas))
        if path.stem.endswith("two_concurrent_runs.v1"):                 # run_removed, and a run that comes back
            last = points[-1]
            gone = last.transients[0].run_id                                # the run whose transient run_removed must take
            assert gone in {chip.run_id for chip in last.runs}
            without = last.model_copy(update={"runs": tuple(r for r in last.runs if r.run_id != gone),
                                              "transients": tuple(t for t in last.transients if t.run_id != gone)})
            out = _numbered(projector.diff(last, without), n)
            back = _numbered(projector.diff(without, last), n + len(out))
            n += len(out) + len(back)
            cases.append((f"{path.stem} without the run of its transient and back", last, out + back))
    # The window's end, to the microsecond: a transient that starts 500 us into a millisecond is still there 300 us before
    # its end (a client that rounded to milliseconds would drop it) and is gone exactly at it.
    first = next(c for c in cases if c[1].transients)[1]
    moved = first.transients[0].model_copy(update={"at": first.transients[0].at + timedelta(microseconds=500)})
    start = first.model_copy(update={"transients": (moved, *first.transients[1:])})
    end = moved.at + timedelta(milliseconds=moved.duration_ms)
    edges = [StudioDelta(cursor=f"{EPOCH}.{n + i}", at=at, kind="banner", banners=start.banners)
             for i, at in enumerate((end - timedelta(microseconds=300), end), start=1)]
    cases.append(("a window's end to the microsecond", start, edges))
    return cases


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH: the JavaScript applyDelta is not run here")
def test_the_js_apply_delta_equals_the_python_one_on_every_consecutive_checkpoint_pair(tmp_path):
    cases = _cases()
    wanted: list[list[bytes]] = []
    kinds, ended = set(), 0
    for _, before, deltas in cases:
        snapshot, steps = before, []
        for delta in deltas:
            kinds.add(delta.kind)
            following = projector.apply_delta(snapshot, delta)
            if delta.kind != "run_removed":                                 # what else leaves is a window that ended
                ended += len({t.id for t in snapshot.transients} - {t.id for t in following.transients})
            snapshot = following
            steps.append(jcs(snapshot.model_dump(mode="json")))
        wanted.append(steps)
    assert kinds == KINDS                                                   # every branch of apply_delta is walked
    assert ended >= 1                                                       # and a transient whose window ended is dropped
    _, start, edges = cases[-1]
    kept = projector.apply_delta(start, edges[0])
    assert start.transients[0] in kept.transients and start.transients[0] not in projector.apply_delta(kept, edges[1]).transients

    data = tmp_path / "cases.json"
    data.write_text(json.dumps([{"before": before.model_dump(mode="json"), "deltas": [d.model_dump(mode="json") for d in deltas]}
                                for _, before, deltas in cases]), encoding="utf-8")
    probe = tmp_path / "delta_probe.mjs"
    probe.write_text(PROBE, encoding="utf-8", newline="\n")
    done = subprocess.run(["node", str(probe), DELTA_JS.as_uri(), str(data)], capture_output=True, encoding="utf-8",
                          timeout=120)                                      # node writes UTF-8, whatever the locale's code page
    assert done.returncode == 0, done.stderr[-600:]
    got = json.loads(done.stdout)
    assert len(got) == len(cases)
    for (name, _, deltas), steps, js in zip(cases, wanted, got, strict=True):
        assert len(js) == len(deltas), name
        for n, (python, script) in enumerate(zip(steps, js, strict=True)):
            assert jcs(script) == python, f"{name}: delta {n} ({deltas[n].kind})"
