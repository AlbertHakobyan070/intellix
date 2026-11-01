"""Hermetic tests for the M0 spike helpers: statistics, table, version/`free` parsing, subprocess faked."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "spikes"))
import _common as c  # noqa: E402
import boot  # noqa: E402
import cas_throughput  # noqa: E402


def test_median_and_p95():
    assert c.median([3, 1, 2]) == 2
    assert c.median([1, 2, 3, 4]) == 2.5
    assert c.p95([1, 2, 3]) == 3
    assert c.p95(list(range(1, 101))) == 95


def test_table_aligns_columns():
    out = c.table(["a", "bb"], [["x", 1], ["longer", 22]]).splitlines()
    assert out[0].split() == ["a", "bb"]
    assert out[1].split() == ["-", "--"] or set(out[1].replace(" ", "")) == {"-"}
    assert out[3].startswith("longer")
    assert len(out) == 4


def test_parse_docker_version():
    assert c.parse_docker_version("29.9.2") == (29, 9, 2)
    assert c.parse_docker_version("Docker version 27.3.1, build abc") == (27, 3, 1)
    assert c.parse_docker_version("") is None


def test_parse_free_used_mb():
    txt = "              total        used        free\nMem:           7900        1234        5000\nSwap:             0           0           0\n"  # noqa: E501
    assert c.parse_free_used_mb(txt) == 1234
    assert c.parse_free_used_mb("nothing") is None


def test_docker_version_uses_faked_subprocess(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "27.5.0\n", ""))
    assert c.docker_version() == "27.5.0"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "no daemon"))
    assert c.docker_version() == ""


def test_run_check_raises(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 2, "", "boom"))
    with pytest.raises(RuntimeError, match="boom"):
        c.run(["x"], check=True)


def test_write_json_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(c, "OUT_DIR", tmp_path)
    assert c.write_json("0003", "cas_throughput", {"a": 1}).name == "0003-cas_throughput.json"
    assert c.write_json("", "volume_subpath", {}).name == "volume_subpath.json"


def test_cas_summarize():
    s = cas_throughput.summarize({"big_s": [10, 20, 30], "small_s": [5, 5, 5]}, 1000, 10000)
    assert s["big_mb_per_s_median"] == 50.0
    assert s["big_s_p95"] == 30
    assert s["small_files_per_s_median"] == 2000.0


def test_boot_timestamps_and_first_healthy():
    assert boot.parse_ts("2026-11-01T10:00:00.123456789Z").microsecond == 123456
    assert boot.parse_ts("2026-11-01T10:00:00Z").second == 0


def _ev(status, sec, key="Action"):
    import json
    return json.dumps({key: status, "timeNano": int((1_800_000_000 + sec) * 1e9)})


def test_first_healthy_uses_events_not_rolled_log():
    text = os.linesep.join([_ev("health_status: unhealthy", 5), _ev("health_status: healthy", 30),
                            _ev("health_status: healthy", 40)])
    assert boot.first_healthy(text).timestamp() == 1_800_000_030
    assert boot.first_healthy("") is None
    legacy = _ev("health_status: healthy", 7, key="status")  # pre-Engine-29 shape
    assert boot.first_healthy(legacy).timestamp() == 1_800_000_007


def test_cas_ntfs_dir_is_under_ds_agents_runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    mounts = []

    def fake_run(cmd, timeout=600, check=False):
        if cmd[:2] == ["docker", "run"]:
            mounts.append(cmd[cmd.index("-v") + 1])
            if len(mounts) == 2:
                raise subprocess.TimeoutExpired(cmd, timeout)
            return subprocess.CompletedProcess(cmd, 0, '{"big_s": [1], "small_s": [1]}', "")
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(c, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["cas_throughput.py"])
    with pytest.raises(subprocess.TimeoutExpired):
        cas_throughput.main()
    assert Path(mounts[1].rsplit(":/bench", 1)[0]).parent == tmp_path / "runtime"


def test_boot_main_reads_events_even_when_log_only_has_late_checks(monkeypatch):
    calls = []

    def fake_run(cmd, timeout=600, check=False):
        calls.append(cmd)
        out = _ev("health_status: healthy", 30) if cmd[1] == "events" else "2026-11-01T10:00:00.0000000Z"
        return subprocess.CompletedProcess(cmd, 0, out, "")
    monkeypatch.setattr(c, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["boot.py", "--mode", "docker-desktop"])
    assert boot.main() == 0
    assert not any(cmd[1] == "inspect" for cmd in calls)


def test_host_reach_requires_dsa_core(monkeypatch):
    import host_reach
    monkeypatch.setattr(sys, "argv", ["host_reach.py"])
    calls = []
    monkeypatch.setattr(c, "run", lambda cmd, **k: calls.append(cmd) or subprocess.CompletedProcess(cmd, 1, "", ""))
    with pytest.raises(RuntimeError, match="docker compose up"):
        host_reach.main()
    assert not any("create" in cmd for cmd in calls)


def test_cas_rejects_non_multiple_of_8(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["cas_throughput.py", "--big-mb", "100"])
    with pytest.raises(ValueError, match="multiple of 8"):
        cas_throughput.main()


def test_cas_removes_named_container_on_timeout(monkeypatch):
    calls = []

    def fake_run(cmd, timeout=600, check=False):
        calls.append(cmd)
        if cmd[:2] == ["docker", "run"]:
            raise subprocess.TimeoutExpired(cmd, timeout)
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(c, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["cas_throughput.py"])
    with pytest.raises(subprocess.TimeoutExpired):
        cas_throughput.main()
    run_cmd = next(x for x in calls if x[:2] == ["docker", "run"])
    name = run_cmd[run_cmd.index("--name") + 1]
    assert ["docker", "rm", "-f", name] in calls
