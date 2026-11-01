"""Spike 0002: time from Windows boot to the `postgres` container healthy, per Docker mode.

Unattended (reboot): after each reboot, with the stack set to start on its own, run once per mode:
`--mode docker-desktop` (disk image under A:\\DS_Agents\\runtime\\docker-data) or `--mode wsl2-engine`.
Read-only apart from the JSON, which merges one entry per mode.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

import _common as c

MODES = ["docker-desktop", "wsl2-engine"]


def parse_ts(s: str) -> datetime:
    """Docker timestamps carry nanoseconds ('2026-11-01T10:00:00.123456789Z'); trim to microseconds."""
    s = s.strip().replace("Z", "+00:00")
    if "." in s:
        head, rest = s.split(".", 1)
        frac, tz = rest[:-6], rest[-6:]
        s = f"{head}.{frac[:6]}{tz}"
    return datetime.fromisoformat(s)


def first_healthy(events_text: str) -> datetime | None:
    """Time of the first `health_status: healthy` event, from `docker events --format json` lines.

    The inspect health Log keeps only the last 5 checks, so it cannot give the first healthy moment after a reboot.
    """
    ts = []
    for line in events_text.splitlines():
        if not line.strip():
            continue
        e = json.loads(line)
        if str(e.get("Action") or e.get("status") or "").startswith("health_status: healthy"):
            ts.append(datetime.fromtimestamp(int(e["timeNano"]) / 1e9, UTC))
    return min(ts) if ts else None


def boot_time() -> datetime:
    p = c.run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString('o')"])  # noqa: E501
    return parse_ts(p.stdout)


def main() -> int:
    args = c.parse_args(__doc__, lambda ap: (ap.add_argument("--mode", required=True, choices=MODES),
                                              ap.add_argument("--container", default="dsagents-postgres-1")))
    booted = boot_time()
    now = datetime.now(UTC)
    p = c.run(["docker", "events", "--since", str(int(booted.timestamp())), "--until", str(int(now.timestamp()) + 1),
               "--filter", f"container={args.container}", "--filter", "event=health_status", "--format", "json"])
    if p.returncode:
        raise RuntimeError(f"docker events {args.container} failed: {p.stderr.strip()[:200]}")
    healthy = first_healthy(p.stdout)
    if healthy is None:
        raise RuntimeError("no health_status: healthy event for the container since boot (is the stack up and healthy?)")
    secs = round((healthy.astimezone(UTC) - booted.astimezone(UTC)).total_seconds(), 1)
    print(c.table(["mode", "boot -> postgres healthy (s)"], [[args.mode, secs]]))
    if args.json:
        path = c.OUT_DIR / "0002-boot.json"
        old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        modes = old.get("modes", {})
        modes[args.mode] = {"boot_to_healthy_s": secs, "booted_at": booted.isoformat(), "healthy_at": healthy.isoformat()}
        print("wrote", c.write_json("0002", "boot", {"spike": "boot", "host": c.host_facts(), "modes": modes}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
