"""M4-11: the doctor's ``docker_desktop``, ``wsl`` and ``host_snapshot`` checks (docs/contracts/M4a.md §8; ADR-0008 §1.3 f).

Hermetic: ``docker``, ``wsl`` and ``schtasks`` are replaced through the doctor's seams (``_docker``, ``_wsl_output``,
``_schtasks_exists``); nothing leaves the process. An unparseable answer is ``unknown``, which the doctor reports as a failure."""
from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ds_agents import host_snapshot
from ds_agents.health import doctor
from ds_agents.health.doctor import CHECK_NAMES, run_checks

KERNEL = "6.18.54.1-1"
WSL_TEXT = f"WSL version: 3.0.3.0\r\nKernel version: {KERNEL}\r\nWSLg version: 1.0.71\r\n"
UTF16 = b"\xff\xfe" + WSL_TEXT.encode("utf-16-le")


def one(name: str) -> doctor.DoctorCheck:
    (check,) = run_checks([name])
    return check


def docker_says(monkeypatch, platform: str | Exception = "Docker Desktop 4.98.0 (212000)", kernel: str | Exception = KERNEL):
    answers = {"version": platform, "info": kernel}

    def run(*args, **kwargs):
        value = answers[args[0]]
        if isinstance(value, Exception):
            raise doctor._DockerUnreachable(str(value))
        return value + "\n"
    monkeypatch.setattr(doctor, "_docker", run)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name in ("DSA_DOCKER_DESKTOP_MIN", "DSA_WSL_MIN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DSA_WSL_VERIFIED", "3.0.3.0")
    docker_says(monkeypatch)
    monkeypatch.setattr(doctor, "_wsl_output", lambda: UTF16)


def test_the_new_checks_are_registered_after_docker_in_check_names():
    assert {"docker_desktop", "wsl", "host_snapshot"} <= set(CHECK_NAMES)


# --- docker_desktop

def test_docker_desktop_passes_at_and_above_the_minimum(monkeypatch):
    for platform in ("Docker Desktop 4.98.0 (212000)", "Docker Desktop 4.99.1 (1)", "Docker Desktop 5.0.0"):
        docker_says(monkeypatch, platform)
        assert one("docker_desktop").status == "ok", platform


def test_docker_desktop_fails_when_old_and_names_the_release_notes_fix(monkeypatch):
    docker_says(monkeypatch, "Docker Desktop 4.97.0 (211000)")
    c = one("docker_desktop")
    assert c.status == "fail" and "4.97.0" in c.detail and "4.98.0" in c.detail and "AF_VSOCK" in c.detail


@pytest.mark.parametrize("platform", ["Docker Engine - Community", "", "Docker Desktop", "Docker Desktop four"])
def test_docker_desktop_fails_on_an_unparseable_or_non_desktop_answer(monkeypatch, platform):
    docker_says(monkeypatch, platform)
    c = one("docker_desktop")
    assert c.status == "fail" and "unknown" in c.detail


def test_docker_desktop_fails_when_docker_is_unreachable(monkeypatch):
    docker_says(monkeypatch, platform=OSError("docker daemon not reachable"))
    c = one("docker_desktop")
    assert c.status == "fail" and "not reachable" in c.detail


def test_the_minimum_is_a_setting(monkeypatch):
    monkeypatch.setenv("DSA_DOCKER_DESKTOP_MIN", "4.99.0")
    assert one("docker_desktop").status == "fail"


def test_the_version_is_read_with_the_platform_name_format(monkeypatch):
    seen = []
    monkeypatch.setattr(doctor, "_docker", lambda *a: seen.append(a) or "Docker Desktop 4.98.0 (1)\n")
    one("docker_desktop")
    assert seen == [("version", "--format", "{{.Server.Platform.Name}}")]


# --- wsl

def test_wsl_passes_when_new_enough_verified_and_the_vm_runs_the_installed_kernel():
    c = one("wsl")
    assert c.status == "ok" and "3.0.3.0" in c.detail


@pytest.mark.parametrize("output", [UTF16, WSL_TEXT.encode("utf-8")])
def test_wsl_reads_utf16le_and_utf8(monkeypatch, output):
    monkeypatch.setattr(doctor, "_wsl_output", lambda: output)
    assert one("wsl").status == "ok"


def test_wsl_fails_when_old(monkeypatch):
    monkeypatch.setattr(doctor, "_wsl_output", lambda: WSL_TEXT.replace("3.0.3.0", "3.0.2.0").encode("utf-8"))
    monkeypatch.setenv("DSA_WSL_VERIFIED", "3.0.2.0")
    c = one("wsl")
    assert c.status == "fail" and "3.0.2.0" in c.detail and "3.0.3" in c.detail


@pytest.mark.parametrize("output", [b"", b"Unknown option", b"Kernel version: 6.1.1\n"], ids=["empty", "usage", "no-wsl-line"])
def test_wsl_fails_on_an_unparseable_answer(monkeypatch, output):
    monkeypatch.setattr(doctor, "_wsl_output", lambda: output)
    c = one("wsl")
    assert c.status == "fail" and "unknown" in c.detail


def test_wsl_fails_when_the_command_fails(monkeypatch):
    def boom():
        raise subprocess.CalledProcessError(1, "wsl")
    monkeypatch.setattr(doctor, "_wsl_output", boom)
    assert one("wsl").status == "fail"
    monkeypatch.setattr(doctor, "_wsl_output", lambda: (_ for _ in ()).throw(FileNotFoundError()))
    assert one("wsl").status == "fail"


