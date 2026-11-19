"""The committed studio engine module, its encoder and its golden (docs/contracts/M7.md sections 30.4 to 30.6; ADR-0017
Decisions 2 to 4; S3).

- Always (no Rust needed): the module's sha256 equals its MANIFEST's, its folder is `dsa-engine@<first 8 hex>`, it starts with
  `\\0asm`, its import section is empty and its memory starts below 17 pages (a dropped stack flag gives 17), it fits 64 KB,
  it exports section 30.4's functions, the MANIFEST's `source_sha256` equals the crate's files now, `wasm.js` names it, the
  crate has no dependency and no build.rs, and neither the module's bytes nor its MANIFEST match `SECRETS`.
- `abi.js` holds every `ArtifactKind`, `AgentId`, `PresenceState`, `StationId`, `Transient.kind` (and the other enums the
  records carry) at its Python index.
- With node: the golden's records equal `encode.js`'s and its frame hashes equal the committed module's
  (`tests/studio/engine_frames.mjs`); consecutive keyframes repeating a transient give one transient record; the encoder throws
  on an unknown enum value, clamps a `since` before the epoch by more than 2^31 - 1 ms to -2^31, re-bases with a reset before
  a time would leave i32, and sends 16 kernels only.
The source-to-binary proof is the rebuild in `test_engine_cargo.py`."""
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import get_args

import pytest

from ds_agents.api import server
from ds_agents.plan.ir import AgentId, ArtifactKind
from ds_agents.studio.models import Flag, PresenceState, StationId, StationState, Transient
from tests.api.test_static import SECRETS

ROOT = Path(__file__).resolve().parents[2]
CRATE = ROOT / "studio-engine"
STUDIO = server.STATIC_DIR / "studio"
ENGINE = STUDIO / "engine"
GOLDEN = ROOT / "contracts" / "golden" / "studio_engine_frames.v1.json"
FRAMES = Path(__file__).with_name("engine_frames.mjs")
EXPORTS = {"memory", "eng_init", "eng_in_ptr", "eng_in_cap", "eng_ingest", "eng_view", "eng_stop", "eng_orbit", "eng_motion",
           "eng_step", "eng_out_ptr", "eng_out_len", "eng_ev_ptr", "eng_ev_len"}
NODE = pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH: the encoder and the module are not run")


