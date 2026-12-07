//! The building, "Assay House" (docs/CONSOLE_DESIGN.md section 2 and 4.1), in scene units (1 u is an agent's height / 1.6):
//! six levels in catalogue order, each agent's home desk and each station's prop and use spot by section 2's table, the
//! lift and its hatches, the outbox chute, the You counter's three slots and its queue, each level's window spot at the
//! glass, the street, and the navigation nodes over them; then the decor anchors the renderer furnishes the building and
//! its site from. x runs left to right along the section, y up (a level's floor at index * LEVEL_H; every height here is
//! level * LEVEL_H + an offset), z from the back wall (0) to the glass front (DEPTH), which faces the camera.
//! `tests/generated.rs` renders layout.js from here.

use crate::abi::{AGENTS, LEVELS, STATIONS};

pub const LEVEL_H: f32 = 3.4; //                     a seated agent at a front desk is seen under the slab above
pub const FLOOR_X: f32 = 16.0; //                     a floor plate runs x 0..16
pub const DEPTH: f32 = 9.0; //                        the floor plate runs z 0..9
pub const AISLE_Z: f32 = 4.5;
pub const LIFT_X: f32 = 16.9; //                      the shaft, x 16.2..17.6
pub const LIFT_W: f32 = 1.4;
pub const HATCH_X: f32 = 15.5;
pub const CHUTE_X: f32 = 18.2; //                     the outbox chute, x 17.8..18.6
pub const CHUTE_W: f32 = 0.8;
pub const RISER_X: f32 = 19.0; //                     the ledger's gauge up the right face
pub const DIM_X: f32 = 20.0; //                       the first dimension string (run slot A); the next 0.6 u right
pub const DIM_STEP: f32 = 0.6;
pub const MARK_X: f32 = -0.8; //                      the elevation marks at each level's left
pub const ROOF_Y: f32 = 6.0 * LEVEL_H; //             the top of the back and left walls: REVIEW is an open roof deck
pub const PARAPET_Y: f32 = 5.0 * LEVEL_H + 1.1; //     the roof deck's balustrade rail
pub const STREET: [f32; 2] = [-2.5, 7.2]; //          outside the lobby door: where an envelope comes from

/// The level of each agent's home desk: catalogue order rises floor by floor (section 2).
pub const HOME_LEVEL: [u8; AGENTS] = [0, 1, 2, 3, 3, 4, 5];
/// [x, z] of each agent's home desk on its level: where it sits, facing +z over the desk top in front of it. The renderer
/// draws the desk 0.3 u further forward than this spot (gl.js DESK_AHEAD), so a bot's body clears the desk's front edge.
pub const DESK: [[f32; 2]; AGENTS] = [[4.5, 5.85], [9.0, 5.85], [7.5, 5.85], [3.5, 5.85], [12.0, 5.85], [7.0, 5.85], [9.5, 5.85]];
/// Each station's level: door, dag_board, vault, window, kernels, ledger (the riser, drawn up the right face), clock (the
/// roof deck's balustrade), outbox (the chute's hopper), owner (the You counter).
pub const STATION_LEVEL: [u8; STATIONS] = [0, 1, 2, 2, 3, 0, 5, 4, 0];
/// Each station's prop [x, z]: the freestanding pegboard and kernel rack face the glass; the engine draws the pegs, the
/// kernel columns and the counter's lamps from it.
pub const STATION_POS: [[f32; 2]; STATIONS] = [[1.0, 7.5], [3.0, 7.05], [2.5, 1.5], [12.5, 1.5], [7.5, 6.75], [RISER_X, DEPTH],
    [2.0, 7.8], [14.6, 6.6], [11.0, 7.65]];
/// Where each station's label sits: above its prop, the ledger's at the top of the riser.
pub const STATION_ANCHOR: [[f32; 3]; STATIONS] = [[1.0, 2.6, 7.5], [3.0, LEVEL_H + 2.5, 7.05], [2.5, 2.0 * LEVEL_H + 2.7, 1.5],
    [12.5, 2.0 * LEVEL_H + 2.7, 1.5], [7.5, 3.0 * LEVEL_H + 2.3, 6.75], [RISER_X, ROOF_Y + 0.4, DEPTH],
    [2.0, 5.0 * LEVEL_H + 1.9, 7.8], [14.6, 4.0 * LEVEL_H + 2.3, 6.6], [11.0, 2.4, 7.65]];
