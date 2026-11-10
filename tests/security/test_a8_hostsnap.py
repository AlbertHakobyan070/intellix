"""A8, the host-snapshot and measurement rows of ADR-0008 "Follow-ups, M4a contract, Live checks" (docs/contracts/M4a.md §11 M4-8,
Revision 14: every row of that list gets a live cell).

Cells here: the snapshot seen fresh within 2 minutes; each new snapshot first seen within 10 s of its write; ``room_bytes`` recorded
beside the VM's ``MemAvailable`` at each admission; ``vm_disk_free_bytes`` against ``df`` of Docker's data filesystem in the VM;
the latency of a kernel's stats calls recorded; the snapshot going stale 180 s after the task stops with a create then queuing
``host_unknown`` (the cell ends the scheduled task with ``schtasks`` and re-enables it in a ``finally``; a refusal, e.g. for want of
elevation, fails loudly); the signed-out run (a post-hoc read of the log over an owner-supplied window: the ``/it`` task takes no reading while the owner is
signed out, so the snapshot goes stale, with the owner's answer on elevation; the create-queues-``host_unknown`` and running-kernels-
continue halves of that row cannot be read post hoc: reported blocker). The stale cell also reads the orchestrator's owner notice for each change (Amendment A1, Revision 15) from the check
stack's ``core.outbox`` over a read-only query with the host's ``DSA_DB_ADMIN_URL`` (never printed; the cell first proves by
``pg_control_system`` that it is the check stack's own Postgres, since every stack shares ``runtime/host`` and the owner's
orchestrator would otherwise write the same notices). Live; a missing stack fails.
Reported blockers (package report): sandboxd reads no ``MemAvailable`` (an M4-1 gap), so that cell substitutes the VM's reading.

Unverified assumptions, each labelled where it is made: the VM's memory and disk are read through a throwaway container of the ds-py
image (``/proc/meminfo``; a bind of ``/var/lib/docker`` for ``df``), which Docker Desktop is not verified to allow.
"""
# ruff: noqa: E501
from __future__ import annotations

import datetime
import json
import os
import subprocess
import time
import warnings
from pathlib import Path

import psycopg
import pytest

from ds_agents.config import paths
from ds_agents.db.pool import INVALID_CONNINFO, DbConfigError, conninfo_from_env, describe
from ds_agents.health.probes import host_state_of
from ds_agents.payloads import HeartbeatDetail
from tests.security.support import Api, Project, StackEnv, StackNotConfigured, docker, inspect_container, stack_containers

pytestmark = pytest.mark.live

FRESH_WITHIN_S = 120
SEEN_WITHIN_S = 10


def snapshot_path() -> Path:
    path = paths().host / "host_snapshot.json"
    if not path.exists():
        raise StackNotConfigured(f"{path} does not exist: the host snapshot task (A3) is not running, so these cells cannot run")
    return path


def file_taken_at() -> str:
    return str(json.loads(snapshot_path().read_text(encoding="utf-8"))["taken_at"])


def record(record_property, key: str, value: object) -> None:
    """Beside the result where a passing run shows it: junit properties and pytest's warnings summary."""
    record_property(key, str(value))
    warnings.warn(f"A8 {key}: {value}", stacklevel=2)


def vm_mem_available_bytes(env: StackEnv) -> int:
    """The VM's ``MemAvailable`` (a throwaway container shows the VM's /proc/meminfo; unverified on Docker Desktop)."""
    meminfo = docker("run", "--rm", "--network", "none", "--entrypoint", "cat", env.image_id, "/proc/meminfo")
    for line in meminfo.splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    raise AssertionError("/proc/meminfo in a throwaway container has no MemAvailable line")


def test_the_host_snapshot_is_fresh_within_2_minutes_of_sandboxds_start(env: StackEnv, api: Api) -> None:
    """The 2 minutes run on one clock (the host's monotonic one): the cell stops the check stack's sandboxd, takes t0, starts it
    again and requires fresh before t0 + 2 min, which is conservative (the start comes after t0). Restarting removes stale project
    networks at startup (M4a 3.5; every other cell cleans up its kernels)."""
    container = stack_containers(env.stack)["sandboxd"]["Id"]
    docker("stop", container)
    t0 = time.monotonic()
    docker("start", container)
    deadline = t0 + FRESH_WITHIN_S
    while True:
        try:
            health = api.health()
        except StackNotConfigured:                                    # sandboxd is still coming up
            health = None
        if health is not None and health.host_state == "fresh":
            break
        assert time.monotonic() < deadline, (f"host_state is {health and health.host_state!r} (host_age_s {health and health.host_age_s}) "
                                             f"{FRESH_WITHIN_S} s after sandboxd's start: the snapshot task is not writing (A3)")
        time.sleep(2)
    assert health.host_age_s is not None and health.host_age_s < 180, health.host_age_s
    assert health.host is not None and not health.host_unpatched


