// studio/scene/lift.js: the studio's pure motion rules, no WebGL or DOM (AGENT_STUDIO.md section 17; tests/studio/
// test_lift_js.py): the hover's floor lift, the level under a drawn height, a critically damped spring, the bots' poses.

export const LIFT_MIN = 0.6;  // of a storey: the hover's gap, clamped
export const LIFT_MAX = 1.25;
export const CUT = 0.3;  // u: the slab

/** The hover's gap (u), f the drawn camera's forward vector: the sight line under the slab above drops |fy| as it goes
 *  |fz| deep, so the back wall (depth d) needs d·|fy|/|fz| = d·tanθ/cos(azimuth) of opening; less the room's own
 *  (storey - slab), clamped to [0.6, 1.25] storeys. Building stop (θ 28°, az 40°, d 9): 6.25 - 3.1 = 3.15. */
export function liftGap(fy, fz, depth, levelH) {
  const need = depth * Math.abs(fy) / Math.max(Math.abs(fz), 1e-3) - (levelH - CUT);
  return Math.min(LIFT_MAX * levelH, Math.max(LIFT_MIN * levelH, need));
}

/** Each level's target rise: `gap` above `hovered` (-1: none), else 0. */
export function liftTargets(hovered, gap, levels) {
  return Array.from({ length: levels }, (_, l) => (hovered >= 0 && l > hovered ? gap : 0));
}

/** The level drawn at height y (front face) while level l is lifted by rise[l]; an opened gap names the room under it. */
export function levelUnder(y, rise, levelH) {
  const n = rise.length;
  if (y < -CUT || y > n * levelH - CUT + rise[n - 1] + 2) return -1;
  for (let l = n - 1; l > 0; l -= 1) if (y >= l * levelH - CUT + rise[l]) return l;
  return 0;
}

/** A critically damped spring's state after dt seconds: [x, v]. */
export function spring(x, v, target, dt, omega) {
  const c1 = x - target;
  const c2 = v + omega * c1;
  const e = Math.exp(-omega * dt);
  return [target + (c1 + c2 * dt) * e, (c2 - omega * (c1 + c2 * dt)) * e];
}

const TAU = Math.PI * 2;
const HOP_MS = 700;
const BLINK_MS = 3700;
/** The bot's pose at scene time t (ms) from its state alone (a replay is exact; reduced: one still pose per state):
 *  bob, sy (squash), lean, roll, look (the face's turn), lookY, arms [[swing, raise] x2], eye (0..1), glow, tone. */
export function botPose(state, t, { since = 0, phase = 0, moving = false, reduced = false } = {}) {
  const p = { bob: 0, sy: 1, lean: 0, roll: 0, look: 0, lookY: 0, arms: [[0, 0.12], [0, 0.12]], eye: 1, glow: 0.35,
    tone: "role" };
  const s = (hz, off = 0) => (reduced ? 0 : Math.sin(TAU * hz * t / 1000 + phase + off));
  const age = t - since;
  if (moving && !reduced) {
    const k = (t / 1000) * 2.4 + phase / TAU;
    const f = Math.abs(Math.sin(Math.PI * k));
    p.bob = 0.06 * f;
    p.sy = 0.94 + 0.1 * f;
    p.roll = 0.06 * Math.sin(Math.PI * k);
    p.lean = 0.08;
    p.arms = [[0.5 * Math.sin(Math.PI * k), 0.15], [-0.5 * Math.sin(Math.PI * k), 0.15]];
    return blink(p, t, phase, reduced);
  }
  p.sy = 1 + 0.018 * s(0.31);
  if (state === "working" || state === "handing_off") {
    p.lean = 0.12;
    p.lookY = -0.02;
    p.arms = [[-1.15 + 0.12 * s(7.5), 0.1], [-1.15 + 0.12 * s(7.5, Math.PI), 0.1]];
    p.bob = 0.008 * Math.abs(s(3.75));
    p.tone = "work";
    p.glow = 0.75;
    if (state === "handing_off") p.arms = [[-1.4, 0.05], [-1.4, 0.05]];
  } else if (state === "thinking") {
    p.roll = 0.1 + 0.04 * s(0.4);
    p.lookY = 0.035;
    p.look = 0.25 * s(0.13);
    p.arms = [[0, 0.12], [-2.0, 0.35]];
    p.tone = "work";
    p.glow = 0.55 + 0.25 * Math.max(0, s(0.8));
  } else if (state === "reviewing") {
    p.lean = 0.3 + 0.08 * s(1);
    p.arms = [[-0.3, 0.1], [-1.0, 0.1]];
    p.tone = "work";
    p.glow = 0.7;
  } else if (state === "waiting_owner") {
    p.bob = 0.04 * Math.abs(s(1.6));
    p.arms = [[0, 0.12], [-0.2, 2.7 + 0.35 * s(1.6)]];
    p.tone = "warn";
    p.glow = 0.7 + 0.3 * Math.max(0, s(0.8));
  } else if (state === "blocked") {  // slumped in its chair: squashed and tipped, its visor clear of the desk (0.14 rad)
    p.lean = 0.14;
    p.sy = 0.88 + 0.01 * s(0.25);
    p.roll = -0.1;
    p.lookY = -0.03;
    p.arms = [[0.25, 0.05], [0.25, 0.05]];
    p.eye = 0.35;
    p.tone = "stuck";
    p.glow = reduced ? 1 : 0.55 + 0.45 * Math.max(0, s(1));
    return p;
  } else if (state === "done") {
    p.tone = "good";
    p.glow = 0.8;
    if (!reduced && age >= 0 && age < HOP_MS) {
      const k = age / HOP_MS;
      p.bob = 0.32 * Math.sin(Math.PI * Math.min(1, k * 1.25));
      p.sy = k < 0.12 ? 0.86 : k > 0.82 ? 0.9 : 1.08;
      p.arms = [[-0.4, 0.9], [-0.4, 0.9]];
    } else p.arms = [[0, 0.3], [0, 0.3]];
  } else if (state === "paused") {  // standing at its desk: a lean that keeps clear of its edge
    p.lean = 0.14;
    p.eye = 0.08;
    p.arms = [[-0.9, 0.05], [-0.9, 0.05]];
    p.glow = 0.2;
    return p;
  } else if (state === "queued" || state === "waiting") {
    p.look = 0.45 * s(0.09);
    p.glow = 0.4;
  } else {
    p.look = 0.3 * s(0.05);
  }
  return blink(p, t, phase, reduced);
}

function blink(p, t, phase, reduced) {
  if (reduced) return p;
  const at = (t + 1000 * phase) % BLINK_MS;
  if (at < 130) p.eye = Math.min(p.eye, 0.1 + 0.9 * Math.abs(at - 65) / 65);
  return p;
}
