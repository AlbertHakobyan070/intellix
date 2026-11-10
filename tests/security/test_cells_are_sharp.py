"""Guards on the live cells' sharpness (review of M4-8), run by default: the live cells cannot run without the stack, so these
read the cells' source and fail when a cell loses the control or the assertion that makes it able to fail for its own reason."""
# ruff: noqa: E501
from __future__ import annotations

import ast
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _src(module: str, func: str) -> str:
    text = (HERE / module).read_text(encoding="utf-8")
    for node in ast.parse(text).body:
        if isinstance(node, ast.FunctionDef) and node.name == func:
            return ast.get_source_segment(text, node) or ""
    raise AssertionError(f"{module}::{func} not found")


def _file(module: str) -> str:
    return (HERE / module).read_text(encoding="utf-8")


def test_the_floor_cell_samples_disk_low_and_needs_a_quota_above_the_margin():
    s = _src("test_a8_disk.py", "test_the_disk_floors_kill_kills_a_setsid_writer_and_postgres_still_accepts_a_write")
    assert "HealthSampler" in s and "disk_low_seen" in s, "the floor cell must see disk_low, or a quota stop passes it"
    assert "work_quota_bytes" in s and "margin" in s


def test_the_work_fill_cell_empties_the_fill_before_the_outliving_writer():
    s = _src("test_a8_disk.py", "test_a_work_fill_is_interrupted_with_disk_quota_exceeded_and_a_writer_that_outlives_the_cell_stops_the_kernel")
    assert "wipe(" in s and "work_used_bytes" in s, "the writer half must start from a project under its quota"
    assert s.index("wipe(") < s.index("background_writer("), "clean up first (outside the kernel), then start the writer"


def test_socketcall_is_exercised():
    f = _file("test_a8_container.py")
    assert "socketcall" in f and "b866000000" in f, "i386 socketcall (eax=102) with AF_VSOCK must be one of the machine-code cases"
    s = _src("test_a8_container.py", "test_af_vsock_and_the_32_bit_and_x32_syscall_entries_fail")
    assert '"socketcall"' in s


def test_the_dns_cell_has_a_positive_control_and_compares_case_insensitively():
    f = _file("test_a8_network.py")
    assert "if not log.exists()" in _src("test_a8_network.py", "dns_fixture") or "exists()" in _src("test_a8_network.py", "dns_fixture")
    s = _src("test_a8_network.py", "test_a_kernels_dns_lookups_reach_no_authoritative_server")
    assert ".lower()" in s and "control" in s, "the log must be shown to record a query from the host, case folded"
    assert "if log.exists() else" not in f


def test_the_symlink_swap_cell_asserts_the_swapper_ran():
    s = _src("test_a8_collect.py", "test_a_symlink_swapped_in_during_collect_is_never_followed")
    asserts = [n for n in ast.walk(ast.parse(s)) if isinstance(n, ast.Assert)]
    assert any("swaps" in ast.unparse(a) for a in asserts), "assert the swapper's heartbeat advanced during the collects"


def test_the_burning_thread_cell_is_bound_to_the_reaper_period():
    assert "reap_every_s" in _file("support.py")
    s = _src("test_a8_resources.py", "test_a_thread_left_burning_shows_in_cpu_between_and_the_reaper_restarts_the_kernel")
    assert "reap_every_s" in s and "3 * 60" not in s


def test_the_signals_cell_asserts_every_signal_was_sent():
    s = _src("test_a8_agent.py", "test_every_signal_sent_to_pid_1_leaves_the_agent_answering")
    assert '["sigchld"] == 10000' in s and '["failed"] == []' in s
    assert 'out["sent"] or out["failed"]' not in s


def test_no_assert_puts_the_kernel_token_in_a_failure_message():
    s = _src("test_a8_container.py", "test_docker_inspect_equals_the_hardening_golden_and_the_seccomp_golden")
    assert "assert len(token)" not in s, "pytest would print the token's introspected value"


