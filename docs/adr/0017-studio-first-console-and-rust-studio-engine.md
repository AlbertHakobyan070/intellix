# ADR-0017: A studio-first console with its own identity, and a Rust studio engine compiled to WebAssembly

| | |
|---|---|
| Status | **Proposed 2026-11-19** by the architect, on the lead's binding calls of 2026-11-18 (made under the owner's delegation, on the owner's request quoted below). Accepted when the lead freezes `docs/contracts/M7.md` Revision 12 (§30); the owner reviews the console itself at L10 and L16 |
| Date | 2026-11-19 |
| Decides | (1) the console's information architecture and look, reversing PRD FR-53 ("ARGUS's look") and `contracts/M7.md` §6.3 to §6.5; (2) the first Rust component under ADR-0007; (3) a CSP change, which amends CONSENSUS **D21**'s "Three.js vendored and tree-shaken (CSP unchanged)", M7-D6, `contracts/M7.md` §2.3 and `AGENT_STUDIO.md:346-348` |
| Sources | the owner's words (below); `docs/CONSOLE_DESIGN.md`; `docs/contracts/M7.md` §2.3, §6, §9, §13, §14 and Revision 12 (§30); `docs/AGENT_STUDIO.md` §8, §11, §14a, §15 and §16 (its 2026-11-19 amendments); ADR-0007; `src/ds_agents/api/server.py:91-108`; `tests/api/test_static.py`; the probes listed under "Verified" |

## Context

