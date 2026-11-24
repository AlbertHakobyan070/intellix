"""M4-1 acceptance: admission (docs/contracts/M4a.md §3.4, M4a-D3, D8, D14; ADR-0008 §1.3 d and f, A2, A5).

``compute_room`` is the rule's arithmetic, tested on its own terms; the rest drives creates through the harness: the lock with two
concurrent creates, LRU eviction before queueing, ``409 profile_exceeds_budget``, the ``202`` reasons, strict FIFO, the poll TTL,
the in-place raise, one kernel per project, and the host corroboration of M4a-D14 b (fake snapshot file and clock).
"""
# ruff: noqa: E501
from __future__ import annotations

import asyncio

import pytest

from ds_agents.sandboxd import contract as c
from ds_agents.sandboxd.admission import HostGate, Live, UsageWindow, compute_room, parse_wsl_size, version_tuple
from ds_agents.sandboxd.docker_ops import DockerError
from tests.sandboxd.test_app import GIB, IMAGE_ID, OLD_ID, Harness, execute_request, snapshot_dict

HOST = c.HostSnapshot.model_validate(snapshot_dict(commit_limit_bytes=30 * GIB, commit_used_bytes=20 * GIB, vm_private_bytes=0,
                                                   wslconfig={"memory": "8GB", "swap": "0", "processors": None}))


def room(live=(), *, s=None, snapshot=HOST, host_ok=True, mode="required", budget=8 * GIB, total=16 * GIB, floor=2 * GIB):
    return compute_room(budget=budget, vm_mem_total=total, snapshot=snapshot, host_ok=host_ok, host_mode=mode, floor=floor,
                        live=list(live), s=s or {})


def kernel(cid, limit, usage) -> Live:
    return Live(id=cid, name=cid, limit=limit, usage=usage, kernel=True)


# --- the arithmetic ------------------------------------------------------------------------------------------------------------


def test_room_budget_is_the_budget_minus_the_live_kernels_limits_and_other_containers_do_not_count():
    r = room([kernel("k1", 4 * GIB, 0), Live(id="svc", name="svc", limit=GIB, usage=0, kernel=False)])
    assert r.room_budget == 4 * GIB


def test_room_host_is_infinite_when_the_vm_cannot_exceed_the_commit_headroom_and_off_is_infinite_too():
    far = c.HostSnapshot.model_validate(snapshot_dict(commit_limit_bytes=30 * GIB, commit_used_bytes=20 * GIB, vm_private_bytes=12 * GIB))
    assert room(snapshot=far).room_host is None                      # W_max (16) - V (12) = 4 <= H - F = 8
    assert room(mode="off").room_host is None


