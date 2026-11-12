"""M4-11: the ``sandboxd`` and ``host_snapshot`` probes (docs/contracts/M4a.md §8) over ``httpx.MockTransport``: no network.
The ``host_snapshot`` probe takes ``host_state`` and ``host_age_s`` from sandboxd's ``GET /v1/health``, never from the file."""
from __future__ import annotations

import builtins
import io
import json
import os
import pathlib

import httpx
import pytest

from ds_agents.engine import orchestrator
from ds_agents.engines import registry
from ds_agents.health import probes
from ds_agents.health.probes import host_state_of, probe_host_snapshot, probe_sandboxd
from ds_agents.payloads import ProbeResult
from ds_agents.sandboxd.contract import Health
from tests.conftest import TEST_CONFIG

URL = "http://sandboxd.invalid:8791"
TOKEN = "sandboxd-token-never-printed-0123456789"
SECCOMP = "name=seccomp,profile=builtin"


def health_body(**over) -> dict:
    body = {
        "docker": True, "kernels": 0, "mem_budget_gb": 8.0, "mem_reserved_gb": 0.0, "host": None, "host_state": "fresh",
        "host_age_s": 12, "vm_mem_total_bytes": 2**33, "vm_cpus": 6, "vm_cap_mismatch": False, "unlimited_containers": [],
        "room_bytes": 2**32, "room_max_bytes": 2**32, "room_reason": "sandbox_budget", "vm_disk_free_bytes": 2**36,
        "security_options": ["name=seccomp,profile=builtin", "name=cgroupns"], "platform": "Docker Desktop 4.98.0 (1)",
        "wsl_verified": "3.0.3.0", "wsl_snapshot": "3.0.3.0", "vm_kernel": "6.18.54.1-1", "wsl_kernel_snapshot": "6.18.54.1-1",
        "host_unpatched": False, "stack": "dsagents", "work_quota_bytes": 2**34, "work_quota_files": 10**6,
        "work_used_bytes": {}, "work_used_files": {}, "inodes_free_pct": 90.0, "disk_low": False, "egress": "unavailable"}
    body.update(over)
    Health.model_validate(body)                      # the fixture is the frozen contract, not a guess
    return body


def transport(body: dict | None = None, *, status: int = 200, raises: Exception | None = None, seen: list | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if raises is not None:
            raise raises
        return httpx.Response(status, json=health_body() if body is None else body)
    return httpx.MockTransport(handler)


@pytest.fixture
def no_file_access(monkeypatch):
    """The probe never opens the snapshot file (nor any file): ``open`` fails the test."""
    def deny(*a, **k):
        raise AssertionError(f"the probe opened a file: {a[:1]}")
    monkeypatch.setattr(builtins, "open", deny)
    monkeypatch.setattr(io, "open", deny)               # pathlib's read_bytes/read_text go through io.open
    monkeypatch.setattr(pathlib.Path, "open", deny)
    monkeypatch.setattr(os, "open", deny)


# --- the host_snapshot probe -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("state", "age", "ok", "detail"), [
    ("fresh", 12, True, "host_state=fresh host_age_s=12"),
    ("stale", 400, False, "host_state=stale host_age_s=400"),
    ("absent", None, False, "host_state=absent host_age_s=null"),
    ("off", None, False, "host_state=off host_age_s=null"),
])
def test_host_snapshot_takes_state_and_age_from_sandboxds_health(no_file_access, state, age, ok, detail):
    seen: list[httpx.Request] = []
    r = probe_host_snapshot(URL, TOKEN, transport=transport(health_body(host_state=state, host_age_s=age), seen=seen))
    assert (r.ok, r.detail) == (ok, detail) and r.ms is not None
    assert [(q.method, str(q.url), q.headers["authorization"]) for q in seen] == [("GET", f"{URL}/v1/health", f"Bearer {TOKEN}")]
    assert host_state_of(r) == state


@pytest.mark.parametrize("kw", [
    {"raises": httpx.ConnectError("refused")}, {"raises": httpx.ReadTimeout("slow")}, {"status": 503}, {"status": 401},
    {"body": {"not": "health"}},
])
def test_host_snapshot_is_not_ok_with_state_unknown_when_sandboxd_does_not_answer(no_file_access, kw):
    r = probe_host_snapshot(URL, TOKEN, transport=transport(**kw))
    assert r.ok is False and r.detail == "host_state=unknown host_age_s=null"
    assert host_state_of(r) == "unknown"


def test_without_a_token_nothing_is_sent_and_the_state_is_unknown():
    seen: list = []
    r = probe_host_snapshot(URL, "", transport=transport(seen=seen))
    assert not r.ok and r.detail == "host_state=unknown host_age_s=null" and seen == []


