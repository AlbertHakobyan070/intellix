// Written by scripts/studio/build_engine.py (ADR-0017 Decision 3); do not edit. The one place the client learns the
// module's path (url is relative to this file); engine.js checks the fetched bytes' length and SHA-256 against
// these before it instantiates anything.
export const WASM = Object.freeze({ url: "../vendor/dsa-engine@2c490f17/engine.wasm", sha256: "2c490f177c410804942def7aa487a999a537fb97b30d4cc5ff3226abfdfa4d41", bytes: 33218 });
