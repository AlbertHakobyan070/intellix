"""PgLedger on a real PostgreSQL (docs/contracts/M1.md §7.2, §7.3, §8.3): caps and their scopes, the reserve -> commit -> release
arithmetic of an issue, release, `take`, the 80% warning, the events, and the lock every writer holds.

Each test runs on its own database cloned from the migrated template (the §3.3 fixtures). The `run` fixture is a T2 run, so its
defaults are llm_usd 3, llm_calls 300 and tool_calls 300; the account caps are 10 a day and 100 a month until a test changes them.
"""
import asyncio
from decimal import Decimal

import pytest
from psycopg import IsolationLevel, errors

from ds_agents import budget
from ds_agents.budget import pg_ledger
from ds_agents.budget.kinds import load_ledger_kinds
from ds_agents.budget.pg_ledger import BudgetConfigError, CapExceeded, UnknownLedgerKind
from ds_agents.db.pool import connect
from ds_agents.engines.ledger import BudgetExceeded
from tests.budget.support import (
    DAY_START,
    MONTH_START,
    call_key,
    event_rows,
    ledger_rows,
    open_reservations,
    put_row,
    run_id,
    seed_run,
    set_account_caps,
)

D = Decimal
STEP = "eda.profile"


async def rsv(ledger, conn, run, label, estimate, *, step=STEP, issue=1, step_caps=None) -> str:
    key = call_key(label)
    await ledger.reserve(conn, run_id=run, step_id=step, call_key=key, issue=issue, estimate=estimate, step_caps=step_caps or {})
    return key


async def cmt(ledger, conn, run, key, actual, *, step=STEP, issue=1, **record) -> None:
    await ledger.commit(conn, run_id=run, step_id=step, call_key=key, issue=issue, actual=actual, **record)


async def warnings(conn, run) -> list[dict]:
    return [e.data for e in await event_rows(conn, run, "budget.warning_80")]


def test_the_package_exports_what_the_contract_names():
    assert budget.PgLedger is pg_ledger.PgLedger
    assert budget.CapExceeded is pg_ledger.CapExceeded and budget.UnknownLedgerKind is pg_ledger.UnknownLedgerKind
    assert budget.load_ledger_kinds is load_ledger_kinds


# --- reserve ------------------------------------------------------------------------------------------------------------------


async def test_reserve_writes_a_row_and_a_debug_event_per_positive_kind(pg_conn, ledger, run):
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.5, "llm_calls": 1, "tool_calls": 0})
    rows = await ledger_rows(pg_conn)
    assert [(r.run_id, r.step_id, r.call_key, r.issue, r.kind, r.phase, r.qty) for r in rows] == [
        (run, STEP, key, 1, "llm_usd", "reserve", D("0.5")), (run, STEP, key, 1, "llm_calls", "reserve", D(1))]
    events = await event_rows(pg_conn, run)
    assert [(e.seq, e.kind, e.level, e.actor, e.step_id) for e in events] == [
        (1, "budget.reserved", "debug", "system", STEP), (2, "budget.reserved", "debug", "system", STEP)]
    assert events[0].data == {"call_key": key, "issue": 1, "kind": "llm_usd", "qty": "0.50000000", "used": "0.50000000",
                              "cap": "3.00000000"}
    assert events[1].data == {"call_key": key, "issue": 1, "kind": "llm_calls", "qty": "1.00000000", "used": "1.00000000",
                              "cap": "300.00000000"}


async def test_the_reserved_event_reports_the_runs_used_after_the_reservation(pg_conn, ledger, run):
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 1})
    await rsv(ledger, pg_conn, run, "b", {"llm_usd": 0.5})
    second = (await event_rows(pg_conn, run, "budget.reserved"))[1]
    assert (second.data["qty"], second.data["used"], second.data["cap"]) == ("0.50000000", "1.50000000", "3.00000000")


async def test_quantities_are_stored_to_eight_places(pg_conn, ledger, run):
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.123456789})
    assert [r.qty for r in await ledger_rows(pg_conn)] == [D("0.12345679")]


async def test_an_empty_or_all_zero_estimate_writes_nothing(pg_conn, ledger, run):
    await rsv(ledger, pg_conn, run, "a", {})
    await rsv(ledger, pg_conn, run, "b", {"llm_usd": 0, "llm_calls": 0})
    assert await ledger_rows(pg_conn) == [] and await event_rows(pg_conn, run) == []


async def test_what_reserve_writes_is_in_the_callers_transaction(pg_conn, ledger, run):
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.5})
    await pg_conn.rollback()
    assert await ledger_rows(pg_conn) == [] and await event_rows(pg_conn, run) == []
    cur = await pg_conn.execute("SELECT last_seq FROM core.runs WHERE id = %s", (run,))
    assert (await cur.fetchone())[0] == 0


async def test_reserving_one_issue_twice_is_rejected_by_the_database(pg_conn, ledger, run):
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.5})
    with pytest.raises(errors.UniqueViolation):
        await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.5})


