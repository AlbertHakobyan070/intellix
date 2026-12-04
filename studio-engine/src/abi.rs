//! The engine's ABI, `abi.v1` (docs/contracts/M7.md section 30.4): op codes, error codes, enum orders, arenas, the
//! output layout and the palette. `tests/generated.rs` renders `static/studio/engine/abi.js` from these constants and fails
//! when the committed copy differs (E6). The names are used only by that test: no text enters the module.

pub const ABI_VERSION: u32 = 1;
pub const RECORD: usize = 8; //                       [op, at_ms, a, b, c, d, e, f], i32 little-endian
pub const IN_CAP: usize = 512; //                     records per eng_ingest; the caller splits a longer batch
pub const NEVER: i32 = i32::MIN; //                   a since before the epoch by more than 2^31 - 1 ms: settled
pub const TARGET_STATION: i32 = 16; //                a target or source code: an agent index, or 16 + a station index

pub const OP_RESET: i32 = 0;
pub const OP_PRESENCE: i32 = 1;
pub const OP_STATION: i32 = 2;
pub const OP_KERNEL: i32 = 3;
pub const OP_BOARD_STEP: i32 = 4;
pub const OP_TRANSIENT: i32 = 5;
pub const OP_RUN: i32 = 6;
pub const OP_RUN_REMOVED: i32 = 7;
pub const OP_NAMES: [&str; 8] = ["reset", "presence", "station", "kernel", "board_step", "transient", "run", "run_removed"];

pub const ERR_UNKNOWN_OP: i32 = -1;
pub const ERR_RANGE: i32 = -2;
pub const ERR_RESERVED: i32 = -3; //                  never returned: no arena refuses a record
pub const ERR_PRESENCE_ORDER: i32 = -4;
pub const ERR_CAPACITY: i32 = -5;
pub const ERR_NAMES: [(&str, i32); 5] = [("unknown_op", -1), ("out_of_range", -2), ("reserved", -3), ("presence_order", -4),
    ("over_capacity", -5)];

// --- arenas (section 30.4's Arenas) ---------------------------------------------------------------------------------------
pub const AGENTS: usize = 7;
pub const STATIONS: usize = 9;
pub const RUN_SLOTS: usize = 3;
pub const BOARD_STEPS: usize = 64;
pub const KERNEL_SLOTS: usize = 16;
pub const TRANSIENT_CAP: usize = 32;
pub const NAV_CAP: usize = 64;
pub const LEVELS: usize = 6;
pub const EV_SIZE: usize = 4;
pub const EV_CAP: usize = 64;
pub const EV_FLOOR_MOVE: i32 = 1; //                  [1, agent, from_level, to_level]

// --- enum orders: AgentId (plan/ir.py:114), PresenceState (studio/models.py:30), StationId (:32), station state (:91),
// the kernel state (projector.py:759-762), the board state (:947-948 over :141), Transient.kind (:79), Flag.kind (:55) ----
pub const AGENT_NAMES: [&str; AGENTS] = ["intake", "planner", "researcher", "data_engineer", "analyst", "reporter", "critic"];
pub const STATE_NAMES: [&str; 11] = ["waiting_owner", "blocked", "paused", "handing_off", "reviewing", "working", "thinking",
    "queued", "waiting", "done", "idle"];
pub const STATION_NAMES: [&str; STATIONS] = ["door", "dag_board", "vault", "window", "kernels", "ledger", "clock", "outbox",
    "owner"];
pub const STATION_STATE_NAMES: [&str; 5] = ["idle", "busy", "attention", "degraded", "down"];
pub const KERNEL_STATE_NAMES: [&str; 4] = ["idle", "queued", "oom", "timeout"];
pub const BOARD_STATE_NAMES: [&str; 5] = ["pending", "running", "done", "failed", "skipped"];
pub const TRANSIENT_KIND_NAMES: [&str; 6] = ["handoff", "verdict", "delivery", "gate_decided", "envelope", "check_flag"];
pub const FLAG_KIND_NAMES: [&str; 6] = ["degraded", "retrying", "provider_degraded", "check_failed", "check_warned",
    "injection_suspect"];
