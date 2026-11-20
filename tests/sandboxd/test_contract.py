"""W0a acceptance (docs/contracts/M4a.md §11, row W0a): sandboxd's frozen models, schemas and goldens, the migration, the
seccomp golden, ``Paths.host`` and ``Paths.images``, the pyproject and env additions, the test image, and ``FakeEngine``.

Schemas are regenerated and compared byte for byte (``DSA_WRITE_SCHEMAS=1`` rewrites them). The seccomp golden is cut from moby's
default profile, which is not in this repository (it needs the network to fetch): ``UPSTREAM_SOURCE`` below and
``contracts/golden/seccomp_moby_default.upstream.json`` are supplied by the lead, and the tests that need them FAIL, never skip,
until both exist (``DSA_WRITE_GOLDENS=1`` then writes ``seccomp_kernel.v1.json`` from the upstream file).
"""
# ruff: noqa: E501  (column-aligned comments and long literals, as in the other contract tests)
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import tomllib
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from ds_agents.config import Paths
from ds_agents.db.migrate import discover
from ds_agents.plan.canonical import jcs
from ds_agents.sandboxd import contract as c
from tests.sandboxd.fake_engine import DESKTOP_PLATFORM, FakeEngine

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = ROOT / "contracts" / "schemas"
GOLDEN = ROOT / "contracts" / "golden"
UPSTREAM = GOLDEN / "seccomp_moby_default.upstream.json"
KERNEL_SECCOMP = GOLDEN / "seccomp_kernel.v1.json"

# Where seccomp_moby_default.upstream.json comes from (M4a §3.2: moby's profiles/seccomp/default.json at the tag of the daemon's
# Engine release, 29.9.x on the PC). The lead fills these three in when the file is fetched; a test refuses None.
# Since Engine v29 the profile lives in the github.com/moby/profiles module, vendored into the engine tree at the release tag
# (fetched 2026-11-09 from raw.githubusercontent.com/moby/moby/<commit>/<path>; the PC runs Engine 29.9.2).
UPSTREAM_SOURCE: dict[str, str | None] = {
    "path": "vendor/github.com/moby/profiles/seccomp/default.json",
    "tag": "docker-v29.9.2",
    "commit": "0367cbeb49b9d98cb0b4f51e95f7b54b4803e76c",
    "sha256": "785b2429264afba4d594320337cb17f144f3c7d51585f9805eef72e28f4f9334",
}


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def serialise(schema: dict) -> bytes:
    return (json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


# --- schemas (ADR-0007): every model has one, byte-equal to the generated schema ------------------------------------------------

SCHEMA_MODELS = {
    "sandbox_kernel_create": c.KernelCreate, "sandbox_kernel_state": c.KernelState, "sandbox_error": c.SandboxError,
    "sandbox_show_limits": c.ShowLimits, "sandbox_execute_request": c.ExecuteRequest, "sandbox_collect_item": c.CollectItem,
    "sandbox_collected_item": c.CollectedItem, "sandbox_agent_result": c.AgentResult,
    "sandbox_execute_response": c.ExecuteResponse, "sandbox_egress_grant_request": c.EgressGrantRequest,
    "sandbox_egress_grant": c.EgressGrant, "sandbox_egress_log_line": c.EgressLogLine, "sandbox_health": c.Health,
    "host_snapshot": c.HostSnapshot, "images": c.ImagePinFile,
}


@pytest.mark.parametrize("name", SCHEMA_MODELS)
def test_schema_file_is_the_generated_one(name):
    path = SCHEMAS / f"{name}.v1.json"
    expected = serialise(SCHEMA_MODELS[name].model_json_schema())
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


# --- profiles (ADR-0008 §1.3 a) ------------------------------------------------------------------------------------------------


def test_profiles_are_the_adr_table_and_the_golden():
    gib = 2**30
    assert {k: (v.cpus, v.mem_bytes, v.gpus) for k, v in c.PROFILES.items()} == {
        "small": (2, 4 * gib, 0), "medium": (4, 8 * gib, 0), "large": (6, 16 * gib, 0), "gpu": (None, None, 1)}
    assert {k: v.model_dump() for k, v in c.PROFILES.items()} == load(GOLDEN / "profiles.v1.json")
    assert c.PROFILES["small"].mem_bytes == 4_294_967_296 and c.PROFILES["large"].mem_bytes == 17_179_869_184
    with pytest.raises(TypeError):
        c.PROFILES["tiny"] = c.PROFILES["small"]                               # type: ignore[index]


@pytest.mark.parametrize("bad", [{"profile": "tiny"}, {"language": "r"}, {"image_digest": "sha256:ABC"}, {"project": "A"}])
def test_kernel_create_refuses_what_the_contract_refuses(bad):
    ok = {"project": "demo", "language": "py", "image": "ds-py", "image_digest": "sha256:" + "a" * 64}
    assert c.KernelCreate.model_validate(ok).profile == "small"
    with pytest.raises(ValidationError):
        c.KernelCreate.model_validate({**ok, **bad})


# --- ExecuteRequest, collected, AgentResult ------------------------------------------------------------------------------------

RUN = "run_01JC000000000000000000000G"


def request(**change: Any) -> dict[str, Any]:
    return {"session": f"{RUN}:analysis.fit:1", "cell_id": "a" * 64, "code": "1 + 1", "timeout_s": 60, "seed": 7,
            "mask_pii": True, "show": {"small_cell_n": 10, "cell_chars": 64, "max_rows": 50, "max_n": 1000}, "run_id": RUN,
            "step_id": "analysis.fit", "attempt": 1, **change}


def test_show_limits_carry_a_unit_bound_that_is_null_only_without_small_cells():
    """M4a Revision 17: max_n is required, and null only when small_cell_n is 0 (cloud_ok, local_only)."""
    base = {"small_cell_n": 10, "cell_chars": 64, "max_rows": 50}
    assert c.ShowLimits(**base, max_n=0).max_n == 0 and c.ShowLimits(**{**base, "small_cell_n": 0}, max_n=None).max_n is None
    for bad in ({**base, "max_n": None}, base, {**base, "max_n": -1}):
        with pytest.raises(ValidationError):
            c.ShowLimits.model_validate(bad)
    with pytest.raises(ValidationError):
        c.ExecuteRequest.model_validate(request(show={**base, "max_n": None}))


def test_execute_request_refuses_a_17th_collect_item_and_takes_16():
    item = {"path": "result.json", "max_bytes": 1000}
    assert len(c.ExecuteRequest.model_validate(request(collect=[item] * 16)).collect) == 16
    with pytest.raises(ValidationError, match="collect"):
        c.ExecuteRequest.model_validate(request(collect=[item] * 17))


@pytest.mark.parametrize("bad", [{"session": "run_x:a.b:1"}, {"cell_id": "A"}, {"code": ""}, {"timeout_s": 0}, {"timeout_s": 86_401},
                                 {"seed": 2**32}, {"inputs": [["Table", "a" * 64]]}, {"surprise": 1}])
def test_execute_request_refuses(bad):
    c.ExecuteRequest.model_validate(request())
    with pytest.raises(ValidationError):
        c.ExecuteRequest.model_validate(request(**bad))


def test_collected_items_pair_a_hash_with_no_error_and_the_error_set_is_closed():
    c.CollectedItem(path="p", sha256="a" * 64, size_bytes=1)
    for error in ("not_found", "not_regular", "too_large", "outside_work", "unreadable", "not_run"):
        c.CollectedItem(path="p", error=error)
    with pytest.raises(ValidationError):
        c.CollectedItem(path="p", error="boom")                                # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [{}, {"sha256": "a" * 64}, {"sha256": "a" * 64, "size_bytes": 1, "error": "not_found"},
                                 {"error": "not_found", "size_bytes": 1}, {"size_bytes": 1}])
