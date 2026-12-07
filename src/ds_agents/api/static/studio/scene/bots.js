// studio/scene/bots.js: the agents' procedural bots (AGENT_STUDIO.md section 17): six InstancedMeshes for the cast (the
// sixth: the eyes' additive halo, facing the camera) and the first five's layer-1 tile twins; place() from the engine's
// body matrix, pose(t, bill) by lift.js's botPose, blended from the last state's pose over BLEND_MS; seated(a) for gl.js's
// chairs.
import { botPose } from "./lift.js";

const K = 0.8;  // the bots' size: 0.8 of the first night bots (owner 2026-12-06: they read bulky at the desks)
const H = 1.6 * K;  // u: a standing bot's height
const W = 1.55 * K;  // u: its width scale (a desk's knee space)
const SEATED = 0.25;  // the engine's seat drop: seated(a) is the engine's seat over it, 0..1
const SEAT_Y = 0.15 + 1.6 * (1 - K) * 0.64;  // u: a seated bot's base, sunk in the chair; raised by what K took off
// its eye line (VISOR[1]), so the eyes still clear a desk's screen
const BLEND_MS = 300;  // a new state's pose eases in from the last one's (layout.rs BLEND_MS), no pop
const MOVED = 0.004;  // u between two placements: a step
const HOLD_MS = 160;  // a step holds the walk
const SHOULDER = [0.43, 0.58, 0.02];
const VISOR = [0, 0.64, 0.33, 0.31, 0.21, 0.16];  // centre, radii
const EYE = [0.11, 0.655, 0.47, 0.06, 0.09, 0.03];
const ANTENNA_Y = 1.13;

/** Three's shapes under matrices as one geometry, a grey vertex colour k each. */
function merge(T, parts) {
  const [P, N, C, I] = [[], [], [], []];
  const v = new T.Vector3();
  const nm = new T.Matrix4();
  for (const { g, m, k } of parts) {
    nm.copy(m).invert().transpose();
    const [pos, nor] = [g.attributes.position, g.attributes.normal];
    const base = P.length / 3;
    for (let i = 0; i < pos.count; i += 1) {
      v.fromBufferAttribute(pos, i).applyMatrix4(m);
      P.push(v.x, v.y, v.z);
      v.fromBufferAttribute(nor, i).transformDirection(nm);
      N.push(v.x, v.y, v.z);
      const kk = typeof k === "function" ? k(pos.getY(i)) : k;
      C.push(kk, kk, kk);
    }
    if (g.index) for (let i = 0; i < g.index.count; i += 1) I.push(base + g.index.getX(i));
    else for (let i = 0; i < pos.count; i += 1) I.push(base + i);
    g.dispose();
  }
  const out = new T.BufferGeometry();
  out.setAttribute("position", new T.BufferAttribute(new Float32Array(P), 3));
  out.setAttribute("normal", new T.BufferAttribute(new Float32Array(N), 3));
  out.setAttribute("color", new T.BufferAttribute(new Float32Array(C), 3));
  out.setIndex(I);
  return out;
}

