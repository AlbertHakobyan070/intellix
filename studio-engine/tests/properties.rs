//! The engine's properties (docs/contracts/M7.md section 30.5, S3's acceptance: E1 to E5, E7, E8) and the behaviours of
//! section 30.4 and docs/CONSOLE_DESIGN.md sections 4.3 to 4.6 and 7 that the frame carries. E3 over real records and the
//! golden's frame hashes are in tests/golden.rs; E6 in tests/generated.rs.

use studio_engine::abi::*;
use studio_engine::engine::Engine;
use studio_engine::layout::*;
use studio_engine::math;

type R = [i32; 8];

fn r(op: i32, at: i32, a: i32, b: i32, c: i32, d: i32, e: i32, f: i32) -> R {
    [op, at, a, b, c, d, e, f]
}

fn reset(at: i32) -> R {
    r(OP_RESET, at, 0, 0, 0, 0, 0, 0)
}

fn presence(at: i32, agent: usize, state: u8, since: i32, place: i32, target: i32) -> R {
    r(OP_PRESENCE, at, agent as i32, state as i32, since, 0, place, target)
}

fn engine() -> Box<Engine> {
    Engine::boxed()
}

fn feed(e: &mut Engine, records: &[R]) -> i32 {
    e.ingest_records(records)
}

fn frame(e: &mut Engine, t: f64) -> Vec<u32> {
    e.step(t);
    e.out().iter().map(|x| x.to_bits()).collect()
}

fn count(e: &Engine, family: usize) -> usize {
    e.out()[OUT_COUNTS + family] as usize
}

fn palette(e: &Engine, family: usize, i: usize) -> usize {
    e.out()[PAL_OFF[family] + i] as usize
}

/// A busy scene at t = 1000: six agents in six states, every station, kernels, a run with a board, transients.
fn busy() -> Vec<R> {
    let at = 1000;
    let mut v = vec![
        reset(at),
        presence(at, 0, S_THINKING, 900, -1, -1),
        presence(at, 1, S_WAITING_OWNER, 400, -1, 16 + ST_OWNER as i32),
        presence(at, 2, S_WORKING, 950, ST_VAULT as i32, -1),
        presence(at, 3, S_BLOCKED, 100, -1, -1),
        presence(at, 4, S_WORKING, 990, ST_KERNELS as i32, -1),
        presence(at, 5, S_IDLE, NEVER, -1, -1),
        presence(at, 6, S_REVIEWING, 800, -1, 4),
        r(OP_STATION, at, ST_LEDGER as i32, 2, 184, 500, 1, -1),
        r(OP_STATION, at, ST_KERNELS as i32, 1, 3, -1, -1, -1),
        r(OP_KERNEL, at, 0, 0, 0, 0, 0, 0),
        r(OP_KERNEL, at, 1, 1, 1, 0, 0, 0),
        r(OP_KERNEL, at, 2, 2, 0, 0, 0, 0),
        r(OP_RUN, at, 0, 10, 0, 0, 0, 0),
        r(OP_TRANSIENT, 800, TK_HANDOFF as i32, 3, 4, 1600, 0x21, 0),
        r(OP_TRANSIENT, 950, TK_VERDICT as i32, 6, 4, 3000, 0, 0),
        r(OP_TRANSIENT, 990, TK_DELIVERY as i32, 5, 16 + ST_OWNER as i32, 2400, 0x6, 0),
    ];
    for j in 0..10 {
        v.push(r(OP_BOARD_STEP, at, 0, j, if j < 6 { 2 } else if j == 6 { 1 } else { 0 }, 0, 0, 0));
    }
    v
}

#[test]
fn e1_the_same_records_and_t_give_the_same_bytes() {
    let (mut a, mut b) = (engine(), engine());
    assert_eq!(feed(&mut a, &busy()), 0);
    assert_eq!(feed(&mut b, &busy()), 0);
    for t in [1000.0, 1333.0, 2500.0, 9000.0] {
        assert_eq!(frame(&mut a, t), frame(&mut b, t));
    }
    assert_eq!(frame(&mut a, 1777.0), frame(&mut a, 1777.0));
}

#[test]
fn e2_many_small_steps_equal_one() {
    let (mut a, mut b) = (engine(), engine());
    feed(&mut a, &busy());
    feed(&mut b, &busy());
    let mut t = 1000.0;
    while t < 2600.0 {
        a.step(t);
        t += 16.7;
    }
    assert_eq!(frame(&mut a, 2600.0), frame(&mut b, 2600.0));
}

#[test]
fn e3_a_replay_to_t_equals_the_live_fold_at_t() {
    let mut records = busy();
    records.push(presence(1400, 0, S_WAITING_OWNER, 1400, -1, 16 + ST_OWNER as i32));
    records.push(presence(1600, 6, S_IDLE, 1600, -1, -1));
    records.push(r(OP_TRANSIENT, 1700, TK_CHECK_FLAG as i32, -1, 4, 3000, 0, 0));
    records.push(presence(2100, 1, S_THINKING, 2100, -1, -1));
    // live: the batches arrive with frames in between
    let mut live = engine();
    let cuts = [27usize, 28, 29, 30, records.len()];
    let mut from = 0;
    for (n, cut) in cuts.iter().enumerate() {
        assert_eq!(feed(&mut live, &records[from..*cut]), 0);
        live.step(1000.0 + 200.0 * n as f64);
        from = *cut;
    }
    // replay: one fold of every record with at <= t
    let mut replay = engine();
    assert_eq!(feed(&mut replay, &records), 0);
    assert_eq!(frame(&mut live, 2300.0), frame(&mut replay, 2300.0));
    // a backward scrub resets and re-ingests the prefix: it equals a fresh fold of that prefix
    let mut fresh = engine();
    feed(&mut fresh, &records[..28]);
    feed(&mut replay, &records[..28]);
    assert_eq!(frame(&mut replay, 1450.0), frame(&mut fresh, 1450.0));
}

#[test]
fn e4_each_error_code_stops_at_its_bad_record() {
    let good = presence(1000, 0, S_WORKING, 1000, -1, -1);
    let later = presence(1200, 2, S_THINKING, 1200, -1, -1);
    let bad: [(R, i32); 12] = [
        (r(9, 1000, 0, 0, 0, 0, 0, 0), ERR_UNKNOWN_OP),
        (r(-1, 1000, 0, 0, 0, 0, 0, 0), ERR_UNKNOWN_OP),
        (presence(1000, 7, S_IDLE, NEVER, -1, -1), ERR_RANGE),
        (presence(1000, 1, 11, NEVER, -1, -1), ERR_RANGE),
        (presence(1000, 1, S_IDLE, NEVER, 9, -1), ERR_RANGE),
        (presence(1000, 1, S_IDLE, NEVER, -1, 7), ERR_RANGE),
        (r(OP_STATION, 1000, 1, 0, -2, -1, -1, -1), ERR_RANGE),
        (r(OP_KERNEL, 1000, 16, 0, 0, 0, 0, 0), ERR_RANGE),
        (r(OP_TRANSIENT, 1000, 0, 0, 1, 1600, 0x8, 0), ERR_RANGE),
        (r(OP_RESET, 1000, 1, 0, 0, 0, 0, 0), ERR_RANGE),
        (presence(999, 0, S_IDLE, 999, -1, -1), ERR_PRESENCE_ORDER),
        (r(OP_RUN, 1000, 3, 4, 0, 0, 0, 0), ERR_RANGE),
    ];
    for (record, code) in bad {
        let mut a = engine();
        assert_eq!(feed(&mut a, &[reset(1000), good, record, later]), code, "{record:?}");
        let mut b = engine();
        assert_eq!(feed(&mut b, &[reset(1000), good]), 0);
        assert_eq!(frame(&mut a, 1500.0), frame(&mut b, 1500.0), "{record:?} applied something after it");
    }
    let mut a = engine();
    assert_eq!(a.ingest(IN_CAP as u32 + 1), ERR_CAPACITY);
}

