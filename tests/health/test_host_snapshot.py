"""M4-11: the host snapshot writer and ``dsa host snapshot`` (docs/contracts/M4a.md §8; ADR-0008 §1.3 f and amendment A4).

Hermetic: the writer's sources are replaced by fakes, ``wsl`` and ``nvidia-smi`` are never run, and no Docker call is made. The
one subprocess test starts the installed copy with ``-I -S`` and an empty ``PYTHONPATH`` over the real Windows sources (local
syscalls and registry reads only), fakes ``_wsl`` and has one sleeping command (nvidia-smi)."""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import textwrap
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ds_agents import cli, cli_host, host_snapshot
from ds_agents.sandboxd.contract import HostSnapshot

SRC = Path(host_snapshot.__file__)
REAL_PRODUCT_VERSION = host_snapshot._product_version
WSL_TEXT = ("WSL version: 3.0.3.0\r\nKernel version: 6.18.54.1-1\r\nWSLg version: 1.0.71\r\nMSRDC version: 1.2.6353\r\n"
            "Direct3D version: 1.611.1-81528511\r\nDXCore version: 10.0.26100.1-240331-1435.ge-release\r\n"
            "Windows version: 10.0.26300.1\r\n")
UTF16 = b"\xff\xfe" + WSL_TEXT.encode("utf-16-le")
UTF8 = WSL_TEXT.encode("utf-8")


def good_sources() -> tuple[dict, dict]:
    phase1 = {
        "cpu": lambda: {"cpu_model": "Test CPU", "logical_processors": 12},
        "disk:A:": lambda: {"disks": [{"name": "A:", "total_bytes": 10, "free_bytes": 4}]},
        "wslconfig": lambda: {"wslconfig": {"memory": "8GB", "swap": "0", "processors": None}},
        "gpus": lambda: {"gpus": [{"index": 0, "name": "GPU", "vram_total_bytes": 8 * 2**30, "vram_used_bytes": 2**20,
                                   "compute_cap": "6.1", "driver": "582.78"}]},
        "wsl": lambda: {"wsl_version": "3.0.3.0", "wsl_kernel_version": "6.18.54.1-1"},
    }
    phase2 = {
        "commit": lambda: {"ram_total_bytes": 2**34, "ram_available_bytes": 2**32, "commit_limit_bytes": 2**36,
                           "commit_used_bytes": 2**35, "kernel_paged_bytes": 2**29, "handles": 90000},
        "vmmem": lambda: {"vm_private_bytes": 2**32},
    }
    return phase1, phase2


def run_main(tmp_path, phase1=None, phase2=None, **kw) -> int:
    g1, g2 = good_sources()
    return host_snapshot.main(["--drives", "A:"], host_dir=tmp_path, sources=(phase1 or g1, phase2 or g2), deadline_s=2.0,
                              watchdog_s=60.0, **kw)


def snap(tmp_path) -> dict:
    return json.loads((tmp_path / "host_snapshot.json").read_text(encoding="utf-8"))


# --- the file: standard library only, the schema, the golden ------------------------------------------------------------------

def test_the_writer_imports_only_the_standard_library():
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level == 0 and n.module}
    assert names and names <= set(sys.stdlib_module_names), sorted(names - set(sys.stdlib_module_names))


def test_a_full_run_writes_a_snapshot_that_passes_the_schema_with_the_writers_own_sha(tmp_path):
    assert run_main(tmp_path) == 0
    raw = snap(tmp_path)
    model = HostSnapshot.model_validate(raw)
    assert model.errors == () and model.wsl_version == "3.0.3.0" and model.wsl_kernel_version == "6.18.54.1-1"
    assert model.writer_sha256 == hashlib.sha256(SRC.read_bytes()).hexdigest()
    assert model.commit_limit_bytes == 2**36 and model.vm_private_bytes == 2**32 and model.disks[0].name == "A:"
    assert datetime.fromisoformat(model.taken_at).tzinfo is not None
    assert not list(tmp_path.glob("*.tmp"))                                     # the temporary file is gone


# --- ADR-0008 §1.3 f: deadlines, errors, atomic write, log ---------------------------------------------------------------------

