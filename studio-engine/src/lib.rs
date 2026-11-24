//! DS Agents' studio engine (ADR-0017 Decision 2; docs/contracts/M7.md section 30.4, `abi.v1`), compiled to
//! `wasm32-unknown-unknown` with no imports and committed under `static/studio/vendor/dsa-engine@<sha8>/`.
//!
//! Contract:
//! - The exports below are section 30.4's table exactly, plain `extern "C"` over the module's linear memory: integer
//!   records in (8 x i32: op, at_ms, enum indices, cents, counts; never text), `f32` frame data out, laid out by `abi.js`.
//! - The module is single-threaded and owns one engine in a static arena; `unsafe` appears only in these exports, that
//!   static, and the one `sqrtf` declaration of `math`.
//! - `no_std` on wasm32 only, with its panic handler there, so the native build where `cargo test` runs has std.

#![cfg_attr(target_arch = "wasm32", no_std)]

pub mod abi;
pub mod engine;
pub mod layout;
pub mod math;

use engine::Engine;

#[cfg(target_arch = "wasm32")]
#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! {
    core::arch::wasm32::unreachable()
}

static mut ENGINE: Engine = Engine::ZERO;

fn engine() -> &'static mut Engine {
    // SAFETY: the module runs on one thread and every export takes this one reference for the length of its call.
    unsafe { &mut *(&raw mut ENGINE) }
}

/// Resets every arena; the ABI version, 1.
#[unsafe(no_mangle)]
pub extern "C" fn eng_init() -> u32 {
    engine().init()
}

/// The input buffer: `eng_in_cap()` records of 8 x i32.
#[unsafe(no_mangle)]
pub extern "C" fn eng_in_ptr() -> *mut i32 {
    engine().input_ptr()
}

#[unsafe(no_mangle)]
pub extern "C" fn eng_in_cap() -> u32 {
    abi::IN_CAP as u32
}

/// Applies the buffer's first `n` records in order: 0, or a negative code at the bad record (section 30.4).
#[unsafe(no_mangle)]
pub extern "C" fn eng_ingest(n: u32) -> i32 {
    engine().ingest(n)
}

#[unsafe(no_mangle)]
pub extern "C" fn eng_view(w_px: u32, h_px: u32, occl_bottom_px: u32, dpr_milli: u32) {
    engine().view(w_px, h_px, occl_bottom_px, dpr_milli)
}

#[unsafe(no_mangle)]
pub extern "C" fn eng_stop(kind: u32, idx: u32) {
    engine().stop(kind, idx)
}

#[unsafe(no_mangle)]
pub extern "C" fn eng_orbit(dx_milli: i32) {
    engine().orbit(dx_milli)
}

#[unsafe(no_mangle)]
pub extern "C" fn eng_motion(reduced: u32, tier: u32) {
    engine().motion(reduced, tier)
}

/// The frame at `t_ms` (ms after the scope's epoch); the dirty bits.
#[unsafe(no_mangle)]
pub extern "C" fn eng_step(t_ms: f64) -> u32 {
    engine().step(t_ms)
}

#[unsafe(no_mangle)]
pub extern "C" fn eng_out_ptr() -> *const f32 {
    engine().out().as_ptr()
}

/// The frame's length in f32 values.
#[unsafe(no_mangle)]
pub extern "C" fn eng_out_len() -> u32 {
    abi::OUT_LEN as u32
}

#[unsafe(no_mangle)]
pub extern "C" fn eng_ev_ptr() -> *const i32 {
    engine().events().as_ptr()
}

/// This step's events in i32 values, 4 per event.
#[unsafe(no_mangle)]
pub extern "C" fn eng_ev_len() -> u32 {
    engine().events().len() as u32
}