#[test]
fn e4_minus_3_is_never_returned() {
    let mut seed: u64 = 0x5eed;
    let mut next = |m: i64| -> i32 {
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        ((seed >> 33) as i64 % m) as i32
    };
    let mut e = engine();
    for round in 0..400 {
        let mut batch = Vec::new();
        for _ in 0..40 {
            let op = next(9) - 1;
            let at = 1000 + round * 10 + next(5);
            let mut rec = [op, at, next(26) - 1, next(12) - 1, next(3000) - 1000, next(70) - 3, next(30) - 2, next(30) - 2];
            if next(4) == 0 {
                rec[4] = NEVER;
            }
            batch.push(rec);
        }
        let code = feed(&mut e, &batch);
        assert_ne!(code, ERR_RESERVED);
        assert!(code == 0 || (-5..=-1).contains(&code));
    }
    let mut full = vec![reset(0)];
    for i in 0..200 {
        full.push(r(OP_TRANSIENT, i, TK_VERDICT as i32, 6, (i % 7) as i32, 3000, 0, 0));
    }
    assert_eq!(feed(&mut engine(), &full), 0);
}

#[test]
fn e5_33_transients_in_one_batch_keep_the_newest_32() {
    let verdict = |at: i32| r(OP_TRANSIENT, at, TK_VERDICT as i32, 6, (at % 7) as i32, 60_000, 0, 0);
    let mut all = vec![reset(0)];
    all.extend((0..33).map(verdict));
    let mut newest = vec![reset(0)];
    newest.extend((1..33).map(verdict));
    let (mut a, mut b) = (engine(), engine());
    assert_eq!(feed(&mut a, &all), 0);
    assert_eq!(feed(&mut b, &newest), 0);
    assert_eq!(frame(&mut a, 40.0), frame(&mut b, 40.0));
    assert_eq!(count(&a, F_MARKERS), TRANSIENT_CAP);
    // the earliest ingested of equal at_ms goes first
    let mut tie = vec![reset(0)];
    tie.extend((0..33).map(|i| r(OP_TRANSIENT, 5, TK_CHECK_FLAG as i32, -1, (i % 7) as i32, 60_000, 0, 0)));
    let mut kept = vec![reset(0)];
    kept.extend((1..33).map(|i| r(OP_TRANSIENT, 5, TK_CHECK_FLAG as i32, -1, (i % 7) as i32, 60_000, 0, 0)));
    let (mut c, mut d) = (engine(), engine());
    feed(&mut c, &tie);
    feed(&mut d, &kept);
    assert_eq!(frame(&mut c, 40.0), frame(&mut d, 40.0));
}

#[test]
fn e5_seventeen_kernels_draw_sixteen() {
    let mut records = vec![reset(0), r(OP_STATION, 0, ST_KERNELS as i32, 1, 17, -1, -1, -1)];
    records.extend((0..16).map(|i| r(OP_KERNEL, 0, i, 0, 0, 0, 0, 0)));
    let mut e = engine();
    assert_eq!(feed(&mut e, &records), 0);
    e.step(0.0);
    assert_eq!(count(&e, F_KERNELS), KERNEL_SLOTS);
    assert_eq!(feed(&mut e, &[r(OP_KERNEL, 0, 16, 0, 0, 0, 0, 0)]), ERR_RANGE);
}

#[test]
fn e7_a_since_of_minus_2_pow_31_is_settled_with_no_blend() {
    let mut e = engine();
    feed(&mut e, &[reset(5000), presence(5000, 4, S_IDLE, NEVER, -1, -1), presence(5000, 1, S_WAITING_OWNER, NEVER, -1, 24)]);
    let (dest, _) = e.destination(4);
    assert_eq!(e.position(4, 5000.0), dest);
    assert_eq!(e.position(1, 5000.0), e.destination(1).0);
    let settled = frame(&mut e, 5000.0);
    assert_eq!(e.step(5000.0) & (1 << DIRTY_ANIMATING), 0, "a blend, a pulse or a walk ran");
    assert_eq!(settled, frame(&mut e, 5001.0 + 3000.0));
    // the same records with a real since walk from the desk, blend and pulse
    let mut f = engine();
    feed(&mut f, &[reset(5000), presence(5000, 4, S_IDLE, 4900, -1, -1), presence(5000, 1, S_WAITING_OWNER, 4900, -1, 24)]);
    assert_ne!(f.position(4, 5000.0), dest);
    assert_ne!(f.step(5000.0) & (1 << DIRTY_ANIMATING), 0);
}

#[test]
fn e8_a_step_before_the_latest_at_equals_the_step_at_it() {
    let mut e = engine();
    feed(&mut e, &busy());
    feed(&mut e, &[presence(1800, 0, S_WAITING_OWNER, 1800, -1, 24)]);
    let at = frame(&mut e, 1800.0);
    assert_eq!(frame(&mut e, 1200.0), at);
    assert_eq!(frame(&mut e, -5.0), at);
    assert_eq!(frame(&mut e, f64::NAN), at);
}

// --- placement (CONSOLE_DESIGN.md section 4.5) -----------------------------------------------------------------------------

#[test]
fn waiting_agents_take_the_counter_slots_by_since_then_index_and_queue_behind() {
    let mut e = engine();
    let mut records = vec![reset(0)];
    for (agent, since) in [(0usize, 50), (1, 10), (2, 10), (3, 5), (5, 70)] {
        records.push(presence(100, agent, S_WAITING_OWNER, since, -1, 24));
    }
    feed(&mut e, &records);
    let at = |a: usize| e.destination(a).0;
    let slot = |k: usize| node_pos(N_COUNTER + k);
    assert_eq!(at(3), slot(0));
    assert_eq!(at(1), slot(1));
    assert_eq!(at(2), slot(2));
    assert_eq!(at(0), node_pos(N_QUEUE));
    assert_eq!(at(5), node_pos(N_QUEUE + 1));
    e.step(100.0);
    assert_eq!(palette(&e, F_SLOT_LAMPS, 0), P_C1 + 3);
    assert_eq!(palette(&e, F_SLOT_LAMPS, 2), P_C1 + 2);
    let counts = &e.out()[OUT_LEVELS..OUT_LEVELS + 3];
    assert_eq!(counts, &[5.0, 5.0, 0.0]);       // the lobby: the five riders present, five waiting
}

#[test]
fn each_state_has_its_place() {
    let mut e = engine();
    feed(&mut e, &busy());
    assert_eq!(e.destination(0).0, node_pos(N_DESK));                                       // thinking: its desk
    assert_eq!(e.destination(2).0, node_pos(N_STATION + ST_VAULT as usize));                // noetrix.*: the vault
    assert_eq!(e.destination(3).0, node_pos(N_DESK + 3));                                   // blocked: its desk
    assert_eq!(e.destination(4).0, node_pos(N_STATION + ST_KERNELS as usize));              // sandbox.*: the rack
    assert_eq!(e.destination(5).0, node_pos(N_WINDOW + 4));                                 // idle: its level's window spot
    let side = node_pos(N_DESK + 4);
    assert_eq!(e.destination(6), ([side[0] + SIDE_SLOT[0], side[1], side[2] + SIDE_SLOT[1]], 3));   // the critic at BENCH
    // two agents at one station: the next spot by agent index, beside the first in the station's frame (the vault faces -z)
    feed(&mut e, &[presence(1100, 3, S_WORKING, 1100, ST_VAULT as i32, -1)]);
    let vault = node_pos(N_STATION + ST_VAULT as usize);
    assert_eq!(STATION_FACE[ST_VAULT as usize], [0.0, -1.0]);
    assert_eq!(e.destination(2).0, vault);
    assert_eq!(e.destination(3).0, [vault[0] - SHARE[1][0], vault[1], vault[2] + SHARE[1][1]]);
}

#[test]
fn a_level_change_is_a_floor_move_event_and_rides_the_lift() {
    let mut e = engine();
    feed(&mut e, &[reset(0), presence(0, 6, S_IDLE, NEVER, -1, -1)]);
    e.step(0.0);
    assert!(e.events().is_empty());
    feed(&mut e, &[presence(1000, 6, S_REVIEWING, 1000, -1, 4)]);
    let dirty = e.step(1000.0);
    assert_eq!(e.events(), &[EV_FLOOR_MOVE, 6, 5, 3]);
    assert_ne!(dirty & (1 << DIRTY_EVENTS), 0);
    assert_ne!(dirty & (1 << DIRTY_ANIMATING), 0);
    e.step(1016.0);
    assert!(e.events().is_empty(), "an event is reported once");
    // on its way down it passes through the shaft
    let rode = (0..40).any(|i| {
        let p = e.position(6, 1000.0 + 100.0 * i as f64);
        (p[0] - LIFT_X).abs() < 1e-3 && p[1] < 15.0 && p[1] > 9.0
    });
    assert!(rode);
    assert_eq!(e.position(6, 5001.0), e.destination(6).0);
}

