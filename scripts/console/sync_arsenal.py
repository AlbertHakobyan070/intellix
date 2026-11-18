"""Copy the arsenal web-ui kit files the console uses into the repository (docs/contracts/M7.md section 6.4).

    python scripts/console/sync_arsenal.py --arsenal DIR --version VERSION [--pair ledger] [--out DIR]

Ported from ARGUS `scripts/sync_arsenal.py` at 44f7076. Copies `FIXED_FILES` plus the chosen pairing
(`kits/web-ui/type/pair-<pair>.css`, the faces it `@import`s, and the font files and licences those faces and
`tokens/fonts.css` reference) from the arsenal root to `--out` (default
`src/ds_agents/api/static/vendor/arsenal@<version>`), mirroring the relative tree so the kit's relative references keep
working. The old snapshot at `--out` is removed first. Every relative `@import` / `url()` in a copied stylesheet must
resolve to a copied file, or nothing is written. Writes `MANIFEST.json` `{version, pair, files: [{path, sha256}]}` and a
`.gitattributes` that keeps git from converting line endings, so the sums hold on every checkout.

What differs from ARGUS, and why:

- The source and the version are always arguments. The snapshot is served as public static files, so its manifest holds
  no path of the machine it was made on (ARGUS's `source_root`) and no clock reading (`copied_at`): the same source
  gives the same bytes. The script reads the local directory it is given and never the network.
- `--version` names the snapshot directory, `vendor/<lib>@<version>/`, which the server answers `immutable` (section
  2.3): a changed kit is a new version and a new path. It is the kit's own version, given by whoever syncs.
- Every copied path must be one the server serves: each segment matches `[A-Za-z0-9_@+-][A-Za-z0-9._@+-]*` (M7-1's
  `static_file`; the ruling on Q-server-8). Another name stops the sync: rename the file upstream.
- No page is copied: the kit's reference templates hold inline script, style and handlers, and the console's only page
  is its own index.html (section 13: no inline script, style or handler in any static HTML).
- A stylesheet's reference with a backslash or a drive, or one that climbs above the arsenal root, stops the sync
  before any file is opened: the script reads only the directory it is given.
- Text files (`TEXT`) are written with LF, CRLF becoming LF, and the sha256 is of the written bytes; a CR that is not
  part of a CRLF stops the sync. Fonts (`BINARY`) are copied byte for byte. A file of another kind stops the sync.

Standard library only. Errors are explicit: FileNotFoundError or ValueError naming the file, and nothing written.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "src" / "ds_agents" / "api" / "static"
_COMPONENTS = ("core", "shell", "content", "overlay", "study", "layouts", "themes.gen")
FIXED_FILES: tuple[str, ...] = (
    "tokens/tokens.css", "tokens/base.css", "tokens/fonts.css",
    "kits/web-ui/ui.css", *(f"kits/web-ui/components/{c}.css" for c in _COMPONENTS),
    "kits/web-ui/ui.classic.js", "kits/web-ui/icons/icons.js", "kits/web-ui/motion/motion.css",
)
TEXT = (".css", ".js", ".txt")
BINARY = (".woff2",)
# The snapshot is committed byte for byte (no line-ending conversion), so the sha256 sums hold on every checkout.
GITATTRIBUTES = "* -text\n"
BACK = chr(92)                                                   # a backslash
_REF = re.compile(r"""@import\s+url\(\s*["']?([^"')]+)["']?\s*\)|url\(\s*["']?([^"')]+)["']?\s*\)""")
_PART = re.compile(r"[A-Za-z0-9_@+-][A-Za-z0-9._@+-]*")          # one served path segment: `server._PART` (Q-server-8)
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")            # one segment after `arsenal@`


def default_out(version: str) -> Path:
    """The snapshot root for a version: the path the server answers `immutable` (section 2.3)."""
    return STATIC / "vendor" / f"arsenal@{version}"


def _refs(css: str) -> list[str]:
    """The relative references of a stylesheet (`@import url()` and `url()`)."""
    out = []
    for m in _REF.finditer(css):
        ref = (m.group(1) or m.group(2)).strip()
        if not re.match(r"^(data:|[a-z][a-z0-9+.-]*://|/|#)", ref, re.I):
            out.append(ref)
    return out


def _resolve(rel: str, ref: str) -> str:
    """`ref` (relative to the file `rel`) as a path relative to the arsenal root."""
    if BACK in ref or ":" in ref.split("/")[0]:      # Windows would resolve either outside the root
        raise ValueError(f"{rel}: {ref} is not a relative POSIX reference")
    path = posixpath.normpath(posixpath.join(posixpath.dirname(rel), ref))
    if path.startswith(".."):
        raise ValueError(f"{rel}: {ref} points outside the arsenal root")
    return path


def file_list(arsenal: Path, pair: str) -> list[str]:
    """The fixed files, the pairing, its faces, and the fonts (with each font folder's LICENSE.txt) the faces and
    `tokens/fonts.css` reference."""
    pair_css = f"kits/web-ui/type/pair-{pair}.css"
    files = [*FIXED_FILES, pair_css]
    for rel in files:
        if not (arsenal / rel).is_file():
            raise FileNotFoundError(f"{arsenal / rel} (listed in scripts/console/sync_arsenal.py) does not exist")
    faces = [_resolve(pair_css, r) for r in _refs((arsenal / pair_css).read_text(encoding="utf-8"))]
    fonts: list[str] = []
    for css in (*faces, "tokens/fonts.css"):
        if not (arsenal / css).is_file():
            raise FileNotFoundError(f"{arsenal / css} (imported by {pair_css}) does not exist")
        fonts += [_resolve(css, r) for r in _refs((arsenal / css).read_text(encoding="utf-8"))]
    licences = [posixpath.join(posixpath.dirname(f), "LICENSE.txt") for f in fonts]
    every = sorted(set(files) | set(faces) | set(fonts) | set(licences))
    missing = [f for f in every if not (arsenal / f).is_file()]
    if missing:
        raise FileNotFoundError(f"referenced by the kit but missing in {arsenal}: {', '.join(missing)}")
    return every


def _check_closure(arsenal: Path, files: list[str]) -> None:
    """Every relative reference of a copied stylesheet is itself copied."""
    have = set(files)
    for rel in files:
        if rel.endswith(".css"):
            for ref in _refs((arsenal / rel).read_text(encoding="utf-8")):
                if _resolve(rel, ref) not in have:
                    raise ValueError(f"{rel} references {ref} ({_resolve(rel, ref)}), which is not in the snapshot: "
                                     "add it to FIXED_FILES in scripts/console/sync_arsenal.py")


def _content(arsenal: Path, rel: str) -> bytes:
    """The bytes the snapshot holds for `rel`: a text file with LF, a font as it is."""
    if not all(_PART.fullmatch(part) for part in rel.split("/")):
        raise ValueError(f"{rel}: the server serves no such name (each segment must match {_PART.pattern})")
    data = (arsenal / rel).read_bytes()
    if rel.endswith(BINARY):
        return data
    if not rel.endswith(TEXT):
        raise ValueError(f"{rel}: neither text {TEXT} nor binary {BINARY}; add its kind in scripts/console/sync_arsenal.py")
    data = data.replace(b"\r\n", b"\n")
    if b"\r" in data:
        raise ValueError(f"{rel}: a CR byte outside a CRLF line ending")
    return data


def sync(arsenal: Path, version: str, pair: str, out: Path) -> dict:
    files = file_list(arsenal, pair)
    _check_closure(arsenal, files)
    contents = {rel: _content(arsenal, rel) for rel in files}          # every file is read and checked before any write
    if out.exists():
        shutil.rmtree(out)
    for rel, data in contents.items():
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    manifest = {"version": version, "pair": pair,
                "files": [{"path": rel, "sha256": hashlib.sha256(data).hexdigest()} for rel, data in contents.items()]}
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8", newline="\n")
    (out / ".gitattributes").write_text(GITATTRIBUTES, encoding="utf-8", newline="\n")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--arsenal", type=Path, required=True, help="the arsenal root, a local directory")
    parser.add_argument("--version", required=True, help="the kit's version: the snapshot is vendor/arsenal@<version>")
    parser.add_argument("--pair", default="ledger", help="the type pairing (kits/web-ui/type/pair-<name>.css)")
    parser.add_argument("--out", type=Path, help="the snapshot root (default: static/vendor/arsenal@<version>)")
    args = parser.parse_args(argv)
    if not _VERSION.fullmatch(args.version):
        raise ValueError(f"version {args.version!r} cannot name a served directory (it must match {_VERSION.pattern})")
    out = args.out if args.out is not None else default_out(args.version)
    result = sync(args.arsenal.resolve(), args.version, args.pair, out)
    sys.stdout.write(f"copied {len(result['files'])} files (version {args.version}, pair {args.pair}) to {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