async def test_a_step_cap_refuses_and_names_its_scope(pg_conn, ledger, run):
    caps = {"llm_usd": 1.0}
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.6}, step_caps=caps)
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "b", {"llm_usd": 0.5}, step_caps=caps)
    assert isinstance(err.value, BudgetExceeded)
    assert (err.value.scope, err.value.kind, err.value.cap, err.value.spent, err.value.n) == ("step", "llm_usd", 1.0, 0.6, 0.5)
    await rsv(ledger, pg_conn, run, "c", {"llm_usd": 0.5}, step="model.fit", step_caps=caps)    # another step has its own room
    await rsv(ledger, pg_conn, run, "d", {"llm_usd": 0.4}, step_caps=caps)                      # exactly at the cap
    await rsv(ledger, pg_conn, run, "e", {"llm_usd": 0.2})                                      # no step cap given: none applies


async def test_the_run_cap_refuses_with_the_run_scope(pg_conn, ledger, run):
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 2.9})
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "b", {"llm_usd": 0.2}, step="model.fit")
    assert (err.value.scope, err.value.cap, err.value.spent, err.value.n) == ("run", 3.0, 2.9, 0.2)


async def test_a_refusal_writes_nothing_even_for_the_kinds_that_fit(pg_conn, ledger, run):
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "a", {"llm_usd": 1, "llm_calls": 301})
    assert err.value.kind == "llm_calls"
    await pg_conn.commit()
    assert await ledger_rows(pg_conn) == [] and await event_rows(pg_conn, run) == []


async def test_a_kind_missing_from_the_run_budget_uses_the_tier_default_never_uncapped(pg_conn, ledger):
    run = await seed_run(pg_conn, 5, tier="T1", budget={"llm_calls": 2})
    caps = await ledger.caps(pg_conn, run)
    assert set(caps) == set(load_ledger_kinds())
    assert (caps["llm_calls"], caps["tool_calls"], caps["web_searches"], caps["llm_usd"]) == (D(2), D(30), D(5), D("0.25"))
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "a", {"llm_calls": 3})
    assert (err.value.scope, err.value.cap) == ("run", 2.0)
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "b", {"tool_calls": 31})
    assert err.value.cap == 30.0


async def test_a_zero_tier_default_is_a_cap_of_zero(pg_conn, ledger):
    run = await seed_run(pg_conn, 6, tier="T0")
    assert (await ledger.caps(pg_conn, run))["web_searches"] == 0
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "a", {"web_searches": 1})
    assert (err.value.scope, err.value.cap) == ("run", 0.0)


async def test_a_run_budget_cap_replaces_the_tier_default_even_upward(pg_conn, ledger):
    run = await seed_run(pg_conn, 7, tier="T0", budget={"web_searches": 2, "llm_usd": 0.5})
    await rsv(ledger, pg_conn, run, "a", {"web_searches": 2, "llm_usd": 0.5})
    with pytest.raises(CapExceeded):
        await rsv(ledger, pg_conn, run, "b", {"web_searches": 1})


async def test_a_run_budget_key_that_is_not_a_ledger_kind_is_an_error(pg_conn, ledger):
    run = await seed_run(pg_conn, 8, budget={"tokens": 1000})
    with pytest.raises(UnknownLedgerKind, match="tokens"):
        await ledger.caps(pg_conn, run)


async def test_an_unknown_run_is_an_error(pg_conn, ledger):
    ghost = run_id(99)
    for call in (ledger.caps(pg_conn, ghost), ledger.remaining(pg_conn, ghost),
                 rsv(ledger, pg_conn, ghost, "a", {"llm_calls": 1}),
                 cmt(ledger, pg_conn, ghost, call_key("a"), {"llm_calls": 1})):
        with pytest.raises(BudgetConfigError, match=ghost):
            await call


# --- the account caps: UTC day and month ---------------------------------------------------------------------------------------


async def test_the_daily_cap_counts_every_runs_llm_usd(pg_conn, ledger, run):
    other = await seed_run(pg_conn, 2)
    await set_account_caps(pg_conn, daily=1)
    await rsv(ledger, pg_conn, other, "theirs", {"llm_usd": 0.9})
    await pg_conn.commit()
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 0.2})
    assert (err.value.scope, err.value.kind, err.value.cap, err.value.spent) == ("day", "llm_usd", 1.0, 0.9)
    await pg_conn.rollback()
    await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 0.1})                  # exactly at the cap


async def test_an_argus_usd_reservation_over_the_days_remaining_budget_is_refused(pg_conn, ledger, run):
    """M6-D35: the account caps sum every kind of unit usd, so ARGUS's dollars count against budget.daily_usd."""
    other = await seed_run(pg_conn, 2)
    await set_account_caps(pg_conn, daily=1)
    await rsv(ledger, pg_conn, other, "theirs", {"llm_usd": 0.9})
    await pg_conn.commit()
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "argus", {"argus_usd": 0.2})            # under the run's own T2 cap of 1.0
    assert (err.value.scope, err.value.kind, err.value.cap, err.value.spent) == ("day", "argus_usd", 1.0, 0.9)
    await pg_conn.rollback()
    await rsv(ledger, pg_conn, run, "argus", {"argus_usd": 0.1})                # exactly at the cap