**The owner, 2026-11-18 (verbatim):** "I thought there would be agents or the 3D live building with live stuff, and I
also thought that the ui layout and design would be more special to the project and not a copy of Argus telegram
mini-app design. I don't mind you spending up to 60% (+-5%) of the weekly tokens on this mini-app ui and the 3D stuff
(all using Rust+three.js (or something like that which will fit in perfectly); similar to this:
https://x.com/0xRafy/status/2117722379514200479 and similar to the other references I discussed/established with you).
Agent Studio artifact is also a resource you may check for anything useful. The spec/PRD/ADR/etc. should include more
solid context for what we need."

**What was built** (deployed, DECISIONS L-138): M7-1's server and sessions with the CSP of `contracts/M7.md` §2.3
(`server.py:91-100`); M7-1b's Markdown renderer; M7-2a's core routes; M7-3's live streams (`api/sse.py`,
`static/stream.js`); M7-4's shell (`static/index.html`, `app.js`, `api.js`, `auth.js`, `app.css`, `views/common.js`, the
vendored arsenal kit); M7-7's deploy wiring; M7-8's presence projector (`studio/models.py`, `projector.py`, `service.py`).
No view module exists, so every route answers "This screen is not available yet" (`static/app.js:236-238`). The shell is
a port of the ARGUS console (`index.html:8`, `app.js:1-2`), and the contract made the Studio a lazy, optional add-on
(M7-10 at cut line 5, `contracts/M7.md:2789`; §6.5's "Studio not available yet").

**Constraints that applied until now:**

- ADR-0007 keeps the console in JavaScript and lists WebAssembly in the Mini App as a candidate "only if profiling shows
  JS too slow; the CSP must then allow `'wasm-unsafe-eval'` (an ADR)" (ADR-0007:53). Its consequences say "Nothing in
  M0–M9 is written in Rust" (ADR-0007:71).
- The CSP's `script-src` is `'self' https://telegram.org/js/telegram-web-app.js` (`server.py:94`): WebAssembly cannot be
  compiled at all on the page (MDN: without `'unsafe-eval'` or `'wasm-unsafe-eval'` in `script-src`, "WebAssembly is
  blocked from loading and executing on the page").
- CONSENSUS D21 fixes the studio as a deterministic projection, three.js vendored and tree-shaken with "CSP unchanged", a
  procedural low-poly cast, one WebGL context, quality tiers, a 2D fallback and reduced motion.
- `tests/api/test_static.py` admits only `.woff2` binaries (`:42`, `:134-137`) and only the kit's two scripts outside
  app JS (`:337-342`).

## Decision

**1. The console is studio-first, with its own identity.** `#/` is the live building ("Assay House",
`docs/CONSOLE_DESIGN.md` §2): a six-level lab in section with all seven agents, the KPI strip, and a sheet (phone) or
rails (wide) for Waiting, Activity and Runs. Floor and agent stops are routes of the same view, so one WebGL context
serves the whole session. The lists and forms (New, Runs, Projects, Cookbooks, Recipes, Engines, Ops, Settings) are
secondary screens behind the Library menu. Two new themes, `lab-night` and `lab-day`, become the defaults; the kit's
`ledger`, `dark` and the Noetrix themes stay selectable. The shell's machinery (router, auth, api, stream, the kit's
components) stays; its ARGUS look goes. Every guarantee of the studio stays: a projection only, no invented activity,
every number from a served field, notes withheld under `local_only`, not a control surface.

**2. The studio engine is Rust, compiled to `wasm32-unknown-unknown`; three.js renders.**

- **Where:** a top-level crate `studio-engine/` (`Cargo.toml`, `Cargo.lock`, `src/`, `tests/`).
  `#![cfg_attr(target_arch = "wasm32", no_std)]` with its `#[panic_handler]` on wasm32 only, so the native build, where
  the tests run (unit and integration), has std and no second panic handler; **zero dependencies** (dev-dependencies
  included) and no `build.rs`, each tested (Decision 3), `crate-type = ["cdylib", "rlib"]` (the rlib for `tests/*.rs`),
  release profile `opt-level = "z"`, `lto = true`, `panic = "abort"`, `codegen-units = 1`, `strip = true`.
- **ABI:** plain `extern "C"` exports over linear memory, no `wasm-bindgen`, **no imports**: the module is instantiated
  with an empty import object, so it can only compute over its own memory. Integer records in (8 × i32: op, time,
  enum indices, cents, counts), `f32` frame data out (instance matrices, label anchors, the camera, level lights and
  counts). **No text enters the module.** The exports, records and output layout are `contracts/M7.md` §30.4.
- **What it owns:** the building's layout (it generates `layout.js` and `abi.js`, and its tests fail when the committed
  copies differ), the navigation graph and shortest paths, the state-to-place rules, walks, lift rides, transients,
  poses, the camera stops and the projection of anchors. **The frame is a pure function of the records ingested and
  the instant `t`** (closed-form motion from each record's own time, smoothstep blends, the crate's own polynomial
  `sin`; arithmetic limited to + − × ÷ and correctly rounded `sqrt`, Decision 4), so the frame rate never changes it and
  a replay is exact.
- **three.js 0.186.1** stays the renderer (WebGL2), tree-shaken with esbuild 0.28.2 to one ES module of 23 exports under
  `static/studio/vendor/three@0.186.1/`; it holds no logic.
- **The toolchain pin:** Rust **1.100.0** (rustc 0ef1bc386 2026-11-09, cargo 3acc79c0c 2026-11-05) with the
  `wasm32-unknown-unknown` target, installed at `A:/DS_Agents/tools/rust` (`RUSTUP_HOME=A:/DS_Agents/tools/rust/rustup`,
  `CARGO_HOME=A:/DS_Agents/tools/rust/cargo`, not on PATH; GNU host `x86_64-pc-windows-gnu`). It is installed as
  rustup's `stable` toolchain, so the crate carries **no `rust-toolchain.toml`** (a channel of `1.100.0` would make
  rustup try a download); the build script and the rebuild test refuse any `rustc --version` other than exactly
  `rustc 1.100.0 (0ef1bc386 2026-11-09)` and any `cargo --version` other than exactly `cargo 1.100.0 (3acc79c0c
  2026-11-05)` (a prefix check would pass a `1.100.0-beta` or `-nightly`), and the MANIFEST records both strings.

**3. The `.wasm` is built reproducibly and committed; the image needs no Rust.**

