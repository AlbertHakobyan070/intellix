"""`CallCollector` and `LedgerEventHooks` (docs/contracts/M1.md §8.5): the observer is thread-safe and never raises; the hooks
reserve at issue, release a lost issue at re-issue, and at commit or error append one `llm.call` event per record and commit
the ledger."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from ds_agents.budget import CapExceeded, PgLedger
from ds_agents.engines import registry
from ds_agents.events.calls import CallCollector, LedgerEventHooks
from ds_agents.events.models import LlmCall
from ds_agents.plan.canonical import jcs
from tests.events.support import STEP, event_rows, ledger_rows, open_reservations, record, seed_run, spec

D = Decimal
PRICED = {("p1", "m1")}


@pytest.fixture(autouse=True)
def _prices(monkeypatch):
    """Only p1/m1 has a price; every other engine is unpriced (`registry.price_for` is None)."""
    monkeypatch.setattr(registry, "price_for", lambda provider, model: object() if (provider, model) in PRICED else None)


def hooks_with(blobs, *records, estimate=None, step_caps=None, ledger=None) -> LedgerEventHooks:
    collector = CallCollector()
    for rec in records:
        collector(rec)
    return LedgerEventHooks(ledger or PgLedger(), collector, blobs, {"llm_usd": 0.05} if estimate is None else estimate,
                            step_caps or {})


async def settled(conn, hooks, s, phase: str = "commit", issue: int = 1) -> None:
    """Issue and settle one call in one transaction, then commit it."""
    await hooks.on_issue(conn, s, issue)
    if phase == "commit":
        await hooks.on_commit(conn, s, issue, {"text": "ok"})
    else:
        await hooks.on_error(conn, s, issue, RuntimeError("boom"))
    await conn.commit()


def commits(rows) -> dict:
    return {r.kind: r for r in rows if r.phase == "commit"}


# --- the collector --------------------------------------------------------------------------------------------------------------


def test_drain_returns_the_records_in_order_and_empties_the_collector():
    collector, first, second = CallCollector(), record(), record(attempt=2)
    collector(first)
    collector(second)
    assert collector.drain() == [first, second]
    assert collector.drain() == []


def test_the_observer_only_appends():
    collector = CallCollector()
    assert collector(record()) is None and len(collector.drain()) == 1


@pytest.mark.parametrize("odd", [None, 5, "text", object(), {"a": 1}, record(), b"bytes"])
def test_the_observer_cannot_raise_whatever_it_is_given(odd):
    collector = CallCollector()
    collector(odd)
    assert collector.drain() == [odd]


def test_the_collector_is_thread_safe():
    """The facade runs under acomplete in a worker thread: many producers and a draining consumer lose and duplicate nothing."""
    collector, producers, per_producer = CallCollector(), 8, 2000
    drained, stop = [], threading.Event()

    def produce(k: int) -> None:
        for i in range(per_producer):
            collector((k, i))

    def drain() -> None:
        while not stop.is_set():
            drained.extend(collector.drain())

    with ThreadPoolExecutor(producers + 1) as pool:
        consumer = pool.submit(drain)
        for future in [pool.submit(produce, k) for k in range(producers)]:
            future.result()
        stop.set()
        consumer.result()
    drained.extend(collector.drain())
    assert len(drained) == producers * per_producer and len(set(drained)) == len(drained)
    for k in range(producers):
        assert [i for kk, i in drained if kk == k] == list(range(per_producer))      # each producer's order is kept


# --- on_issue -------------------------------------------------------------------------------------------------------------------


async def test_on_issue_reserves_the_estimate_and_one_llm_call(pg_conn, run, blobs):
    s = spec(run)
    await hooks_with(blobs).on_issue(pg_conn, s, 1)
    await pg_conn.commit()
    assert {r.kind: r.qty for r in await open_reservations(pg_conn)} == {"llm_usd": D("0.05"), "llm_calls": D(1)}
    assert {r.call_key for r in await open_reservations(pg_conn)} == {s.call_key}
    reserved = await event_rows(pg_conn, run, "budget.reserved")
    assert sorted(r.data["kind"] for r in reserved) == ["llm_calls", "llm_usd"] and {r.level for r in reserved} == {"debug"}


async def test_the_reservation_belongs_to_the_issue_it_is_made_for(pg_conn, run, blobs):
    s = spec(run)
    await hooks_with(blobs).on_issue(pg_conn, s, 2)
    await pg_conn.commit()
    assert {r.issue for r in await open_reservations(pg_conn)} == {2}


async def test_on_issue_passes_the_step_caps_to_the_ledger(pg_conn, run, blobs):
    with pytest.raises(CapExceeded) as refused:
        await hooks_with(blobs, step_caps={"llm_usd": 0.01}).on_issue(pg_conn, spec(run), 1)
    assert refused.value.scope == "step"
    await pg_conn.rollback()
    assert await ledger_rows(pg_conn) == []


async def test_an_exhausted_run_refuses_the_issue_and_writes_nothing(pg_conn, blobs):
    tight = await seed_run(pg_conn, 3, budget={"llm_usd": 0.04})
    with pytest.raises(CapExceeded) as refused:
        await hooks_with(blobs).on_issue(pg_conn, spec(tight), 1)
    assert refused.value.scope == "run"
    await pg_conn.rollback()
    assert await ledger_rows(pg_conn) == [] and await event_rows(pg_conn, tight) == []


async def test_a_call_that_is_not_an_llm_call_reserves_no_llm_call(pg_conn, run, blobs):
    await hooks_with(blobs, estimate={"tool_calls": 1}).on_issue(pg_conn, spec(run, kind="tool"), 1)
    await pg_conn.commit()
    assert {r.kind for r in await open_reservations(pg_conn)} == {"tool_calls"}


# --- on_commit and on_error -----------------------------------------------------------------------------------------------------


async def test_on_commit_commits_the_sum_of_the_records_and_one_llm_call_and_closes_the_reservation(pg_conn, run, blobs):
    s = spec(run)
    hooks = hooks_with(blobs,
                       record(usd=0.003, prompt_tokens=1000, completion_tokens=100, reasoning_tokens=7, cache_read_tokens=3,
                              cache_write_tokens=2),
                       record(usd=0.002, prompt_tokens=500, completion_tokens=50, attempt=2))
    await settled(pg_conn, hooks, s)
    rows = await ledger_rows(pg_conn, s.call_key)
    done = commits(rows)
    assert (done["llm_usd"].qty, done["llm_calls"].qty) == (D("0.005"), D(1))
    assert {r.estimated for r in done.values()} == {False}
    assert {(r.provider, r.model, r.role) for r in done.values()} == {("p1", "m1", "chat.answer")}
    assert {tuple(sorted(r.usage.items())) for r in done.values()} == {
        (("cache_read_tokens", 3), ("cache_write_tokens", 2), ("completion_tokens", 150), ("prompt_tokens", 1500),
         ("reasoning_tokens", 7))}
    assert {r.kind: r.qty for r in rows if r.phase == "release"} == {"llm_usd": D("0.045"), "llm_calls": D(0)}
    assert await open_reservations(pg_conn) == []


async def test_on_commit_appends_one_llm_call_event_per_record_with_the_calls_position(pg_conn, run, blobs):
    s = spec(run, call_seq=3)
    first, second = record(usd=0.003), record(usd=0.0, provider="p2", requested_model="m2", served_model="m2", ok=False,
                                              error="boom", attempt=2)
    await settled(pg_conn, hooks_with(blobs, first, second), s)
    events = await event_rows(pg_conn, run, "llm.call")
    assert len(events) == 2
    for event, rec in zip(events, (first, second), strict=True):
        assert event.data == {**rec.model_dump(), "call_key": s.call_key, "issue": 1}
        assert (event.actor, event.level, event.step_id, event.attempt, event.call_seq) == ("system", "info", STEP, 1, 3)
        assert 0 < len(event.summary) <= 140 and rec.role in event.summary


async def test_the_llm_call_events_come_after_the_reservation_events_and_before_what_the_ledger_commit_appends(pg_conn, blobs):
    tight = await seed_run(pg_conn, 3, budget={"llm_usd": 0.1})            # reserving 0.05 is 50%; committing 0.085 crosses 80%
    await settled(pg_conn, hooks_with(blobs, record(usd=0.045), record(usd=0.04)), spec(tight))
    assert [r.kind for r in await event_rows(pg_conn, tight)] == [
        "budget.reserved", "budget.reserved", "llm.call", "llm.call", "budget.warning_80"]


async def test_provider_and_model_are_the_last_records_and_the_model_is_the_served_else_the_requested_one(pg_conn, run, blobs):
    cases = [(record(requested_model="mR", served_model="", usd=0.001), ("p1", "mR")),
             (record(requested_model="mR", served_model="mS", usd=0.001), ("p1", "mS")),
             (record(provider="p2", requested_model="m2", served_model="m2"), ("p2", "m2"))]
    for n, (last, expected) in enumerate(cases, start=1):
        s = spec(run, call_seq=n)
        await settled(pg_conn, hooks_with(blobs, record(provider="p9", requested_model="first", served_model="first"), last), s)
        assert {(r.provider, r.model) for r in commits(await ledger_rows(pg_conn, s.call_key)).values()} == {expected}


async def test_a_priced_engine_commits_exactly_its_usd_unflagged(pg_conn, run, blobs):
    s = spec(run)
    await settled(pg_conn, hooks_with(blobs, record(usd=0.003)), s)
    done = commits(await ledger_rows(pg_conn, s.call_key))
    assert done["llm_usd"].qty == D("0.003") and done["llm_usd"].estimated is False


async def test_an_unpriced_engine_commits_the_reserved_estimate_flagged(pg_conn, run, blobs):
    s = spec(run)
    await settled(pg_conn, hooks_with(blobs, record(provider="p2", requested_model="m2", served_model="m2", usd=0.0)), s)
    rows = await ledger_rows(pg_conn, s.call_key)
    done = commits(rows)
    assert done["llm_usd"].qty == D("0.05") and done["llm_usd"].estimated is True and done["llm_calls"].estimated is True
    assert (done["llm_usd"].provider, done["llm_usd"].model) == ("p2", "m2")
    assert {r.qty for r in rows if r.phase == "release" and r.kind == "llm_usd"} == {D(0)}


async def test_the_flagged_commit_is_the_larger_of_the_priced_usd_and_the_reservation(pg_conn, run, blobs):
    unpriced = record(provider="p2", requested_model="m2", served_model="m2", usd=0.0)
    for n, (priced_usd, expected) in enumerate([(0.07, D("0.07")), (0.02, D("0.05"))], start=1):
        s = spec(run, call_seq=n)
        await settled(pg_conn, hooks_with(blobs, record(usd=priced_usd), unpriced), s)
        done = commits(await ledger_rows(pg_conn, s.call_key))
        assert (done["llm_usd"].qty, done["llm_usd"].estimated) == (expected, True)


async def test_the_price_is_looked_up_by_the_served_model_else_the_requested_one(pg_conn, run, blobs):
    priced_by_request = record(provider="p1", requested_model="m1", served_model="", usd=0.001)
    unpriced_by_service = record(provider="p1", requested_model="m1", served_model="m9", usd=0.001)
    for n, (rec, flagged) in enumerate([(priced_by_request, False), (unpriced_by_service, True)], start=1):
        s = spec(run, call_seq=n)
        await settled(pg_conn, hooks_with(blobs, rec), s)
        assert commits(await ledger_rows(pg_conn, s.call_key))["llm_usd"].estimated is flagged


async def test_a_failed_attempt_on_an_unpriced_engine_also_flags_the_estimate(pg_conn, run, blobs):
    s = spec(run)
    failed = record(provider="p2", requested_model="m2", served_model="", ok=False, error="down", usd=0.0)
    await settled(pg_conn, hooks_with(blobs, failed, record(usd=0.003)), s)
    done = commits(await ledger_rows(pg_conn, s.call_key))
    assert (done["llm_usd"].qty, done["llm_usd"].estimated) == (D("0.05"), True)


async def test_on_error_settles_the_call_like_on_commit(pg_conn, run, blobs):
    s = spec(run)
    failed = record(ok=False, error="boom", usd=0.0, prompt_tokens=0, completion_tokens=0)
    await settled(pg_conn, hooks_with(blobs, failed, record(usd=0.003, attempt=2)), s, phase="error")
    done = commits(await ledger_rows(pg_conn, s.call_key))
    assert (done["llm_usd"].qty, done["llm_calls"].qty) == (D("0.003"), D(1))
    assert len(await event_rows(pg_conn, run, "llm.call")) == 2 and await open_reservations(pg_conn) == []


async def test_a_call_without_records_commits_zero_usd_and_one_call_and_appends_no_event(pg_conn, run, blobs):
    s = spec(run)
    await settled(pg_conn, hooks_with(blobs), s, phase="error")
    done = commits(await ledger_rows(pg_conn, s.call_key))
    usd = done["llm_usd"]
    assert (usd.qty, done["llm_calls"].qty, usd.estimated, usd.usage) == (D(0), D(1), False, None)
    assert await event_rows(pg_conn, run, "llm.call") == [] and await open_reservations(pg_conn) == []


async def test_the_records_are_drained_so_a_second_settle_sees_none(pg_conn, run, blobs):
    hooks = hooks_with(blobs, record())
    await settled(pg_conn, hooks, spec(run, call_seq=1))
    await settled(pg_conn, hooks, spec(run, call_seq=2))
    assert [r.data["call_key"] for r in await event_rows(pg_conn, run, "llm.call")] == [spec(run, call_seq=1).call_key]


async def test_a_large_call_record_is_offloaded_so_the_commit_does_not_fail(pg_conn, run, blobs):
    s = spec(run)
    sources = [{"title": "t" * 100, "url": "https://example.invalid/" + "u" * 100} for _ in range(60)]
    rec = record(extra={"sources": sources})
    assert len(jcs({**rec.model_dump(), "call_key": s.call_key, "issue": 1})) > 8192
    await settled(pg_conn, hooks_with(blobs, rec), s)
    [event] = await event_rows(pg_conn, run, "llm.call")
    assert set(event.data) == {"$blob", "bytes", "keys"} and "extra" in event.data["keys"] and "call_key" in event.data["keys"]
    stored = await blobs.get_bytes(event.data["$blob"].removeprefix("sha256:"))
    assert jcs({**rec.model_dump(), "call_key": s.call_key, "issue": 1}) == stored
    assert commits(await ledger_rows(pg_conn, s.call_key))["llm_calls"].qty == D(1)         # the call is settled


async def test_a_summary_is_never_longer_than_the_event_allows(pg_conn, run, blobs):
    s = spec(run)
    rec = record(role="r" * 80, provider="p" * 60, requested_model="m" * 80, served_model="m" * 80)
    await settled(pg_conn, hooks_with(blobs, rec), s)
    [event] = await event_rows(pg_conn, run, "llm.call")
    assert len(event.summary) <= 140


# --- a record the database or canonical JSON cannot store must not stop the ledger commit -------------------------------------
# Phase (c) and (c') roll back when a hook raises, which leaves the completed, paid call `issued` to be re-issued and paid again.

NUL_IN = {
    "extra": {"extra": {"sources": [{"label": "scan\x00.pdf"}]}},
    "extra key": {"extra": {"sources": {"la\x00bel": 1}}},
    "error": {"ok": False, "error": "the reply held\x00a NUL", "usd": 0.0},
    "routed_via": {"routed_via": "gate\x00way"},
    "item": {"item": "doc\x00.pdf"},
    "served_model": {"served_model": "m\x00x"},
}


@pytest.mark.parametrize("fields", NUL_IN.values(), ids=NUL_IN)
@pytest.mark.parametrize("phase", ["commit", "error"])
async def test_a_record_with_a_nul_character_is_offloaded_so_the_call_still_commits(pg_conn, run, blobs, fields, phase):
    """jsonb refuses U+0000 (22P05) inside the fenced transaction; so does `text`, where a summary and the ledger's model go."""
    s, rec = spec(run), record(**fields)
    await settled(pg_conn, hooks_with(blobs, rec), s, phase=phase)
    [event] = await event_rows(pg_conn, run, "llm.call")
    assert set(event.data) == {"$blob", "bytes", "keys"} and "\x00" not in event.summary
    assert json.loads(await blobs.get_bytes(event.data["$blob"].removeprefix("sha256:"))) == {
        **rec.model_dump(), "call_key": s.call_key, "issue": 1}                              # the whole record, NUL included
    rows = await ledger_rows(pg_conn, s.call_key)
    assert commits(rows)["llm_calls"].qty == D(1) and await open_reservations(pg_conn) == []
    assert all("\x00" not in row.model for row in rows if row.model is not None)