/// The You counter's three lamp slots (an agent stands behind the counter, facing out), then the queue behind them ("+n");
/// 1.25 u apart, so two bots (1.13 u wide, an arm raised) never touch; the queue's first beside the counter, the rest in a
/// row across the aisle, 1.3 u apart and 1.3 u off it, so a bot walking to the lift or the counter keeps WALK_CLEAR of them.
pub const COUNTER: [[f32; 2]; 3] = [[9.75, 6.6], [11.0, 6.6], [12.25, 6.6]];
pub const QUEUE: [[f32; 2]; 4] = [[13.5, 6.0], [13.5, 3.2], [12.2, 3.2], [10.9, 3.2]];
/// Each level's window spot at the glass, where an idle agent leans (section 4.5).
pub const WINDOW: [[f32; 2]; LEVELS] = [[7.2, 7.95], [13.8, 7.95], [4.6, 7.95], [15.35, 7.95], [2.4, 7.95], [13.6, 7.95]];
/// When several agents share one station or spot, each takes the next spot around it by agent index (section 4.5), as
/// [side, back] in the frame of the way the spot faces (STATION_FACE, else +z; side is +x when it faces +z, back is away
/// from what it faces): the later ones stand beside and behind the first, the seventh a second row back, never in a prop or
/// outside the glass. 1.5 u apart: a bot is 1.13 u wide and its arms swing out past that; the second takes the -x side,
/// away from the right wall at BENCH's window.
pub const SHARE: [[f32; 2]; AGENTS] = [[0.0, 0.0], [-1.5, 0.0], [1.5, 0.0], [0.0, 1.5], [-1.5, 1.5], [1.5, 1.5], [0.0, 3.0]];
/// A reviewer leans over the side slot of the desk under review: clear of the desk's end and of its seated owner.
pub const SIDE_SLOT: [f32; 2] = [-1.7, 0.0];
/// Where an agent working at or reviewing a station stands, and the way it faces there ([x, z], a unit vector), so it never
/// stands inside the station's prop (STATION_POS); the station's navigation node is built at its use spot. The spots of the
/// stations agents work at (the dag board, the vault, the window, the kernels) and their sharers' row stand 1.25 u or more
/// off the aisle (AISLE_Z) and 1.3 u from a side slot (SIDE_SLOT), so a bot walking by keeps WALK_CLEAR of them.
pub const STATION_USE: [[f32; 2]; STATIONS] = [[1.0, 7.5], [3.0, 5.85], [2.5, 3.2], [12.5, 3.2], [7.5, 5.75], [RISER_X, DEPTH],
    [2.0, 6.6], [14.6, 5.4], [11.0, 6.6]];
pub const STATION_FACE: [[f32; 2]; STATIONS] = [[0.0, 1.0], [0.0, 1.0], [0.0, -1.0], [0.0, -1.0], [0.0, 1.0], [0.0, 1.0],
    [0.0, 1.0], [0.0, 1.0], [0.0, 1.0]];

// --- decor anchors (docs/CONSOLE_DESIGN.md sections 4 and 5): the renderer's furniture and site; the engine never reads
// them, so the module's bytes do not depend on them. tests/generated.rs writes them into layout.js. ------------------------
/// Rugs as [level, x0, z0, x1, z1], one under each work zone (BENCH has a mat under each desk).
pub const RUGS: [[f32; 5]; 7] = [[0.0, 2.8, 3.9, 8.2, 8.1], [1.0, 6.6, 3.9, 11.4, 8.1], [2.0, 5.2, 3.9, 9.8, 8.1],
    [3.0, 2.3, 4.5, 4.7, 7.8], [3.0, 10.8, 4.5, 13.2, 7.8], [4.0, 4.6, 3.9, 9.4, 8.1], [5.0, 7.6, 3.0, 11.4, 7.5]];
/// Potted plants as [level, x, z, scale]: two per level near the glass corners, REVIEW's four planters at the deck corners.
pub const PLANTS: [[f32; 4]; 14] = [[0.0, 3.5, 8.25, 1.0], [0.0, 15.3, 8.1, 1.0], [1.0, 0.7, 8.1, 1.0], [1.0, 15.3, 1.2, 1.0],
    [2.0, 15.3, 8.1, 1.0], [2.0, 10.6, 8.1, 1.0], [3.0, 0.7, 8.1, 1.0], [3.0, 15.3, 1.2, 1.0], [4.0, 0.7, 8.1, 1.0],
    [4.0, 15.3, 8.1, 1.0], [5.0, 0.7, 1.05, 1.3], [5.0, 15.3, 1.05, 1.3], [5.0, 0.7, 7.95, 1.3], [5.0, 15.3, 7.95, 1.3]];