def test_a_new_snapshot_is_first_seen_within_10_s_of_its_write(api: Api) -> None:
    """The window of ``s_c`` (ADR-0008 §1.3 d): sandboxd reads the file every ``DSA_HOST_SNAPSHOT_READ_S`` (5 s). The cell waits for
    the file's ``taken_at`` to change (the task writes once a minute), then times how long /v1/health takes to show it."""
    start = file_taken_at()
    deadline = time.monotonic() + 150
    while True:
        now_taken = file_taken_at()
        if now_taken != start:
            break
        assert time.monotonic() < deadline, f"the snapshot file's taken_at ({start}) did not change in 150 s: the task is not writing"
        time.sleep(0.25)
    written_at = snapshot_path().stat().st_mtime                      # the write that produced now_taken (or a later one)
    seen_at = None
    while True:
        health = api.health()
        if health.host is not None and health.host.taken_at == now_taken:
            seen_at = time.time()
            break
        if time.time() - written_at > 3 * SEEN_WITHIN_S:
            break
        time.sleep(0.5)
    assert seen_at is not None, f"/v1/health never showed the snapshot with taken_at {now_taken} within {3 * SEEN_WITHIN_S} s"
    assert seen_at - written_at <= SEEN_WITHIN_S, f"the new snapshot was first seen {seen_at - written_at:.1f} s after its write (> {SEEN_WITHIN_S} s)"


def test_room_bytes_is_recorded_beside_the_vms_memavailable_at_each_admission(
        env: StackEnv, api: Api, project: Project, record_property) -> None:
    """ADR-0008: "the VM's MemAvailable, as sandboxd reads it, is recorded beside room_bytes at each admission". Nothing in
    sandboxd's health carries a MemAvailable (reported blocker), so the cell records, at each of two admissions, ``room_bytes`` and
    ``room_reason`` from /v1/health with the VM's MemAvailable read from /proc/meminfo in a throwaway container."""
    rows = []
    for n in range(2):
        before = api.health()
        project.kernel("small")
        after = api.health()
        avail = vm_mem_available_bytes(env)
        rows.append({"admission": n + 1, "room_before": before.room_bytes, "room_after": after.room_bytes,
                     "room_reason": after.room_reason, "room_max": after.room_max_bytes, "vm_mem_available": avail,
                     "vm_mem_total": after.vm_mem_total_bytes})
        assert avail > 0 and after.vm_mem_total_bytes >= avail, rows[-1]
        assert after.room_bytes <= after.room_max_bytes, rows[-1]
        project.cleanup()                                             # the second admission is another kernel of the same project
        project.kernel_ids.clear()
    record(record_property, "room_bytes_with_vm_mem_available", json.dumps(rows))


def test_vm_disk_free_bytes_agrees_with_df_of_dockers_data_filesystem(env: StackEnv, api: Api, project: Project) -> None:
    """A6: sandboxd's ``statvfs`` of the projects volume against ``df`` of Docker's data root in the VM (a bind of
    /var/lib/docker into a throwaway container; unverified on Docker Desktop). The disk moves, so the tolerance is 1 GiB or 2 %."""
    health = api.health()
    assert health.vm_disk_free_bytes is not None, "health has no vm_disk_free_bytes"
    root = docker("info", "--format", "{{.DockerRootDir}}").strip()
    assert root.startswith("/"), f"docker info gave no DockerRootDir: {root!r}"
    full_id = inspect_container(project.kernel("small").kernel_id)["Id"]
    # control: a live kernel's container directory must be under the bind, or df measured some other filesystem
    out = docker("run", "--rm", "--network", "none", "--user", "0", "-v", f"{root}:/d:ro", "--entrypoint", "sh", env.image_id, "-c",
                 f"test -d /d/containers/{full_id} || {{ echo MISSING >&2; exit 3; }}; df -P -B1 /d")
    fields = out.strip().splitlines()[-1].split()
    df_free = int(fields[3])
    assert df_free > 0, f"df shows no free space (control): {out!r}"
    after = api.health().vm_disk_free_bytes
    assert after is not None
    tolerance = max(2**30, 0.02 * df_free)
    assert min(abs(health.vm_disk_free_bytes - df_free), abs(after - df_free)) <= tolerance, (
        f"vm_disk_free_bytes {health.vm_disk_free_bytes}/{after} differs from df's {df_free} by more than {tolerance:.0f}")


