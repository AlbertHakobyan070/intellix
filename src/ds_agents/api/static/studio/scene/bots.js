// studio/scene/bots.js: the agents' 3D figure, a ready bot asset in place of the procedural coat (L-144; docs/contracts/M7.md
// section 30.4; the asset is scripts/studio/build_bot.py's: three.js r186's RobotExpressive, CC0 1.0, merged into one skinned
// geometry over one skeleton, see vendor/bot@*/README.md).
//
// Contract:
// - loadBots() fetches bot.json and bot.bin from the vendor folder (same origin), checks the bin's length and SHA-256 against
//   bot.json and the typed arrays against its own counts, and resolves {asset}; or {degraded: {code, message}} (never
//   rejects), which the scene shows as a named degradation while the procedural figures stay drawn.
// - createBots(T, asset, {material, reduced, count, scene, liftX, layer}) builds, per agent, one SkinnedMesh over the shared
//   position, normal, skin and index attributes and its own colour attribute (the Main parts in the agent's colour, Grey
//   and Black their base colours), its own clone of the bone hierarchy and one AnimationMixer, also on layer `layer` + a
//   (a roster tile's, gl.js). No GLTFLoader: the bones, the skeleton and the clips are made here from the JSON. The
//   material is the scene's Lambert vertex-colour one, which carries the opening and the clip plane.
// - place(a, out, o, state) puts agent a's bot from the engine's body matrix: feet on the floor, yaw from the matrix, scaled so the model's
//   rest height equals the procedural figure's (FIGURE_H: coat hem to crown, engine.rs draw_agent). The clip follows the state:
//   moving (the body moved since the last placement) walks; working at its own desk (the engine's seat drop) sits; waiting_owner
//   waves (three times); done gives a thumbs up; blocked shakes its head (twice); reviewing nods (as long as it reviews, like
//   the engine's own loop); else idle. Crossfade 0.25 s. An idle bot holds a pose (its own phase of Idle, no sway) and so
//   does a bot that has sat down, given its thumbs up, waved or shaken its head: live() is true only while a walk, a nod, a
//   gesture, a sit-down or a crossfade runs, so a lab at rest draws no frames (the scene's section 7).
//   Under reduced motion nothing advances: each clip holds its first frame (the once-only clips, Sitting and ThumbsUp, their
//   last, which is their pose) and the poses still switch.

const FOLDER = "../vendor/bot@robotexpressive-90c63a3d/";
export const BOTS_UNAVAILABLE = "studio_bots_unavailable";
const FIGURE_H = 1.44;  // the procedural figure's height: hip 0.42 + neck 0.55 + head centre 0.23 + radius 0.24
const FADE = 0.25;  // s
const MOVED = 0.004;  // u between two placements: a step
const SEATED = 0.05;  // the engine's seat drop (0.25 at the agent's desk) over which a working agent sits
const CLIP = { waiting_owner: "Wave", done: "ThumbsUp", blocked: "No", reviewing: "Yes" };
const ONCE = new Set(["Sitting", "ThumbsUp"]);  // played once, then held
const HELD = new Set(["Idle"]);  // a pose, not a loop
const REPEATS = { Wave: 3, No: 2 };  // a gesture is played this many times, then held (the engine's ring waves three beats)
const PATH = { translation: "position", rotation: "quaternion", scale: "scale" };
const CLASS = { float32: Float32Array, uint8: Uint8Array, uint16: Uint16Array };
const why = (err) => `${err && err.name}: ${err && err.message}`.slice(0, 200);
const hex = (digest) => Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
const failed = (message) => ({ degraded: { code: BOTS_UNAVAILABLE, message } });