UNSTORABLE_EXTRA = {
    "an integer beyond 2**53 - 1": {"retrieval": {"index_id": 2**63 - 1}},
    "a lone surrogate": {"sources": [{"label": "broken\ud800"}]},
    "NaN": {"score": float("nan")},
    "a non-JSON type": {"raw": b"bytes"},
    "a non-str key": {1: "one"},
}


@pytest.mark.parametrize("extra", UNSTORABLE_EXTRA.values(), ids=UNSTORABLE_EXTRA)
@pytest.mark.parametrize("phase", ["commit", "error"])
async def test_a_record_with_no_canonical_json_form_is_stored_with_a_marker_so_the_call_still_commits(
        pg_conn, run, blobs, extra, phase):
    """`extra` is what a driver copies from a provider, unchecked: its unstorable part is replaced and the event says so."""
    s, rec = spec(run), record(extra=extra)
    await settled(pg_conn, hooks_with(blobs, rec), s, phase=phase)
    [event] = await event_rows(pg_conn, run, "llm.call")
    assert set(event.data["extra"]) == {"unstorable"} and event.data["extra"]["unstorable"]
    assert {k: v for k, v in event.data.items() if k != "extra"} == {
        k: v for k, v in {**rec.model_dump(), "call_key": s.call_key, "issue": 1}.items() if k != "extra"}
    LlmCall.model_validate(event.data)                                                       # still a well-formed llm.call
    done = commits(await ledger_rows(pg_conn, s.call_key))
    assert (done["llm_usd"].qty, done["llm_calls"].qty) == (D("0.003"), D(1)) and await open_reservations(pg_conn) == []


