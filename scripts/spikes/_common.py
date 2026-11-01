"""Shared helpers for the M0 platform spikes (contracts section 9).

Measurement scripts, not platform services: they may call the docker CLI. Nothing here reads or prints secrets.
"""
from __future__ import annotations

import argparse
import json
import math
import platform
import re
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parents[2] / "docs" / "notes" / "M0-spikes"


def run(cmd: list[str], timeout: float = 600, check: bool = False) -> subprocess.CompletedProcess:
    """Run a command, capture text output; never raises on a non-zero exit unless check=True."""
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    if check and p.returncode:
        raise RuntimeError(f"{' '.join(cmd)} -> {p.returncode}: {p.stderr.strip()[:300]}")
    return p


def median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def p95(xs: list[float]) -> float:
    """Nearest-rank 95th percentile (with 3 repetitions this is the maximum)."""
    s = sorted(xs)
    return s[max(0, math.ceil(0.95 * len(s)) - 1)]


def table(headers: list[str], rows: list[list]) -> str:
    cells = [[str(c) for c in r] for r in rows]
    w = [max(len(h), *(len(r[i]) for r in cells)) if cells else len(h) for i, h in enumerate(headers)]
    line = lambda r: "  ".join(c.ljust(w[i]) for i, c in enumerate(r)).rstrip()  # noqa: E731
    return "\n".join([line(headers), line(["-" * x for x in w]), *(line(r) for r in cells)])


def parse_docker_version(text: str) -> tuple[int, int, int] | None:
    """'29.9.2', 'Docker version 27.3.1, build abc' -> (29, 9, 2); None when there is no version."""
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(int(g) for g in m.groups()) if m else None


def parse_free_used_mb(text: str) -> int | None:
    """Used MB from `free -m` output (the 'Mem:' row, second number)."""
    for line in text.splitlines():
        if line.startswith("Mem:"):
            parts = line.split()
            return int(parts[2])
    return None


def docker_version() -> str:
    p = run(["docker", "version", "--format", "{{.Server.Version}}"])
    return p.stdout.strip() if p.returncode == 0 else ""


def host_facts() -> dict:
    wsl = run(["wsl", "--version"]).stdout.replace("\0", "")
    m = re.search(r"WSL version:\s*([\d.]+)", wsl)
    return {
        "platform": platform.platform(),
        "windows_build": platform.version(),
        "docker_server": docker_version() or None,
        "wsl_version": m.group(1) if m else None,
        "measured_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def parse_args(desc: str, extra=None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=desc)
    ap.add_argument("--json", action="store_true", help="write docs/notes/M0-spikes/<adr>-<name>.json")
    if extra:
        extra(ap)
    return ap.parse_args()


def write_json(adr: str, name: str, data: dict) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / (f"{adr}-{name}.json" if adr else f"{name}.json")  # adr "" = no ADR (volume_subpath)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def timed(fn) -> tuple[float, object]:
    t0 = time.perf_counter()
    r = fn()
    return time.perf_counter() - t0, r