/** The asset, checked; or the named degradation. Never rejects. */
export async function loadBots() {
  try {
    const subtle = globalThis.crypto && globalThis.crypto.subtle;
    if (!subtle) return failed("no crypto.subtle: the page is not a secure context");
    const [json, bin] = await Promise.all([fetch(new URL(FOLDER + "bot.json", import.meta.url)),
      fetch(new URL(FOLDER + "bot.bin", import.meta.url))]);
    for (const r of [json, bin]) if (!r.ok) return failed(`the asset's ${new URL(r.url).pathname.split("/").pop()} answered ${r.status}`);
    const [meta, bytes] = [await json.json(), await bin.arrayBuffer()];
    if (new TextDecoder().decode(bytes.slice(0, 4)) !== "DSAB") return failed("bot.bin does not start with its magic");
    if (hex(await subtle.digest("SHA-256", bytes)) !== meta.bin_sha256) return failed("bot.bin's SHA-256 is not bot.json's");
    const n = meta.vertices;
    const array = (name, type, count) => {
      const a = meta.arrays[name];
      if (!a || a.type !== type || a.count !== count) throw new RangeError(`array ${name} is not ${count} x ${type}`);
      return new CLASS[type](bytes, a.offset, a.count);
    };
    const asset = { meta, position: array("position", "float32", 3 * n), normal: array("normal", "float32", 3 * n),
      skinIndex: array("skinIndex", "uint8", 4 * n), skinWeight: array("skinWeight", "float32", 4 * n),
      material: array("material", "uint8", n), index: array("index", "uint16", 3 * meta.triangles),
      rest: array("rest", "float32", 10 * meta.bones.length), inverseBind: array("inverseBind", "float32", 16 * meta.bones.length),
      view: (a) => new Float32Array(bytes, a.offset, a.count) };
    if (Math.max(...asset.skinIndex) >= meta.bones.length || Math.max(...asset.index) >= n) throw new RangeError("an index is out of range");
    return { asset };
  } catch (err) {
    return failed("the bot asset could not be loaded: " + why(err));
  }
}

