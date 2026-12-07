// Written by scripts/studio/build_engine.py (ADR-0017 Decision 3); do not edit. The one place the client learns the
// module's path (url is relative to this file); engine.js checks the fetched bytes' length and SHA-256 against
// these before it instantiates anything.
export const WASM = Object.freeze({ url: "../vendor/dsa-engine@b31524bf/engine.wasm", sha256: "b31524bfb2381b969a8b58dfb127274e697dde18d4c6cbdd353259b238addd64", bytes: 43032 });
