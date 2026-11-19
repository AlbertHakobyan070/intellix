// studio/scene/gl.js: the 3D tier, which only renders (docs/contracts/M7.md section 30.4; docs/CONSOLE_DESIGN.md sections
// 3.1, 3.5 and 4.1 to 4.3; docs/AGENT_STUDIO.md section 8 as its section 16.4 amends it; S3).
//
// Contract:
// - createGl(T, renderer, tier) takes three's namespace (scene.js loads it by import("./three.js"); this module imports no
//   three of its own) and the page's one WebGLRenderer, and builds the building once from layout.js: the slabs, walls,
//   parapet and the shaft's posts as one merged mesh, their cut faces in poche as another, every edge of them and the
//   datum line at ground level as one LineSegments, the shaft's and chute's glass as one mesh, the furniture and station
//   props as one instanced mesh, the six ceiling lamp strips as one, the blob shadows as one; then one InstancedMesh per
//   output family of abi.js's FAMILY (the cast, the props, badges, the seven capsule families, markers, lamps, kernel
//   columns, pegboard and dimension ticks, shaft and chute segments) over a unit part of the family's shape, since the
//   engine's matrices scale a unit-sized part centred at its point.
// - frame(out, bits, cam) copies the engine's output: per family whose matrices changed, its instanceMatrix array from the
//   frame (once per family per dirty frame), its count, and its instanceColor from the palette slots; the camera's view and
//   projection from `cam` (the engine's, or scene.js's blend during a move between stops); the level lights. Nothing here
//   computes motion.
// - The building is a backdrop: its slabs, walls, poche, edges and lamp strips are drawn first, depth-tested among
//   themselves, then the depth buffer is cleared once (a hook on an empty mesh between them), so the cast, the capsules and
//   the props are depth-tested only among themselves and the building never hides them. Under the 18 degree camera the
//   floor above and its cut face would otherwise hide the back of each level: its props, its window spot, an agent's head.
//   One render call, so one shadow pass with every caster.
// - theme(palette) takes the PALETTE tokens resolved to three Colors and recolours materials and instances in place: no
//   new context, no new material. setTier() sets the pixel ratio (high <= 2, medium <= 1.5, low 1) and the shadows (a
//   1024 map at high, blob shadows otherwise). render(tiles) draws the stage, or the roster's scissored viewports, each
//   the figure alone (the cast and that agent's prop, by layers) with no shadow pass of its own.
// - dispose() frees this building's geometries, materials, instance buffers and the shadow map, and the renderer's lists;
//   the renderer and its context stay for the next scene.

import { FAMILY, OUT, PALETTE } from "../engine/abi.js";
import { CAMERA, BUILDING as B, DESKS, LEVEL_H, LEVELS, STATIONS } from "../engine/layout.js";
import { ledgerToken } from "./flat.js";

const SLOT = Object.fromEntries(PALETTE.map((token, i) => [token, i]));
const RATIO = { high: 2, medium: 1.5, low: 1 };
const DYNAMIC_DRAW = 35048;                                                  // WebGL's DYNAMIC_DRAW: instances change often
const TOP = LEVELS.length * LEVEL_H;
const RIGHT = B.chute.x + B.chute.w / 2;
const D = B.depth;
const POSTS = [B.lift.x - B.lift.w / 2, B.lift.x + B.lift.w / 2, B.chute.x - B.chute.w / 2, RIGHT];
// boxes as [x0, y0, z0, x1, y1, z1]: the slabs (the roof the seventh), the back wall, the cut wall, the parapet, the posts
const SHELL = [
  ...LEVELS.map((_, l) => [-0.2, l * LEVEL_H - 0.3, 0, RIGHT, l * LEVEL_H, D]), [-0.2, TOP - 0.3, 0, RIGHT, TOP, D],
  [-0.2, -0.3, -0.2, RIGHT, TOP, 0], [-0.2, -0.3, 0, 0, TOP, D], [-0.2, TOP, D - 0.25, RIGHT, B.parapet_y, D],
  ...POSTS.map((x) => [x - 0.05, 0, D - 0.1, x + 0.05, TOP, D])];