#[test]
fn a_path_longer_than_four_seconds_is_time_scaled_to_four() {
    let mut e = engine();
    feed(&mut e, &[reset(0), presence(0, 6, S_IDLE, NEVER, -1, -1), presence(10, 6, S_WAITING_OWNER, 10, -1, 24)]);
    let dest = e.destination(6).0;
    assert_ne!(e.position(6, 4009.0), dest);
    assert_eq!(e.position(6, 4010.0), dest);
    assert_eq!(e.step(4010.0) & (1 << DIRTY_ANIMATING), 0);              // the walk, the blends and the ring are over
}

#[test]
fn a_place_change_re_routes_from_where_the_agent_is() {
    let mut e = engine();
    feed(&mut e, &[reset(0), presence(0, 4, S_IDLE, NEVER, -1, -1), presence(1000, 4, S_WORKING, 1000, ST_KERNELS as i32, -1)]);
    let mid = e.position(4, 1500.0);
    feed(&mut e, &[presence(1500, 4, S_THINKING, 1500, -1, -1)]);
    assert_eq!(e.position(4, 1500.0), mid);
    assert_eq!(e.position(4, 9000.0), node_pos(N_DESK + 4));
}

#[test]
fn reduced_motion_and_the_low_tier_cut_positions() {
    for (reduced, tier) in [(1, 0), (0, 2)] {
        let mut e = engine();
        e.motion(reduced, tier);
        feed(&mut e, &[reset(0), presence(0, 6, S_IDLE, NEVER, -1, -1), presence(1000, 6, S_REVIEWING, 1000, -1, 4)]);
        e.step(1301.0);
        let mut g = engine();
        g.motion(reduced, tier);
        feed(&mut g, &[reset(0), presence(0, 6, S_IDLE, NEVER, -1, -1), presence(1000, 6, S_REVIEWING, 1000, -1, 4)]);
        g.step(9000.0);
        let body = MAT_OFF[F_BODIES] + 6 * 16;
        assert_eq!(e.out()[body + 12..body + 15], g.out()[body + 12..body + 15], "reduced {reduced} tier {tier}");
    }
}

#[test]
fn reduced_motion_has_no_looping_motion() {
    let mut e = engine();
    feed(&mut e, &[reset(0), presence(0, 4, S_WORKING, NEVER, -1, -1)]);
    let full = e.step(10_000.0);
    assert_ne!(full & (1 << DIRTY_LOOPING), 0);
    e.motion(1, 0);
    assert_eq!(e.step(10_000.0) & ((1 << DIRTY_LOOPING) | (1 << DIRTY_ANIMATING)), 0);
}

// --- light, counts, transients (sections 4.3, 4.6; section 30.4's Output) ---------------------------------------------------

#[test]
fn the_quiet_lab_goes_dark_from_the_roof_down() {
    let mut e = engine();
    feed(&mut e, &[reset(0), presence(0, 4, S_WORKING, NEVER, -1, -1), r(OP_RUN, 0, 0, 3, 0, 0, 0, 0)]);
    e.step(0.0);
    let lights = |e: &Engine| e.out()[OUT_LIGHTS..OUT_LIGHTS + 6].to_vec();
    assert_eq!(lights(&e), vec![0.3, 0.3, 0.3, 1.0, 0.3, 0.3]);
    feed(&mut e, &[presence(1000, 4, S_IDLE, 1000, -1, -1), r(OP_RUN_REMOVED, 1000, 0, 0, 0, 0, 0, 0)]);
    e.step(1300.0);
    let l = lights(&e);
    assert_eq!(l[5], 0.0);
    assert!(l[4] > 0.0 && l[1] > 0.0, "{l:?}");
    e.step(1000.0 + 300.0 * 5.0);
    assert_eq!(lights(&e), vec![0.3, 0.0, 0.0, 0.0, 0.0, 0.0]);
    assert_eq!(e.step(5001.0) & (1 << DIRTY_ANIMATING), 0, "no frame after the fade and the walk to the window");
}

#[test]
fn a_snapshot_is_drawn_settled_with_no_fade() {
    let mut e = engine();
    feed(&mut e, &[reset(0), presence(0, 4, S_WORKING, NEVER, -1, -1), r(OP_RUN, 0, 0, 3, 0, 0, 0, 0)]);
    assert_eq!(e.step(0.0) & ((1 << DIRTY_ANIMATING) | (1 << DIRTY_LOOPING)), (1 << DIRTY_ANIMATING) | (1 << DIRTY_LOOPING));
    e.motion(1, 0);
    assert_eq!(e.step(0.0) & (1 << DIRTY_ANIMATING), 0);
}

#[test]
fn transients_draw_capsules_by_family_and_markers() {
    let mut e = engine();
    feed(&mut e, &busy());
    e.step(1000.0);
    // the handoff's two capsules (tray, then vial): the second leaves 250 ms after the first
    assert_eq!(count(&e, F_CAPSULES), 1);
    assert_eq!(count(&e, F_CAPSULES + 1), 0);
    e.step(1100.0);
    assert_eq!(count(&e, F_CAPSULES + 1), 1);
    assert_eq!(count(&e, F_MARKERS), 1);                     // the verdict's stamp
    assert_eq!(count(&e, F_CAPSULES + 5), 1);               // the delivery's folio
    e.step(2401.0);
    assert_eq!(count(&e, F_CAPSULES) + count(&e, F_CAPSULES + 1), 0);
    e.step(10_000.0);
    assert_eq!((0..7).map(|f| count(&e, F_CAPSULES + f)).sum::<usize>() + count(&e, F_MARKERS), 0);
}

#[test]
fn the_board_kernels_and_runs_fill_their_families() {
    let mut e = engine();
    feed(&mut e, &busy());
    e.step(1000.0);
    assert_eq!(count(&e, F_PEGBOARD), 10);
    assert_eq!(count(&e, F_DIMENSION), 10);
    assert_eq!(count(&e, F_KERNELS), 3 + 1);                 // three columns and the egress lamp
    assert_eq!(count(&e, F_BODIES), 7);
    assert_eq!(count(&e, F_ARMS), 14);
    assert_eq!(count(&e, F_BADGES), 6);                      // every agent but the idle reporter
    assert_eq!(palette(&e, F_PEGBOARD, 6), P_ACCENT);       // running
    assert_eq!(e.out()[OUT_ANCHORS + 3 * (ANCHOR_RUNS + 1) + 2], 0.0);      // slot B is empty
    assert_eq!(e.out()[OUT_ANCHORS + 3 * ANCHOR_RUNS + 2], 1.0);
    feed(&mut e, &[r(OP_RUN_REMOVED, 1001, 0, 0, 0, 0, 0, 0)]);
    e.step(1001.0);
    assert_eq!(count(&e, F_PEGBOARD), 0);
}

#[test]
fn the_building_stop_fits_every_level_above_the_sheet() {
    for (w, h, occl) in [(390u32, 664u32, 112u32), (360, 640, 112), (1280, 800, 0)] {
        let mut e = engine();
        e.view(w, h, occl, 2000);
        feed(&mut e, &[reset(0)]);
        e.step(0.0);
        for level in 0..6 {
            let a = OUT_ANCHORS + 3 * (ANCHOR_LEVELS + level);
            let (x, y, visible) = (e.out()[a], e.out()[a + 1], e.out()[a + 2]);
            assert_eq!(visible, 1.0, "level {level} at {w}x{h}");
            assert!(x >= 0.0 && x <= w as f32 && y >= 0.0 && y <= (h - occl) as f32);
        }
        for agent in 0..7 {
            assert_eq!(e.out()[OUT_ANCHORS + 3 * agent + 2], 1.0);
        }
    }
}

