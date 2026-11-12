"""`PgLedger.step_remaining` on a real PostgreSQL (docs/contracts/M4b.md section 5.4, Revision 11; ADR-0008 row 35).

`step_remaining(conn, run_id, step_id, attempt, caps)` is `caps` minus what every attempt of the step committed and still
holds reserved, per kind, never below 0 (as `reserve`'s step caps do; `attempt` is kept for the signature).
Each test runs on its own database cloned from the migrated template (M1 section 3.3).
"""
from decimal import Decimal

import pytest

from ds_agents.budget.pg_ledger import UnknownLedgerKind
from tests.budget.support import call_key, put_row

D = Decimal
STEP = "viz.chart.plot"
OTHER = "viz.chart.report"


async def attempt(conn, run: str, step: str, n: int) -> None:
    """The step attempt `n` of `step` (revision 1), approved plan revision included; committed by the caller."""
    await conn.execute("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                       "VALUES (%s, 1, %s, '{}', 'initial', 'approved') ON CONFLICT DO NOTHING", (run, "a" * 64))
    await conn.execute("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, "
                       "resource) VALUES (%s, 1, %s, %s, %s, 'succeeded', 'x', 'batch')", (run, step, n, "c" * 64))


async def journal(conn, run: str, step: str, n: int, seq: int, label: str) -> str:
    key = call_key(label)
    await conn.execute(
        "INSERT INTO core.journal (call_key, run_id, revision, step_id, attempt, call_seq, kind, name, side_effect, "
        "request_sha256, status, epoch) VALUES (%s, %s, 1, %s, %s, %s, 'sandbox', 'sandbox.exec', 'L1', %s, 'issued', 1)",
        (key, run, step, n, seq, "d" * 64))
    return key


async def test_step_remaining_is_the_caps_less_every_attempts_commits_and_open_reservations(pg_conn, ledger, run):
    for step, n in ((STEP, 1), (STEP, 2), (OTHER, 1)):
        await attempt(pg_conn, run, step, n)
    committed = await journal(pg_conn, run, STEP, 1, 1, "committed")
    reserved = await journal(pg_conn, run, STEP, 1, 2, "reserved")
    released = await journal(pg_conn, run, STEP, 1, 3, "released")
    earlier = await journal(pg_conn, run, STEP, 2, 1, "other attempt")
    sibling = await journal(pg_conn, run, OTHER, 1, 1, "other step")
    await put_row(pg_conn, run, "sandbox_seconds", "reserve", 100, key=committed, step=STEP)
    await put_row(pg_conn, run, "sandbox_seconds", "commit", 40, key=committed, step=STEP)
    await put_row(pg_conn, run, "sandbox_seconds", "release", 60, key=committed, step=STEP)
    await put_row(pg_conn, run, "sandbox_seconds", "reserve", 25, key=reserved, step=STEP)          # open: counts in full
    await put_row(pg_conn, run, "sandbox_seconds", "reserve", 30, key=released, step=STEP)
    await put_row(pg_conn, run, "sandbox_seconds", "release", 30, key=released, step=STEP)         # closed with nothing used
    await put_row(pg_conn, run, "sandbox_seconds", "commit", 50, key=earlier, step=STEP)           # attempt 2: counts too
    await put_row(pg_conn, run, "sandbox_seconds", "commit", 70, key=sibling, step=OTHER)          # another step
    await put_row(pg_conn, run, "tool_calls", "commit", 3, key=committed, step=STEP)
    await pg_conn.commit()
    caps = {"sandbox_seconds": D(200), "tool_calls": D(10), "llm_usd": D("0.5")}
    left = await ledger.step_remaining(pg_conn, run, STEP, 1, caps)
    assert left == {"sandbox_seconds": D(85), "tool_calls": D(7), "llm_usd": D("0.5")}
    assert await ledger.step_remaining(pg_conn, run, STEP, 2, caps) == left                  # attempt 2 sees attempt 1's spend
    tight = await ledger.step_remaining(pg_conn, run, STEP, 2, {"sandbox_seconds": D(60)})
    assert tight["sandbox_seconds"] == D(0)                                                  # 115 used of 60: never below 0
    assert (await ledger.step_remaining(pg_conn, run, OTHER, 1, caps))["sandbox_seconds"] == D(130)


async def test_an_attempt_with_no_calls_has_its_whole_caps_and_a_cap_of_zero_stays_zero(pg_conn, ledger, run):
    await attempt(pg_conn, run, STEP, 1)
    await pg_conn.commit()
    assert await ledger.step_remaining(pg_conn, run, STEP, 1, {"sandbox_seconds": D(60), "tool_calls": D(0)}) == {
        "sandbox_seconds": D(60), "tool_calls": D(0)}
    assert await ledger.step_remaining(pg_conn, run, STEP, 1, {}) == {}


async def test_a_kind_the_registry_does_not_know_is_refused(pg_conn, ledger, run):
    with pytest.raises(UnknownLedgerKind):
        await ledger.step_remaining(pg_conn, run, STEP, 1, {"bogus": D(1)})