def _recipe():
    spec = importlib.util.spec_from_file_location("build_engine", ROOT / "scripts" / "studio" / "build_engine.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _module() -> tuple[Path, bytes, dict]:
    (folder,) = sorted((STUDIO / "vendor").glob("dsa-engine@*"))                 # exactly one committed module
    return folder, (folder / "engine.wasm").read_bytes(), json.loads((folder / "MANIFEST.json").read_text(encoding="utf-8"))


def _leb(data: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[i]
        value |= (byte & 0x7F) << shift
        i += 1
        shift += 7
        if not byte & 0x80:
            return value, i


def _sections(data: bytes) -> dict[int, bytes]:
    """The module's sections by id (custom sections, id 0, left out)."""
    assert data[:8] == b"\0asm\x01\0\0\0"
    out, i = {}, 8
    while i < len(data):
        sid = data[i]
        size, i = _leb(data, i + 1)
        if sid:
            assert sid not in out, f"section {sid} twice"
            out[sid] = data[i:i + size]
        i += size
    assert i == len(data)
    return out


def _exports(section: bytes) -> set[str]:
    count, i = _leb(section, 0)
    names = set()
    for _ in range(count):
        size, i = _leb(section, i)
        names.add(section[i:i + size].decode())
        i += size + 1                                                            # the kind byte
        _, i = _leb(section, i)                                                  # the index
    return names


def _abi() -> dict:
    text = (ENGINE / "abi.js").read_text(encoding="utf-8")
    found = re.findall(r"^export const (\w+) = (?:Object\.freeze\((.*)\)|(-?\d+));$", text, re.M)
    return {name: json.loads(frozen or number) for name, frozen, number in found}


# --- the committed module (ADR-0017 Decision 3) ---------------------------------------------------------------------------

def test_the_module_is_its_manifests_and_its_folder_names_its_sha256():
    folder, data, manifest = _module()
    sha = hashlib.sha256(data).hexdigest()
    assert manifest["sha256"] == sha and manifest["bytes"] == len(data)
    assert folder.name == f"dsa-engine@{sha[:8]}"
    assert server._VENDOR.fullmatch(folder.relative_to(server.STATIC_DIR).as_posix() + "/engine.wasm")


def test_the_module_has_no_imports_a_small_memory_and_section_30_4s_exports():
    _, data, _ = _module()
    sections = _sections(data)
    assert _leb(sections.get(2, b"\0"), 0)[0] == 0                                # no import section, or an empty one
    count, i = _leb(sections[5], 0)
    flags, i = _leb(sections[5], i)
    initial, _ = _leb(sections[5], i)
    assert count == 1 and flags in (0, 1) and initial < 17                     # 17 pages: the stack flag was dropped
    assert _exports(sections[7]) == EXPORTS


def test_the_module_fits_its_budget():
    assert len(_module()[1]) <= 64 * 1024                                       # section 30.3's 6.6


def test_the_manifest_records_the_pinned_toolchain_and_the_recipe():
    recipe = _recipe()
    _, _, manifest = _module()
    assert (manifest["rustc"], manifest["cargo"]) == (recipe.RUSTC, recipe.CARGO)
    assert manifest["flags"]["cargo"] == list(recipe.CARGO_ARGS)
    assert manifest["flags"]["rustflags"][:2] == ["-C", "link-arg=-zstack-size=65536"]   # the 64 KiB stack
    assert recipe.rustflags() == manifest["flags"]["rustflags"]


def test_source_sha256_is_the_digest_of_the_crates_files_now():
    """A change to the crate without a rebuild fails here."""
    listed, digest = _recipe().sources()
    _, _, manifest = _module()
    assert manifest["sources"] == listed
    assert manifest["source_sha256"] == digest
    assert {"studio-engine/Cargo.toml", "studio-engine/Cargo.lock", "studio-engine/.cargo/config.toml",
            "studio-engine/src/lib.rs"} <= {path for path, _ in listed}


def test_wasm_js_names_the_module():
    folder, data, manifest = _module()
    text = (ENGINE / "wasm.js").read_text(encoding="utf-8")
    found = re.fullmatch(r'(?:// [^\n]*\n)+export const WASM = Object\.freeze\(\{ url: "([^"]+)", sha256: "([0-9a-f]{64})", '
                         r'bytes: (\d+) \}\);\n', text)
    assert found is not None, text
    assert found.groups() == (f"../vendor/{folder.name}/engine.wasm", manifest["sha256"], str(len(data)))


def test_engine_crate_has_no_dependencies():
    lock = tomllib.loads((CRATE / "Cargo.lock").read_text(encoding="utf-8"))
    assert [(p["name"], "source" in p, "dependencies" in p) for p in lock["package"]] == [("studio-engine", False, False)]
    manifest = tomllib.loads((CRATE / "Cargo.toml").read_text(encoding="utf-8"))
    assert not {"dependencies", "dev-dependencies", "build-dependencies", "patch", "replace", "workspace"} & set(manifest)
    assert not any("dependencies" in table for table in manifest.get("target", {}).values())
    assert "build" not in manifest["package"] and manifest["lib"]["crate-type"] == ["cdylib", "rlib"]
    assert not (CRATE / "build.rs").exists()
    assert not (CRATE / "rust-toolchain.toml").exists() and not (CRATE / "rust-toolchain").exists()


def test_the_crates_cargo_config_holds_the_wasm_flags_and_nothing_else():
    """A `[build] rustc-wrapper`, a `runner`, a `linker` or an `[env]` table in the crate's own config runs code or changes
    the build as a build.rs would (ADR-0017 Decision 3), and the cargo test under DSA_REQUIRE_CARGO=1 would run it."""
    config = tomllib.loads((CRATE / ".cargo" / "config.toml").read_text(encoding="utf-8"))
    assert list(config) == ["target"] and list(config["target"]) == ["wasm32-unknown-unknown"]
    assert list(config["target"]["wasm32-unknown-unknown"]) == ["rustflags"]
    # the 64 KiB stack, and the remap that writes the panic locations' file name with "/" on every host
    assert config["target"]["wasm32-unknown-unknown"]["rustflags"] == ["-C", "link-arg=-zstack-size=65536",
                                                                       "--remap-path-prefix", "src\\=src/"]
    assert sorted(p.name for p in (CRATE / ".cargo").iterdir()) == ["config.toml"]          # no legacy `config` beside it


def test_no_cargo_config_sits_between_the_crate_and_the_repository_root():
    """cargo merges `.cargo/config.toml` (and the legacy `.cargo/config`) of every parent folder of the folder it runs in, so a
    `runner` or `rustc-wrapper` in the repository root's `.cargo/` would run inside the cargo test of DSA_REQUIRE_CARGO=1."""
    between = [CRATE.parent, *[p for p in CRATE.parent.parents if ROOT in (p, *p.parents)]]
    assert between[0] == ROOT, between
    assert [str(p / ".cargo") for p in between if (p / ".cargo").exists()] == []


def test_no_secret_in_the_module_or_its_manifest():
    """A data segment keeps strings uncompressed and /static/ is served without sign-in (section 30.6)."""
    folder, data, _ = _module()
    for name, blob in (("engine.wasm", data), ("MANIFEST.json", (folder / "MANIFEST.json").read_bytes())):
        found = SECRETS.search(blob)
        assert found is None, (name, found.group(0)[:12])
    # the panic locations keep a crate-relative file name: with a host separator the rebuild would be host-dependent
    assert re.search(rb"src/\w+\.rs", data) and not re.search(rb"\\\w+\.rs", data)


def test_the_engines_files_hold_no_cr_byte():
    for path in [*ENGINE.glob("*.js"), *sorted((STUDIO / "vendor").glob("dsa-engine@*/MANIFEST.json"))]:
        assert b"\r" not in path.read_bytes(), path


# --- the enum orders in abi.js (S3's acceptance) ---------------------------------------------------------------------------

def test_every_enum_the_records_carry_has_its_index_in_abi_js():
    abi = _abi()
    literal = {"AGENT": AgentId, "PRESENCE_STATE": PresenceState, "STATION": StationId,
               "TRANSIENT_KIND": Transient.model_fields["kind"].annotation, "FLAG_KIND": Flag.model_fields["kind"].annotation,
               "STATION_STATE": StationState.model_fields["state"].annotation}
    for name, alias in literal.items():
        assert abi[name] == list(get_args(alias)), name
    assert set(abi["ARTIFACT_FAMILY"]) == set(get_args(ArtifactKind))           # a new kind with no capsule family fails
    assert all(0 <= family < len(abi["CAPSULE_FAMILY"]) for family in abi["ARTIFACT_FAMILY"].values())
    assert abi["CAPSULE_FAMILY"] == ["tray", "vial", "plate", "core", "booklet", "folio", "crate"]
    assert abi["KERNEL_STATE"] == ["idle", "queued", "oom", "timeout"]
    assert abi["BOARD_STATE"] == ["pending", "running", "done", "failed", "skipped"]
    assert abi["OP"] == {"reset": 0, "presence": 1, "station": 2, "kernel": 3, "board_step": 4, "transient": 5, "run": 6,
                         "run_removed": 7}
    assert abi["NEVER"] == -2**31 and abi["RECORD"] == 8


# --- the encoder and the golden (node) ---------------------------------------------------------------------------------------

def _node(script: str, tmp_path: Path) -> str:
    probe = tmp_path / "probe.mjs"
    probe.write_text(script, encoding="utf-8", newline="\n")
    done = subprocess.run(["node", str(probe), ENGINE.as_uri() + "/"], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout


@NODE
def test_the_golden_records_equal_the_encoders_and_its_hashes_the_committed_modules():
    done = subprocess.run(["node", str(FRAMES), str(ROOT)], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    now = json.loads(done.stdout)
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert [s["name"] for s in now["scenarios"]] == [s["name"] for s in golden["scenarios"]]
    for ours, theirs in zip(now["scenarios"], golden["scenarios"], strict=True):
        assert [b["records"] for b in ours["batches"]] == [b["records"] for b in theirs["batches"]], ours["name"]
        assert [b["frames"] for b in ours["batches"]] == [b["frames"] for b in theirs["batches"]], ours["name"]
    assert now == golden
    names = sorted(p.name.removeprefix("studio_scenario_").removesuffix(".v1.json")
                   for p in GOLDEN.parent.glob("studio_scenario_*.v1.json"))
    assert [s["name"] for s in golden["scenarios"]] == names                    # every M7-8 scenario is a fixture


ENCODER_PROBE = """\
const S = process.argv[2];
const { Encoder, timeMs } = await import(S + "encode.js");
const abi = await import(S + "abi.js");
const out = {};
const agent = (name, state, since, extra = {}) => ({ agent: name, state, since, activities: [], flags: [], desk: [], ...extra });
const idle = (name) => agent(name, "idle", "1970-01-01T00:00:00Z");
const tr = { id: "ev9:0", kind: "handoff", run_id: "run_x", source: "data_engineer", target: "analyst",
             artifact_kinds: ["table.parquet", "figure.png"], label: "Table", at: "2026-11-18T09:00:01.250Z", duration_ms: 1600 };
const enc = new Encoder();
const records = [...enc.timeline({ run_id: "run_x", start: "2026-11-18T09:00:00Z", end: "2026-11-18T09:01:00Z", keyframes: [] })];
for (const at of ["2026-11-18T09:00:01.500Z", "2026-11-18T09:00:02Z"]) {
  records.push(...enc.keyframe({ at, seq: 1, agents: [], stations: [], transients: [tr] }));
}
const rows = [];
for (let i = 0; i < records.length; i += abi.RECORD) rows.push(records.slice(i, i + abi.RECORD));
out.repeat = rows.filter((r) => r[0] === abi.OP.transient);
// a reset clears the set: the same transient after a new snapshot is sent again
const snap = { at: "2026-11-18T09:00:02Z", agents: abi.AGENT.map(idle), stations: [], transients: [tr], runs: [], banners: [] };
const again = Array.from(enc.snapshot(snap));
out.again = again.filter((_, i) => i % abi.RECORD === 0 && again[i] === abi.OP.transient).length;
// NEVER, and a since inside the window
const live = new Encoder();
const first = Array.from(live.snapshot({ ...snap, transients: [],
  agents: abi.AGENT.map((n) => n === "critic" ? agent(n, "working", "2026-11-18T09:00:01Z",
    { activities: [{ tool: "noetrix.search", targets: ["analyst"], state: "working" }] }) : idle(n)) }));
out.presence = [];
for (let i = 0; i < first.length; i += abi.RECORD) {
  if (first[i] === abi.OP.presence) out.presence.push(first.slice(i, i + abi.RECORD));
}
// 17 kernels: the station counts 17, 16 kernel records go
const kernels = Array.from({ length: 17 }, (_, i) => ({ id: "k" + i, state: "idle" }));
const ks = Array.from(live.delta({ cursor: "c", at: "2026-11-18T09:00:03Z", kind: "station",
  station: { station: "kernels", state: "busy", label: "Kernels 17", detail: { kernels } } }));
out.kernels = [ks.filter((_, i) => i % abi.RECORD === 0 && ks[i] === abi.OP.kernel).length, ks[4]];
// an unknown enum value throws, before anything is emitted
out.errors = [];
for (const bad of [{ ...idle("critic"), state: "napping" }, { ...idle("critic"), agent: "intern" }]) {
  try { live.delta({ cursor: "c", at: "2026-11-18T09:00:04Z", kind: "presence", presence: bad }); out.errors.push("none"); }
  catch (e) { out.errors.push(e.name); }
}
const teleport = { ...tr, id: "x:1", kind: "teleport" };
try { live.delta({ cursor: "c", at: "2026-11-18T09:00:04Z", kind: "transient", transient: teleport }); }
catch (e) { out.errors.push(e.name); }
// a delta 25 days on would leave i32: a reset at the new epoch, the latest presences and station again, then the delta
const later = Array.from(live.delta({ cursor: "c", at: "2026-12-13T09:00:00Z", kind: "presence", presence: idle("critic") }));
const heads = [];
for (let i = 0; i < later.length; i += abi.RECORD) heads.push([later[i], later[i + 1]]);
out.rebase = [heads[0], heads.filter(([op]) => op === abi.OP.presence).length, heads.at(-1),
              live.epoch - timeMs("2026-12-13T09:00:00Z"), heads.filter(([op]) => op === abi.OP.kernel).length];
process.stdout.write(JSON.stringify(out));
"""


@NODE
def test_the_encoder_sends_each_transient_once_per_epoch_clamps_never_re_bases_and_refuses_unknown_values(tmp_path):
    out = json.loads(_node(ENCODER_PROBE, tmp_path))
    # two keyframes repeating one transient give one record: at 1250 ms after the timeline's start, two families
    assert out["repeat"] == [[5, 1250, 0, 3, 4, 1600, 0x31, 0]]
    assert out["again"] == 1
    never = -2**31
    assert out["presence"][:6] == [[1, 0, i, 10, never, 0, -1, -1] for i in range(6)]
    assert out["presence"][6] == [1, 0, 6, 5, -1000, 0, 2, 4]                  # noetrix.* places it at the vault
    assert out["kernels"] == [16, 17]
    assert out["errors"] == ["TypeError", "TypeError", "TypeError"]
    assert out["rebase"] == [[0, 0], 7 + 1, [1, 0], 0, 16]


# Every free-text field of every M7-8 checkpoint rewritten (titles, notes, labels, ids under an injective map, aliases, run
# tags, models, reasons, egress hosts), and a 5,000-character note with markup wherever a fixture has None: the records of
# each checkpoint, as a snapshot then as keyframes of what changed, before and after.
TEXT_PROBE = """\
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
const { Encoder } = await import(process.argv[2] + "encode.js");
const GOLDEN_DIR = __GOLDEN_DIR__;
const TEXT = new Set(["title", "note", "label", "id", "run_id", "alias", "step_id", "model", "reason", "gate_id", "run_tag",
  "egress_host", "cursor", "tag", "status"]);
const LONG = "<img src=x onerror=1> \\u202e" + "x".repeat(5000);
function rewrite(v, key = null) {
  if (Array.isArray(v)) return v.map((x) => rewrite(x));
  if (v && typeof v === "object") {
    const out = {};
    for (const [k, x] of Object.entries(v)) out[k] = rewrite(x, k);
    if ("note" in out && out.note === null && "title" in out) out.note = LONG;
    if ("desk" in out && typeof out.desk === "string") out.desk = "d:" + out.desk + LONG;
    return out;
  }
  return typeof v === "string" && TEXT.has(key) ? "T:" + v + LONG : v;
}
const changed = (before, after, key) => {
  const was = new Map(before.map((x) => [x[key], JSON.stringify(x)]));
  return after.filter((x) => was.get(x[key]) !== JSON.stringify(x));
};
function batches(checkpoints) {
  const enc = new Encoder();
  let before = null;
  return checkpoints.map(({ snapshot }) => {
    const r = before === null ? enc.snapshot(snapshot) : enc.keyframe({ at: snapshot.at, seq: 0,
      agents: changed(before.agents, snapshot.agents, "agent"), stations: changed(before.stations, snapshot.stations, "station"),
      transients: snapshot.transients });
    before = snapshot;
    return Array.from(r);
  });
}
const out = [];
for (const f of readdirSync(GOLDEN_DIR).filter((n) => /^studio_scenario_.+[.]v1[.]json$/.test(n)).sort()) {
  const { checkpoints } = JSON.parse(readFileSync(join(GOLDEN_DIR, f), "utf8"));
  const notes = JSON.stringify(rewrite(checkpoints)).split(LONG).length - 1;
  const same = JSON.stringify(batches(checkpoints)) === JSON.stringify(batches(rewrite(checkpoints)));
  out.push([f, checkpoints.length, notes, same]);
}
process.stdout.write(JSON.stringify(out));
"""


@NODE
def test_no_text_field_changes_a_record(tmp_path):
    """Sections 30.1 and 30.4 (ADR-0017's privacy note): no text enters the module, so no title, note, id or alias changes a
    record. The fixtures' notes are all None, so a note is put wherever one is None."""
    rows = json.loads(_node(TEXT_PROBE.replace("__GOLDEN_DIR__", json.dumps(str(GOLDEN.parent))), tmp_path))
    assert len(rows) == 8 and all(n > 0 and texts > 0 for _, n, texts, _ in rows), rows
    assert [f for f, _, _, same in rows if not same] == []


NUMBER_PROBE = """\
const S = process.argv[2];
const { Encoder } = await import(S + "encode.js");
const abi = await import(S + "abi.js");
const idle = (agent) => ({ agent, state: "idle", since: "1970-01-01T00:00:00Z", activities: [], flags: [], desk: [] });
const station = (id, detail) => ({ station: id, state: "idle", label: id, detail });
const snap = (stations) => ({ at: "2026-11-18T09:00:00Z", agents: abi.AGENT.map(idle), stations, transients: [], runs: [],
  banners: [] });
const rows = (records) => {
  const out = [];
  for (let i = 0; i < records.length; i += abi.RECORD) {
    if (records[i] === abi.OP.station) out.push(Array.from(records.slice(i + 2, i + 8)));
  }
  return out;
};
const out = {};
out.saturated = rows(new Encoder().snapshot(snap([station("clock", { p50_s: 3e9, p80_s: 1e12, owner_wait: true }),
  station("ledger", { used: 1e12, cap: 12.5 }), station("vault", { evidence: 7 })])));
out.errors = [];
for (const detail of [{ p50_s: "7200", p80_s: null }, { p50_s: -5, p80_s: null }, { p50_s: Infinity, p80_s: null }]) {
  try { new Encoder().snapshot(snap([station("clock", detail)])); out.errors.push("none"); }
  catch (e) { out.errors.push(e.name); }
}
process.stdout.write(JSON.stringify(out));
"""


@NODE
def test_a_served_number_beyond_i32_saturates_and_a_bad_one_throws(tmp_path):
    """The projector admits seconds and dollars up to 1e12 (projector.py:109, :257): a count, seconds or cents above i32
    saturate at 2^31 - 1 rather than refuse the whole snapshot; a value that is no number, or a negative one, still throws."""
    out = json.loads(_node(NUMBER_PROBE, tmp_path))
    top = 2**31 - 1
    clock, ledger, vault = (_abi()["STATION"].index(s) for s in ("clock", "ledger", "vault"))
    assert out["saturated"] == [[clock, 0, top, top, 1, -1], [ledger, 0, top, 1250, 0, -1], [vault, 0, 7, -1, -1, -1]]
    assert out["errors"] == ["TypeError", "RangeError", "TypeError"]


# --- the loader, engine.js (section 30.2; section 30.4's files; ADR-0017's security notes) ---------------------------------

# Under node, with fetch answered from the committed module (or an altered copy) and the module's instantiate wrapped so
# each call is seen: what loadEngine() resolved in each case, and what the wrapped engine did with the golden's records.
LOADER_PROBE = """\
import { readFileSync } from "node:fs";
const S = process.argv[2];
const { WASM } = await import(S + "wasm.js");
const abi = await import(S + "abi.js");
const { loadEngine, UNAVAILABLE, ERROR } = await import(S + "engine.js");
const golden = JSON.parse(readFileSync(new URL(GOLDEN), "utf8"));
const good = new Uint8Array(readFileSync(new URL(WASM.url, S + "wasm.js")));
const wasm = globalThis.WebAssembly;
const real = wasm.instantiate;
let calls = [];
let refuse = false;
let instance = null;
wasm.instantiate = async function (bytes, imports) {
  calls.push([bytes.byteLength, bytes instanceof ArrayBuffer, Object.getPrototypeOf(imports) === Object.prototype,
              Object.keys(imports).length]);
  if (refuse) throw new wasm.CompileError("Refused to compile or instantiate the module (a test's refusal)");
  const made = await real.call(wasm, bytes, imports);
  instance = made.instance;
  return made;
};
let body = good;
let status = 200;
let fetched = [];
globalThis.fetch = async (url) => {
  fetched.push(String(url));
  if (body instanceof Error) throw body;
  const copy = new Uint8Array(body);
  return { ok: status === 200, status, arrayBuffer: async () => copy.buffer };
};
function fnv1a64(data) {
  let hi = 0xcbf29ce4;
  let lo = 0x84222325;
  for (const b of data) {
    lo = (lo ^ b) >>> 0;
    const a = lo * 0x1b3;
    hi = (hi * 0x1b3 + Math.floor(a / 4294967296) + ((lo << 8) >>> 0)) >>> 0;
    lo = a >>> 0;
  }
  return hi.toString(16).padStart(8, "0") + lo.toString(16).padStart(8, "0");
}
const out = { codes: [UNAVAILABLE, ERROR] };
async function attempt(name, setup = () => {}, teardown = () => {}) {
  calls = [];
  fetched = [];
  setup();
  let made;
  try { made = await loadEngine(); } finally { teardown(); }
  out[name] = { engine: made.engine !== null, degraded: made.degraded && made.degraded.code, calls: calls.slice(),
                fetched: fetched.slice() };
  return made;
}
const batch = golden.scenarios[0].batches[0];
function frames(engine) {
  engine.init();
  const applied = engine.ingest(Int32Array.from(batch.records.flat()));
  return [applied, batch.frames.map(({ case: i, t_ms }) => {
    const c = golden.cases[i];
    engine.view(...c.view);
    engine.stop(...c.stop);
    engine.orbit(c.orbit);
    engine.motion(...c.motion);
    engine.step(t_ms);
    const f = engine.out();
    return fnv1a64(new Uint8Array(f.buffer, f.byteOffset, f.byteLength));
  })];
}
const { engine } = await attempt("ok");
out.golden = batch.frames.map((f) => f.fnv1a64);
out.frames = frames(engine);
out.lengths = [engine.out().length, abi.OUT.len, engine.events() instanceof Int32Array];
engine.init();
out.chunked = [engine.ingest(new Int32Array(abi.RECORD * (2 * abi.IN_CAP + 3))), engine.degraded];
instance.exports.memory.grow(1);                                   // the old buffer is detached: the views are re-made
out.grown = [frames(engine), engine.degraded];
out.bad = [engine.ingest(Int32Array.from([99, 0, 0, 0, 0, 0, 0, 0])), engine.degraded];
out.after = [engine.step(1000), engine.out().length, engine.events().length, engine.ingest(new Int32Array(abi.RECORD))];
const second = (await loadEngine()).engine;
out.partial = [second.ingest(new Int32Array(5)), second.degraded && second.degraded.code, second.step(0)];
await attempt("altered", () => { body = good.slice(); body[100] ^= 1; }, () => { body = good; });
await attempt("longer", () => { body = new Uint8Array([...good, 0]); }, () => { body = good; });
await attempt("missing", () => { status = 404; }, () => { status = 200; });
await attempt("offline", () => { body = new TypeError("Failed to fetch"); }, () => { body = good; });
const crypto = Object.getOwnPropertyDescriptor(globalThis, "crypto");
await attempt("insecure", () => Object.defineProperty(globalThis, "crypto", { value: {}, configurable: true }),
              () => Object.defineProperty(globalThis, "crypto", crypto));
await attempt("refused", () => { refuse = true; }, () => { refuse = false; });
await attempt("absent", () => { delete globalThis.WebAssembly; }, () => { globalThis.WebAssembly = wasm; });
process.stdout.write(JSON.stringify(out));
"""


@NODE
def test_the_loader_checks_the_bytes_before_it_instantiates_and_never_throws(tmp_path):
    out = json.loads(_node(LOADER_PROBE.replace("GOLDEN", json.dumps(GOLDEN.as_uri())), tmp_path))
    folder, data, _ = _module()
    assert out["codes"] == ["studio_engine_unavailable", "studio_engine_error"]
    ok = out["ok"]
    assert (ok["engine"], ok["degraded"]) == (True, None)
    assert ok["calls"] == [[len(data), True, True, 0]]                          # instantiate(bytes, {}), once
    assert len(ok["fetched"]) == 1 and ok["fetched"][0].endswith(f"/studio/vendor/{folder.name}/engine.wasm")
    # the wrapped exports give the golden's frames; the input buffer is filled a capacity at a time
    assert out["frames"] == [True, out["golden"]]
    assert out["lengths"] == [_abi()["OUT"]["len"], _abi()["OUT"]["len"], True]
    assert out["chunked"] == [True, None]
    assert out["grown"] == [[True, out["golden"]], None]                       # after a growth, views over the new buffer
    # an ingest error code is the named degradation, never a throw; from then on every call is a no-op
    applied, degraded = out["bad"]
    assert applied is False and degraded["code"] == "studio_engine_error" and "-1" in degraded["message"]
    assert out["after"] == [0, 0, 0, False]
    assert out["partial"] == [False, "studio_engine_error", 0]                 # not whole records: nothing is sent
    # a byte altered, a byte more, a 404, a failed fetch: studio_engine_error, and nothing is instantiated
    for name in ("altered", "longer", "missing", "offline"):
        assert (out[name]["engine"], out[name]["degraded"], out[name]["calls"]) == (False, "studio_engine_error", []), name
    # no crypto.subtle (not a secure context): unavailable, and neither fetched nor instantiated
    assert (out["insecure"]["degraded"], out["insecure"]["calls"], out["insecure"]["fetched"]) == (
        "studio_engine_unavailable", [], [])
    # the page refuses to compile the verified bytes (the CSP without the keyword), or has no module support at all
    assert (out["refused"]["engine"], out["refused"]["degraded"], len(out["refused"]["calls"])) == (
        False, "studio_engine_unavailable", 1)
    assert (out["absent"]["engine"], out["absent"]["degraded"]) == (False, "studio_engine_unavailable")


def _static_files() -> list[Path]:
    return sorted(p for p in server.STATIC_DIR.rglob("*") if p.is_file())


def test_only_engine_js_names_webassembly_and_only_to_instantiate_the_checked_bytes():
    """Section 30.2: every static file but engine.js is free of the word; engine.js holds it once, in the one call."""
    named = [p.relative_to(server.STATIC_DIR).as_posix() for p in _static_files() if b"WebAssembly" in p.read_bytes()]
    assert named == ["studio/engine/engine.js"]
    text = (ENGINE / "engine.js").read_text(encoding="utf-8")
    assert re.findall(r"WebAssembly(?:\.instantiate\(bytes, \{\}\))?", text) == ["WebAssembly.instantiate(bytes, {})"]
    # it instantiates only after the length and the digest held, and from wasm.js's url
    order = [text.index(s) for s in ("new URL(WASM.url, import.meta.url)", "bytes.byteLength !== WASM.bytes",
                                     'digest("SHA-256", bytes)', "!== WASM.sha256", "WebAssembly.instantiate")]
    assert order == sorted(order)


def test_no_static_file_holds_the_quoted_unsafe_eval_or_unsafe_inline():
    """Section 30.2: searched with their quotes; the bare word is inside 'wasm-unsafe-eval', which a comment may name."""
    found = [(p.name, t) for p in _static_files() for t in (b"'unsafe-eval'", b"'unsafe-inline'") if t in p.read_bytes()]
    assert found == []