#[test]
fn the_camera_stops_and_the_orbit() {
    let mut e = engine();
    feed(&mut e, &busy());
    e.step(1000.0);
    let building = e.out()[OUT_CAMERA..OUT_CAMERA + 32].to_vec();
    e.orbit(300);
    e.step(1000.0);
    assert_eq!(e.out()[OUT_CAMERA..OUT_CAMERA + 32], building[..], "the building stop ignores the orbit");
    e.stop(1, 3);
    let d = e.step(1000.0);
    assert_ne!(d & (1 << DIRTY_CAMERA), 0);
    let floor = e.out()[OUT_CAMERA..OUT_CAMERA + 32].to_vec();
    e.orbit(10_000);
    e.step(1000.0);
    let clamped = e.out()[OUT_CAMERA..OUT_CAMERA + 32].to_vec();
    e.orbit(436);
    e.step(1000.0);
    assert_eq!(e.out()[OUT_CAMERA..OUT_CAMERA + 32], clamped[..], "the orbit is clamped to 25 degrees");
    assert_ne!(floor, clamped);
    e.stop(2, 4);
    e.orbit(0);
    e.step(1000.0);
    let a = OUT_ANCHORS + 3 * 4;
    let (y, visible) = (e.out()[a + 1], e.out()[a + 2]);
    assert_eq!(visible, 1.0);
    assert!(y < 664.0 / 2.0, "the agent sits in the upper third: {y}");
    e.motion(0, 3);
    e.step(1000.0);
    let view = &e.out()[OUT_CAMERA..OUT_CAMERA + 16];
    assert_eq!((view[0], view[1], view[2]), (1.0, 0.0, 0.0), "tier 3 is the front elevation");
}

#[test]
fn sin_and_cos_track_std() {
    let mut x = -40.0f32;
    while x < 40.0 {
        assert!((math::sin(x) - x.sin()).abs() < 2e-5, "{x}");
        assert!((math::cos(x) - x.cos()).abs() < 2e-5, "{x}");
        x += 0.0137;
    }
}

// --- the art pass: camera, poses, seats, facing, loops, decor (docs/CONSOLE_DESIGN.md sections 2 to 5, 7) -----------------

fn mat(e: &Engine, family: usize, i: usize) -> [f32; 16] {
    let o = MAT_OFF[family] + 16 * i;
    e.out()[o..o + 16].try_into().unwrap()
}

fn col(m: &[f32; 16], c: usize) -> [f32; 3] {
    [m[4 * c], m[4 * c + 1], m[4 * c + 2]]
}

fn dot(a: [f32; 3], b: [f32; 3]) -> f32 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

fn unit(a: [f32; 3]) -> [f32; 3] {
    let n = dot(a, a).sqrt();
    [a[0] / n, a[1] / n, a[2] / n]
}

/// An arm's swing about the hip's x axis (the pose's arm value), read from the frame: the arm part's y axis in the hip's
/// frame, which the body's y and z axes give.
fn arm_angle(e: &Engine, a: usize, side: usize) -> f32 {
    let body = mat(e, F_BODIES, a);
    let w = col(&mat(e, F_ARMS, 2 * a + side), 1);
    dot(unit(col(&body, 2)), w).atan2(dot(unit(col(&body, 1)), w))
}

/// The walk's roll: the body's x axis leaves the horizontal by it.
fn roll(e: &Engine, a: usize) -> f32 {
    let x = col(&mat(e, F_BODIES, a), 0);
    (x[1] / dot(x, x).sqrt()).asin()
}

/// The head's height above the agent's floor.
fn head_height(e: &Engine, a: usize) -> f32 {
    let y = mat(e, F_HEADS, a)[13];
    y - (y / LEVEL_H).floor() * LEVEL_H
}

/// (azimuth, elevation) of the frame's camera in degrees.
fn angles(e: &Engine) -> (f32, f32) {
    let v = &e.out()[OUT_CAMERA..OUT_CAMERA + 16];
    (v[2].atan2(v[10]).to_degrees(), v[6].asin().to_degrees())
}

#[test]
fn the_camera_stops_take_the_briefs_angles_and_scales() {
    // the art brief's section 2: (stage, building px/u, floor azimuth, floor px/u, agent px/u), computed with the fit. The
    // building and floor columns are the fit at DEPTH 9 (the brief's were 17.3, 16.0, 26.1, 27.8 and 25.8, 23.8, 42.9, 62.2
    // at 6 deep); the agent's are unchanged, its box and angles are not the building's
    let cases = [((390, 664, 112), 15.92, 58.0, 21.97, 66.3), ((360, 640, 112), 14.69, 58.0, 20.28, 61.2),
        ((648, 752, 0), 25.12, 58.0, 36.51, 110.2), ((1280, 800, 0), 26.73, 40.0, 56.34, 134.8)];
    for ((w, h, occl), building, floor_az, floor, agent) in cases {
        let mut e = engine();
        e.view(w, h, occl, 1000);
        feed(&mut e, &busy());
        for (stop, idx, az, el, scale) in [(0, 0, 40.0, 28.0, building), (1, 3, floor_az, 34.0, floor), (2, 4, 40.0, 22.0, agent)] {
            e.stop(stop, idx);
            e.step(1000.0);
            let (found_az, found_el) = angles(&e);
            assert!((found_az - az).abs() < 0.01 && (found_el - el).abs() < 0.01, "{w}x{h} stop {stop}: {found_az} {found_el}");
            let px = e.out()[OUT_CAMERA + 16] * w as f32 / 2.0; //   the projection's 2 / (s w): px per scene unit
            assert!((px - scale).abs() < 0.051, "{w}x{h} stop {stop}: {px} px/u, the brief has {scale}");
        }
    }
    // the floor stop turns to 58 degrees only on a portrait stage (w < h - occlusion); a square one keeps 40
    for (w, h, occl, az) in [(600, 712, 112, 40.0), (599, 712, 112, 58.0)] {
        let mut e = engine();
        e.view(w, h, occl, 1000);
        e.stop(1, 2);
        e.step(0.0);
        assert!((angles(&e).0 - az).abs() < 0.01, "{w}x{h}");
    }
}

#[test]
fn a_seated_working_agent_is_lower_than_a_standing_idle_one_and_sits_only_at_its_home_desk() {
    let mut e = engine();
    // on BENCH: the analyst works at its desk, the data engineer stands idle at the window, both settled
    feed(&mut e, &[reset(0), presence(0, 4, S_WORKING, NEVER, -1, -1), presence(0, 3, S_IDLE, NEVER, -1, -1)]);
    e.motion(1, 0);
    e.step(0.0);
    let (seated, standing) = (head_height(&e, 4), head_height(&e, 3));
    assert!(seated < standing - 0.2, "seated {seated}, standing {standing}");
    assert!(mat(&e, F_BODIES, 4)[13] < mat(&e, F_BODIES, 3)[13] - 0.1);
    // working at a station it stands
    feed(&mut e, &[presence(0, 4, S_WORKING, NEVER, ST_KERNELS as i32, -1)]);
    e.step(0.0);
    assert!(head_height(&e, 4) > seated + 0.2, "at the kernels {}", head_height(&e, 4));
    // walking to its desk it stands; it sits over the 300 ms after it arrives
    let mut w = engine();
    feed(&mut w, &[reset(0), presence(0, 4, S_IDLE, NEVER, -1, -1), presence(1000, 4, S_THINKING, 1000, -1, -1)]);
    let desk = node_pos(N_DESK + 4);
    let arrive = (1000..6000).map(|t| t as f64).find(|&t| w.position(4, t) == desk).expect("it arrives");
    w.step(arrive - 20.0);
    let walking = head_height(&w, 4);
    w.step(arrive + 150.0);
    let sitting = head_height(&w, 4);
    w.step(arrive + 300.0);
    let sat = head_height(&w, 4);
    assert!(walking > sitting + 0.05 && sitting > sat + 0.05, "{walking} {sitting} {sat}");
    assert!((walking - sat - 0.25).abs() < 0.07, "the seat drop is 0.25: {walking} {sat}");
    // leaving the desk for a station it rises over the route's first 300 ms
    feed(&mut w, &[presence(9000, 4, S_WORKING, 9000, ST_KERNELS as i32, -1)]);
    w.step(9000.0);
    let rising = head_height(&w, 4);
    w.step(9300.0);
    assert!((rising - sat).abs() < 0.07 && head_height(&w, 4) > rising + 0.15, "{rising} {}", head_height(&w, 4));
}