/** The bots, one per agent (`count`), added to `scene`; a bot at the lift's x (`liftX`) rides, and a ride is not a walk. */
export function createBots(T, asset, { material, reduced, count, scene, liftX, layer }) {
  const { meta } = asset;
  const names = meta.bones.map((b) => b.name.replace(/[^\w-]/g, "_"));  // a track's node name has no dot
  if (new Set(names).size !== names.length) throw new RangeError("the bot's bone names are not unique after sanitising");
  const template = meta.bones.map((b, i) => {
    const o = new T.Bone();
    const r = asset.rest.subarray(10 * i, 10 * i + 10);
    o.name = names[i];
    o.position.fromArray(r, 0);
    o.quaternion.fromArray(r, 3);
    o.scale.fromArray(r, 7);
    return o;
  });
  meta.bones.forEach((b, i) => { if (b.parent >= 0) template[b.parent].add(template[i]); });
  const inverses = meta.bones.map((_, i) => new T.Matrix4().fromArray(asset.inverseBind, 16 * i));
  const clips = new Map(meta.clips.map((c) => [c.name, new T.AnimationClip(c.name, c.duration, c.tracks.map((t) => {
    const Track = t.path === "rotation" ? T.QuaternionKeyframeTrack : T.VectorKeyframeTrack;
    return new Track(`${names[t.bone]}.${PATH[t.path]}`, asset.view(t.times), asset.view(t.values));
  }))]));
  const shared = { position: new T.BufferAttribute(asset.position, 3), normal: new T.BufferAttribute(asset.normal, 3),
    skinIndex: new T.BufferAttribute(asset.skinIndex, 4), skinWeight: new T.BufferAttribute(asset.skinWeight, 4),
    index: new T.BufferAttribute(asset.index, 1) };
  const [lo, hi] = [meta.bounds.min[1], meta.bounds.max[1]];
  const k = FIGURE_H / (hi - lo);
  const grey = new T.Color();
  const black = new T.Color();
  const main = new T.Color();
  const owned = [];
  const bots = Array.from({ length: count }, (_, a) => {
    const root = template[0].clone(true);
    const bones = [];
    root.traverse((o) => bones.push(o));
    if (bones.length !== template.length) throw new RangeError("the cloned skeleton lost bones");
    const geometry = new T.BufferGeometry();
    for (const [name, attribute] of Object.entries(shared)) {
      if (name === "index") geometry.setIndex(attribute);
      else geometry.setAttribute(name, attribute);
    }
    geometry.setAttribute("color", new T.BufferAttribute(new Float32Array(3 * meta.vertices), 3));
    const mesh = new T.SkinnedMesh(geometry, material);
    mesh.frustumCulled = false;
    mesh.name = `bot-${a}`;
    mesh.layers.enable(layer + a);
    const group = new T.Group();
    group.add(mesh, root);
    group.visible = false;
    mesh.bind(new T.Skeleton(bones, inverses), new T.Matrix4());  // identity bind: the model space is the bones' own
    scene.add(group);
    owned.push(geometry, mesh.skeleton);
    // matrices are composed only when something moved (a frame would recompose 47 objects per bot): the group when the
    // agent moves, the bones when a clip advanced, and the skeleton's bone texture is rebuilt only then
    for (const o of [group, ...bones]) o.matrixAutoUpdate = false;
    const bot = { group, mesh, bones, mixer: new T.AnimationMixer(group), at: null, pose: new Float64Array(5), clip: null, playing: null,
      fadeEnd: 0, dirty: false, stale: true };
    const update = mesh.skeleton.update.bind(mesh.skeleton);
    mesh.skeleton.update = () => {
      if (!bot.stale) return;
      bot.stale = false;
      update();
    };
    return bot;
  });
  let last = null;

  /** The mixer's step, then the bones' matrices from their new position and rotation. */
  function advance(bot, dt) {
    bot.mixer.update(dt);
    for (const o of bot.bones) o.updateMatrix();
    bot.stale = true;
  }
  const running = (b, now) => (b.playing && b.playing.isRunning()) || now < b.fadeEnd;

  function play(bot, a, name) {
    if (bot.clip === name) return;
    const clip = clips.get(name);
    const next = bot.mixer.clipAction(clip);
    const once = ONCE.has(name);
    if (once) next.setLoop(T.LoopOnce, 1);
    else if (REPEATS[name]) next.repetitions = REPEATS[name];
    next.clampWhenFinished = once || Boolean(REPEATS[name]);
    next.reset();
    if (reduced) {
      next.time = once ? clip.duration : 0;
      next.paused = true;
      if (bot.playing) bot.playing.stop();
      next.play();
      advance(bot, 0);
    } else {
      if (HELD.has(name)) {
        next.time = (a * 0.61) % clip.duration;  // seven bots, seven poses
        next.paused = true;
      }
      next.play();
      if (bot.playing) {
        bot.playing.crossFadeTo(next, FADE, false);
        bot.fadeEnd = performance.now() + 1000 * FADE + 50;
      }
    }
    bot.clip = name;
    bot.playing = next;
    bot.dirty = true;  // a held pose is applied once: tick() skips a bot nothing moves
  }

  return {
    /** Agent `a`'s bot from its body's matrix (the engine's 16 floats at `o`); `state` is its presence state. `stepped`: the
     *  engine's matrices changed in this frame, else nothing moved (a bot that was walking stops). */
    place(a, out, o, state, stepped) {
      const bot = bots[a];
      const [x, y, z] = [out[o + 12], out[o + 13], out[o + 14]];
      const seat = 0.95 - Math.hypot(out[o + 4], out[o + 5], out[o + 6]);  // the coat is 0.95 - seat tall (engine.rs)
      const floor = y - 0.47 + seat / 2;
      const riding = Math.abs(x - liftX) < 0.05;
      const { pose } = bot;
      const moved = stepped && bot.at !== null && !riding && Math.hypot(x - pose[0], z - pose[2], floor - pose[1]) > MOVED;
      bot.at = true;
      const { group } = bot;
      if (x !== pose[0] || floor !== pose[1] || z !== pose[2] || out[o] !== pose[3] || out[o + 2] !== pose[4]) {
        pose.set([x, floor, z, out[o], out[o + 2]]);
        group.position.set(x, floor - lo * k, z);
        group.rotation.y = Math.atan2(-out[o + 2], out[o]);
        group.scale.setScalar(k);
        group.updateMatrix();
        bot.stale = true;
      }
      group.visible = true;
      play(bot, a, moved ? "Walking" : state === "working" && seat > SEATED ? "Sitting" : CLIP[state] || "Idle");
    },
    show(on, n = count) {
      bots.forEach((b, a) => { b.group.visible = on && a < n && b.at !== null; });
    },
    /** True while a clip runs: a walk, a gesture, a sit-down or a crossfade (never under reduced motion). */
    live() {
      return !reduced && bots.some((b) => b.group.visible && running(b, performance.now()));
    },
    /** Advances every clip by the time since the last call (none under reduced motion). */
    tick() {
      const now = performance.now();
      const dt = last === null ? 0 : Math.min(0.1, (now - last) / 1000);
      last = now;
      if (reduced) return;
      for (const b of bots) {
        if (!b.dirty && !running(b, now)) continue;
        advance(b, dt);
        b.dirty = false;
      }
    },
    /** Recolours in place: `colours` ({main: [Color per agent], grey, black}); the Main parts take the agent's. */
    paint(colours) {
      grey.copy(colours.grey);
      black.copy(colours.black);
      bots.forEach((b, a) => {
        main.copy(colours.main[a]);
        const c = b.mesh.geometry.attributes.color;
        for (let i = 0; i < meta.vertices; i += 1) {
          const m = asset.material[i];
          const v = m === 1 ? main : m === 0 ? grey : black;
          c.setXYZ(i, v.r, v.g, v.b);
        }
        c.needsUpdate = true;
      });
    },
    dispose() {
      for (const x of owned) x.dispose();
      for (const b of bots) {
        b.mixer.stopAllAction();
        scene.remove(b.group);
      }
    },
  };
}
