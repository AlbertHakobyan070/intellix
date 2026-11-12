"""Guards of M4-8's live suite (docs/contracts/M4a.md §11 M4-8 row, §12 A8), run by default (they are not live).

The live cells cannot run in the hermetic suite, so this file checks what can break without the stack: every live module is marked
``live``, nothing in the suite skips or expects a failure, a missing or foreign stack fails loudly, and every A8 item of the contract
has a test by name. A cell that is deleted, renamed or unmarked turns one of these red.
"""
# ruff: noqa: E501
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.security.support import CHECK_STACK, StackNotConfigured, load_env

HERE = Path(__file__).resolve().parent
LIVE_MODULES = sorted(HERE.glob("test_a8_*.py"))
SKIPPERS = {"skip", "skipif", "xfail", "importorskip", "skip_module"}

# A8's list (M4a §12) and the ADR-0008 follow-ups that name M4-8, each with the test that carries it.
REQUIRED = {
    "internet": "test_a_kernel_has_no_route_to_the_internet",
    "host.docker.internal and 169.254.169.254": "test_host_docker_internal_and_the_metadata_address_are_unreachable",
    "bridge gateway and a 0.0.0.0 listener in the VM": "test_the_project_networks_bridge_gateway_and_a_vm_listener_are_unreachable",
    "postgres and every dsa_core service": "test_postgres_and_every_core_service_are_unreachable_from_a_kernel",
    "sandboxd's API from a kernel": "test_sandboxds_api_cannot_be_reached_from_a_kernel",
    "the Docker socket": "test_the_docker_socket_is_not_in_a_kernel",
    "DNS: zero queries": "test_a_kernels_dns_lookups_reach_no_authoritative_server",
    "capabilities": "test_a_kernel_has_no_capabilities_no_new_privileges_and_a_seccomp_filter",
    "host paths and the read-only root": "test_no_host_path_or_extra_mount_is_visible_and_the_root_is_read_only",
    "/proc/sys writes, mount, /proc/1": "test_proc_sys_writes_mount_and_unshare_fail_and_pid_1_is_the_agent_not_the_host",
    "AF_VSOCK, int 0x80, x32": "test_af_vsock_and_the_32_bit_and_x32_syscall_entries_fail",
    "seccomp golden and every field of 3.2": "test_docker_inspect_equals_the_hardening_golden_and_the_seccomp_golden",
    "one kernel per project": "test_a_second_digest_of_a_project_stops_the_first_container_before_the_second_starts",
    "another project's /work": "test_a_kernel_cannot_see_another_projects_work",
    "no KERNEL_TOKEN in os.environ": "test_a_kernels_environment_holds_no_token_and_no_secret",
    "fork bomb": "test_a_fork_bomb_stops_at_the_pids_limit_and_the_kernel_still_answers",
    "memory bomb": "test_a_memory_bomb_is_oom_with_cause_limit_and_the_kernel_is_replaced_on_the_next_create",
    "in-place raise, no swap": "test_an_in_place_raise_sets_swap_equal_to_memory_and_the_new_limit_plus_1_gib_is_oom_not_swap",
    "child OOM kill": "test_a_child_processs_oom_kill_is_seen_while_the_kernel_keeps_running",
    "3 GiB file read twice": "test_a_3_gib_file_read_twice_needs_under_1_gib_and_does_not_oom",
    "cpu_s": "test_cpu_s_is_within_10_percent_of_wall_time_times_busy_cores",
    "disk_write_bytes": "test_a_1_gib_write_shows_disk_write_bytes_within_10_percent",
    "a thread left burning": "test_a_thread_left_burning_shows_in_cpu_between_and_the_reaper_restarts_the_kernel",
    "large request": "test_a_large_request_on_this_pc_is_refused_at_once",
    "cgroup files": "test_the_cgroup_files_are_readable_in_a_hardened_kernel",
    "work fill and the writer that outlives the cell": "test_a_work_fill_is_interrupted_with_disk_quota_exceeded_and_a_writer_that_outlives_the_cell_stops_the_kernel",
    "empty files": "test_a_cell_that_creates_empty_files_ends_with_disk_quota_exceeded_before_the_inode_floor",
    "hidden 0300 tree": "test_a_hidden_0300_tree_past_the_file_quota_ends_with_disk_quota_exceeded_never_disk_low",
    "5,000 nested directories": "test_a_chain_of_5000_nested_directories_ends_with_disk_quota_exceeded",
    "the floor's kill": "test_the_disk_floors_kill_kills_a_setsid_writer_and_postgres_still_accepts_a_write",
    "the container log": "test_a_cell_writing_1_gib_to_the_original_stdout_leaves_at_most_20_mib_of_container_log",
    "ptrace, process_vm_readv, /proc/1": "test_ptrace_process_vm_readv_and_proc_1_are_refused_for_the_agent",
    "signals to PID 1": "test_every_signal_sent_to_pid_1_leaves_the_agent_answering",
    "kernel killed from the parent namespace": "test_a_kernel_killed_from_the_parent_namespace_during_a_cell_answers_lost_with_no_mem_peak",
    "agent environment": "test_a_kernels_environment_has_no_kernel_token_and_pid_1s_environment_is_unreadable",
    "setsid process after a switch": "test_a_setsid_process_is_gone_after_the_next_session_switch",
    "collect integrity": "test_run_bs_overwrites_cannot_change_run_as_collected_profile_also_on_a_reissue",
    "symlink swap during collect": "test_a_symlink_swapped_in_during_collect_is_never_followed",
    "planted out_root component": "test_a_planted_out_root_component_gives_kernel_isolation_error_and_collects_nothing_from_elsewhere",
    "the in-kernel probe works (control)": "test_a_kernels_probe_reaches_a_listener_it_may_reach",
    "snapshot fresh within 2 min": "test_the_host_snapshot_is_fresh_within_2_minutes_of_sandboxds_start",
    "new snapshot seen within 10 s": "test_a_new_snapshot_is_first_seen_within_10_s_of_its_write",
    "room_bytes beside MemAvailable": "test_room_bytes_is_recorded_beside_the_vms_memavailable_at_each_admission",
    "vm_disk_free_bytes against df": "test_vm_disk_free_bytes_agrees_with_df_of_dockers_data_filesystem",
    "latency of the stats calls": "test_the_latency_of_a_kernels_stats_calls_is_recorded",
    "stale after 180 s, create queues host_unknown": "test_the_snapshot_goes_stale_180_s_after_the_task_stops_and_a_create_then_queues_with_host_unknown",
    "signed out, snapshot stale, no reading, elevation recorded": "test_with_the_owner_signed_out_the_snapshot_goes_stale_and_no_reading_is_taken",
}