def test_a_failing_source_is_named_and_its_fields_are_null_and_the_snapshot_is_still_written(tmp_path):
    p1, p2 = good_sources()

    def boom():
        raise OSError("nvidia-smi is not installed")
    p1["gpus"], p2["vmmem"] = boom, boom
    assert run_main(tmp_path, p1, p2) == 0
    raw = snap(tmp_path)
    assert raw["errors"] == ["gpus", "vmmem"] and raw["gpus"] is None and raw["vm_private_bytes"] is None
    assert raw["commit_limit_bytes"] == 2**36                                    # the other sources are unaffected
    HostSnapshot.model_validate(raw)


def test_a_failing_drive_keeps_its_entry_with_null_sizes_and_is_named(tmp_path):
    p1, p2 = good_sources()
    p1["disk:A:"] = lambda: (_ for _ in ()).throw(OSError("no such drive"))
    run_main(tmp_path, p1, p2)
    raw = snap(tmp_path)
    assert raw["disks"] == [{"name": "A:", "total_bytes": None, "free_bytes": None}] and raw["errors"] == ["disk:A:"]


def test_a_source_that_misses_its_deadline_is_named_and_never_blocks_the_write(tmp_path):
    p1, p2 = good_sources()
    p1["wsl"] = lambda: time.sleep(30) or {}
    started = time.monotonic()
    assert host_snapshot.main(["--drives", "A:"], host_dir=tmp_path, sources=(p1, p2), deadline_s=0.3, watchdog_s=60.0) == 0
    assert time.monotonic() - started < 10
    raw = snap(tmp_path)
    assert raw["errors"] == ["wsl"] and raw["wsl_version"] is None and raw["wsl_kernel_version"] is None


def test_the_commit_counters_and_vmmem_are_read_after_every_other_source(tmp_path):
    order: list[str] = []
    p1, p2 = good_sources()
    for name, fn in list(p1.items()):
        p1[name] = lambda fn=fn, name=name: (order.append(name), fn())[1]
    for name, fn in list(p2.items()):
        p2[name] = lambda fn=fn, name=name: (order.append(name), fn())[1]
    run_main(tmp_path, p1, p2)
    assert set(order[-2:]) == {"commit", "vmmem"} and len(order) == 7


def test_the_snapshot_is_replaced_through_a_temporary_file_in_its_own_folder(tmp_path, monkeypatch):
    calls: list[tuple[Path, Path, bool]] = []
    real = os.replace

    def replace(src, dst):
        calls.append((Path(src), Path(dst), Path(src).exists() and json.loads(Path(src).read_text("utf-8"))["schema_v"] == 1))
        real(src, dst)
    monkeypatch.setattr(host_snapshot.os, "replace", replace)
    run_main(tmp_path)
    assert len(calls) == 1 and calls[0][0].parent == tmp_path and calls[0][1] == tmp_path / "host_snapshot.json" and calls[0][2]


def test_the_log_grows_by_one_line_a_run_and_files_older_than_30_days_go(tmp_path):
    log = tmp_path / "log"
    log.mkdir()
    utc_today = datetime.now(UTC).date()          # the writer's clock is UTC; date.today() is local and differs near midnight
    old = (utc_today - timedelta(days=31)).isoformat()
    keep = (utc_today - timedelta(days=29)).isoformat()
    (log / f"{old}.jsonl").write_text("x\n")
    (log / f"{keep}.jsonl").write_text("x\n")
    (log / "notes.txt").write_text("not a log file\n")
    run_main(tmp_path)
    run_main(tmp_path)
    today = log / f"{utc_today.isoformat()}.jsonl"
    lines = today.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and json.loads(lines[1]) == snap(tmp_path)            # the same record as the snapshot file
    assert not (log / f"{old}.jsonl").exists() and (log / f"{keep}.jsonl").exists() and (log / "notes.txt").exists()


def test_the_watchdog_ends_the_process_after_its_deadline():
    codes: list[int] = []
    timer = host_snapshot.start_watchdog(0.1, codes.append)
    deadline = time.monotonic() + 5
    while not codes and time.monotonic() < deadline:
        time.sleep(0.02)
    timer.cancel()
    assert codes == [host_snapshot.WATCHDOG_EXIT]


def test_two_phases_of_deadlines_and_the_write_fit_inside_the_watchdog():
    assert 2 * host_snapshot.SOURCE_DEADLINE_S + 3 <= host_snapshot.WATCHDOG_S


