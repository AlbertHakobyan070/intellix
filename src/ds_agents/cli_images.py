"""``dsa images build <name>`` (docs/contracts/M4a.md section 5; M4a-D5, D6). Host only: it runs ``docker build``.

Contract:
- ``build_image`` runs ``docker build -f images/<name>/Dockerfile -t dsa/<name>:<lock sha256[:12]> --label dsa.image=<name> .``
  from the repository root, reads the image id with ``docker image inspect``, and writes the pin file
  ``<pin_dir>/images.v1.json`` through a temporary file and ``os.replace``. The new build becomes ``current`` and its id is
  appended to ``allowed`` once; no entry and no image is ever removed (a replay needs the old one).
- ``profiler_version`` is read from ``images/<name>/dsa_kernel/profile.py`` as text (the first ``__version__ = "x.y.z"`` line),
  never by importing it; null when the file or the line is absent.
- Each built image is also tagged ``dsa/<name>:id-<first 12 hex of the image id>`` (``docker tag``), so a rebuild that moves the
  lock-hash tag never leaves a pinned ``allowed`` id untagged and prunable (Revision 12). Nothing is removed.
- ``lock_sha256`` and ``dockerfile_sha256`` hash the files' bytes as they are on disk.
- Every failure is an ``ImageBuildError`` (exit 1, one line on stderr); the pin file is untouched unless the build succeeded.
- One build at a time: ``<pin_dir>/images.v1.json.lock`` (O_CREAT|O_EXCL) is held from reading the pin file to writing it, so no
  ``allowed`` entry is lost to an overlapping build; a second build is refused. A lock left by a killed build is removed by hand.
- The lock and Dockerfile hashes and ``profiler_version`` are read before ``docker build``: the pin file records what it used.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from ds_agents.config import paths
from ds_agents.sandboxd.contract import ImagePinFile

REPO_ROOT = Path(__file__).resolve().parents[2]
PIN_FILE = "images.v1.json"
_NAME = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
_IMAGE_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
_PROFILER_VERSION = re.compile(r'^__version__ = "([0-9]+\.[0-9]+\.[0-9]+)"$', re.M)

Runner = Callable[..., subprocess.CompletedProcess]


class ImageBuildError(RuntimeError):
    """A build step failed; the message is one line and carries no secret."""


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _profiler_version(image_dir: Path) -> str | None:
    try:
        text = (image_dir / "dsa_kernel" / "profile.py").read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:           # UnicodeDecodeError is a ValueError
        raise ImageBuildError(f"{image_dir.name}/dsa_kernel/profile.py is unreadable ({type(exc).__name__})") from None
    match = _PROFILER_VERSION.search(text)
    return match.group(1) if match else None


def _load_pins(pin_dir: Path) -> dict:
    path = pin_dir / PIN_FILE
    if not path.exists():
        return {"schema_v": 1, "images": {}}
    try:
        return ImagePinFile.model_validate_json(path.read_text(encoding="utf-8")).model_dump(mode="json")
    except (ValidationError, ValueError, OSError) as exc:
        raise ImageBuildError(f"the pin file {path} is unreadable or fails images.v1 ({type(exc).__name__}); kept") from None


def _write_pins(pin_dir: Path, data: dict) -> None:
    try:
        ImagePinFile.model_validate(data)
    except ValidationError as exc:
        raise ImageBuildError(f"the new pin file fails images.v1 ({type(exc).__name__}); kept") from None
    final = pin_dir / PIN_FILE
    try:
        pin_dir.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=pin_dir, prefix=PIN_FILE + ".tmp-")
    except OSError as exc:
        raise ImageBuildError(f"cannot write the pin file in {pin_dir} ({type(exc).__name__}); kept") from None
    tmp = Path(name)
    try:
        if hasattr(os, "fchmod"):                  # mkstemp is 0600; sandboxd (uid 10001) reads it through a read-only mount
            os.fchmod(fd, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=2, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)
    except OSError as exc:
        raise ImageBuildError(f"writing the pin file failed ({type(exc).__name__}); kept") from None
    finally:
        tmp.unlink(missing_ok=True)
    if hasattr(os, "O_DIRECTORY"):                 # POSIX: make the rename durable; Windows cannot open a directory
        try:
            dfd = os.open(pin_dir, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError as exc:
            raise ImageBuildError(f"the pin file was written but syncing {pin_dir} failed ({type(exc).__name__})") from None


@contextmanager
def _pin_lock(pin_dir: Path) -> Iterator[None]:
    lock = pin_dir / (PIN_FILE + ".lock")
    try:
        pin_dir.mkdir(parents=True, exist_ok=True)
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        raise ImageBuildError(f"another build holds {lock} (remove it if no build is running)") from None
    except OSError as exc:
        raise ImageBuildError(f"cannot take {lock} ({type(exc).__name__})") from None
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def _run(run: Runner, argv: list[str], **kw) -> subprocess.CompletedProcess:
    try:
        return run(argv, **kw)
    except OSError as exc:
        raise ImageBuildError(f"docker not runnable: {type(exc).__name__}") from None


def build_image(name: str, *, root: Path, pin_dir: Path, run: Runner = subprocess.run,
                now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> dict:
    """Build ``dsa/<name>`` and record it in the pin file; returns the new ``current`` entry."""
    if not _NAME.fullmatch(name):
        raise ImageBuildError(f"bad image name {name!r}")
    image_dir = root / "images" / name
    dockerfile, lock = image_dir / "Dockerfile", image_dir / "requirements.lock"
    for needed in (dockerfile, lock):
        if not needed.is_file():
            raise ImageBuildError(f"{needed.relative_to(root).as_posix()} is missing")
    try:
        lock_sha, dockerfile_sha = _sha256(lock), _sha256(dockerfile)
    except OSError as exc:
        raise ImageBuildError(f"cannot read the image files ({type(exc).__name__})") from None
    profiler = _profiler_version(image_dir)
    tag = f"dsa/{name}:{lock_sha[:12]}"
    with _pin_lock(pin_dir):
        return _build_locked(name, root, pin_dir, run, now, tag, lock_sha, dockerfile_sha, profiler)


def _build_locked(name: str, root: Path, pin_dir: Path, run: Runner, now: Callable[[], datetime], tag: str, lock_sha: str,
                  dockerfile_sha: str, profiler: str | None) -> dict:
    pins = _load_pins(pin_dir)                      # before the build: a bad pin file fails fast

    started = time.monotonic()
    done = _run(run, ["docker", "build", "-f", f"images/{name}/Dockerfile", "-t", tag, "--label", f"dsa.image={name}", "."],
                cwd=root, check=False)
    if done.returncode != 0:
        raise ImageBuildError(f"docker build exited {done.returncode}")
    build_s = time.monotonic() - started
    inspect = _run(run, ["docker", "image", "inspect", "--format", "{{.Id}}", tag], cwd=root, check=False,
                   capture_output=True, text=True)
    image_id = (inspect.stdout or "").strip()
    if inspect.returncode != 0 or not _IMAGE_ID.fullmatch(image_id):
        raise ImageBuildError(f"docker image inspect {tag} did not answer an image id")
    id_tag = f"dsa/{name}:id-{image_id.removeprefix('sha256:')[:12]}"       # immutable: a rebuild never moves it
    if _run(run, ["docker", "tag", image_id, id_tag], cwd=root, check=False).returncode != 0:
        raise ImageBuildError(f"docker tag {id_tag} failed")

    built_at = now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    current = {"id": image_id, "tag": tag, "lock_sha256": lock_sha, "dockerfile_sha256": dockerfile_sha,
               "built_at": built_at, "build_s": round(build_s, 3), "profiler_version": profiler}
    entry = pins["images"].setdefault(name, {"current": current, "allowed": []})
    entry["current"] = current
    if image_id not in {a["id"] for a in entry["allowed"]}:
        entry["allowed"].append({"id": image_id, "tag": tag, "lock_sha256": lock_sha, "built_at": built_at,
                                 "profiler_version": profiler})
    _write_pins(pin_dir, pins)
    return current


def _pin_dir() -> Path:
    return paths().images


def _build(args: argparse.Namespace) -> int:
    try:
        current = build_image(args.name, root=REPO_ROOT, pin_dir=_pin_dir(), run=subprocess.run)
    except ImageBuildError as exc:
        print(f"dsa images build: {exc}", file=sys.stderr)
        return 1
    print(f"built {current['tag']} {current['id']}")
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    images = subparsers.add_parser("images", help="the sandbox images")
    sub = images.add_subparsers(dest="images_cmd", required=True)
    build = sub.add_parser("build", help="build images/<name> and record it in the pin file")
    build.add_argument("name")
    build.set_defaults(func=_build)