#[test]
fn every_station_user_stands_at_its_use_spot_facing_the_prop() {
    for s in 0..STATIONS {
        let (prop, spot, face) = (STATION_POS[s], STATION_USE[s], STATION_FACE[s]);
        assert!((face[0] * face[0] + face[1] * face[1] - 1.0).abs() < 1e-6, "{}", STATION_NAMES[s]);
        let d = [prop[0] - spot[0], prop[1] - spot[1]];
        let gap = (d[0] * d[0] + d[1] * d[1]).sqrt();
        if s != ST_DOOR as usize && s != ST_LEDGER as usize {
            assert!(gap >= 0.6 && d[0] * face[0] + d[1] * face[1] > 0.0, "{} stands {gap} u from its prop", STATION_NAMES[s]);
        }
        assert_eq!(node_pos(N_STATION + s), [spot[0], STATION_LEVEL[s] as f32 * LEVEL_H, spot[1]], "{}", STATION_NAMES[s]);
    }
    // the analyst at the kernels and the researcher at the vault: at the use spots, facing +z and -z
    let mut e = engine();
    feed(&mut e, &[reset(0), presence(0, 4, S_WORKING, NEVER, ST_KERNELS as i32, -1),
        presence(0, 2, S_WORKING, NEVER, ST_VAULT as i32, -1)]);
    e.step(0.0);
    for (a, s) in [(4, ST_KERNELS as usize), (2, ST_VAULT as usize)] {
        assert_eq!(e.position(a, 0.0), node_pos(N_STATION + s));
        let x = unit(col(&mat(&e, F_BODIES, a), 0));
        let f = STATION_FACE[s];
        assert!((x[0] - f[1]).abs() < 1e-5 && (x[2] + f[0]).abs() < 1e-5, "agent {a} faces {x:?}");
    }
}

#[test]
fn a_waiting_owner_agent_waves_for_three_seconds_then_stands_still() {
    let mut e = engine();
    e.motion(0, 2); //                                          positions cut: the intake stands at its counter slot at once
    feed(&mut e, &[reset(0), presence(0, 0, S_THINKING, NEVER, -1, -1), presence(1000, 0, S_WAITING_OWNER, 1000, -1, 24)]);
    let wave = |e: &mut Engine, t: f64| {
        e.step(t);
        (arm_angle(e, 0, 0), arm_angle(e, 0, 1))
    };
    let (l1, r1) = wave(&mut e, 2250.0); //                    sin(2 pi e / 1000) = 1
    let (l2, r2) = wave(&mut e, 2750.0); //                    = -1
    let (l3, r3) = wave(&mut e, 4500.0);
    assert!((r1 - (-2.7 + 0.25)).abs() < 1e-3 && (r2 - (-2.7 - 0.25)).abs() < 1e-3 && (r3 + 2.7).abs() < 1e-3,
            "{r1} {r2} {r3}");
    assert!(l1.abs() < 1e-3 && l2.abs() < 1e-3 && l3.abs() < 1e-3);
    assert_ne!(e.step(3900.0) & (1 << DIRTY_ANIMATING), 0, "the ring and the wave");
    assert_eq!(e.step(4001.0) & (1 << DIRTY_ANIMATING), 0, "after three seconds it stands still");
    assert_eq!(frame(&mut e, 4001.0), frame(&mut e, 9000.0));
}

#[test]
fn a_walk_bobs_rolls_and_swings_the_arms_in_opposite_phase() {
    let mut e = engine();
    feed(&mut e, &[reset(0), presence(0, 6, S_IDLE, NEVER, -1, -1), presence(1000, 6, S_REVIEWING, 1000, -1, 4)]);
    // past the 300 ms pose blend, on its first walk to the lift: the step is phased from the route's start (1000), so
    // sin(2 pi (t - 1000) / 625) is 1 at 1781.25 and -1 at 2093.75
    for (t, w) in [(1781.25, 1.0f32), (2093.75, -1.0)] {
        e.step(t);
        assert!((roll(&e, 6) - 0.07 * w).abs() < 1e-3, "roll {}", roll(&e, 6));
        assert!((arm_angle(&e, 6, 0) - (-0.3 + 0.4 * w)).abs() < 1e-3, "left {}", arm_angle(&e, 6, 0));
        assert!((arm_angle(&e, 6, 1) - (-1.0 - 0.4 * w)).abs() < 1e-3, "right {}", arm_angle(&e, 6, 1));
        // the bob lifts the figure 0.06 at the top of the step: hip 0.42 over the floor, coat 0.05 over the hip
        let lift = mat(&e, F_BODIES, 6)[13] - e.position(6, t)[1];
        let want = 0.06 + 0.07f32.cos() * (0.42 + 0.05 * 0.45f32.cos());
        assert!((lift - want).abs() < 1e-4, "{lift} {want}");
    }
    e.step(9000.0);
    assert_eq!(roll(&e, 6), 0.0, "standing still, no roll");
}

#[test]
fn each_loop_runs_under_the_30_fps_bit() {
    for (state, target) in [(S_WORKING, -1), (S_THINKING, -1), (S_REVIEWING, 4)] {
        let mut e = engine();
        feed(&mut e, &[reset(0), presence(0, 6, state, NEVER, -1, target)]);
        let both = (1 << DIRTY_LOOPING) | (1 << DIRTY_ANIMATING);
        assert_eq!(e.step(10_000.0) & both, both, "state {state}");
    }
    // typing: the arms swing 0.12 rad at 4 Hz about the pose's -1.1
    let mut e = engine();
    feed(&mut e, &[reset(0), presence(0, 4, S_WORKING, NEVER, -1, -1)]);
    e.step(10_062.5);
    assert!((arm_angle(&e, 4, 0) - (-1.1 + 0.12)).abs() < 1e-3 && (arm_angle(&e, 4, 1) - (-1.1 - 0.12)).abs() < 1e-3);
    // the one-shot motions end: an agent that sat down and a waving one draw no frame once settled
    feed(&mut e, &[presence(11_000, 4, S_WAITING_OWNER, 11_000, -1, 24), presence(11_000, 3, S_WAITING, 11_000, -1, -1)]);
    assert_ne!(e.step(13_000.0) & (1 << DIRTY_ANIMATING), 0);
    assert_eq!(e.step(16_000.0) & ((1 << DIRTY_ANIMATING) | (1 << DIRTY_LOOPING)), 0);
}

#[test]
fn many_small_steps_equal_one_through_walks_seats_and_waves() {
    let records = [reset(0), presence(0, 4, S_THINKING, NEVER, -1, -1), presence(0, 6, S_IDLE, NEVER, -1, -1),
        presence(500, 4, S_WORKING, 500, ST_KERNELS as i32, -1), presence(700, 6, S_WAITING_OWNER, 700, -1, 24),
        presence(2500, 4, S_THINKING, 2500, -1, -1)];
    let (mut a, mut b) = (engine(), engine());
    feed(&mut a, &records[..4]);
    feed(&mut b, &records);
    let mut t = 500.0;
    for (k, cut) in [(5, 700.0), (6, 2500.0)] {
        while t < cut {
            a.step(t);
            t += 16.7;
        }
        feed(&mut a, &records[k - 1..k]);
    }
    while t < 7000.0 {
        a.step(t);
        t += 16.7;
    }
    for t in [7000.0, 7333.0] {
        assert_eq!(frame(&mut a, t), frame(&mut b, t));
    }
}