export function createBots(T, { lit, glow, halo, fan, scene, count, reduced = false, liftX = 1e9 }) {
  const m4 = new T.Matrix4();
  const M = (x, y, z, sx = 1, sy = 1, sz = 1) => m4.clone().makeScale(sx, sy, sz).setPosition(x, y, z);
  const blob = new T.LatheGeometry([[0, 0], [0.24, 0.005], [0.37, 0.04], [0.43, 0.13], [0.455, 0.3], [0.445, 0.48],
    [0.415, 0.65], [0.355, 0.79], [0.265, 0.9], [0.14, 0.975], [0, 1]].map(([x, y]) => new T.Vector2(x, y)), 20);
  const geo = {
    body: merge(T, [{ g: blob, m: M(0, 0, 0), k: (y) => 0.8 + 0.2 * Math.min(1, y / 0.35) },
      { g: new T.CylinderGeometry(0.018, 0.022, 0.16, 6), m: M(0, 1.04, 0), k: 0.55 }]),
    visor: merge(T, [{ g: new T.SphereGeometry(0.5, 18, 12), m: M(0, 0, 0), k: 1 }]),
    eye: merge(T, [{ g: new T.SphereGeometry(0.5, 10, 8), m: M(0, 0, 0), k: 1 }]),
    arm: merge(T, [{ g: new T.SphereGeometry(0.5, 10, 8), m: M(0, -0.21, 0, 0.17, 0.46, 0.17), k: 0.82 }]),
    bulb: merge(T, [{ g: new T.SphereGeometry(0.5, 10, 8), m: M(0, 0, 0, 0.11, 0.11, 0.11), k: 1 }]),
    glow: fan,
  };
  const parts = [["body", lit, 1], ["visor", lit, 1], ["eye", glow, 2], ["arm", lit, 2], ["bulb", glow, 1], ["glow", halo, 1]];
  const meshes = [];
  const solos = [];
  for (const [name, material, per] of parts) {
    for (const [list, cap, layer] of [[meshes, count * per, 0], ...(name === "glow" ? [] : [[solos, per, 1]])]) {
      const mesh = new T.InstancedMesh(geo[name], material, cap);
      mesh.instanceColor = new T.InstancedBufferAttribute(new Float32Array(cap * 3), 3);
      Object.assign(mesh, { name: layer ? `bot-${name}-solo` : `bot-${name}`, frustumCulled: false, count: 0, per });
      mesh.layers.set(layer);
      list.push(mesh);
      scene.add(mesh);
    }
  }
  const [body, visor, eye, arm, bulb, ring] = meshes;
  const bots = Array.from({ length: count }, (_, a) => ({ at: null, x: 0, y: 0, z: 0, yaw: 0, state: "idle", since: 0,
    from: null, fromSince: 0, seat: 0, movedAt: -1e9, phase: (a * 1.37) % (Math.PI * 2) }));
  const seated = (b) => Math.min(1, Math.max(0, b.seat / SEATED));
  const mix = (p, q, u) => {  // pose q eased in over pose p by u (0..1); q's tone
    const out = { ...q, arms: q.arms.map((arm, k) => arm.map((v, i) => p.arms[k][i] + (v - p.arms[k][i]) * u)) };
    for (const f of ["bob", "sy", "lean", "roll", "look", "lookY", "eye", "glow"]) out[f] = p[f] + (q[f] - p[f]) * u;
    return out;
  };
  let colours = null;
  let shown = 0;
  let visible = false;
  let lastT = 0;
  const tone = new T.Color();
  const sc = new T.Vector3();
  const [base, part, face, r] = [new T.Matrix4(), new T.Matrix4(), new T.Matrix4(), new T.Matrix4()];
  // T Ry Rx Rz S (the bundle has no Euler)
  const trs = (into, x, y, z, ry, rx, rz, sx, sy, sz) => into.makeTranslation(x, y, z).multiply(r.makeRotationY(ry))
    .multiply(r.makeRotationX(rx)).multiply(r.makeRotationZ(rz)).multiply(r.makeScale(sx, sy, sz));

  function tint(mesh, i, c, k = 1) {
    mesh.instanceColor.setXYZ(i, c.r * k, c.g * k, c.b * k);
  }

  return {
    meshes,
    place(a, out, o, state, since, stepped) {
      const b = bots[a];
      const [x, y, z] = [out[o + 12], out[o + 13], out[o + 14]];
      const seat = 0.95 - Math.hypot(out[o + 4], out[o + 5], out[o + 6]);  // engine.rs
      const floor = y - 0.47 + seat / 2;
      const riding = Math.abs(x - liftX) < 0.05;
      if (stepped && b.at !== null && !riding && Math.hypot(x - b.x, z - b.z, floor - b.y) > MOVED) b.movedAt = lastT;
      const next = state || "idle";
      if (next !== b.state) Object.assign(b, { from: b.at === null ? null : b.state, fromSince: b.since });
      Object.assign(b, { at: true, x, y: floor, z, yaw: Math.atan2(-out[o + 2], out[o]), state: next, since, seat });
    },
    /** Every placed bot posed at scene time t (ms). */
    pose(t, bill) {
      lastT = t;
      if (!colours) return;
      let n = 0;
      bots.forEach((b, a) => {
        if (b.at === null || a >= shown) return;
        const how = { since: b.since, phase: b.phase, moving: t - b.movedAt < HOLD_MS || b.movedAt > t, reduced };
        const u = (t - b.since) / BLEND_MS;
        let p = botPose(b.state, t, how);
        if (b.from && !reduced && u >= 0 && u < 1) {
          p = mix(botPose(b.from, t, { ...how, since: b.fromSince }), p, u * u * (3 - 2 * u));
        }
        const sx = 1 / Math.sqrt(p.sy);
        trs(base, b.x, b.y + SEAT_Y * seated(b) + p.bob, b.z, b.yaw, p.lean, p.roll, W * sx, H * p.sy, W * sx);
        body.setMatrixAt(n, base);
        face.makeRotationY(p.look).premultiply(base);
        part.makeScale(2 * VISOR[3], 2 * VISOR[4], 2 * VISOR[5]).setPosition(VISOR[0], VISOR[1], VISOR[2]);
        visor.setMatrixAt(n, part.premultiply(face));
        for (const s of [-1, 1]) {
          part.makeScale(2 * EYE[3], 2 * EYE[4] * Math.max(0.08, p.eye), 2 * EYE[5]).setPosition(s * EYE[0], EYE[1] + p.lookY,
            EYE[2]);
          eye.setMatrixAt(2 * n + (s > 0 ? 1 : 0), part.premultiply(face));
        }
        p.arms.forEach(([swing, raise], k) => {
          const s = k ? 1 : -1;  // left, right
          part.makeTranslation(s * SHOULDER[0], SHOULDER[1], SHOULDER[2]).multiply(r.makeRotationZ(s * raise))
            .multiply(r.makeRotationX(swing));
          arm.setMatrixAt(2 * n + k, part.premultiply(base));
        });
        part.makeTranslation(0, ANTENNA_Y, 0);
        bulb.setMatrixAt(n, part.premultiply(base));
        // the halo: over the eyes, 0.5 u towards the camera (its +z), facing it
        const [e, b2] = [part.makeTranslation(0, EYE[1], EYE[2]).premultiply(face).elements, bill.elements];
        const g = 0.5 * K * Math.max(0.3, p.eye);
        ring.setMatrixAt(n, r.copy(bill).scale(sc.set(g, g, g)).setPosition(e[12] + 0.5 * b2[8], e[13] + 0.5 * b2[9],
          e[14] + 0.5 * b2[10]));
        const c = colours.main[a];
        tint(body, n, c);
        tint(arm, 2 * n, c, 0.92);
        tint(arm, 2 * n + 1, c, 0.92);
        tint(visor, n, colours.visor);
        tint(eye, 2 * n, colours.eye);
        tint(eye, 2 * n + 1, colours.eye);
        tint(ring, n, colours.halo, p.eye);
        tone.copy(p.tone === "role" ? c : colours.tone[p.tone]).multiplyScalar(0.35 + 0.65 * p.glow);
        tint(bulb, n, tone);
        n += 1;
      });
      for (const m of meshes) {
        m.count = n * m.per;
        m.visible = visible && n > 0;
        m.instanceMatrix.needsUpdate = true;
        m.instanceColor.needsUpdate = true;
      }
    },
    show(on, n = count) {
      visible = on;
      shown = n;
      for (const m of meshes) m.visible = on && m.count > 0;
    },
    live() {
      return !reduced && visible && bots.some((b, a) => b.at !== null && a < shown);
    },
    paint(next) {
      colours = next;
    },
    /** How far agent a is down in its chair, 0..1 (the engine's seat blend). */
    seated(a) {
      return bots[a] ? seated(bots[a]) : 0;
    },
    solo(a) {
      const n = bots.slice(0, a).filter((b, i) => b.at !== null && i < shown).length;
      solos.forEach((s, k) => {  // no halo in a tile (it faces the stage's camera)
        const m = meshes[k];
        for (let j = 0; j < m.per; j += 1) {
          s.instanceMatrix.array.set(m.instanceMatrix.array.subarray(16 * (n * m.per + j), 16 * (n * m.per + j + 1)), 16 * j);
          s.instanceColor.array.set(m.instanceColor.array.subarray(3 * (n * m.per + j), 3 * (n * m.per + j + 1)), 3 * j);
        }
        s.count = bots[a] && bots[a].at !== null ? m.per : 0;
        s.instanceMatrix.needsUpdate = true;
        s.instanceColor.needsUpdate = true;
      });
    },
    dispose() {
      for (const m of [...meshes, ...solos]) {
        scene.remove(m);
        m.dispose();
      }
      for (const g of Object.values(geo)) g.dispose();
    },
  };
}