- **Recipe:** `scripts/studio/build_engine.py` (Python, the repository's language) runs
  `cargo build --release --frozen --target wasm32-unknown-unknown` with its working directory `studio-engine/` and an
  environment that is the caller's minus every variable whose name starts with `RUST` or `CARGO`, but `RUSTUP_HOME` and
  `CARGO_HOME` (removed, never set to `""`). The stack flag `-C link-arg=-zstack-size=65536` lives in the crate's
  `.cargo/config.toml` (`[target.wasm32-unknown-unknown] rustflags`), and both conditions are load-bearing, measured on
  cargo 1.100.0 (Verified): cargo reads `.cargo/config.toml` from its working directory upward, not from the manifest's
  folder, and a `RUSTFLAGS` that is set, even to `""`, overrides the config's `rustflags`. Either slip drops the flag
  silently (2 memory pages become 17). The script writes
  `src/ds_agents/api/static/studio/vendor/dsa-engine@<sha8>/engine.wasm` and its `MANIFEST.json` (`sha256`, `bytes`,
  `rustc`, `cargo`, the flags, and `source_sha256`: the digest of the crate's tracked files, listed in order), where
  `<sha8>` is the first 8 hex digits of the wasm's sha256. It removes older `dsa-engine@*` directories and writes
  `static/studio/engine/wasm.js` (`export const WASM = {url, sha256, bytes}`), the one place the client learns the path.
  The directory name changes with the content, so `server._VENDOR` (`server.py:108`) answers it `immutable`.
- **Checked in:** the `.wasm` (≤ 64 KB), its MANIFEST and `wasm.js`. Python's hermetic suite checks, with no Rust
  installed (`tests/studio/test_engine_wasm.py`): the bytes' sha256 equals the MANIFEST's, the directory's `<sha8>` equals
  it, the magic is `\0asm`, the import section is empty, the memory's initial size is below 17 pages (a dropped stack flag
  fails), the size is within budget, `source_sha256` equals the digest of the crate's files now (a source change without
  a rebuild fails), and the MANIFEST and the bundle's `README.md` match none of `tests/api/test_static.py`'s `SECRETS`.
  **The crate has no dependency** (`test_engine_crate_has_no_dependencies`, stdlib `tomllib`): `Cargo.lock` lists exactly
  one `[[package]]`, the crate itself, with no `source` key; `Cargo.toml` has no `dependencies`, `dev-dependencies`,
  `build-dependencies`, `target.*.dependencies`, `patch`, `replace` or `package.build` key; no `studio-engine/build.rs`
  exists. A path dependency or a build script would otherwise still build `--offline`.
- **Reproducibility, the source-to-binary proof:** the checks above compare the module only with its own MANIFEST, which
  the same script writes, so a hand-edited module with a matching MANIFEST passes them. The proof is the rebuild:
  `tests/studio/test_engine_cargo.py` takes cargo from `DSA_CARGO`, else `shutil.which("cargo")`, rebuilds by the
  recipe's rules (the same working directory, environment and exact versions) into a temporary target directory, and
  compares the bytes with the committed file. Without cargo it skips with that reason; with `DSA_REQUIRE_CARGO=1` the skip
  is a failure. The lead's merge run and every review run set `DSA_CARGO` and `DSA_REQUIRE_CARGO=1` whenever the diff
  touches `studio-engine/` or a `dsa-engine@` directory (`contracts/M7.md` §30.6). Verified on a probe crate (below):
  byte-identical across two target directories and two source paths.