@pytest.mark.parametrize("fields", [{"ok": False, "error": "the reply broke\ud800", "usd": 0.0}, {"routed_via": "gate\ud800way"},
                                    {"served_model": "m\ud800x"}], ids=["error", "routed_via", "served_model"])
async def test_a_plain_field_with_no_canonical_json_form_is_marked_and_the_rest_is_kept(pg_conn, run, blobs, fields):
    s, rec = spec(run), record(extra={"sources": [{"label": "kept"}]}, **fields)
    await settled(pg_conn, hooks_with(blobs, rec), s)
    [event] = await event_rows(pg_conn, run, "llm.call")
    [name] = fields.keys() & {"error", "routed_via", "served_model"}
    assert event.data[name].startswith("unstorable") and "\ud800" not in event.data[name]
    assert event.data["extra"] == {"sources": [{"label": "kept"}]} and event.data["role"] == rec.role
    assert "\ud800" not in event.summary
    rows = await ledger_rows(pg_conn, s.call_key)
    assert commits(rows)["llm_calls"].qty == D(1) and all("\ud800" not in row.model for row in rows if row.model is not None)


async def test_the_marker_names_what_could_not_be_stored(pg_conn, run, blobs):
    await settled(pg_conn, hooks_with(blobs, record(extra={"retrieval": {"index_id": 2**63 - 1}})), spec(run))
    [event] = await event_rows(pg_conn, run, "llm.call")
    assert "9223372036854775807" in event.data["extra"]["unstorable"]


