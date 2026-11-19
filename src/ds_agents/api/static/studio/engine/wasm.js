// Written by scripts/studio/build_engine.py (ADR-0017 Decision 3); do not edit. The one place the client learns the
// module's path (url is relative to this file); engine.js checks the fetched bytes' length and SHA-256 against
// these before it instantiates anything.
export const WASM = Object.freeze({ url: "../vendor/dsa-engine@9314462f/engine.wasm", sha256: "9314462f76fbee7bd9d4a413bd00046822d6b4f9b65405a5fb26a1f879736551", bytes: 30993 });