TASK = "dsa-host-snapshot"
STALE_AFTER_S = 180
READ_PERIOD_S = 5


def schtasks(*args: str) -> str:
    """``schtasks`` on the Windows host; a nonzero exit (e.g. access denied: the task needs an elevated prompt) is a failure."""
    done = subprocess.run(["schtasks", *args], capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, f"schtasks {' '.join(args)} failed ({done.returncode}): {done.stdout.strip()} {done.stderr.strip()}"
    return done.stdout


def wait_host_state(api: Api, want: str, timeout_s: float):
    """The first ``/v1/health`` that shows ``want`` (the age is computed live per request, so it is then just past the limit)."""
    deadline = time.monotonic() + timeout_s
    health = api.health()
    while health.host_state != want:
        assert time.monotonic() < deadline, f"host_state is {health.host_state!r} (host_age_s {health.host_age_s}) after {timeout_s:.0f} s, wanted {want!r}"
        time.sleep(2)
        health = api.health()
    return health


def db_rows(sql: str, params: tuple = ()) -> list[tuple]:
    """A read-only query with the host's ``DSA_DB_ADMIN_URL`` (loaded as ``dsa db migrate`` loads it: ``ds_agents.config`` reads the
    repository's .env, then ``conninfo_from_env``). Nothing of the URL is printed: a failure names ``describe()`` (user@host/db), and
    an invalid URL is refused before any connect (psycopg's parse error would echo the bad token, i.e. part of the password)."""
    try:
        conninfo = conninfo_from_env("DSA_DB_ADMIN_URL")
    except DbConfigError as error:
        raise StackNotConfigured(f"DSA_DB_ADMIN_URL is not usable for the owner-notice check: {error}") from None
    if describe(conninfo) == INVALID_CONNINFO:
        raise StackNotConfigured("DSA_DB_ADMIN_URL is not a valid connection URL (percent-encode the password)")
    try:
        with psycopg.connect(conninfo) as conn:
            conn.read_only = True
            return conn.execute(sql, params).fetchall()
    except psycopg.Error as error:
        raise StackNotConfigured(f"cannot use {describe(conninfo)} for the owner-notice check ({type(error).__name__})") from None


def check_stacks_database(env: StackEnv) -> None:
    """``DSA_DB_ADMIN_URL`` must name the CHECK stack's Postgres: its ``system_identifier`` equals the one read by ``docker exec``
    in the check stack's postgres container. (All stacks share ``runtime/host``, so the owner's orchestrator writes the same notices
    in the owner's database; a cell that read that one would pass whatever the check stack's orchestrator did.)"""
    over_url = str(db_rows("SELECT system_identifier FROM pg_control_system()")[0][0])
    container = stack_containers(env.stack)["postgres"]["Id"]
    inside = docker("exec", container, "psql", "-U", "dsa_admin", "-d", "dsa", "-tAc", "SELECT system_identifier FROM pg_control_system()").strip()
    if over_url != inside:
        raise StackNotConfigured(f"DSA_DB_ADMIN_URL ({describe(conninfo_from_env('DSA_DB_ADMIN_URL'))}) is not the {env.stack!r} stack's "
                                 "Postgres: point it at the check stack's published Postgres port")


def wait_orchestrator_fresh(within_s: float) -> None:
    """The orchestrator's latest heartbeat shows its host_snapshot probe ``fresh``: it has seen sandboxd's recovery (a restart,
    as the cell before this one makes, shows unknown, then stale, then fresh), so a late recovery notice cannot land after the
    stale cell's ``db_now``."""
    deadline = time.monotonic() + within_s
    while True:
        rows = db_rows("SELECT detail FROM core.heartbeats WHERE service = 'orchestrator' ORDER BY beat_at DESC, instance LIMIT 1")
        probe = HeartbeatDetail.model_validate(rows[0][0]).probes.get("host_snapshot") if rows else None
        if host_state_of(probe) == "fresh":
            return
        assert time.monotonic() < deadline, (f"the orchestrator's latest heartbeat shows host state {host_state_of(probe)!r} "
                                             f"{within_s:.0f} s after sandboxd showed fresh: is the check stack's orchestrator running?")
        time.sleep(3)


def wait_notices(state: str, since, within_s: float) -> list[tuple]:
    """The queued ``tg.send`` rows of the orchestrator's host notice for ``state`` created after ``since`` (a DB timestamp): exactly one."""
    deadline = time.monotonic() + within_s
    while True:
        rows = db_rows("SELECT dedupe_key, kind FROM core.outbox WHERE dedupe_key LIKE %s AND created_at > %s",
                       (f"host_snapshot:{state}:%", since))
        if rows or time.monotonic() > deadline:
            break
        time.sleep(3)
    assert len(rows) == 1 and rows[0][1] == "tg.send", (
        f"expected exactly one tg.send owner notice for host state {state!r} within {within_s:.0f} s, found {rows}: is the check "
        "stack's orchestrator running with DSA_SANDBOXD_URL, its token and DSA_TELEGRAM_ALLOWED_USER_ID set, and is "
        "DSA_DB_ADMIN_URL this stack's database?")
    return rows


def test_the_snapshot_goes_stale_180_s_after_the_task_stops_and_a_create_then_queues_with_host_unknown(env: StackEnv, api: Api, project: Project) -> None:
    """ADR-0008 Live checks. Before the task is stopped a create must answer 200 (ready): that is the positive control, since a
    stack whose HostGate refuses for another reason (a kernel version mismatch) queues ``host_unknown`` whatever the snapshot's
    age. After it: stale comes at 180 s (not later: the first stale health has ``host_age_s`` <= 180 + 2 + 1), a create then
    queues ``host_unknown`` (202), and the orchestrator enqueues one owner notice for stale and one for fresh again (Amendment A1,
    read from ``core.outbox``)."""
    wait_host_state(api, "fresh", FRESH_WITHIN_S)
    schtasks("/Query", "/TN", TASK)                                   # the task exists (control)
    control = api.create_raw(project.id)
    control_body = control.json()
    if control_body.get("kernel_id"):
        project.kernel_ids.add(control_body["kernel_id"])
    assert control.status_code == 200, (f"the positive control failed: a create while the snapshot is fresh answered "
                                        f"{control.status_code} (queue_reason {control_body.get('queue_reason')!r})")
    project.wipe()                                                    # deletes the control kernel and waits until it is gone
    check_stacks_database(env)
    wait_orchestrator_fresh(90)
    db_now = db_rows("SELECT now()")[0][0]                            # the database's clock, for the notices' created_at
    stopped = False
    try:
        schtasks("/Change", "/TN", TASK, "/DISABLE")
        stopped = True
        subprocess.run(["schtasks", "/End", "/TN", TASK], capture_output=True, text=True, timeout=60, check=False)   # may not be running
        stale = wait_host_state(api, "stale", STALE_AFTER_S + 3 * READ_PERIOD_S + 60)
        assert stale.host_age_s is not None and STALE_AFTER_S <= stale.host_age_s <= STALE_AFTER_S + 2 + 1, \
            f"the first stale health shows host_age_s {stale.host_age_s}: stale must come at {STALE_AFTER_S} s, not before or later"
        r = api.create_raw(project.id)
        body = r.json()
        if body.get("kernel_id"):
            project.kernel_ids.add(body["kernel_id"])                 # deleted by the fixture even if the next assert fails
        assert r.status_code == 202, f"a create with a stale snapshot answered {r.status_code}: {r.text[:300]}"
        assert body.get("queue_reason") == "host_unknown", body
        project.wipe()
        wait_notices("stale", db_now, 90)
    finally:
        if stopped:
            schtasks("/Change", "/TN", TASK, "/ENABLE")
    wait_host_state(api, "fresh", 2 * 60 + 60)                        # the task runs again: fresh
    wait_notices("fresh", db_now, 90)


def test_with_the_owner_signed_out_the_snapshot_goes_stale_and_no_reading_is_taken(record_property) -> None:
    """ADR-0008 Live checks as amended 2026-11-10 (M4a Revision 15, ``/it``): the task runs only while the owner is signed in, so
    while signed out the snapshot goes stale. A post-hoc cell: the owner signs out for a window and sets ``DSA_SIGNOUT_FROM`` and
    ``DSA_SIGNOUT_TO`` (UTC, ISO 8601, at least 5 min apart), and ``DSA_TASK_NEEDED_ELEVATION`` (``yes`` or ``no``). The cell
    requires a control reading shortly before or at the start (the task works while signed in: a dead task would pass otherwise)
    and no log line (``runtime/host/log/<UTC date>.jsonl``) inside [from + 70 s, to]; the last reading is then older than 180 s at
    the window's end, so the snapshot was stale. A missing variable fails loudly. Not observable post hoc, so not checked (reported
    blocker naming this row): that a create queued ``host_unknown`` inside the window, and that a kernel started before it kept running."""
    missing = [k for k in ("DSA_SIGNOUT_FROM", "DSA_SIGNOUT_TO", "DSA_TASK_NEEDED_ELEVATION") if not os.environ.get(k)]
    if missing:
        raise StackNotConfigured(f"{missing} not set: the owner signs out for a window and supplies it (A8 signed-out row)")
    start = datetime.datetime.fromisoformat(os.environ["DSA_SIGNOUT_FROM"].replace("Z", "+00:00"))
    end = datetime.datetime.fromisoformat(os.environ["DSA_SIGNOUT_TO"].replace("Z", "+00:00"))
    assert start.tzinfo and end.tzinfo and (end - start).total_seconds() >= 300, "the sign-out window must be tz-aware and >= 5 min"
    elevated = os.environ["DSA_TASK_NEEDED_ELEVATION"].strip().lower()
    assert elevated in ("yes", "no"), elevated
    taken: list[datetime.datetime] = []
    first, last = start.astimezone(datetime.UTC).date() - datetime.timedelta(days=1), end.astimezone(datetime.UTC).date()
    for day in (first + datetime.timedelta(days=n) for n in range((last - first).days + 1)):   # the writer names files by UTC date
        log = paths().host / "log" / f"{day.isoformat()}.jsonl"
        if log.exists():
            for line in log.read_text(encoding="utf-8").splitlines():
                taken.append(datetime.datetime.fromisoformat(str(json.loads(line)["taken_at"]).replace("Z", "+00:00")))
    control = [t for t in taken if start - datetime.timedelta(seconds=300) <= t <= start + datetime.timedelta(seconds=70)]
    assert control, f"no reading in the 5 min before {start}: the task was not running while signed in, so the cell proves nothing"
    inside = [t for t in taken if start + datetime.timedelta(seconds=70) < t <= end]
    assert not inside, f"{len(inside)} readings inside {start + datetime.timedelta(seconds=70)}..{end}, the first at {min(inside)}: the task ran while signed out"
    record(record_property, "task_creation_needed_an_elevated_prompt", elevated)


def test_the_latency_of_a_kernels_stats_calls_is_recorded(project: Project, record_property) -> None:
    """ADR-0008: "the latency of the two stats calls is recorded". sandboxd exposes no such figure (reported blocker). The cell
    records the round trip of a trivial execute (which makes the two stats calls) beside the cell's own ``duration_ms``, so the
    difference is an upper bound of the calls' cost, and requires that the measurements those calls feed are present."""
    sess = project.sess(project.kernel("small"))
    sess.ok("import json; print(json.dumps(0))")
    rows = []
    for _ in range(5):
        t0 = time.monotonic()
        resp = sess.exec("import json; print(json.dumps(1))")
        rt_ms = (time.monotonic() - t0) * 1000
        assert resp.status == "ok" and resp.cpu_s is not None and resp.mem_peak is not None, \
            "the stats calls did not yield the measurements: " + str(resp.status)
        rows.append({"round_trip_ms": round(rt_ms, 1), "duration_ms": resp.duration_ms,
                     "overhead_ms": round(rt_ms - (resp.duration_ms or 0), 1)})
    assert all(r["overhead_ms"] < 5000 for r in rows), rows
    record(record_property, "execute_overhead_ms_upper_bound_of_the_two_stats_calls", json.dumps(rows))