async def test_llm_usd_and_argus_usd_count_against_each_other_in_the_day_and_month(pg_conn, ledger, run):
    other = await seed_run(pg_conn, 2)
    await set_account_caps(pg_conn, daily=100, monthly=1)
    await rsv(ledger, pg_conn, other, "theirs", {"argus_usd": 0.9})
    await pg_conn.commit()
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 0.2})
    assert (err.value.scope, err.value.kind, err.value.cap, err.value.spent) == ("month", "llm_usd", 1.0, 0.9)
    await pg_conn.rollback()
    key = await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 0.05, "argus_usd": 0.05})   # one reservation, two usd kinds
    await cmt(ledger, pg_conn, run, key, {"llm_usd": 0.05, "argus_usd": 0.05})
    await pg_conn.commit()
    with pytest.raises(CapExceeded):
        await rsv(ledger, pg_conn, run, "more", {"argus_usd": 0.1})             # 0.9 + 0.1 committed + 0.1 asked > 1


async def test_one_reservation_of_two_usd_kinds_is_checked_as_their_sum_against_the_account_caps(pg_conn, ledger, run):
    await set_account_caps(pg_conn, daily=1)
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "both", {"llm_usd": 0.6, "argus_usd": 0.6})
    assert err.value.scope == "day"
    await pg_conn.rollback()
    await rsv(ledger, pg_conn, run, "both", {"llm_usd": 0.5, "argus_usd": 0.5})  # exactly at the cap


async def test_a_committed_argus_usd_counts_in_the_account_caps(pg_conn, ledger, run):
    other = await seed_run(pg_conn, 2)
    await set_account_caps(pg_conn, daily=1)
    key = await rsv(ledger, pg_conn, other, "theirs", {"argus_usd": 0.9})
    await cmt(ledger, pg_conn, other, key, {"argus_usd": 0.9})
    await pg_conn.commit()
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 0.2})
    assert (err.value.scope, err.value.spent) == ("day", 0.9)


async def test_a_count_kind_is_not_counted_in_the_account_caps(pg_conn, ledger, run):
    other = await seed_run(pg_conn, 2)
    await set_account_caps(pg_conn, daily=1, monthly=1)
    await rsv(ledger, pg_conn, other, "theirs", {"web_fetches": 5, "argus_runs": 1})
    await pg_conn.commit()
    await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 1.0})                   # nothing of the other run's counts is dollars


async def test_the_monthly_cap_refuses_with_the_month_scope(pg_conn, ledger, run):
    other = await seed_run(pg_conn, 2)
    await set_account_caps(pg_conn, daily=100, monthly=1)
    await rsv(ledger, pg_conn, other, "theirs", {"llm_usd": 0.9})
    await pg_conn.commit()
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 0.2})
    assert (err.value.scope, err.value.cap, err.value.spent) == ("month", 1.0, 0.9)


@pytest.mark.parametrize("ts, counted", [
    (f"{DAY_START} - interval '1 second'", False), (DAY_START, True), ("now()", True)],
    ids=["a second before", "the first instant", "now"])
async def test_the_day_is_a_utc_day(pg_conn, ledger, run, ts, counted):
    other = await seed_run(pg_conn, 2)
    await set_account_caps(pg_conn, daily=1, monthly=1000)
    await put_row(pg_conn, other, "llm_usd", "commit", D("0.9"), key=call_key("old"), ts=ts)
    await pg_conn.commit()
    if counted:
        with pytest.raises(CapExceeded) as err:
            await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 0.2})
        assert err.value.scope == "day"
    else:
        await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 0.2})


@pytest.mark.parametrize("ts, counted", [
    (f"{MONTH_START} - interval '1 second'", False), (MONTH_START, True)], ids=["a second before", "the first instant"])
async def test_the_month_is_a_utc_month(pg_conn, ledger, run, ts, counted):
    other = await seed_run(pg_conn, 2)
    await set_account_caps(pg_conn, daily=1000, monthly=1)
    await put_row(pg_conn, other, "llm_usd", "commit", D("0.9"), key=call_key("old"), ts=ts)
    await pg_conn.commit()
    if counted:
        with pytest.raises(CapExceeded) as err:
            await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 0.2})
        assert err.value.scope == "month"
    else:
        await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 0.2})


async def test_an_old_open_reservation_counts_in_no_current_window(pg_conn, ledger, run):
    other = await seed_run(pg_conn, 2)
    await set_account_caps(pg_conn, daily=1, monthly=1)
    await put_row(pg_conn, other, "llm_usd", "reserve", D("0.9"), key=call_key("old"), ts=f"{MONTH_START} - interval '1 second'")
    await pg_conn.commit()
    await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 0.2})


async def test_the_account_totals_are_commits_plus_open_reservations_only(pg_conn, ledger, run):
    other = await seed_run(pg_conn, 2)
    await set_account_caps(pg_conn, daily=1)
    key = await rsv(ledger, pg_conn, other, "theirs", {"llm_usd": 0.9})
    await cmt(ledger, pg_conn, other, key, {"llm_usd": 0.2})                  # the reservation closes: 0.2 is used, not 1.1
    await pg_conn.commit()
    await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 0.8})                 # 0.2 + 0.8 = 1.0, exactly the cap


