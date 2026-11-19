//! The engine's arithmetic (ADR-0017 Decision 4; docs/contracts/M7.md section 30.4's Determinism): + - * / and a correctly
//! rounded sqrt only, so the native build and the module give the same bits. sqrt is std's `f32::sqrt` natively and the
//! `sqrtf` declaration in the module, which compiler-builtins resolves inside it (no import); sin and cos are this file's
//! own polynomials; floor is an integer cast. Times stay in f64 ms until a difference is taken.

#[cfg(target_arch = "wasm32")]
unsafe extern "C" {
    fn sqrtf(x: f32) -> f32;
}

#[cfg(target_arch = "wasm32")]
pub fn sqrt(x: f32) -> f32 {
    // SAFETY: compiler-builtins defines sqrtf inside the module; it reads only its argument.
    unsafe { sqrtf(x) }
}

#[cfg(not(target_arch = "wasm32"))]
pub fn sqrt(x: f32) -> f32 {
    x.sqrt()
}

pub const PI: f32 = core::f32::consts::PI;
pub const TAU: f32 = core::f32::consts::TAU;
pub const HALF_PI: f32 = core::f32::consts::FRAC_PI_2;

pub fn abs(x: f32) -> f32 {
    if x < 0.0 { -x } else { x }
}

pub fn min(a: f32, b: f32) -> f32 {
    if b < a { b } else { a }
}

pub fn max(a: f32, b: f32) -> f32 {
    if b > a { b } else { a }
}

pub fn clamp01(x: f32) -> f32 {
    if x > 1.0 { 1.0 } else if x > 0.0 { x } else { 0.0 }
}

/// floor for |x| < 2^31.
pub fn floor(x: f32) -> f32 {
    let i = x as i32 as f32;
    if i > x { i - 1.0 } else { i }
}

/// floor in f64 for |x| < 2^63.
pub fn floor64(x: f64) -> f64 {
    let i = x as i64 as f64;
    if i > x { i - 1.0 } else { i }
}

/// The fraction of the way through the current period of `t_ms` (0..1), taken in f64 before it becomes an f32.
pub fn phase(t_ms: f64, period_ms: f64) -> f32 {
    let q = t_ms / period_ms;
    (q - floor64(q)) as f32
}

pub fn smoothstep(u: f32) -> f32 {
    let u = clamp01(u);
    u * u * (3.0 - 2.0 * u)
}

/// x reduced to [-pi, pi].
fn reduce(x: f32) -> f32 {
    x - floor(x / TAU + 0.5) * TAU
}

fn sin_poly(y: f32) -> f32 {
    let y2 = y * y;
    y * (1.0 + y2 * (-1.0 / 6.0 + y2 * (1.0 / 120.0 + y2 * (-1.0 / 5040.0 + y2 * (1.0 / 362_880.0
        + y2 * (-1.0 / 39_916_800.0))))))
}

fn cos_poly(y: f32) -> f32 {
    let y2 = y * y;
    1.0 + y2 * (-0.5 + y2 * (1.0 / 24.0 + y2 * (-1.0 / 720.0 + y2 * (1.0 / 40_320.0 + y2 * (-1.0 / 3_628_800.0
        + y2 * (1.0 / 479_001_600.0))))))
}

pub fn sin(x: f32) -> f32 {
    let y = reduce(x);
    if y > HALF_PI {
        sin_poly(PI - y)
    } else if y < -HALF_PI {
        sin_poly(-PI - y)
    } else {
        sin_poly(y)
    }
}

pub fn cos(x: f32) -> f32 {
    let y = abs(reduce(x));
    if y > HALF_PI { -cos_poly(PI - y) } else { cos_poly(y) }
}

pub fn deg(d: f32) -> f32 {
    d * (PI / 180.0)
}
