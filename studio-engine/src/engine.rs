//! The studio engine: integer records in, the frame out (docs/contracts/M7.md section 30.4; docs/CONSOLE_DESIGN.md sections
//! 4.3 to 4.6 and 7).
//!
//! Contract:
//! - `ingest` applies records in order and stops at the first bad one (section 30.4's codes; -3 is never returned: a full
//!   transient arena evicts its oldest, earliest `at_ms` then earliest ingested). A record is checked whole before anything
//!   of it is applied.
//! - The frame is a pure function of the records ingested, the view, stop, orbit and motion settings, and `t`. Every
//!   motion is closed form from a record's own `at_ms`: a place change re-routes, at that instant, from the position the
//!   current route gives there (always evaluated with full motion, so the settings never change a route); reduced motion
//!   and the low and 2d tiers only change how a route is drawn. A change at the same instant as the route it replaces
//!   re-targets that route (its origin and start are kept), so the records of one instant give one route whatever their
//!   order. An agent's first presence after a reset walks from its home desk from `since`; a `since` of NEVER (-2^31) is
//!   settled: no walk, blend or pulse. A reset draws its scene settled, so a snapshot never fades in.
//! - `step(t)` at a `t` before the latest ingested `at_ms` evaluates at that `at_ms`; stepping changes no state but the
//!   event queue and the previous frame kept for the dirty bits, so many small steps give the bytes of one.
//! - Time differences are taken in f64 ms before any f32 use; arithmetic is + - * / and sqrt (`math`).

use crate::abi::*;
use crate::layout::*;
use crate::math::*;

type V3 = [f32; 3];
type M4 = [f32; 16];

const PTS: usize = 16;
const INF: f32 = 1.0e9;
const EPS: f32 = 1.0e-4;
const ZERO3: V3 = [0.0; 3];
const IDENTITY: M4 = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0];

/// [body pitch, head pitch, left arm, right arm, seat drop] per PresenceState (section 3.4's poses); a negative arm angle
/// swings the arm forward and up. The seat drop applies only at the agent's own desk (`Engine::seat`).
const POSES: [[f32; 5]; 11] = [
    [0.0, -0.15, 0.0, -2.7, 0.0],   // waiting_owner: behind the counter facing out, one arm raised (it waves 3 s)
    [0.5, 0.65, 0.2, 0.2, 0.25],    // blocked: slumped at the desk
    [0.2, 0.4, -1.3, -1.3, 0.0],    // paused: standing, arms folded
    [0.0, 0.0, 0.0, -1.5, 0.0],     // handing_off: arm out toward the hatch
    [0.45, 0.35, -0.3, -1.0, 0.0],  // reviewing: leaning in with the magnifier
    [0.12, 0.25, -1.1, -1.1, 0.25], // working: seated, typing (standing at a station)
    [0.0, -0.3, 0.0, -2.0, 0.25],   // thinking: seated, hand to chin
    [0.0, 0.0, 0.0, 0.0, 0.0],      // queued: standing
    [0.0, 0.15, -0.2, -0.2, 0.25],  // waiting: seated
    [0.0, 0.25, 0.0, -0.6, 0.0],    // done: a nod
    [-0.08, -0.05, 0.1, 0.1, 0.0],  // idle: leaning back at the glass, still
];
const WAVE_MS: f64 = 3000.0; //                       a waiting_owner agent waves while its ring pulses, then stands still
const STEP_MS: f64 = 625.0; //                        a walking step: the bob, the roll and the arm swing
const GAIT_S: f32 = 0.15; //                          the step eases in and out over it at each end of a walk on a floor
const HOLD_STEP: f64 = 200.0; //                     ms: a walk is held where it is in these steps (Engine::stagger),
const HOLD_MAX: f64 = 12000.0; //                    up to this
const CLEAR_CHECK: f32 = WALK_CLEAR + 0.005; //      the gaps are exact (`gap`); a hair over for f32 rounding
const H_CHECK: f32 = BOT_H + 0.005;
const LEADS: usize = 8; //                            Engine::stagger's longer holds of a plan's first walk
const ASIDE: f32 = 1.3; //                           u off the aisle a walk steps aside to let another pass: CLEAR_CHECK and more
const FRONT_Z: f32 = 6.675; //                       past every use spot and counter slot (z <= 6.6): a window, the door,
//                                                    the street, the riser, in front of the desk tops and the props

/// The aisle points a step from `p` to `q` across a floor goes by: straight back to the aisle, along it, straight in, so no
/// walk cuts across a desk, a chair, a prop or an agent at its place. A step between two front points (past FRONT_Z: the
/// door and the street) stays straight.
fn by_aisle(out: &mut Route, p: V3, q: V3) {
    if abs(p[1] - q[1]) > EPS || abs(p[0] - q[0]) <= EPS || (p[2] > FRONT_Z && q[2] > FRONT_Z) {
        return;
    }
    out.push([p[0], p[1], AISLE_Z]);
    out.push([q[0], q[1], AISLE_Z]);
}

// --- vectors and matrices (three's column-major Matrix4) ------------------------------------------------------------------

fn add(a: V3, b: V3) -> V3 {
    [a[0] + b[0], a[1] + b[1], a[2] + b[2]]
}