def test_wsl_verified_is_compared_as_a_version_and_must_be_set(monkeypatch):
    monkeypatch.setenv("DSA_WSL_VERIFIED", "3.0.3")                              # 3.0.3 equals 3.0.3.0
    assert one("wsl").status == "ok"
    monkeypatch.setenv("DSA_WSL_VERIFIED", "3.0.4.0")
    c = one("wsl")
    assert c.status == "fail" and "DSA_WSL_VERIFIED" in c.detail and "3.0.4.0" in c.detail and "3.0.3.0" in c.detail
    monkeypatch.delenv("DSA_WSL_VERIFIED")
    c = one("wsl")
    assert c.status == "fail" and "DSA_WSL_VERIFIED is not set" in c.detail
    monkeypatch.setenv("DSA_WSL_VERIFIED", "latest")
    assert one("wsl").status == "fail"


def test_wsl_fails_when_the_vm_kernel_prefix_differs_and_names_wsl_shutdown(monkeypatch):
    docker_says(monkeypatch, kernel="6.6.87.2-microsoft-standard-WSL2")
    c = one("wsl")
    assert c.status == "fail" and "wsl --shutdown" in c.detail and "6.6.87.2" in c.detail and "6.18.54.1" in c.detail


def test_wsl_compares_only_the_numeric_prefix_of_the_kernel(monkeypatch):
    docker_says(monkeypatch, kernel="6.18.54.1-microsoft-standard-WSL2")
    assert one("wsl").status == "ok"


@pytest.mark.parametrize("kernel", ["", "unknown", OSError("docker daemon not reachable")])
def test_wsl_fails_when_the_vm_kernel_cannot_be_read(monkeypatch, kernel):
    docker_says(monkeypatch, kernel=kernel)
    assert one("wsl").status == "fail"


def test_wsl_reads_the_vm_kernel_with_docker_info(monkeypatch):
    seen = []
    monkeypatch.setattr(doctor, "_docker", lambda *a, **k: seen.append((a, k)) or KERNEL)
    one("wsl")
    assert seen == [(("info", "--format", "{{.KernelVersion}}"), {"timeout": 60})]


def test_the_minimum_wsl_is_a_setting(monkeypatch):
    monkeypatch.setenv("DSA_WSL_MIN", "3.1.0")
    assert one("wsl").status == "fail"


# --- host_snapshot

def snapshot_file(home: Path, *, taken: datetime, sha: str | None = None) -> None:
    golden_file = Path(__file__).resolve().parents[2] / "contracts" / "golden" / "host_snapshot.v1.json"
    golden = json.loads(golden_file.read_text("utf-8"))
    golden["taken_at"] = taken.isoformat(timespec="seconds")
    golden["writer_sha256"] = sha or hashlib.sha256(Path(host_snapshot.__file__).read_bytes()).hexdigest()
    target = home / "runtime" / "host"
    target.mkdir(parents=True, exist_ok=True)
    (target / "host_snapshot.json").write_text(json.dumps(golden), encoding="utf-8")


@pytest.fixture
def windows(monkeypatch, tmp_path):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    monkeypatch.delenv("DSA_PATHS_VIEW", raising=False)
    monkeypatch.setattr(doctor, "_is_windows", lambda: True)
    monkeypatch.setattr(doctor, "_schtasks_exists", lambda: True)
    return tmp_path


def test_host_snapshot_is_skipped_off_windows(monkeypatch):
    monkeypatch.setattr(doctor, "_is_windows", lambda: False)
    assert one("host_snapshot").status == "skip"


def test_host_snapshot_passes_with_the_task_a_recent_reading_and_the_current_writer(windows):
    snapshot_file(windows, taken=datetime.now(UTC) - timedelta(seconds=30))
    assert one("host_snapshot").status == "ok"


def test_host_snapshot_fails_without_the_task(windows, monkeypatch):
    snapshot_file(windows, taken=datetime.now(UTC))
    monkeypatch.setattr(doctor, "_schtasks_exists", lambda: False)
    c = one("host_snapshot")
    assert c.status == "fail" and "dsa-host-snapshot" in c.detail and "--install" in c.detail


def test_host_snapshot_fails_when_schtasks_cannot_run(windows, monkeypatch):
    monkeypatch.setattr(doctor, "_schtasks_exists", lambda: (_ for _ in ()).throw(FileNotFoundError()))
    assert one("host_snapshot").status == "fail"


def test_host_snapshot_fails_on_a_reading_older_than_two_minutes(windows):
    snapshot_file(windows, taken=datetime.now(UTC) - timedelta(seconds=150))
    c = one("host_snapshot")
    assert c.status == "fail" and "taken_at" in c.detail


def test_host_snapshot_fails_when_the_writer_differs_from_the_repositorys(windows):
    snapshot_file(windows, taken=datetime.now(UTC), sha="0" * 64)
    c = one("host_snapshot")
    assert c.status == "fail" and "host_snapshot.py" in c.detail and "--install" in c.detail


def test_host_snapshot_fails_without_a_file_or_with_one_that_does_not_validate(windows):
    assert one("host_snapshot").status == "fail"
    target = windows / "runtime" / "host"
    target.mkdir(parents=True)
    (target / "host_snapshot.json").write_text('{"schema_v": 1}', encoding="utf-8")
    assert one("host_snapshot").status == "fail"
