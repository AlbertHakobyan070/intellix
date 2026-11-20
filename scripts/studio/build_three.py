"""Build the vendored three.js bundle (docs/contracts/M7.md section 30.4; ADR-0017 Decision 2 and its supply-chain note).

Usage: python scripts/studio/build_three.py --esbuild PATH --three BUILD_FOLDER [--out DIR]

Contract:
- `--esbuild` is esbuild's executable and `--three` three's npm `build` folder; neither is in the repository, so both are
  arguments, and nothing is downloaded. The build refuses unless `esbuild --version` answers exactly ESBUILD and the build
  folder's `../package.json` is three at exactly THREE.
- It runs COMMAND (scripts/studio/three_entry.js, whose "three" is aliased to `<three>/build/three.module.js`) from the
  repository root; esbuild printing anything (a warning) fails it.
- It writes, into `static/studio/vendor/three@THREE-<the first 8 hex of the bundle's sha256>/` (or `--out`; the folder's
  name changes with its bytes because /static/ serves a versioned vendor file as `immutable`, server.py `_VENDOR`):
  `three.min.js`, three's `LICENSE` copied as it is, and
  `README.md` with both versions, the measured sizes, the command, the inputs' and the files' sha256 (sha256sum's
  `<sha256>  <name>` lines) and the export list. Local paths appear only as the placeholders `<esbuild>` and `<three>`:
  /static/ is served without sign-in (server.py:329).
- tests/studio/test_three_bundle.py rebuilds by `build()` into a temporary folder and compares the bytes.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENTRY = Path("scripts/studio/three_entry.js")
ESBUILD = "0.28.2"
THREE = "0.186.1"
VENDOR = Path("src/ds_agents/api/static/studio/vendor")
FLAGS = ("--bundle", "--format=esm", "--minify", "--legal-comments=eof", "--log-level=warning")
INPUTS = ("build/three.module.js", "build/three.core.js", "package.json", "LICENSE")       # under <three>, the npm package
COMMAND = " ".join(("<esbuild>", ENTRY.as_posix(), *FLAGS, "--alias:three=<three>/build/three.module.js",
                    "--outfile=<out>/three.min.js"))


class BuildError(RuntimeError):
    """esbuild or three is missing or not the pinned version, or esbuild failed or warned."""


def check_esbuild(answer: str) -> None:
    if answer.strip() != ESBUILD:
        raise BuildError(f"esbuild --version answered {answer.strip()[:40]!r}, not {ESBUILD}")


def check_three(build_folder: Path) -> None:
    package = json.loads((build_folder.parent / "package.json").read_text(encoding="utf-8"))
    if (package.get("name"), package.get("version")) != ("three", THREE):
        raise BuildError(f"the package is {package.get('name')} {package.get('version')}, not three {THREE}")


def exports() -> list[str]:
    """The entry's export list, in its order."""
    (body,) = re.findall(r"export\s*\{([^}]*)\}", (ROOT / ENTRY).read_text(encoding="utf-8"))
    return [name.strip() for name in body.split(",") if name.strip()]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def readme(bundle: bytes, notice: bytes, inputs: dict[str, bytes]) -> str:
    names = "\n".join(exports())
    sums = "\n".join(f"{_sha(data)}  <three>/{name}" for name, data in inputs.items())
    return f"""\
# three 0.186.1, tree-shaken for the studio

Written by `scripts/studio/build_three.py`; do not edit (docs/contracts/M7.md section 30.4; ADR-0017 Decision 2). The
studio's renderer: one ES module of the names below, bundled offline by esbuild {ESBUILD} from three {THREE}'s npm build
(MIT: `LICENSE` beside it, the notice kept at the end of the bundle). `studio/scene/three.js` is its only importer. A name
is added only with a new measurement under 160 KB gzip recorded here.

- three {THREE}
- esbuild {ESBUILD}
- {len(bundle):,} bytes minified
- {len(gzip.compress(bundle, 9, mtime=0)):,} bytes gzip -9 (budget 160,000)

## Command

Run from the repository root; `<esbuild>` is esbuild's executable and `<three>` three's npm package folder.

```text
{COMMAND}
```

## Inputs (sha256)

```text
{sums}
{_sha((ROOT / ENTRY).read_bytes())}  {ENTRY.as_posix()}
```

## Files (sha256)

```text
{_sha(bundle)}  three.min.js
{_sha(notice)}  LICENSE
```

## Exports

```text
{names}
```
"""


def build(esbuild: Path, three: Path, out: Path) -> Path:
    """Checks both versions, bundles into `out` and writes LICENSE and README.md beside it. The bundle's path."""
    done = subprocess.run([str(esbuild), "--version"], capture_output=True, text=True, timeout=60)
    check_esbuild(done.stdout if done.returncode == 0 else "")
    check_three(three)
    out.mkdir(parents=True, exist_ok=True)
    target = out / "three.min.js"
    args = [str(esbuild), ENTRY.as_posix(), *FLAGS, f"--alias:three={(three / 'three.module.js').as_posix()}",
            f"--outfile={target}"]
    done = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=300)
    if done.returncode != 0 or done.stdout.strip() or done.stderr.strip():
        raise BuildError(f"esbuild failed ({done.returncode}) or warned: {(done.stdout + done.stderr).strip()[-2000:]}")
    inputs = {name: (three.parent / name).read_bytes() for name in INPUTS}
    shutil.copyfile(three.parent / "LICENSE", out / "LICENSE")
    text = readme(target.read_bytes(), inputs["LICENSE"], inputs)
    (out / "README.md").write_text(text, encoding="utf-8", newline="\n")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--esbuild", required=True, help=f"esbuild {ESBUILD}'s executable")
    parser.add_argument("--three", required=True, help=f"three {THREE}'s build folder (holding three.module.js)")
    parser.add_argument("--out", help=f"the output folder (default: {VENDOR.as_posix()}/three@{THREE}-<sha256[:8]>)")
    args = parser.parse_args(argv)
    if args.out:
        target = build(Path(args.esbuild), Path(args.three), Path(args.out))
    else:                                                    # content-addressed: a new bundle never reuses a cached URL
        stage = ROOT / VENDOR / f"three@{THREE}.new"
        target = build(Path(args.esbuild), Path(args.three), stage)
        final = stage.with_name(f"three@{THREE}-{hashlib.sha256(target.read_bytes()).hexdigest()[:8]}")
        if final.exists():
            shutil.rmtree(final)
        stage.rename(final)
        target = final / target.name
    sys.stdout.write(f"{target.name} {target.stat().st_size} bytes\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