async def test_only_llm_usd_has_account_caps(pg_conn, ledger, run):
    await set_account_caps(pg_conn, daily=0, monthly=0)
    await rsv(ledger, pg_conn, run, "calls", {"llm_calls": 5, "tool_calls": 5})
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "usd", {"llm_usd": 0.01})
    assert err.value.scope == "day"


async def test_a_missing_account_cap_setting_is_an_error_not_unlimited(pg_conn, ledger, run):
    await pg_conn.execute("DELETE FROM core.settings WHERE key = 'budget.daily_usd'")
    await pg_conn.commit()
    with pytest.raises(BudgetConfigError, match=r"budget\.daily_usd"):
        await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.1})
    await pg_conn.rollback()
    await rsv(ledger, pg_conn, run, "b", {"llm_calls": 1})                    # kinds without an account cap do not need it


# --- commit -------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("reserved, actual, released", [("1", "0.4", "0.6"), ("1", "1", "0"), ("1", "1.5", "0"), ("1", "0", "1")])
async def test_commit_settles_a_reservation_exactly_once(pg_conn, ledger, run, reserved, actual, released):
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": D(reserved)})
    assert (await ledger.used(pg_conn, run))["llm_usd"] == D(reserved)
    await cmt(ledger, pg_conn, run, key, {"llm_usd": D(actual)})
    assert [(r.phase, r.qty) for r in await ledger_rows(pg_conn, key)] == [
        ("reserve", D(reserved)), ("commit", D(actual)), ("release", D(released))]
    assert await open_reservations(pg_conn) == []
    assert (await ledger.used(pg_conn, run))["llm_usd"] == D(actual)


async def test_a_commit_never_refuses_but_the_next_reservation_does(pg_conn, ledger, run):
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 2.5})
    await cmt(ledger, pg_conn, run, key, {"llm_usd": 5})                       # over the T2 cap of 3: the money is spent
    assert (await ledger.remaining(pg_conn, run))["llm_usd"] == 0
    with pytest.raises(CapExceeded) as err:
        await rsv(ledger, pg_conn, run, "b", {"llm_usd": 0.01})
    assert (err.value.scope, err.value.spent) == ("run", 5.0)


async def test_commit_stores_the_call_record_fields_on_its_rows_only(pg_conn, ledger, run):
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 1, "llm_calls": 1})
    await cmt(ledger, pg_conn, run, key, {"llm_usd": 0.4, "llm_calls": 1}, provider="anthropic", model="opus-5.5",
              role="plan.draft", usage={"prompt": 10, "completion": 5}, price_ref="2026-10-06", estimated=True)
    rows = await ledger_rows(pg_conn, key)
    commits = [r for r in rows if r.phase == "commit"]
    assert [(r.kind, r.qty, r.estimated, r.provider, r.model, r.role, r.usage, r.price_ref) for r in commits] == [
        ("llm_usd", D("0.4"), True, "anthropic", "opus-5.5", "plan.draft", {"prompt": 10, "completion": 5}, "2026-10-06"),
        ("llm_calls", D(1), True, "anthropic", "opus-5.5", "plan.draft", {"prompt": 10, "completion": 5}, "2026-10-06")]
    others = [r for r in rows if r.phase != "commit"]
    assert all((r.estimated, r.provider, r.model, r.role, r.usage, r.price_ref) == (False, None, None, None, None, None)
               for r in others)


async def test_a_reservation_of_a_kind_missing_from_actual_is_released_in_full(pg_conn, ledger, run):
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 1, "llm_calls": 2})
    await cmt(ledger, pg_conn, run, key, {"llm_usd": 0.3})
    assert [(r.kind, r.phase, r.qty) for r in await ledger_rows(pg_conn, key)] == [
        ("llm_usd", "reserve", D(1)), ("llm_calls", "reserve", D(2)),
        ("llm_usd", "commit", D("0.3")), ("llm_usd", "release", D("0.7")), ("llm_calls", "release", D(2))]
    assert await open_reservations(pg_conn) == []
    assert (await ledger.used(pg_conn, run))["llm_calls"] == 0


async def test_a_commit_without_a_reservation_writes_only_commit_rows(pg_conn, ledger, run):
    key = call_key("a")
    await cmt(ledger, pg_conn, run, key, {"llm_usd": 0.3, "llm_calls": 1})
    assert [(r.kind, r.phase, r.qty) for r in await ledger_rows(pg_conn, key)] == [
        ("llm_usd", "commit", D("0.3")), ("llm_calls", "commit", D(1))]
    assert (await ledger.used(pg_conn, run))["llm_usd"] == D("0.3")


async def test_a_second_commit_of_one_issue_is_rejected_by_the_database(pg_conn, ledger, run):
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 1})
    await cmt(ledger, pg_conn, run, key, {"llm_usd": 1})
    with pytest.raises(errors.UniqueViolation):
        await cmt(ledger, pg_conn, run, key, {"llm_usd": 1})