pub const LEVEL_NAMES: [&str; LEVELS] = ["lobby", "drafting", "stacks", "bench", "press", "review"];
pub const TIER_NAMES: [&str; 4] = ["high", "medium", "low", "2d"];
pub const STOP_NAMES: [&str; 3] = ["building", "floor", "agent"];
// docs/CONSOLE_DESIGN.md section 4.6: the capsule families, and each ArtifactKind's (plan/ir.py:122-126)
pub const CAPSULE_FAMILY_NAMES: [&str; 7] = ["tray", "vial", "plate", "core", "booklet", "folio", "crate"];
pub const ARTIFACT_FAMILY: [(&str, u8); 18] = [
    ("dataset.tabular", 0), ("table.parquet", 0), ("result.json", 1), ("spec.json", 1), ("profile.json", 1),
    ("method_choice.json", 1), ("evidence.json", 1), ("engines_snapshot.json", 1), ("ddl.sql", 1), ("figure.png", 2),
    ("model.sklearn", 3), ("model.sklearn_pipeline", 3), ("notebook.ipynb", 4), ("report.md", 5), ("report.html", 5),
    ("report.pdf", 5), ("file.blob", 6), ("table_preview.json", 1)];

pub const S_WAITING_OWNER: u8 = 0;
pub const S_BLOCKED: u8 = 1;
pub const S_PAUSED: u8 = 2;
pub const S_HANDING_OFF: u8 = 3;
pub const S_REVIEWING: u8 = 4;
pub const S_WORKING: u8 = 5;
pub const S_THINKING: u8 = 6;
pub const S_QUEUED: u8 = 7;
pub const S_WAITING: u8 = 8;
pub const S_DONE: u8 = 9;
pub const S_IDLE: u8 = 10;

pub const ST_DOOR: u8 = 0;
pub const ST_DAG_BOARD: u8 = 1;
pub const ST_VAULT: u8 = 2;
pub const ST_WINDOW: u8 = 3;
pub const ST_KERNELS: u8 = 4;
pub const ST_LEDGER: u8 = 5;
pub const ST_CLOCK: u8 = 6;
pub const ST_OUTBOX: u8 = 7;
pub const ST_OWNER: u8 = 8;

pub const K_IDLE: u8 = 0;
pub const K_QUEUED: u8 = 1;
pub const K_OOM: u8 = 2;
pub const K_TIMEOUT: u8 = 3;

pub const B_PENDING: u8 = 0;
pub const B_RUNNING: u8 = 1;
pub const B_DONE: u8 = 2;
pub const B_FAILED: u8 = 3;

pub const TK_HANDOFF: u8 = 0;
pub const TK_VERDICT: u8 = 1;
pub const TK_DELIVERY: u8 = 2;
pub const TK_GATE_DECIDED: u8 = 3;
pub const TK_ENVELOPE: u8 = 4;
pub const TK_CHECK_FLAG: u8 = 5;

pub const FLAG_DEGRADED: i32 = 1; //                  bit 0 of the presence record's flag bits
pub const FAMILY_FOLIO: usize = 5;
pub const FAMILY_CRATE: usize = 6;

// --- eng_step's dirty bits ----------------------------------------------------------------------------------------------
pub const DIRTY_MATRICES: u32 = 0; //                 matrices, counts and palette slots
pub const DIRTY_ANCHORS: u32 = 1;
pub const DIRTY_CAMERA: u32 = 2;
pub const DIRTY_LIGHTS: u32 = 3; //                   level lights and the per-level counts
pub const DIRTY_EVENTS: u32 = 4;
pub const DIRTY_LOOPING: u32 = 30; //                 only looping motion runs: 30 fps are enough
pub const DIRTY_ANIMATING: u32 = 31; //               something animates: another frame is needed

// --- the output (section 30.4's Output): instance families, 16 floats per instance (three's column-major Matrix4) --------
pub const FAMILY_NAMES: [&str; 25] = ["bodies", "heads", "visors", "arms", "prop_headset", "prop_stylus", "prop_glasses",
    "prop_hardhat", "prop_monitors", "prop_pages", "prop_magnifier", "badges", "capsule_tray", "capsule_vial", "capsule_plate",
    "capsule_core", "capsule_booklet", "capsule_folio", "capsule_crate", "markers", "slot_lamps", "kernel_columns",
    "pegboard_ticks", "dimension_ticks", "spine_segments"];