def test_room_host_is_the_headroom_minus_floor_minus_held_and_held_uses_the_smaller_of_usage_now_and_at_the_reading():
    live = [kernel("k1", 4 * GIB, 3 * GIB)]
    assert room(live, s={"k1": 2 * GIB}).room_host == 6 * GIB                                   # (10 - 2) - (4 - min(3, 2))
    assert room(live, s={"k1": 3 * GIB + GIB}).room_host == 7 * GIB                              # (10 - 2) - (4 - min(3, 4))
    other = Live(id="o", name="o", limit=GIB, usage=GIB // 2, kernel=False)
    assert room(live + [other], s={"k1": 2 * GIB}).room_host == 5 * GIB                           # a container created since: s = 0
    over = kernel("k2", GIB, 2 * GIB)                                                            # briefly above its limit: offsets no other
    assert room([over], s={"k2": 2 * GIB}).room_host == 8 * GIB


def test_a_live_container_without_a_limit_stops_admission_while_the_term_is_on_and_is_named():
    r = room([Live(id="u", name="unbounded", limit=0, usage=0, kernel=False)])
    assert (r.room_host, r.reason) == (0, "host_commit") and r.unlimited == ("unbounded",)


def test_a_stale_or_uncorroborated_snapshot_gives_room_host_zero_with_host_unknown():
    r = room(host_ok=False)
    assert (r.room_host, r.reason, r.room) == (0, "host_unknown", 0)
    assert room(snapshot=None, host_ok=False).reason == "host_unknown"


def test_w_max_is_unknown_when_the_cap_cannot_be_parsed_so_the_term_stays_on_and_an_absent_key_is_half_the_ram():
    bad = c.HostSnapshot.model_validate(snapshot_dict(commit_limit_bytes=30 * GIB, commit_used_bytes=20 * GIB, vm_private_bytes=15 * GIB,
                                                      wslconfig={"memory": "banana", "swap": None, "processors": None}))
    assert room(snapshot=bad).room_host is not None
    half = c.HostSnapshot.model_validate(snapshot_dict(commit_limit_bytes=30 * GIB, commit_used_bytes=20 * GIB, vm_private_bytes=15 * GIB,
                                                       ram_total_bytes=32 * GIB, wslconfig={"memory": None, "swap": None, "processors": None}))
    assert room(snapshot=half, total=8 * GIB).room_host is None, "cap = 50% of 32 GiB = 16, W_max 16, 16 - 15 = 1 <= 8: infinite"


def test_the_binding_term_is_the_smaller_room_and_room_max_ignores_the_kernels():
    tight = c.HostSnapshot.model_validate(snapshot_dict(commit_limit_bytes=30 * GIB, commit_used_bytes=26 * GIB, vm_private_bytes=0))
    r = room([kernel("k1", 4 * GIB, 0)], snapshot=tight, s={"k1": 0})
    assert r.reason == "host_commit" and r.room_host == -2 * GIB and r.room == -2 * GIB      # (H - F) - held = 2 - 4: overcommitted
    assert r.room_max == 2 * GIB, "no kernel live: K = 0 and nothing held for a kernel"
    assert room([kernel("k1", 4 * GIB, 0)]).reason == "sandbox_budget", "the budget binds when the host term is infinite"


def test_the_usage_window_freezes_the_minimum_at_each_new_taken_at_and_a_container_created_since_counts_zero():
    w = UsageWindow()
    w.sample({"a": 5})
    w.roll()                                  # first window: nothing was live at its start, so s is 0
    assert w.s == {"a": 0}
    w.sample({"a": 5, "b": 9})
    w.sample({"a": 3, "b": 9})
    w.roll()
    assert w.s == {"a": 3, "b": 0}, "b was not live at the previous reading"


def test_wsl_sizes_and_versions_parse_as_wsl_and_the_contract_do():
    assert parse_wsl_size("8GB") == 8 * GIB and parse_wsl_size("512MB") == 512 * 2**20 and parse_wsl_size("1024") == 1024
    assert parse_wsl_size("banana") is None and parse_wsl_size(None) is None
    assert version_tuple("3.0.3") == version_tuple("3.0.3.0") and version_tuple("6.18.54.1-1")[:4] == (6, 18, 54, 1)
    assert version_tuple("three") is None and version_tuple("3") is None


# --- creates through the harness -----------------------------------------------------------------------------------------------------


@pytest.fixture
async def h(tmp_path):
    harness = await Harness(tmp_path, mem_budget_gb=8).start()
    yield harness
    await harness.sd.aclose()


async def test_the_profile_table_in_bytes_decides_and_a_profile_over_the_budget_is_409_with_its_detail_and_gpu_is_unavailable(h):
    with pytest.raises(h.ApiError) as error:
        await h.create(profile="large")
    assert (error.value.status, error.value.code) == (409, "profile_exceeds_budget")
    assert error.value.detail == {"profile": "large", "mem_bytes": 16 * GIB, "budget_bytes": 8 * GIB}
    with pytest.raises(h.ApiError) as error:
        await h.create(profile="gpu")
    assert (error.value.status, error.value.code) == (409, "profile_unavailable")
    assert h.kernel_containers() == [] and h.sd.queue_length == 0, "neither is ever queued"


async def test_two_concurrent_creates_are_decided_in_turn_each_against_the_others_limit(tmp_path):
    h = await Harness(tmp_path, mem_budget_gb=5).start()
    h.engine.slow(r"POST /containers/create", 0.1)                       # widens the window in which both would read K = 0
    a, b = await asyncio.gather(h.create_raw(project="p1"), h.create_raw(project="p2"))
    states = sorted([a, b], key=lambda x: x[0])
    assert [s[0] for s in states] == [200, 202] and states[1][1].state == "queued" and states[1][1].queue_reason == "sandbox_budget"
    assert len(h.kernel_containers()) == 1


async def test_the_least_recently_used_idle_kernel_is_evicted_before_a_create_is_queued_and_running_kernels_never_are(h):
    p1 = await h.create(project="p1")
    h.clock.advance(10)
    p2 = await h.create(project="p2")
    h.clock.advance(10)
    p3 = await h.create(project="p3")                                    # 4 + 4 + 4 > 8: evicts p1, the least recently used
    assert p3.state == "ready" and p1.kernel_id not in h.sd.kernels and p2.kernel_id in h.sd.kernels
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(p2.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    h.clock.advance(10)
    p4 = await h.create_raw(project="p4")                                # p2 runs, p3 is idle: p3 is evicted, p2 is not
    assert p4[0] == 200 and p3.kernel_id not in h.sd.kernels and p2.kernel_id in h.sd.kernels
    gate.set()
    await run


async def test_the_queue_is_strict_fifo_a_large_request_is_not_starved_by_small_ones_and_a_poll_completes_a_create(h):
    p1 = await h.create(project="p1")
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(p1.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    big = await h.create_raw(project="p2", profile="medium")             # needs 8 GiB, 4 are free
    small = await h.create_raw(project="p3")                             # would fit, but the head of line is the medium
    assert (big[0], small[0]) == (202, 202)
    assert (await h.sd.get_kernel(small[1].kernel_id)).state == "queued", "it fits (4 free) but waits behind the head of line"
    assert [x[1].queue_reason for x in (big, small)] == ["sandbox_budget", "sandbox_budget"]
    assert (await h.sd.get_kernel(big[1].kernel_id)).state == "queued"
    gate.set()
    await run
    h.agent.hook = None
    h.clock.advance(1)
    assert (await h.sd.get_kernel(big[1].kernel_id)).state in ("starting", "ready"), "p1 is idle now: evicted for the head of line"
    assert p1.kernel_id not in h.sd.kernels


async def test_an_entry_not_polled_within_the_ttl_is_dropped_and_the_next_one_proceeds(h):
    p1 = await h.create(project="p1")
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(p1.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    first = await h.create_raw(project="p2", profile="medium")
    second = await h.create_raw(project="p3")
    h.clock.advance(30)
    await h.sd.get_kernel(second[1].kernel_id)                           # only the second is polled
    h.clock.advance(31)
    await h.sd.get_kernel(second[1].kernel_id)
    with pytest.raises(h.ApiError) as error:
        await h.sd.get_kernel(first[1].kernel_id)
    assert error.value.status == 404, "dropped at DSA_SANDBOX_QUEUE_POLL_TTL_S"
    gate.set()
    await run
    h.agent.hook = None
    assert (await h.sd.get_kernel(second[1].kernel_id)).state in ("starting", "ready")


async def test_a_larger_profile_for_the_live_kernel_raises_its_limits_in_place_in_one_update_and_a_smaller_one_keeps_the_larger(h):
    small = await h.create(profile="small")
    containers = len(h.engine.containers)
    status, medium = await h.create_raw(profile="medium")
    assert status == 200 and medium.profile == "medium" and medium.kernel_id == small.kernel_id and len(h.engine.containers) == containers
    [(cid, update)] = h.engine.update_calls
    assert update == {"Memory": 8 * GIB, "MemorySwap": 8 * GIB, "NanoCpus": 4 * 10**9} and cid == h.engine.get(small.kernel_id).id
    assert (await h.create(profile="small")).profile == "medium"
    assert len(h.engine.update_calls) == 1


async def test_a_raise_that_needs_room_evicts_an_idle_kernel_first_and_never_recreates_the_raised_one(tmp_path):
    h = await Harness(tmp_path, mem_budget_gb=8).start()
    p1, p2 = await h.create(project="p1"), await h.create(project="p2")
    status, state = await h.create_raw(project="p1", profile="medium")       # 8 + 4 > 8: the idle p2 goes, then the raise fits
    assert (status, state.profile, state.kernel_id) == (200, "medium", p1.kernel_id) and p2.kernel_id not in h.sd.kernels
    assert not h.engine.calls_matching(r"DELETE .*" + p1.kernel_id) and len(h.engine.update_calls) == 1


async def test_one_kernel_per_project_a_second_digest_waits_project_busy_outside_the_fifo_and_the_first_is_stopped_before_the_second_starts(h):
    h.pins = [OLD_ID, IMAGE_ID]
    h.write_pin()
    first = await h.create(project="p1", image_digest=OLD_ID)
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(first.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    status, second = await h.create_raw(project="p1", image_digest=IMAGE_ID)
    assert (status, second.state, second.queue_reason) == (202, "queued", "project_busy")
    other = await h.create_raw(project="p2")
    assert other[0] == 200, "a project_busy entry never holds the FIFO's head: another project is admitted meanwhile"
    marker = len(h.engine.calls)
    gate.set()
    await run
    h.agent.hook = None
    after = await h.sd.get_kernel(second.kernel_id)
    assert after.state in ("starting", "ready") and first.kernel_id not in h.sd.kernels
    calls = [f"{m} {p}" for m, p in h.engine.calls[marker:]]
    ended = next(i for i, x in enumerate(calls) if "kill" in x or "force=" in x)
    created = next(i for i, x in enumerate(calls) if "containers/create" in x)
    assert ended < created, "the first container is stopped before the second starts"


async def test_a_project_busy_entry_is_dropped_at_the_poll_ttl(h):
    h.pins = [OLD_ID, IMAGE_ID]
    h.write_pin()
    first = await h.create(project="p1", image_digest=OLD_ID)
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(first.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    _, second = await h.create_raw(project="p1", image_digest=IMAGE_ID)
    h.clock.advance(61)
    with pytest.raises(h.ApiError) as error:
        await h.sd.get_kernel(second.kernel_id)
    assert error.value.status == 404
    gate.set()
    await run


# --- host corroboration (M4a-D14 b) -------------------------------------------------------------------------------------------------


async def test_before_a_new_taken_at_a_create_queues_host_unknown_and_is_admitted_once_the_reading_passes(tmp_path):
    h = await Harness(tmp_path).start(host=False)
    status, state = await h.create_raw()
    assert (status, state.queue_reason) == (202, "host_unknown")
    h.write_snapshot(taken_at="2026-11-09T10:15:00+00:00")
    await h.sd.refresh_host()
    assert (await h.create_raw())[0] == 202, "one reading is not a change"
    h.clock.advance(5)
    h.write_snapshot(taken_at="2026-11-09T10:16:00+00:00")
    await h.sd.refresh_host()
    assert (await h.sd.get_kernel(state.kernel_id)).state in ("starting", "ready")


async def test_a_stale_snapshot_queues_creates_host_unknown_and_running_kernels_continue(h):
    state = await h.create()
    h.clock.advance(181)
    await h.sd.refresh_host()
    assert (await h.create_raw(project="p2"))[1].queue_reason == "host_unknown"
    assert (await h.execute(state.kernel_id, execute_request("c1"))).status == "ok"
    assert (await h.sd.health()).host_state == "stale"


@pytest.mark.parametrize("wsl", ["3.0.2.0", "3.0.4.0"])
async def test_a_parsed_wsl_version_below_the_minimum_or_unequal_to_the_acknowledgement_is_host_unpatched_and_stops_every_kernel(h, wsl):
    one, two = await h.create(project="p1"), await h.create(project="p2")
    gate = asyncio.Event()
    h.agent.hold(gate, ignore_interrupt=True)
    run = asyncio.create_task(h.execute(one.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    h.clock.advance(5)
    h.write_snapshot(taken_at="2026-11-09T10:17:00+00:00", wsl_version=wsl)
    await h.sd.refresh_host()
    assert (await run).status == "lost" and h.kernel_containers() == []
    with pytest.raises(h.ApiError) as error:
        await h.create(project="p3")
    assert (error.value.status, error.value.code) == (409, "host_unpatched")
    with pytest.raises(h.ApiError) as error:                              # no kernel left, and the key was never accepted: 404 first
        await h.execute(two.kernel_id, execute_request("c9"))
    assert error.value.status == 404
    assert (await h.sd.health()).host_unpatched is True


async def test_a_null_wsl_version_queues_a_create_host_unknown_and_stops_no_kernel_and_a_null_after_unpatched_does_not_clear_it(h):
    state = await h.create()
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(state.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    h.clock.advance(5)
    h.write_snapshot(taken_at="2026-11-09T10:17:00+00:00", wsl_version=None, wsl_kernel_version=None, errors=["wsl"])
    await h.sd.refresh_host()
    assert (await h.create_raw(project="p2"))[1].queue_reason == "host_unknown" and state.kernel_id in h.sd.kernels
    gate.set()
    assert (await run).status == "ok"
    h.agent.hook = None
    h.clock.advance(5)
    h.write_snapshot(taken_at="2026-11-09T10:18:00+00:00", wsl_version="3.0.2.0")
    await h.sd.refresh_host()
    assert (await h.sd.health()).host_unpatched is True
    h.clock.advance(5)
    h.write_snapshot(taken_at="2026-11-09T10:19:00+00:00", wsl_version=None, wsl_kernel_version=None, errors=["wsl"])
    await h.sd.refresh_host()
    assert (await h.sd.health()).host_unpatched is True, "a null reading is no evidence of a patch"
    h.clock.advance(5)
    h.write_snapshot(taken_at="2026-11-09T10:20:00+00:00")                       # a later passing reading clears it
    await h.sd.refresh_host()
    assert (await h.sd.health()).host_unpatched is False


async def test_3_0_3_equals_3_0_3_0_in_either_direction(tmp_path):
    h = await Harness(tmp_path, wsl_verified="3.0.3.0").start(host=False)
    await h.pass_host(wsl_version="3.0.3")
    assert (await h.create()).state == "ready"


async def test_host_snapshot_off_on_a_docker_desktop_engine_refuses_every_create(tmp_path):
    h = await Harness(tmp_path, host_snapshot="off").start(host=False)
    await h.pass_host()
    with pytest.raises(h.ApiError) as error:
        await h.create()
    assert (error.value.status, error.value.code) == (409, "host_unpatched")


async def test_a_vm_kernel_that_differs_from_the_installed_package_queues_host_unknown_and_equal_prefixes_are_admitted(tmp_path):
    from tests.sandboxd.fake_engine import FakeEngine
    engine = FakeEngine(info={"KernelVersion": "6.6.87.2-microsoft-standard-WSL2"})
    h = await Harness(tmp_path, engine=engine).start(host=False)
    await h.pass_host(wsl_version="3.0.3.0", wsl_kernel_version="6.18.54.1-1")
    status, state = await h.create_raw()
    assert (status, state.queue_reason) == (202, "host_unknown")
    h.clock.advance(30)
    assert (await h.sd.get_kernel(state.kernel_id)).state == "queued", "never admitted"
    assert (await h.sd.health()).vm_kernel == "6.6.87.2-microsoft-standard-WSL2"
    equal = FakeEngine(info={"KernelVersion": "6.18.54.1-microsoft-standard-WSL2"})
    ok = await Harness(tmp_path / "ok", engine=equal).start(host=False)
    await ok.pass_host(wsl_version="3.0.3.0", wsl_kernel_version="6.18.54.1-1")
    assert (await ok.create()).state == "ready"


async def test_the_commit_term_queues_with_host_commit_when_the_headroom_is_short(tmp_path):
    h = await Harness(tmp_path, mem_budget_gb=8).start(host=False)
    await h.pass_host(commit_limit_bytes=30 * GIB, commit_used_bytes=29 * GIB, vm_private_bytes=0)     # H - F < 4 GiB
    status, state = await h.create_raw()
    assert (status, state.queue_reason) == (202, "host_commit")


async def test_health_reports_the_room_the_host_and_the_checked_platform(h):
    health = await h.sd.health()
    assert (health.docker, health.stack, health.host_state, health.egress, health.disk_low) == (True, "dsa-test", "fresh", "unavailable", False)
    assert health.mem_budget_gb == 8 and health.room_bytes == health.room_max_bytes == 8 * GIB and health.room_reason == "sandbox_budget"
    assert health.platform.startswith("Docker Desktop 4.98.0") and health.wsl_verified == "3.0.3" and health.wsl_snapshot == "3.0.3.0"
    assert health.wsl_kernel_snapshot == "6.18.54.1-1" and health.security_options and health.vm_cpus == 8
    await h.create()
    after = await h.sd.health()
    assert after.kernels == 1 and after.mem_reserved_gb == 4 and after.room_bytes == 4 * GIB and after.room_max_bytes == 8 * GIB


# --- review M4-1 fixes: one live kernel per project through the FIFO; a failing head does not wedge the queue -----------------------


async def test_two_queued_creates_for_one_project_never_run_two_kernels_at_once(tmp_path):
    h = await Harness(tmp_path, mem_budget_gb=8).start()
    h.pins = [OLD_ID, IMAGE_ID]
    h.write_pin()
    a, b = await h.create(project="p8"), await h.create(project="p9")
    gate = asyncio.Event()
    h.agent.hold(gate)
    ra = asyncio.create_task(h.execute(a.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    rb = asyncio.create_task(h.execute(b.kernel_id, execute_request("c1", step_id="s.b")))
    await h.agent.wait_running()
    _, k1 = await h.create_raw(project="p1", image_digest=OLD_ID)
    _, k2 = await h.create_raw(project="p1", image_digest=IMAGE_ID)
    assert (k1.state, k2.state) == ("queued", "queued")
    gate.set()
    await ra
    await rb
    h.agent.hook = None
    for _ in range(3):
        await h.sd.drain_queue()
        assert len([k for k in h.sd.kernels.values() if k.project == "p1"]) <= 1
    await h.sd.get_kernel(k2.kernel_id)
    assert [k.image_digest for k in h.sd.kernels.values() if k.project == "p1"] == [IMAGE_ID]
    await h.sd.aclose()


async def test_a_fifo_head_whose_start_fails_answers_its_own_poller_and_the_next_entry_is_admitted(tmp_path):
    h = await Harness(tmp_path, mem_budget_gb=8).start()
    a = await h.create(project="p2")
    gate = asyncio.Event()
    h.agent.hold(gate)
    run = asyncio.create_task(h.execute(a.kernel_id, execute_request("c1")))
    await h.agent.wait_running()
    _, head = await h.create_raw(project="p1", profile="medium")
    _, other = await h.create_raw(project="p3")
    real = h.sd.ops.start
    calls = []

    async def failing_start(ref):
        calls.append(ref)
        if len(calls) == 1:
            raise DockerError(500, "image gone")
        return await real(ref)

    h.sd.ops.start = failing_start
    h.agent.hook = None
    gate.set()
    await run
    h.clock.advance(1)
    assert (await h.sd.get_kernel(other.kernel_id)).state == "ready"     # another project's poll never sees the head's error
    with pytest.raises(h.ApiError) as error:
        await h.sd.get_kernel(head.kernel_id)
    assert (error.value.status, error.value.code) == (409, "kernel_not_ready")
    await h.sd.aclose()


def test_the_age_is_never_negative_when_a_reading_lands_after_now_was_read():
    """health() reads `now`, then awaits Docker; a reading taken meanwhile is newer, and a negative host_age_s failed the
    Health model (NonNegInt): /v1/health answered 422 and the owner's chat flapped "unknown" / "fresh again" (2026-11-20)."""
    gate = HostGate(mode="off", fresh_s=60.0, wsl_min=(0, 0, 0, 0), wsl_verified=(0, 0, 0, 0), vm_kernel=None)
    gate._last_change = 100.0
    assert gate.age_s(97.4) == 0
    assert gate.age_s(130.9) == 30