/// Lamps as [level, x, z]: a pendant under each level's ceiling; REVIEW is open to the sky, its two are deck lamps.
pub const PENDANTS: [[f32; 3]; 12] = [[0.0, 4.5, 5.85], [0.0, 11.0, 5.1], [1.0, 9.0, 5.85], [1.0, 3.0, 5.1], [2.0, 7.5, 5.85],
    [2.0, 2.5, 3.3], [3.0, 3.5, 5.85], [3.0, 12.0, 5.85], [4.0, 7.0, 5.85], [4.0, 3.0, 3.0], [5.0, 6.5, 7.2], [5.0, 11.8, 1.8]];
pub const DECOR_KINDS: [&str; 7] = ["bench_seat", "plan_chest", "bookcase", "lab_bench", "fume_hood", "page_press",
    "deck_bench"];
/// Furniture beyond the desks and the station props as (kind, level, x, z); its size is the renderer's recipe per kind.
pub const DECOR: [(u8, u8, f32, f32); 7] = [(0, 0, 7.6, 1.8), (1, 1, 13.6, 0.9), (2, 2, 7.5, 0.45), (3, 3, 8.0, 0.6),
    (4, 3, 13.5, 0.75), (5, 4, 3.0, 1.2), (6, 5, 5.0, 1.5)];
/// The site: trees as [x, z, scale], bollard lamps as [x, z], paths and the plaza as [x0, z0, x1, z1] (the entry path to the
/// lobby door, the side path, the walk out from the plaza's front).
pub const TREES: [[f32; 3]; 16] = [[-4.0, 2.25, 1.0], [-7.0, -1.5, 1.15], [-10.5, 2.7, 0.9], [-10.0, 12.75, 1.1],
    [-13.5, 10.5, 0.95], [25.0, 1.5, 1.0], [27.5, -3.0, 1.15], [25.5, 6.75, 0.9], [29.0, 4.5, 1.05], [28.0, 12.0, 1.0],
    [2.0, -6.75, 1.1], [7.0, -7.5, 0.95], [12.0, -6.75, 1.05], [17.0, -7.5, 1.0], [-3.0, 18.75, 1.0], [20.0, 18.75, 1.0]];
pub const BOLLARDS: [[f32; 2]; 10] = [[-3.0, 5.7], [-7.0, 5.7], [-11.0, 5.7], [-6.0, 16.35], [0.0, 16.35], [6.0, 16.35],
    [12.0, 16.35], [18.0, 16.35], [24.0, 16.35], [24.0, -4.5]];
pub const PATHS: [[f32; 4]; 3] = [[-12.0, 6.6, -0.6, 8.4], [22.0, -15.0, 23.2, 9.9], [7.4, 15.6, 8.6, 60.0]];
pub const PLAZA: [f32; 4] = [-8.0, 9.9, 26.0, 15.6];

// --- motion (docs/CONSOLE_DESIGN.md section 7) ----------------------------------------------------------------------------
pub const WALK: f32 = 1.2; //                         u/s
pub const LIFT_PER_LEVEL: f32 = 0.6; //               s
pub const PATH_MAX: f32 = 4.0; //                     s: a longer path, rides included, is time-scaled to this
/// The bots' clearance (docs/AGENT_STUDIO.md section 17.4): a bot is 1.13 u across (bots.js: the body's lathe radius 0.455
/// times its width scale 1.24) and 1.28 u tall, so two whose bodies overlap in height keep 1.2 u between their centres,
/// walking, riding or standing (the engine holds a walk at its origin until its way is clear). The tightest places stand
/// 1.25 u apart (COUNTER).
pub const WALK_CLEAR: f32 = 1.2;
pub const BOT_H: f32 = 1.28;
pub const BODY_R: f32 = 0.565;
/// Where a walk may not step aside off the aisle to let another pass (the engine's `aside`), as [level, side (-1 the back,
/// +1 the front), x0, x1]: the renderer's furniture within BODY_R of the spot (gl.js): BENCH's two lab cabinets, the
/// outbox's hopper. The engine keeps a front step aside off each desk's parked chair as well.
pub const ASIDE_KEEP_OUT: [[f32; 4]; 3] = [[3.0, -1.0, 3.6, 6.4], [3.0, -1.0, 8.8, 11.6], [4.0, 1.0, 13.5, 15.7]];
pub const BLEND_MS: f64 = 300.0;
pub const CAPSULE_STAGGER_MS: f64 = 250.0;
pub const ARC_H: f32 = 1.2;
pub const CARRY_Y: f32 = 0.9; //                      a capsule rides at hand height

