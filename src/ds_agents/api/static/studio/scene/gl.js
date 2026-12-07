// studio/scene/gl.js: the 3D tier, which only renders (docs/contracts/M7.md section 30.4; docs/CONSOLE_DESIGN.md sections
// 3 to 4 as the art brief of 2026-11-19 amends them; S3, A2).
//
// Contract:
// - createGl(T, renderer, tier) takes three's namespace and the page's one WebGLRenderer and builds the lab once from
//   layout.js: the site (the ground is scene.js's CSS background), the poche, edges and datum, the floors (lit by the
//   engine's level lights), the walls, rugs, furniture, props and plants as one mesh with the theme's Lambert light baked
//   into vertex colours, the front and right faces' glass and mullions per level, the strips, pools (inside: they brighten
//   what they fall on; outside: additive), washes and shadows, the state-driven props, the lift cabs, and one
//   InstancedMesh per abi.js FAMILY over a unit part, palette slots remapped to the scene's tokens (section 3.2; the coats
//   deeper at night). Static boxes have only the faces a stop sees; nothing static lies on a stop's cutting plane.
// - AGENT_STUDIO.md section 17: bots.js's procedural bots in place of the engine's figure at every 3D tier (posed at
//   frame()'s clock; the x-ray over their bodies; animating() while they breathe), the night's city, lamp halos and
//   screen pools, and lift(rise, hover): level l rises by rise[l] (a uniform array every material carries) and the
//   hovered level's glass and mullions are 75 % screen-door dissolved.
// - Draw order: the poche, floors and the analyst's bank (-3); the x-ray (-2: the bodies and heads blended at 35 % with
//   GreaterDepth, so an agent they hide shows as a silhouette); the rest (0); glass, pools, washes and edges after. No depth clear.
// - frame(out, bits, cam) copies the engine's output (matrices, palette colours, the camera, the level lights); nothing
//   here computes motion. clip(y) cuts above y (null: none) and drops the focused level's glass and mullions; clip(y, open)
//   is a move's opening instead: every material lifts and dissolves what lies over open.from (one uniform). theme()
//   recolours in place (--scene-night lights it for night); no tone mapping, sRGB out, no shadow map (blobs and the
//   contact shadow: a map cast the cut levels' furniture through the floors). setTier() sets the pixel ratio and the low
//   tier's drops (no pools, washes, trees, bollards or glass). render(tiles)
//   draws the stage or the roster's scissored viewports; the bots' clips advance in both. dispose() frees all but the
//   renderer and its context.

import { AGENT, FAMILY, OUT, PALETTE } from "../engine/abi.js";
import { CAMERA, BUILDING as B, BOLLARDS, DECOR, DESKS, LEVEL_H as LH, LEVELS, PATHS, PENDANTS, PLANTS, PLAZA, RUGS,
  STATIONS, TREES } from "../engine/layout.js";
import { createBots } from "./bots.js";
import { ledgerToken } from "./flat.js";

/** The scene's own tokens (art brief section 6.5) and each one's fallback in a theme without them. */
export const FALLBACK = { "--poche": "--line", "--lamp": "--status-warning", "--screen": "--accent", "--site-ground": "--ground",
  "--site-edge": "--sunk", "--site-paving": "--panel-2", "--tree": "--line", "--trunk": "--ink-faint", "--glass": "--line",
  "--mullion": "--line", "--window": "--sunk", "--wall": "--panel", "--figure": "--panel", "--figure-dim": "--ink-faint",
  "--eye": "--sunk", "--prop": "--ink-dim", "--hardhat": "--status-warning", "--paper": "--panel" };
// a level badge (scene.js) without the lab's tones: --ink behind --panel, a pair every theme makes legible
for (let l = 0; l < 6; l += 1) {
  Object.assign(FALLBACK, { [`--floor-${l}`]: "--panel-2", [`--rug-${l}`]: "--sunk", [`--lv-${l}`]: "--ink" });
}
export const TOKENS = [...new Set([...PALETTE, ...Object.keys(FALLBACK)])];

const RATIO = { high: 2, medium: 1.5, low: 1 };
const TILE_HALF = 1.0;  // u: a roster tile camera's half-height
const [TILE_TURN, TILE_EL] = [0.5, 0.3];  // rad: a bot tile's camera, 3/4 front, above
const DYNAMIC_DRAW = 35048;  // WebGL's DYNAMIC_DRAW: instances change often
const [NL, TOP, D, FX] = [LEVELS.length, B.roof_y, B.depth, B.floor_x];
const [LX0, LX1, LZ0, LZ1] = [B.lift.x - B.lift.w / 2, B.lift.x + B.lift.w / 2, B.aisle_z - 0.7, B.aisle_z + 0.7];
const [CX0, CX1] = [B.chute.x - B.chute.w / 2, B.chute.x + B.chute.w / 2];
const SX = LX0;  // the slabs' right end, at the shaft
const DOOR = [6.6, 8.4, 2.2];  // the lobby door: z0, z1, head
const DESK_AHEAD = 0.3;  // u: a desk stands this far ahead of its agent's spot (layout.rs DESK), so a bot clears its edge
// an agent's chair from its spot (section 17.4): seat, backrest behind a seated bot, post; parked out to +x while the agent
// is away or stands, and slid in as it sits (bots.js seated), so a walk to the desk never passes through it
const CHAIR = [[-0.3, 0.41, -0.62, 0.3, 0.49, 0.2, 1], [-0.3, 0.49, -0.68, 0.3, 1.12, -0.62, 1], [-0.04, 0, -0.25, 0.04, 0.41,
  -0.17, 0.45]];
const PARK = [1.2, 0.5];  // u: the parked chair's offset, clear of the walk in, the aisle, a standing bot and a reviewer
const AXES = [[0, 1, 2], [1, 2, 0], [2, 0, 1]];
const CORNERS = [[0, 0], [1, 0], [1, 1], [0, 1]];
const PX = 1, PY = 2, PZ = 4, NX = 8;  // box faces: +x, +y, +z, -x
// the shell's boxes [x0, y0, z0, x1, y1, z1]: six slabs (no roof), the back wall, the left wall round the door, the plinth,
// the chute and the shaft, each outlined (and the datum line, a flat box). A slab's underside is 0.01 over a stop's cut,
// what stands under it ends 0.01 below (CEIL): nothing lies on the clipping plane to be half clipped
const SLABS = LEVELS.map((_, l) => [-0.2, l * LH - 0.29, 0, SX, l * LH - 0.02, D]);
const CEIL = (l) => (l + 1) * LH - 0.31;  // the top of what stands on level l
const WALLS = [[-0.2, -0.04, -0.2, SX, TOP, 0], [-0.2, -0.04, 0, 0, TOP, DOOR[0]], [-0.2, -0.04, DOOR[1], 0, TOP, D],
  [-0.2, DOOR[2], DOOR[0], 0, TOP, DOOR[1]]];
const PLINTH = [-0.6, -0.32, -0.6, 19.3, -0.04, D + 0.6];
const CHUTE = [CX0, -0.04, LZ0 + 0.3, CX1, TOP, LZ1 - 0.3];
const SHAFT = [LX0, -0.04, LZ0, LX1, TOP, LZ1];
export const SHELL = [...SLABS, ...WALLS, PLINTH, CHUTE, SHAFT];
const DATUM = [B.mark_x - 0.8, 0, D, B.dims.x + 2 * B.dims.step + 0.4, 0, D];
// each family's unit part (section 3: a prop each, the capsules; REPLACED's take the box, never drawn)
const SHAPE = { prop_stylus: "pencil", prop_monitors: "bank", prop_pages: "pages", prop_magnifier: "lens", badges: "gem", capsule_tray: "tray", capsule_vial: "vial", capsule_plate: "plate", capsule_core: "gem",
  capsule_booklet: "booklet", capsule_folio: "folio" };
// unlit: the lit things and the pencil (flat --prop reads at a few px)
const GLOWS = new Set(["prop_monitors", "slot_lamps", "kernel_columns", "spine_segments", "markers", "prop_stylus"]);
// the procedural parts a bot replaces: coat, head, goggles, arms, and the head-worn props (headset, glasses, hard hat)
const REPLACED = new Set(["bodies", "heads", "visors", "arms", "prop_headset", "prop_glasses", "prop_hardhat"]);
const HIDDEN = FAMILY.map((f, k) => k).filter((k) => REPLACED.has(FAMILY[k].name));
const PROPS = FAMILY.findIndex((f) => f.name === "prop_headset");  // agent a's prop is family PROPS + a
const SLOTS = FAMILY.findIndex((f) => f.name === "slot_lamps");
// section 3.2: a family's palette slot resolves through this remap before the token
const REMAP = { prop_monitors: { "--ink-faint": "--eye" }, prop_pages: { "--ink": "--paper" } };
const PROP = { "--ink": "--prop" };
const LIGHTS = [{ sky: 0xffffff, ground: 0x8f8f8f, hemi: 2.2, sun: 0xffffff, power: 1.6, at: [-4, 30, 26] },
  { sky: 0xfff0dc, ground: 0x1c2127, hemi: 2.0, sun: 0xc9d6e8, power: 0.9, at: [-6, 30, 24] }];  // day, night
const ACTIVE = new Set(["busy", "attention"]);
// the city's blocks [x0, z0, x1, z1, height], never between the camera and the building
const CITY = [[-7, -25, 1, -18, 5], [5, -27, 12, -20, 7], [16, -26, 23, -19, 4.5], [27, -25, 34, -18, 6],
  [-31, -7, -23, 0, 5.5], [-32, 5, -25, 12, 3.6], [40, -17, 47, -9, 5]];
const WORKING = new Set(["working", "thinking"]);

