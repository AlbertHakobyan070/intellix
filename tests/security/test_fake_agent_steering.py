"""M4-8's hermetic red team against a fake agent (ADR-0008 Follow-ups, M4a contract, Hermetic tests; docs/contracts/M4a.md §3.4).

Kernel code shares the agent's uid and token, so it can steer what the agent reports. ADR-0008 §1.3 b: sandboxd times each
execute itself and bounds the memory readings by the kernel's limit. Two cells here, on M4-1's own harness (a ``Sandboxd`` over
``FakeEngine``, a fake clock, a fake agent behind ``httpx.MockTransport``): no Docker, no network, runs by default.
"""
# ruff: noqa: E501
from __future__ import annotations

import pytest

from tests.sandboxd.test_app import Harness, execute_request

GIB = 2**30


@pytest.fixture
async def h(tmp_path):
    harness = await Harness(tmp_path).start()
    yield harness
    await harness.sd.aclose()


async def test_an_agent_reporting_memory_above_the_kernels_limit_gets_null_and_is_listed_in_invalid(h):
    state = await h.create(profile="small")                                  # a 4 GiB kernel
    h.agent.overrides.update(mem_peak=5 * GIB, mem_need_peak=6 * GIB, mem_need_start=1 * GIB)
    r = await h.execute(state.kernel_id, execute_request("c1"))
    assert r.status == "ok"
    assert r.mem_peak is None and r.mem_need_peak is None, "a reading above the limit is the kernel steering the agent"
    assert r.mem_need_start == 1 * GIB, "a reading within the limit is kept"
    assert {i.field for i in r.invalid} == {"mem_peak", "mem_need_peak"}


async def test_a_one_ms_cell_that_ran_ten_seconds_leaves_duration_ms_within_1_percent_of_sandboxds_wall_time(h):
    state = await h.create(profile="small")

    async def hook(host, payload):
        h.clock.advance(10.0)                                                # sandboxd's clock: the cell really ran 10 s
        return h.agent.answer(host, payload, agent_duration_ms=1)            # the agent (steered by the cell) says 1 ms

    h.agent.hook = hook
    r = await h.execute(state.kernel_id, execute_request("c1"))
    assert r.agent_duration_ms == 1, "the agent's figure is kept as the agent's"
    assert abs(r.duration_ms - 10_000) <= 100, f"duration_ms {r.duration_ms} must be sandboxd's own wall time (10 s), not the agent's"