def test_a_hanging_source_in_each_phase_still_leaves_a_snapshot_before_the_watchdog(tmp_path):
    """At the code's own ratio (deadline : watchdog), scaled down 30x: the write must come before exit_fn."""
    release = threading.Event()
    written_at: list[float] = []
    fired_at: list[float] = []
    p1, p2 = good_sources()
    p1["disk:G:"] = lambda: release.wait(30) and {}
    p2["commit"] = lambda: release.wait(30) and {}
    real = host_snapshot.write_snapshot
    try:
        host_snapshot.write_snapshot = lambda d, r: (real(d, r), written_at.append(time.monotonic()))
        host_snapshot.main(["--drives", "A:"], host_dir=tmp_path, sources=(p1, p2),
                           deadline_s=host_snapshot.SOURCE_DEADLINE_S / 10,
                           watchdog_s=host_snapshot.WATCHDOG_S / 10, exit_fn=lambda c: fired_at.append(time.monotonic()))
    finally:
        host_snapshot.write_snapshot = real
        release.set()
    assert written_at and not fired_at
    assert set(snap(tmp_path)["errors"]) == {"disk:G:", "commit"}


def test_main_arms_the_watchdog(tmp_path):
    release = threading.Event()
    codes: list[int] = []
    p1, p2 = good_sources()
    p1["wsl"] = lambda: release.wait(30) and {}
    try:
        host_snapshot.main(["--drives", "A:"], host_dir=tmp_path, sources=(p1, p2), deadline_s=5, watchdog_s=0.2,
                           exit_fn=codes.append)
        assert codes == [host_snapshot.WATCHDOG_EXIT]
    finally:
        release.set()
    assert host_snapshot.WATCHDOG_S == 30.0 and host_snapshot.SOURCE_DEADLINE_S < host_snapshot.WATCHDOG_S


def test_a_copy_that_is_not_in_a_bin_folder_refuses_to_write(tmp_path, capsys):
    assert host_snapshot.main([], sources=good_sources(), watchdog_s=60.0) == 2   # this file lives in src/ds_agents, not bin
    assert "bin" in capsys.readouterr().err and not (SRC.parent.parent / "host_snapshot.json").exists()


# --- wsl --version (M4a §8; unverified encoding, both are parsed)

@pytest.mark.parametrize("data", [UTF16, UTF16[2:], UTF8, b"\xef\xbb\xbf" + UTF8], ids=["utf16-bom", "utf16", "utf8", "utf8-bom"])
def test_wsl_version_and_kernel_parse_from_utf16le_and_utf8(data):
    assert host_snapshot.parse_wsl_version(data) == ("3.0.3.0", "6.18.54.1-1")


@pytest.mark.parametrize("data", [
    b"", b"Unknown option", "WSL version: 3.0.3.0\r\n".encode("utf-16-le"), b"Kernel version: 6.1\n",
    b"WSLg version: 1.0.71\nKernel version: 6.1.1\n"], ids=["empty", "usage", "no-kernel", "no-wsl", "wslg-only"])
def test_an_unparseable_answer_raises(data):
    with pytest.raises(ValueError, match="wsl --version"):
        host_snapshot.parse_wsl_version(data)


def kernel_image(version: bytes = b"6.18.54.1-microsoft-standard-WSL2 (root@build) #1 SMP", magic: bytes = b"HdrS",
                 nul: bool = True) -> bytes:
    """A synthetic bzImage prefix: magic at 0x202, the u16 at 0x20E giving the string's offset minus 0x200."""
    raw = bytearray(0x400)
    raw[0x202:0x206] = magic
    struct.pack_into("<H", raw, 0x20E, 0x100)
    raw[0x300:0x300 + len(version)] = version
    if not nul:
        raw[0x300 + len(version):] = b"x" * (len(raw) - 0x300 - len(version))
    return bytes(raw)


@pytest.fixture
def wsl_dir(tmp_path, monkeypatch):
    root = tmp_path / "Program Files"
    (root / "WSL" / "tools").mkdir(parents=True)
    (root / "WSL" / "wsl.exe").write_bytes(b"MZ")
    (root / "WSL" / "tools" / "kernel").write_bytes(kernel_image())
    monkeypatch.setenv("ProgramFiles", str(root))
    seen = []
    monkeypatch.setattr(host_snapshot, "_product_version", lambda path: seen.append(path) or "3.0.3.0")
    return root / "WSL", seen