/** A merged static mesh: boxes, quads and three's generated shapes under a matrix, each vertex coloured from a token (or
 *  a mix of two) times k; paint() recolours it in place. geo() gives a unit part with its k as a grey vertex colour. */
function batch(T) {
  const [P, N, I, S, names] = [[], [], [], [], []];
  const tid = (t) => { const i = names.indexOf(t); return i < 0 ? names.push(t) - 1 : i; };
  const v = new T.Vector3();
  const inv = new T.Matrix4();
  let colour = null;
  const self = {
    get n() { return I.length; },
    box(b, tok, k = 1, faces = PX | PY | PZ, tokB = tok, f = 0) {
      const s = [tid(tok), tid(tokB), f, k];
      for (const [a, u, w] of AXES) {
        for (const sign of [1, -1]) {
          if (!(faces & ((sign > 0 ? 1 : 8) << a))) continue;
          const [p, q] = sign > 0 ? [u, w] : [w, u];  // p x q is the outward normal
          const base = P.length / 3;
          for (const [sp, sq] of CORNERS) {
            const c = [0, 0, 0];
            const n = [0, 0, 0];
            c[a] = b[a + (sign > 0 ? 3 : 0)];
            c[p] = b[p + 3 * sp];
            c[q] = b[q + 3 * sq];
            n[a] = sign;
            P.push(...c);
            N.push(...n);
            S.push(...s);
          }
          I.push(base, base + 1, base + 2, base, base + 2, base + 3);
        }
      }
      return self;
    },
    /** three's shape `g` under matrix `m`; band(local y, world normal, world x, world z) gives k, or [k, mix]. */
    put(g, m, tok, k = 1, band = null, tokB = tok) {
      inv.copy(m).invert().transpose();
      const [pos, nor] = [g.attributes.position, g.attributes.normal];
      const base = P.length / 3;
      for (let i = 0; i < pos.count; i += 1) {
        v.fromBufferAttribute(pos, i);
        const ly = v.y;
        v.applyMatrix4(m);
        P.push(v.x, v.y, v.z);
        const [x, z] = [v.x, v.z];
        v.fromBufferAttribute(nor, i).transformDirection(inv);
        N.push(v.x, v.y, v.z);
        const kf = band ? band(ly, v, x, z) : k;
        const [kk, f] = Array.isArray(kf) ? kf : [kf, 0];
        S.push(tid(tok), tid(tokB), f, kk);
      }
      if (g.index) for (let i = 0; i < g.index.count; i += 1) I.push(base + g.index.getX(i));
      else for (let i = 0; i < pos.count; i += 1) I.push(base + i);
      return self;
    },
    geometry() {
      const g = new T.BufferGeometry();
      g.setAttribute("position", new T.BufferAttribute(new Float32Array(P), 3));
      g.setAttribute("normal", new T.BufferAttribute(new Float32Array(N), 3));
      g.setIndex(I);
      return g;
    },
    geo() {
      const g = self.geometry();
      g.setAttribute("color", new T.BufferAttribute(new Float32Array(P.length).map((_, i) => S[4 * Math.floor(i / 3) + 3]), 3));
      return g;
    },
    mesh(material) {
      const g = self.geometry();
      colour = new T.BufferAttribute(new Float32Array(P.length), 3);
      g.setAttribute("color", colour);
      return new T.Mesh(g, material);
    },
    /** Recolours in place; with `light(normal, out)` (a light per channel) and `glow` (a Color), colour x light + glow. */
    paint(C, light = null, glow = null) {
      const c = colour.array;
      const m = [1, 1, 1];
      for (let i = 0; i < S.length; i += 4) {
        const [a, b, f, k] = [C(names[S[i]]), C(names[S[i + 1]]), S[i + 2], S[i + 3]];
        const o = (3 * i) / 4;
        if (light) light(N[o], N[o + 1], N[o + 2], m);
        c[o] = (a.r + (b.r - a.r) * f) * k * m[0] + (glow ? glow.r : 0);
        c[o + 1] = (a.g + (b.g - a.g) * f) * k * m[1] + (glow ? glow.g : 0);
        c[o + 2] = (a.b + (b.b - a.b) * f) * k * m[2] + (glow ? glow.b : 0);
      }
      colour.needsUpdate = true;
    },
  };
  return self;
}

function edges(T, list) {
  const pts = [];
  for (const b of list) {
    for (let a = 0; a < 3; a += 1) {
      const [u, v] = [(a + 1) % 3, (a + 2) % 3];
      for (const su of [0, 3]) {
        for (const sv of [0, 3]) {
          const p = [0, 0, 0];
          const q = [0, 0, 0];
          [p[a], q[a]] = [b[a], b[a + 3]];
          p[u] = q[u] = b[u + su];
          p[v] = q[v] = b[v + sv];
          pts.push(...p, ...q);
        }
      }
    }
  }
  const g = new T.BufferGeometry();
  g.setAttribute("position", new T.BufferAttribute(new Float32Array(pts), 3));
  return g;
}