# --- on_reissue -----------------------------------------------------------------------------------------------------------------


async def test_on_reissue_of_a_lost_issue_releases_its_open_reservations(pg_conn, run, blobs):
    s, hooks = spec(run), hooks_with(blobs)
    await hooks.on_issue(pg_conn, s, 1)
    await hooks.on_reissue(pg_conn, s, 1, True)
    await pg_conn.commit()
    assert await open_reservations(pg_conn) == []
    released = {r.kind: r.qty for r in await ledger_rows(pg_conn, s.call_key) if r.phase == "release"}
    assert released == {"llm_usd": D("0.05"), "llm_calls": D(1)}                                  # in full: nothing was spent


async def test_on_reissue_releases_only_the_prior_issue(pg_conn, run, blobs):
    s, hooks = spec(run), hooks_with(blobs)
    await hooks.on_issue(pg_conn, s, 1)
    await hooks.on_issue(pg_conn, s, 2)
    await hooks.on_reissue(pg_conn, s, 1, True)
    await pg_conn.commit()
    assert {r.issue for r in await open_reservations(pg_conn)} == {2}


async def test_on_reissue_after_a_settled_failure_does_nothing(pg_conn, run, blobs):
    s, hooks = spec(run), hooks_with(blobs, record(ok=False, error="down", usd=0.0))
    await settled(pg_conn, hooks, s, phase="error")
    before = (await ledger_rows(pg_conn), await event_rows(pg_conn, run))
    await hooks.on_reissue(pg_conn, s, 1, False)
    await pg_conn.commit()
    assert (await ledger_rows(pg_conn), await event_rows(pg_conn, run)) == before