def test_the_wsl_source_reads_the_files_not_the_command(wsl_dir, monkeypatch):
    monkeypatch.setattr(host_snapshot, "_run_cmd", lambda *a, **k: pytest.fail("wsl must not be run"))
    folder, seen = wsl_dir
    assert host_snapshot._wsl() == {"wsl_version": "3.0.3.0", "wsl_kernel_version": "6.18.54.1-microsoft-standard-WSL2"}
    assert seen == [folder / "wsl.exe"]


@pytest.mark.parametrize("breakage", ["no-kernel", "no-exe", "bad-magic", "no-nul", "no-version-resource", "short"])
def test_a_missing_or_malformed_wsl_file_gives_null_fields_and_names_wsl(tmp_path, monkeypatch, wsl_dir, breakage):
    folder, _ = wsl_dir
    kernel = folder / "tools" / "kernel"
    if breakage == "no-kernel":
        kernel.unlink()
    elif breakage == "no-exe":
        monkeypatch.setattr(host_snapshot, "_product_version", REAL_PRODUCT_VERSION)
        (folder / "wsl.exe").unlink()
    elif breakage == "bad-magic":
        kernel.write_bytes(kernel_image(magic=b"XXXX"))
    elif breakage == "no-nul":
        kernel.write_bytes(kernel_image(nul=False))
    elif breakage == "short":
        kernel.write_bytes(bytes(100))
    else:
        monkeypatch.setattr(host_snapshot, "_product_version", lambda path: (_ for _ in ()).throw(OSError("no version resource")))
    p1, p2 = good_sources()
    p1["wsl"] = host_snapshot._wsl
    run_main(tmp_path / "out", p1, p2)
    raw = snap(tmp_path / "out")
    assert raw["wsl_version"] is None and raw["wsl_kernel_version"] is None and raw["errors"] == ["wsl"]


def test_the_real_wsl_files_parse_when_this_pc_has_wsl():
    root = Path(os.environ.get("ProgramFiles", "")) / "WSL"
    if not (root / "wsl.exe").is_file() or not (root / "tools" / "kernel").is_file():
        pytest.skip("no %ProgramFiles%/WSL here")
    got = host_snapshot._wsl()
    assert re.fullmatch(r"\d+(\.\d+){3}", got["wsl_version"]) and got["wsl_kernel_version"][0].isdigit()
    # the string-table ProductVersion (Revision 15's measured 3.0.3.0), read independently; the fixed dwProductVersion is 5.0.1.1
    command = f"(Get-Item '{root / 'wsl.exe'}').VersionInfo.ProductVersion"
    shown = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                           capture_output=True, text=True, timeout=60).stdout.strip()
    assert got["wsl_version"] == shown


def test_a_wsl_source_snapshot_passes_the_host_gate_with_the_verified_wsl_version(tmp_path, wsl_dir):
    from ds_agents.sandboxd.admission import HostGate

    p1, p2 = good_sources()
    p1["wsl"] = host_snapshot._wsl
    run_main(tmp_path / "out", p1, p2)
    model = HostSnapshot.model_validate(snap(tmp_path / "out"))
    gate = HostGate(mode="required", fresh_s=60, wsl_min=(3, 0, 3, 0), wsl_verified=(3, 0, 3, 0), vm_kernel=(6, 18, 54, 1))
    gate.update(model, 1.0)
    assert not gate.unpatched


def test_a_command_that_exits_non_zero_is_a_failure(monkeypatch):
    monkeypatch.setattr(host_snapshot.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 1, b"usage", b""))
    with pytest.raises(RuntimeError, match="exited 1"):
        host_snapshot._run_cmd(["wsl", "--version"])


# --- the other sources' parsers -------------------------------------------------------------------------------------------------