const CUT = SHELL.filter((b) => b[5] === D).map(([x0, y0, , x1, y1]) => [x0, y0, D, x1, y1, D + 0.02]);
const GLASS = [[POSTS[0], 0, D - 0.06, POSTS[1], TOP, D - 0.04], [POSTS[2], 0, D - 0.06, POSTS[3], TOP, D - 0.04]];
// each family's unit part (section 3.5's cast: a six-sided coat prism, an icosahedron head, a visor and arm boxes; one
// prop each; the capsule families of section 4.6)
const SHAPE = { bodies: "coat", heads: "gem", visors: "box", arms: "box", prop_headset: "ring", prop_stylus: "rod",
  prop_glasses: "box", prop_hardhat: "hat", prop_monitors: "box", prop_pages: "box", prop_magnifier: "ring", badges: "gem",
  capsule_tray: "tray", capsule_vial: "vial", capsule_plate: "plate", capsule_core: "gem", capsule_booklet: "booklet",
  capsule_folio: "folio", capsule_crate: "box", markers: "box", slot_lamps: "box", kernel_columns: "box",
  pegboard_ticks: "box", dimension_ticks: "box", spine_segments: "box" };
const GLOWS = new Set(["visors", "prop_monitors", "slot_lamps", "kernel_columns", "spine_segments", "markers"]);
const CASTS = new Set(["bodies", "heads", "arms", "prop_hardhat", "prop_pages"]);
const FIGURE = new Set(["bodies", "heads", "visors", "arms", "badges"]);
const PROPS = FAMILY.findIndex((f) => f.name === "prop_headset");          // agent a's prop is family PROPS + a