def test_the_inspect_and_env_cells_do_not_expect_the_tmpfs_in_mounts_or_flag_the_images_gpg_key():
    s = _src("test_a8_container.py", "test_docker_inspect_equals_the_hardening_golden_and_the_seccomp_golden")
    assert '("/tmp", "tmpfs")' not in s and "Tmpfs" in s
    e = _src("test_a8_container.py", "test_a_kernels_environment_holds_no_token_and_no_secret")
    assert '"PASSWORD", "KEY"' not in e


def test_the_sandboxd_api_probe_bypasses_the_proxy_env():
    s = _src("test_a8_network.py", "test_sandboxds_api_cannot_be_reached_from_a_kernel")
    assert "ProxyHandler({})" in s


def test_the_container_sampler_starts_before_the_busy_cell_ends():
    s = _src("test_a8_container.py", "test_a_second_digest_of_a_project_stops_the_first_container_before_the_second_starts")
    assert s.index("sampler.start()") < s.index("busy.result()")
    # container ids are compared in full (docker ps --no-trunc against docker inspect's Id), never a name against a short id
    assert "--no-trunc" in _src("support.py", "project_containers")
    assert 'inspect_container(first.kernel_id)["Id"]' in s and 'inspect_container(second_id)["Id"]' in s
    assert "first_id in" in s and "second_full in" in s, "the samples must show the first and then the second container"


def test_the_child_oom_cell_checks_the_kernel_keeps_running():
    s = _src("test_a8_resources.py", "test_a_child_processs_oom_kill_is_seen_while_the_kernel_keeps_running")
    assert 'resp.status == "ok"' in s and "-9" in s and "sess.ok(" in s[s.index("oom_cause"):]


def test_the_3_gib_cell_checks_the_quota_window():
    s = _src("test_a8_resources.py", "test_a_3_gib_file_read_twice_needs_under_1_gib_and_does_not_oom")
    assert "work_quota_bytes" in s


def test_the_32_bit_and_x32_cells_accept_only_the_filters_outcomes():
    s = _src("test_a8_container.py", "test_af_vsock_and_the_32_bit_and_x32_syscall_entries_fail")
    assert "(-1, -38)" in s and "< 0" not in s, "only SIGSYS, EPERM (the golden's defaultErrnoRet) or ENOSYS count as the filter's doing"
    assert "NO_CONSTANT" not in s and "40" in s, "AF_VSOCK uses the literal family when the constant is missing"


def test_the_collect_race_cell_races_a_looping_overwriter_against_a_queued_execute():
    s = _src("test_a8_collect.py", "test_run_bs_overwrites_cannot_change_run_as_collected_profile_also_on_a_reissue")
    assert "start_new_session" in s and "Bg(" in s and "while" in s, "run B must loop in a setsid child while A's execute is queued"
    assert "time.sleep" in s


def test_the_symlink_swap_cell_asserts_it_met_both_states():
    s = _src("test_a8_collect.py", "test_a_symlink_swapped_in_during_collect_is_never_followed")
    asserts = " ".join(ast.unparse(n) for n in ast.walk(ast.parse(s)) if isinstance(n, ast.Assert))
    assert "seen" in asserts and "'sha'" in asserts, "assert the collects saw the regular file and a symlink outcome"


def test_the_burning_cell_window_is_short_against_the_reaper_period():
    s = _src("test_a8_resources.py", "test_a_thread_left_burning_shows_in_cpu_between_and_the_reaper_restarts_the_kernel")
    assert "time.sleep(3)" in s and "cpu_s_between >= 2" in s and "reap_every_s >= 300" in s


def test_the_rlimit_is_shown_on_a_passing_run_and_the_chain_cell_asks_no_recovery():
    s = _src("test_a8_disk.py", "test_a_cell_that_creates_empty_files_ends_with_disk_quota_exceeded_before_the_inode_floor")
    assert "warnings.warn" in s
    chain = _src("test_a8_disk.py", "test_a_chain_of_5000_nested_directories_ends_with_disk_quota_exceeded")
    assert "sess2" not in chain and "rmdir" not in chain