def test_nvidia_smi_csv_gives_bytes_and_the_compute_capability(monkeypatch):
    seen = []
    out = b"0, NVIDIA GeForce GTX 1070 Ti, 8192, 1056, 6.1, 582.78\r\n1, NVIDIA GeForce GTX 1070 Ti, 8192, 1, 6.1, 582.78\r\n"
    monkeypatch.setattr(host_snapshot, "_run_cmd", lambda argv, timeout=10: seen.append((argv, timeout)) or out)
    gpus = host_snapshot._gpus()["gpus"]
    assert seen[0][0][:2] == ["nvidia-smi", "--query-gpu=index,name,memory.total,memory.used,compute_cap,driver_version"]
    assert seen[0][0][2] == "--format=csv,noheader,nounits" and seen[0][1] == 10
    assert gpus[0] == {"index": 0, "name": "NVIDIA GeForce GTX 1070 Ti", "vram_total_bytes": 8192 * 2**20,
                       "vram_used_bytes": 1056 * 2**20, "compute_cap": "6.1", "driver": "582.78"}
    assert gpus[1]["vram_used_bytes"] == 2**20
    monkeypatch.setattr(host_snapshot, "_run_cmd", lambda argv, timeout=10: b"")
    with pytest.raises(ValueError):
        host_snapshot._gpus()


def test_wslconfig_keeps_the_raw_values_and_none_for_absent_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert host_snapshot._wslconfig() == {"wslconfig": {"memory": None, "swap": None, "processors": None}}   # no file
    config = "# top\n[wsl2]\nmemory=8GB # cap\nswap = 0\n[experimental]\nmemory=1\n"
    (tmp_path / ".wslconfig").write_text(config, encoding="utf-8")
    assert host_snapshot._wslconfig() == {"wslconfig": {"memory": "8GB", "swap": "0", "processors": None}}


def _entry(name: str, private: int, nxt: int, buffer_at: int, name_at: int) -> bytes:
    raw = bytearray(208)
    struct.pack_into("<I", raw, 0, nxt)
    encoded = name.encode("utf-16-le")
    struct.pack_into("<HH", raw, 56, len(encoded), len(encoded))
    struct.pack_into("<Q", raw, 64, buffer_at + name_at)
    struct.pack_into("<Q", raw, 200, private)
    return bytes(raw)


def test_the_process_list_parser_finds_vmmemwsl_private_bytes():
    base = 0x7000_0000_0000
    names = "notepad.exe".encode("utf-16-le") + "vmmemWSL".encode("utf-16-le")
    blob = _entry("notepad.exe", 5, 208, base, 416) + _entry("vmmemWSL", 6_442_450_944, 0, base, 416 + 22) + names
    assert host_snapshot._private_bytes(blob, base, "vmmemWSL") == 6_442_450_944
    with pytest.raises(LookupError, match="other"):
        host_snapshot._private_bytes(blob, base, "other")


# --- the isolated run: -I -S, an empty PYTHONPATH, the installed layout, one sleeping command (nvidia-smi), _wsl faked