function boxes(T, list) {
  const pos = [];
  const nor = [];
  const index = [];
  for (const b of list) {
    for (const [a, u, v] of [[0, 1, 2], [1, 2, 0], [2, 0, 1]]) {
      for (const sign of [1, -1]) {
        const [p, q] = sign > 0 ? [u, v] : [v, u];                     // p x q is the outward normal: counter-clockwise faces
        const base = pos.length / 3;
        for (const [sp, sq] of [[0, 0], [1, 0], [1, 1], [0, 1]]) {
          const c = [0, 0, 0];
          const n = [0, 0, 0];
          c[a] = b[a + (sign > 0 ? 3 : 0)];
          c[p] = b[p + 3 * sp];
          c[q] = b[q + 3 * sq];
          n[a] = sign;
          pos.push(...c);
          nor.push(...n);
        }
        index.push(base, base + 1, base + 2, base, base + 2, base + 3);
      }
    }
  }
  const g = new T.BufferGeometry();
  g.setAttribute("position", new T.BufferAttribute(new Float32Array(pos), 3));
  g.setAttribute("normal", new T.BufferAttribute(new Float32Array(nor), 3));
  g.setIndex(index);
  return g;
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

/** The furniture and the station props as [x0, y0, z0, x1, y1, z1, token]: section 4.2's props driven by StationState. */
function furniture(stations) {
  const at = (id) => STATIONS.find((s) => s.id === id).pos;
  const state = (id) => stations.get(id) || null;
  const lit = (id) => (state(id) ? state(id).state : "idle");
  const items = DESKS.map(({ pos: [x, y, z] }) => [x - 0.7, y, z + 0.45, x + 0.7, y + 0.75, z + 1.05, "--line"]);
  const [bx, by] = at("dag_board");
  const [kx, ky, kz] = at("kernels");
  const [vx, vy] = at("vault");
  const [wx, wy] = at("window");
  const [ox, oy, oz] = at("outbox");
  const [cx, cy, cz] = at("clock");
  const ledger = state("ledger");
  const d = (ledger && ledger.detail) || {};
  const gauge = d.cap > 0 && d.used >= 0 ? Math.min(1, d.used / d.cap) * TOP : 0;
  const flag = lit("outbox") === "attention" ? 1 : 0;
  items.push(
    [bx - 3, by + 0.9, 0, bx + 3, by + 2.65, 0.08, "--panel-2"],                       // the pegboard
    [kx - 1.3, ky, kz - 0.45, kx + 1.3, ky + 1.7, kz - 0.25, "--line"],                // the kernel rack's back
    [vx - 1.3, vy, 0.1, vx + 1.3, vy + 2, 0.9,                                          // the vault's shelves
      { busy: "--lamp", degraded: "--ink-faint", down: "--ink-faint" }[lit("vault")] || "--panel-2"],
    [wx - 1, wy + 1, 0, wx + 1, wy + 2.4, 0.06, "--screen"],                           // the window
    [0, 0, 4.4, 0.08, 2.2, 5.6, "--ink-dim"],                                           // the door
    [9.4, 0, 4.4, 12.6, 0.95, 5.0, "--line"],                                           // the You counter
    [10.2, 1.9, 4.95, 11.8, 2.3, 5.0, lit("owner") === "attention" ? "--lamp" : "--panel-2"],   // its sign
    [ox + 0.4, oy + 0.6, oz - 0.4, ox + 1.2, oy + 1.4, oz + 0.4, "--line"],           // the chute's mouth
    [ox + 0.78, oy + 1.4, oz - 0.02, ox + 0.82, oy + 1.4 + 0.9 * flag, oz + 0.02, "--ink-dim"],   // the outbox flag
    [ox + 0.82, oy + 1.9, oz - 0.02, ox + 0.82 + 0.5 * flag, oy + 2.3, oz + 0.02, "--status-serious"],
    [cx - 0.5, cy + 1.6, cz + 0.3, cx + 0.5, cy + 2.4, cz + 0.4, "--panel-2"],         // the clock's dial
    [DESKS[6].pos[0] - 1, DESKS[6].pos[1], 2.6, DESKS[6].pos[0] + 1, DESKS[6].pos[1] + 0.15, 4.2, "--line"],   // the dais
    [B.riser_x - 0.1, 0, D - 0.25, B.riser_x + 0.1, TOP, D - 0.05, "--line"],         // the riser
    [B.riser_x - 0.15, 0, D - 0.3, B.riser_x + 0.15, gauge, D, ledgerToken(ledger)],  // its gauge
    [B.riser_x - 0.25, 0.8 * TOP - 0.04, D - 0.3, B.riser_x + 0.25, 0.8 * TOP + 0.04, D, "--ink-dim"]);   // 80 %
  return items;
}

export function createGl(T, renderer, tier) {
  const scene = new T.Scene();
  const camera = new T.OrthographicCamera(-1, 1, 1, -1, 1, 100);
  camera.matrixAutoUpdate = false;
  camera.matrixWorldAutoUpdate = false;
  const tile = new T.OrthographicCamera(-1, 1, 1, -1, 1, 100);
  const owned = [];
  const own = (x) => (owned.push(x), x);
  const unit = {
    box: own(new T.BoxGeometry(1, 1, 1)), coat: own(new T.CylinderGeometry(0.38, 0.5, 1, 6)),
    gem: own(new T.IcosahedronGeometry(0.5, 0)), ring: own(new T.TorusGeometry(0.42, 0.08, 6, 16)),
    rod: own(new T.CylinderGeometry(0.5, 0.5, 1, 6)), hat: own(new T.CylinderGeometry(0.42, 0.5, 1, 8)),
    tray: own(new T.BoxGeometry(1, 0.35, 0.8)), vial: own(new T.CylinderGeometry(0.25, 0.25, 1, 8)),
    plate: own(new T.BoxGeometry(1, 1, 0.12)), booklet: own(new T.BoxGeometry(0.75, 1, 0.25)),
    folio: own(new T.BoxGeometry(0.8, 1, 0.08)), disc: own(new T.CylinderGeometry(0.5, 0.5, 0.02, 12)),
  };
  const mat = {
    shell: own(new T.MeshLambertMaterial()), poche: own(new T.MeshBasicMaterial()),
    edge: own(new T.LineBasicMaterial()), glass: own(new T.MeshBasicMaterial({ transparent: true, opacity: 0.14, depthWrite: false })),
    lit: own(new T.MeshLambertMaterial()), glow: own(new T.MeshBasicMaterial()),
    blob: own(new T.MeshBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.2, depthWrite: false })),
  };
  const shell = new T.Mesh(own(boxes(T, SHELL)), mat.shell);
  shell.receiveShadow = true;
  const poche = new T.Mesh(own(boxes(T, CUT)), mat.poche);
  // every edge, and the datum line at ground level across the front (section 3.1; a flat box gives its edges)
  const lines = new T.LineSegments(own(edges(T, [...SHELL, [B.mark_x - 0.8, 0, D, B.dims.x + 2 * B.dims.step + 0.4, 0, D]])),
    mat.edge);
  const glass = new T.Mesh(own(boxes(T, GLASS)), mat.glass);
  // drawn after the backdrop (renderOrder -2) and before everything else (0); it has nothing to draw
  const clear = new T.Mesh(own(new T.BufferGeometry()), mat.glow);
  clear.frustumCulled = false;
  clear.renderOrder = -1;
  clear.onBeforeRender = () => {
    renderer.state.buffers.depth.setMask(true);
    renderer.clearDepth();
  };
  scene.add(shell, poche, lines, glass, clear);

  const instanced = (geometry, material, cap) => {
    const mesh = new T.InstancedMesh(geometry, material, cap);
    mesh.instanceMatrix.setUsage(DYNAMIC_DRAW);
    mesh.instanceColor = new T.InstancedBufferAttribute(new Float32Array(cap * 3), 3);
    mesh.frustumCulled = false;
    scene.add(mesh);
    return mesh;
  };
  let stations = new Map();
  const props = instanced(unit.box, mat.lit, furniture(stations).length);
  props.receiveShadow = true;
  const strips = instanced(unit.box, mat.glow, LEVELS.length);
  for (const backdrop of [shell, poche, lines, strips]) backdrop.renderOrder = -2;
  const blobs = instanced(unit.disc, mat.blob, FAMILY[0].cap);
  const families = FAMILY.map((f) => {
    const mesh = instanced(unit[SHAPE[f.name]], GLOWS.has(f.name) ? mat.glow : mat.lit, f.cap);
    mesh.count = 0;
    mesh.visible = false;
    mesh.castShadow = CASTS.has(f.name);
    return mesh;
  });
  const hemi = new T.HemisphereLight(0xffffff, 0x8f8f8f, 2.2);
  const sun = new T.DirectionalLight(0xffffff, 1.6);
  sun.position.set(-4, 30, 26);
  sun.target.position.set(9, 8, 3);
  sun.shadow.mapSize.set(1024, 1024);
  Object.assign(sun.shadow.camera, { left: -16, right: 16, top: 16, bottom: -16, near: 1, far: 80 });
  sun.shadow.camera.updateProjectionMatrix();
  scene.add(hemi, sun, sun.target);
  // a roster tile draws the live figure only (AGENT_STUDIO.md section 8): the cast on layer 1 and each agent's own prop on
  // layer 2 + its index, lit by both lights; seven tiles then stay within section 12's 60 draw calls
  FAMILY.forEach((f, k) => {
    if (FIGURE.has(f.name)) families[k].layers.enable(1);
  });
  for (let a = 0; a < DESKS.length; a += 1) families[PROPS + a].layers.enable(2 + a);
  hemi.layers.enableAll();
  sun.layers.enableAll();

  const m4 = new T.Matrix4();
  let palette = PALETTE.map(() => new T.Color(0x888888));
  let out = null;
  let lights = new Float32Array(LEVELS.length).fill(0.3);
  let size = [1, 1];

  function colour(mesh, i, token) {
    const c = palette[SLOT[token]];
    mesh.instanceColor.setXYZ(i, c.r, c.g, c.b);
  }
  function place(mesh, i, [x0, y0, z0, x1, y1, z1]) {
    m4.makeScale(Math.max(x1 - x0, 1e-4), Math.max(y1 - y0, 1e-4), Math.max(z1 - z0, 1e-4));
    m4.setPosition((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2);
    mesh.setMatrixAt(i, m4);
  }
  function drawProps() {
    furniture(stations).forEach((item, i) => {
      place(props, i, item);
      colour(props, i, item[6]);
    });
    props.instanceMatrix.needsUpdate = true;
    props.instanceColor.needsUpdate = true;
  }
  function drawStrips() {
    const lamp = palette[SLOT["--lamp"]];
    LEVELS.forEach((_, l) => {
      place(strips, l, [1, (l + 1) * LEVEL_H - 0.45, D - 0.5, B.floor_x - 1, (l + 1) * LEVEL_H - 0.3, D - 0.05]);   // under the cut edge
      strips.instanceColor.setXYZ(l, lamp.r * lights[l], lamp.g * lights[l], lamp.b * lights[l]);
    });
    strips.instanceMatrix.needsUpdate = true;
    strips.instanceColor.needsUpdate = true;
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
        const c = palette[out[f.palette + i]];
        rgb[3 * i] = c.r;
        rgb[3 * i + 1] = c.g;
        rgb[3 * i + 2] = c.b;
      }
      mesh.instanceColor.needsUpdate = true;
    });
    // a blob shadow under each agent, on the floor of the level its body is nearest (medium and low)
    const body = FAMILY[0];
    const n = out[OUT.counts];
    for (let i = 0; i < n; i += 1) {
      const o = body.matrices + 16 * i;
      const floor = Math.max(0, Math.round((out[o + 13] - 0.85) / LEVEL_H)) * LEVEL_H + 0.02;
      place(blobs, i, [out[o + 12] - 0.4, floor - 0.01, out[o + 14] - 0.3, out[o + 12] + 0.4, floor + 0.01, out[o + 14] + 0.3]);
    }
    blobs.count = n;
    blobs.instanceMatrix.needsUpdate = true;
  }

  const gl = {
    setTier(next) {
      const high = next === "high";
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, RATIO[next] || 1));
      renderer.setSize(size[0], size[1], false);
      if (renderer.shadowMap.enabled !== high) {
        renderer.shadowMap.enabled = high;
        for (const m of Object.values(mat)) m.needsUpdate = true;
      }
      sun.castShadow = high;
      blobs.visible = !high;
    },
    size(w, h) {
      size = [Math.max(1, w), Math.max(1, h)];
      renderer.setSize(size[0], size[1], false);
    },
    stations(next) {
      stations = next;
      drawProps();
    },
    theme(colours) {
      palette = colours;
      mat.shell.color.copy(palette[SLOT["--panel-2"]]);
      mat.poche.color.copy(palette[SLOT["--poche"]]);
      mat.edge.color.copy(palette[SLOT["--ink-dim"]]);
      mat.glass.color.copy(palette[SLOT["--screen"]]);
      drawProps();
      drawStrips();
      if (out) drawFamilies();
    },
    /** The engine's frame: instances when bit 0 (matrices) is set, the camera at bit 2 (`cam`, view then projection: the
     *  engine's, or scene.js's blend during a move between stops), the level lights at bit 3. */
    frame(frame, bits, cam) {
      out = frame;
      if (bits & 1) drawFamilies();
      if (bits & 4) {
        camera.matrixWorldInverse.fromArray(cam, 0);
        camera.matrixWorld.copy(camera.matrixWorldInverse).invert();
        camera.projectionMatrix.fromArray(cam, 16);
        camera.projectionMatrixInverse.copy(camera.projectionMatrix).invert();
      }
      if (bits & 8) {
        lights = out.slice(OUT.lights, OUT.lights + LEVELS.length);
        drawStrips();
      }
    },
    /** Draws the stage, or one scissored viewport per roster tile ({agent index, rect} in stage px); {calls, triangles}. */
    render(tiles) {
      renderer.info.reset();
      if (!tiles) {
        renderer.render(scene, camera);
      } else {
        const [w, h] = size;
        const az = CAMERA.azimuth_deg * Math.PI / 180;
        const el = CAMERA.elevation_deg * Math.PI / 180;
        renderer.setScissorTest(true);
        const shadows = renderer.shadowMap.autoUpdate;
        renderer.shadowMap.autoUpdate = false;                       // the tiles reuse the stage's map: no pass per tile
        for (const { a, rect } of tiles) {
          tile.layers.set(1);
          tile.layers.enable(2 + a);
          const o = FAMILY[0].matrices + 16 * a;
          const [x, y, z] = out ? [out[o + 12], out[o + 13], out[o + 14]] : DESKS[a].pos;
          const aspect = rect.width / Math.max(rect.height, 1);
          Object.assign(tile, { left: -1.3 * aspect, right: 1.3 * aspect, top: 1.3, bottom: -1.3 });
          tile.position.set(x + 50 * Math.sin(az) * Math.cos(el), y + 50 * Math.sin(el), z + 50 * Math.cos(az) * Math.cos(el));
          tile.lookAt(x, y, z);
          tile.updateProjectionMatrix();
          tile.updateMatrixWorld();
          renderer.setViewport(rect.x, h - rect.y - rect.height, rect.width, rect.height);
          renderer.setScissor(rect.x, h - rect.y - rect.height, rect.width, rect.height);
          renderer.render(scene, tile);
        }
        renderer.shadowMap.autoUpdate = shadows;
        renderer.setScissorTest(false);
        renderer.setViewport(0, 0, w, h);
      }
      return { calls: renderer.info.render.calls, triangles: renderer.info.render.triangles };
    },
    dispose() {
      for (const mesh of [props, strips, blobs, ...families]) mesh.dispose();
      for (const x of owned) x.dispose();
      sun.dispose();
      renderer.renderLists.dispose();
    },
  };
  renderer.info.autoReset = false;
  renderer.setClearColor(0x000000, 0);
  gl.setTier(tier);
  return gl;
}