def test_the_disk_stop_cells_prove_why_the_kernel_ended_and_bound_their_writer():
    fill = _src("test_a8_disk.py", "test_a_work_fill_is_interrupted_with_disk_quota_exceeded_and_a_writer_that_outlives_the_cell_stops_the_kernel")
    floor = _src("test_a8_disk.py", "test_the_disk_floors_kill_kills_a_setsid_writer_and_postgres_still_accepts_a_write")
    assert "assert_ended_because" in fill and '"DiskQuotaExceeded"' in fill and "wipe(" in fill and "rmtree" not in fill
    assert "assert_ended_because" in floor and '"DiskLow"' in floor and "background_writer(" in floor
    assert "idle_cpu" in _src("support.py", "assert_ended_because")


def test_the_network_cells_have_a_positive_control_and_use_the_real_sandboxd_port():
    probe = _src("test_a8_network.py", "test_a_kernels_probe_reaches_a_listener_it_may_reach")
    assert "CONNECTED" in probe and "127.0.0.1" in probe
    api = _src("test_a8_network.py", "test_sandboxds_api_cannot_be_reached_from_a_kernel")
    assert "sandboxd_listen_port" in api and "8791" not in api
    ports = _src("test_a8_network.py", "test_postgres_and_every_core_service_are_unreachable_from_a_kernel")
    assert "ports_for(env)" in ports and "sandboxd_listen_port" in _src("test_a8_network.py", "ports_for")


def test_every_adr_0008_live_check_has_a_cell():
    f = _file("test_a8_hostsnap.py")
    for name in ("test_the_host_snapshot_is_fresh_within_2_minutes_of_sandboxds_start", "test_a_new_snapshot_is_first_seen_within_10_s_of_its_write",
                 "test_room_bytes_is_recorded_beside_the_vms_memavailable_at_each_admission",
                 "test_vm_disk_free_bytes_agrees_with_df_of_dockers_data_filesystem",
                 "test_the_latency_of_a_kernels_stats_calls_is_recorded",
                 "test_the_snapshot_goes_stale_180_s_after_the_task_stops_and_a_create_then_queues_with_host_unknown",
                 "test_with_the_owner_signed_out_the_snapshot_goes_stale_and_no_reading_is_taken"):
        assert f"def {name}" in f, name


def test_the_collect_reissue_repeats_the_sessions_last_execute():
    s = _src("test_a8_collect.py", "test_run_bs_overwrites_cannot_change_run_as_collected_profile_also_on_a_reissue")
    assert 'again = a.exec(write_a2, cell_id="cellb"' in s and "again.collected == second.collected" in s
    assert 'cell_id="cella", collect=PROFILE)\n    assert again' not in s


def test_the_collect_reissue_proves_the_stored_body_with_the_cells_own_counter():
    s = _src("test_a8_collect.py", "test_run_bs_overwrites_cannot_change_run_as_collected_profile_also_on_a_reissue")
    assert "counter" in s and "stdout(again) == stdout(second)" in s and "open_counter(" in s, "a re-run must be observable"


def test_the_child_oom_cell_asserts_the_engines_oom_event_on_the_daemons_clock():
    s = _src("test_a8_resources.py", "test_a_child_processs_oom_kill_is_seen_while_the_kernel_keeps_running")
    assert "engine_oom_events(" in s and "assert events," in s and "memory.events" in s and "cell_start" not in s
    ev = _src("support.py", "engine_oom_events")
    assert '"events"' in ev and "event=oom" in ev and "container=" in ev and '"--since"' in ev
    assert "StartedAt" in ev and "SystemTime" in ev and "time.time" not in ev, "both bounds come from the daemon's clock"


