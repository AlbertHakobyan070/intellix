"""scripts/console/sync_arsenal.py (docs/contracts/M7.md section 6.4; ported from ARGUS tests/test_sync_arsenal.py at 44f7076).

On a fixture arsenal tree: the fixed file list mirrored under the snapshot root with a sha256 MANIFEST.json. What this
repository changes, each with its test: the source is always an argument (the manifest records no path of the machine it
was made on, the static files being public), the kit's version is an argument and names the snapshot, text files are
written with LF, a name outside M7-1's static pattern stops the sync, and the same source gives the same bytes. The
committed snapshot against its manifest is tests/api/test_static.py's.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("sync_arsenal", ROOT / "scripts" / "console" / "sync_arsenal.py")
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(kit: Path, out: Path, *more: str) -> int:
    return sync.main(["--arsenal", str(kit), "--version", "1.2.3", "--out", str(out), *more])


def _manifest(out: Path) -> dict:
    return json.loads((out / "MANIFEST.json").read_text(encoding="utf-8"))


@pytest.fixture
def kit(tmp_path) -> Path:
    """A minimal arsenal tree: every fixed file, a pairing with two faces, their fonts and licences."""
    root = tmp_path / "arsenal"
    for rel in sync.FIXED_FILES:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(f"/* {rel} */\n".encode())
    (root / "kits/web-ui/ui.css").write_bytes(b'@import url("components/core.css");\n')
    (root / "tokens/fonts.css").write_bytes(b'@font-face{src:url(../vendor/fonts/web/sans/sans-400.woff2) format("woff2")}\n')
    type_dir = root / "kits/web-ui/type"
    (type_dir / "faces").mkdir(parents=True)
    (type_dir / "pair-ledger.css").write_bytes(b'@import url("faces/sans.css");\n@import url("faces/mono.css");\n'
                                               b":root{--body:Sans}\n")
    (type_dir / "pair-other.css").write_bytes(b'@import url("faces/mono.css");\n')
    for face, files in {"sans": ("sans-400.woff2", "sans-700.woff2"), "mono": ("mono-400.woff2",)}.items():
        css = "".join(f'@font-face{{src:url(../../../../vendor/fonts/web/{face}/{f}) format("woff2")}}\n' for f in files)
        (type_dir / "faces" / f"{face}.css").write_bytes(css.encode())
        fonts = root / "vendor/fonts/web" / face
        fonts.mkdir(parents=True)
        (fonts / "LICENSE.txt").write_bytes(f"OFL {face}\n".encode())
        for f in files:
            (fonts / f).write_bytes(f.encode() * 3 + b"\r\n\r")          # a font is bytes: its CRs stay
    (root / "vendor/fonts/web/unused").mkdir(parents=True)
    (root / "vendor/fonts/web/unused/unused.woff2").write_bytes(b"x")
    return root


def test_mirrors_the_fixed_list_with_a_sha256_manifest(kit, tmp_path):
    out = tmp_path / "snap"
    assert _run(kit, out) == 0
    manifest = _manifest(out)
    assert set(manifest) == {"version", "pair", "files"}                  # no path of the machine, no clock
    assert manifest["pair"] == "ledger" and manifest["version"] == "1.2.3"
    paths = [f["path"] for f in manifest["files"]]
    assert paths == sorted(paths)
    expected = {*sync.FIXED_FILES, "kits/web-ui/type/pair-ledger.css", "kits/web-ui/type/faces/sans.css",
                "kits/web-ui/type/faces/mono.css", "vendor/fonts/web/sans/sans-400.woff2",
                "vendor/fonts/web/sans/sans-700.woff2", "vendor/fonts/web/mono/mono-400.woff2",
                "vendor/fonts/web/sans/LICENSE.txt", "vendor/fonts/web/mono/LICENSE.txt"}
    assert set(paths) == expected
    for f in manifest["files"]:
        copied = out / f["path"]
        assert copied.read_bytes() == (kit / f["path"]).read_bytes()      # same relative tree
        assert f["sha256"] == _sha(copied)
    on_disk = {p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()}
    assert on_disk == expected | {"MANIFEST.json", ".gitattributes"}      # nothing unlisted (no unused font)
    assert (out / ".gitattributes").read_bytes() == b"* -text\n"          # sums hold on every checkout


def test_the_default_snapshot_root_is_named_by_the_version():
    assert sync.default_out("1.2.3") == ROOT / "src" / "ds_agents" / "api" / "static" / "vendor" / "arsenal@1.2.3"


def test_the_same_source_gives_the_same_bytes(kit, tmp_path):
    _run(kit, tmp_path / "a")
    _run(kit, tmp_path / "b")
    assert (tmp_path / "a" / "MANIFEST.json").read_bytes() == (tmp_path / "b" / "MANIFEST.json").read_bytes()
    assert kit.as_posix() not in (tmp_path / "a" / "MANIFEST.json").read_text(encoding="utf-8")
    assert b"\r" not in (tmp_path / "a" / "MANIFEST.json").read_bytes()


def test_text_files_are_written_with_lf_and_the_sum_is_of_the_written_bytes(kit, tmp_path):
    (kit / "tokens/base.css").write_bytes(b"a{}\r\nb{}\r\n")
    out = tmp_path / "snap"
    _run(kit, out)
    assert (out / "tokens/base.css").read_bytes() == b"a{}\nb{}\n"
    listed = {f["path"]: f["sha256"] for f in _manifest(out)["files"]}
    assert listed["tokens/base.css"] == hashlib.sha256(b"a{}\nb{}\n").hexdigest()
    font = "vendor/fonts/web/sans/sans-400.woff2"
    assert (out / font).read_bytes() == (kit / font).read_bytes() and b"\r" in (out / font).read_bytes()


def test_a_lone_cr_in_a_text_file_raises(kit, tmp_path):
    (kit / "tokens/base.css").write_bytes(b"a{}\rb{}\n")
    with pytest.raises(ValueError, match="tokens/base.css"):
        _run(kit, tmp_path / "snap")
    assert not (tmp_path / "snap").exists()                               # nothing is written


def test_another_pairing_copies_only_its_faces(kit, tmp_path):
    out = tmp_path / "snap"
    _run(kit, out, "--pair", "other")
    paths = {f["path"] for f in _manifest(out)["files"]}
    assert "kits/web-ui/type/pair-other.css" in paths and "kits/web-ui/type/faces/mono.css" in paths
    assert "kits/web-ui/type/faces/sans.css" not in paths and "kits/web-ui/type/pair-ledger.css" not in paths
    assert "vendor/fonts/web/sans/sans-400.woff2" in paths                # tokens/fonts.css still references it


def test_a_resync_replaces_the_old_snapshot(kit, tmp_path):
    out = tmp_path / "snap"
    out.mkdir()
    (out / "stale.css").write_text("old", encoding="utf-8")
    _run(kit, out)
    assert not (out / "stale.css").exists()


@pytest.mark.parametrize("argv", [["--version", "1.2.3"], ["--arsenal", "x"]])
def test_the_source_and_the_version_are_always_arguments(argv, tmp_path):
    with pytest.raises(SystemExit) as exit_:                              # argparse: a required argument is missing
        sync.main([*argv, "--out", str(tmp_path / "snap")])
    assert exit_.value.code == 2 and not (tmp_path / "snap").exists()


@pytest.mark.parametrize("version", ["", ".1", "1/2", "1 2", "a@b", "1\\2"])
def test_a_version_that_cannot_name_a_served_directory_raises(kit, tmp_path, version):
    with pytest.raises(ValueError, match="version"):
        sync.main(["--arsenal", str(kit), "--version", version, "--out", str(tmp_path / "snap")])


def test_a_missing_listed_file_raises(kit, tmp_path):
    (kit / "kits/web-ui/ui.classic.js").unlink()
    with pytest.raises(FileNotFoundError, match="ui.classic.js"):
        _run(kit, tmp_path / "snap")


def test_an_unknown_pairing_raises(kit, tmp_path):
    with pytest.raises(FileNotFoundError, match="pair-nope.css"):
        _run(kit, tmp_path / "snap", "--pair", "nope")


def test_a_reference_outside_the_snapshot_raises(kit, tmp_path):
    (kit / "kits/web-ui/ui.css").write_bytes(b'@import url("components/missing.css");\n')
    with pytest.raises(ValueError, match="components/missing.css"):
        _run(kit, tmp_path / "snap")


@pytest.mark.parametrize("ref", ["..\\\\..\\\\..\\\\..\\\\outside.css", "faces\\\\..\\\\..\\\\..\\\\..\\\\..\\\\outside.css",
                                 "C:outside.css", "../../../../outside.css"], ids=["backslashes", "mixed", "drive", "climbs"])
def test_a_reference_that_leaves_the_arsenal_root_is_never_read(kit, tmp_path, monkeypatch, ref):
    """The script reads only the directory it is given: a reference with a backslash or a drive (which Windows would
    resolve outside it) or one that climbs above the root is refused before any file is opened."""
    (tmp_path / "outside.css").write_bytes(b"/* not the kit's */\n")
    (kit / "kits/web-ui/type/pair-ledger.css").write_bytes(f'@import url("{ref}");\n'.replace("\\\\", "\\").encode())
    opened: list[Path] = []
    read_text, read_bytes = Path.read_text, Path.read_bytes
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: (opened.append(self.resolve()), read_text(self, *a, **k))[1])
    monkeypatch.setattr(Path, "read_bytes", lambda self, *a, **k: (opened.append(self.resolve()), read_bytes(self, *a, **k))[1])
    with pytest.raises(ValueError, match="outside.css"):
        _run(kit, tmp_path / "snap")
    assert opened and all(p.is_relative_to(kit.resolve()) for p in opened), opened
    assert not (tmp_path / "snap").exists()


def test_the_snapshot_holds_no_page():
    """The console has one page, index.html; the kit's reference pages hold inline script and handlers and stay upstream
    (section 13: no inline script, style or handler in any static HTML)."""
    assert not [rel for rel in sync.FIXED_FILES if rel.endswith((".html", ".htm"))]
    assert not [kind for kind in sync.TEXT if kind.startswith(".htm")]


def test_a_name_the_server_would_not_serve_raises(kit, tmp_path):
    """M7-1's `static_file` serves only segments of `[A-Za-z0-9_@+-][A-Za-z0-9._@+-]*` (the ruling on Q-server-8)."""
    (kit / "vendor/fonts/web/sans/sans 400.woff2").write_bytes(b"x")
    (kit / "tokens/fonts.css").write_bytes(b'@font-face{src:url("../vendor/fonts/web/sans/sans 400.woff2")}\n')
    with pytest.raises(ValueError, match="sans 400.woff2"):
        _run(kit, tmp_path / "snap")
    assert not (tmp_path / "snap").exists()