def test_the_installed_copy_runs_isolated_and_a_sleeping_command_still_leaves_a_snapshot_inside_the_watchdog(tmp_path):
    host = tmp_path / "host"
    (host / "bin").mkdir(parents=True)
    copy = host / "bin" / "host_snapshot.py"
    copy.write_bytes(SRC.read_bytes())
    driver = tmp_path / "driver.py"
    driver.write_text(textwrap.dedent(f"""
        import importlib.util, sys, time
        sys.dont_write_bytecode = True
        assert "site" not in sys.modules and not any("site-packages" in p for p in sys.path), sys.path
        spec = importlib.util.spec_from_file_location("host_snapshot", {str(copy)!r})
        mod = importlib.util.module_from_spec(spec)
        sys.modules["host_snapshot"] = mod
        spec.loader.exec_module(mod)
        def run_cmd(argv, timeout=10):
            time.sleep(60)
        mod._run_cmd = run_cmd
        mod._wsl = lambda: {{"wsl_version": "3.0.3.0", "wsl_kernel_version": "6.18.54.1-1"}}
        raise SystemExit(mod.main(["--drives", "C:"], deadline_s=2.0))
    """), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env["PYTHONPATH"] = ""
    started = time.monotonic()
    done = subprocess.run([sys.executable, "-I", "-S", str(driver)], env=env, capture_output=True, text=True, timeout=60,
                          cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert time.monotonic() - started < host_snapshot.WATCHDOG_S
    raw = json.loads((host / "host_snapshot.json").read_text(encoding="utf-8"))
    model = HostSnapshot.model_validate(raw)
    assert "gpus" in model.errors and model.gpus is None and model.wsl_version == "3.0.3.0"
    assert model.writer_sha256 == hashlib.sha256(SRC.read_bytes()).hexdigest()
    assert len(list((host / "log").glob("*.jsonl"))) == 1


# --- dsa host snapshot [--install] ---------------------------------------------------------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    monkeypatch.delenv("DSA_PATHS_VIEW", raising=False)
    return tmp_path


def fake_base(tmp_path: Path, monkeypatch) -> Path:
    """A venv whose pyvenv.cfg ``home`` is a fake base interpreter folder."""
    base = tmp_path / "Python312"
    base.mkdir()
    venv = tmp_path / "venv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text(f"home = {base}\ninclude-system-site-packages = false\n", encoding="utf-8")
    monkeypatch.setattr(cli_host.sys, "prefix", str(venv))
    return base


def test_install_copies_the_writer_and_prints_the_schtasks_line(home, tmp_path, monkeypatch, capsys):
    base = fake_base(tmp_path, monkeypatch)
    assert cli.main(["host", "snapshot", "--install"]) == 0
    copy = home / "runtime" / "host" / "bin" / "host_snapshot.py"
    assert copy.read_bytes() == SRC.read_bytes()
    out = capsys.readouterr().out
    tail = (f'/create /tn dsa-host-snapshot /sc minute /mo 1 /it /tr "\\"{base / "pythonw.exe"}\\" -I -S \\"{copy}\\" '
            f'--drives A: C: G:"')
    assert f"PowerShell: schtasks --% {tail}" in out.splitlines()
    assert f"cmd: schtasks {tail}" in out.splitlines()
    # whole switches only: a tmp path such as .../runtime/... contains "/ru" (found on the Mac host, ADR-0012)
    assert not re.search(r"(?<!\S)/(np|ru)(?!\S)", out)


def test_install_replaces_an_older_copy(home, tmp_path, monkeypatch):
    fake_base(tmp_path, monkeypatch)
    copy = home / "runtime" / "host" / "bin" / "host_snapshot.py"
    copy.parent.mkdir(parents=True)
    copy.write_text("# old\n", encoding="utf-8")
    assert cli.main(["host", "snapshot", "--install", "--drives", "A:"]) == 0
    assert copy.read_bytes() == SRC.read_bytes()


def test_snapshot_runs_the_installed_copy_once_with_the_base_python_and_prints_its_reading(home, tmp_path, monkeypatch, capsys):
    base = fake_base(tmp_path, monkeypatch)
    copy = home / "runtime" / "host" / "bin" / "host_snapshot.py"
    copy.parent.mkdir(parents=True)
    copy.write_text("# copy\n", encoding="utf-8")
    seen = []

    def run(argv, **kw):
        seen.append((argv, kw))
        (copy.parent.parent / "host_snapshot.json").write_text(json.dumps({"schema_v": 1, "marker": "read"}), encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0)
    monkeypatch.setattr(cli_host.subprocess, "run", run)
    assert cli.main(["host", "snapshot"]) == 0
    argv, kw = seen[0]
    assert argv == [str(base / "python.exe"), "-I", "-S", str(copy), "--drives", "A:", "C:", "G:"] and kw["timeout"] > 30
    assert '"marker": "read"' in capsys.readouterr().out


def test_snapshot_without_an_installed_copy_says_so_and_fails(home, capsys, monkeypatch):
    monkeypatch.setattr(cli_host.subprocess, "run", lambda *a, **k: pytest.fail("must not run anything"))
    assert cli.main(["host", "snapshot"]) == 1
    assert "--install" in capsys.readouterr().err


def test_snapshot_reports_a_failed_run_and_a_missing_reading(home, tmp_path, monkeypatch, capsys):
    fake_base(tmp_path, monkeypatch)
    copy = home / "runtime" / "host" / "bin" / "host_snapshot.py"
    copy.parent.mkdir(parents=True)
    copy.write_text("# copy\n", encoding="utf-8")
    monkeypatch.setattr(cli_host.subprocess, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 3))
    assert cli.main(["host", "snapshot"]) == 3
    assert "exited 3" in capsys.readouterr().err


def test_the_watchdog_thread_is_a_daemon():
    timer = host_snapshot.start_watchdog(60.0, lambda code: None)
    try:
        assert isinstance(timer, threading.Timer) and timer.daemon
    finally:
        timer.cancel()