#[test]
fn decor_stands_clear_of_every_place_an_agent_stands_and_no_tree_is_on_a_path() {
    // the places an agent stands: every navigation node, the shared spots around stations and windows (a window's only for
    // the agents whose home is on its level: an idle agent goes to its own level's window), the side slots
    let mut spots: Vec<(u8, f32, f32)> = (0..NODES).map(|i| (NODE_LEVEL[i], node_pos(i)[0], node_pos(i)[2])).collect();
    for i in (N_STATION..N_STATION + STATIONS).chain(N_WINDOW..N_WINDOW + LEVELS) {
        let homed = HOME_LEVEL.iter().filter(|&&l| l == NODE_LEVEL[i]).count();
        for k in 0..if i < N_COUNTER { AGENTS } else { homed } {
            let [x, z] = share_at(i, k);
            spots.push((NODE_LEVEL[i], x, z));
        }
    }
    for a in 0..AGENTS {
        spots.push((HOME_LEVEL[a], DESK[a][0] + SIDE_SLOT[0], DESK[a][1] + SIDE_SLOT[1]));
    }
    let clear = |level: u8, x: f32, z: f32, what: &str| {
        for &(l, sx, sz) in &spots {
            let d = ((sx - x).powi(2) + (sz - z).powi(2)).sqrt();
            assert!(l != level || d >= 0.6, "{what} at level {level} [{x}, {z}] is {d} u from a spot at [{sx}, {sz}]");
        }
    };
    for p in PLANTS {
        clear(p[0] as u8, p[1], p[2], "a plant");
    }
    for (kind, level, x, z) in DECOR {
        clear(level, x, z, DECOR_KINDS[kind as usize]);
    }
    for p in PENDANTS.iter().filter(|p| p[0] == 5.0) {
        clear(5, p[1], p[2], "a deck lamp"); //                    the others hang from the ceiling
    }
    for a in 0..AGENTS {
        let (l, [x, z]) = (HOME_LEVEL[a] as f32, DESK[a]);
        assert!(RUGS.iter().any(|r| r[0] == l && r[1] < x && x < r[3] && r[2] < z && z < r[4]), "no rug under desk {a}");
    }
    // the site: no crown over a path, the plaza or the building (its plinth and the dimension strings), no lamp on one
    let footprint = [-0.6, -0.6, DIM_X + 2.0 * DIM_STEP + 0.4, DEPTH + 0.6];
    let keep_out: Vec<[f32; 4]> = PATHS.iter().copied().chain([PLAZA, footprint]).collect();
    let outside = |x: f32, z: f32, margin: f32| keep_out.iter().all(|r| {
        x < r[0] - margin || x > r[2] + margin || z < r[1] - margin || z > r[3] + margin
    });
    for [x, z, s] in TREES {
        assert!(outside(x, z, 0.7 * s), "a tree at [{x}, {z}]");
    }
    for [x, z] in BOLLARDS {
        assert!(outside(x, z, 0.2), "a bollard at [{x}, {z}]");
    }
}

#[test]
fn shortest_paths_take_the_lift_between_levels() {
    let e = engine();
    let path = e.path(N_DESK + 6, N_DESK + 4);
    assert_eq!(path, vec![N_DESK + 6, N_HATCH + 5, N_LIFT + 5, N_LIFT + 4, N_LIFT + 3, N_HATCH + 3, N_DESK + 4]);
    assert_eq!(e.path(N_DESK + 3, N_DESK + 4), vec![N_DESK + 3, N_DESK + 4]);
}

/// Every place agent `a` can stand alone, as the presence that puts it there: its desk, its level's window, the counter, and
/// each station but the ledger (whose place is the riser outside the glass).
fn places(a: usize, at: i32, since: i32) -> Vec<R> {
    let mut v = vec![presence(at, a, S_THINKING, since, -1, -1), presence(at, a, S_IDLE, since, -1, -1),
        presence(at, a, S_WAITING_OWNER, since, -1, TARGET_STATION + ST_OWNER as i32)];
    v.extend((0..STATIONS).filter(|&s| s != ST_LEDGER as usize).map(|s| presence(at, a, S_WORKING, since, s as i32, -1)));
    v
}

#[test]
fn no_walk_crosses_a_desk_top_or_a_freestanding_prop() {
    // the art brief's footprints (section 4.2) as [level, x0, z0, x1, z1], at depth 9 (the brief's were at 6; z times 1.5):
    // the desk tops at z 6.525..7.425 (the intake's 1.8
    // wide, the others 1.4; the critic's dais is a low step), the pegboard, the kernel rack (0.4 deep: the brief gives no
    // depth) and the You counter
    let mut boxes: Vec<[f32; 5]> = (0..AGENTS - 1)
        .map(|a| {
            let w = if a == 0 { 0.9 } else { 0.7 };
            [HOME_LEVEL[a] as f32, DESK[a][0] - w, 6.525, DESK[a][0] + w, 7.425]
        })
        .collect();
    boxes.extend([[1.0, 0.0, 6.975, 6.0, 7.125], [3.0, 6.2, 6.45, 8.8, 7.05], [0.0, 9.4, 7.275, 12.6, 8.175]]);
    // each agent alone, from each of its places to each other one
    for a in 0..AGENTS {
        let (from, to) = (places(a, 0, NEVER), places(a, 1000, 1000));
        for i in 0..from.len() {
            for j in (0..to.len()).filter(|&j| j != i) {
                let mut e = engine();
                feed(&mut e, &[reset(0), from[i], to[j]]);
                for t in (1000..5100).step_by(10) {
                    let p = e.position(a, t as f64);
                    let level = (p[1] / LEVEL_H).round();
                    for b in &boxes {
                        assert!(b[0] != level || p[0] <= b[1] || p[0] >= b[3] || p[2] <= b[2] || p[2] >= b[4],
                                "agent {a}, place {i} to {j}: at {p:?} at t {t}, inside {b:?}");
                    }
                }
            }
        }
    }
}

#[test]
fn a_walk_eases_its_step_in_and_out_and_stands_still_in_the_lift() {
    // no step pops in or out: through a walk on one floor (the analyst, desk to window) and one by the lift (the critic,
    // REVIEW to BENCH), the roll and the left arm move under 0.01 and 0.04 rad per 4 ms frame (the eased step alone moves
    // them at most 0.005 and 0.027); riding the shaft the figure neither rolls nor swings its arms
    let cases = [(4, presence(0, 4, S_QUEUED, NEVER, -1, -1), presence(2000, 4, S_IDLE, 2000, -1, -1)),
        (6, presence(0, 6, S_IDLE, NEVER, -1, -1), presence(2000, 6, S_REVIEWING, 2000, -1, 4))];
    for (a, first, then) in cases {
        let mut e = engine();
        feed(&mut e, &[reset(0), first, then]);
        let (mut t, mut last, mut rode) = (2000.0, None::<(f32, f32)>, false);
        while t < 6500.0 {
            e.step(t);
            let (r, arm) = (roll(&e, a), arm_angle(&e, a, 0));
            if let Some((r0, arm0)) = last {
                assert!((r - r0).abs() < 0.01 && (arm - arm0).abs() < 0.04, "agent {a} at t {t}: roll {r0} to {r}, arm {arm0} to {arm}");
            }
            last = Some((r, arm));
            let p = e.position(a, t);
            let between = (p[1] / LEVEL_H - (p[1] / LEVEL_H).round()).abs() > 1e-3;
            if (p[0] - LIFT_X).abs() < 1e-3 && between {
                rode = true;
                assert!(r.abs() < 1e-6 && (arm + 0.3).abs() < 1e-4, "riding at t {t}: roll {r}, arm {arm}");
            }
            t += 4.0;
        }
        assert_eq!(rode, a == 6);
    }
}

#[test]
fn seven_agents_at_one_station_stand_clear_of_its_prop_and_inside_the_glass() {
    // the door's and the ledger's use spot is the prop itself (the doorway, the riser)
    for s in (0..STATIONS).filter(|&s| STATION_USE[s] != STATION_POS[s]) {
        let mut e = engine();
        let mut records = vec![reset(0)];
        records.extend((0..AGENTS).map(|a| presence(0, a, S_WORKING, NEVER, s as i32, -1)));
        feed(&mut e, &records);
        let prop = STATION_PROP[s];
        for a in 0..AGENTS {
            let (p, level) = e.destination(a);
            let gap = ((p[0] - prop[0]).powi(2) + (p[2] - prop[2]).powi(2)).sqrt();
            assert!(level == STATION_LEVEL[s] && gap >= 0.6 && p[2] > 0.0 && p[2] < DEPTH,
                    "{}: sharer {a} at {p:?} is {gap} u from the prop", STATION_NAMES[s]);
        }
    }
}

#[test]
fn a_seat_blend_keeps_the_animating_bit_until_it_settles() {
    // the analyst walks home from its window and sits (waiting: seated, no loop to keep frames coming); scene.js asks for
    // the next frame only while the bit is set, so a sit without it would freeze half way down
    let mut w = engine();
    feed(&mut w, &[reset(0), presence(0, 4, S_IDLE, NEVER, -1, -1), presence(1000, 4, S_WAITING, 1000, -1, -1)]);
    let desk = node_pos(N_DESK + 4);
    let arrive = (1000..6000).map(|t| t as f64).find(|&t| w.position(4, t) == desk).expect("it arrives");
    assert!(arrive > 1300.0, "the pose blend is over before it sits");
    assert_ne!(w.step(arrive + 150.0) & (1 << DIRTY_ANIMATING), 0, "sitting down");
    assert_eq!(w.step(arrive + 320.0) & (1 << DIRTY_ANIMATING), 0, "seated");
}

