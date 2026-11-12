"""Spike 0003: CAS commit throughput, ext4 named volume vs NTFS bind mount.

Workloads (each repeated --reps times, default 3): one 1 GB blob (stand-in for a Parquet file) and 10 000 small files; every
write is write + fsync + rename + sha256. Runs inside one throw-away container; the volume and the temp dir are removed.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import uuid

import _common as c

from ds_agents.config import paths

IMAGE = "python:3.12-slim"
BENCH = r"""
import hashlib, json, os, sys, time
root, reps, big_mb, small_n = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
chunk = os.urandom(8 << 20)
def commit(path, parts):
    h = hashlib.sha256(); tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        for p in parts:
            f.write(p); h.update(p)
        f.flush(); os.fsync(f.fileno())
    os.rename(tmp, path)
    return h.hexdigest()
big, small = [], []
for r in range(reps):
    d = os.path.join(root, f"r{r}"); os.makedirs(d)
    t = time.perf_counter(); commit(os.path.join(d, "big.parquet"), [chunk] * (big_mb // 8)); big.append(time.perf_counter() - t)
    t = time.perf_counter()
    for i in range(small_n):
        commit(os.path.join(d, f"f{i}"), [b"x" * 1024 + str(i).encode()])
    small.append(time.perf_counter() - t)
    for n in os.listdir(d): os.remove(os.path.join(d, n))
    os.rmdir(d)
print(json.dumps({"big_s": big, "small_s": small}))
"""


def summarize(raw: dict, big_mb: int, small_n: int) -> dict:
    return {"big_mb_per_s_median": round(big_mb / c.median(raw["big_s"]), 1),
            "big_s_median": round(c.median(raw["big_s"]), 3), "big_s_p95": round(c.p95(raw["big_s"]), 3),
            "small_files_per_s_median": round(small_n / c.median(raw["small_s"]), 1),
            "small_s_median": round(c.median(raw["small_s"]), 3), "small_s_p95": round(c.p95(raw["small_s"]), 3), "raw": raw}


def main() -> int:
    args = c.parse_args(__doc__, lambda ap: (ap.add_argument("--reps", type=int, default=3), ap.add_argument(
        "--big-mb", type=int, default=1024), ap.add_argument("--small", type=int, default=10000)))
    if args.big_mb % 8:
        raise ValueError("--big-mb must be a multiple of 8 (the bench writes 8 MB chunks)")
    vol = f"dsa_spike_cas_{uuid.uuid4().hex[:8]}"
    runtime = paths().home / "runtime"  # the NTFS tree the CAS would really use, not %TEMP%
    runtime.mkdir(parents=True, exist_ok=True)
    ntfs = tempfile.mkdtemp(prefix="dsa_spike_cas_", dir=runtime)
    results = {}
    names: list[str] = []
    try:
        c.run(["docker", "volume", "create", vol], check=True)
        for label, mount, path in [("ext4_named_volume", f"{vol}:/bench", "/bench"), ("ntfs_bind_mount", f"{ntfs}:/bench", "/bench")]:  # noqa: E501
            cname = f"dsa_spike_cas_{uuid.uuid4().hex[:8]}"
            names.append(cname)
            p = c.run(["docker", "run", "--rm", "--name", cname, "-v", mount,
                       IMAGE, "python", "-c", BENCH, path, str(args.reps), str(args.big_mb),
                       str(args.small)], timeout=3600 * args.reps)  # NTFS needs ~30 min per full-size rep
            if p.returncode:
                raise RuntimeError(f"{label}: {p.stderr.strip()[:300]}")
            results[label] = summarize(json.loads(p.stdout.strip().splitlines()[-1]), args.big_mb, args.small)
    finally:
        for n in names:
            c.run(["docker", "rm", "-f", n])
        c.run(["docker", "volume", "rm", "-f", vol])
        shutil.rmtree(ntfs)
    print(c.table(["target", "1GB MB/s (med)", "1GB s (med/p95)", "small files/s (med)", "small s (med/p95)"],
                  [[k, v["big_mb_per_s_median"], f"{v['big_s_median']}/{v['big_s_p95']}", v["small_files_per_s_median"],
                    f"{v['small_s_median']}/{v['small_s_p95']}"] for k, v in results.items()]))
    if args.json:
        data = {"spike": "cas_throughput", "host": {**c.host_facts(), "ntfs_dir": ntfs}, "reps": args.reps, "big_mb": args.big_mb, "small_files": args.small,  # noqa: E501
                "results": results}
        print("wrote", c.write_json("0003", "cas_throughput", data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