def test_a_collected_item_has_a_hash_and_size_exactly_when_it_has_no_error(bad):
    with pytest.raises(ValidationError):
        c.CollectedItem(path="p", **bad)
    with pytest.raises(c.SandboxProtocolError):
        c.check_execute_response({**golden_response(), "collected": [{"path": "p", **bad}]})


def test_execute_request_refuses_duplicate_input_names():
    c.ExecuteRequest.model_validate(request(inputs=[["t", "a" * 64], ["u", "b" * 64]]))
    with pytest.raises(ValidationError, match="unique"):
        c.ExecuteRequest.model_validate(request(inputs=[["t", "a" * 64], ["t", "b" * 64]]))


def test_agent_result_sets_setup_code_exactly_when_started():
    base = {"status": "ok", "outputs": [], "execution_count": 1}
    c.AgentResult.model_validate({**base, "started": True, "setup_code": "x = 1", "mem_peak": 5})
    c.AgentResult.model_validate({**base, "started": False})
    for bad in ({"started": True}, {"started": False, "setup_code": "x"}):
        with pytest.raises(ValidationError):
            c.AgentResult.model_validate({**base, **bad})


def test_egress_grant_request_takes_dns_names_only():
    ok = {"allow_hosts": ["pypi.org"], "ttl_s": 60, "gate_id": "gate_01JC000000000000000000000G", "run_id": RUN,
          "step_id": "analysis.fit", "attempt": 1, "data_policy": "cloud_ok"}
    c.EgressGrantRequest.model_validate(ok)
    for host in ("localhost", "1.2.3.4", "*.pypi.org", "pypi..org", "PyPI.org", "a" * 250 + ".org", ".org", "0x7f.0.0.1", "0x8.0x8.0x8.0x8", "127.1", "0177.0.0.1"):
        with pytest.raises(ValidationError):
            c.EgressGrantRequest.model_validate({**ok, "allow_hosts": [host]})
    with pytest.raises(ValidationError):
        c.EgressGrantRequest.model_validate({**ok, "allow_hosts": []})


# --- ExecuteResponse and check_execute_response (ADR-0008 §1.3 b) --------------------------------------------------------------


def golden_response() -> dict[str, Any]:
    return load(GOLDEN / "sandbox_execute_response.v1.json")


def check(**change: Any) -> c.ExecuteResponse:
    return c.check_execute_response({**golden_response(), **change})


def test_the_golden_response_passes_and_round_trips_collected():
    raw = golden_response()
    response = c.check_execute_response(raw)
    assert response.invalid == () and response.collected[0].sha256 == "e" * 64 and response.collected[1].error == "not_found"
    assert response.model_dump(mode="json") == raw                              # nothing is lost or added: it is the golden
    assert c.ExecuteResponse.model_validate(raw).collected == response.collected


def test_the_response_has_exactly_the_adr_fields():
    adr = {"status", "outputs", "error", "execution_count", "session", "image_digest", "setup_code", "collected", "duration_ms",
           "agent_duration_ms", "queued_ms", "timeout_s_used", "mem_peak", "mem_need_peak", "mem_need_start", "oom_killed",
           "oom_cause", "cpu_s", "disk_write_bytes", "cpu_contended", "cpu_s_between", "disk_write_bytes_between", "prev_execute",
           "kernel_seq", "profile", "invalid"}
    assert set(c.ExecuteResponse.model_fields) == adr


@pytest.mark.parametrize(("field", "value"), [
    ("cpu_s", math.nan), ("cpu_s", math.inf), ("cpu_s", -1.0), ("cpu_s", 1e10), ("cpu_s_between", True),
    ("mem_peak", 2**53), ("mem_peak", -1), ("mem_peak", 1.5), ("mem_peak", True), ("mem_peak", "7"),
    ("mem_need_peak", 4 * 2**30 + 1), ("mem_need_start", 2**53 - 1),             # above the profile's memory
    ("disk_write_bytes", -5), ("disk_write_bytes_between", 2**60), ("agent_duration_ms", 2**53), ("kernel_seq", -1),
])
def test_an_invalid_measurement_becomes_null_and_is_listed(field, value):
    response = check(**{field: value}, setup_code=None)
    assert getattr(response, field) is None
    (entry,) = response.invalid
    assert entry.field == field and entry.value == ascii(value)[:64]
    jcs(response.model_dump(mode="json"))                                      # the journal can canonicalise it


