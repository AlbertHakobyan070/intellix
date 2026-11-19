//! The building, "Assay House" (docs/CONSOLE_DESIGN.md section 2 and 4.1), in scene units (1 u is an agent's height / 1.6):
//! six levels in catalogue order, each agent's home desk and each station's place by section 2's table, the lift and its
//! hatches, the outbox chute, the You counter's three slots and its queue, each level's window spot, the street, and the
//! navigation nodes over them. x runs left to right along the section, y up (a level's floor at index * LEVEL_H), z from
//! the back wall (0) to the cut plane (DEPTH), which faces the camera. `tests/generated.rs` renders layout.js from here.

use crate::abi::{AGENTS, LEVELS, STATIONS};

pub const LEVEL_H: f32 = 3.0;
pub const FLOOR_X: f32 = 16.0; //                     a floor plate runs x 0..16
pub const DEPTH: f32 = 6.0;
pub const AISLE_Z: f32 = 3.0;
pub const LIFT_X: f32 = 16.9; //                      the shaft, x 16.2..17.6
pub const LIFT_W: f32 = 1.4;
pub const HATCH_X: f32 = 15.5;
pub const CHUTE_X: f32 = 18.2; //                     the outbox chute, x 17.8..18.6
pub const CHUTE_W: f32 = 0.8;
pub const RISER_X: f32 = 19.0; //                     the ledger's gauge up the right face
pub const DIM_X: f32 = 20.0; //                       the first dimension string (run slot A); the next 0.6 u right
pub const DIM_STEP: f32 = 0.6;
pub const MARK_X: f32 = -0.8; //                      the elevation marks at each level's left
pub const ROOF_Y: f32 = 18.0;
pub const PARAPET_Y: f32 = 18.6;
pub const STREET: [f32; 2] = [-2.5, 4.8]; //          outside the lobby door: where an envelope comes from

/// The level of each agent's home desk: catalogue order rises floor by floor (section 2).
pub const HOME_LEVEL: [u8; AGENTS] = [0, 1, 2, 3, 3, 4, 5];
/// [x, z] of each agent's home desk on its level.
pub const DESK: [[f32; 2]; AGENTS] = [[4.5, 3.4], [9.0, 3.4], [7.5, 3.4], [3.5, 3.4], [12.0, 3.4], [7.0, 3.4], [9.5, 3.4]];
/// Each station's level: door, dag_board, vault, window, kernels, ledger (the riser, drawn up the right face), clock (the
/// roof parapet), outbox (the chute's mouth), owner (the You counter).
pub const STATION_LEVEL: [u8; STATIONS] = [0, 1, 2, 2, 3, 0, 5, 4, 0];
pub const STATION_POS: [[f32; 2]; STATIONS] = [[1.0, 5.0], [3.5, 1.0], [2.5, 1.0], [12.5, 1.0], [7.8, 1.0], [RISER_X, DEPTH],
    [2.0, 5.2], [14.8, 3.0], [11.0, 4.8]];
/// Where each station's label sits: above its place, the ledger's at the top of the riser.
pub const STATION_ANCHOR: [[f32; 3]; STATIONS] = [[1.0, 2.4, 5.0], [3.5, 5.6, 1.0], [2.5, 8.4, 1.0], [12.5, 8.4, 1.0],
    [7.8, 11.2, 1.0], [RISER_X, ROOF_Y + 0.4, DEPTH], [2.0, 17.4, 5.2], [14.8, 14.4, 3.0], [11.0, 2.2, 4.8]];
/// The You counter's three lamp slots (an agent stands behind the counter, facing out), then the queue behind them ("+n").
pub const COUNTER: [[f32; 2]; 3] = [[10.0, 4.0], [11.0, 4.0], [12.0, 4.0]];
pub const QUEUE: [[f32; 2]; 4] = [[13.3, 3.6], [13.9, 2.8], [13.3, 2.0], [13.9, 1.2]];
/// Each level's window spot, where an idle agent leans (section 4.5).
pub const WINDOW: [[f32; 2]; LEVELS] = [[7.0, 1.0], [14.2, 1.0], [14.2, 1.0], [14.2, 1.0], [14.2, 1.0], [14.2, 1.0]];
/// When several agents share one station or spot, each takes the next spot around it by agent index (section 4.5).
pub const SHARE: [[f32; 2]; AGENTS] = [[0.0, 0.0], [0.8, 0.0], [-0.8, 0.0], [0.0, 0.8], [0.8, 0.8], [-0.8, 0.8], [0.0, -0.8]];
/// A reviewer leans over the side slot of the desk under review.
pub const SIDE_SLOT: [f32; 2] = [-0.9, 0.0];

// --- motion (docs/CONSOLE_DESIGN.md section 7) ----------------------------------------------------------------------------
pub const WALK: f32 = 1.2; //                         u/s
pub const LIFT_PER_LEVEL: f32 = 0.6; //               s
pub const PATH_MAX: f32 = 4.0; //                     s: a longer path, rides included, is time-scaled to this
pub const BLEND_MS: f64 = 300.0;
pub const CAPSULE_STAGGER_MS: f64 = 250.0;
pub const ARC_H: f32 = 1.2;
pub const CARRY_Y: f32 = 0.9; //                      a capsule rides at hand height

// --- the camera (section 4.4) ---------------------------------------------------------------------------------------------
pub const AZIMUTH_DEG: f32 = 30.0;
pub const ELEVATION_DEG: f32 = 18.0;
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
        pos[N_STATION + s] = at(STATION_LEVEL[s], STATION_POS[s]);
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

pub const fn node_pos(i: usize) -> [f32; 3] {
    NODE_POS[i]
}

pub const fn is_lift(i: usize) -> bool {
    i < N_HATCH
}
