"""Spike 0004: reach Noetrix, ARGUS and FreeLLMAPI from a container on dsa_core via host.docker.internal.

Prints HTTP status and latency only (no auth is sent, nothing secret is printed). For Noetrix it also sends a request with a
different Host header to show the `security.allowed_hosts` behaviour.
"""
from __future__ import annotations

import json

import _common as c

IMAGE = "python:3.12-slim"
NETWORK = "dsagents_dsa_core"  # compose project "dsagents" + network "dsa_core"
TARGETS = [("noetrix", 8051, "/"), ("argus", 8787, "/"), ("freellmapi", 3001, "/")]
PROBE = r"""
import json, sys, time, urllib.request, urllib.error
out = []
for name, port, path, host in json.loads(sys.argv[1]):
    req = urllib.request.Request(f"http://host.docker.internal:{port}{path}")
    if host:
        req.add_header("Host", host)
    t0 = time.perf_counter()
    try:
        code = urllib.request.urlopen(req, timeout=10).status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception as e:
        code = type(e).__name__
    out.append({"target": name, "host_header": host or "default", "status": code,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1)})
print(json.dumps(out))
"""


def main() -> int:
    args = c.parse_args(__doc__)
    probes = [(n, p, path, "") for n, p, path in TARGETS] + [("noetrix", 8051, "/", "127.0.0.1:8051")]
    if c.run(["docker", "network", "inspect", NETWORK]).returncode:
        raise RuntimeError(f"network {NETWORK} is missing: run `docker compose up -d` first (no fallback network is used)")
    p = c.run(["docker", "run", "--rm", "--network", NETWORK, IMAGE, "python", "-c", PROBE, json.dumps(probes)])
    if p.returncode:
        raise RuntimeError(f"probe container failed: {p.stderr.strip()[:300]}")
    rows = json.loads(p.stdout.strip().splitlines()[-1])
    print(c.table(["target", "host_header", "status", "latency_ms"], [[r["target"], r["host_header"], r["status"], r["latency_ms"]] for r in rows]))  # noqa: E501
    if args.json:
        data = {"spike": "host_reach", "host": c.host_facts(), "network": NETWORK, "results": rows}  # noqa: E501
        print("wrote", c.write_json("0004", "host_reach", data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
