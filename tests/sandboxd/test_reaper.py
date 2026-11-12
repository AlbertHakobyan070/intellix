# ruff: noqa: E501
"""M4-1 acceptance: the idle reaper (docs/contracts/M4a.md §3.4; ADR-0008 §1.3 b, "Between executes"), on a fake clock.

Settings under test are the defaults: 1200 s idle, a pass every 60 s, 0.1 CPU-seconds per second. CPU use never counts as activity.
"""
from __future__ import annotations

import pytest

from tests.sandboxd.test_app import Harness, execute_request


@pytest.fixture
async def h(tmp_path):
    harness = await Harness(tmp_path).start()
    yield harness
    await harness.sd.aclose()


def cpu(h: Harness, kernel_id: str, seconds: float) -> None:
    h.engine.set_stats(kernel_id, cpu_stats={"cpu_usage": {"total_usage": int(seconds * 1e9)}})


async def test_a_kernel_idle_past_the_reap_time_is_killed_and_removed_and_one_just_inside_is_kept(h):
    state = await h.create()
    await h.execute(state.kernel_id, execute_request("c1"))
    h.clock.advance(1199)
    await h.sd.reap_pass()
    assert state.kernel_id in h.sd.kernels
    h.clock.advance(2)
    await h.sd.reap_pass()
    assert state.kernel_id not in h.sd.kernels and h.kernel_containers() == []
    assert not h.engine.calls_matching(r"/stop") and h.engine.calls_matching(r"kill|force=")
    with pytest.raises(h.ApiError) as error:
        await h.execute(state.kernel_id, execute_request("c2"))
    assert error.value.status == 404


async def test_a_kernel_that_never_ran_an_execute_idles_from_its_start(h):
    state = await h.create()
    h.clock.advance(1201)
    await h.sd.reap_pass()
    assert state.kernel_id not in h.sd.kernels


async def test_cpu_use_never_counts_as_activity_so_a_kernel_under_the_rate_is_still_reaped_on_time(h):
    state = await h.create()
    await h.execute(state.kernel_id, execute_request("c1"))
    for minute in range(1, 22):                                  # 0.05 CPU-s per s, below the 0.1 rate: busy-looking but allowed
        h.clock.advance(60)
        cpu(h, state.kernel_id, 3.0 * minute)
        await h.sd.reap_pass()
        if minute < 21:
            assert state.kernel_id in h.sd.kernels, minute
    assert state.kernel_id not in h.sd.kernels


async def test_a_kernel_using_cpu_between_executes_above_the_rate_is_restarted(h):
    busy, calm = await h.create(project="p1"), await h.create(project="p2")
    for k in (busy, calm):
        await h.execute(k.kernel_id, execute_request("c1"))
    h.clock.advance(60)
    cpu(h, busy.kernel_id, 20.0)                                 # 0.33 CPU-s per s
    cpu(h, calm.kernel_id, 1.0)                                  # 0.017
    await h.sd.reap_pass()
    assert busy.kernel_id not in h.sd.kernels and calm.kernel_id in h.sd.kernels
    assert h.engine.calls_matching(r"kill|force=") and not h.engine.calls_matching(r"/stop")


async def test_the_reapers_reads_never_move_the_window_of_cpu_s_between(h):
    state = await h.create()
    cpu(h, state.kernel_id, 0.0)
    await h.execute(state.kernel_id, execute_request("c1"))
    h.clock.advance(30)
    cpu(h, state.kernel_id, 2.0)                                 # 0.067 per s: under the rate, so the kernel stays
    await h.sd.reap_pass()
    assert state.kernel_id in h.sd.kernels
    cpu(h, state.kernel_id, 5.0)
    second = await h.execute(state.kernel_id, execute_request("c2"))
    assert second.cpu_s_between == pytest.approx(5.0), "from the previous execute's second read, not from the reaper's pass"


async def test_a_kernel_with_an_execute_in_flight_or_queued_is_never_reaped(h):
    import asyncio
    state = await h.create()
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1", timeout_s=5)))
    await h.agent.wait_running()
    h.clock.advance(5000)
    cpu(h, state.kernel_id, 10000.0)
    await h.sd.reap_pass()
    assert state.kernel_id in h.sd.kernels
    gate.set()
    await run


async def test_a_slow_kill_earlier_in_the_pass_does_not_inflate_the_next_kernel_rate(h):
    a = await h.create(project="p1")
    b = await h.create(project="p2")
    h.clock.advance(1200)
    cpu(h, b.kernel_id, 0.0)
    await h.execute(b.kernel_id, execute_request("c1"))
    h.clock.advance(1)
    orig = h.sd.ops.end_container

    async def slow_end(cid):
        h.clock.advance(10)
        cpu(h, b.kernel_id, 0.5)
        return await orig(cid)

    h.sd.ops.end_container = slow_end
    await h.sd.reap_pass()
    assert a.kernel_id not in h.sd.kernels
    assert b.kernel_id in h.sd.kernels, "0.5 CPU-s over 11 s is 0.045 per s, under the 0.1 rate"


async def test_an_execute_that_starts_during_the_reapers_stats_read_is_not_cancelled(h):
    import asyncio

    state = await h.create()
    cpu(h, state.kernel_id, 0.0)
    await h.execute(state.kernel_id, execute_request("c1"))
    h.clock.advance(2)
    gate = asyncio.Event()
    h.agent.hold(gate)
    orig = h.sd.ops.stats
    box: dict = {}

    async def stats(cid):
        if "run" not in box:
            box["run"] = asyncio.create_task(h.execute(state.kernel_id, execute_request("c2")))
            await h.agent.wait_running()
            cpu(h, state.kernel_id, 1.5)
        return await orig(cid)

    h.sd.ops.stats = stats
    await h.sd.reap_pass()
    gate.set()
    response = await box["run"]
    assert response.status == "ok" and state.kernel_id in h.sd.kernels