def test_host_state_of_reads_only_the_probes_own_detail():
    at = "2026-11-09T00:00:00+00:00"
    assert host_state_of(ProbeResult(ok=True, at=at, detail="host_state=fresh host_age_s=3")) == "fresh"
    assert host_state_of(ProbeResult(ok=False, at=at, detail="")) == "unknown"
    assert host_state_of(None) is None


# --- the sandboxd probe

def test_sandboxd_is_ok_when_it_answers_with_seccomp_and_disk_not_low():
    r = probe_sandboxd(URL, TOKEN, transport=transport())
    assert r.ok and r.detail == ""


@pytest.mark.parametrize(("body", "detail"), [
    (health_body(security_options=["name=cgroupns"]), "seccomp is not in security_options"),
    (health_body(disk_low=True), "disk_low"),
])
def test_sandboxd_is_not_ok_without_seccomp_or_with_disk_low(body, detail):
    r = probe_sandboxd(URL, TOKEN, transport=transport(body))
    assert not r.ok and r.detail == detail


@pytest.mark.parametrize(("kw", "detail"), [
    ({"raises": httpx.ConnectError("refused")}, "cannot connect (ConnectError)"),
    ({"raises": httpx.ReadTimeout("slow")}, "timed out after 5 s"),
    ({"status": 503}, "HTTP 503"),
    ({"status": 401}, "token rejected (HTTP 401)"),
    ({"body": {"not": "health"}}, "the health body is not the contract's"),
])
def test_sandboxd_failures_are_named_without_a_url_a_token_or_a_body(kw, detail):
    r = probe_sandboxd(URL, TOKEN, transport=transport(**kw))
    assert not r.ok and r.detail == detail
    assert TOKEN not in r.model_dump_json() and "sandboxd.invalid" not in r.detail


def test_sandboxd_without_a_token_names_the_variable_and_sends_nothing():
    seen: list = []
    r = probe_sandboxd(URL, "", transport=transport(seen=seen))
    assert not r.ok and r.detail == "DSA_SANDBOXD_TOKEN is not set" and seen == []


def test_the_default_url_is_the_stacks_sandboxd():
    assert probes.sandboxd_url({}) == "http://sandboxd:8791"
    assert probes.sandboxd_url({"DSA_SANDBOXD_URL": "http://x.invalid:1/"}) == "http://x.invalid:1"


# --- probe_all

def test_probe_all_reports_both_probes_beside_the_others(monkeypatch, tmp_path):
    seen = []
    ok = ProbeResult(ok=True, ms=1, at="2026-11-09T00:00:00+00:00")
    monkeypatch.setattr(orchestrator, "probe_argus", lambda url: ok)
    stale = ProbeResult(ok=False, at="2026-11-09T00:00:00+00:00", detail="host_state=stale host_age_s=400")
    monkeypatch.setattr(orchestrator, "probe_sandboxd_and_host",
                        lambda url, token: seen.append(("health", url, token)) or (ok, stale))
    monkeypatch.setenv("DSA_SANDBOXD_URL", URL)
    monkeypatch.setenv("DSA_SANDBOXD_TOKEN", TOKEN)
    path = tmp_path / "engines.json"
    path.write_text(json.dumps(TEST_CONFIG), encoding="utf-8")
    monkeypatch.setenv("DS_AGENTS_ENGINES_FILE", str(path))
    monkeypatch.setenv("DS_AGENTS_ENGINES_LOCAL_FILE", str(tmp_path / "missing.local.json"))
    loaded = registry.load_config_sync()
    monkeypatch.setattr(registry, "current_config", lambda: loaded)
    results = orchestrator.probe_all()
    assert results["sandboxd"].ok and not results["host_snapshot"].ok and results["argus"].ok
    assert seen == [("health", URL, TOKEN)]                       # one GET /v1/health a round, not two


def test_the_pair_probe_sends_one_request_and_agrees_with_the_single_probes():
    seen: list[httpx.Request] = []
    body = health_body(host_state="stale", host_age_s=400, disk_low=True)
    sandboxd, host = probes.probe_sandboxd_and_host(URL, TOKEN, transport=transport(body, seen=seen))
    assert len(seen) == 1
    assert (sandboxd.ok, sandboxd.detail) == (False, "disk_low")
    assert (host.ok, host.detail) == (False, "host_state=stale host_age_s=400")
    down_s, down_h = probes.probe_sandboxd_and_host(URL, TOKEN, transport=transport(status=503))
    assert down_s.detail == "HTTP 503" and down_h.detail == "host_state=unknown host_age_s=null"