**4. Tests run with cargo; without it they skip, unless the run requires cargo.**
`cargo test --manifest-path studio-engine/Cargo.toml` runs the engine's unit tests and the golden frame hashes natively.
`sqrt` is std's `f32::sqrt` in the native build. In the module it is `unsafe extern "C" { fn sqrtf(x: f32) -> f32; }`,
which compiler-builtins resolves inside the module (the import section stays empty): on 1.100.0
`core::arch::wasm32::f32_sqrt` is unstable (E0658, `wasm_numeric_instr`) and no_std has no `f32::sqrt` (E0599). Both
give the correctly rounded result (equal to `Math.fround(Math.sqrt(x))` on 200,000 inputs, Verified), and that
declaration is the crate's one `unsafe` outside the ABI's exports and the static arenas. The Python suite wraps cargo:
`tests/studio/test_engine_cargo.py` runs it when `DSA_CARGO` or `shutil.which("cargo")` finds it, skips with that reason
otherwise, and fails instead of skipping under `DSA_REQUIRE_CARGO=1` (Decision 3); `tests/studio/test_engine_wasm.py`
runs the committed `.wasm` under node (skipped without node, as
`tests/api/test_static.py:493` already does) and compares its frame hashes and the JavaScript encoder's records with the
golden `contracts/golden/studio_engine_frames.v1.json`. One golden, three readers (JavaScript encoder, native Rust, the
committed wasm): drift between them fails a test.

**5. The CSP gains exactly one keyword.** `script-src 'self' 'wasm-unsafe-eval' https://telegram.org/js/telegram-web-app.js`;
the other seven directives are unchanged, and `'unsafe-eval'` and `'unsafe-inline'` stay absent. `server.CSP`
(`server.py:92-100`) and §2.3 change together.

## Security notes

- **What the keyword grants.** `'wasm-unsafe-eval'` allows WebAssembly compilation and instantiation and nothing else;
  `'unsafe-eval'`, which would also allow `eval` and `new Function`, stays absent and is tested absent (MDN,
  `script-src`, read 2026-11-19: "`'wasm-unsafe-eval'` … is more specific than `'unsafe-eval'` which permits both
  compilation (and instantiation) of WebAssembly and, for example, the use of the `eval` operation"; `'unsafe-eval'`
  would override it).
- **Who could use it.** Only scripts the page already runs: `'self'` and the one Telegram file. An attacker who could
  run script on the page could already do anything the page can; WebAssembly adds computation, not a capability, since a
  module reaches nothing but its imports. The DOM rules that keep script injection out stay (text through `textContent`,
  one HTML sink, `contracts/M7.md` §1.4).
- **Guards, each a test.** Only `static/studio/engine/engine.js` names `WebAssembly`; it fetches the bytes from the one
  `wasm.js` URL (same origin, immutable), checks `bytes.byteLength === WASM.bytes` and that the hex of
  `crypto.subtle.digest("SHA-256", bytes)` equals `WASM.sha256`, and only then calls `WebAssembly.instantiate(bytes, {})`
  with an empty import object; a mismatch names `studio_engine_error` and instantiates nothing (a Playwright test serves a
  one-byte-altered module through `page.route`), and a page without `crypto.subtle` (not a secure context) names
  `studio_engine_unavailable`. The module has no import section; no static file holds the quoted tokens
  `'unsafe-eval'` or `'unsafe-inline'` (the bare word `unsafe-eval` is inside `'wasm-unsafe-eval'`), `eval(` or
  `new Function(`; `script-src`'s tokens equal §30.2's list exactly.
- **Privacy.** Unchanged: presence carries only the P6 allow-list; the engine receives enum indices, times, cents and
  counts, never a title, note or id; text stays in the DOM.
- **Supply chain.** Zero crates and no `build.rs`, tested from `Cargo.toml` and `Cargo.lock`; the toolchain pinned by
  exact version strings; the committed module proven against its source by the rebuild that the lead's runs require
  (Decision 3). three.js is copied from the arsenal's vendored npm build (MIT, `LICENSE` kept beside the bundle) and
  bundled offline; its `README.md` records the command with placeholders (`<esbuild>`, `<three>/build/three.module.js`),
  never a local path, since `/static/` is served without sign-in. Nothing is downloaded by the build or at run time. The
  `.wasm` is scanned by `SECRETS` as bytes (a data segment keeps strings uncompressed).
