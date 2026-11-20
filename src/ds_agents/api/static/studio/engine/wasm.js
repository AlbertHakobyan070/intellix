// Written by scripts/studio/build_engine.py (ADR-0017 Decision 3); do not edit. The one place the client learns the
// module's path (url is relative to this file); engine.js checks the fetched bytes' length and SHA-256 against
// these before it instantiates anything.
export const WASM = Object.freeze({ url: "../vendor/dsa-engine@39b79f72/engine.wasm", sha256: "39b79f72305618a55c005be128467253b8e35c9c04ae77be45b21544813e2ac7", bytes: 33218 });