#[test]
fn every_desk_station_spot_rug_and_plant_is_inside_the_floor_plate() {
    // the floor plate runs x 0..FLOOR_X and z 0..DEPTH (the back wall to the glass); the shaft, the chute, the riser and the
    // dimension strings sit outside it in x
    let inside = |x: f32, z: f32| (0.0..=FLOOR_X).contains(&x) && (0.0..=DEPTH).contains(&z);
    for a in 0..AGENTS {
        assert!(inside(DESK[a][0], DESK[a][1]), "desk {a} at {:?}", DESK[a]);
    }
    for s in (0..STATIONS).filter(|&s| s != ST_LEDGER as usize) {
        assert!(inside(STATION_POS[s][0], STATION_POS[s][1]) && inside(STATION_USE[s][0], STATION_USE[s][1]),
                "{}", STATION_NAMES[s]);
    }
    for p in COUNTER.iter().chain(QUEUE.iter()).chain(WINDOW.iter()) {
        assert!(inside(p[0], p[1]), "a counter, queue or window spot at {p:?}");
    }
    for r in RUGS {
        assert!(inside(r[1], r[2]) && inside(r[3], r[4]), "a rug at {r:?}");
    }
    for p in PLANTS {
        assert!(inside(p[1], p[2]), "a plant at {p:?}");
    }
}

#[test]
fn walks_go_by_the_aisle_and_keep_clear_of_a_seat_and_a_side_slot() {
    // the analyst seated at its desk, the critic comes down to its side slot; then the analyst leaves for the kernels,
    // past the critic
    let mut e = engine();
    feed(&mut e, &[reset(0), presence(0, 4, S_THINKING, NEVER, -1, -1), presence(0, 6, S_IDLE, NEVER, -1, -1),
        presence(1000, 6, S_REVIEWING, 1000, -1, 4)]);
    let seat = node_pos(N_DESK + 4);
    let side = [seat[0] + SIDE_SLOT[0], seat[1], seat[2] + SIDE_SLOT[1]];
    for t in (1000..6000).step_by(10) {
        let p = e.position(6, t as f64);
        let d = ((p[0] - seat[0]).powi(2) + (p[2] - seat[2]).powi(2)).sqrt();
        assert!((p[1] - seat[1]).abs() > 0.1 || d >= 1.2, "the critic at {p:?} at t {t}, {d} u from the analyst's seat");
        if (p[1] - seat[1]).abs() < 0.1 && p[2] > AISLE_Z + 0.01 {
            assert!((p[0] - side[0]).abs() < 1e-4, "the critic at {p:?} at t {t}: not straight from the aisle");
        }
    }
    assert_eq!(e.position(6, 6000.0), side);
    feed(&mut e, &[presence(7000, 4, S_WORKING, 7000, ST_KERNELS as i32, -1)]);
    let mut aisle = false;
    for t in (7000..12000).step_by(10) {
        let p = e.position(4, t as f64);
        aisle |= p[2] <= AISLE_Z + 0.01;
        assert!(aisle || (p[0] - seat[0]).abs() < 1e-4, "the analyst at {p:?} at t {t}: not straight back to the aisle");
        let d = ((p[0] - side[0]).powi(2) + (p[2] - side[2]).powi(2)).sqrt();
        assert!((p[1] - seat[1]).abs() > 0.1 || d >= 1.2, "the analyst at {p:?} at t {t} passes {d} u from the critic");
    }
    assert!(aisle, "it reaches the aisle");
}

/// A seeded random place for agent `a` at `at`: its desk (thinking or blocked), its level's window (idle), the You counter
/// or its queue (waiting_owner), a station agents work at (working), or, for the critic, the side slot of another's desk.
fn random_presence(seed: &mut u64, a: usize, at: i32, since: i32, users: &mut [usize; STATIONS]) -> R {
    loop {
        *seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        let k = (*seed >> 33) as usize % 7;
        let pick = (*seed >> 45) as usize;
        return match k {
            0 => presence(at, a, S_THINKING, since, -1, -1),
            1 => presence(at, a, S_BLOCKED, since, -1, -1),
            2 => presence(at, a, S_IDLE, since, -1, -1),
            3 => presence(at, a, S_WAITING_OWNER, since, -1, TARGET_STATION + ST_OWNER as i32),
            4 if a == 6 => presence(at, a, S_REVIEWING, since, -1, (pick % 6) as i32),
            _ => {
                // a station but the ledger (the riser outside the glass), the owner's (the counter's slots), the door and the
                // outbox (no tool sends an agent to either: the door's sharers stand in one row through the doorway, the
                // outbox's spot is under the hopper's lid 0.9 u off the aisle); three users at most: a fourth stands in the aisle
                let s = pick % STATIONS;
                if [ST_DOOR, ST_LEDGER, ST_OWNER, ST_OUTBOX].contains(&(s as u8)) || users[s] == 3 {
                    continue;
                }
                users[s] += 1;
                presence(at, a, S_WORKING, since, s as i32, -1)
            }
        };
    }
}

/// The furniture a bot's body never enters, as [level, x0, z0, x1, z1], from gl.js's recipes (extents copied: update them
/// with gl.js): the desk tops and their side panels (DESK_AHEAD 0.3 ahead of the spot), the critic's lectern, each desk's
/// chair parked 1.2 u right of it (PARK, CHAIR), the station props (pegboard, kernel rack, the You counter, the outbox's
/// hopper, the vault's bookcases, the ARGUS sign and its front stand, the clock), the decor (layout.rs DECOR and gl.js's
/// own: benches, plan chests, bookcases, the lab bench, the fume hood, the page presses, BENCH's gas cylinders, REVIEW's
/// umbrella tables) and the plants (their crowns, 0.35 u a unit of scale).
fn footprints() -> Vec<[f32; 5]> {
    let mut boxes: Vec<[f32; 5]> = Vec::new();
    for a in 0..AGENTS {
        let (l, [x, z]) = (HOME_LEVEL[a] as f32, DESK[a]);
        if a == 6 {
            boxes.push([l, x - 0.3, z + 1.0, x + 0.3, z + 1.3]);
        } else {
            let w = if a == 0 { 0.94 } else { 0.74 };
            boxes.push([l, x - w, z + 0.75, x + w, z + 1.35]);
        }
        boxes.push([l, x + 0.9, z - 0.18, x + 1.5, z + 0.7]);
    }
    let at = |s: u8| STATION_POS[s as usize];
    let (dag, rack, owner, hopper) = (at(ST_DAG_BOARD), at(ST_KERNELS), at(ST_OWNER), at(ST_OUTBOX));
    let (vault, sign, clock) = (at(ST_VAULT), at(ST_WINDOW), at(ST_CLOCK));
    boxes.extend([[1.0, dag[0] - 3.05, dag[1] - 0.25, dag[0] + 3.05, dag[1] + 0.05],
        [3.0, rack[0] - 1.34, rack[1] - 0.22, rack[0] + 1.34, rack[1] + 0.22], [0.0, 9.1, owner[1] - 0.3, 12.9, owner[1] + 0.4],
        [4.0, hopper[0] - 0.5, hopper[1] - 0.5, hopper[0] + 0.5, hopper[1] + 0.5],
        [2.0, vault[0] - 1.9, 0.0, vault[0] + 1.9, 0.5], [2.0, sign[0] - 1.1, 0.0, sign[0] + 1.1, 0.06],
        [2.0, sign[0] - 0.8, 7.9, sign[0] + 0.8, 8.01], [5.0, clock[0] - 0.35, clock[1] - 0.05, clock[0] + 0.35, clock[1] + 0.15]]);
    // gl.js's own decor beside layout.rs DECOR, then BENCH's gas cylinders and REVIEW's two umbrella tables
    let extra: [(u8, u8, f32, f32); 8] = [(0, 2, 2.1, 7.725), (0, 1, 7.3, 7.8), (1, 1, 11.8, 7.575), (5, 4, 11.0, 7.5),
        (2, 4, 11.0, 0.0), (2, 1, 9.0, 0.0), (1, 3, 5.0, 2.7), (1, 3, 10.2, 2.7)];
    for (kind, l, x, z) in DECOR.iter().copied().chain(extra) {
        let l = l as f32;
        boxes.push(match kind {
            0 | 6 => [l, x - 0.9, z - 0.27, x + 0.9, z + 0.25],
            1 => [l, x - 0.8, z - 0.45, x + 0.8, z + 0.47],
            2 => [l, x - 2.0, 0.0, x + 2.0, 0.5],
            3 => [l, 0.95, 0.02, 15.05, 0.8],
            4 => [l, x - 0.9, z - 0.45, x + 0.9, z + 0.47],
            _ => [l, x - 1.55, z - 0.45, x + 1.55, z + 0.45],
        });
    }
    boxes.extend([[3.0, 5.17, 8.045, 5.75, 8.305], [5.0, 4.67, 7.35, 6.53, 8.25], [5.0, 12.67, 1.65, 14.53, 2.55]]);
    let more: [[f32; 4]; 11] = [[0.0, 8.3, 8.25, 0.75], [0.0, 8.75, 7.725, 0.55], [0.0, 13.4, 8.25, 0.8], [1.0, 15.3, 8.1, 0.9],
        [1.0, 5.4, 8.325, 0.7], [3.0, 10.0, 8.25, 0.85], [4.0, 5.0, 8.25, 0.85], [4.0, 13.0, 8.4, 0.7], [5.0, 3.2, 8.4, 0.7],
        [5.0, 7.8, 8.4, 0.7], [5.0, 11.4, 8.4, 0.7]];
    for [l, x, z, k] in PLANTS.iter().copied().chain(more) {
        let r = 0.35 * k;
        boxes.push([l, x - r, z - r, x + r, z + r]);
    }
    boxes
}