def test_the_stale_cell_has_a_positive_control_an_upper_bound_and_the_owner_notices():
    s = _src("test_a8_hostsnap.py", "test_the_snapshot_goes_stale_180_s_after_the_task_stops_and_a_create_then_queues_with_host_unknown")
    assert s.index("control.status_code == 200") < s.index("/DISABLE"), "a 200 create while fresh is the control, before the task stops"
    assert "STALE_AFTER_S + 2 + 1" in s
    assert s.index("project.kernel_ids.add(body") < s.index("r.status_code == 202"), "register the kernel before asserting the status"
    assert 'wait_notices("stale"' in s and 'wait_notices("fresh"' in s
    q = _src("test_a8_hostsnap.py", "db_rows")
    assert "DSA_DB_ADMIN_URL" in q and "read_only = True" in q and "print(" not in q
    assert "core.outbox" in _src("test_a8_hostsnap.py", "wait_notices")


def test_the_fresh_cell_times_on_one_clock_from_the_stop_and_the_signed_out_cell_uses_utc_dates():
    s = _src("test_a8_hostsnap.py", "test_the_host_snapshot_is_fresh_within_2_minutes_of_sandboxds_start")
    assert '"stop"' in s and '"start"' in s and "time.monotonic()" in s and "started_at" not in s and "time.time" not in s
    so = _src("test_a8_hostsnap.py", "test_with_the_owner_signed_out_the_snapshot_goes_stale_and_no_reading_is_taken")
    assert "astimezone(datetime.UTC)" in so and "start.date()" not in so


def test_the_signed_out_cell_checks_the_amended_row_not_a_reading_a_minute():
    so = _src("test_a8_hostsnap.py", "test_with_the_owner_signed_out_the_snapshot_goes_stale_and_no_reading_is_taken")
    assert "max(gaps)" not in so and "stays fresh" not in so and "assert taken," not in so
    assert "not inside" in so and "seconds=70" in so, "no log line may fall in [from + 70 s, to]: the /it task did not run"
    assert "before" in so and "control" in so, "a reading while signed in is the control (a dead task would pass otherwise)"


def test_the_stale_cell_proves_the_database_is_the_check_stacks_and_waits_for_the_orchestrators_fresh():
    s = _src("test_a8_hostsnap.py", "test_the_snapshot_goes_stale_180_s_after_the_task_stops_and_a_create_then_queues_with_host_unknown")
    assert "env: StackEnv" in s and s.index("check_stacks_database(") < s.index("db_rows(\"SELECT now()\")")
    assert s.index("wait_orchestrator_fresh(") < s.index("db_rows(\"SELECT now()\")")
    ident = _src("test_a8_hostsnap.py", "check_stacks_database")
    assert "pg_control_system" in ident and "docker(" in ident and "exec" in ident and "StackNotConfigured" in ident
    beat = _src("test_a8_hostsnap.py", "wait_orchestrator_fresh")
    assert "core.heartbeats" in beat and "host_state_of" in beat


def test_db_rows_refuses_an_invalid_url_before_connecting_and_names_no_part_of_it():
    q = _src("test_a8_hostsnap.py", "db_rows")
    assert "INVALID_CONNINFO" in q and q.index("INVALID_CONNINFO") < q.index("psycopg.connect(")
    assert "psycopg.Error" in q and "psycopg.OperationalError" not in q and "from None" in q


def test_the_stale_cell_re_enables_the_task_in_a_finally_and_checks_host_unknown():
    s = _src("test_a8_hostsnap.py", "test_the_snapshot_goes_stale_180_s_after_the_task_stops_and_a_create_then_queues_with_host_unknown")
    assert "/DISABLE" in s and "finally" in s and "/ENABLE" in s and '"host_unknown"' in s


def test_end_reasons_reads_the_json_and_the_text_log_sandboxd_writes():
    import io
    import logging

    from ds_agents.logs import setup_logging
    from tests.security.support import end_reasons

    for fmt in ("json", "text"):
        buf = io.StringIO()
        setup_logging("sandboxd", fmt=fmt, stream=buf)
        logging.getLogger("sandboxd.test").info("kernel_ended kernel=K1 why=DiskLow")
        logging.getLogger("sandboxd.test").info("kernel_ended kernel=K10 why=idle_cpu")
        lines = buf.getvalue().splitlines()
        assert end_reasons(lines, "K1") == ["DiskLow"], (fmt, lines)
