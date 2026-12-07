// Written by scripts/studio/build_engine.py (ADR-0017 Decision 3); do not edit. The one place the client learns the
// module's path (url is relative to this file); engine.js checks the fetched bytes' length and SHA-256 against
// these before it instantiates anything.
export const WASM = Object.freeze({ url: "../vendor/dsa-engine@5890fc5a/engine.wasm", sha256: "5890fc5a26aa8bd6eed479140cbd719007115e763820c26726a52c4ab9a6535f", bytes: 33432 });
