"""LOC counter for the bake-off (contract §8).

    python scripts/loc.py <dir> [--json]

Counts lines of `*.py` under <dir> that are not blank and not comment-only (`#`), skipping any `tests/`
directory and `__pycache__`. Docstrings count. Stdlib only.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def count(root: Path) -> tuple[int, int]:
    """Return (files, loc)."""
    files = loc = 0
    for p in sorted(root.rglob("*.py")):
        parts = p.relative_to(root).parts[:-1]
        if "tests" in parts or "__pycache__" in parts:
            continue
        files += 1
        loc += sum(1 for line in p.read_text(encoding="utf-8").splitlines()
                   if line.strip() and not line.lstrip().startswith("#"))
    return files, loc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dir")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    root = Path(args.dir)
    if not root.is_dir():
        ap.error(f"not a directory: {args.dir}")
    files, loc = count(root)
    if args.json:
        print(json.dumps({"path": args.dir, "files": files, "loc": loc}))
    else:
        print(f"{args.dir}: {loc} lines in {files} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