/// How far a body (centre) at x, between z0 and z1, comes to the box b across the floor.
fn to_box(x: f32, z0: f32, z1: f32, b: &[f32; 5]) -> f32 {
    let dx = (b[1] - x).max(x - b[3]).max(0.0);
    let dz = (b[2] - z0.max(z1)).max(z0.min(z1) - b[4]).max(0.0);
    (dx * dx + dz * dz).sqrt()
}

#[test]
fn every_place_and_its_way_in_from_the_aisle_keep_a_body_off_the_furniture() {
    // every place an agent stands (desks, station spots and their first three sharers, the counter, the queue, each level's
    // window and the idle agents homed there beside it, the side slots), and the way it is reached: straight in from the
    // aisle at its x (the engine's by_aisle); a body (BODY_R) clears every footprint but the agent's own parked chair
    let mut spots: Vec<(u8, f32, f32, Option<usize>)> = Vec::new();
    for a in 0..AGENTS {
        spots.push((HOME_LEVEL[a], DESK[a][0], DESK[a][1], Some(a)));
        spots.push((HOME_LEVEL[a], DESK[a][0] + SIDE_SLOT[0], DESK[a][1] + SIDE_SLOT[1], None));
    }
    for s in (0..STATIONS).filter(|&s| s != ST_LEDGER as usize) {
        for k in 0..3 {
            let [x, z] = share_at(N_STATION + s, k);
            spots.push((STATION_LEVEL[s], x, z, None));
        }
    }
    for l in 0..LEVELS {
        for k in 0..HOME_LEVEL.iter().filter(|&&h| h as usize == l).count() {
            let [x, z] = share_at(N_WINDOW + l, k);
            spots.push((l as u8, x, z, None));
        }
    }
    for p in COUNTER.iter().chain(QUEUE.iter()) {
        spots.push((0, p[0], p[1], None));
    }
    let boxes = footprints();
    let mut bad = Vec::new();
    for (l, x, z, own) in spots {
        for (i, b) in boxes.iter().enumerate() {
            let d = to_box(x, AISLE_Z, z, b);
            let own_chair = i < 2 * AGENTS && i % 2 == 1 && own == Some(i / 2);
            if b[0] == l as f32 && !own_chair && d < BODY_R {
                bad.push(format!("level {l}: the place [{x}, {z}] or its way in is {d} u from {b:?}"));
            }
        }
    }
    assert!(bad.is_empty(), "{}", bad.join("
"));
}

/// The spot of the `k`th agent sharing node `i` (a station's or a window's), as the engine places it.
fn share_at(i: usize, k: usize) -> [f32; 2] {
    let ([side, back], f, p) = (share(i, k), node_face(i), node_pos(i));
    [p[0] + side * f[1] - back * f[0], p[2] - side * f[0] - back * f[1]]
}

/// The closest two bots whose bodies overlap in height come across the floor over [from, to) (5 ms samples), with the
/// instant, the pair and whether each is moving there; and it asserts no bot's body enters `footprints` (but its own parked
/// chair, which it never reaches).
fn closest(e: &Engine, from: i32, to: i32) -> (f32, f64, usize, usize, bool, bool) {
    let boxes = footprints();
    let mut out = (f32::INFINITY, 0.0, 0, 0, false, false);
    for t in (from..to).step_by(5) {
        let t = t as f64;
        let p: Vec<[f32; 3]> = (0..AGENTS).map(|a| e.position(a, t)).collect();
        for (a, q) in p.iter().enumerate() {
            let level = (q[1] / LEVEL_H).round();
            for (i, b) in boxes.iter().enumerate() {
                let d = to_box(q[0], q[2], q[2], b);
                assert!(b[0] != level || (q[1] / LEVEL_H - level).abs() > 1e-3 || i == 2 * a + 1 || d >= BODY_R,
                        "agent {a} at {q:?} at t {t}: its body is {d} u from {b:?}");
            }
        }
        for a in 0..AGENTS {
            for b in a + 1..AGENTS {
                let d = ((p[a][0] - p[b][0]).powi(2) + (p[a][2] - p[b][2]).powi(2)).sqrt();
                if (p[a][1] - p[b][1]).abs() < BOT_H && d < out.0 {
                    let moving = |c: usize| e.position(c, t - 5.0) != p[c] || e.position(c, t + 5.0) != p[c];
                    out = (d, t, a, b, moving(a), moving(b));
                }
            }
        }
    }
    out
}

#[test]
fn walking_bots_keep_clear_of_each_other() {
    // seeded cases: seven agents placed at random, then a wave of moves together at 1000 (agents 0 and 1 and a seeded
    // few), then a second at a seeded instant that re-routes some mid-walk: the same floor both ways, down and up the
    // shaft together, to the counter and its queue, past agents standing at their places
    let mut seed = 0x5eed_u64;
    let mut bad = Vec::new();
    for case in 0..400 {
        let mut e = engine();
        let mut records = vec![reset(0)];
        let mut users = [0usize; STATIONS]; //               counted over every wave: a station never has a fourth user
        for a in 0..AGENTS {
            records.push(random_presence(&mut seed, a, 0, NEVER, &mut users));
        }
        assert_eq!(feed(&mut e, &records), 0);
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        let second = 1000 + ((seed >> 40) % 3000) as i32;
        let waves = [(1000, (seed >> 20) as u32 | 0b11, second), (second, (seed >> 50) as u32, 20000)];
        let mut now: Vec<R> = records[1..].to_vec();
        for (at, mask, until) in waves {
            // an agent that stays in its state keeps its since (the instant it entered it), as the projector sends it
            let wave: Vec<R> = (0..AGENTS)
                .filter(|a| mask & (1 << a) != 0)
                .map(|a| {
                    let mut x = random_presence(&mut seed, a, at, at, &mut users);
                    if x[3] == now[a][3] && x[6] == now[a][6] && x[7] == now[a][7] {
                        x[4] = now[a][4];
                    }
                    now[a] = x;
                    x
                })
                .collect();
            assert_eq!(feed(&mut e, &wave), 0, "case {case}: {wave:?}");
            let c = closest(&e, at, until);
            if c.0 < WALK_CLEAR {
                bad.push((case, c, e.position(c.2, c.1), e.position(c.3, c.1)));
            }
        }
    }
    for x in &bad {
        println!("{x:?}");
    }
    assert!(bad.is_empty(), "{} waves of 800 bring two bots closer than {WALK_CLEAR} u", bad.len());
}