async def test_a_re_issue_reserves_again_and_settles_under_its_own_issue_number(pg_conn, run, blobs):
    s, hooks = spec(run), hooks_with(blobs, record(usd=0.003))
    await hooks.on_issue(pg_conn, s, 1)
    await hooks.on_reissue(pg_conn, s, 1, True)
    await hooks.on_issue(pg_conn, s, 2)
    await hooks.on_commit(pg_conn, s, 2, {"text": "ok"})
    await pg_conn.commit()
    rows = await ledger_rows(pg_conn, s.call_key)
    assert {r.issue for r in rows if r.phase == "commit"} == {2} and await open_reservations(pg_conn) == []
    assert [r.data["issue"] for r in await event_rows(pg_conn, run, "llm.call")] == [2]


# --- M5a Revision 13 N1: a counted estimate kind (plan_repairs) is spent by the call that completes ---------------------------


class LedgerLog:
    """A ledger that records what the hooks ask of it and runs no SQL: the hooks' own arithmetic, hermetic."""

    def __init__(self) -> None:
        self.log: list[tuple[str, dict]] = []

    async def reserve(self, conn, **kw):
        self.log.append(("reserve", kw))

    async def commit(self, conn, **kw):
        self.log.append(("commit", kw))

    async def release(self, conn, **kw):
        self.log.append(("release", kw))