@pytest.mark.parametrize(("field", "value"), [
    ("mem_peak", 4 * 2**30), ("mem_peak", 0), ("cpu_s", 9_999_999_999.5), ("cpu_s", 0), ("disk_write_bytes", 2**53 - 1),
    ("cpu_s_between", 3), ("kernel_seq", 5), ("mem_peak", None)])
def test_a_valid_measurement_is_kept(field, value):

    response = check(**{field: value}, setup_code=None)
    assert getattr(response, field) == value and response.invalid == ()


def test_memory_readings_are_bounded_by_the_profile_of_the_response():
    assert check(profile="medium", mem_peak=8 * 2**30).mem_peak == 8 * 2**30
    assert check(profile="small", mem_peak=8 * 2**30).mem_peak is None


def test_a_lone_surrogate_in_outputs_and_error_becomes_u_fffd_and_is_listed():
    outputs = [{"output_type": "stream", "name": "stdout", "text": "a\ud800b"}]
    response = check(outputs=outputs, error={"ename": "E", "evalue": "x\udfffy"})
    assert response.outputs[0]["text"] == "a�b" and response.error["evalue"] == "x�y"
    assert [e.field for e in response.invalid] == ["outputs[0].text", "error.evalue"]
    jcs(response.model_dump(mode="json"))


@pytest.mark.parametrize("value", [math.nan, 2**53, {"a": [math.inf]}])
def test_a_json_bundle_that_jcs_refuses_is_replaced_by_its_text_plain_form(value):
    outputs = [{"output_type": "display_data", "metadata": {},
                "data": {"text/plain": "the plain form", "application/vnd.dsa.aggregate+json": value, "application/json": {"ok": 1}}}]
    response = check(outputs=outputs)
    data = response.outputs[0]["data"]
    assert data["application/vnd.dsa.aggregate+json"] == "the plain form" and data["application/json"] == {"ok": 1}
    (entry,) = response.invalid
    assert entry.field == "outputs[0].data.application/vnd.dsa.aggregate+json"
    jcs(response.model_dump(mode="json"))


def test_a_refused_json_bundle_without_text_plain_is_removed_and_listed():
    outputs = [{"output_type": "display_data", "metadata": {}, "data": {"application/json": {"x": math.nan}}}]
    response = check(outputs=outputs)
    assert response.outputs[0]["data"] == {} and [e.field for e in response.invalid] == ["outputs[0].data.application/json"]


@pytest.mark.parametrize("count", [2**53, -1, 1.5, "3"])
def test_an_execution_count_out_of_range_becomes_null(count):
    outputs = [{"output_type": "execute_result", "execution_count": count, "metadata": {}, "data": {"text/plain": "1"}}]
    response = check(outputs=outputs, execution_count=count)
    assert response.execution_count is None and response.outputs[0]["execution_count"] is None
    assert [e.field for e in response.invalid] == ["outputs[0].execution_count", "execution_count"]
    jcs(response.model_dump(mode="json"))


def test_the_value_in_invalid_is_ascii_and_cut_to_64_characters():
    response = check(outputs=[{"output_type": "stream", "name": "stdout", "text": "\ud800" + "é" * 200}])
    (entry,) = response.invalid
    assert len(entry.value) == 64 and entry.value.isascii()


def test_the_check_is_idempotent_and_keeps_the_invalid_list_it_was_given():
    first = check(mem_peak=2**53, cpu_s=math.nan)
    again = c.check_execute_response(first.model_dump(mode="json"))
    assert again == first and [e.field for e in again.invalid] == ["mem_peak", "cpu_s"]
    both = c.check_execute_response({**first.model_dump(mode="json"), "disk_write_bytes": -1})
    assert [e.field for e in both.invalid] == ["mem_peak", "cpu_s", "disk_write_bytes"]


@pytest.mark.parametrize("change", [
    {"oom_cause": "limit", "oom_killed": False},                                 # oom_cause without oom_killed (ADR-0008 §1.3 c's CHECK)
    {"oom_killed": True, "oom_cause": None},
    {"oom_killed": False, "oom_cause": "vm"},
    {"setup_code": "x = 1", "kernel_seq": 1},                                    # setup_code with kernel_seq != 0
    {"setup_code": "x = 1", "kernel_seq": None},
    {"status": "exploded"}, {"profile": "tiny"}, {"surprise": 1}, {"image_digest": "sha256:xyz"},
    {"duration_ms": 2**53}, {"queued_ms": -1}, {"timeout_s_used": 1.5},         # no null to become: the model refuses
    {"prev_execute": {"run_id": "r", "step_id": "a.b", "attempt": 1}},
    {"collected": [{"path": "p", "error": "boom"}]},
])
def test_a_response_that_fails_the_model_raises_the_protocol_error(change):
    with pytest.raises(c.SandboxProtocolError) as err:
        check(**change)
    assert str(err.value) == "sandbox_error protocol" and err.value.__cause__ is None


@pytest.mark.parametrize("field", ["status", "outputs", "session", "profile", "oom_killed", "duration_ms", "execution_count"])
def test_a_missing_field_raises_the_protocol_error(field):
    raw = golden_response()
    del raw[field]
    with pytest.raises(c.SandboxProtocolError):
        c.check_execute_response(raw)
    with pytest.raises(c.SandboxProtocolError):
        c.check_execute_response([1])                                            # type: ignore[arg-type]


def test_oom_with_a_cause_and_setup_code_on_a_fresh_namespace_pass():
    assert check(status="oom", oom_killed=True, oom_cause="limit").oom_cause == "limit"
    assert check(setup_code=None, kernel_seq=3).kernel_seq == 3


def test_the_checked_response_is_always_canonicalisable_whatever_the_agent_sent():
    raw = golden_response()
    raw.update(outputs=[{"output_type": "display_data", "metadata": {}, "data": {"text/plain": "\ud83d", "application/json": [math.nan]}}],
               mem_peak=-1, cpu_s=math.inf, execution_count=2**60, error={"ename": "\ud800"})
    jcs(c.check_execute_response(raw).model_dump(mode="json"))