fn sub(a: V3, b: V3) -> V3 {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

fn lerp(a: V3, b: V3, f: f32) -> V3 {
    [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f]
}

fn dot(a: V3, b: V3) -> f32 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

fn length(a: V3) -> f32 {
    sqrt(dot(a, a))
}

fn flat(a: V3, b: V3) -> f32 {
    let (dx, dz) = (b[0] - a[0], b[2] - a[2]);
    sqrt(dx * dx + dz * dz)
}

fn level_of(y: f32) -> u8 {
    let l = floor(y / LEVEL_H + 0.5);
    if l < 0.0 { 0 } else if l > 5.0 { 5 } else { l as u8 }
}

fn mul(a: &M4, b: &M4) -> M4 {
    let mut r = [0.0f32; 16];
    for c in 0..4 {
        for row in 0..4 {
            r[c * 4 + row] = a[row] * b[c * 4] + a[4 + row] * b[c * 4 + 1] + a[8 + row] * b[c * 4 + 2]
                + a[12 + row] * b[c * 4 + 3];
        }
    }
    r
}

fn translate(p: V3) -> M4 {
    let mut m = IDENTITY;
    m[12] = p[0];
    m[13] = p[1];
    m[14] = p[2];
    m
}

/// Translate, then scale: a unit-sized part of size `s` centred at `p`.
fn trs(p: V3, s: V3) -> M4 {
    [s[0], 0.0, 0.0, 0.0, 0.0, s[1], 0.0, 0.0, 0.0, 0.0, s[2], 0.0, p[0], p[1], p[2], 1.0]
}

fn rot_x(angle: f32) -> M4 {
    let (c, s) = (cos(angle), sin(angle));
    [1.0, 0.0, 0.0, 0.0, 0.0, c, s, 0.0, 0.0, -s, c, 0.0, 0.0, 0.0, 0.0, 1.0]
}

fn rot_z(angle: f32) -> M4 {
    let (c, s) = (cos(angle), sin(angle));
    [c, s, 0.0, 0.0, -s, c, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
}

/// The rotation about y that turns local +z to the unit direction [x, z].
fn face(dir: [f32; 2]) -> M4 {
    [dir[1], 0.0, -dir[0], 0.0, 0.0, 1.0, 0.0, 0.0, dir[0], 0.0, dir[1], 0.0, 0.0, 0.0, 0.0, 1.0]
}

fn at(m: &M4, local: V3) -> M4 {
    mul(m, &translate(local))
}

// --- the arenas -------------------------------------------------------------------------------------------------------------

#[derive(Clone, Copy)]
struct Route {
    start: f64,     // ms: the walk leaves pts[0] then (the seat's rise counts from it)
    lag: f64,       // ms held before the latest hold (Engine::stagger): walking time is t - start - lag ...
    pause: f64,     // ... up to this many ms of walking, where it is held ...
    resume: f64,    // ... until then; start + lag + pause: no hold
    created: f64,   // ms: the instant of the record that made it
    settled: bool,  // made settled (a reset's placement, a since of NEVER): a same-instant re-target settles as well
    silent: bool,   // an agent's first route after a reset: no floor-move event
    n: usize,
    pts: [V3; PTS],
    cum: [f32; PTS], // seconds at each point, time-scaled to PATH_MAX at most
}

impl Route {
    const ZERO: Route =
        Route { start: 0.0, lag: 0.0, pause: 0.0, resume: 0.0, created: 0.0, settled: false, silent: false, n: 0,
        pts: [ZERO3; PTS], cum: [0.0; PTS] };

    fn settled(p: V3, s: f64) -> Route {
        let mut r = Route::ZERO;
        r.pts[0] = p;
        r.n = 1;
        r.start = s;
        r.resume = s;
        r.created = s;
        r.settled = true;
        r
    }

    fn end(&self) -> V3 {
        self.pts[if self.n == 0 { 0 } else { self.n - 1 }]
    }

    fn push(&mut self, p: V3) {
        if self.n == 0 || length(sub(p, self.pts[self.n - 1])) > EPS {
            if self.n < PTS {
                self.pts[self.n] = p;
                self.n += 1;
            } else {
                self.pts[PTS - 1] = p;
            }
        }
    }

    /// Seconds per segment: the lift's 0.6 s per level for a vertical one, the walk's 1.2 u/s otherwise; the whole path
    /// time-scaled to PATH_MAX when it is longer (section 7).
    fn time(&mut self) {
        let mut total = 0.0f32;
        for i in 1..self.n {
            total += seg_time(self.pts[i - 1], self.pts[i]);
            self.cum[i] = total;
        }
        if total > PATH_MAX {
            let k = PATH_MAX / total;
            for i in 1..self.n {
                self.cum[i] *= k;
            }
            self.cum[self.n - 1] = PATH_MAX;
        }
    }

    /// (position, moving, direction of travel) at `t`, with full motion; held mid-way, the way it walks on.
    fn eval(&self, t: f64) -> (V3, bool, [f32; 2]) {
        if self.n <= 1 {
            return (self.end(), false, [0.0, 1.0]);
        }
        let (w, held) = self.walked(t);
        let e = (w / 1000.0) as f32;
        if e >= self.cum[self.n - 1] {
            return (self.end(), false, [0.0, 1.0]);
        }
        let mut i = 0;
        while i + 2 < self.n && self.cum[i + 1] <= e {
            i += 1;
        }
        let seg = self.cum[i + 1] - self.cum[i];
        let f = if seg > 0.0 { clamp01((e - self.cum[i]) / seg) } else { 1.0 };
        let (a, b) = (self.pts[i], self.pts[i + 1]);
        if e <= 0.0 {
            return (lerp(a, b, f), false, [0.0, 1.0]);
        }
        let d = flat(a, b);
        let dir = if d > EPS { [(b[0] - a[0]) / d, (b[2] - a[2]) / d] } else { [0.0, 1.0] };
        (lerp(a, b, f), !held, dir) //                       held: still, the way it goes on (from a step aside, the aisle)
    }

    /// The step's weight at `t` (0..1): 0 riding the lift; on a floor it eases in over GAIT_S from where that walk starts
    /// (the route's start or the lift's door) and out over GAIT_S before it stops, so no step pops in or out.
    fn gait(&self, t: f64) -> f32 {
        let e = (self.walked(t).0 / 1000.0) as f32;
        let level = |i: usize| abs(self.pts[i + 1][1] - self.pts[i][1]) <= EPS; // segment i stays on its floor
        let mut i = 0;
        while i + 2 < self.n && self.cum[i + 1] <= e {
            i += 1;
        }
        if self.n < 2 || !level(i) {
            return 0.0;
        }
        let (mut a, mut b) = (i, i + 1);
        while a > 0 && level(a - 1) {
            a -= 1;
        }
        while b + 1 < self.n && level(b) {
            b += 1;
        }
        // and out and in again about a hold
        let mut w = min(e - self.cum[a], self.cum[b] - e);
        if self.held() {
            let stop = (self.pause / 1000.0) as f32;
            w = min(w, if e < stop { stop - e } else { ((t - self.resume) / 1000.0) as f32 });
        }
        clamp01(w / GAIT_S)
    }

    /// Whether the walk has a hold: it stands still for a while after `pause` ms of walking.
    fn held(&self) -> bool {
        self.resume > self.start + self.lag + self.pause
    }

    /// (ms walked at `t`, held there).
    fn walked(&self, t: f64) -> (f64, bool) {
        let raw = t - self.start - self.lag;
        if raw <= self.pause {
            (raw, false)
        } else if t < self.resume {
            (self.pause, true)
        } else {
            (self.pause + (t - self.resume), false)
        }
    }

    /// The instants after `s` where the walk's velocity changes (its points, its hold, its end), unsorted; how many.
    fn knots(&self, s: f64, out: &mut [f64]) -> usize {
        let at = |w: f64| if self.held() && w > self.pause { self.resume + (w - self.pause) } else { self.start + self.lag + w };
        let mut k = 0;
        for q in 0..self.n {
            out[k] = at(self.cum[q] as f64 * 1000.0);
            k += 1;
        }
        if self.held() {
            out[k] = self.start + self.lag + self.pause;
            out[k + 1] = self.resume;
            k += 2;
        }
        let mut m = 0;
        for q in 0..k {
            if out[q] > s {
                out[m] = out[q];
                m += 1;
            }
        }
        m
    }

    /// When the walk ends, its hold included.
    fn end_ms(&self) -> f64 {
        let c = self.cum[if self.n == 0 { 0 } else { self.n - 1 }] as f64 * 1000.0;
        if self.held() && self.pause < c { self.resume + (c - self.pause) } else { self.start + self.lag + c }
    }

    /// This walk from instant `s` on, held `w` ms where it is then (a walk already held there walks on after `w`).
    fn hold(&self, s: f64, w: f64) -> Route {
        let (at, held) = self.walked(s);
        let mut r = *self;
        if w > 0.0 || held {
            r.lag = s - self.start - at;
            r.pause = at;
            r.resume = s + w;
        }
        r
    }

    /// This walk from instant `s` on, stepping ASIDE u off the aisle to the back (`side` -1) or the front (+1) and held
    /// there `w` ms before it steps back and walks on: where it reaches the aisle next on its floor (from a lift's landing,
    /// back at the hatch; riding, off at the next landing; off the aisle on that side but nearer than ASIDE, straight out
    /// to ASIDE). None when the aside would not fit the route.
    fn aside(&self, s: f64, side: f32, w: f64) -> Option<Route> {
        let (at, _) = self.walked(s);
        let e = (at / 1000.0) as f32;
        if self.n < 2 || e >= self.cum[self.n - 1] {
            return None;
        }
        let mut i = 0;
        while i + 2 < self.n && self.cum[i + 1] <= e {
            i += 1;
        }
        let p = self.eval_walked(at);
        let on_floor = |q: V3| abs(q[1] / LEVEL_H - floor(q[1] / LEVEL_H + 0.5)) <= EPS;
        let on_aisle = |q: V3| on_floor(q) && abs(q[2] - AISLE_Z) <= EPS;
        let out = |q: V3| [min(max(q[0], BODY_R), FLOOR_X - BODY_R), q[1], AISLE_Z + side * ASIDE];
        // the points it goes by, inserted after p (on segment i) or after a later aisle point j, and the one it waits at
        let mut add = [ZERO3; 5];
        let (after, k, wait) = if !on_floor(p) {
            // riding: off at the next landing, aside by its hatch, and on again
            let j = (i + 1..self.n - 1).find(|&j| abs(self.pts[j][0] - LIFT_X) <= EPS && on_floor(self.pts[j]))?;
            let hatch = [HATCH_X, self.pts[j][1], AISLE_Z];
            add[..4].copy_from_slice(&[hatch, out(hatch), hatch, self.pts[j]]);
            (j, 4, 1)
        } else if on_aisle(p) && p[0] <= HATCH_X + EPS {
            add[..3].copy_from_slice(&[p, out(p), p]);
            (i, 3, 1)
        } else if on_aisle(p) && p[0] < LIFT_X - EPS {
            let hatch = [HATCH_X, p[1], AISLE_Z];
            add.copy_from_slice(&[p, hatch, out(hatch), hatch, p]);
            (i, 5, 2)
        } else if (p[2] - AISLE_Z) * side > 0.0 && abs(p[2] - AISLE_Z) < ASIDE {
            add[..3].copy_from_slice(&[p, out(p), p]); //        off the aisle on that side but near it: back out to ASIDE
            (i, 3, 1)
        } else if let Some(j) = (i + 1..self.n - 1).find(|&j| {
            let q = self.pts[j];
            abs(q[1] - p[1]) <= EPS && on_aisle(q) && q[0] <= HATCH_X + EPS
        }) {
            add[..2].copy_from_slice(&[out(self.pts[j]), self.pts[j]]);
            (j, 2, 0)
        } else {
            return None;
        };
        if self.n + k > PTS || blocked(add[wait], side) {
            return None;
        }
        // the route's own pace (it may be time-scaled to PATH_MAX)
        let mut total = 0.0;
        for q in 1..self.n {
            total += seg_time(self.pts[q - 1], self.pts[q]);
        }
        let pace = if total > 0.0 { self.cum[self.n - 1] / total } else { 1.0 };
        let mut r = *self;
        r.n = self.n + k;
        let (mut last, mut c) = if after == i { (p, e) } else { (self.pts[after], self.cum[after]) };
        for (q, &pt) in add[..k].iter().enumerate() {
            c += seg_time(last, pt) * pace; //                 p itself: no time from where the walk is
            r.pts[after + 1 + q] = pt;
            r.cum[after + 1 + q] = c;
            last = pt;
        }
        let stop = r.cum[after + 1 + wait];
        let shift = c - self.cum[after] - if after == i { e - self.cum[i] } else { 0.0 };
        for q in after + 1..self.n {
            r.pts[q + k] = self.pts[q];
            r.cum[q + k] = self.cum[q] + shift;
        }
        r.lag = s - self.start - at;
        r.pause = stop as f64 * 1000.0;
        r.resume = s + (r.pause - at) + w;
        Some(r)
    }

    /// The position after `w` ms of walking.
    fn eval_walked(&self, w: f64) -> V3 {
        let e = (w / 1000.0) as f32;
        if self.n <= 1 || e >= self.cum[self.n - 1] {
            return self.end();
        }
        let mut i = 0;
        while i + 2 < self.n && self.cum[i + 1] <= e {
            i += 1;
        }
        let seg = self.cum[i + 1] - self.cum[i];
        let f = if seg > 0.0 { clamp01((e - self.cum[i]) / seg) } else { 1.0 };
        lerp(self.pts[i], self.pts[i + 1], f)
    }
}

/// Whether a body standing at `q`, ASIDE off the aisle to the back (`side` -1) or the front (+1), would stand in the
/// renderer's furniture: ASIDE_KEEP_OUT, and in front each desk's parked chair and the intake's return (gl.js PARK, CHAIR).
fn blocked(q: V3, side: f32) -> bool {
    let (l, x) = (level_of(q[1]), q[0]);
    ASIDE_KEEP_OUT.iter().any(|k| k[0] as u8 == l && k[1] == side && k[2] <= x && x <= k[3])
        || side > 0.0 && (0..AGENTS).any(|a| HOME_LEVEL[a] == l && DESK[a][0] - 0.9 <= x && x <= DESK[a][0] + 2.1)
}

/// Whether two routes' points, each walk's box grown by the clearance and a body's height, can come near at all.
fn near(r: &Route, o: &Route) -> bool {
    let bounds = |r: &Route| {
        let (mut lo, mut hi) = (r.pts[0], r.pts[0]);
        for p in &r.pts[1..r.n.max(1)] {
            for k in 0..3 {
                lo[k] = min(lo[k], p[k]);
                hi[k] = max(hi[k], p[k]);
            }
        }
        (lo, hi)
    };
    let ((lo, hi), (olo, ohi)) = (bounds(r), bounds(o));
    let pad = [CLEAR_CHECK + ASIDE, H_CHECK, CLEAR_CHECK + ASIDE]; //  a step aside included
    (0..3).all(|k| lo[k] - pad[k] < ohi[k] && olo[k] < hi[k] + pad[k])
}

/// The least distance across the floor between `r` and the `others` from instant `s` on while their bodies overlap in
/// height (within H_CHECK), exactly: each motion is piecewise linear in time, so between the two routes' knots the distance
/// is that of two straight moves. It returns as soon as it falls under `under`.
fn gap(r: &Route, others: &[Route], s: f64, under: f32) -> f32 {
    let mut least = INF;
    for o in others {
        let mut ts = [0.0f64; 2 * PTS + 6];
        let mut n = r.knots(s, &mut ts);
        n += o.knots(s, &mut ts[n..]);
        ts[n] = s;
        n += 1;
        for k in 1..n {
            let mut j = k; //                                 insertion sort: a few dozen instants (core's sort is large)
            while j > 0 && ts[j - 1] > ts[j] {
                ts.swap(j - 1, j);
                j -= 1;
            }
        }
        let (mut p0, mut q0) = (r.eval(s).0, o.eval(s).0);
        if abs(p0[1] - q0[1]) < H_CHECK {
            least = min(least, flat(p0, q0)); //               where they are at s (two standing bots have no knots)
        }
        for k in 1..n {
            if ts[k] <= ts[k - 1] {
                continue;
            }
            let (p1, q1) = (r.eval(ts[k]).0, o.eval(ts[k]).0);
            let (dy0, dy1) = (p0[1] - q0[1], p1[1] - q1[1]);
            if dy0 * dy1 <= 0.0 || min(abs(dy0), abs(dy1)) < H_CHECK {
                // the least of |d0 + u (d1 - d0)| over u in 0..1, across the floor
                let d0 = [p0[0] - q0[0], p0[2] - q0[2]];
                let dd = [p1[0] - q1[0] - d0[0], p1[2] - q1[2] - d0[1]];
                let a = dd[0] * dd[0] + dd[1] * dd[1];
                let u = if a > 0.0 { clamp01(-(d0[0] * dd[0] + d0[1] * dd[1]) / a) } else { 0.0 };
                let (x, z) = (d0[0] + u * dd[0], d0[1] + u * dd[1]);
                least = min(least, sqrt(x * x + z * z));
                if least < under {
                    return least;
                }
            }
            (p0, q0) = (p1, q1);
        }
    }
    least
}

fn seg_time(a: V3, b: V3) -> f32 {
    let dy = abs(b[1] - a[1]);
    if dy > EPS { dy / LEVEL_H * LIFT_PER_LEVEL } else { flat(a, b) / WALK }
}

#[derive(Clone, Copy)]
struct Agent {
    known: bool, // a presence record since the reset
    state: u8,
    since: i32,
    flags: i32,
    place: i32,
    target: i32,
    last_at: f64,
    node: usize, // the destination: a navigation node, and the point at or beside it
    dest: V3,
    route: Route,
    seat_from: f32, //                                the seat drop when the route began: it blends out as the agent rises
    pose_from: [f32; 5],
    pose_start: f64,
    pose_settled: bool,
}

impl Agent {
    const ZERO: Agent = Agent { known: false, state: 0, since: 0, flags: 0, place: 0, target: 0, last_at: 0.0, node: 0,
        dest: ZERO3, route: Route::ZERO, seat_from: 0.0, pose_from: [0.0; 5], pose_start: 0.0, pose_settled: false };

    fn state(&self) -> u8 {
        if self.known { self.state } else { S_IDLE }
    }
}

#[derive(Clone, Copy)]
struct Station {
    set: bool,
    n: [i32; 4], //                                   the record's state is checked; the scene draws it from the snapshot
}

#[derive(Clone, Copy)]
struct Kernel {
    set: bool,
    state: u8,
    egress: bool,
    since: f64,
    pulse: bool,
}

#[derive(Clone, Copy)]
struct Run {
    used: bool,
    count: i32,
    steps: [u8; BOARD_STEPS],
}

#[derive(Clone, Copy)]
struct Transient {
    used: bool,
    kind: u8,
    source: i32,
    target: i32,
    at: f64,
    dur: f64,
    families: i32,
    seq: u32,
}

#[derive(Clone, Copy)]
struct Light {
    from: f32,
    to: f32,
    start: f64,
    created: f64,
    settled: bool,
}

impl Light {
    fn value(&self, t: f64, cut: bool) -> f32 {
        if t < self.start {
            return self.from;
        }
        let u = ((t - self.start) / BLEND_MS) as f32;
        if cut || u >= 1.0 { self.to } else { self.from + (self.to - self.from) * smoothstep(u) }
    }
}

struct Frame {
    counts: [usize; FAMILIES],
    anim: bool,
    looping: bool,
    shaft: [bool; LEVELS],
    chute: [bool; LEVELS],
}

/// The engine's whole state: zero bytes until `init` (so the module's static lands in .bss, not in a data segment).
pub struct Engine {
    ready: bool,
    input: [i32; IN_CAP * RECORD],
    out: [f32; OUT_LEN],
    prev: [f32; OUT_LEN],
    ev: [i32; EV_CAP * EV_SIZE],
    ev_len: usize,
    pending: [i32; EV_CAP * EV_SIZE],
    pending_at: [f64; EV_CAP],
    pending_len: usize,
    dist: [[f32; NAV_CAP]; NAV_CAP],
    next: [[u8; NAV_CAP]; NAV_CAP],
    agents: [Agent; AGENTS],
    kept: [Route; AGENTS], //                         each walk as it was before the stagger at instant kept_at
    kept_at: [f64; AGENTS],
    kept_ok: [bool; AGENTS], //                       false once replan replaces the walk
    stations: [Station; STATIONS],
    kernels: [Kernel; KERNEL_SLOTS],
    runs: [Run; RUN_SLOTS],
    transients: [Transient; TRANSIENT_CAP],
    seq: u32,
    lights: [Light; LEVELS],
    reset_at: f64,
    max_at: f64,
    view: [u32; 4],
    stop: [u32; 2],
    orbit: i32,
    reduced: bool,
    tier: u32,
}

impl Engine {
    pub const ZERO: Engine = Engine {
        ready: false, input: [0; IN_CAP * RECORD], out: [0.0; OUT_LEN], prev: [0.0; OUT_LEN], ev: [0; EV_CAP * EV_SIZE],
        ev_len: 0,
        pending: [0; EV_CAP * EV_SIZE], pending_at: [0.0; EV_CAP], pending_len: 0, dist: [[0.0; NAV_CAP]; NAV_CAP],
        next: [[0; NAV_CAP]; NAV_CAP], agents: [Agent::ZERO; AGENTS], kept: [Route::ZERO; AGENTS],
        kept_at: [0.0; AGENTS], kept_ok: [false; AGENTS], stations: [Station { set: false, n: [0; 4] }; STATIONS],
        kernels: [Kernel { set: false, state: 0, egress: false, since: 0.0, pulse: false }; KERNEL_SLOTS],
        runs: [Run { used: false, count: 0, steps: [0; BOARD_STEPS] }; RUN_SLOTS],
        transients: [Transient { used: false, kind: 0, source: 0, target: 0, at: 0.0, dur: 0.0, families: 0, seq: 0 };
            TRANSIENT_CAP],
        seq: 0, lights: [Light { from: 0.0, to: 0.0, start: 0.0, created: 0.0, settled: false }; LEVELS], reset_at: 0.0,
        max_at: 0.0, view: [0; 4], stop: [0; 2], orbit: 0, reduced: false, tier: 0,
    };

    /// A fresh engine, initialised (native callers and the tests).
    #[cfg(not(target_arch = "wasm32"))]
    pub fn boxed() -> Box<Engine> {
        let mut e = Box::new(Engine::ZERO);
        e.init();
        e
    }

    // --- the ABI's operations ------------------------------------------------------------------------------------------------

    /// Resets every arena and setting and computes the shortest paths; the ABI version.
    pub fn init(&mut self) -> u32 {
        self.input.fill(0);
        self.out.fill(0.0);
        self.prev.fill(0.0);
        self.ev_len = 0;
        self.view = [390, 664, 0, 1000];
        self.stop = [0, 0];
        self.orbit = 0;
        self.reduced = false;
        self.tier = 0;
        self.seq = 0;
        self.paths();
        self.reset(0.0);
        self.ready = true;
        ABI_VERSION
    }

    fn ensure(&mut self) {
        if !self.ready {
            self.init();
        }
    }

    pub fn input_ptr(&mut self) -> *mut i32 {
        self.input.as_mut_ptr()
    }

    pub fn out(&self) -> &[f32] {
        &self.out
    }

    pub fn events(&self) -> &[i32] {
        &self.ev[..self.ev_len]
    }

    pub fn view(&mut self, w: u32, h: u32, occl: u32, dpr_milli: u32) {
        self.ensure();
        self.view = [w, h, occl, dpr_milli];
    }

    /// 0 building, 1 floor (a level index), 2 agent (a catalogue index); any other pair is ignored.
    pub fn stop(&mut self, kind: u32, idx: u32) {
        self.ensure();
        if kind == 0 || (kind == 1 && (idx as usize) < LEVELS) || (kind == 2 && (idx as usize) < AGENTS) {
            self.stop = [kind, if kind == 0 { 0 } else { idx }];
        }
    }

    pub fn orbit(&mut self, dx_milli: i32) {
        self.ensure();
        self.orbit = dx_milli.clamp(-ORBIT_MRAD, ORBIT_MRAD);
    }

    pub fn motion(&mut self, reduced: u32, tier: u32) {
        self.ensure();
        self.reduced = reduced != 0;
        self.tier = if tier > 3 { 3 } else { tier };
    }

    /// Applies the input buffer's first `n` records in order; 0, or the first bad record's code (nothing after it applied).
    pub fn ingest(&mut self, n: u32) -> i32 {
        self.ensure();
        if n as usize > IN_CAP {
            return ERR_CAPACITY;
        }
        for i in 0..n as usize {
            let mut rec = [0i32; RECORD];
            rec.copy_from_slice(&self.input[i * RECORD..(i + 1) * RECORD]);
            let code = self.apply(rec);
            if code != 0 {
                return code;
            }
        }
        0
    }

    /// Copies `records` into the input buffer, `IN_CAP` at a time, and ingests them (native callers and the tests).
    #[cfg(not(target_arch = "wasm32"))]
    pub fn ingest_records(&mut self, records: &[[i32; RECORD]]) -> i32 {
        for chunk in records.chunks(IN_CAP) {
            for (i, rec) in chunk.iter().enumerate() {
                self.input[i * RECORD..(i + 1) * RECORD].copy_from_slice(rec);
            }
            let code = self.ingest(chunk.len() as u32);
            if code != 0 {
                return code;
            }
        }
        0
    }

    // --- records --------------------------------------------------------------------------------------------------------------

    fn apply(&mut self, r: [i32; RECORD]) -> i32 {
        let code = check(&r);
        if code != 0 {
            return code;
        }
        let at = r[1] as f64;
        match r[0] {
            OP_RESET => {
                self.reset(at);
                return 0;
            }
            OP_PRESENCE => {
                let a = r[2] as usize;
                if self.agents[a].known && at < self.agents[a].last_at {
                    return ERR_PRESENCE_ORDER;
                }
                self.presence(at, a, r[3] as u8, r[4], r[5], r[6], r[7]);
            }
            OP_STATION => {
                self.stations[r[2] as usize] = Station { set: true, n: [r[4], r[5], r[6], r[7]] };
            }
            OP_KERNEL => {
                let k = &mut self.kernels[r[2] as usize];
                if !k.set || k.state != r[3] as u8 {
                    k.since = at;
                    k.pulse = at != self.reset_at;
                }
                k.set = true;
                k.state = r[3] as u8;
                k.egress = r[4] == 1;
            }
            OP_BOARD_STEP => self.runs[r[2] as usize].steps[r[3] as usize] = r[4] as u8,
            OP_TRANSIENT => self.transient(Transient { used: true, kind: r[2] as u8, source: r[3], target: r[4], at,
                dur: r[5] as f64, families: r[6], seq: 0 }),
            OP_RUN => {
                let run = &mut self.runs[r[2] as usize];
                run.used = true;
                run.count = r[3];
                self.relight(at);
            }
            _ => {
                self.runs[r[2] as usize] = Run { used: false, count: 0, steps: [0; BOARD_STEPS] };
                self.relight(at);
            }
        }
        if at > self.max_at {
            self.max_at = at;
        }
        0
    }

    fn reset(&mut self, at: f64) {
        for a in 0..AGENTS {
            self.agents[a] = Agent::ZERO;
            self.agents[a].state = S_IDLE;
            self.agents[a].since = NEVER;
            self.agents[a].place = -1;
            self.agents[a].target = -1;
            self.agents[a].pose_from = POSES[S_IDLE as usize];
            self.agents[a].pose_settled = true;
        }
        for s in self.stations.iter_mut() {
            *s = Station { set: false, n: [-1; 4] };
        }
        for k in self.kernels.iter_mut() {
            *k = Kernel { set: false, state: 0, egress: false, since: 0.0, pulse: false };
        }
        for run in self.runs.iter_mut() {
            *run = Run { used: false, count: 0, steps: [0; BOARD_STEPS] };
        }
        for t in self.transients.iter_mut() {
            t.used = false;
        }
        self.pending_len = 0;
        self.reset_at = at;
        self.max_at = at;
        let (node, dest) = self.places();
        for a in 0..AGENTS {
            self.agents[a].node = node[a];
            self.agents[a].dest = dest[a];
            self.agents[a].route = Route::settled(dest[a], at);
            self.kept_ok[a] = false;
        }
        for l in 0..LEVELS {
            let (to, _) = self.light_target(l);
            self.lights[l] = Light { from: to, to, start: at, created: at, settled: true };
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn presence(&mut self, at: f64, a: usize, state: u8, since: i32, flags: i32, place: i32, target: i32) {
        let first = !self.agents[a].known;
        if first || self.agents[a].state != state {
            if since == NEVER {
                self.agents[a].pose_settled = true;
            } else {
                let start = if first { min64(since as f64, at) } else { at };
                self.agents[a].pose_from = self.pose_at(a, at, false);
                self.agents[a].pose_start = start;
                self.agents[a].pose_settled = false;
            }
        }
        let ag = &mut self.agents[a];
        ag.known = true;
        ag.state = state;
        ag.since = since;
        ag.flags = flags;
        ag.place = place;
        ag.target = target;
        ag.last_at = at;
        self.replan(at, if first { Some(a) } else { None });
        self.relight(at);
    }

    fn transient(&mut self, mut t: Transient) {
        t.seq = self.seq;
        self.seq = self.seq.wrapping_add(1);
        let mut free = TRANSIENT_CAP;
        let mut oldest = 0;
        for i in 0..TRANSIENT_CAP {
            let x = &self.transients[i];
            if !x.used {
                if free == TRANSIENT_CAP {
                    free = i;
                }
            } else if older(x, &self.transients[oldest]) || !self.transients[oldest].used {
                oldest = i;
            }
        }
        if free < TRANSIENT_CAP {
            self.transients[free] = t;
        } else if !older(&t, &self.transients[oldest]) {
            self.transients[oldest] = t; //                   the oldest goes; a newcomer older than all is the one dropped
        }
    }

    // --- places, routes and lights (sections 4.3, 4.5, 7) ---------------------------------------------------------------------

    /// Each agent's destination node and point by section 4.5's rules.
    fn places(&self) -> ([usize; AGENTS], [V3; AGENTS]) {
        let mut node = [0usize; AGENTS];
        let mut point = [ZERO3; AGENTS];
        let mut share = [false; AGENTS];
        let mut queue = [0usize; AGENTS];
        let mut waiting = 0;
        for a in 0..AGENTS {
            if self.agents[a].state() == S_WAITING_OWNER {
                let mut k = waiting;
                while k > 0 && (self.agents[queue[k - 1]].since > self.agents[a].since) {
                    queue[k] = queue[k - 1];
                    k -= 1;
                }
                queue[k] = a;
                waiting += 1;
            }
        }
        for (k, &a) in queue[..waiting].iter().enumerate() {
            node[a] = if k < 3 { N_COUNTER + k } else { N_QUEUE + if k - 3 < 3 { k - 3 } else { 3 } };
            point[a] = NODE_POS[node[a]];
        }
        for a in 0..AGENTS {
            let ag = &self.agents[a];
            let state = ag.state();
            if state == S_WAITING_OWNER {
                continue;
            }
            let (n, side, shared) = match state {
                S_IDLE => (N_WINDOW + HOME_LEVEL[a] as usize, false, true),
                S_WORKING if ag.place >= 0 => (N_STATION + ag.place as usize, false, true),
                S_REVIEWING if ag.target >= 0 && (ag.target as usize) < AGENTS && ag.target as usize != a => {
                    (N_DESK + ag.target as usize, true, false)
                }
                S_REVIEWING if ag.target >= TARGET_STATION => (N_STATION + (ag.target - TARGET_STATION) as usize, false, true),
                _ => (N_DESK + a, false, false),
            };
            node[a] = n;
            share[a] = shared;
            point[a] = if side { add(NODE_POS[n], [SIDE_SLOT[0], 0.0, SIDE_SLOT[1]]) } else { NODE_POS[n] };
        }
        for a in 0..AGENTS {
            if share[a] {
                let k = (0..a).filter(|&b| share[b] && node[b] == node[a]).count();
                let ([side, back], f) = (crate::layout::share(node[a], k), node_face(node[a]));
                point[a] = add(NODE_POS[node[a]], [side * f[1] - back * f[0], 0.0, -side * f[0] - back * f[1]]);
            }
        }
        (node, point)
    }

    /// Recomputes every destination at instant `s` and re-routes the agents whose destination changed.
    fn replan(&mut self, s: f64, first: Option<usize>) {
        let (node, dest) = self.places();
        for a in 0..AGENTS {
            let ag = self.agents[a];
            let initial = first == Some(a);
            if !initial && node[a] == ag.node && dest[a] == ag.dest {
                continue;
            }
            // the seat it rises from: kept by a same-instant re-target, as the route's origin and start are
            let seat_from = if initial {
                0.0
            } else if ag.route.created == s {
                ag.seat_from
            } else {
                self.seat(a, s, self.pose_at(a, s, false)[4], false).0
            };
            let route = if initial {
                if ag.since == NEVER {
                    Route::settled(dest[a], s)
                } else {
                    let mut r = self.plan(NODE_POS[N_DESK + a], node[a], dest[a]);
                    r.start = min64(ag.since as f64, s);
                    r.created = s;
                    r.silent = true;
                    r
                }
            } else if ag.route.created == s {
                if ag.route.settled {
                    Route::settled(dest[a], s)
                } else {
                    let mut r = self.plan(ag.route.pts[0], node[a], dest[a]);
                    r.start = ag.route.start;
                    r.created = s;
                    r.silent = ag.route.silent;
                    if !r.silent {
                        self.floor_move(a, level_of(ag.route.pts[0][1]), NODE_LEVEL[node[a]], s);
                    }
                    r
                }
            } else {
                let (p, _, _) = ag.route.eval(s);
                let mut r = self.plan(p, node[a], dest[a]);
                r.start = s;
                r.created = s;
                self.floor_move(a, level_of(p[1]), NODE_LEVEL[node[a]], s);
                r
            };
            self.agents[a].node = node[a];
            self.agents[a].dest = dest[a];
            self.agents[a].route = route;
            self.agents[a].seat_from = seat_from;
            self.agents[a].route.resume = self.agents[a].route.start;
            self.kept_ok[a] = false;
        }
        self.stagger(s);
    }

    /// Keeps the bots apart (docs/AGENT_STUDIO.md section 17.4): no two come within WALK_CLEAR across the floor while their
    /// bodies overlap in height, walking, riding or standing, from instant `s` on. Every walk still under way at `s` is
    /// planned again from the way it had before `s`, in turn: each against the walks before it and every bot that stands
    /// from `s` on. A walk waits where it is (seated, standing, or stopped mid-way) for the earliest hold in HOLD_STEP steps
    /// up to HOLD_MAX that keeps clear; failing that it steps ASIDE off the aisle, to the back then the front, and waits
    /// there while the other passes. The turns go by agent index; a walk that none of these keeps clear goes first instead
    /// and the turns are taken again, at most AGENTS times; if no such order keeps every walk clear, each is taken again with
    /// its first walk held longer, LEADS times in steps of two HOLD_STEPs (so a walk after it has time to step aside). The
    /// plan kept has the fewest walks nothing keeps clear, then the widest gap; such a walk (a bot standing on its way for
    /// good, a walk too fast to step aside from) waits for the widest gap, earliest first. The records of one instant give
    /// one plan whatever their order.
    fn stagger(&mut self, s: f64) {
        let mut moving = [false; AGENTS];
        let mut order = [0usize; AGENTS];
        let mut m = 0;
        for a in 0..AGENTS {
            if self.kept_ok[a] && self.kept_at[a] == s {
                self.agents[a].route = self.kept[a];
            } else {
                self.kept[a] = self.agents[a].route;
                self.kept_at[a] = s;
                self.kept_ok[a] = true;
            }
            let r = &self.agents[a].route;
            moving[a] = !r.settled && r.n > 1 && r.end_ms() > s;
            if moving[a] {
                order[m] = a;
                m += 1;
            }
        }
        let mut best: Option<([Route; AGENTS], usize, f32)> = None;
        let mut tried = [[0usize; AGENTS]; AGENTS];
        let mut t = 0;
        'plans: for lead in 0..=LEADS {
            for o in 0..AGENTS {
                if lead == 0 {
                    tried[o] = order;
                    t = o + 1;
                } else if o >= t {
                    break;
                }
                let (plan, failed, fails, worst) = self.turns(&tried[o][..m], &moving, s, lead as f64 * HOLD_STEP * 2.0);
                if best.as_ref().is_none_or(|b| fails < b.1 || (fails == b.1 && worst > b.2)) {
                    best = Some((plan, fails, worst));
                }
                if fails == 0 {
                    break 'plans;
                }
                if lead == 0 {
                    match failed {
                        Some(k) if k > 0 => order[..=k].rotate_right(1),
                        _ => break,
                    }
                }
            }
        }
        if let Some((plan, _, _)) = best {
            for a in 0..AGENTS {
                self.agents[a].route = plan[a];
            }
        }
    }

    /// One plan of `stagger`'s, its first walk held `lead` ms at least: the routes with their holds, the turn of the first
    /// walk that nothing keeps clear, how many there are, and the narrowest gap.
    fn turns(&self, order: &[usize], moving: &[bool; AGENTS], s: f64, lead: f64) -> ([Route; AGENTS], Option<usize>, usize, f32) {
        let mut plan = [Route::ZERO; AGENTS];
        for a in 0..AGENTS {
            plan[a] = self.agents[a].route;
        }
        let (mut failed, mut fails, mut worst) = (None, 0, INF);
        for (k, &a) in order.iter().enumerate() {
            let route = plan[a];
            let mut others = [Route::ZERO; AGENTS];
            let mut n = 0;
            for b in (0..AGENTS).filter(|&b| b != a && (!moving[b] || order[..k].contains(&b))) {
                if near(&route, &plan[b]) {
                    others[n] = plan[b];
                    n += 1;
                }
            }
            let way = |c: usize, w: f64| match c {
                0 => Some(route.hold(s, w)),
                _ => route.aside(s, if c == 1 { -1.0 } else { 1.0 }, w),
            };
            let mut pick = None;
            'ways: for c in 0..3 {
                let mut w = if k == 0 && c == 0 { lead } else { 0.0 };
                while w <= HOLD_MAX {
                    match way(c, w) {
                        Some(r) if gap(&r, &others[..n], s, CLEAR_CHECK) >= CLEAR_CHECK => {
                            pick = Some(r);
                            break 'ways;
                        }
                        Some(_) => w += HOLD_STEP,
                        None => break,
                    }
                }
            }
            if pick.is_none() {
                let mut widest = (-1.0f32, 0.0);
                let mut w = 0.0;
                while w <= HOLD_MAX {
                    let g = gap(&route.hold(s, w), &others[..n], s, -1.0);
                    if g > widest.0 {
                        widest = (g, w);
                    }
                    w += HOLD_STEP;
                }
                failed = failed.or(Some(k));
                fails += 1;
                worst = min(worst, widest.0);
                pick = Some(route.hold(s, widest.1));
            }
            plan[a] = pick.unwrap_or(route);
        }
        (plan, failed, fails, worst)
    }

    /// Queues a floor-move event at instant `s`, or updates the one this agent already has at `s`.
    fn floor_move(&mut self, a: usize, from: u8, to: u8, s: f64) {
        let found = (0..self.pending_len).find(|&i| self.pending[i * EV_SIZE + 1] == a as i32 && self.pending_at[i] == s);
        if let Some(i) = found {
            if from == to {
                for j in i..self.pending_len - 1 {
                    self.pending.copy_within((j + 1) * EV_SIZE..(j + 2) * EV_SIZE, j * EV_SIZE);
                    self.pending_at[j] = self.pending_at[j + 1];
                }
                self.pending_len -= 1;
            } else {
                self.pending[i * EV_SIZE + 3] = to as i32;
            }
            return;
        }
        if from == to {
            return;
        }
        if self.pending_len == EV_CAP {
            self.pending.copy_within(EV_SIZE.., 0); //    the oldest goes: toasts are visual only, one shows at a time
            self.pending_at.copy_within(1.., 0);
            self.pending_len -= 1;
        }
        let i = self.pending_len;
        self.pending[i * EV_SIZE..(i + 1) * EV_SIZE].copy_from_slice(&[EV_FLOOR_MOVE, a as i32, from as i32, to as i32]);
        self.pending_at[i] = s;
        self.pending_len += 1;
    }

    /// Floyd-Warshall over the navigation nodes (ties keep the lower node index: a path changes only for a shorter one).
    fn paths(&mut self) {
        for i in 0..NAV_CAP {
            for j in 0..NAV_CAP {
                self.dist[i][j] = if i == j { 0.0 } else { INF };
                self.next[i][j] = j as u8;
            }
        }
        for i in 0..NODES {
            for j in 0..NODES {
                if let Some(w) = edge(i, j) {
                    self.dist[i][j] = w;
                }
            }
        }
        for k in 0..NODES {
            for i in 0..NODES {
                for j in 0..NODES {
                    let s = self.dist[i][k] + self.dist[k][j];
                    if s < self.dist[i][j] - EPS {
                        self.dist[i][j] = s;
                        self.next[i][j] = self.next[i][k];
                    }
                }
            }
        }
    }

    /// The node path from `i` to `j` (the tests).
    #[cfg(not(target_arch = "wasm32"))]
    pub fn path(&self, i: usize, j: usize) -> Vec<usize> {
        let mut out = vec![i];
        let mut k = i;
        while k != j {
            k = self.next[k][j] as usize;
            out.push(k);
        }
        out
    }

    /// The route from `origin` to `dest` beside `node`: into the graph by the cheapest node of the origin's level, the
    /// destination on a tie (or, inside the shaft, by the lift node below or above), then the shortest path, then the last
    /// step to the point. Not timed from a start: the caller sets `start` and `created`.
    fn plan(&self, origin: V3, node: usize, dest: V3) -> Route {
        let level = origin[1] / LEVEL_H;
        let in_shaft = abs(origin[0] - LIFT_X) < 1.0e-3 && abs(level - floor(level + 0.5)) > EPS;
        let (mut best, mut cost) = (node, INF * 2.0);
        for c in 0..NODES {
            let enter = if in_shaft {
                if !is_lift(c) || abs(NODE_POS[c][1] - origin[1]) > LEVEL_H {
                    continue;
                }
                abs(NODE_POS[c][1] - origin[1]) / LEVEL_H * LIFT_PER_LEVEL
            } else {
                if NODE_LEVEL[c] != level_of(origin[1]) {
                    continue;
                }
                flat(origin, NODE_POS[c]) / WALK
            };
            // a tie goes straight to the destination: a tie means the nodes between lie on the way, and another agent may
            // stand at one (a counter slot to the next but one, a station's sharer past the station to the next)
            let total = enter + self.dist[c][node];
            if total < cost - EPS || (total <= cost + EPS && c == node) {
                (best, cost) = (c, total);
            }
        }
        let mut r = Route::ZERO;
        r.push(origin);
        r.push(NODE_POS[best]);
        let mut k = best;
        let mut hops = 0;
        while k != node && hops < NODES {
            k = self.next[k][node] as usize;
            r.push(NODE_POS[k]);
            hops += 1;
        }
        // a spot beside the node (a sharer's, a reviewer's side slot) is reached from the aisle, not through the node, where
        // another agent stands or sits
        if dest != NODE_POS[node] && r.n > 1 && r.end() == NODE_POS[node] {
            r.n -= 1;
        }
        r.push(dest);
        // every step across a floor by the aisle (by_aisle)
        let mut out = Route::ZERO;
        for i in 0..r.n {
            if i > 0 {
                by_aisle(&mut out, r.pts[i - 1], r.pts[i]);
            }
            out.push(r.pts[i]);
        }
        out.time();
        out
    }

    fn pose_at(&self, a: usize, t: f64, cut: bool) -> [f32; 5] {
        let ag = &self.agents[a];
        let to = POSES[ag.state() as usize];
        let u = ((t - ag.pose_start) / BLEND_MS) as f32;
        if ag.pose_settled || cut || u >= 1.0 {
            return to;
        }
        let f = smoothstep(u);
        let mut p = [0.0f32; 5];
        for i in 0..5 {
            p[i] = ag.pose_from[i] + (to[i] - ag.pose_from[i]) * f;
        }
        p
    }

    /// The seat drop at `t` and whether it is still blending (section 3.4): the pose's `drop` only at the agent's own desk
    /// once its route has arrived, blended in over 300 ms from the arrival instant; leaving, the drop the route began with
    /// blends out over its first 300 ms, so the agent rises as it sets off. Settled routes and cut motion take the drop the
    /// place gives at once.
    fn seat(&self, a: usize, t: f64, drop: f32, cut: bool) -> (f32, bool) {
        let ag = &self.agents[a];
        let r = &ag.route;
        let home = ag.node == N_DESK + a;
        if cut || r.settled {
            return (if home { drop } else { 0.0 }, false);
        }
        let u = ((t - r.start) / BLEND_MS) as f32;
        let leaving = ag.seat_from != 0.0 && u < 1.0;
        let mut seat = if leaving { ag.seat_from * (1.0 - smoothstep(u)) } else { 0.0 };
        let mut blending = leaving;
        let arrive = r.end_ms();
        if home && t >= arrive {
            let v = ((t - arrive) / BLEND_MS) as f32;
            seat = max(seat, drop * smoothstep(v));
            blending |= drop != 0.0 && v < 1.0;
        }
        (seat, blending)
    }

    fn quiet(&self) -> bool {
        !self.runs.iter().any(|r| r.used) && self.agents.iter().all(|a| a.state() == S_IDLE)
    }

    /// A level's light and the delay before it moves: 100 % with a non-idle agent placed on it, 30 % otherwise; the quiet
    /// lab (no run, every agent idle) darkens from the roof down 300 ms apart, the lobby kept at 30 % (section 4.3).
    fn light_target(&self, l: usize) -> (f32, f64) {
        if self.quiet() {
            return if l == 0 { (0.3, 0.0) } else { (0.0, (LEVELS - 1 - l) as f64 * BLEND_MS) };
        }
        let busy = (0..AGENTS).any(|a| NODE_LEVEL[self.agents[a].node] as usize == l && self.agents[a].state() != S_IDLE);
        (if busy { 1.0 } else { 0.3 }, 0.0)
    }

    fn relight(&mut self, s: f64) {
        for l in 0..LEVELS {
            let (to, delay) = self.light_target(l);
            let li = &mut self.lights[l];
            if to == li.to {
                continue;
            }
            if li.created == s && li.settled {
                li.from = to;
                li.to = to;
            } else if li.created == s {
                li.to = to;
                li.start = s + delay;
            } else {
                *li = Light { from: li.value(s, false), to, start: s + delay, created: s, settled: false };
            }
        }
    }

    /// Where a transient's source or target sits: an agent's home desk or a station's place.
    fn place_point(code: i32) -> Option<V3> {
        if code >= 0 && (code as usize) < AGENTS {
            Some(NODE_POS[N_DESK + code as usize])
        } else if code >= TARGET_STATION && ((code - TARGET_STATION) as usize) < STATIONS {
            Some(NODE_POS[N_STATION + (code - TARGET_STATION) as usize])
        } else {
            None
        }
    }

    // --- the frame -------------------------------------------------------------------------------------------------------

    /// Where agent `a`'s route puts it at `t`, with full motion (the tests).
    pub fn position(&self, a: usize, t: f64) -> [f32; 3] {
        self.agents[a].route.eval(t).0
    }

    /// Agent `a`'s destination point and its level (the tests).
    pub fn destination(&self, a: usize) -> ([f32; 3], u8) {
        (self.agents[a].dest, NODE_LEVEL[self.agents[a].node])
    }

    /// Computes the frame at `t` (at least the latest ingested `at_ms`); the dirty bits of section 30.4.
    pub fn step(&mut self, t_ms: f64) -> u32 {
        self.ensure();
        let t = if t_ms > self.max_at { t_ms } else { self.max_at };
        let n = self.pending_len * EV_SIZE;
        self.ev[..n].copy_from_slice(&self.pending[..n]);
        self.ev_len = n;
        self.pending_len = 0;
        self.prev.copy_from_slice(&self.out);
        self.out.fill(0.0);
        let mut f = Frame { counts: [0; FAMILIES], anim: false, looping: false, shaft: [false; LEVELS], chute: [false; LEVELS] };
        let mut pos = [ZERO3; AGENTS];
        for a in 0..AGENTS {
            pos[a] = self.draw_agent(a, t, &mut f);
        }
        self.draw_transients(t, &mut f);
        self.draw_stations(t, &mut f);
        let (view, proj) = self.camera(&pos);
        self.out[OUT_CAMERA..OUT_CAMERA + 16].copy_from_slice(&view);
        self.out[OUT_CAMERA + 16..OUT_CAMERA + 32].copy_from_slice(&proj);
        self.anchors(&view, &proj, &pos);
        for l in 0..LEVELS {
            let li = self.lights[l];
            self.out[OUT_LIGHTS + l] = li.value(t, self.reduced);
            if li.from != li.to && t < li.start + BLEND_MS && !(self.reduced && t >= li.start) {
                f.anim = true;
            }
            let here = |a: &Agent| NODE_LEVEL[a.node] as usize == l;
            let o = OUT_LEVELS + 3 * l;
            self.out[o] = self.agents.iter().filter(|a| here(a)).count() as f32;
            self.out[o + 1] = self.agents.iter().filter(|a| here(a) && a.state() == S_WAITING_OWNER).count() as f32;
            self.out[o + 2] = self.agents.iter().filter(|a| here(a) && a.state() == S_BLOCKED).count() as f32;
        }
        for (i, c) in f.counts.iter().enumerate() {
            self.out[OUT_COUNTS + i] = *c as f32;
        }
        let mut dirty = 0u32;
        for (bit, lo, hi) in [(DIRTY_MATRICES, 0, OUT_ANCHORS), (DIRTY_ANCHORS, OUT_ANCHORS, OUT_CAMERA),
                              (DIRTY_CAMERA, OUT_CAMERA, OUT_LIGHTS), (DIRTY_LIGHTS, OUT_LIGHTS, OUT_LEN)] {
            if self.out[lo..hi].iter().zip(&self.prev[lo..hi]).any(|(x, y)| x.to_bits() != y.to_bits()) {
                dirty |= 1 << bit;
            }
        }
        if self.ev_len > 0 {
            dirty |= 1 << DIRTY_EVENTS;
        }
        if f.anim || f.looping {
            dirty |= 1 << DIRTY_ANIMATING;
        }
        if f.looping && !f.anim {
            dirty |= 1 << DIRTY_LOOPING;
        }
        dirty
    }

    fn put(&mut self, f: &mut Frame, family: usize, m: &M4, palette: usize) {
        let i = f.counts[family];
        if i < FAMILY_CAP[family] {
            let o = MAT_OFF[family] + 16 * i;
            self.out[o..o + 16].copy_from_slice(m);
            self.out[PAL_OFF[family] + i] = palette as f32;
            f.counts[family] = i + 1;
        }
    }

    /// The agent's figure at `t` (docs/CONSOLE_DESIGN.md section 3): a lab coat that reaches the floor, a round head, goggles
    /// for eyes, two arms, its role prop and its badge; seated only at its own desk; at a station it faces STATION_FACE.
    fn draw_agent(&mut self, a: usize, t: f64, f: &mut Frame) -> V3 {
        let ag = self.agents[a];
        let state = ag.state();
        let cut = self.reduced || self.tier >= 2;
        let looping = !self.reduced && self.tier < 3;
        let (mut p, moving, dir) = if cut { (ag.route.end(), false, [0.0, 1.0]) } else { ag.route.eval(t) };
        let mut pose = self.pose_at(a, t, self.reduced);
        let (seat, seating) = self.seat(a, t, pose[4], cut);
        let mut roll = 0.0;
        if moving {
            f.anim = true; //                                    a step: bob, roll, and the arms swing in opposite phase,
            let r = &ag.route; //                                stepping from the route's start, eased by the gait
            let w = r.gait(t) * sin(TAU * phase(r.walked(t).0, STEP_MS));
            p[1] += 0.06 * abs(w);
            roll = 0.07 * w;
            pose[2] += 0.4 * w;
            pose[3] -= 0.4 * w;
        }
        if seating || (!self.reduced && !ag.pose_settled && t - ag.pose_start < BLEND_MS) {
            f.anim = true;
        }
        let rest = if ag.node >= N_STATION && ag.node < N_STATION + STATIONS {
            node_face(ag.node)
        } else if state == S_REVIEWING || state == S_HANDING_OFF {
            [1.0, 0.0]
        } else {
            [0.0, 1.0]
        };
        let mut breathe = 1.0;
        if looping && (state == S_WORKING || state == S_THINKING || state == S_REVIEWING) {
            f.looping = true;
            if state == S_WORKING {
                let osc = 0.12 * sin(TAU * phase(t, 250.0)); //  typing at 4 Hz
                pose[2] += osc;
                pose[3] -= osc;
            } else if state == S_THINKING {
                let s = sin(PI * phase(t, 2000.0));
                breathe = 0.85 + 0.15 * s * s;
            } else {
                pose[1] += 0.08 * sin(TAU * phase(t, 1500.0));
            }
        }
        let e = t - ag.since as f64;
        let ringing = state == S_WAITING_OWNER && ag.since != NEVER && !self.reduced && e >= 0.0 && e < WAVE_MS;
        if ringing {
            pose[3] += 0.25 * sin(TAU * phase(e, 1000.0)); //    it waves with the ring's three beats
            f.anim = true;
        }
        let held = !cut && ag.route.walked(t).1 && ag.route.pause > 0.0; //  stopped mid-way: still facing its way
        let mut base = mul(&translate(p), &face(if moving || held { dir } else { rest }));
        if moving {
            base = mul(&base, &rot_z(roll));
        }
        let hip = mul(&at(&base, [0.0, 0.42 - seat, 0.0]), &rot_x(pose[0]));
        let neck = mul(&at(&hip, [0.0, 0.55, 0.0]), &rot_x(pose[1]));
        let colour = P_C1 + a;
        // the coat's hem stays on the floor: seated, it is shorter by the seat drop
        self.put(f, F_BODIES, &mul(&hip, &trs([0.0, 0.05 + seat / 2.0, 0.0], [0.62, 0.95 - seat, 0.56])), colour);
        self.put(f, F_HEADS, &mul(&neck, &trs([0.0, 0.23, 0.0], [0.48, 0.48, 0.48])),
                 if state == S_WAITING { P_INK_FAINT } else { P_INK_DIM });
        self.put(f, F_VISORS, &mul(&neck, &trs([0.0, 0.26, 0.21], [0.34 * breathe, 0.15, 0.08])),
                 if state == S_WORKING || state == S_THINKING { P_ACCENT } else { P_INK_FAINT });
        let left = mul(&at(&hip, [-0.33, 0.45, 0.0]), &rot_x(pose[2]));
        let right = mul(&at(&hip, [0.33, 0.45, 0.0]), &rot_x(pose[3]));
        let arm = trs([0.0, -0.24, 0.0], [0.15, 0.5, 0.15]);
        self.put(f, F_ARMS, &mul(&left, &arm), colour);
        self.put(f, F_ARMS, &mul(&right, &arm), colour);
        let desk = NODE_POS[N_DESK + a];
        let (prop, palette) = match a {
            0 => (mul(&neck, &trs([0.0, 0.26, 0.0], [0.56, 0.56, 0.56])), P_INK),             // headset over the head
            1 => (mul(&mul(&at(&neck, [0.2, 0.45, 0.0]), &rot_z(-0.45)), &trs(ZERO3, [0.05, 0.42, 0.05])), P_INK), // pencil
            2 => (mul(&neck, &trs([0.0, 0.26, 0.25], [0.44, 0.17, 0.04])), P_INK),            // glasses over the goggles
            3 => (mul(&neck, &trs([0.0, 0.42, 0.0], [0.56, 0.2, 0.56])), P_INK),              // hard hat
            4 => (trs(add(desk, [0.0, 1.0, 1.1]), [1.3, 0.42, 0.06]),                          // the monitor bank on its desk
                  if state == S_WORKING { P_SCREEN } else { P_INK_FAINT }),
            5 => (mul(&left, &trs([0.0, -0.5, 0.14], [0.26, 0.08, 0.34])), P_INK),            // page stack
            _ => (mul(&right, &trs([0.0, -0.58, 0.1], [0.2, 0.2, 0.03])), P_INK),             // magnifier
        };
        self.put(f, F_PROPS + a, &prop, palette);
        if state != S_IDLE {
            let mut s = 0.22;
            if ag.since != NEVER && !self.reduced && e >= 0.0 {
                if ringing {
                    let q = sin(PI * phase(e, 1000.0)); //   a ring pulses three times at 1 Hz, then stays steady
                    s *= 1.0 + 0.35 * q * q;
                } else if state == S_DONE && e < 400.0 {
                    s *= smoothstep((e / 400.0) as f32);
                    f.anim = true;
                }
            }
            let badge = match state {
                S_WAITING_OWNER => P_WARNING,
                S_BLOCKED => P_CRITICAL,
                S_DONE => P_GOOD,
                _ if ag.flags & FLAG_DEGRADED != 0 => P_SERIOUS,
                _ => P_INK_DIM,
            };
            self.put(f, F_BADGES, &trs(add(p, [0.0, 1.75 - seat, 0.0]), [s, s, s]), badge);
        }
        p
    }

    /// Capsules and markers of the transients active at `t` (section 4.6); the shaft or chute segment under a moving capsule.
    fn draw_transients(&mut self, t: f64, f: &mut Frame) {
        let cut = self.reduced || self.tier >= 2;
        // drawn oldest first (at_ms, then ingest order), so an eviction's slot reuse never reorders the frame
        let mut order = [0usize; TRANSIENT_CAP];
        let mut n_used = 0;
        for i in 0..TRANSIENT_CAP {
            if self.transients[i].used {
                let mut k = n_used;
                while k > 0 && older(&self.transients[i], &self.transients[order[k - 1]]) {
                    order[k] = order[k - 1];
                    k -= 1;
                }
                order[k] = i;
                n_used += 1;
            }
        }
        for &i in &order[..n_used] {
            let tr = self.transients[i];
            if t < tr.at || t >= tr.at + tr.dur {
                continue;
            }
            f.anim = true;
            let e = t - tr.at;
            let (src, dst) = (Engine::place_point(tr.source), Engine::place_point(tr.target));
            let colour = if tr.source >= 0 && (tr.source as usize) < AGENTS { P_C1 + tr.source as usize } else { P_INK };
            match tr.kind {
                TK_HANDOFF | TK_ENVELOPE | TK_DELIVERY => {
                    let mut fams = [0usize; 3];
                    let mut n = 0;
                    while n < 3 && (tr.families >> (4 * n)) & 0xF != 0 {
                        fams[n] = ((tr.families >> (4 * n)) & 0xF) as usize - 1;
                        n += 1;
                    }
                    if n == 0 {
                        fams[0] = if tr.kind == TK_HANDOFF { FAMILY_CRATE } else { FAMILY_FOLIO };
                        n = 1;
                    }
                    let travel = max64(tr.dur - CAPSULE_STAGGER_MS * (n - 1) as f64, 1.0);
                    for (k, fam) in fams[..n].iter().enumerate() {
                        let ek = e - CAPSULE_STAGGER_MS * k as f64;
                        if ek < 0.0 {
                            continue;
                        }
                        let u = clamp01((ek / travel) as f32);
                        let p = match (src, dst) {
                            (Some(s), Some(d)) if !cut => capsule(tr.kind, s, d, u),
                            (_, Some(d)) => add(d, [0.0, CARRY_Y, 0.0]),
                            (Some(s), None) => add(s, [0.0, CARRY_Y, 0.0]),
                            (None, None) => continue,
                        };
                        let column = floor((p[1] - CARRY_Y) / LEVEL_H);
                        let l = if column < 0.0 { 0 } else if column > 5.0 { 5 } else { column as usize };
                        if abs(p[0] - LIFT_X) < 0.05 {
                            f.shaft[l] = true;
                        }
                        if abs(p[0] - CHUTE_X) < 0.05 {
                            f.chute[l] = true;
                        }
                        self.put(f, F_CAPSULES + fam, &trs(p, [0.3, 0.3, 0.3]), colour);
                    }
                }
                TK_GATE_DECIDED => {
                    let u = if cut { 0.0 } else { clamp01((e / tr.dur) as f32) };
                    let s = 0.22 * (1.0 - u); //                 the slot lamp goes out, on the counter
                    let p = add(STATION_PROP[ST_OWNER as usize], [0.0, 1.1, 0.0]);
                    self.put(f, F_MARKERS, &trs(p, [s, s, s]), colour);
                }
                _ => {
                    let Some(d) = dst.or(src) else { continue };
                    let (m, palette) = if tr.kind == TK_VERDICT {
                        let drop = if cut { 0.0 } else { 1.2 * (1.0 - smoothstep((e / BLEND_MS) as f32)) };
                        (trs(add(d, [0.0, 0.8 + drop, 0.7]), [0.3, 0.08, 0.3]), P_GOOD) //   a stamp lands on the desk top
                    } else {
                        (trs(add(d, [0.0, 2.2, 0.0]), [0.08, 0.5, 0.08]), P_SERIOUS) //       a flag over the desk
                    };
                    self.put(f, F_MARKERS, &m, palette);
                }
            }
        }
    }

    /// Kernel columns, the pegboard, the dimension strings, the counter's slot lamps, the shaft and chute segments.
    fn draw_stations(&mut self, t: f64, f: &mut Frame) {
        let looping = !self.reduced && self.tier < 3;
        let ks = self.stations[ST_KERNELS as usize];
        let n = if ks.set { ks.n[0].clamp(0, KERNEL_SLOTS as i32) as usize } else { 0 };
        let rack = STATION_PROP[ST_KERNELS as usize]; //       the columns stand on the freestanding rack's two shelves
        let mut egress = false;
        for i in 0..n {
            let k = self.kernels[i];
            egress |= k.set && k.egress;
            let mut h = if k.state >= K_OOM { 0.8 } else { 0.5 };
            let palette = match k.state {
                K_IDLE => P_ACCENT,
                K_QUEUED if looping && phase(t, 1000.0) >= 0.5 => P_INK_FAINT,
                K_QUEUED => P_WARNING,
                K_OOM => P_CRITICAL,
                _ => P_SERIOUS,
            };
            if k.state == K_QUEUED && looping {
                f.looping = true; //                              1 Hz: under the 2 Hz of section 7
            }
            if k.state >= K_OOM && k.pulse && !self.reduced && t - k.since < 500.0 {
                h *= 1.0 + 0.4 * sin(PI * ((t - k.since) / 500.0) as f32); //   an oom or a timeout pulses once
                f.anim = true;
            }
            let c = add(rack, [-1.05 + 0.3 * (i % 8) as f32, 0.25 + 0.6 * (i / 8) as f32 + h / 2.0, 0.14]);
            self.put(f, F_KERNELS, &trs(c, [0.18, h, 0.18]), palette);
        }
        if egress {
            self.put(f, F_KERNELS, &trs(add(rack, [0.0, 1.75, 0.14]), [0.2, 0.2, 0.2]), P_WARNING);
        }
        let board = STATION_PROP[ST_DAG_BOARD as usize]; //    the pegs on the freestanding board's front face
        for k in 0..RUN_SLOTS {
            let run = self.runs[k];
            if !run.used {
                continue;
            }
            let m = run.count.clamp(0, BOARD_STEPS as i32) as usize;
            for j in 0..m {
                let state = run.steps[j];
                let size = if state == B_PENDING { 0.07 } else { 0.13 };
                let palette = [P_INK_FAINT, P_ACCENT, P_INK, P_CRITICAL, P_LINE][state as usize];
                let peg = [board[0] - 2.8 + 0.18 * (j % 32) as f32, board[1] + 1.95 - 0.2 * (2 * k + j / 32) as f32,
                    board[2] + 0.06];
                self.put(f, F_PEGBOARD, &trs(peg, [size, size, 0.04]), palette);
            }
            for j in 0..m {
                let state = run.steps[j];
                let y = ROOF_Y * (j as f32 + 0.5) / m as f32;
                let w = if state == B_RUNNING { 0.42 } else { 0.3 };
                let palette = match state { B_DONE => P_INK, B_RUNNING => P_ACCENT, B_FAILED => P_CRITICAL, _ => P_INK_FAINT };
                self.put(f, F_DIMENSION, &trs([DIM_X + DIM_STEP * k as f32, y, DEPTH], [w, 0.05, 0.05]), palette);
            }
        }
        for k in 0..3 {
            let who = (0..AGENTS).find(|&a| self.agents[a].node == N_COUNTER + k);
            let lamp = add(NODE_POS[N_COUNTER + k], [0.0, 0.82, 0.6]); //   on the counter top (0.8 u) in front of the slot
            self.put(f, F_SLOT_LAMPS, &trs(lamp, [0.22, 0.12, 0.22]), who.map_or(P_INK_FAINT, |a| P_C1 + a));
        }
        for (x, w, lit) in [(LIFT_X, LIFT_W, f.shaft), (CHUTE_X, CHUTE_W, f.chute)] {
            for l in 0..LEVELS {
                let seg = [x, l as f32 * LEVEL_H + LEVEL_H / 2.0, AISLE_Z + w / 2.0 + 0.05];
                self.put(f, F_SPINE, &trs(seg, [0.08, LEVEL_H - 0.2, 0.08]), if lit[l] { P_ACCENT } else { P_LINE });
            }
        }
    }

    /// The camera of the current stop (section 4.4): orthographic, a high three-quarter view per stop (the building 40/28
    /// degrees; a floor 34 degrees up, at 40 degrees on a landscape stage and 58 on a portrait one, framing its plate and the
    /// lift; an agent 40/22 degrees, in the upper third), the front elevation at tier 3, fitted to the stage minus the
    /// sheet's occlusion; (view, projection).
    fn camera(&self, pos: &[V3; AGENTS]) -> (M4, M4) {
        let w = if self.view[0] == 0 { 1.0 } else { self.view[0] as f32 };
        let h = if self.view[1] == 0 { 1.0 } else { self.view[1] as f32 };
        let occl = min(self.view[2] as f32, h * 0.75);
        let vh = h - occl;
        let orbit = if self.stop[0] == 0 { 0.0 } else { self.orbit as f32 / 1000.0 };
        let (az0, el0, lo, hi, focus, third) = match self.stop {
            [1, l] => {
                let y = l as f32 * LEVEL_H;
                let az = if w < vh { FLOOR_AZIMUTH_PORTRAIT_DEG } else { AZIMUTH_DEG };
                (az, FLOOR_ELEVATION_DEG, [-0.2, y - 0.3, 0.0], [LIFT_X + LIFT_W / 2.0, y + LEVEL_H + 0.4, DEPTH], None, false)
            }
            [2, a] => {
                let c = add(pos[a as usize], [0.0, 0.9, 0.0]);
                (AZIMUTH_DEG, AGENT_ELEVATION_DEG, sub(c, AGENT_BOX), add(c, AGENT_BOX), Some(c), true)
            }
            _ => (AZIMUTH_DEG, ELEVATION_DEG, [MARK_X - 0.8, 0.0, 0.0], [DIM_X + DIM_STEP * 2.0 + 0.4, ROOF_Y + 0.6, DEPTH], None,
                  false),
        };
        let (az, el) = if self.tier >= 3 { (0.0, 0.0) } else { (deg(az0) + orbit, deg(el0)) };
        let centre = focus.unwrap_or(lerp(lo, hi, 0.5));
        let d = [sin(az) * cos(el), sin(el), cos(az) * cos(el)];
        let rl = sqrt(d[2] * d[2] + d[0] * d[0]);
        let r = [d[2] / rl, 0.0, -d[0] / rl];
        let u = [r[1] * -d[2] - r[2] * -d[1], r[2] * -d[0] - r[0] * -d[2], r[0] * -d[1] - r[1] * -d[0]]; // r x (-d)
        let (mut ex, mut ey) = (0.0f32, 0.0f32);
        for i in 0..8 {
            let pick = |bit: usize, k: usize| if i & bit == 0 { lo[k] } else { hi[k] };
            let c = [pick(1, 0), pick(2, 1), pick(4, 2)];
            ex = max(ex, abs(dot(r, sub(c, centre))));
            ey = max(ey, abs(dot(u, sub(c, centre))));
        }
        let s = max(2.0 * ex / w, 2.0 * ey / vh) * 1.04;
        let (left, right) = (-s * w / 2.0, s * w / 2.0);
        let top = if third { s * vh / 3.0 } else { s * vh / 2.0 };
        let bottom = top - s * h;
        let eye = add(centre, [d[0] * 50.0, d[1] * 50.0, d[2] * 50.0]);
        let view =
            [r[0], u[0], d[0], 0.0, r[1], u[1], d[1], 0.0, r[2], u[2], d[2], 0.0, -dot(r, eye), -dot(u, eye), -dot(d, eye), 1.0];
        let (near, far) = (1.0f32, 100.0f32);
        let mut proj = [0.0f32; 16];
        proj[0] = 2.0 / (right - left);
        proj[5] = 2.0 / (top - bottom);
        proj[10] = -2.0 / (far - near);
        proj[12] = -(right + left) / (right - left);
        proj[13] = -(top + bottom) / (top - bottom);
        proj[14] = -(far + near) / (far - near);
        proj[15] = 1.0;
        (view, proj)
    }

    /// The label anchors in CSS px from the stage's top-left, snapped to device pixels; visible when on the stage above the
    /// sheet: agents, stations, levels (the elevation marks), run strings (occupied slots only), callout heads.
    fn anchors(&mut self, view: &M4, proj: &M4, pos: &[V3; AGENTS]) {
        let w = self.view[0] as f32;
        let h = self.view[1] as f32;
        let occl = self.view[2] as f32;
        let k = if self.view[3] == 0 { 1.0 } else { self.view[3] as f32 / 1000.0 };
        for i in 0..ANCHORS {
            let (p, present) = match i {
                _ if i < ANCHOR_STATIONS => (add(pos[i], [0.0, 2.05, 0.0]), true), //   above the badge: no tag on a face
                _ if i < ANCHOR_LEVELS => (STATION_ANCHOR[i - ANCHOR_STATIONS], true),
                _ if i < ANCHOR_RUNS => ([MARK_X, (i - ANCHOR_LEVELS) as f32 * LEVEL_H + 0.5, DEPTH], true),
                _ if i < ANCHOR_CALLOUTS => {
                    let slot = i - ANCHOR_RUNS;
                    ([DIM_X + DIM_STEP * slot as f32, ROOF_Y + 0.6, DEPTH], self.runs[slot].used)
                }
                _ => (add(pos[i - ANCHOR_CALLOUTS], [0.8, 2.6, 0.0]), true),
            };
            let cx = view[0] * p[0] + view[4] * p[1] + view[8] * p[2] + view[12];
            let cy = view[1] * p[0] + view[5] * p[1] + view[9] * p[2] + view[13];
            let nx = proj[0] * cx + proj[12];
            let ny = proj[5] * cy + proj[13];
            let x = floor((nx + 1.0) * 0.5 * w * k + 0.5) / k;
            let y = floor((1.0 - ny) * 0.5 * h * k + 0.5) / k;
            let visible = present && x >= 0.0 && x <= w && y >= 0.0 && y <= h - occl;
            let o = OUT_ANCHORS + 3 * i;
            self.out[o] = x;
            self.out[o + 1] = y;
            self.out[o + 2] = if visible { 1.0 } else { 0.0 };
        }
    }
}

fn min64(a: f64, b: f64) -> f64 {
    if b < a { b } else { a }
}

fn max64(a: f64, b: f64) -> f64 {
    if b > a { b } else { a }
}

fn older(a: &Transient, b: &Transient) -> bool {
    a.at < b.at || (a.at == b.at && a.seq < b.seq)
}

fn code_ok(c: i32) -> bool {
    c == -1 || (0..AGENTS as i32).contains(&c) || (TARGET_STATION..TARGET_STATION + STATIONS as i32).contains(&c)
}

fn zeros(r: &[i32]) -> bool {
    r.iter().all(|&x| x == 0)
}

/// Section 30.4's ranges for each op; blank fields are 0 and absent numbers -1.
fn check(r: &[i32; RECORD]) -> i32 {
    let ok = match r[0] {
        OP_RESET => zeros(&r[2..]),
        OP_PRESENCE => (0..AGENTS as i32).contains(&r[2]) && (0..11).contains(&r[3]) && (0..64).contains(&r[5])
            && (-1..STATIONS as i32).contains(&r[6]) && code_ok(r[7]),
        OP_STATION => (0..STATIONS as i32).contains(&r[2]) && (0..5).contains(&r[3]) && r[4..].iter().all(|&n| n >= -1),
        OP_KERNEL => (0..KERNEL_SLOTS as i32).contains(&r[2]) && (0..4).contains(&r[3]) && (0..2).contains(&r[4])
            && zeros(&r[5..]),
        OP_BOARD_STEP => (0..RUN_SLOTS as i32).contains(&r[2]) && (0..BOARD_STEPS as i32).contains(&r[3])
            && (0..5).contains(&r[4]) && zeros(&r[5..]),
        OP_TRANSIENT => {
            let fams = r[6];
            let packed = (0..3).all(|i| {
                let nib = (fams >> (4 * i)) & 0xF;
                nib <= 7 && (nib != 0 || (fams >> (4 * i)) == 0)
            });
            (0..6).contains(&r[2]) && code_ok(r[3]) && code_ok(r[4]) && (0..=60_000).contains(&r[5])
                && (0..0x1000).contains(&fams) && packed && r[7] == 0
        }
        OP_RUN => (0..RUN_SLOTS as i32).contains(&r[2]) && r[3] >= 0 && zeros(&r[4..]),
        OP_RUN_REMOVED => (0..RUN_SLOTS as i32).contains(&r[2]) && zeros(&r[3..]),
        _ => return ERR_UNKNOWN_OP,
    };
    if ok { 0 } else { ERR_RANGE }
}

/// Graph edges in seconds: walks inside a level (the lift node only from its hatch), one level of lift ride.
fn edge(i: usize, j: usize) -> Option<f32> {
    if i == j {
        return None;
    }
    let (a, b) = (NODE_POS[i], NODE_POS[j]);
    match (is_lift(i), is_lift(j)) {
        (true, true) => (NODE_LEVEL[i].abs_diff(NODE_LEVEL[j]) == 1).then_some(LIFT_PER_LEVEL),
        (true, false) => (j == N_HATCH + NODE_LEVEL[i] as usize).then(|| flat(a, b) / WALK),
        (false, true) => (i == N_HATCH + NODE_LEVEL[j] as usize).then(|| flat(a, b) / WALK),
        _ => (NODE_LEVEL[i] == NODE_LEVEL[j]).then(|| flat(a, b) / WALK),
    }
}

/// A capsule's position at `u` (0..1, eased) of its path (section 4.6): a handoff arcs on one level, or goes hatch, shaft
/// ride, hatch across levels; an envelope comes from the street through the door; a delivery drops down the chute.
fn capsule(kind: u8, src: V3, dst: V3, u: f32) -> V3 {
    let q = smoothstep(u);
    let carry = [0.0, CARRY_Y, 0.0];
    if kind == TK_HANDOFF && level_of(src[1]) == level_of(dst[1]) {
        return add(lerp(src, dst, q), [0.0, CARRY_Y + ARC_H * 4.0 * q * (1.0 - q), 0.0]);
    }
    let mut pts = [ZERO3; 6];
    let n = match kind {
        TK_HANDOFF => {
            let (ls, ld) = (level_of(src[1]) as usize, level_of(dst[1]) as usize);
            pts = [src, NODE_POS[N_HATCH + ls], NODE_POS[N_LIFT + ls], NODE_POS[N_LIFT + ld], NODE_POS[N_HATCH + ld], dst];
            6
        }
        TK_ENVELOPE => {
            pts[0] = NODE_POS[N_STREET];
            pts[1] = NODE_POS[N_STATION + ST_DOOR as usize];
            pts[2] = dst;
            3
        }
        _ => {
            let press = STATION_PROP[ST_OUTBOX as usize]; //    into the hopper, across to the chute, down it
            pts[0] = src;
            pts[1] = press;
            pts[2] = [CHUTE_X, press[1], AISLE_Z];
            pts[3] = [CHUTE_X, level_of(dst[1]) as f32 * LEVEL_H, AISLE_Z];
            pts[4] = dst;
            5
        }
    };
    let mut total = 0.0;
    for i in 1..n {
        total += seg_time(pts[i - 1], pts[i]);
    }
    let mut left = q * total;
    for i in 1..n {
        let seg = seg_time(pts[i - 1], pts[i]);
        if left <= seg && seg > 0.0 {
            return add(lerp(pts[i - 1], pts[i], left / seg), carry);
        }
        left -= seg;
    }
    add(pts[n - 1], carry)
}
