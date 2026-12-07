"""The studio's pure motion rules (`static/studio/scene/lift.js`; AGENT_STUDIO.md section 17): the hover's floor lift as a
function of the camera, the level a drawn height belongs to while floors are lifted, the critically damped spring, and the
bots' poses as a function of the presence state and the scene's time alone (node; skipped without node)."""
from __future__ import annotations

import json
import math
import shutil
import subprocess

import pytest

from ds_agents.api import server

LIFT_JS = server.STATIC_DIR / "studio" / "scene" / "lift.js"
LEVEL_H, DEPTH, LEVELS = 3.4, 9.0, 6
PROBE = """\
const m = await import(process.argv[2]);
const [H, D, N] = [3.4, 9, 6];
const fwd = (el, az) => [-Math.sin(el * Math.PI / 180), -Math.cos(el * Math.PI / 180) * Math.cos(az * Math.PI / 180)];
const out = {};
out.gaps = [[28, 40], [10, 0], [27, 30], [34, 58], [60, 0]].map(([el, az]) => m.liftGap(...fwd(el, az), D, H));
out.plain = [-0.2, 0.5, 3.2, 3.5, 7, 19].map((y) => m.levelUnder(y, [0, 0, 0, 0, 0, 0], H));
out.targets = m.liftTargets(2, 2.5, N);
out.none = m.liftTargets(-1, 2.5, N);
// with STACKS (2) hovered and a gap of 2.5: a height in each level's drawn band, the gap, and outside
const g = 2.5;
const rise = m.liftTargets(2, g, N);
out.bands = [0, 1, 2, 3, 4, 5].map((l) => {
  const lo = l * H - 0.3 + rise[l];
  return [0.05, 0.5, 0.95].map((k) => m.levelUnder(lo + k * H, rise, H));
});
out.gap = [0.1, 1.2, 2.4].map((k) => m.levelUnder(3 * H - 0.3 + k, rise, H));
out.outside = [m.levelUnder(-1, rise, H), m.levelUnder(40, rise, H)];
// mid-glide (each level at its own rise): still one level per band
const mid = [0, 0, 0, 0.7, 2.1, 2.5];
out.mid = [0, 1, 2, 3, 4, 5].map((l) => m.levelUnder(l * H - 0.3 + mid[l] + 0.5 * H, mid, H));
// the spring from rest, 1/60 s steps for 1 s
let [x, v] = [0, 0];
out.spring = [];
for (let i = 0; i < 60; i += 1) { [x, v] = m.spring(x, v, 3, 1 / 60, 14); out.spring.push(x); }
out.retarget = m.spring(3, 0, 3, 0.1, 14);
const STATES = ["waiting_owner", "blocked", "paused", "handing_off", "reviewing", "working", "thinking", "queued",
  "waiting", "done", "idle"];
const samples = (state, o = {}) => Array.from({ length: 240 }, (_, i) => m.botPose(state, 10000 + 25 * i, o));
out.poses = Object.fromEntries(STATES.map((s) => [s, samples(s, { since: 10000, phase: 1.3 })]));
out.reduced = Object.fromEntries(STATES.map((s) => [s, samples(s, { since: 10000, phase: 1.3, reduced: true })]));
out.walk = samples("working", { since: 0, phase: 0.4, moving: true });
out.again = m.botPose("thinking", 12345, { since: 10000, phase: 1.3 });
out.again2 = m.botPose("thinking", 12345, { since: 10000, phase: 1.3 });
process.stdout.write(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def got(tmp_path_factory) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node is not on PATH: lift.js is not run here")
    probe = tmp_path_factory.mktemp("lift") / "lift_probe.mjs"
    probe.write_text(PROBE, encoding="utf-8", newline="\n")
    done = subprocess.run(["node", str(probe), LIFT_JS.as_uri()], capture_output=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr[-600:]
    return json.loads(done.stdout)


def test_the_hover_gap_is_the_sight_line_into_the_room_less_its_opening_clamped(got):
    def need(el: float, az: float) -> float:
        e, a = math.radians(el), math.radians(az)
        return DEPTH * math.tan(e) / math.cos(a) - (LEVEL_H - 0.3)

    building, shallow, mid, floor, steep = got["gaps"]
    assert building == pytest.approx(need(28, 40), rel=1e-6) and 0.9 * LEVEL_H < building < 1.25 * LEVEL_H  # the building stop
    assert need(10, 0) < 0.6 * LEVEL_H and shallow == pytest.approx(0.6 * LEVEL_H)     # a shallow camera: clamped low
    assert mid == pytest.approx(need(27, 30), rel=1e-6) and 0.6 * LEVEL_H < mid < 1.25 * LEVEL_H
    assert 0.6 * LEVEL_H <= floor <= 1.25 * LEVEL_H
    assert need(60, 0) > 1.25 * LEVEL_H and steep == pytest.approx(1.25 * LEVEL_H)     # a steep camera: clamped high


def test_a_drawn_height_names_its_level_with_the_floors_above_the_hovered_one_lifted(got):
    assert got["plain"] == [0, 0, 1, 1, 2, 5]
    assert got["targets"] == [0, 0, 0, 2.5, 2.5, 2.5] and got["none"] == [0] * LEVELS   # all above it, together
    assert got["mid"] == list(range(LEVELS))
    assert got["bands"] == [[level] * 3 for level in range(LEVELS)]    # each level's lifted band is still that level
    assert got["gap"] == [2, 2, 2]                                     # the opened gap shows the hovered room
    assert got["outside"] == [-1, -1]


def test_the_spring_is_critically_damped_it_never_overshoots_from_rest_and_settles(got):
    xs = got["spring"]
    assert all(b >= a - 1e-12 for a, b in zip(xs, xs[1:], strict=False))   # monotone: no overshoot, no ringing
    assert max(xs) <= 3 + 1e-9
    assert xs[29] == pytest.approx(3, abs=0.03)                         # within 1 % of the target after 0.5 s
    assert got["retarget"] == pytest.approx([3, 0])                     # at rest on the target it stays


def test_each_presence_state_has_its_own_motion_and_reduced_motion_holds_it_still(got):
    poses, still = got["poses"], got["reduced"]

    def spread(samples: list[dict], key: str, k: int | None = None, j: int | None = None) -> float:
        vals = [s[key] if k is None else s[key][k][j] for s in samples]
        return max(vals) - min(vals)

    assert got["again"] == got["again2"]                                 # a function of its inputs alone
    for state, samples in still.items():                                 # reduced: one still pose per state
        assert all(s == samples[0] for s in samples), state
    for state in ("idle", "working", "thinking", "waiting_owner", "queued"):
        assert spread(poses[state], "sy") > 0.01, state                  # breathing
        assert min(s["eye"] for s in poses[state]) < 0.3, state          # a blink within six seconds
    assert spread(poses["working"], "arms", 0, 0) > 0.15                 # typing jitter
    assert all(s["arms"][0][0] < -0.9 for s in poses["working"])          # forearms over the keys
    assert all(s["arms"][1][1] > 1.9 for s in poses["waiting_owner"])     # a raised, waving arm
    assert spread(poses["waiting_owner"], "arms", 1, 1) > 0.5 and spread(poses["waiting_owner"], "bob") > 0.02
    # slumped: squashed, tipped and leaning, but no further than the desk allows (AGENT_STUDIO.md 17.4)
    assert all(0.12 < s["lean"] <= 0.14 and s["sy"] < 0.9 and s["roll"] < 0 and s["eye"] < 0.5 and s["tone"] == "stuck"
               for s in poses["blocked"])
    assert spread(poses["blocked"], "glow") > 0.3                         # the red pulse
    hop = [s["bob"] for s in poses["done"]]
    assert max(hop[:28]) > 0.25 and max(hop[40:]) < 0.01                  # a hop in the first 0.7 s, then still
    assert {s["tone"] for s in poses["done"]} == {"good"} and {s["tone"] for s in poses["waiting_owner"]} == {"warn"}
    assert spread(poses["thinking"], "look") > 0.1 and all(s["lookY"] > 0 for s in poses["thinking"])
    walk = got["walk"]
    assert spread(walk, "bob") > 0.04 and spread(walk, "sy") > 0.06 and spread(walk, "arms", 0, 0) > 0.6   # the step