# --- issues, release, release_calls -------------------------------------------------------------------------------------------


async def test_a_reissue_reserves_and_settles_under_its_own_issue(pg_conn, ledger, run):
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.5})
    assert await ledger.release(pg_conn, call_key=key, issue=1) == {"llm_usd": D("0.5")}
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.5}, issue=2)
    await cmt(ledger, pg_conn, run, key, {"llm_usd": 0.4}, issue=2)
    assert [(r.issue, r.phase, r.qty) for r in await ledger_rows(pg_conn, key)] == [
        (1, "reserve", D("0.5")), (1, "release", D("0.5")),
        (2, "reserve", D("0.5")), (2, "commit", D("0.4")), (2, "release", D("0.1"))]
    assert (await ledger.used(pg_conn, run))["llm_usd"] == D("0.4")


async def test_release_closes_only_the_named_issue_and_returns_it_per_kind(pg_conn, ledger, run):
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.5, "llm_calls": 1})
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.25}, issue=2)
    assert await ledger.release(pg_conn, call_key=key, issue=1) == {"llm_usd": D("0.5"), "llm_calls": D(1)}
    assert (await ledger.used(pg_conn, run))["llm_usd"] == D("0.25")                # issue 2 is still open
    assert await ledger.release(pg_conn, call_key=key, issue=1) == {}              # nothing left to release
    assert await ledger.release(pg_conn, call_key=call_key("never"), issue=1) == {}
    released = [(r.run_id, r.step_id, r.issue, r.kind, r.qty) for r in await ledger_rows(pg_conn, key) if r.phase == "release"]
    assert released == [(run, STEP, 1, "llm_usd", D("0.5")), (run, STEP, 1, "llm_calls", D(1))]


async def test_release_calls_closes_every_open_issue_of_each_call(pg_conn, ledger, run):
    a = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.5, "llm_calls": 1})
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.25}, issue=2)
    b = await rsv(ledger, pg_conn, run, "b", {"llm_usd": 1, "llm_calls": 2}, step="model.fit")
    c = await rsv(ledger, pg_conn, run, "c", {"llm_usd": 0.1})
    await cmt(ledger, pg_conn, run, c, {"llm_usd": 0.1})                           # settled: nothing to release
    d = await rsv(ledger, pg_conn, run, "d", {"llm_usd": 0.2})                     # not named: stays open
    released = await ledger.release_calls(pg_conn, call_keys=[a, b, c])
    assert released == {"llm_usd": D("1.75"), "llm_calls": D(3)}
    assert {(r.call_key, r.issue, r.kind) for r in await open_reservations(pg_conn)} == {(d, 1, "llm_usd")}
    assert (await ledger.used(pg_conn, run))["llm_usd"] == D("0.3")                # c's commit and d's reservation
    b_releases = [(r.run_id, r.step_id) for r in await ledger_rows(pg_conn, b) if r.phase == "release"]
    assert b_releases == [(run, "model.fit")] * 2                                   # a release carries its reservation's step


async def test_release_calls_of_nothing_releases_nothing(pg_conn, ledger, run):
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.5})
    assert await ledger.release_calls(pg_conn, call_keys=[]) == {}
    assert await ledger.release_calls(pg_conn, call_keys=[call_key("other")]) == {}
    assert (await ledger.used(pg_conn, run))["llm_usd"] == D("0.5")


async def test_a_released_reservation_frees_the_run_and_the_account(pg_conn, ledger, run):
    await set_account_caps(pg_conn, daily=1)
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.9})
    with pytest.raises(CapExceeded):
        await rsv(ledger, pg_conn, run, "b", {"llm_usd": 0.2})
    await ledger.release_calls(pg_conn, call_keys=[key])
    await rsv(ledger, pg_conn, run, "b", {"llm_usd": 0.2})


# --- caps, used, remaining ----------------------------------------------------------------------------------------------------


async def test_caps_used_and_remaining_cover_every_kind(pg_conn, ledger, run):
    kinds = set(load_ledger_kinds())
    caps = await ledger.caps(pg_conn, run)
    used = await ledger.used(pg_conn, run)
    remaining = await ledger.remaining(pg_conn, run)
    assert set(caps) == set(used) == set(remaining) == kinds
    assert all(v == 0 for v in used.values()) and remaining == caps
    assert caps["llm_usd"] == D(3) and caps["egress_bytes"] == D(500_000_000)
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.5})
    assert (await ledger.used(pg_conn, run))["llm_usd"] == D("0.5")
    assert (await ledger.remaining(pg_conn, run))["llm_usd"] == D("2.5")


async def test_used_is_committed_plus_open_reservations_and_nothing_twice(pg_conn, ledger, run):
    a = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 1.0})
    assert (await ledger.used(pg_conn, run))["llm_usd"] == D(1)
    await cmt(ledger, pg_conn, run, a, {"llm_usd": 0.2})                           # 0.2, not 1.0 + 0.2
    b = await rsv(ledger, pg_conn, run, "b", {"llm_usd": 0.5})
    assert (await ledger.used(pg_conn, run))["llm_usd"] == D("0.7")
    await ledger.release(pg_conn, call_key=b, issue=1)
    assert (await ledger.used(pg_conn, run))["llm_usd"] == D("0.2")


