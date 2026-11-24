"""The studio engine's Rust tests and the source-to-binary proof (docs/contracts/M7.md section 30.6; ADR-0017 Decisions 3, 4).

cargo is `DSA_CARGO`, else `cargo` on PATH. Without one both tests skip with that reason, and under `DSA_REQUIRE_CARGO=1` that
skip is a failure: the lead's merge run and every review run of a diff touching `studio-engine/` or a `dsa-engine@` folder set
it (with RUSTUP_HOME and CARGO_HOME). Both run by `scripts/studio/build_engine.py`'s rules: working directory `studio-engine/`,
the environment without RUST* and CARGO* variables but RUSTUP_HOME and CARGO_HOME, the pinned `rustc` and `cargo` versions, and
a temporary target folder.

- `cargo test --offline --frozen`: the unit and integration tests (E1 to E8, the golden's frame hashes natively) green, with
  no warning.
- The rebuild into a temporary target folder is byte-identical to the committed module: the hermetic checks of
  `test_engine_wasm.py` compare the module only with its own MANIFEST."""
import importlib.util
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _recipe():
    spec = importlib.util.spec_from_file_location("build_engine", ROOT / "scripts" / "studio" / "build_engine.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cargo() -> Path:
    found = os.environ.get("DSA_CARGO") or shutil.which("cargo")
    if not found:
        reason = "no cargo: DSA_CARGO is unset and cargo is not on PATH, so the engine's Rust tests and rebuild are not run"
        if os.environ.get("DSA_REQUIRE_CARGO") == "1":
            pytest.fail(f"DSA_REQUIRE_CARGO=1 but {reason}")
        pytest.skip(reason)
    return Path(found)


def test_cargo_test_is_green_with_no_warning(tmp_path, monkeypatch):
    cargo = _cargo()
    recipe = _recipe()
    monkeypatch.delenv("DSA_BLESS", raising=False)                              # never rewrite abi.js or layout.js here
    recipe.versions(cargo)
    done = subprocess.run([str(cargo), "test", "--offline", "--frozen", "--target-dir", str(tmp_path)], cwd=recipe.CRATE,
                          env=recipe.environment(), capture_output=True, text=True, timeout=900)
    assert done.returncode == 0, (done.stdout[-3000:], done.stderr[-3000:])
    assert "warning" not in done.stderr, done.stderr[-3000:]
    assert "test result: FAILED" not in done.stdout and done.stdout.count("test result: ok") >= 4


def test_the_rebuild_is_byte_identical_to_the_committed_module(tmp_path):
    cargo = _cargo()
    recipe = _recipe()
    (folder,) = sorted(recipe.VENDOR.glob("dsa-engine@*"))
    assert recipe.build(cargo, tmp_path) == (folder / "engine.wasm").read_bytes()


def test_the_recipe_strips_rust_and_cargo_variables_but_the_two_homes(monkeypatch):
    for name, value in (("RUSTFLAGS", ""), ("CARGO_TARGET_DIR", "x"), ("CARGO_BUILD_RUSTFLAGS", "-Cx"), ("RUSTC", "y"),
                        ("RUSTUP_HOME", "h1"), ("CARGO_HOME", "h2"), ("DSA_KEEP", "z")):
        monkeypatch.setenv(name, value)
    env = {name.upper(): value for name, value in _recipe().environment().items()}
    assert not [name for name in env if name.startswith(("RUST", "CARGO")) and name not in ("RUSTUP_HOME", "CARGO_HOME")]
    assert (env["RUSTUP_HOME"], env["CARGO_HOME"], env["DSA_KEEP"]) == ("h1", "h2", "z")


def test_the_recipe_refuses_a_toolchain_other_than_the_pinned_one(monkeypatch, tmp_path):
    recipe = _recipe()
    answers = iter(["rustc 1.100.0-beta.3 (0ef1bc386 2026-11-09)", recipe.CARGO])
    monkeypatch.setattr(recipe, "_run", lambda args, timeout=600: next(answers))
    monkeypatch.setattr(recipe.shutil, "which", lambda name: "rustc")
    with pytest.raises(recipe.BuildError, match="not the pinned"):
        recipe.versions(tmp_path / "cargo.exe")