# --- HostSnapshot (ADR-0008 §1.3 f, A4) --------------------------------------------------------------------------------------


def test_host_snapshot_validates_the_golden_with_and_without_the_wsl_fields():
    golden = load(GOLDEN / "host_snapshot.v1.json")
    full = c.HostSnapshot.model_validate(golden)
    assert full.wsl_version == "3.0.3.0" and full.wsl_kernel_version == "6.18.54.1-1"
    bare = {k: v for k, v in golden.items() if k not in ("wsl_version", "wsl_kernel_version")}
    old = c.HostSnapshot.model_validate(bare)
    assert old.wsl_version is None and old.wsl_kernel_version is None
    assert full.model_dump(mode="json") == golden
    only_one = c.HostSnapshot.model_validate({**bare, "wsl_version": "3.0.3.0"})
    assert only_one.wsl_kernel_version is None
    named = c.HostSnapshot.model_validate({**bare, "wsl_version": None, "wsl_kernel_version": None, "errors": ["wsl"]})
    assert named.errors == ("wsl",)


@pytest.mark.parametrize("field", ["schema_v", "taken_at", "writer_sha256", "cpu_model", "commit_used_bytes", "disks", "errors"])
def test_host_snapshot_requires_the_adr_fields(field):
    golden = load(GOLDEN / "host_snapshot.v1.json")
    del golden[field]
    with pytest.raises(ValidationError, match=field):
        c.HostSnapshot.model_validate(golden)
    with pytest.raises(ValidationError):
        c.HostSnapshot.model_validate({**load(GOLDEN / "host_snapshot.v1.json"), "schema_v": 2})


# --- Health --------------------------------------------------------------------------------------------------------------------


def test_health_carries_the_contract_fields():
    names = set(c.Health.model_fields)
    assert {"docker", "kernels", "mem_budget_gb", "mem_reserved_gb", "host", "host_state", "host_age_s", "vm_mem_total_bytes",
            "vm_cpus", "vm_cap_mismatch", "unlimited_containers", "room_bytes", "room_max_bytes", "room_reason",
            "vm_disk_free_bytes", "security_options", "platform", "wsl_verified", "wsl_snapshot", "vm_kernel",
            "wsl_kernel_snapshot", "host_unpatched", "stack", "work_quota_bytes", "work_quota_files", "work_used_bytes",
            "work_used_files", "inodes_free_pct", "disk_low", "egress"} == names


def test_health_validates_a_complete_example():
    health = c.Health.model_validate({
        "docker": True, "kernels": 1, "mem_budget_gb": 8, "mem_reserved_gb": 4.0, "host": load(GOLDEN / "host_snapshot.v1.json"),
        "host_state": "fresh", "host_age_s": 12, "vm_mem_total_bytes": 8 * 2**30, "vm_cpus": 6, "vm_cap_mismatch": False,
        "unlimited_containers": [], "room_bytes": 2**30, "room_max_bytes": 8 * 2**30, "room_reason": "sandbox_budget",
        "vm_disk_free_bytes": 10**11, "security_options": ["name=seccomp,profile=builtin"], "platform": DESKTOP_PLATFORM,
        "wsl_verified": "3.0.3.0", "wsl_snapshot": "3.0.3.0", "vm_kernel": "6.18.54.1-microsoft-standard-WSL2",
        "wsl_kernel_snapshot": "6.18.54.1-1", "host_unpatched": False, "stack": "dsagents", "work_quota_bytes": 20 * 2**30,
        "work_quota_files": 1_000_000, "work_used_bytes": {"demo": 5}, "work_used_files": {"demo": 2}, "inodes_free_pct": 91.5,
        "disk_low": False, "egress": "unavailable"})
    assert health.host is not None and health.host.wsl_version == "3.0.3.0"


# --- the image pin file (images.v1) ------------------------------------------------------------------------------------------


def pin_file(version: str | None = "1.2.3") -> dict[str, Any]:
    cur = {"id": "sha256:" + "a" * 64, "tag": "dsa/ds-py:" + "b" * 12, "lock_sha256": "c" * 64, "dockerfile_sha256": "d" * 64,
           "built_at": "2026-11-09T10:00:00+00:00", "build_s": 312.5, "profiler_version": version}
    old = {"id": "sha256:" + "e" * 64, "tag": "dsa/ds-py:" + "f" * 12, "lock_sha256": "1" * 64,
           "built_at": "2026-11-08T10:00:00+00:00", "profiler_version": None}
    allowed = {k: cur[k] for k in ("id", "tag", "lock_sha256", "built_at", "profiler_version")}
    return {"schema_v": 1, "images": {"ds-py": {"current": cur, "allowed": [old, allowed]}}}


@pytest.mark.parametrize("version", ["1.2.3", "0.0.0", None])
def test_the_images_schema_accepts_profiler_version_as_a_version_string_or_null(version):
    pins = c.ImagePinFile.model_validate(pin_file(version))
    assert pins.images["ds-py"].current.profiler_version == version
    schema = c.ImagePinFile.model_json_schema()["$defs"]["ImageCurrent"]["properties"]["profiler_version"]
    assert {frozenset(branch) for branch in schema["anyOf"]} == {frozenset({"type", "pattern"}), frozenset({"type"})}


@pytest.mark.parametrize("version", ["1.2", "v1.2.3", "", "1.2.3.4", 3])
def test_the_images_schema_refuses_a_malformed_profiler_version(version):
    with pytest.raises(ValidationError):
        c.ImagePinFile.model_validate(pin_file(version))


def test_the_pin_file_keeps_current_among_allowed_and_refuses_unknown_keys():
    raw = pin_file()
    raw["images"]["ds-py"]["allowed"] = raw["images"]["ds-py"]["allowed"][:1]
    with pytest.raises(ValidationError, match="current.id"):
        c.ImagePinFile.model_validate(raw)
    raw = pin_file()
    raw["images"]["ds-py"]["surprise"] = 1
    with pytest.raises(ValidationError):
        c.ImagePinFile.model_validate(raw)


# --- the client's errors (M4a §7) -----------------------------------------------------------------------------------------------