async def test_another_runs_usage_is_not_this_runs(pg_conn, ledger, run):
    other = await seed_run(pg_conn, 2)
    await rsv(ledger, pg_conn, other, "theirs", {"llm_usd": 2.9})
    assert (await ledger.used(pg_conn, run))["llm_usd"] == 0
    await rsv(ledger, pg_conn, run, "mine", {"llm_usd": 2.9})


# --- take ---------------------------------------------------------------------------------------------------------------------


async def test_take_counts_a_key_once(pg_conn, ledger, run):
    key = call_key("search-1")
    for _ in range(2):
        await ledger.take(pg_conn, run_id=run, step_id=STEP, key=key, kind="web_searches")
    assert [(r.issue, r.phase, r.qty) for r in await ledger_rows(pg_conn, key)] == [
        (1, "reserve", D(1)), (1, "commit", D(1)), (1, "release", D(0))]
    assert (await ledger.used(pg_conn, run))["web_searches"] == 1
    assert len(await event_rows(pg_conn, run)) == 1                                # the second take appended nothing


async def test_take_counts_n_and_distinct_keys_add_up(pg_conn, ledger, run):
    await ledger.take(pg_conn, run_id=run, step_id=STEP, key=call_key("a"), kind="egress_bytes", n=1_500_000)
    await ledger.take(pg_conn, run_id=run, step_id=None, key=call_key("b"), kind="egress_bytes", n=D("0.5"))
    assert (await ledger.used(pg_conn, run))["egress_bytes"] == D("1500000.5")


async def test_take_obeys_the_run_cap_and_a_refused_take_writes_nothing(pg_conn, ledger):
    run = await seed_run(pg_conn, 4, tier="T1")                                    # web_searches: 5
    for i in range(5):
        await ledger.take(pg_conn, run_id=run, step_id=STEP, key=call_key(f"s{i}"), kind="web_searches")
    await pg_conn.commit()
    with pytest.raises(CapExceeded) as err:
        await ledger.take(pg_conn, run_id=run, step_id=STEP, key=call_key("s5"), kind="web_searches")
    assert (err.value.scope, err.value.cap, err.value.spent) == ("run", 5.0, 5.0)
    await pg_conn.commit()
    assert await ledger_rows(pg_conn, call_key("s5")) == []
    await ledger.take(pg_conn, run_id=run, step_id=STEP, key=call_key("s0"), kind="web_searches")    # a repeat is not a new count


async def test_take_obeys_step_caps(pg_conn, ledger, run):
    caps = {"web_searches": 2}
    for i in range(2):
        await ledger.take(pg_conn, run_id=run, step_id=STEP, key=call_key(f"s{i}"), kind="web_searches", step_caps=caps)
    with pytest.raises(CapExceeded) as err:
        await ledger.take(pg_conn, run_id=run, step_id=STEP, key=call_key("s2"), kind="web_searches", step_caps=caps)
    assert err.value.scope == "step"


async def test_two_connections_taking_one_key_count_it_once(pg_dsn, pg_conn, ledger, run):
    other = await connect(pg_dsn)
    key = call_key("search-1")

    async def take(conn):
        await ledger.take(conn, run_id=run, step_id=STEP, key=key, kind="web_searches")
        await conn.commit()

    try:
        await asyncio.gather(take(pg_conn), take(other))
    finally:
        await other.close()
    assert (await ledger.used(pg_conn, run))["web_searches"] == 1
    assert len([r for r in await ledger_rows(pg_conn, key) if r.phase == "commit"]) == 1


# --- bad input is refused before any SQL ----------------------------------------------------------------------------------------


async def test_unknown_kinds_are_refused_before_any_sql(ledger):
    """The connection is None: any SQL would fail with an AttributeError instead."""
    ids = {"run_id": run_id(1), "step_id": STEP, "call_key": call_key("x"), "issue": 1}
    with pytest.raises(UnknownLedgerKind, match="nope"):
        await ledger.reserve(None, **ids, estimate={"nope": 1})
    with pytest.raises(UnknownLedgerKind, match="nope"):
        await ledger.reserve(None, **ids, estimate={"llm_usd": 1}, step_caps={"nope": 1})
    with pytest.raises(UnknownLedgerKind, match="nope"):
        await ledger.commit(None, **ids, actual={"llm_usd": 1, "nope": 1})
    with pytest.raises(UnknownLedgerKind, match="nope"):
        await ledger.take(None, run_id=run_id(1), step_id=STEP, key=call_key("x"), kind="nope")


@pytest.mark.parametrize(
    "bad", [float("nan"), float("inf"), float("-inf"), -1, -0.5, D("NaN"), D("Infinity"), D("-1"), "x"], ids=repr)