export function createGl(T, renderer, tier, { reduced = false } = {}) {
  const scene = new T.Scene();
  const camera = new T.OrthographicCamera(-1, 1, 1, -1, 1, 100);
  camera.matrixAutoUpdate = false;
  camera.matrixWorldAutoUpdate = false;
  const tile = new T.OrthographicCamera(-1, 1, 1, -1, 1, 100);
  const owned = [];
  const own = (x) => (owned.push(x), x);
  const m4 = new T.Matrix4();
  const r4 = new T.Matrix4();
  /** T(x, y, z) Ry(ry) Rx(rx) Rz(rz) S(sx, sy, sz) */
  const M = (x, y, z, sx = 1, sy = 1, sz = 1, rx = 0, ry = 0, rz = 0) => m4.makeTranslation(x, y, z)
    .multiply(r4.makeRotationY(ry)).multiply(r4.makeRotationX(rx)).multiply(r4.makeRotationZ(rz))
    .multiply(r4.makeScale(sx, sy, sz));
  // three's shapes, used only to build the merged and unit geometries (never drawn themselves)
  const tmp = [];
  const gen = (x) => (tmp.push(x), x);
  const G = { cyl6: gen(new T.CylinderGeometry(0.5, 0.5, 1, 6)), cyl8: gen(new T.CylinderGeometry(0.5, 0.5, 1, 8)),
    cyl12: gen(new T.CylinderGeometry(0.5, 0.5, 1, 12)), cone: gen(new T.CylinderGeometry(0, 0.5, 1, 6)),
    pot: gen(new T.CylinderGeometry(0.5, 0.36, 1, 10)), shade: gen(new T.CylinderGeometry(0.16, 0.5, 1, 10)),
    ico: gen(new T.IcosahedronGeometry(0.5, 0)), ball: gen(new T.SphereGeometry(0.5, 8, 6)),
    dome: gen(new T.SphereGeometry(0.5, 12, 5, 0, Math.PI * 2, 0, Math.PI / 2)),
    ring: gen(new T.TorusGeometry(0.42, 0.1, 5, 14)), box: gen(new T.BoxGeometry(1, 1, 1)) };
  const unit = (fn) => { const b = batch(T); fn(b); return own(b.geo()); };
  const U = {
    box: unit((b) => b.box([-0.5, -0.5, -0.5, 0.5, 0.5, 0.5], "")),
    // the pencil, longer and thicker than its box
    pencil: unit((b) => b.put(G.cyl6, M(0, 0.06, 0, 2.2, 1.12, 2.2), "").put(G.cone, M(0, 0.76, 0, 2.2, 0.28, 2.2), "", 0.6)),
    // the three-screen bank, low in its box (top 1.0 u up): a seated head shows over it
    bank: unit((b) => {
      b.box([-0.5, -0.5, -0.3, 0.5, 0.02, 0.3], "", 0.3, 63);
      for (const x of [-0.33, 0, 0.33]) b.box([x - 0.15, -0.44, -0.5, x + 0.15, -0.04, 0.5], "", 1, 63);
    }),
    pages: unit((b) => [-0.3, 0, 0.3].forEach((y, i) => b.box([-0.5 + 0.06 * i, y - 0.12, -0.5, 0.5 + 0.06 * i, y + 0.12,
      0.5 - 0.05 * i], "", i % 2 ? 0.9 : 1, 63))),
    lens: unit((b) => b.put(G.ring, M(0, 0, 0), "").box([-0.06, -1.1, -0.3, 0.06, -0.48, 0.3], "", 0.6, 63)),
    gem: unit((b) => b.put(G.ico, M(0, 0, 0), "")),
    tray: unit((b) => b.box([-0.5, -0.17, -0.4, 0.5, 0.17, 0.4], "", 1, 63)),
    vial: unit((b) => b.put(G.cyl8, M(0, 0, 0, 0.5, 1, 0.5), "")),
    plate: unit((b) => b.box([-0.5, -0.5, -0.06, 0.5, 0.5, 0.06], "", 1, 63)),
    booklet: unit((b) => b.box([-0.37, -0.5, -0.12, 0.37, 0.5, 0.12], "", 1, 63)),
    folio: unit((b) => b.box([-0.4, -0.5, -0.04, 0.4, 0.5, 0.04], "", 1, 63)),
    fan: own(new T.CircleGeometry(1, 24)),
    chair: unit((b) => CHAIR.forEach(([x0, y0, z0, x1, y1, z1, k]) => b.box([x0, y0, z0, x1, y1, z1], "", k, 63))),
    cab: unit((b) => {
      const [w, h, t] = [0.6, 2.2, 0.03];
      for (const x of [-w, w]) for (const z of [-w, w]) b.box([x - t, 0, z - t, x + t, h, z + t], "");
      for (const y of [0, h - t]) {
        for (const s of [-w, w]) {
          b.box([-w, y, s - t, w, y + t, s + t], "");
          b.box([s - t, y, -w, s + t, y + t, w], "");
        }
      }
    }),
  };
  // the fans of the pools and shadows: alpha 1 at the centre, 0 at the rim (three reads vertexAlphas from item size 4)
  U.fan.setAttribute("color", new T.BufferAttribute(new Float32Array(4 * U.fan.attributes.position.count)
    .map((_, i) => (i % 4 < 3 ? 1 : i === 3 ? 1 : 0)), 4));
  // a wash (a lit room's glow through its glass, additive): the front and right face's top quarter, alpha 0 to 0.8 under
  // the slab; an instance scales it to a level or the shaft's
  const [WZ, WX] = [D + 0.035, SX + 0.035];
  U.wash = own(new T.BufferGeometry().setIndex([0, 1, 3, 0, 3, 2, 4, 5, 7, 4, 7, 6]));
  U.wash.setAttribute("position", new T.BufferAttribute(new Float32Array([0, 0.75, WZ, FX, 0.75, WZ, 0, 1, WZ, FX, 1, WZ,
    WX, 0.75, D, WX, 0.75, 0, WX, 1, D, WX, 1, 0]), 3));
  U.wash.setAttribute("color", new T.BufferAttribute(new Float32Array([0, 0, 0.8, 0.8, 0, 0, 0.8, 0.8].flatMap((a) => [1, 1, 1, a])), 4));
  const mat = {
    site: own(new T.MeshBasicMaterial({ vertexColors: true })),
    poche: own(new T.MeshBasicMaterial({ vertexColors: true })),
    edge: own(new T.LineBasicMaterial({ transparent: true, opacity: 0.55 })),
    floor: own(new T.MeshLambertMaterial({ vertexColors: true })),
    furn: own(new T.MeshBasicMaterial({ vertexColors: true })),
    lit: own(new T.MeshLambertMaterial({ vertexColors: true })),
    bot: own(new T.MeshLambertMaterial({ vertexColors: true })),
    cage: own(new T.MeshBasicMaterial({ vertexColors: true })),
    glow: own(new T.MeshBasicMaterial({ vertexColors: true })),
    glass: own(new T.MeshBasicMaterial({ transparent: true, opacity: 0.1, depthWrite: false })),
    // additive (CustomBlending: src alpha, one) with the alpha kept: over the transparent canvas the glow still adds
    pool: own(new T.MeshBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.68, depthWrite: false, blending: 5,
      blendSrc: 204, blendDst: 201, blendSrcAlpha: 200, blendDstAlpha: 201 })),
    // the interior pools brighten what they fall on, dst (1 + src) with src premultiplied by the fan: a rug keeps its hue
    lamp: own(new T.MeshBasicMaterial({ vertexColors: true, transparent: true, depthWrite: false, premultipliedAlpha: true,
      blending: 5, blendSrc: 208, blendDst: 201, blendSrcAlpha: 200, blendDstAlpha: 201 })),
    shade: own(new T.MeshBasicMaterial({ color: 0x000000, vertexColors: true, transparent: true, opacity: 0.5,
      depthWrite: false })),
    // section 3.5's x-ray: blended but in the opaque list, after the -3 meshes and before the rest
    xray: own(new T.MeshBasicMaterial({ vertexColors: true, opacity: 0.35, depthWrite: false, depthFunc: 6, blending: 5 })),
  };
  // the opening (clip's `open`): over world y `from` each level rises by k (lift + half a level per level up) and dissolves
  // by k^2 as a screen-door (opaque: nothing to sort), and nothing over `to` is drawn; [from, to, rise, dissolve], inert
  // while from is 1e4. Every material carries it: one uniform, no new program variant, no draw call
  const open = { value: [1e4, 1e4, 0, 0] };
  // the hover's lift: each level's rise (section 17), only inside the building's footprint so the city and the trees
  // around it never stretch with the levels (c40)
  const lifts = { value: new Float32Array(NL) };
  const FOOT = ["-1.0", (B.chute.x + 2).toFixed(1), "-1.0", (D + 1.5).toFixed(1)];
  // the hovered level's glass and mullions [level, share dissolved]; a material's userData.fade, else none. The bots'
  // userData.rim: a rim (1 - |n.z|)^2 of their own colour and a highlight (Lambert has no specular)
  const fade = { value: [-1, 0] };
  mat.cage.userData.fade = mat.glass.userData.fade = fade;
  mat.bot.userData.rim = 0.55;
  function opening(s) {
    Object.assign(s.uniforms, { dsaOpen: open, dsaLift: lifts, dsaFade: this.userData.fade || { value: [-1, 0] },
      dsaRim: { value: this.userData.rim || 0 } });
    const head = `uniform vec4 dsaOpen;\nuniform float dsaLift[${NL}];\nuniform vec2 dsaFade;\nuniform float dsaRim;\nvarying float vDsaY;\n`;
    s.vertexShader = head + s.vertexShader.replace("#include <project_vertex>", `#include <project_vertex>
#ifdef USE_INSTANCING
vec4 dsaW = modelMatrix * instanceMatrix * vec4(transformed, 1.0);
#else
vec4 dsaW = modelMatrix * vec4(transformed, 1.0);
#endif
vDsaY = dsaW.y;
float dsaRise = dsaW.x > ${FOOT[0]} && dsaW.x < ${FOOT[1]} && dsaW.z > ${FOOT[2]} && dsaW.z < ${FOOT[3]}
  ? dsaLift[clamp(int(floor((dsaW.y + 0.3) / ${LH.toFixed(4)})), 0, ${NL - 1})] : 0.0;
if (dsaW.y > dsaOpen.x) dsaRise += dsaOpen.z * (1.0 + 0.5 * floor((dsaW.y - dsaOpen.x) / ${LH.toFixed(4)}));
if (dsaRise != 0.0) {
  vec4 dsaUp = viewMatrix * vec4(0.0, dsaRise, 0.0, 0.0);
  mvPosition += dsaUp;
  gl_Position += projectionMatrix * dsaUp;
}`);
    s.fragmentShader = head + s.fragmentShader.replace("void main() {", `void main() {
float dsaN = fract(52.9829189 * fract(dot(gl_FragCoord.xy, vec2(0.06711056, 0.00583715))));
if (vDsaY > dsaOpen.x && (vDsaY > dsaOpen.y || dsaN < dsaOpen.w)
  || floor((vDsaY + 0.3) / ${LH.toFixed(4)}) == dsaFade.x && dsaN < dsaFade.y) discard;`);
    if (s.fragmentShader.includes("lights_lambert_fragment")) {
      s.fragmentShader = s.fragmentShader.replace("#include <opaque_fragment>", `outgoingLight += dsaRim * (diffuseColor.rgb
  * pow(1.0 - abs(normal.z), 2.0) + 0.7 * pow(max(dot(normal, vec3(-0.36, 0.6, 0.71)), 0.0), 36.0));
#include <opaque_fragment>`);
    }
  }
  for (const m of Object.values(mat)) m.onBeforeCompile = opening;

  // --- the static lab -----------------------------------------------------------------------------------------------------
  const site = batch(T);
  const poche = batch(T);
  const furn = batch(T);
  const glassB = batch(T);
  const floorY = (l) => l * LH;
  // the plaza and the paths, 1 cm over the (CSS) ground
  for (const [x0, z0, x1, z1] of [PLAZA, ...PATHS]) site.box([x0, -0.33, z0, x1, -0.31, z1], "--site-paving", 1, PY);
  // the wall panes, framed and barred: five per level on the back wall, two on the left (none over the door)
  LEVELS.forEach((_, l) => {
    const y = floorY(l) + 1.0;
    for (const x of [1.2, 4.4, 7.6, 10.8, 14.0]) {
      site.box([x - 0.06, y - 0.06, 0, x + 1.86, y + 1.56, 0.004], "--mullion", 1, PZ);
      site.box([x, y, 0, x + 1.8, y + 1.5, 0.008], "--window", 1, PZ);
      site.box([x + 0.88, y, 0, x + 0.92, y + 1.5, 0.012], "--mullion", 1, PZ);
      site.box([x, y + 0.98, 0, x + 1.8, y + 1.02, 0.012], "--mullion", 1, PZ);
    }
    for (const z of l === 0 ? [2.25] : [2.25, 5.25]) {
      site.box([0, y - 0.06, z - 0.06, 0.004, y + 1.56, z + 1.56], "--mullion", 1, PX);
      site.box([0, y, z, 0.008, y + 1.5, z + 1.5], "--window", 1, PX);
      site.box([0, y, z + 0.73, 0.012, y + 1.5, z + 0.77], "--mullion", 1, PX);
    }
  });
  // the lift's lit back panel (section 4.6)
  site.box([LX0 + 0.04, 0, LZ0, LX1 - 0.04, TOP, LZ0 + 0.02], "~lit", 1, PZ);
  // the pendants of levels 0 to 4 (a cord, a shade, a bulb) and REVIEW's two deck lamps; the researcher's desk lamp
  for (const [l, x, z] of PENDANTS) {
    const top = CEIL(l);
    if (l < NL - 1) {
      site.box([x - 0.012, top - 0.62, z - 0.012, x + 0.012, top, z + 0.012], "--mullion");
      site.put(G.shade, M(x, top - 0.72, z, 0.62, 0.22, 0.62), "--mullion", 1, (y, n) => (n.y > 0.3 ? 1.25 : 1));
      site.put(G.ball, M(x, top - 0.86, z, 0.2, 0.14, 0.2), "--lamp", 1.1);
    } else {
      site.box([x - 0.04, floorY(l), z - 0.04, x + 0.04, floorY(l) + 1.7, z + 0.04], "--mullion");
      site.put(G.ball, M(x, floorY(l) + 1.78, z, 0.26, 0.2, 0.26), "--lamp", 1.1);
    }
  }
  const [rx, ry] = DESKS[2].pos;
  const rz = DESKS[2].pos[2] + DESK_AHEAD;
  site.put(G.shade, M(rx + 0.5, ry + 1.08, rz + 0.75, 0.3, 0.14, 0.3), "--mullion");
  site.put(G.ball, M(rx + 0.5, ry + 1.0, rz + 0.75, 0.12, 0.08, 0.12), "--lamp", 1.1);
  const lowEnd = site.n;  // the low tier draws the site up to here
  // the trees (faceted crowns shaded by facing, lamp-lit near a bollard at night) and the bollards
  TREES.forEach(([x, z, s], i) => {
    site.put(G.cyl6, M(x, -0.32 + 0.45 * s, z, 0.12 * s, 0.9 * s, 0.12 * s), "--trunk");
    site.put(G.ico, M(x, 0.58 + 1.0 * s, z, 1.4 * s, 2.0 * s, 1.4 * s), "--tree", 1, (y, n, vx, vz) => {
      const d = Math.min(...BOLLARDS.map(([bx, bz]) => Math.hypot(vx - bx, vz - bz)));
      return [(0.86 + 0.3 * n.y + 0.1 * n.x) * (i % 3 ? 1 : 1.15), Math.max(0, 1 - d / 3.2) * (n.y < 0.2 ? 0.45 : 0.25)];
    }, "~treelit");
  });
  for (const [x, z] of BOLLARDS) {
    site.put(G.cyl6, M(x, -0.32 + 0.45, z, 0.12, 0.9, 0.12), "--mullion");
    site.put(G.cyl8, M(x, 0.69, z, 0.22, 0.18, 0.22), "~head");
  }
  // the city (section 17): two in seven windows lit at night, a fixed pattern
  CITY.forEach(([x0, z0, x1, z1, h], b) => {
    site.box([x0, -0.33, z0, x1, h, z1], "~block", 1, PY).box([x0, -0.33, z0, x1, h, z1], "~block", 0.78, PX)
      .box([x0, -0.33, z0, x1, h, z1], "~block", 0.9, PZ);
    let k = b * 7;
    for (let y = 0.9; y < h - 0.9; y += 1.5) {
      for (let x = x0 + 0.7; x < x1 - 0.6; x += 1.3) {
        k += 1;
        site.box([x, y, z1, x + 0.55, y + 0.75, z1 + 0.02], (k * 37) % 7 < 2 ? "~citywin" : "~citydark", 1, PZ);
      }
      for (let z = z0 + 0.7; z < z1 - 0.6; z += 1.3) {
        k += 1;
        site.box([x1, y, z, x1 + 0.02, y + 0.75, z + 0.55], (k * 53) % 7 < 2 ? "~citywin" : "~citydark", 0.85, PX);
      }
    }
  });

  // the poche: every cut face (slabs' fronts, tops, right ends; walls' tops, ends) and the plinth; the chute in --mullion
  for (const b of SLABS) poche.box(b, "--poche");
  poche.box(WALLS[0], "--poche", 1, PX | PY).box(WALLS[1], "--poche", 1, PY).box(WALLS[2], "--poche", 1, PY | PZ);
  poche.box(WALLS[3], "--poche", 1, PY).box(PLINTH, "--poche").box(CHUTE, "--mullion");

  // the lit lab: walls' inner faces, rugs, frames, furniture, station props, plants
  furn.box(WALLS[0], "--wall", 1, PZ).box(WALLS[1], "--wall", 1, PX | PZ).box(WALLS[2], "--wall", 1, PX);
  furn.box(WALLS[3], "--wall", 1, PX);
  for (const [l, x0, z0, x1, z1] of [...RUGS, [5, 3.8, 0.45, 6.2, 2.7]]) {  // and one under REVIEW's bench
    const y = floorY(l);
    furn.box([x0, y, z0, x1, y + 0.02, z1], `--rug-${l}`).box([x0 + 0.18, y, z0 + 0.18, x1 - 0.18, y + 0.026, z1 - 0.18],
      `--rug-${l}`, 1.15, PY);
  }
  for (let z = 0.6; z < D; z += 0.6) furn.box([0, floorY(NL - 1), z - 0.012, FX, floorY(NL - 1) + 0.004, z + 0.012], "--floor-5", 0.72, PY);
  // the front and right faces level by level (the floor and agent stops draw those under the focused level alone): the
  // glass between the slabs, its mullions every 2 u; the shaft's two near faces first. Then the deck's rails, the shaft's
  // posts but the near one (it cut a rider in half)
  const cage = batch(T);
  glassB.box([LX0, 0, LZ0, LX1, TOP, LZ1], "", 1, PX | PZ);
  const starts = LEVELS.map((_, l) => {
    const [y0, y1, at] = [floorY(l), l === NL - 1 ? B.parapet_y : CEIL(l), [cage.n, glassB.n]];
    for (let x = 0; x <= FX; x += 4) cage.box([x - 0.02, y0, D, x + 0.02, y1, D + 0.05], "--mullion", 1.4);
    for (const z of [0, 4.5, D]) cage.box([SX, y0, z - 0.02, SX + 0.05, y1, z + 0.02], "--mullion", 1.4);
    glassB.box([0, y0, D, FX, y1, D + 0.03], "", 1, PZ).box([SX, y0, 0, SX + 0.03, y1, D], "", 1, PX);
    return at;
  });
  furn.box([-0.05, B.parapet_y - 0.06, D - 0.02, SX + 0.08, B.parapet_y + 0.04, D + 0.1], "--mullion");
  furn.box([SX - 0.02, B.parapet_y - 0.06, 0, SX + 0.1, B.parapet_y + 0.04, D + 0.1], "--mullion");
  for (const [x, z] of [[LX0, LZ0], [LX0, LZ1], [LX1, LZ0]]) furn.box([x - 0.04, -0.04, z - 0.04, x + 0.04, TOP, z + 0.04], "--mullion");
  // every desk, DESK_AHEAD ahead of its agent's spot: its top, side panels, a monitor (drawProps) but the analyst's (the
  // engine's bank); the critic's a low dais (a standing bot's foot stays on it) with a lectern (section 4.2). The chairs move
  // (drawChairs). The drafting table and the lectern stand 0.1 further out: a slumped bot's visor clears their low edge
  DESKS.forEach(({ agent, pos: [x, y, zs] }, a) => {
    const [w, z] = [a === 0 ? 0.9 : 0.7, zs + DESK_AHEAD];
    if (a === 6) {
      furn.box([x - 1.0, y, z - 1.3, x + 1.0, y + 0.025, z + 0.3], "--poche", 1.25)
        .box([x - 0.92, y + 0.025, z - 1.22, x + 0.92, y + 0.03, z + 0.22], "--rug-5", 1.5, PY)
        .box([x - 0.1, y, z + 0.76, x + 0.1, y + 0.98, z + 0.94], "--mullion", 1.3)
        .box([x - 0.3, y, z + 0.7, x + 0.3, y + 0.05, z + 1.0], "--mullion", 1.3)
        .put(G.box, M(x, y + 1.02, z + 0.82, 0.8, 0.06, 0.52, -0.35), "--paper", 0.86)
        .put(G.box, M(x - 0.08, y + 1.06, z + 0.8, 0.42, 0.01, 0.3, -0.35), "--paper");
    } else if (a === 1) {  // the drafting table
      furn.put(G.box, M(x, y + 0.86, z + 0.8, 1.4, 0.05, 0.62, -0.26), "--paper", 0.86);
    } else {
      furn.box([x - w, y + 0.72, z + 0.45, x + w, y + 0.78, z + 1.05], "--paper", 0.86);
    }
    if (a !== 6) for (const s of [-1, 1]) furn.box([x + s * w - 0.04, y, z + 0.5, x + s * w + 0.04, y + 0.72, z + 1.0], "--mullion");
    if (a === 0) furn.box([x + 0.66, y + 0.72, z + 0.15, x + 1.0, y + 0.78, z + 0.45], "--paper", 0.86)  // a return
      .box([x - 0.7, y + 0.78, z + 0.6, x - 0.3, y + 0.86, z + 0.9], "--paper");  // the inbox tray
    if (a === 3) furn.box([x + 0.05, y + 0.78, z + 0.55, x + 0.55, y + 0.8, z + 0.85], "--mullion")
      .put(G.box, M(x + 0.3, y + 0.94, z + 0.86, 0.5, 0.3, 0.02, 0.25), "--eye");  // the laptop
    if (a === 5) furn.box([x + 0.1, y + 0.78, z + 0.55, x + 0.5, y + 0.9, z + 0.85], "--paper");
    if (agent !== "analyst" && a !== 6) furn.box([x - 0.37, y + 0.78, z + 0.86, x - 0.33, y + 0.92, z + 0.9], "--mullion");
  });
  const at = (id) => STATIONS.find((s) => s.id === id).prop;
  const books = (x0, x1, y, z) => {  // a bookcase: carcass, shelves, books
    furn.box([x0, y, 0.02, x0 + 0.06, y + 2.4, z], "--mullion").box([x1 - 0.06, y, 0.02, x1, y + 2.4, z], "--mullion");
    for (let s = 0; s < 4; s += 1) {
      const sy = y + 0.1 + 0.58 * s;
      furn.box([x0, sy - 0.04, 0.02, x1, sy, z], "--mullion");
      if (s === 3) continue;
      for (let bx = x0 + 0.1, i = 0; bx < x1 - 0.25; i += 1) {
        const bw = 0.08 + 0.05 * ((i * 7 + s * 3) % 4);
        const bh = 0.32 + 0.04 * ((i * 5 + s) % 4);
        furn.box([bx, sy, 0.1, bx + bw, sy + bh, z - 0.04], ["--rug-2", "--rug-4", "--rug-1"][(i + s) % 3], i % 2 ? 0.85 : 1);
        bx += bw + (i % 5 === 4 ? 0.14 : 0.015);
      }
    }
  };
  {
    const [bx, by, bz] = at("dag_board");  // the pegboard on two legs, a cork pin board
    furn.box([bx - 3.05, by + 0.55, bz - 0.06, bx + 3.05, by + 2.15, bz], "--mullion")
      .box([bx - 2.98, by + 0.62, bz - 0.06, bx + 2.98, by + 2.08, bz + 0.02], "--floor-4", 0.8);
    for (const s of [-1, 1]) furn.box([bx + s * 2.9 - 0.05, by, bz - 0.25, bx + s * 2.9 + 0.05, by + 0.6, bz + 0.05], "--mullion");
    const [kx, ky, kz] = at("kernels");  // the kernel rack: an open frame, shelves
    furn.box([kx - 1.3, ky, kz - 0.22, kx + 1.3, ky + 1.75, kz - 0.18], "--poche", 1.4);
    for (const s of [-1, 1]) for (const zz of [-0.2, 0.2]) furn.box([kx + s * 1.3 - 0.04, ky, kz + zz - 0.04, kx + s * 1.3 + 0.04, ky + 1.75, kz + zz + 0.04], "--mullion");
    for (const sy of [0.2, 0.8, 1.4, 1.71]) furn.box([kx - 1.3, ky + sy, kz - 0.2, kx + 1.3, ky + sy + 0.04, kz + 0.22], "--mullion");
    for (let i = 0; i < 16; i += 1) {  // its 16 slots, dim inside the engine's lit columns (a rack, not an empty shelf)
      const [sx, sy] = [kx - 1.05 + 0.3 * (i % 8), ky + 0.26 + 0.6 * (i >> 3)];
      furn.box([sx - 0.08, sy, kz + 0.06, sx + 0.08, sy + 0.47, kz + 0.22], "--screen", 0.25);
    }
    const [vx, vy] = at("vault");  // the vault's bookcases
    books(vx - 1.9, vx + 1.9, vy, 0.5);
    // the ARGUS sign's frame, and a second sign on legs in the front half (the building stop never sees the back wall)
    const [wx, wy] = at("window");
    furn.box([wx - 1.1, wy + 0.9, 0, wx + 1.1, wy + 2.5, 0.06], "--mullion")
      .box([wx - 0.8, wy + 0.9, 7.92, wx + 0.8, wy + 1.9, 8.01], "--mullion");
    for (const s of [-0.7, 0.7]) furn.box([wx + s - 0.04, wy, 7.905, wx + s + 0.04, wy + 0.9, 8.0], "--mullion");
    furn.box([0.02, 0, DOOR[0] - 0.06, 0.1, DOOR[2] + 0.06, DOOR[0] + 0.02], "--mullion")  // the door: frame, leaf
      .box([0.02, 0, DOOR[1] - 0.02, 0.1, DOOR[2] + 0.06, DOOR[1] + 0.06], "--mullion")
      .box([0.02, DOOR[2], DOOR[0], 0.1, DOOR[2] + 0.06, DOOR[1]], "--mullion")
      .put(G.box, M(0.5, DOOR[2] / 2, DOOR[1] - 0.45, 1.0, DOOR[2], 0.05, 0, 0.75), "--prop", 0.8);
    const [, oy, oz] = at("owner");  // the You counter, 0.8 u high: scaled with the bots (bots.js K) so their faces show over it
    furn.box([9.15, oy, oz - 0.25, 12.85, oy + 0.76, oz + 0.35], "--paper", 0.8)  // its slots 1.25 apart (layout.rs COUNTER)
      .box([9.1, oy + 0.76, oz - 0.3, 12.9, oy + 0.8, oz + 0.4], "--mullion");
    const [ox, ooy, ooz] = at("outbox");  // the outbox's hopper
    furn.box([ox - 0.4, ooy, ooz - 0.4, ox + 0.4, ooy + 0.9, ooz + 0.4], "--poche", 1.5)
      .box([ox - 0.5, ooy + 0.9, ooz - 0.5, ox + 0.5, ooy + 1.1, ooz + 0.5], "--mullion");
    const [cx, cy, cz] = at("clock");  // the clock on its post: dial and hands
    furn.box([cx - 0.05, cy, cz - 0.05, cx + 0.05, cy + 1.5, cz + 0.05], "--mullion")
      .put(G.cyl12, M(cx, cy + 1.55, cz + 0.08, 0.7, 0.06, 0.7, Math.PI / 2), "--paper")
      .put(G.cyl12, M(cx, cy + 1.55, cz + 0.06, 0.78, 0.04, 0.78, Math.PI / 2), "--mullion")
      .put(G.box, M(cx + 0.08, cy + 1.6, cz + 0.13, 0.04, 0.24, 0.02, 0, 0, -0.9), "--ink")
      .put(G.box, M(cx - 0.04, cy + 1.66, cz + 0.13, 0.03, 0.26, 0.02, 0, 0, 0.3), "--ink");
    // the riser, a slender mast (it stands in front of the lift), and its 80 %
    furn.box([B.riser_x - 0.03, 0, D - 0.18, B.riser_x + 0.03, TOP, D - 0.12], "--mullion")
      .box([B.riser_x - 0.16, 0.8 * TOP - 0.04, D - 0.3, B.riser_x + 0.16, 0.8 * TOP + 0.04, D], "--ink-dim");
  }
  // section 4.2's decor, and the renderer's: in the front halves two sofas, a plan chest, a page press; bookcases on
  // DRAFTING and PRESS; two lab cabinets on BENCH
  for (const [kind, l, x, z] of [...DECOR, [0, 2, 2.1, 7.725], [0, 1, 7.3, 7.8], [1, 1, 11.8, 7.575], [5, 4, 11.0, 7.5],
    [2, 4, 11, 0], [2, 1, 9, 0], [1, 3, 5.0, 2.7], [1, 3, 10.2, 2.7]]) {
    const y = floorY(l);
    if (kind === 0 || kind === 6) {  // a bench
      furn.box([x - 0.9, y + 0.4, z - 0.25, x + 0.9, y + 0.48, z + 0.25], `--rug-${l}`, 1.4)
        .box([x - 0.9, y + 0.48, z - 0.27, x + 0.9, y + 0.9, z - 0.2], `--rug-${l}`, 1.4);
      for (const s of [-1, 1]) furn.box([x + s * 0.8 - 0.04, y, z - 0.2, x + s * 0.8 + 0.04, y + 0.4, z + 0.2], "--mullion");
    } else if (kind === 1) {  // the plan chest and its drawers
      furn.box([x - 0.8, y, z - 0.45, x + 0.8, y + 0.9, z + 0.45], "--figure-dim", 0.9);
      for (let d = 0; d < 3; d += 1) furn.box([x - 0.7, y + 0.2 + 0.25 * d, z + 0.45, x + 0.7, y + 0.23 + 0.25 * d, z + 0.47], "--mullion");
    } else if (kind === 2) {
      books(x - 2, x + 2, y, 0.5);
    } else if (kind === 3) {  // the lab bench and its flasks
      furn.box([1, y, 0.05, 15, y + 0.88, 0.75], "--paper", 0.75).box([0.95, y + 0.88, 0.02, 15.05, y + 0.94, 0.8], "--mullion");
      for (let i = 0; i < 9; i += 1) {
        const fx = 1.6 + 1.25 * i + (i % 2) * 0.3;
        if (Math.abs(fx - 13.5) < 1.1) continue;
        furn.put(G.cyl8, M(fx, y + 1.1, 0.4, 0.18, 0.32 + 0.08 * (i % 3), 0.18), ["--screen", `--rug-${l}`, "--paper"][i % 3],
          i % 3 === 1 ? 2.2 : 1);
      }
    } else if (kind === 4) {  // the fume hood
      furn.box([x - 0.9, y + 0.94, z - 0.45, x + 0.9, y + 2.4, z + 0.45], "--figure-dim", 0.95)
        .box([x - 0.75, y + 1.05, z + 0.45, x + 0.75, y + 1.9, z + 0.47], "--eye");
    } else if (kind === 5) {  // the page press and two paper stacks
      furn.box([x - 0.7, y, z - 0.45, x + 0.7, y + 0.8, z + 0.45], "--mullion", 1.2)
        .put(G.cyl12, M(x, y + 0.92, z, 0.3, 1.5, 0.3, 0, 0, Math.PI / 2), "--paper", 0.9);
      for (const s of [-1, 1]) furn.box([x + s * 1.3 - 0.25, y, z - 0.18, x + s * 1.3 + 0.25, y + 0.3 + 0.1 * s, z + 0.18], "--paper");
    }
  }
  const plant = (l, x, z, s) => {  // a clay pot and a faceted crown
    const y = floorY(l);
    furn.put(G.pot, M(x, y + 0.18 * s, z, 0.44 * s, 0.36 * s, 0.44 * s), "--trunk", 1.15)
      .put(G.ico, M(x, y + (0.36 + 0.4) * s, z, 0.7 * s, 0.9 * s, 0.7 * s), "--tree", 1, (ly) => (ly > 0 ? 1.9 : 1.4));
  };
  for (const [l, x, z, s] of PLANTS) plant(l, x, z, s);
  // more in the front halves the building stop sees, clear of desks, idle spots, props and walks: plants (about one per
  // second bay), gas cylinders, a parasol
  for (const [l, x, z, s] of [[0, 8.3, 8.25, 0.75], [0, 8.75, 7.725, 0.55], [0, 13.4, 8.25, 0.8], [1, 15.3, 8.1, 0.9],
    [1, 5.4, 8.325, 0.7], [3, 10.0, 8.25, 0.85], [4, 5.0, 8.25, 0.85], [4, 13.0, 8.4, 0.7], [5, 3.2, 8.4, 0.7], [5, 7.8, 8.4, 0.7],
    [5, 11.4, 8.4, 0.7]]) plant(l, x, z, s);  // the last three: REVIEW's planters
  for (const [x, tok] of [[5.3, "--screen"], [5.62, "--hardhat"]]) {
    furn.put(G.cyl12, M(x, floorY(3) + 0.62, 8.175, 0.26, 1.24, 0.26), tok, 0.75)
      .put(G.dome, M(x, floorY(3) + 1.24, 8.175, 0.26, 0.2, 0.26), tok, 0.75);
  }
  for (const [x, z] of [[5.6, 7.8], [13.6, 2.1]]) {  // REVIEW's umbrella tables, clear of its walks
    const y = floorY(5);
    furn.put(G.cyl12, M(x, y + 0.72, z, 0.9, 0.04, 0.9), "--paper", 0.86)
      .put(G.cyl6, M(x, y + 1.25, z, 0.05, 2.5, 0.05), "--mullion", 1.4)
      .put(G.cone, M(x, y + 2.35, z, 2.3, 0.4, 2.3), "--hardhat", 0.8);
    for (const s of [-0.75, 0.75]) furn.put(G.cyl12, M(x + s, y + 0.23, z + 0.25, 0.36, 0.46, 0.36), "--rug-5", 1.4);
  }

  const meshes = [];
  const add = (mesh, name, order = 0) => {
    Object.assign(mesh, { name, renderOrder: order });
    meshes.push(mesh);
    scene.add(mesh);
    return mesh;
  };
  // the site is drawn after the lab's opaque surfaces (renderOrder 0.5): their depth rejects the ground hidden behind them
  const sited = add(site.mesh(mat.site), "site", 0.5);
  const pocheMesh = add(poche.mesh(mat.poche), "poche", -3);
  const furnMesh = add(furn.mesh(mat.furn), "furniture");
  const cageMesh = add(cage.mesh(mat.cage), "cage");
  const glass = add(new T.Mesh(glassB.geometry(), mat.glass), "glass", 1);
  add(new T.LineSegments(own(edges(T, [...SHELL, DATUM])), mat.edge), "edges", 1);
  for (const x of [sited, pocheMesh, furnMesh, cageMesh, glass]) own(x.geometry);
  for (const g of tmp) g.dispose();

  const instanced = (geometry, material, cap, name, order = 0) => {
    const mesh = new T.InstancedMesh(geometry, material, cap);
    mesh.instanceMatrix.setUsage(DYNAMIC_DRAW);
    mesh.instanceColor = new T.InstancedBufferAttribute(new Float32Array(cap * 3), 3);
    mesh.frustumCulled = false;
    return add(mesh, name, order);
  };
  const floors = instanced(U.box, mat.floor, NL, "floors", -3);
  const strips = instanced(U.box, mat.glow, 2 * NL, "strips");  // the slab edges', then the chute's
  const pools = instanced(U.fan, mat.lamp, 40, "pools", 2);
  const spills = instanced(U.fan, mat.pool, 12, "spills", 2);  // outside, over the CSS ground: additive
  const washes = instanced(U.wash, mat.pool, 2 * NL - 1, "washes", 2);  // levels 0 to 4, then the shaft per level
  const shadows = instanced(U.fan, mat.shade, 1 + FAMILY[0].cap, "shadows", 1);
  const props = instanced(U.box, mat.glow, 12, "props");
  const chairs = instanced(U.chair, mat.lit, DESKS.length, "chairs");
  // a halo at each lamp, facing the camera, additive (section 17)
  const HALOS = [...PENDANTS.map(([l, x, z]) => [x, l < NL - 1 ? CEIL(l) - 0.86 : floorY(l) + 1.78, z, l, 0.55]),
    [DESKS[2].pos[0] + 0.5, DESKS[2].pos[1] + 1.0, DESKS[2].pos[2] + DESK_AHEAD + 0.75, 2, 0.35],
    ...BOLLARDS.map(([x, z]) => [x, 0.69, z, -1, 0.6])];
  const halos = instanced(U.fan, mat.pool, HALOS.length, "halos", 2);
  const cabs = instanced(U.cab, mat.lit, FAMILY[0].cap, "cabs");
  // the analyst's bank is drawn at -3: a head it hides shows in the x-ray
  const families = FAMILY.map((f) => {
    const mesh = instanced(U[SHAPE[f.name] || "box"], GLOWS.has(f.name) ? mat.glow : mat.lit, f.cap, f.name,
      f.name === "prop_monitors" ? -3 : 0);
    mesh.count = 0;
    mesh.visible = false;
    return mesh;
  });
  LEVELS.forEach((_, l) => {  // the floors, strips and washes stand still
    place(floors, l, [0, floorY(l) - 0.02, 0, FX, floorY(l), D]);
    place(strips, l, [0, floorY(l) - 0.045, D + 0.01, FX, floorY(l) + 0.045, D + 0.07]);
    place(strips, NL + l, [CX1 + 0.005, floorY(l) - 0.035, LZ0 + 0.3, CX1 + 0.03, floorY(l) + 0.035, LZ1 - 0.3]);
    if (l < NL - 1) washes.setMatrixAt(l, M(0, floorY(l), 0, 1, CEIL(l) - floorY(l), 1));
    washes.setMatrixAt(NL - 1 + l, M(LX0, floorY(l), LZ0, (LX1 - LX0) / FX, LH, (LZ1 - LZ0) / D));
  });
  shadows.setMatrixAt(0, M(9.3, -0.3, 4.5, 12.5, 8.25, 1, -Math.PI / 2));  // the contact shadow under the building
  const hemi = new T.HemisphereLight(0xffffff, 0x8f8f8f, 2.2);
  const sun = new T.DirectionalLight(0xffffff, 1.6);
  sun.target.position.set(9, 10, 3);
  scene.add(hemi, sun, sun.target);
  for (let a = 0; a < DESKS.length; a += 1) families[PROPS + a].layers.enable(2 + a);
  hemi.layers.enableAll();
  sun.layers.enableAll();

  const figures = createBots(T, { lit: mat.bot, glow: mat.glow, halo: mat.pool, fan: U.fan, scene, count: AGENT.length, reduced,
    liftX: B.lift.x });
  const bill = new T.Matrix4();  // the camera's rotation: the eyes' halos face it
  for (const mesh of figures.meshes) meshes.push(mesh);
  drawChairs();  // parked until the first frame seats anyone
  // the x-ray over the bots' bodies
  const botXray = add(new T.InstancedMesh(figures.meshes[0].geometry, mat.xray, AGENT.length), "xray-bots", -2);
  Object.assign(botXray, { instanceMatrix: figures.meshes[0].instanceMatrix, instanceColor: figures.meshes[0].instanceColor,
    frustumCulled: false, count: 0 });
  const plane = new T.Plane(new T.Vector3(0, -1, 0), 0);
  const [NONE, ONE] = [[], [plane]];
  let colours = new Map();
  let night = 1;
  let fam = FAMILY.map(() => []);
  let out = null;
  let lights = new Float32Array(NL).fill(0.3);
  let [poolsFixed, slotKey] = [0, ""];  // drawProps' pools, then the slot lamps'
  const COUNTER_TOP = at("owner")[1] + 0.812;
  const lit = new Float32Array(NL).fill(-1);  // the lights the floors were last drawn with
  let size = [1, 1];
  let tierNow = tier;
  let stations = new Map();
  let agents = new Map();
  let clipY = null;
  let compiled = false;
  const black = new T.Color(0, 0, 0);
  let derived = new Map();  // "~" colours: per theme, from the tokens
  const C = (t) => (t[0] === "~" ? derived.get(t) : colours.get(t)) || black;
  const pendant = (l) => (0.2 + 0.8 * lights[l]) * (night ? 1 : 0.08);  // by day a trace: no glare round the desks
  const glowOf = (l) => (night ? 0.08 * lights[l] * lights[l] : 0);  // a level's wash: lit levels only, at night

  function place(mesh, i, [x0, y0, z0, x1, y1, z1]) {
    m4.makeScale(Math.max(x1 - x0, 1e-4), Math.max(y1 - y0, 1e-4), Math.max(z1 - z0, 1e-4));
    m4.setPosition((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2);
    mesh.setMatrixAt(i, m4);
  }
  function tint(mesh, i, c, k = 1) {
    mesh.instanceColor.setXYZ(i, c.r * k, c.g * k, c.b * k);
  }
  function fan(i, x, y, z, rx, rz, c, k, mesh = pools) {
    mesh.setMatrixAt(i, M(x, y, z, rx, rz, 1, -Math.PI / 2));
    tint(mesh, i, c, k);
  }
  /** The state-driven props (monitors, vault, sign, counter, flag, gauge) and the pools, on a change of data or theme. */
  function drawProps() {
    const state = (id) => (stations.get(id) || {}).state || "idle";
    const busy = (id) => ACTIVE.has(state(id));
    const down = (id) => ["degraded", "down"].includes(state(id));
    let i = 0;
    const put = (box, c, k = 1) => {
      place(props, i, box);
      tint(props, i, c, k);
      i += 1;
    };
    DESKS.forEach(({ agent, pos: [x, y, zs] }) => {
      if (agent === "analyst" || agent === "critic") return;  // the bank is the engine's; the lectern
      const on = WORKING.has((agents.get(agent) || {}).state);
      const z = zs + DESK_AHEAD;
      put([x - 0.6, y + 0.92, z + 0.82, x - 0.1, y + 1.26, z + 0.86], C(on || night ? "--screen" : "--eye"), on ? 1 : night ? 0.3 : 1);
    });
    const [vx, vy] = at("vault");
    put([vx - 1.84, vy + 0.06, 0.02, vx + 1.84, vy + 2.3, 0.06], C(busy("vault") ? "--lamp" : down("vault") ? "--ink-faint"
      : "--poche"));
    const [wx, wy] = at("window");
    const sign = [C(down("window") ? "--ink-faint" : "--screen"), busy("window") ? 1 : 0.55];
    put([wx - 1, wy + 1, 0.06, wx + 1, wy + 2.4, 0.09], ...sign);
    put([wx - 0.72, wy + 0.98, 8.01, wx + 0.72, wy + 1.82, 8.055], ...sign);
    const [, oy, oz] = at("owner");
    put([10.3, oy + 0.8, oz + 0.3, 11.7, oy + 1.056, oz + 0.36], C(state("owner") === "attention" ? "--lamp" : "--panel-2"));
    const [ox, ooy, ooz] = at("outbox");
    const flag = state("outbox") === "attention" ? 1 : 0;
    put([ox + 0.38, ooy + 1.1, ooz - 0.02, ox + 0.42, ooy + 1.1 + 0.9 * flag + 0.01, ooz + 0.02], C("--ink-dim"));
    put([ox + 0.42, ooy + 1.6, ooz - 0.02, ox + 0.42 + 0.5 * flag + 1e-3, ooy + 2.0, ooz + 0.02], C("--status-serious"));
    const ledger = stations.get("ledger");
    const d = (ledger && ledger.detail) || {};
    const gauge = d.cap > 0 && d.used >= 0 ? Math.min(1, d.used / d.cap) * TOP : 0;
    put([B.riser_x - 0.08, 0, D - 0.23, B.riser_x + 0.08, Math.max(gauge, 1e-3), D - 0.07], C(ledgerToken(ledger)));
    props.count = i;
    props.instanceMatrix.needsUpdate = true;
    props.instanceColor.needsUpdate = true;
    // the pools (sections 4.3, 5): under each pendant (the first 12, drawLights retints them), before a busy station, at
    // night by each bollard and the door
    let n = 0;
    const lamp = C("--lamp");
    for (const [l, x, z] of PENDANTS) fan(n++, x, floorY(l) + 0.035, z, 2.0, 2.0, lamp, pendant(l));
    DESKS.forEach(({ agent, pos: [x, y, zs] }) => {  // a working desk's screen light
      if (agent !== "critic" && WORKING.has((agents.get(agent) || {}).state)) {
        const [dx, z] = [x - (agent === "analyst" ? 0 : 0.35), zs + DESK_AHEAD];
        fan(n++, dx, y + 0.035, z + 0.55, 1.0, 0.8, C("--screen"), night ? 0.5 : 0.14);
        fan(n++, dx, y + 0.79, z + 0.7, 0.55, 0.32, C("--screen"), night ? 0.6 : 0.15);  // on the desk
      }
    });
    for (const [id, token, dz] of [["vault", "--lamp", 1.2], ["window", "--screen", 1.2], ["kernels", "--screen", 0.9],
      ["owner", "--lamp", 0.6], ["outbox", "--lamp", 0.9], ["dag_board", "--lamp", 0.9]]) {
      const [x, y, z] = at(id);
      if (busy(id)) fan(n++, x, y + 0.035, z + dz, 1.5, 1.2, C(token), night ? 0.8 : 0.24);
    }
    const outside = night ? [...BOLLARDS, [-0.9, 7.5], [8, D + 1.9, 8.5, 1.7, 0.4]] : [];  // and the facade's long, low spill
    outside.forEach(([x, z, rx = 1.5, rz = rx, k = 0.75], i) => fan(i, x, -0.29, z, rx, rz, lamp, k, spills));
    [poolsFixed, pools.count, spills.count, slotKey] = [n, n, outside.length, ""];
    if (out) slotPools();
    for (const m of [pools, spills]) m.instanceMatrix.needsUpdate = m.instanceColor.needsUpdate = true;
  }
  /** A pool of its agent's colour on the counter under each lit slot lamp, after drawProps'; true when they changed. */
  function slotPools() {
    const f = FAMILY[SLOTS];
    const count = out[OUT.counts + SLOTS];
    const key = `${count} ${out.subarray(f.palette, f.palette + count).join()}`;
    if (key === slotKey) return false;
    slotKey = key;
    let n = poolsFixed;
    for (let i = 0; i < count; i += 1) {
      const slot = out[f.palette + i];
      if (slot >= 7) continue;
      const o = f.matrices + 16 * i;
      fan(n++, out[o + 12], COUNTER_TOP, out[o + 14], 0.45, 0.45, fam[SLOTS][slot] || black, 0.9);
    }
    pools.count = n;
    return true;
  }
  /** The level lights (section 4.1): each floor's tone, its strips (slab edge, chute) from --poche to --lamp, its
   *  pendants' pools and its wash (light squared); the shaft's washes are lit at night. */
  function drawLights(force = false) {
    if (!force && lights.every((v, l) => v === lit[l])) return;
    lit.set(lights);
    const lamp = C("--lamp");
    const pocheC = C("--poche");
    LEVELS.forEach((_, l) => {
      const k = lights[l];
      tint(floors, l, C(`--floor-${l}`), 0.45 + 0.65 * k);  // an idle level (0.3) about 0.6 of a busy one
      for (const i of [l, NL + l]) {
        const s = 0.8 * k;
        strips.instanceColor.setXYZ(i, pocheC.r + (lamp.r - pocheC.r) * s, pocheC.g + (lamp.g - pocheC.g) * s,
          pocheC.b + (lamp.b - pocheC.b) * s);
      }
      if (l < NL - 1) tint(washes, l, lamp, glowOf(l));
      tint(washes, NL - 1 + l, C("~shaft"), 1);
    });
    PENDANTS.forEach(([l], i) => tint(pools, i, lamp, pendant(l)));
    HALOS.forEach(([, , , l, r], i) => tint(halos, i, lamp, night ? (l < 0 ? 0.5 : 0.18 + 0.32 * lights[l]) : 0));
    for (const m of [floors, strips, pools, washes, halos]) m.instanceColor.needsUpdate = true;
  }
  /** Each agent's bot from its body's matrix and its presence state; `stepped`: the engine's matrices changed in this frame. */
  function drawBots(stepped, clock) {
    for (let a = 0; a < Math.min(AGENT.length, out[OUT.counts]); a += 1) {
      figures.place(a, out, FAMILY[0].matrices + 16 * a, (agents.get(AGENT[a]) || {}).state, clock ? clock.since(a) : 0, stepped);
    }
    figures.show(true, out[OUT.counts]);
    figures.pose(clock ? clock.t : 0, bill);
    Object.assign(botXray, { count: figures.meshes[0].count, visible: figures.meshes[0].count > 0 });
    drawChairs();
  }
  /** Each chair parked, or slid in under its agent over the second half of the seat blend; out over the first half of the
   *  rise, before the bot walks back through where its backrest stood. */
  function drawChairs() {
    DESKS.forEach(({ pos: [x, y, z] }, a) => {
      const u = Math.min(1, Math.max(0, 2 * figures.seated(a) - 1));
      const k = 1 - u * u * (3 - 2 * u);
      chairs.setMatrixAt(a, M(x + PARK[0] * k, y, z + PARK[1] * k));
    });
    chairs.instanceMatrix.needsUpdate = true;
  }
  function drawFamilies() {
    FAMILY.forEach((f, k) => {
      const mesh = families[k];
      const n = out[OUT.counts + k];
      mesh.count = n;
      mesh.visible = n > 0;
      if (!n) return;
      mesh.instanceMatrix.array.set(out.subarray(f.matrices, f.matrices + 16 * n));
      mesh.instanceMatrix.needsUpdate = true;
      const rgb = mesh.instanceColor.array;
      for (let i = 0; i < n; i += 1) {
        const c = fam[k][out[f.palette + i]] || black;
        rgb[3 * i] = c.r;
        rgb[3 * i + 1] = c.g;
        rgb[3 * i + 2] = c.b;
      }
      mesh.instanceColor.needsUpdate = true;
    });
    for (const k of HIDDEN) families[k].visible = false;
    figures.show(true, out[OUT.counts]);
    // a blob shadow under each agent on its nearest floor; a cab round each rider, or an empty one at the lobby
    const body = FAMILY[0];
    const n = out[OUT.counts];
    let riding = 0;
    for (let i = 0; i < n; i += 1) {
      const o = body.matrices + 16 * i;
      const [x, y, z] = [out[o + 12], out[o + 13], out[o + 14]];
      const floor = Math.max(0, Math.round((y - 0.47) / LH)) * LH + 0.03;
      shadows.setMatrixAt(1 + i, M(x, floor, z, 0.53, 0.45, 1, -Math.PI / 2));  // the bots' 0.8 (bots.js K)
      if (Math.abs(x - B.lift.x) < 0.05) cabs.setMatrixAt(riding++, M(B.lift.x, y - 0.47, B.aisle_z));
    }
    if (!riding) cabs.setMatrixAt(riding++, M(B.lift.x, 0, B.aisle_z));
    shadows.count = 1 + n;
    cabs.count = riding;
    for (const m of [shadows, cabs]) m.instanceMatrix.needsUpdate = true;
    if (slotPools()) pools.instanceMatrix.needsUpdate = pools.instanceColor.needsUpdate = true;
  }
  /** Lambert's diffuse light (three's units: (hemisphere + sun x N.L) / pi) for a world normal, theme L's lights. */
  function lambert(L) {
    const [sky, ground, sunC] = [new T.Color(L.sky), new T.Color(L.ground), new T.Color(L.sun)];
    const d = new T.Vector3(...L.at).sub(sun.target.position).normalize();
    return (x, y, z, m) => {
      const [w, s] = [0.5 * y + 0.5, Math.max(0, x * d.x + y * d.y + z * d.z) * L.power];
      m[0] = ((ground.r + (sky.r - ground.r) * w) * L.hemi + sunC.r * s) / Math.PI;
      m[1] = ((ground.g + (sky.g - ground.g) * w) * L.hemi + sunC.g * s) / Math.PI;
      m[2] = ((ground.b + (sky.b - ground.b) * w) * L.hemi + sunC.b * s) / Math.PI;
    };
  }
  /** After the first frame, the other clip variant drawn once into one pixel (a cut at y 1e4): its shaders compile here,
   *  not on the first move to a stop. */
  function warm() {
    compiled = true;
    const y = plane.constant;
    plane.constant = 1e4;
    renderer.clippingPlanes = clipY === null ? ONE : NONE;
    renderer.setScissorTest(true);
    renderer.setScissor(0, 0, 1, 1);
    renderer.render(scene, camera);
    renderer.setScissorTest(false);
    plane.constant = y;
  }
  function recolour() {
    const L = LIGHTS[night ? 1 : 0];
    const tok = (t) => colours.get(t) || black;
    const [lamp, glassC] = [tok("--lamp"), tok("--glass")];
    derived = new Map([["~head", tok(night ? "--lamp" : "--mullion")],
      ["~lit", night ? lamp.clone().multiplyScalar(0.7) : glassC], ["~treelit", tok(night ? "--lamp" : "--tree")],
      ["~shaft", night ? glassC.clone().multiplyScalar(0.12).add(lamp.clone().multiplyScalar(0.16)) : black],
      ["~block", tok("--site-edge").clone().lerp(tok("--mullion"), night ? 0.22 : 0.35)],
      ["~citywin", night ? lamp.clone().multiplyScalar(0.42) : tok("--window")],
      ["~citydark", night ? tok("--window") : tok("--glass").clone().multiplyScalar(0.85)]]);
    site.paint(C);
    poche.paint(C);
    for (const b of [furn, cage]) b.paint(C, lambert(L), C("--lamp").clone().multiplyScalar(night ? 0.02 : 0));
    mat.edge.color.copy(C("--ink-faint"));
    mat.glass.color.copy(C("--glass"));
    mat.glass.opacity = night ? 0.05 : 0.14;
    mat.shade.opacity = night ? 0.5 : 0.3;
    mat.floor.emissive.copy(lamp).multiplyScalar(night ? 0.05 : 0);
    mat.lit.emissive.copy(lamp).multiplyScalar(night ? 0.03 : 0);
    for (let i = 0; i < FAMILY[0].cap; i += 1) tint(cabs, i, C("--mullion"));
    DESKS.forEach(({ level }, a) => tint(chairs, a, C(`--rug-${level}`), 1.5));
    cabs.instanceColor.needsUpdate = chairs.instanceColor.needsUpdate = true;
    fam = FAMILY.map((f) => {
      const [map, prop] = [REMAP[f.name] || {}, f.name.startsWith("prop_")];
      return PALETTE.map((t) => C(map[t] || (prop && PROP[t]) || t));
    });
    const eye = night ? tok("--screen").clone().lerp(new T.Color(1, 1, 1), 0.2) : tok("--paper");
    figures.paint({ main: fam[0].slice(0, AGENT.length).map((c) => c.clone().offsetHSL(0, 0.2, 0.03)),
      visor: tok("--eye").clone().multiplyScalar(night ? 0.6 : 1), eye, halo: eye.clone().multiplyScalar(night ? 1 : 0.12),
      tone: { warn: tok("--status-warning"), stuck: tok("--status-critical"), good: tok("--status-good"), work: tok("--screen") } });
    hemi.color.setHex(L.sky);
    hemi.groundColor.setHex(L.ground);
    hemi.intensity = L.hemi;
    sun.color.setHex(L.sun);
    sun.intensity = L.power;
    sun.position.set(...L.at);
  }

  const gl = {
    setTier(next) {
      tierNow = next;
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, RATIO[next] || 1));
      renderer.setSize(size[0], size[1], false);
      pools.visible = spills.visible = washes.visible = glass.visible = halos.visible = next !== "low";
      sited.geometry.setDrawRange(0, next === "low" ? lowEnd : Infinity);
      if (out) drawFamilies();
    },
    size(w, h) {
      size = [Math.max(1, w), Math.max(1, h)];
      renderer.setSize(size[0], size[1], false);
    },
    stations(next, who = agents) {
      stations = next;
      agents = who;
      drawProps();
    },
    theme(tokens, isNight) {
      colours = tokens;
      night = isNight ? 1 : 0;
      recolour();
      drawProps();
      drawLights(true);
      if (out) drawFamilies();
    },
    /** Cuts everything above world y (the floor and agent stops), or nothing for null; with `o` ({from, k, lift}: a move
     *  between two cuts) the levels over `from` rise and dissolve by k in the shaders instead, and y is cut there too. */
    clip(y, o = null) {
      clipY = o ? null : y;  // the opening discards in the shaders: three's plane is off
      if (clipY !== null) plane.constant = clipY;
      open.value = o ? [o.from, y ?? 1e4, o.lift * o.k, o.k * o.k] : [1e4, 1e4, 0, 0];
      const [c, g] = y === null ? [Infinity, Infinity] : starts[Math.min(NL - 1, Math.max(0, Math.ceil(y / LH) - 1))];
      cageMesh.geometry.setDrawRange(0, c);
      glass.geometry.setDrawRange(0, g);
    },
    /** The hover's lift: level l rises by rise[l] (u; all 0: none); the hovered level's (-1: none) glass fades. */
    lift(rise, hover = -1) {
      lifts.value.set(rise);
      fade.value = [hover, hover < 0 ? 0 : 0.75];
    },
    /** The engine's frame: instances at bit 0, the camera at bit 2 (`cam`: view, projection), the level lights at bit 3. */
    frame(frame, bits, cam, clock = null) {
      out = frame;
      if (bits & 1) drawFamilies();
      drawBots(Boolean(bits & 1), clock);
      if (bits & 4) {
        camera.matrixWorldInverse.fromArray(cam, 0);
        camera.matrixWorld.copy(camera.matrixWorldInverse).invert();
        const p = camera.projectionMatrix.fromArray(cam, 16).elements;
        // the same orthographic x and y; the depth range widened (near - 60, far + 100): the far paths and trees stay in
        const [n, f] = [(1 + p[14]) / p[10] - 60, (p[14] - 1) / p[10] + 100];
        [p[10], p[14]] = [-2 / (f - n), -(f + n) / (f - n)];
        camera.projectionMatrixInverse.copy(camera.projectionMatrix).invert();
        bill.copy(r4.extractRotation(camera.matrixWorld));
        HALOS.forEach(([x, y, z, , r], i) => halos.setMatrixAt(i, m4.makeScale(r, r, r).premultiply(r4).setPosition(x, y, z)));
        halos.instanceMatrix.needsUpdate = true;
      }
      if (bits & 8) {
        lights.set(out.subarray(OUT.lights, OUT.lights + NL));
        drawLights();
      }
    },
    /** True while a bot is drawn and motion is not reduced: the bots breathe and blink. */
    animating() {
      return out !== null && figures.live();
    },
    /** Draws the stage, or one scissored viewport per roster tile ({agent index, rect} in stage px); {calls, triangles}. */
    render(tiles) {
      renderer.info.reset();
      if (!tiles) {
        renderer.clippingPlanes = clipY === null ? NONE : ONE;
        renderer.render(scene, camera);
        const drawn = { calls: renderer.info.render.calls, triangles: renderer.info.render.triangles };
        if (!compiled) warm();
        return drawn;
      } else {
        renderer.clippingPlanes = NONE;
        const [w, h] = size;
        const az = CAMERA.azimuth_deg * Math.PI / 180;
        const el = CAMERA.elevation_deg * Math.PI / 180;
        renderer.setScissorTest(true);
        for (const { a, rect } of tiles) {
          tile.layers.set(1);
          tile.layers.enable(2 + a);
          const o = FAMILY[0].matrices + 16 * a;
          const [x, y, z] = out ? [out[o + 12], out[o + 13], out[o + 14]] : DESKS[a].pos;
          if (out) figures.solo(a);
          const aspect = rect.width / Math.max(rect.height, 1);
          Object.assign(tile, { left: -TILE_HALF * aspect, right: TILE_HALF * aspect, top: TILE_HALF, bottom: -TILE_HALF });
          const [ya, ye] = out ? [Math.atan2(-out[o + 2], out[o]) + TILE_TURN, TILE_EL] : [az, el];
          tile.position.set(x + 50 * Math.sin(ya) * Math.cos(ye), y + 0.3 + 50 * Math.sin(ye), z + 50 * Math.cos(ya) * Math.cos(ye));
          tile.lookAt(x, y + 0.3, z);
          tile.updateProjectionMatrix();
          tile.updateMatrixWorld();
          renderer.setViewport(rect.x, h - rect.y - rect.height, rect.width, rect.height);
          renderer.setScissor(rect.x, h - rect.y - rect.height, rect.width, rect.height);
          renderer.render(scene, tile);
        }
        renderer.setScissorTest(false);
        renderer.setViewport(0, 0, w, h);
      }
      return { calls: renderer.info.render.calls, triangles: renderer.info.render.triangles };
    },
    dispose() {
      figures.dispose();
      for (const mesh of meshes) if (mesh.isInstancedMesh) mesh.dispose();
      for (const x of owned) x.dispose();
      sun.dispose();
      renderer.clippingPlanes = NONE;
      renderer.renderLists.dispose();
    },
  };
  renderer.info.autoReset = false;
  renderer.setClearColor(0x000000, 0);
  renderer.toneMapping = 0;  // NoToneMapping: a token renders as its hex
  renderer.outputColorSpace = "srgb";
  gl.setTier(tier);
  return gl;
}
