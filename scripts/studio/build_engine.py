"""Build the studio engine's committed module (ADR-0017 Decision 3; docs/contracts/M7.md section 30.4).

Usage: python scripts/studio/build_engine.py [--cargo PATH] [--target-dir DIR]

Contract:
- cargo is `--cargo`, else `DSA_CARGO`, else `cargo` on PATH; rustc is the `rustc` beside it (rustup's proxy), else the one on
  PATH. The build refuses unless `rustc --version` is exactly RUSTC and `cargo --version` exactly CARGO: a prefix check would
  pass a `1.100.0-beta` or a `-nightly`.
- It runs `cargo build --release --frozen --target wasm32-unknown-unknown` (a warning fails it) with its working directory
  `studio-engine/` and the caller's environment minus every variable whose name starts with RUST or CARGO but RUSTUP_HOME and
  CARGO_HOME (removed, never set to ""). Both are load-bearing: cargo reads `.cargo/config.toml` (the 64 KiB stack flag) from
  its working directory upward, and a set RUSTFLAGS, even an empty one, overrides its rustflags; either slip drops the flag
  silently.
- It writes `static/studio/vendor/dsa-engine@<sha8>/engine.wasm` and its `MANIFEST.json` (sha256, bytes, rustc, cargo, flags,
  the crate's files with their sha256 in order, and source_sha256 over that list), removes every other `dsa-engine@*` folder,
  and writes `static/studio/engine/wasm.js`, the one place the client learns the module's path.
- The target folder is a temporary one unless `--target-dir` names one, so nothing is left in the tree but those files.
- `tests/studio/test_engine_cargo.py` rebuilds by `build()` and compares the bytes with the committed module.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CRATE = ROOT / "studio-engine"
STUDIO = ROOT / "src" / "ds_agents" / "api" / "static" / "studio"
VENDOR = STUDIO / "vendor"
WASM_JS = STUDIO / "engine" / "wasm.js"
TARGET = "wasm32-unknown-unknown"
RUSTC = "rustc 1.100.0 (0ef1bc386 2026-11-09)"
CARGO = "cargo 1.100.0 (3acc79c0c 2026-11-05)"
CARGO_ARGS = ("build", "--release", "--frozen", "--target", TARGET)
KEPT = ("RUSTUP_HOME", "CARGO_HOME")
PREFIX = "dsa-engine@"


class BuildError(RuntimeError):
    """The toolchain is missing or not the pinned one, or cargo failed."""


def environment() -> dict[str, str]:
    """The caller's environment without RUST* and CARGO* variables, RUSTUP_HOME and CARGO_HOME kept as they are."""
    return {name: value for name, value in os.environ.items()
            if not name.upper().startswith(("RUST", "CARGO")) or name.upper() in KEPT}


def find_cargo(explicit: str | None = None) -> Path:
    found = explicit or os.environ.get("DSA_CARGO") or shutil.which("cargo")
    if not found:
        raise BuildError("no cargo: pass --cargo, set DSA_CARGO, or put cargo on PATH")
    return Path(found)


def _run(args: list[str], *, timeout: int = 600) -> str:
    done = subprocess.run(args, cwd=CRATE, env=environment(), capture_output=True, text=True, timeout=timeout)
    if done.returncode != 0 or "warning" in done.stderr:
        raise BuildError(f"{Path(args[0]).name} {' '.join(args[1:])} failed ({done.returncode}) or warned: "
                         f"{done.stderr.strip()[-2000:]}")
    return done.stdout.strip()


def versions(cargo: Path) -> tuple[str, str]:
    """(rustc --version, cargo --version), each exactly the pinned string."""
    sibling = cargo.with_name("rustc" + cargo.suffix)
    rustc = str(sibling) if sibling.exists() else shutil.which("rustc")
    if rustc is None:
        raise BuildError("no rustc beside cargo or on PATH")
    found = (_run([rustc, "--version"]), _run([str(cargo), "--version"]))
    if found != (RUSTC, CARGO):
        raise BuildError(f"the toolchain is {found}, not the pinned {(RUSTC, CARGO)}")
    return found


def build(cargo: Path, target_dir: Path) -> bytes:
    """The module's bytes, built by the recipe into `target_dir`."""
    versions(cargo)
    _run([str(cargo), *CARGO_ARGS, "--target-dir", str(target_dir)])
    return (target_dir / TARGET / "release" / "studio_engine.wasm").read_bytes()


def source_files() -> list[str]:
    """The crate's files, posix paths from the repository root, sorted; its target folder is never one."""
    return sorted(p.relative_to(ROOT).as_posix() for p in CRATE.rglob("*")
                  if p.is_file() and "target" not in p.relative_to(CRATE).parts[:1])


def sources() -> tuple[list[list[str]], str]:
    """([[path, sha256], ...], the sha256 of the lines `path NUL sha256 LF` in that order)."""
    listed = [[path, hashlib.sha256((ROOT / path).read_bytes()).hexdigest()] for path in source_files()]
    digest = hashlib.sha256("".join(f"{path}\0{sha}\n" for path, sha in listed).encode()).hexdigest()
    return listed, digest


def rustflags() -> list[str]:
    config = tomllib.loads((CRATE / ".cargo" / "config.toml").read_text(encoding="utf-8"))
    return list(config["target"][TARGET]["rustflags"])


def write(module: bytes, rustc: str, cargo: str) -> Path:
    """Writes the module, its MANIFEST and wasm.js; removes every other dsa-engine@ folder. The module's folder."""
    sha = hashlib.sha256(module).hexdigest()
    folder = VENDOR / f"{PREFIX}{sha[:8]}"
    for old in VENDOR.glob(f"{PREFIX}*"):
        if old != folder:
            shutil.rmtree(old)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "engine.wasm").write_bytes(module)
    listed, digest = sources()
    manifest = {"sha256": sha, "bytes": len(module), "rustc": rustc, "cargo": cargo,
                "flags": {"cargo": list(CARGO_ARGS), "rustflags": rustflags()}, "sources": listed, "source_sha256": digest}
    (folder / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    url = f"../vendor/{folder.name}/engine.wasm"
    WASM_JS.write_text(
        "// Written by scripts/studio/build_engine.py (ADR-0017 Decision 3); do not edit. The one place the client learns the\n"
        "// module's path (url is relative to this file); engine.js checks the fetched bytes' length and SHA-256 against\n"
        "// these before it instantiates anything.\n"
        f'export const WASM = Object.freeze({{ url: "{url}", sha256: "{sha}", bytes: {len(module)} }});\n',
        encoding="utf-8", newline="\n")
    return folder


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cargo", help="the cargo executable (default: DSA_CARGO, then PATH)")
    parser.add_argument("--target-dir", help="cargo's target folder (default: a temporary one)")
    args = parser.parse_args(argv)
    cargo = find_cargo(args.cargo)
    rustc_v, cargo_v = versions(cargo)
    if args.target_dir:
        module = build(cargo, Path(args.target_dir))
    else:
        with tempfile.TemporaryDirectory(prefix="dsa-engine-") as tmp:
            module = build(cargo, Path(tmp))
    folder = write(module, rustc_v, cargo_v)
    sys.stdout.write(f"{folder.relative_to(ROOT).as_posix()}/engine.wasm {len(module)} bytes\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
