// Written by scripts/studio/build_engine.py (ADR-0017 Decision 3); do not edit. The one place the client learns the
// module's path (url is relative to this file); engine.js checks the fetched bytes' length and SHA-256 against
// these before it instantiates anything.
export const WASM = Object.freeze({ url: "../vendor/dsa-engine@36b4e6b4/engine.wasm", sha256: "36b4e6b4eef9cf50de4d2dff31439deae7e3f3821491ee1379c7c92a4afbad07", bytes: 33218 });
