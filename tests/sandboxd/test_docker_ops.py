# ruff: noqa: E501
"""M4-1 acceptance: the Engine API layer (docs/contracts/M4a.md §3.1, §3.2): the two pure body builders against their goldens, the
versioned path, and the ending of a container by ``kill`` and a forced remove.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ds_agents.plan.canonical import jcs
from ds_agents.sandboxd.contract import PROFILES
from ds_agents.sandboxd.docker_ops import (
    API_VERSION,
    DockerError,
    DockerOps,
    kernel_create_body,
    kernel_id_for,
    project_network_body,
)
from tests.sandboxd.fake_engine import FakeEngine

GOLDEN = Path(__file__).resolve().parents[2] / "contracts" / "golden"
TOKEN = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"
IMAGE = "sha256:" + "ab" * 32


def golden_body() -> dict:
    body = json.loads((GOLDEN / "kernel_create.v1.json").read_text(encoding="utf-8"))
    seccomp = jcs(json.loads((GOLDEN / "seccomp_kernel.v1.json").read_text(encoding="utf-8"))).decode()
    literal = "seccomp=<jcs of contracts/golden/seccomp_kernel.v1.json>"
    assert body["HostConfig"]["SecurityOpt"][1] == literal, "the golden holds the literal token the test substitutes (W0a)"
    body["HostConfig"]["SecurityOpt"][1] = "seccomp=" + seccomp
    return body


def test_the_kernel_create_body_equals_its_golden_with_the_seccomp_profile_substituted():
    body = kernel_create_body("dsagents", "dsagents_projects", "demo-project", "py", IMAGE, "small", TOKEN)
    assert body == golden_body()
    host = body["HostConfig"]
    assert "Init" not in host and "CapAdd" not in host and host["Privileged"] is False and host["CapDrop"] == ["ALL"]
    assert host["SecurityOpt"][1].startswith("seccomp={") and "unconfined" not in " ".join(host["SecurityOpt"])
    assert json.loads(host["SecurityOpt"][1].removeprefix("seccomp=")) == json.loads((GOLDEN / "seccomp_kernel.v1.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("profile", ["small", "medium", "large"])
def test_the_limits_come_from_the_profile_table_in_bytes_and_nano_cpus(profile):
    host = kernel_create_body("s", "s_projects", "p1", "py", IMAGE, profile, TOKEN)["HostConfig"]
    spec = PROFILES[profile]
    assert host["Memory"] == host["MemorySwap"] == spec.mem_bytes and host["NanoCpus"] == spec.cpus * 10**9
    assert isinstance(host["NanoCpus"], int)


def test_gpu_has_no_body():
    with pytest.raises(ValueError):
        kernel_create_body("s", "s_projects", "p1", "py", IMAGE, "gpu", TOKEN)


def test_the_project_network_body_equals_its_golden():
    assert project_network_body("dsagents", "demo-project") == json.loads((GOLDEN / "project_network.v1.json").read_text(encoding="utf-8"))


def test_the_kernel_id_is_stack_project_language_and_the_first_12_hex_of_the_image_id():
    assert kernel_id_for("dsagents", "demo-project", "py", IMAGE) == "dsagents-k-demo-project-py-" + "ab" * 6


async def test_calls_carry_the_versioned_path_and_kill_then_forced_remove_end_a_container():
    engine = FakeEngine()
    ops = DockerOps(transport=engine.transport)
    cid = await ops.create("k1", {"Image": IMAGE, "Labels": {"dsa.kernel": "1"}})
    await ops.start(cid)
    await ops.end_container(cid)
    assert API_VERSION == "v1.48"
    assert all(p.startswith(f"/{API_VERSION}/") for m, p in engine.calls if "/version" not in p)
    assert engine.containers == {} and not engine.calls_matching(r"/stop")
    await ops.end_container(cid)                           # already gone: idempotent, no error
    await ops.aclose()


async def test_an_engine_error_is_a_docker_error_with_its_status_and_message():
    ops = DockerOps(transport=FakeEngine().transport)
    with pytest.raises(DockerError) as error:
        await ops.inspect("nope")
    assert error.value.status == 404 and "No such container" in error.value.message
    assert await ops.volume_exists("missing") is False