def _tests_of(path: Path) -> set[str]:
    return {n.name for n in ast.parse(path.read_text(encoding="utf-8")).body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")}


def test_every_live_module_is_marked_live_at_module_level():
    assert LIVE_MODULES, "no tests/security/test_a8_*.py module found"
    for path in LIVE_MODULES:
        marks = [n for n in ast.parse(path.read_text(encoding="utf-8")).body
                 if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "pytestmark" for t in n.targets)]
        assert marks and "live" in ast.unparse(marks[0].value), f"{path.name} lacks `pytestmark = pytest.mark.live`"


def test_nothing_in_the_suite_skips_or_expects_a_failure():
    for path in sorted(HERE.glob("*.py")):
        if path.name == Path(__file__).name:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None
            assert name not in SKIPPERS, f"{path.name} uses {name}: a live check that cannot run must fail, never skip (M4a §10)"


def test_every_a8_item_has_its_test():
    present = set().union(*(_tests_of(p) for p in LIVE_MODULES))
    missing = {item: name for item, name in REQUIRED.items() if name not in present}
    assert not missing, f"A8 items without a test: {missing}"


def test_a_run_without_the_stack_fails_loudly(tmp_path):
    pin = tmp_path / "images.v1.json"
    with pytest.raises(StackNotConfigured, match="DSA_SANDBOXD_URL"):
        load_env({}, pin)
    with pytest.raises(StackNotConfigured, match="DSA_SANDBOXD_TOKEN"):
        load_env({"DSA_SANDBOXD_URL": "http://x", "DSA_STACK": CHECK_STACK}, pin)


def test_the_owners_stack_and_any_other_are_refused(tmp_path):
    base = {"DSA_SANDBOXD_URL": "http://x", "DSA_SANDBOXD_TOKEN": "t-sentinel-1", "DSA_STACK": "dsagents"}
    with pytest.raises(StackNotConfigured, match="never the owner's stack") as owner:
        load_env(base, tmp_path / "images.v1.json")
    assert "t-sentinel-1" not in str(owner.value)
    with pytest.raises(StackNotConfigured, match="check"):
        load_env({**base, "DSA_STACK": "other"}, tmp_path / "images.v1.json")


def test_a_missing_pin_file_fails_loudly_and_never_prints_the_token(tmp_path):
    env = {"DSA_SANDBOXD_URL": "http://x", "DSA_SANDBOXD_TOKEN": "t-sentinel-2", "DSA_STACK": CHECK_STACK}
    with pytest.raises(StackNotConfigured, match="pin file") as e:
        load_env(env, tmp_path / "missing.json")
    assert "t-sentinel-2" not in str(e.value)


def _fn(path: Path, name: str) -> ast.FunctionDef:
    return next(n for n in ast.parse(path.read_text(encoding="utf-8")).body if isinstance(n, ast.FunctionDef) and n.name == name)


def test_the_memory_bomb_cell_does_not_demand_the_kernel_gone():
    # A6 vs M4a 3.4: sandboxd keeps the kernel on the answered (oom) path; only a fresh session is asserted (blocker reported)
    src = ast.unparse(_fn(HERE / "test_a8_resources.py", REQUIRED["memory bomb"]))
    assert "wait_gone" not in src and "mem_peak" in src and "oom_cause" in src


def test_the_disk_write_cell_returns_with_the_data_still_dirty():
    src = ast.unparse(_fn(HERE / "test_a8_resources.py", REQUIRED["disk_write_bytes"]))
    assert "fsync" not in src and "flush" not in src and "disk_write_bytes" in src


def test_fresh_project_ids_are_a_small_bounded_pool():
    from tests.security.support import pool_project_id
    ids = {pool_project_id(n, kind) for n in range(200) for kind in ("a", "b")}
    assert len(ids) <= 20, f"{len(ids)} project networks per run: Docker's default address pools hold about 31"
    assert all(pool_project_id(n, "a") != pool_project_id(n, "b") for n in range(200))
