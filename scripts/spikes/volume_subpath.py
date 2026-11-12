"""Spike (TRD): Docker Engine version and a `--mount type=volume,volume-subpath=x` probe. Leaves no residue."""
from __future__ import annotations

import uuid

import _common as c

IMAGE = "alpine:3.20"


def main() -> int:
    args = c.parse_args(__doc__)
    ver = c.docker_version()
    vol = f"dsa_spike_subpath_{uuid.uuid4().hex[:8]}"
    probe = {"ok": False, "detail": ""}
    try:
        c.run(["docker", "volume", "create", vol], check=True)
        # seed x/hello inside the volume, then mount only the subpath x
        c.run(["docker", "run", "--rm", "-v", f"{vol}:/v", IMAGE, "sh", "-c", "mkdir -p /v/x && echo hi > /v/x/hello"], check=True)  # noqa: E501
        p = c.run(["docker", "run", "--rm", "--mount", f"type=volume,src={vol},dst=/m,volume-subpath=x", IMAGE, "cat", "/m/hello"])  # noqa: E501
        probe = {"ok": p.returncode == 0 and p.stdout.strip() == "hi", "detail": (p.stdout + p.stderr).strip()[:200]}
    finally:
        c.run(["docker", "volume", "rm", "-f", vol])
    data = {"spike": "volume_subpath", "host": c.host_facts(), "engine_version": ver,
            "engine_tuple": c.parse_docker_version(ver), "subpath_supported": probe["ok"], "probe_detail": probe["detail"]}
    print(c.table(["engine", "subpath_supported", "detail"], [[ver or "n/a", probe["ok"], probe["detail"] or "-"]]))
    if args.json:
        print("wrote", c.write_json("", "volume_subpath", data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