// --- the camera (section 4.4): a high three-quarter view looking down into the levels -------------------------------------
pub const AZIMUTH_DEG: f32 = 40.0; //                 the building stop, the agent stop, and the floor stop on a landscape stage
pub const ELEVATION_DEG: f32 = 28.0; //               the building stop
pub const FLOOR_ELEVATION_DEG: f32 = 34.0;
pub const FLOOR_AZIMUTH_PORTRAIT_DEG: f32 = 58.0; //  the floor stop when the stage is narrower than it is tall above the sheet
pub const AGENT_ELEVATION_DEG: f32 = 22.0;
pub const AGENT_BOX: [f32; 3] = [2.6, 2.0, 1.3]; //   the agent stop's half extents around the agent
pub const ORBIT_MRAD: i32 = 436; //                   25 degrees, at the floor and agent stops

// --- navigation nodes: their index ranges ---------------------------------------------------------------------------------
pub const N_LIFT: usize = 0; //                       one per level, in the shaft
pub const N_HATCH: usize = 6; //                      one per level, the lift's door
pub const N_DESK: usize = 12; //                      one per agent
pub const N_STATION: usize = 19; //                   one per station
pub const N_COUNTER: usize = 28;
pub const N_QUEUE: usize = 31;
pub const N_WINDOW: usize = 35; //                    one per level
pub const N_STREET: usize = 41;
pub const NODES: usize = 42;

const fn at(level: u8, xz: [f32; 2]) -> [f32; 3] {
    [xz[0], level as f32 * LEVEL_H, xz[1]]
}

const fn build() -> ([[f32; 3]; NODES], [u8; NODES]) {
    let mut pos = [[0.0f32; 3]; NODES];
    let mut level = [0u8; NODES];
    let mut l = 0;
    while l < LEVELS {
        pos[N_LIFT + l] = at(l as u8, [LIFT_X, AISLE_Z]);
        pos[N_HATCH + l] = at(l as u8, [HATCH_X, AISLE_Z]);
        pos[N_WINDOW + l] = at(l as u8, WINDOW[l]);
        level[N_LIFT + l] = l as u8;
        level[N_HATCH + l] = l as u8;
        level[N_WINDOW + l] = l as u8;
        l += 1;
    }
    let mut a = 0;
    while a < AGENTS {
        pos[N_DESK + a] = at(HOME_LEVEL[a], DESK[a]);
        level[N_DESK + a] = HOME_LEVEL[a];
        a += 1;
    }
    let mut s = 0;
    while s < STATIONS {
        pos[N_STATION + s] = at(STATION_LEVEL[s], STATION_USE[s]);
        level[N_STATION + s] = STATION_LEVEL[s];
        s += 1;
    }
    let mut k = 0;
    while k < 4 {
        if k < 3 {
            pos[N_COUNTER + k] = at(0, COUNTER[k]);
        }
        pos[N_QUEUE + k] = at(0, QUEUE[k]);
        k += 1;
    }
    pos[N_STREET] = at(0, STREET);
    (pos, level)
}

pub const NODE_POS: [[f32; 3]; NODES] = build().0;
pub const NODE_LEVEL: [u8; NODES] = build().1;

const fn props() -> [[f32; 3]; STATIONS] {
    let mut out = [[0.0f32; 3]; STATIONS];
    let mut s = 0;
    while s < STATIONS {
        out[s] = at(STATION_LEVEL[s], STATION_POS[s]);
        s += 1;
    }
    out
}

/// Each station's prop on its level.
pub const STATION_PROP: [[f32; 3]; STATIONS] = props();

pub const fn node_pos(i: usize) -> [f32; 3] {
    NODE_POS[i]
}

pub const fn is_lift(i: usize) -> bool {
    i < N_HATCH
}

/// The way an agent at node `i` faces when it stands there: a station's STATION_FACE, else +z (out through the glass).
pub const fn node_face(i: usize) -> [f32; 2] {
    if i >= N_STATION && i < N_STATION + STATIONS { STATION_FACE[i - N_STATION] } else { [0.0, 1.0] }
}

/// BENCH's window has room for its second idle agent (BENCH homes two) only behind and to the left of the first: desk 4's
/// end and its parked chair (gl.js PARK, CHAIR) leave no x for a second walk in from the aisle beside the first, so it stands
/// 1.46 u from the first, its way in 0.6 u clear of the chair and 1.25 u from the first's.
pub const BENCH_SECOND: [f32; 2] = [-1.25, 0.75];

/// [side, back] of the kth agent sharing node i: SHARE, but BENCH_SECOND for BENCH's window's second.
pub const fn share(i: usize, k: usize) -> [f32; 2] {
    if i == N_WINDOW + 3 && k == 1 { BENCH_SECOND } else { SHARE[k] }
}