async def test_nan_infinity_and_negatives_are_refused_before_any_sql(ledger, bad):
    ids = {"run_id": run_id(1), "step_id": STEP, "call_key": call_key("x"), "issue": 1}
    for call in (ledger.reserve(None, **ids, estimate={"llm_usd": bad}),
                 ledger.reserve(None, **ids, estimate={"llm_usd": 1}, step_caps={"llm_usd": bad}),
                 ledger.commit(None, **ids, actual={"llm_usd": bad}),
                 ledger.take(None, run_id=run_id(1), step_id=STEP, key=call_key("x"), kind="web_searches", n=bad)):
        with pytest.raises(ValueError) as err:
            await call
        assert not isinstance(err.value, UnknownLedgerKind)


async def test_step_caps_without_a_step_are_refused(ledger):
    with pytest.raises(ValueError, match="step_id"):
        await ledger.reserve(None, run_id=run_id(1), step_id=None, call_key=call_key("x"), issue=1,
                             estimate={"llm_usd": 1}, step_caps={"llm_usd": 1})


# --- the 80% warning ----------------------------------------------------------------------------------------------------------


async def test_the_warning_fires_once_when_a_reservation_reaches_80_percent(pg_conn, ledger):
    run = await seed_run(pg_conn, 6, tier="T1")                                    # llm_calls: 30
    await rsv(ledger, pg_conn, run, "a", {"llm_calls": 23})
    assert await warnings(pg_conn, run) == []
    await rsv(ledger, pg_conn, run, "b", {"llm_calls": 1})                         # 24 of 30: exactly 80%
    await rsv(ledger, pg_conn, run, "c", {"llm_calls": 1})                         # already above: no second warning
    events = await event_rows(pg_conn, run, "budget.warning_80")
    assert [(e.level, e.actor, e.step_id, e.data) for e in events] == [
        ("warn", "system", STEP, {"kind": "llm_calls", "scope": "run", "used": "24.00000000", "cap": "30.00000000"})]


async def test_the_warning_is_exact_to_the_eighth_place(pg_conn, ledger, run):
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": D("2.39999999")})              # 80% of 3 is 2.4
    assert await warnings(pg_conn, run) == []
    await rsv(ledger, pg_conn, run, "b", {"llm_usd": D("0.00000001")})
    assert [w["used"] for w in await warnings(pg_conn, run)] == ["2.40000000"]


async def test_the_warning_fires_again_after_used_falls_below_80_percent(pg_conn, ledger):
    run = await seed_run(pg_conn, 6, tier="T1")
    a = await rsv(ledger, pg_conn, run, "a", {"llm_calls": 24})
    await ledger.release(pg_conn, call_key=a, issue=1)
    assert len(await warnings(pg_conn, run)) == 1                                  # a release warns of nothing
    await rsv(ledger, pg_conn, run, "b", {"llm_calls": 24})
    assert len(await warnings(pg_conn, run)) == 2


async def test_a_commit_that_moves_used_to_80_percent_warns(pg_conn, ledger, run):
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 1.0})                   # 33% of 3
    await cmt(ledger, pg_conn, run, key, {"llm_usd": 2.5})                         # 83%
    assert await warnings(pg_conn, run) == [{"kind": "llm_usd", "scope": "run", "used": "2.50000000", "cap": "3.00000000"}]


async def test_reserving_and_then_committing_the_same_amount_warns_once(pg_conn, ledger, run):
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 2.4})                   # exactly 80%: warns here
    await cmt(ledger, pg_conn, run, key, {"llm_usd": 2.4})                         # used does not move: no second warning
    assert len(await warnings(pg_conn, run)) == 1


async def test_the_step_scope_warns_on_a_reservation(pg_conn, ledger, run):
    await rsv(ledger, pg_conn, run, "a", {"llm_calls": 8}, step_caps={"llm_calls": 10})
    assert await warnings(pg_conn, run) == [{"kind": "llm_calls", "scope": "step", "used": "8.00000000", "cap": "10.00000000"}]


async def test_one_event_per_scope_crossed_at_once(pg_conn, ledger):
    run = await seed_run(pg_conn, 6, tier="T1")
    await rsv(ledger, pg_conn, run, "a", {"llm_calls": 24}, step_caps={"llm_calls": 30})
    assert [w["scope"] for w in await warnings(pg_conn, run)] == ["step", "run"]


async def test_the_day_and_month_scopes_warn_on_llm_usd(pg_conn, ledger, run):
    await set_account_caps(pg_conn, daily=1, monthly=1)
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.8})
    assert await warnings(pg_conn, run) == [
        {"kind": "llm_usd", "scope": "day", "used": "0.80000000", "cap": "1.00000000"},
        {"kind": "llm_usd", "scope": "month", "used": "0.80000000", "cap": "1.00000000"}]


def _account_pair(kind: str, used: str) -> list[dict]:
    return [{"kind": kind, "scope": scope, "used": used, "cap": "1.00000000"} for scope in ("day", "month")]


@pytest.mark.parametrize("estimate, kind", [({"llm_usd": 0.45, "argus_usd": 0.4}, "argus_usd"),
                                            ({"argus_usd": 0.4, "llm_usd": 0.45}, "llm_usd")])