def test_sandbox_refused_is_raisable_an_oserror_and_str_is_the_code_alone():
    body = c.SandboxError(code="disk_low", message="SENTINEL-ZQX the disk is low at http://sandboxd:8791/secret")
    with pytest.raises(OSError) as err:
        raise c.SandboxRefused(body)
    assert isinstance(err.value, c.SandboxRefused) and isinstance(err.value, c.SandboxClientError)
    assert err.value.body is body and str(err.value) == "sandbox_error disk_low"
    assert "SENTINEL" not in str(err.value) and "SENTINEL" not in repr(err.value)


@pytest.mark.parametrize("sent", [True, False])
def test_sandbox_unavailable_carries_sent_and_its_str_is_unchanged(sent):
    error = c.SandboxUnavailable(sent=sent)
    assert error.sent is sent and str(error) == "sandbox_error unavailable" and isinstance(error, OSError)


def test_sandbox_protocol_error_str():
    assert str(c.SandboxProtocolError()) == "sandbox_error protocol" and issubclass(c.SandboxProtocolError, OSError)


def test_the_kernel_state_and_error_models():
    state = c.KernelState(kernel_id="dsagents-k-demo-py-abababababab", state="queued", queue_reason="project_busy", profile="small",
                          image_digest="sha256:" + "a" * 64)
    assert state.sessions == 0 and state.mem_used is None
    with pytest.raises(ValidationError):
        c.KernelState(kernel_id="k", state="queued", queue_reason="because", profile="small", image_digest="sha256:" + "a" * 64)
    with pytest.raises(ValidationError):
        c.KernelState(kernel_id="k", state="ready", profile="small", image_digest="sha256:" + "a" * 64, sessions=2)
    assert c.SandboxError(code="profile_exceeds_budget", message="m",
                          detail={"profile": "large", "mem_bytes": 1, "budget_bytes": 0}).detail["profile"] == "large"
    with pytest.raises(ValidationError):
        c.SandboxError(code="nope", message="m")                                 # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        c.SandboxError(code="disk_low", message="m" * 301)


# --- the migration (ADR-0008 §1.3 c) ----------------------------------------------------------------------------------------


def migration_sql() -> str:
    (found,) = [m for m in discover() if m.version == 40]
    assert found.name == "sandbox_executions"
    return found.sql


