"""Run the demo chains end to end and audit them (docs/guides/demo-chains.md).

Usage, from the checkout with the stack up (`docker compose -p dsagents up -d`), Noetrix and ARGUS running:

    python scripts/demo_chains.py [-k <pytest -k expression>] [--skip-smoke]

1. `dsa doctor` must pass, and its `noetrix` and `argus` rows must read `ok` (doctor itself only warns for them,
   since the platform runs without them; the chains need both), else nothing runs.
2. Chain (a), `tests/live/test_smoke_t1.py` (T1 profile, chart and test), unless `--skip-smoke`.
3. Chains (b) to (e), `tests/live/test_chains.py`, each writing `var/chains/<chain>.json`.
4. `dsa replay <run> --audit` in the orchestrator container for every chain that recorded a run: the run is re-executed from
   its journal and every model request and artifact must hash equal, with no provider call.

Prints one line per chain and exits 1 when any step fails. It spends real model budget (a full pass is a few USD) and
reads no secret: the console sign-in is the smoke test's own.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "chains"
ORCHESTRATOR = "dsagents-orchestrator-1"


def _run(cmd: list[str]) -> int:
    print("$", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=ROOT).returncode


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("-k", default=None, help="pytest -k expression to pick chains, e.g. 'b or d'")
    ap.add_argument("--skip-smoke", action="store_true", help="do not run chain (a)")
    args = ap.parse_args()
    py = sys.executable
    print("$ dsa doctor", flush=True)
    doctor = subprocess.run([py, "-m", "ds_agents.cli", "doctor"], cwd=ROOT, capture_output=True, text=True)
    print(doctor.stdout, end="")
    rows = {p[0]: p[1] for p in (line.split() for line in doctor.stdout.splitlines()) if len(p) > 1}
    need = [name for name in ("noetrix", "argus") if rows.get(name) != "ok"]
    if doctor.returncode != 0 or need:
        print(f"dsa doctor: fix the setup first ({', '.join(need) or 'exit ' + str(doctor.returncode)})")
        return 1
    failed = []
    if not args.skip_smoke and _run([py, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", "live",
                                     "tests/live/test_smoke_t1.py"]) != 0:
        failed.append("a: smoke")
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.json"):
        old.unlink()
    cmd = [py, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", "live", "-rA", "tests/live/test_chains.py"]
    if _run(cmd + (["-k", args.k] if args.k else [])) != 0:
        failed.append("chains: pytest")
    rows = []
    for record in sorted(OUT.glob("*.json")):
        chain = json.loads(record.read_text(encoding="utf-8"))
        audit = "-"
        if chain["status"] == "completed":
            proc = subprocess.run(["docker", "exec", ORCHESTRATOR, "dsa", "replay", chain["run_id"], "--audit"],
                                  capture_output=True, text=True)
            audit = (proc.stdout.strip().splitlines() or ["(no output)"])[-1]
            if proc.returncode != 0:
                failed.append(f"{chain['chain']}: replay")
        rows.append(f"{chain['chain']:<20} {chain['status']:<10} {chain['run_id']}  {audit}")
        rows += [f"{'':<20} decision: {d}" for d in chain["decisions"]]
    print("\n".join(["", "chain                status     run", *rows]))
    print("\nall chains passed" if not failed else f"\nfailed: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