- **Client support.** `'wasm-unsafe-eval'`: Chrome 97, Firefox 102, Safari 16 (Safari on iOS mirrors it), per MDN's
  browser-compat-data (`http/headers/Content-Security-Policy.json`, read 2026-11-19). Telegram's iOS client runs in
  WKWebView, so iOS 15 and older refuse the module; Telegram Desktop's Windows WebView was not checked. A refusal shows
  the named banner `studio_engine_unavailable` and the 2D tier, never a blank stage (live check L16).

## Consequences

- **ADR-0007:** this is the first Rust component, in M7, not after M10. Its six criteria, honestly: (1) narrow contract,
  met (records in, floats out, a golden); (2) no Python-only dependency, met (zero crates); (3) same tests, met (one
  language-neutral golden read from three sides); (4) measured gain, **not a performance gain**: JavaScript could compute
  these frames. The gains are the owner's explicit direction and a deterministic, cargo-tested core whose frame hashes
  are shared by native and wasm builds; (5) build cost absorbed, met (the `.wasm` is committed, the Docker image needs no
  Rust); (6) sessions can maintain it, **not yet met**: ADR-0007 asks for a `dsa-rust-implementer` agent definition and
  Rust rules in `CLAUDE.md` before the first Rust work package. Until the lead adds them, S3's brief carries the Rust
  rules (toolchain path, zero dependencies, `--offline`, no `unsafe` outside the ABI's exports, the static arenas and the
  one `sqrtf` declaration, a build and test with no warning, `cargo test` before done). The installed toolchain has no `clippy` or `rustfmt` (its
  components are `cargo`, `rustc`, `rust-std` for both targets and `rust-mingw`, verified 2026-11-19), so neither is
  required until the lead adds them, which is a download. ADR-0007:71's "Nothing in M0–M9 is written in Rust" reads
  "Nothing in M0–M9 but the studio engine (ADR-0017)".
- **Two toolchains** for the frontend: Rust for the engine and esbuild for the three bundle, both outside the repository
  and the image, both pinned by version checks in their build scripts and by committed outputs with hashes.
