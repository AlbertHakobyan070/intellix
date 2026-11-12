"""Spike 0006: WSL2 VM memory (`free -m` inside the VM, `vmmem*` working set on Windows) for a labelled state.

Run once per state, label it: `--state idle`, `--state postgres`, `--state noetrix` (start the service yourself first).
Read-only; the JSON merges one entry per state, so re-running a state replaces its entry.
"""
from __future__ import annotations

import json

import _common as c

PS = "(Get-Process vmmem*,vmmemWSL -ErrorAction SilentlyContinue | Measure-Object WorkingSet64 -Sum).Sum / 1MB"


def vmmem_mb() -> float | None:
    p = c.run(["powershell", "-NoProfile", "-Command", PS])
    try:
        return round(float(p.stdout.strip()), 1)
    except ValueError:
        return None


def main() -> int:
    args = c.parse_args(__doc__, lambda ap: ap.add_argument("--state", default="idle", choices=["idle", "postgres", "noetrix"]))
    f = c.run(["wsl", "-e", "free", "-m"])
    used = c.parse_free_used_mb(f.stdout.replace("\0", ""))
    if used is None:
        raise RuntimeError(f"cannot parse `wsl -e free -m`: {f.stdout[:200]!r} {f.stderr[:200]!r}")
    row = {"free_used_mb": used, "vmmem_mb": vmmem_mb()}
    print(c.table(["state", "free -m used MB", "vmmem MB"], [[args.state, row["free_used_mb"], row["vmmem_mb"]]]))
    if args.json:
        path = c.OUT_DIR / "0006-wsl_memory.json"
        old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        states = old.get("states", {})
        states[args.state] = row
        print("wrote", c.write_json("0006", "wsl_memory", {"spike": "wsl_memory", "host": c.host_facts(), "states": states}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