pub const FAMILIES: usize = 25;
pub const CAPSULE_CAP: usize = 3 * TRANSIENT_CAP; //  up to three capsules per transient
pub const FAMILY_CAP: [usize; FAMILIES] = [AGENTS, AGENTS, AGENTS, 2 * AGENTS, 1, 1, 1, 1, 1, 1, 1, AGENTS, CAPSULE_CAP,
    CAPSULE_CAP, CAPSULE_CAP, CAPSULE_CAP, CAPSULE_CAP, CAPSULE_CAP, CAPSULE_CAP, TRANSIENT_CAP, 3, KERNEL_SLOTS + 1,
    RUN_SLOTS * BOARD_STEPS, RUN_SLOTS * BOARD_STEPS, 2 * LEVELS];
pub const F_BODIES: usize = 0;
pub const F_HEADS: usize = 1;
pub const F_VISORS: usize = 2;
pub const F_ARMS: usize = 3;
pub const F_PROPS: usize = 4; //                      seven, one per agent in catalogue order
pub const F_BADGES: usize = 11;
pub const F_CAPSULES: usize = 12; //                  seven, one per capsule family
pub const F_MARKERS: usize = 19;
pub const F_SLOT_LAMPS: usize = 20;
pub const F_KERNELS: usize = 21; //                   a column per kernel, then the egress lamp
pub const F_PEGBOARD: usize = 22;
pub const F_DIMENSION: usize = 23;
pub const F_SPINE: usize = 24; //                     six shaft segments, then six chute segments

const fn offsets(stride: usize, base: usize) -> [usize; FAMILIES] {
    let mut out = [0; FAMILIES];
    let mut i = 1;
    out[0] = base;
    while i < FAMILIES {
        out[i] = out[i - 1] + FAMILY_CAP[i - 1] * stride;
        i += 1;
    }
    out
}

const fn instances() -> usize {
    let mut n = 0;
    let mut i = 0;
    while i < FAMILIES {
        n += FAMILY_CAP[i];
        i += 1;
    }
    n
}

pub const INSTANCES: usize = instances();
pub const MAT_OFF: [usize; FAMILIES] = offsets(16, 0);
pub const OUT_COUNTS: usize = INSTANCES * 16; //      one count per family
pub const OUT_PALETTE: usize = OUT_COUNTS + FAMILIES; // one palette slot per instance
pub const PAL_OFF: [usize; FAMILIES] = offsets(1, OUT_PALETTE);
pub const OUT_ANCHORS: usize = OUT_PALETTE + INSTANCES; // [x_px, y_px, visible] from the stage's top-left in CSS px
pub const ANCHOR_AGENTS: usize = 0;
pub const ANCHOR_STATIONS: usize = 7;
pub const ANCHOR_LEVELS: usize = 16;
pub const ANCHOR_RUNS: usize = 22;
pub const ANCHOR_CALLOUTS: usize = 25;
pub const ANCHORS: usize = 32;
pub const OUT_CAMERA: usize = OUT_ANCHORS + 3 * ANCHORS; // view 16, projection 16
pub const OUT_LIGHTS: usize = OUT_CAMERA + 32; //    six level lights, 0..1
pub const OUT_LEVELS: usize = OUT_LIGHTS + LEVELS; // six [present, waiting, blocked], lobby first
pub const OUT_LEN: usize = OUT_LEVELS + 3 * LEVELS;

// --- the palette: CSS tokens the theme bridge resolves (docs/CONSOLE_DESIGN.md section 3.2) -------------------------------
pub const PALETTE: [&str; 20] = ["--c1", "--c2", "--c3", "--c4", "--c5", "--c6", "--c7", "--ink", "--ink-dim", "--ink-faint",
    "--accent", "--status-good", "--status-warning", "--status-serious", "--status-critical", "--poche", "--lamp", "--screen",
    "--line", "--panel-2"];
pub const P_C1: usize = 0; //                         an agent's identity colour is P_C1 + its index
pub const P_INK: usize = 7;
pub const P_INK_DIM: usize = 8;
pub const P_INK_FAINT: usize = 9;
pub const P_ACCENT: usize = 10;
pub const P_GOOD: usize = 11;
pub const P_WARNING: usize = 12;
pub const P_SERIOUS: usize = 13;
pub const P_CRITICAL: usize = 14;
pub const P_LAMP: usize = 16;
pub const P_SCREEN: usize = 17;
pub const P_LINE: usize = 18;