- **Contracts re-opened** (Revision 12): §2.3's CSP line, §6 (routes, view modules, themes, integration points,
  budgets), §9 (a new §9.6: the client, the engine ABI, the scene API), §13 (work packages S1 to S4 replace M7-5a's
  home, runs and run, M7-10 and M7-11, and M7-4's later edits), §14 (cargo, wasm, bundle and screenshot tests; L16).
- **Docs to follow** (not edited by this ADR, listed for the docs keeper): CONSENSUS D21's "(CSP unchanged)" clause,
  TRD.md:1265's CSP line (already stale: it names all of telegram.org), PRD FR-53, `MINIAPP_APP_FLOW.md:5` and
  `:187-204`, `CONSOLE_UX_BRIEF.md:3-4`, IMPLEMENTATION_PLAN.md's M7 rows (:330-343).
- **What gets harder.** The static checks learn a binary type and a second vendored library; a change to the engine's
  source needs the toolchain to rebuild the committed module; an old iOS client loses the 3D tier.

## Alternatives considered

| Alternative | Why not |
|---|---|
| **All-JavaScript engine** (the same design, the engine in a JS module) | the cheapest and CSP-neutral; it loses the owner's explicit "Rust+three.js" and the native-and-wasm golden hashes. Kept as the fallback if L16 shows the keyword refused on a client the owner uses: the records ABI and the golden would let a JS port prove equality |
| **Bevy or wgpu (Rust renders too)** | megabytes of wasm against a 60 KB studio budget, WebGPU or a WebGL2 shim inside Telegram's WebViews, a long compile; three.js already renders the design within 160 KB |
| **wasm-bindgen / wasm-pack** | generated JS glue and a second toolchain for a dozen numeric exports; plain `extern "C"` over linear memory needs neither |
| **glTF characters** | assets to source and licence-check, a loader in the bundle, and Draco or meshopt would need decoders; the procedural cast costs zero asset bytes. The question stays open for v2 (`AGENT_STUDIO.md` §15) |
| **Keep the ARGUS look, add the studio as a tab** | exactly what the owner rejected ("not a copy of Argus telegram mini-app design") |
| **Rust on the server only** (a Rust projector) | the Python projector is built, tested and deployed (M7-8); moving it buys nothing the owner sees, and the browser side would still be JavaScript |

## Verified (2026-11-19, read or run in this session)

- `rustc 1.100.0 (0ef1bc386 2026-11-09)`, `cargo 1.100.0 (3acc79c0c 2026-11-05)`; installed targets
  `wasm32-unknown-unknown` and `x86_64-pc-windows-gnu`; the toolchain is named `stable-x86_64-pc-windows-gnu`.
- `rustc --print cfg --target wasm32-unknown-unknown` enables `bulk-memory`, `multivalue`, `mutable-globals`,
  `nontrapping-fptoint`, `reference-types` and `sign-ext` by default.
- A probe crate (no_std, `extern "C"` exports over static arrays, `panic = "abort"`) built to a 1,597-byte module with an
  **empty import list**; node 24.18 instantiated it with `{}` and read its output through linear memory; the default
  stack gave 17 memory pages and `-zstack-size=65536` gave 2; two builds from different target directories and source
  paths were byte-identical; `cargo test` linked and ran natively on the GNU host. The module's printable strings held no
  path, only export names, symbol names and rustc's `producers` section. That probe had no `.cargo/config.toml`.
- The config-file route (the security review's measurement, its four modules re-read with node by the architect): a copy
  of the probe with Decision 3's `.cargo/config.toml` gave 2 pages only when cargo ran inside the crate with `RUSTFLAGS`
  unset; `RUSTFLAGS=""` inside the crate, or `--manifest-path` from the parent folder with or without `RUSTFLAGS`, gave
  17 pages and another sha256.
- `sqrt` on wasm32 under 1.100.0: `core::arch::wasm32::f32_sqrt` fails with E0658 (`wasm_numeric_instr`), `x.sqrt()` in
  no_std with E0599; `unsafe extern "C" { fn sqrtf(x: f32) -> f32; }` built a 1,919-byte module with an empty import list
  whose results equal `Math.fround(Math.sqrt(x))` on 200,000 inputs (node).
- esbuild 0.28.2 over three 0.186.1's `build/three.module.js` with the 23 exports of §30.4: 547,386 B minified,
  **136,638 B gzip -9**, no `eval(`, no `new Function`, no CR, no build path, two other-origin strings
  (`http://www.w3.org`, the XHTML namespace, and `https://jcgt.org`, a citation), the MIT notice kept at the end.
- `'wasm-unsafe-eval'` semantics and support: MDN `script-src` and browser-compat-data, as quoted above.
- Telegram Bot API versions: `disableVerticalSwipes` 7.7, `activated`/`deactivated` 8.0, `SecondaryButton` 7.10,
  `safeAreaInset`/`contentSafeAreaInset` 8.0, `SettingsButton` 7.0, `setHeaderColor`/`setBackgroundColor` 6.1
  (core.telegram.org/bots/webapps, read 2026-11-19).

Not verified: Telegram Desktop's Windows WebView engine and version; Telegram Android's WebView on the owner's phone;
frame times on a real phone (L16 and L10).

## Follow-ups

- The lead: add `.claude/agents/dsa-rust-implementer.md` and Rust rules to `CLAUDE.md` (ADR-0007 criterion 6), or rule
  that S3's brief carries them for this crate.
- S3: the CSP change with its tests (its browser tests need the module to compile under the real header), the crate,
  the recipes, the committed module and bundle, the goldens; S1: the static-file rules (`contracts/M7.md` §30.5, §30.6).
- L16 on the owner's three clients: the tier and engine each one shows.
- The docs keeper: the lines listed under Consequences.