def adr_ddl() -> str:
    adr = (ROOT / "docs" / "adr" / "0008-resource-estimation.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    start = adr.index("CREATE TABLE core.sandbox_executions (")
    return adr[start:adr.index("\n);", start) + 3]


def test_the_migration_ddl_is_the_adrs_byte_for_byte_and_adds_only_the_contracts_index_and_grant():
    sql = migration_sql()
    assert adr_ddl() in sql
    rest = sql.replace(adr_ddl(), "")
    statements = [line for line in rest.splitlines() if line.strip() and not line.startswith("--")]
    assert statements == ["CREATE INDEX sandbox_executions_attempt ON core.sandbox_executions (run_id, step_id, attempt);",
                          "GRANT SELECT, INSERT ON core.sandbox_executions TO dsa_orchestrator;"]


def test_migration_0040_follows_0037_and_is_alone_in_its_number():
    versions = [m.version for m in discover()]
    assert 40 in versions and versions == sorted(set(versions))


JOURNAL_KEY = "a" * 64
SEED_RUN = "run_01JC000000000000000000000A"


@pytest.fixture
def seeded(pg_dsn: str):
    import psycopg

    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        conn.execute("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo')")
        conn.execute("INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
                     "VALUES (%s, 'demo', 'T2', 'running', '{}', 'cli', 'cloud_ok', 'free-proxy')", (SEED_RUN,))
        conn.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                     "VALUES (%s, 1, %s, '{}', 'initial', 'approved')", (SEED_RUN, "a" * 64))
        conn.execute("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource) "
                     "VALUES (%s, 1, 'a.b.c', 1, %s, 'running', 'x', 'batch')", (SEED_RUN, "c" * 64))
        conn.execute("INSERT INTO core.journal (call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, "
                     "request_sha256, status, epoch) VALUES (%s, %s, 1, 'a.b.c', 1, 1, 'sandbox', 'sandbox.exec', 'L1', %s, 'issued', 1)",
                     (JOURNAL_KEY, SEED_RUN, "b" * 64))
    return pg_dsn


EXECUTION = ("INSERT INTO core.sandbox_executions (call_key, run_id, revision, step_id, attempt, kernel_id, profile, image_digest, "
             "status, duration_ms, queued_ms, cpu_contended, oom_killed, oom_cause, input_bytes, inputs) "
             "VALUES (%s, %s, 1, 'a.b.c', 1, 'k', %s, %s, %s, 10, 0, false, %s, %s, 0, '[]')")


def test_the_migration_applies_on_a_throwaway_database_and_the_table_behaves(seeded):
    """pg: the table, its index, its grant, its CHECKs and its foreign keys, on a database migrated by the runner."""
    import psycopg
    from psycopg import errors

    ok = (JOURNAL_KEY, SEED_RUN, "small", "sha256:" + "a" * 64, "ok", False, None)
    with psycopg.connect(seeded, autocommit=True) as conn:
        conn.execute(EXECUTION, ok)
        assert conn.execute("SELECT count(*) FROM core.sandbox_executions").fetchone()[0] == 1
        assert conn.execute("SELECT 1 FROM pg_indexes WHERE indexname = 'sandbox_executions_attempt'").fetchone()
        privileges = {p: conn.execute("SELECT has_table_privilege('dsa_orchestrator', 'core.sandbox_executions', %s)", (p,)).fetchone()[0]
                      for p in ("SELECT", "INSERT")}
        assert privileges == {"SELECT": True, "INSERT": True}
        for params in (
            (JOURNAL_KEY, SEED_RUN, "tiny", "sha256:" + "a" * 64, "ok", False, None),                 # profile
            (JOURNAL_KEY, SEED_RUN, "small", "sha256:xyz", "ok", False, None),                        # image_digest
            (JOURNAL_KEY, SEED_RUN, "small", "sha256:" + "a" * 64, "lost?", False, None),             # status
            (JOURNAL_KEY, SEED_RUN, "small", "sha256:" + "a" * 64, "oom", False, "limit"),            # oom_cause without oom_killed
            (JOURNAL_KEY, SEED_RUN, "small", "sha256:" + "a" * 64, "oom", True, None),                # oom_killed without a cause
        ):
            with pytest.raises(errors.CheckViolation), conn.transaction():
                conn.execute(EXECUTION, params)
        with pytest.raises(errors.UniqueViolation), conn.transaction():
            conn.execute(EXECUTION, ok)                                                               # one row per call_key
        with pytest.raises(errors.ForeignKeyViolation), conn.transaction():
            conn.execute(EXECUTION, ("f" * 64, SEED_RUN, "small", "sha256:" + "a" * 64, "ok", False, None))    # core.journal


# --- the seccomp golden (M4a §3.2, D13) --------------------------------------------------------------------------------------

X86_64 = [{"architecture": "SCMP_ARCH_X86_64", "subArchitectures": []}]


def cut_upstream(upstream: dict[str, Any]) -> dict[str, Any]:
    """§3.2's two edits and nothing else: ``archMap`` reduced to x86_64 with no sub-architectures, and the name ``socketcall``
    deleted from every ``names`` list."""
    cut = copy.deepcopy(upstream)
    cut["archMap"] = X86_64
    for rule in cut.get("syscalls", []):
        rule["names"] = [name for name in rule.get("names", []) if name != "socketcall"]
    return cut


def test_the_cut_changes_exactly_archmap_and_socketcall():
    upstream = {"defaultAction": "SCMP_ACT_ERRNO", "archMap": [{"architecture": "SCMP_ARCH_X86_64", "subArchitectures": ["SCMP_ARCH_X86", "SCMP_ARCH_X32"]},
                                                                {"architecture": "SCMP_ARCH_AARCH64", "subArchitectures": ["SCMP_ARCH_ARM"]}],
                "syscalls": [{"names": ["read", "socketcall", "write"], "action": "SCMP_ACT_ALLOW"},
                             {"names": ["socketcall"], "action": "SCMP_ACT_ALLOW", "includes": {"arches": ["s390"]}},
                             {"names": ["ptrace"], "action": "SCMP_ACT_ALLOW", "includes": {"minKernel": "4.8"}}]}
    cut = cut_upstream(upstream)
    assert cut["archMap"] == X86_64 and cut["defaultAction"] == "SCMP_ACT_ERRNO"
    assert [r["names"] for r in cut["syscalls"]] == [["read", "write"], [], ["ptrace"]]
    assert cut["syscalls"][1]["includes"] == {"arches": ["s390"]} and cut["syscalls"][2]["includes"] == {"minKernel": "4.8"}
    assert upstream["syscalls"][0]["names"] == ["read", "socketcall", "write"]          # the input is not edited


def test_the_upstream_file_is_present_and_its_source_is_recorded():
    """FAILS until the lead supplies the real moby file and fills UPSTREAM_SOURCE (the network was not available to W0a)."""
    assert UPSTREAM.is_file(), f"{UPSTREAM.name} is missing: fetch moby's profiles/seccomp/default.json at the 29.9.x tag (M4a §3.2)"
    assert UPSTREAM_SOURCE["tag"] and re.fullmatch(r"[0-9a-f]{40}", UPSTREAM_SOURCE["commit"] or ""), "record the tag and commit"
    assert UPSTREAM_SOURCE["sha256"] == hashlib.sha256(UPSTREAM.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def test_the_seccomp_golden_equals_the_upstream_with_exactly_the_two_edits():
    """FAILS until seccomp_moby_default.upstream.json exists (DSA_WRITE_GOLDENS=1 then writes seccomp_kernel.v1.json)."""
    assert UPSTREAM.is_file(), f"{UPSTREAM.name} is missing (see test_the_upstream_file_is_present_and_its_source_is_recorded)"
    expected = cut_upstream(load(UPSTREAM))
    if os.environ.get("DSA_WRITE_GOLDENS") == "1":
        KERNEL_SECCOMP.write_text(json.dumps(expected, indent=2, ensure_ascii=True) + "\n", encoding="utf-8", newline="\n")
    assert KERNEL_SECCOMP.is_file(), f"{KERNEL_SECCOMP.name} is missing; run with DSA_WRITE_GOLDENS=1"
    golden = load(KERNEL_SECCOMP)
    assert golden == expected and golden["archMap"] == X86_64
    assert not any("socketcall" in rule.get("names", []) for rule in golden["syscalls"])


def test_the_seccomp_golden_has_no_socketcall_and_one_architecture():
    assert KERNEL_SECCOMP.is_file(), f"{KERNEL_SECCOMP.name} is missing (it is cut from the upstream file)"
    golden = load(KERNEL_SECCOMP)
    assert golden["archMap"] == X86_64
    assert not any("socketcall" in rule.get("names", []) for rule in golden["syscalls"])
    assert "socketcall" not in KERNEL_SECCOMP.read_text(encoding="utf-8")


# --- the create-body and network goldens (M4a §3.2) --------------------------------------------------------------------------


def test_the_kernel_create_golden_is_the_hardening_list():
    body = load(GOLDEN / "kernel_create.v1.json")
    host = body["HostConfig"]
    assert body["Cmd"] == ["python", "-I", "-m", "kernel_agent"] and body["WorkingDir"] == "/" and body["User"] == "10001:10001"
    assert body["Image"].startswith("sha256:") and ":" not in body["Image"].removeprefix("sha256:")             # an id, never a tag
    env = dict(entry.split("=", 1) for entry in body["Env"])
    assert list(env) == ["KERNEL_TOKEN", "PYTHONHASHSEED", "HOME", "JUPYTER_RUNTIME_DIR", "MPLCONFIGDIR", "IPYTHONDIR",
                         "JUPYTER_CONFIG_DIR", "JUPYTER_DATA_DIR", "HTTPS_PROXY", "HTTP_PROXY"]
    assert re.fullmatch(r"[0-9a-f]{64}", env["KERNEL_TOKEN"]) and env["PYTHONHASHSEED"] == "0" and env["HOME"] == "/tmp"
    assert (env["IPYTHONDIR"], env["JUPYTER_CONFIG_DIR"], env["JUPYTER_DATA_DIR"]) == (
        "/opt/dsa/ipython", "/opt/dsa/jupyter/config", "/opt/dsa/jupyter/data")
    assert set(body["Labels"]) == {"dsa.kernel", "dsa.stack", "dsa.project", "dsa.language", "dsa.image", "dsa.profile"}
    assert host["ReadonlyRootfs"] is True and host["Tmpfs"] == {"/tmp": "rw,noexec,nosuid,size=1g"}
    assert host["CapDrop"] == ["ALL"] and "CapAdd" not in host and host["Privileged"] is False and host["Devices"] == []
    assert host["SecurityOpt"][0] == "no-new-privileges:true" and "unconfined" not in json.dumps(host["SecurityOpt"])
    assert host["PidsLimit"] == 512 and host["Memory"] == host["MemorySwap"] == c.PROFILES["small"].mem_bytes
    assert host["NanoCpus"] == c.PROFILES["small"].cpus * 10**9
    assert host["CgroupnsMode"] == "private" and host["OomScoreAdj"] == 1000 and host["RestartPolicy"] == {"Name": "no"}
    assert host["LogConfig"] == {"Type": "local", "Config": {"max-size": "10m", "max-file": "2"}}
    assert "ExtraHosts" not in host and "Init" not in host and "Init" not in body
    stack, project = body["Labels"]["dsa.stack"], body["Labels"]["dsa.project"]
    assert host["NetworkMode"] == f"{stack}_sbx_{project}"
    assert host["Mounts"] == [
        {"Type": "volume", "Source": f"{stack}_projects", "Target": "/work", "VolumeOptions": {"Subpath": f"{project}/work"}},
        {"Type": "volume", "Source": f"{stack}_projects", "Target": "/data/in", "ReadOnly": True,
         "VolumeOptions": {"Subpath": f"{project}/inputs"}}]


def test_the_golden_names_the_seccomp_value_by_a_token_that_the_diff_replaces():
    """The golden holds ``seccomp=<jcs of contracts/golden/seccomp_kernel.v1.json>`` verbatim: M4-1's diff test substitutes
    ``"seccomp=" + jcs(seccomp_kernel.v1.json).decode()`` for it (the file is too large to read in a golden)."""
    assert load(GOLDEN / "kernel_create.v1.json")["HostConfig"]["SecurityOpt"][1] == "seccomp=<jcs of contracts/golden/seccomp_kernel.v1.json>"


def test_the_project_network_golden():
    body = load(GOLDEN / "project_network.v1.json")
    assert body == {"Name": "dsagents_sbx_demo-project", "Driver": "bridge", "Internal": True, "EnableIPv6": False,
                    "Options": {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"},
                    "Labels": {"dsa.stack": "dsagents", "dsa.project": "demo-project"}}
    create = load(GOLDEN / "kernel_create.v1.json")
    assert create["HostConfig"]["NetworkMode"] == body["Name"] and create["Labels"]["dsa.project"] == body["Labels"]["dsa.project"]


# --- config, pyproject, env, the test image ----------------------------------------------------------------------------------


def test_paths_host_and_images_in_both_views():
    home = Path("/srv/dsa")
    assert Paths(home=home).host == home / "runtime" / "host" and Paths(home=home).images == home / "runtime" / "images"
    assert Paths(home=home, view="container").host == home / "host"
    assert Paths(home=home, view="container").images == home / "images"           # /srv/dsa/images: M4a §5, ADR-0008 §1.3 f


def test_pyproject_carries_w0as_additions():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    main = [d for d in project["project"]["dependencies"] if d.startswith("aiohttp")]
    assert main == ["aiohttp>=3.14,<4"]
    extras = project["project"]["optional-dependencies"]
    assert not any(d.startswith("aiohttp") for d in extras["dev"]) and "nbformat>=5.11,<6" in extras["dev"]
    assert extras["kernel"] == ["jupyter_client>=8.10,<9", "ipykernel>=7.4,<8"]
    pytest_cfg = project["tool"]["pytest"]["ini_options"]
    assert "images/ds-py" in pytest_cfg["pythonpath"]
    markers = {m.split(":", 1)[0] for m in pytest_cfg["markers"]}
    assert {"kernel", "posix", "live", "pg"} <= markers
    # kernel and posix are opt-in (M4a §10); ui too, from M7's pre-step (M7 §14)
    assert pytest_cfg["addopts"] == "-m 'not live and not kernel and not posix and not ui and not e2e'"


def test_the_test_image_dockerfile_follows_section_10():
    text = (ROOT / "images" / "test" / "Dockerfile").read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
    assert re.fullmatch(r"FROM python:3\.12-slim-bookworm@sha256:[0-9a-f]{64}", lines[0])
    assert 'pip install --no-cache-dir -e ".[dev,checks,kernel]"' in text and "USER 10001:10001" in lines
    assert lines[-1].startswith("CMD ") and "kernel or posix" in lines[-1]
    assert [line for line in lines if line.startswith(("EXPOSE", "ENTRYPOINT", "VOLUME"))] == []


def test_the_test_image_context_keeps_tests_and_drops_secrets():
    # The root .dockerignore (written for dsa/core) drops tests/; BuildKit's per-Dockerfile ignore file replaces it (M4a §5).
    path = ROOT / "images" / "test" / "Dockerfile.dockerignore"
    assert path.is_file(), "without it the root .dockerignore strips tests/ and the runner collects nothing"
    entries = {line.strip().rstrip("/") for line in path.read_text(encoding="utf-8").splitlines() if line.strip() and line[0] != "#"}
    assert {"**/.env", "**/.env.*", ".git", ".venv", ".claude", "var"} <= entries
    assert not entries & {"tests", "prototypes", "src", "pyproject.toml", "contracts", "skills"}


# --- FakeEngine --------------------------------------------------------------------------------------------------------------


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture
async def docker(engine):
    async with httpx.AsyncClient(transport=engine.transport, base_url="http://docker") as client:
        yield client


async def test_fake_engine_reports_version_info_and_any_platform(engine, docker):
    version = (await docker.get("/v1.48/version")).json()
    assert version["Platform"]["Name"] == DESKTOP_PLATFORM and version["Version"] == "29.9.1"
    engine.platform = "Docker Engine - Community"
    assert (await docker.get("/version")).json()["Platform"]["Name"] == "Docker Engine - Community"
    info = (await docker.get("/info")).json()
    assert info["CgroupVersion"] == "2" and any("seccomp" in o for o in info["SecurityOptions"]) and info["MemTotal"] > 0


async def test_fake_engine_containers_start_inspect_update_kill_and_remove(engine, docker):
    body = json.loads((GOLDEN / "kernel_create.v1.json").read_text(encoding="utf-8"))
    made = await docker.post("/v1.48/containers/create", params={"name": "k1"}, json=body)
    assert made.status_code == 201
    cid = made.json()["Id"]
    assert (await docker.post("/containers/create", params={"name": "k1"}, json=body)).status_code == 409
    assert (await docker.post(f"/containers/{cid}/start")).status_code == 204
    state = (await docker.get("/containers/k1/json")).json()
    assert state["State"]["Running"] and state["HostConfig"]["Memory"] == 4 * 2**30 and state["Config"]["Labels"]["dsa.kernel"] == "1"
    refused = await docker.post(f"/containers/{cid}/update", json={"Memory": 8 * 2**30})             # Memory above the old MemorySwap
    assert refused.status_code == 500
    raised = await docker.post(f"/containers/{cid}/update", json={"Memory": 8 * 2**30, "MemorySwap": 8 * 2**30, "NanoCpus": 4 * 10**9})
    assert raised.status_code == 200 and engine.update_calls == [(cid, {"Memory": 8 * 2**30, "MemorySwap": 8 * 2**30, "NanoCpus": 4 * 10**9})]
    listed = (await docker.get("/containers/json", params={"filters": json.dumps({"label": ["dsa.kernel=1", "dsa.stack=dsagents"]})})).json()
    assert [row["Names"] for row in listed] == [["/k1"]]
    assert (await docker.get("/containers/json", params={"filters": json.dumps({"label": ["dsa.stack=other"]})})).json() == []
    assert (await docker.delete(f"/containers/{cid}")).status_code == 409                          # running: needs force
    assert (await docker.post(f"/containers/{cid}/kill")).status_code == 204 and not engine.get("k1").running
    assert (await docker.delete(f"/containers/{cid}", params={"force": "true"})).status_code == 204
    assert (await docker.get("/containers/k1/json")).status_code == 404
    assert engine.calls_matching(r"/stop") == []                                                    # the assertion M4-1's tests make


async def test_fake_engine_oom_exit_stats_and_events(engine, docker):
    c1 = engine.add_container("k2", labels={"dsa.kernel": "1"})
    engine.set_stats("k2", memory_stats={"usage": 123, "stats": {"file_dirty": 1}})
    assert (await docker.get("/containers/k2/stats", params={"stream": "false", "one-shot": "true"})).json()["memory_stats"]["usage"] == 123
    engine.inject_oom("k2")
    inspected = (await docker.get(f"/containers/{c1.id}/json")).json()["State"]
    assert inspected["OOMKilled"] is True and inspected["Running"] is False and inspected["ExitCode"] == 137
    assert [e["Action"] for e in engine.events] == ["oom", "die"]
    streamed = (await docker.get("/events", params={"since": "1"})).text.strip().splitlines()
    assert [json.loads(line)["Action"] for line in streamed] == ["die"]
    assert (await docker.get("/containers/k2/stats")).status_code == 409                          # an exited container has no stats


async def test_fake_engine_networks_volumes_and_a_slow_answer(engine, docker):
    net = json.loads((GOLDEN / "project_network.v1.json").read_text(encoding="utf-8"))
    assert (await docker.post("/networks/create", json=net)).status_code == 201
    assert (await docker.post("/networks/create", json=net)).status_code == 409
    inspected = (await docker.get(f"/networks/{net['Name']}")).json()
    assert inspected["Internal"] is True and inspected["Options"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    own = engine.add_container("sandboxd", labels={"com.docker.compose.project": "dsagents"}, id="f" * 64)
    assert (await docker.post(f"/networks/{net['Name']}/connect", json={"Container": own.id[:12]})).status_code == 200
    assert (await docker.get(f"/networks/{net['Name']}")).json()["Containers"] == {own.id: {}}
    labelled = (await docker.get("/networks", params={"filters": json.dumps({"label": ["dsa.stack=dsagents"]})})).json()
    assert [n["Name"] for n in labelled] == [net["Name"]]
    assert (await docker.get("/volumes/dsagents_projects")).status_code == 404
    engine.volumes.add("dsagents_projects")
    assert (await docker.get("/volumes/dsagents_projects")).status_code == 200
    engine.slow(r"GET /version", 0.05)
    assert (await docker.get("/version")).status_code == 200
    assert (await docker.get("/images/json")).status_code == 501                                    # not a call sandboxd makes


def test_a_surrogate_key_and_value_together_are_replaced_and_listed_not_a_protocol_error():
    out = {"output_type": "display_data", "data": {"text/plain": "x"}, "metadata": {"\ud800": "\udfff"}}
    r = check(outputs=[out])
    assert r.outputs[0]["metadata"] == {"\ufffd": "\ufffd"} and len(r.invalid) == 2
    jcs(r.model_dump(mode="json"))


@pytest.mark.parametrize("out", [
    {"output_type": "display_data", "data": {"text/plain": "x"}, "metadata": {"n": 2**60}},
    {"output_type": "display_data", "data": {"text/plain": 2**60}, "metadata": {}},
    {"output_type": "display_data", "data": {"image/png": float("inf")}, "metadata": {}}])
def test_an_unsafe_number_anywhere_in_outputs_is_replaced_and_listed_not_a_protocol_error(out):
    r = check(outputs=[out], mem_peak=5)
    assert r.mem_peak == 5 and r.invalid
    jcs(r.model_dump(mode="json"))