REPAIR = {"llm_usd": 0.05, "llm_calls": 1, "plan_repairs": 1}
NO_RUN = "run_" + "0" * 26


@pytest.mark.parametrize(("phase", "actual"), [("commit", {"llm_usd": D("0.003"), "llm_calls": D(1), "plan_repairs": D(1)}),
                                               ("error", {"llm_usd": D("0.003"), "llm_calls": D(1)})])
async def test_on_commit_commits_every_other_estimate_kind_at_its_quantity_and_on_error_commits_none(blobs, phase, actual,
                                                                                                      monkeypatch):
    async def append(*args, **kw):                                  # the record's llm.call event: no database here
        return 1

    monkeypatch.setattr("ds_agents.events.calls.append_event", append)
    ledger = LedgerLog()
    hooks = hooks_with(blobs, record(), estimate=REPAIR, ledger=ledger)    # a priced record: spent usd never decides it
    if phase == "commit":
        await hooks.on_commit(None, spec(NO_RUN), 1, {"text": "ok"})
    else:
        await hooks.on_error(None, spec(NO_RUN), 1, RuntimeError("boom"))
    ((name, kw),) = ledger.log
    assert name == "commit" and kw["actual"] == actual


async def test_an_estimate_of_llm_usd_and_llm_calls_only_commits_as_before(blobs):
    ledger = LedgerLog()
    await hooks_with(blobs, estimate={"llm_usd": 0.05, "llm_calls": 1}, ledger=ledger).on_commit(None, spec(NO_RUN), 1, {})
    assert ledger.log[0][1]["actual"] == {"llm_usd": D(0), "llm_calls": D(1)}       # turn, digest and intake rows unchanged


async def test_a_redriven_call_adds_no_ledger_row(blobs):
    from ds_agents.engine.substrate_fake import FakeSubstrate
    from tests.events.support import STEP_KEY

    sub, ledger = FakeSubstrate(), LedgerLog()
    await sub.start_step(NO_RUN, 1, STEP, 1, "batch", STEP_KEY)

    async def thunk():
        return {"text": "repaired"}

    await sub.durable_call(spec(NO_RUN), thunk, hooks=hooks_with(blobs, estimate=REPAIR, ledger=ledger))
    assert [name for name, _ in ledger.log] == ["reserve", "commit"]
    before = list(ledger.log)
    replayed = await sub.durable_call(spec(NO_RUN), thunk, hooks=hooks_with(blobs, estimate=REPAIR, ledger=ledger))
    assert replayed == {"text": "repaired"} and ledger.log == before


async def test_a_plan_repairs_unit_commits_one_and_releases_none(pg_conn, run, blobs):
    s = spec(run)
    await settled(pg_conn, hooks_with(blobs, record(usd=0.003), estimate=REPAIR), s)
    rows = await ledger_rows(pg_conn, s.call_key)
    assert commits(rows)["plan_repairs"].qty == D(1)
    assert {r.kind: r.qty for r in rows if r.phase == "release"}["plan_repairs"] == D(0)
    assert await open_reservations(pg_conn) == []


async def test_a_failed_call_commits_no_plan_repairs_unit_and_releases_it(pg_conn, run, blobs):
    s = spec(run)
    await settled(pg_conn, hooks_with(blobs, record(ok=False, error="down", usd=0.0), estimate=REPAIR), s, phase="error")
    rows = await ledger_rows(pg_conn, s.call_key)
    assert "plan_repairs" not in commits(rows)
    assert {r.kind: r.qty for r in rows if r.phase == "release"}["plan_repairs"] == D(1)
    assert await open_reservations(pg_conn) == []