async def test_two_usd_kinds_that_cross_80_percent_only_together_warn_once_per_account_scope(
        pg_conn, ledger, run, estimate, kind):
    """M6-D35 / Erratum 1: day and month warn on the summed usd, once, naming the last usd kind of the mapping."""
    await set_account_caps(pg_conn, daily=1, monthly=1)
    await rsv(ledger, pg_conn, run, "a", estimate)
    assert await warnings(pg_conn, run) == _account_pair(kind, "0.85000000")


async def test_a_commit_of_two_usd_kinds_warns_once_per_account_scope(pg_conn, ledger, run):
    """M6-D35 / Erratum 1: a commit warns once for day and once for month, not once per usd kind."""
    await set_account_caps(pg_conn, daily=1, monthly=1)
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.1, "argus_usd": 0.1})
    assert await warnings(pg_conn, run) == []
    await cmt(ledger, pg_conn, run, key, {"llm_usd": 0.5, "argus_usd": 0.4})
    assert await warnings(pg_conn, run) == _account_pair("argus_usd", "0.90000000")


async def test_a_zero_usd_amount_in_a_commit_is_not_the_named_kind(pg_conn, ledger, run):
    """M6-D35 / Erratum 1: the named kind is the last usd kind with a positive amount, so a zero argus_usd is skipped."""
    await set_account_caps(pg_conn, daily=1, monthly=1)
    key = await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.1})
    await cmt(ledger, pg_conn, run, key, {"llm_usd": 0.9, "argus_usd": 0})
    assert await warnings(pg_conn, run) == _account_pair("llm_usd", "0.90000000")


async def test_the_account_warnings_come_after_every_kinds_run_warnings(pg_conn, ledger, run):
    """M6-D35 / Erratum 1: day and month warnings are emitted after the step and run warnings of every kind."""
    await set_account_caps(pg_conn, daily=1, monthly=1)
    await rsv(ledger, pg_conn, run, "a", {"llm_usd": 0.85, "llm_calls": 240})
    assert await warnings(pg_conn, run) == [
        {"kind": "llm_calls", "scope": "run", "used": "240.00000000", "cap": "300.00000000"},
        *_account_pair("llm_usd", "0.85000000")]


async def test_a_refused_reservation_warns_of_nothing(pg_conn, ledger, run):
    with pytest.raises(CapExceeded):
        await rsv(ledger, pg_conn, run, "a", {"llm_usd": 3.5})
    await pg_conn.commit()
    assert await event_rows(pg_conn, run) == []


# --- the lock and the isolation level -----------------------------------------------------------------------------------------


async def other_holds_the_lock(conn) -> bool:
    cur = await conn.execute("SELECT NOT pg_try_advisory_xact_lock(hashtext('budget'))")
    return (await cur.fetchone())[0]


@pytest.mark.parametrize("op", ["reserve", "commit", "release", "release_calls", "take"])
async def test_every_writer_holds_the_budget_lock_until_the_transaction_ends(pg_dsn, pg_conn, ledger, run, op):
    key = call_key("a")
    ids = {"run_id": run, "step_id": STEP, "call_key": key, "issue": 1}
    calls = {
        "reserve": lambda: ledger.reserve(pg_conn, **ids, estimate={"llm_calls": 1}),
        "commit": lambda: ledger.commit(pg_conn, **ids, actual={"llm_calls": 1}),
        "release": lambda: ledger.release(pg_conn, call_key=key, issue=1),
        "release_calls": lambda: ledger.release_calls(pg_conn, call_keys=[key]),
        "take": lambda: ledger.take(pg_conn, run_id=run, step_id=STEP, key=key, kind="web_searches"),
    }
    other = await connect(pg_dsn)
    try:
        await calls[op]()
        assert await other_holds_the_lock(other) is True
        await other.rollback()
        await pg_conn.commit()
        assert await other_holds_the_lock(other) is False
    finally:
        await other.close()


async def test_an_autocommit_connection_outside_a_transaction_is_refused_inside_one_it_works(pg_dsn, ledger, run):
    """Outside a transaction block an autocommit connection drops the lock when the statement ends, so nothing would serialise."""
    conn = await connect(pg_dsn, autocommit=True)
    try:
        with pytest.raises(BudgetConfigError, match="need a transaction"):
            await rsv(ledger, conn, run, "a", {"llm_calls": 1})
        async with conn.transaction():
            await rsv(ledger, conn, run, "a", {"llm_calls": 1})
        assert (await ledger.used(conn, run))["llm_calls"] == 1
    finally:
        await conn.close()


async def test_a_transaction_that_cannot_see_the_latest_rows_is_refused(pg_conn, ledger, run):
    """Under REPEATABLE READ the snapshot predates the lock, so the caps would be checked against stale totals."""
    await pg_conn.set_isolation_level(IsolationLevel.REPEATABLE_READ)
    with pytest.raises(BudgetConfigError, match="READ COMMITTED.*repeatable read"):
        await rsv(ledger, pg_conn, run, "a", {"llm_calls": 1})
