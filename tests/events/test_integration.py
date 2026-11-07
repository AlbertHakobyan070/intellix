"""The reconciler's `durable_call` with `LedgerEventHooks` (docs/contracts/M1.md §8.5, §9.2 and §7.3), end to end: a real facade
call in a worker thread feeds the collector, the blob store is the real `LocalCas`, and the database is a migrated one.

Phase (a) reserves, phase (c) appends `llm.call` and commits the ledger, and a second invocation adds neither a ledger row nor
an event. A lost issue is released when the call is re-issued; a refused reservation leaves no journal row."""
import asyncio
from contextlib import nullcontext
from decimal import Decimal

import pytest

from ds_agents import llm
from ds_agents.artifacts.cas import LocalCas
from ds_agents.budget import CapExceeded, PgLedger
from ds_agents.engine.substrate import RecordedCallError
from ds_agents.engines.drivers.base import DriverError, DriverResponse, usage
from ds_agents.events.calls import CallCollector, LedgerEventHooks
from ds_agents.events.models import EVENT_MODELS
from tests.events.support import STEP, ScriptedDriver, spec

D = Decimal
MSGS = [{"role": "user", "content": "hi"}]
LEDGER = "SELECT issue, kind, phase, qty, estimated, provider, model FROM core.ledger WHERE call_key = %s ORDER BY id"


@pytest.fixture
def blob_store(tmp_path):
    return LocalCas(tmp_path / "cas")


@pytest.fixture
def driver(monkeypatch):
    def install(script: dict) -> ScriptedDriver:
        scripted = ScriptedDriver(script)
        monkeypatch.setitem(llm._DRIVERS, "openai_compatible", scripted)
        return scripted

    return install


class FacadeThunk:
    """What a step runtime passes to `durable_call`: one real facade call whose observer is `collector`, then `after`."""

    def __init__(self, snapshot, collector, run, *, after=None, during=None):
        self.snapshot, self.collector, self.run, self.after, self.during, self.n = snapshot, collector, run, after, during, 0

    async def __call__(self):
        self.n += 1
        if self.during is not None:
            await self.during()
        reply = await llm.acomplete("chat.answer", MSGS, engines=self.snapshot, observer=self.collector, run_id=self.run,
                                    step_id=STEP, data_policy="cloud_ok")
        if self.after is not None:
            raise self.after
        return {"text": reply.text}


def hooks_for(blob_store, collector, estimate=None, **kw) -> LedgerEventHooks:
    return LedgerEventHooks(PgLedger(), collector, blob_store, {"llm_usd": 0.05} if estimate is None else estimate, **kw)


async def counts(cluster) -> tuple[int, int]:
    ledger = (await cluster.sql("SELECT count(*) FROM core.ledger"))[0][0]
    return ledger, (await cluster.sql("SELECT count(*) FROM core.events"))[0][0]


async def test_durable_call_reserves_at_a_commits_with_llm_call_at_c_and_a_second_invocation_adds_nothing(
        cluster, blob_store, snapshot, driver):
    scripted = driver({("p1", "m1"): ["hello"]})
    run, sub = await cluster.started_run()
    s, collector = spec(run), CallCollector()
    in_flight: list = []

    async def look_during_b():
        # phase (b): (a) committed the journal row and the reservation; no transaction of ours is open any more
        in_flight.append(await cluster.sql(
            "SELECT kind, qty FROM core.ledger_open WHERE call_key = %s ORDER BY kind", (s.call_key,)))

    thunk = FacadeThunk(snapshot, collector, run, during=look_during_b)
    result = await sub.durable_call(s, thunk, hooks=hooks_for(blob_store, collector))

    assert result == {"text": "hello"} and thunk.n == 1 and scripted.calls == [("p1", "m1")]
    assert in_flight == [[("llm_calls", D(1)), ("llm_usd", D("0.05"))]]             # reserved at (a), visible during (b)
    usd = D(str((1000 * 2.0 + 100 * 10.0) / 1e6))                                      # the engines file's price of p1/m1
    rows = await cluster.sql(LEDGER, (s.call_key,))
    assert sorted((phase, kind, qty) for _, kind, phase, qty, *_ in rows) == sorted([
        ("reserve", "llm_calls", D(1)), ("reserve", "llm_usd", D("0.05")),
        ("commit", "llm_calls", D(1)), ("commit", "llm_usd", usd),
        ("release", "llm_calls", D(0)), ("release", "llm_usd", D("0.05") - usd)])
    assert {(estimated, provider, model) for _, _, phase, _, estimated, provider, model in rows if phase == "commit"} == {
        (False, "p1", "m1")}
    assert await cluster.sql("SELECT count(*) FROM core.ledger_open") == [(0,)]
    assert await cluster.sql("SELECT status, issue_count FROM core.journal WHERE call_key = %s", (s.call_key,)) == [("ok", 1)]

    events = await cluster.events(run)
    assert [kind for kind, _, _ in events] == ["step.started", "budget.reserved", "budget.reserved", "llm.call"]
    [(_, level, call)] = [e for e in events if e[0] == "llm.call"]
    model = EVENT_MODELS["llm.call"].model_validate(call)
    assert level == "info"
    assert (model.call_key, model.issue, model.role, model.ok, model.provider) == (s.call_key, 1, "chat.answer", True, "p1")
    assert model.usd == pytest.approx(0.003) and (model.prompt_tokens, model.completion_tokens) == (1000, 100)

    # a second invocation: the recorded response, no thunk, no hook, no ledger row, no event
    before = await counts(cluster)
    again_thunk = FacadeThunk(snapshot, CallCollector(), run)
    again = await sub.durable_call(s, again_thunk, hooks=hooks_for(blob_store, CallCollector()))
    assert again == result and again_thunk.n == 0 and scripted.calls == [("p1", "m1")]
    assert await counts(cluster) == before


async def test_a_fallback_on_an_engine_without_a_price_commits_the_estimate_flagged(cluster, blob_store, snapshot, driver):
    driver({("p1", "m1"): [DriverError("declined", kind="status", code=400)], ("p2", "m2"): ["from the fallback"]})
    run, sub = await cluster.started_run()
    s, collector = spec(run), CallCollector()
    result = await sub.durable_call(s, FacadeThunk(snapshot, collector, run), hooks=hooks_for(blob_store, collector))
    assert result == {"text": "from the fallback"}
    rows = await cluster.sql(LEDGER, (s.call_key,))
    commit = {kind: (qty, estimated, provider, model)
              for _, kind, phase, qty, estimated, provider, model in rows if phase == "commit"}
    # p2/m2 has no price: the reserved estimate is what commits, flagged
    assert commit["llm_usd"] == (D("0.05"), True, "p2", "m2") and commit["llm_calls"][:2] == (D(1), True)
    calls = await cluster.events(run, "llm.call")
    assert [(c["provider"], c["ok"], c["fallback_rank"]) for _, _, c in calls] == [("p1", False, 0), ("p2", True, 1)]


async def test_a_thunk_that_fails_after_the_facade_call_still_commits_what_was_spent(cluster, blob_store, snapshot, driver):
    driver({("p1", "m1"): ["hello"]})
    run, sub = await cluster.started_run()
    s, collector = spec(run), CallCollector()
    with pytest.raises(RuntimeError, match="the step broke"):
        await sub.durable_call(s, FacadeThunk(snapshot, collector, run, after=RuntimeError("the step broke")),
                               hooks=hooks_for(blob_store, collector))
    commit = {kind: qty for _, kind, phase, qty, *_ in await cluster.sql(LEDGER, (s.call_key,)) if phase == "commit"}
    assert commit == {"llm_usd": D("0.003"), "llm_calls": D(1)}
    assert len(await cluster.events(run, "llm.call")) == 1
    assert await cluster.sql("SELECT count(*) FROM core.ledger_open") == [(0,)]
    assert await cluster.sql("SELECT status FROM core.journal WHERE call_key = %s", (s.call_key,)) == [("error",)]
    before = await counts(cluster)                                                  # the error is final: no re-issue
    with pytest.raises(RecordedCallError):
        await sub.durable_call(s, FacadeThunk(snapshot, CallCollector(), run), hooks=hooks_for(blob_store, CallCollector()))
    assert await counts(cluster) == before


async def test_a_lost_issue_is_released_at_re_issue_and_the_new_issue_settles(cluster, blob_store, snapshot, driver):
    driver({("p1", "m1"): ["hello"]})
    run, a = await cluster.started_run("worker-a")
    s, hang = spec(run), asyncio.Event()
    started = asyncio.Event()

    async def hang_in_b():
        started.set()
        await hang.wait()

    lost = asyncio.create_task(a.durable_call(s, hang_in_b, hooks=hooks_for(blob_store, CallCollector())))
    await started.wait()
    open_now = await cluster.sql("SELECT issue, kind FROM core.ledger_open")
    assert {(r[0], r[1]) for r in open_now} == {(1, "llm_calls"), (1, "llm_usd")}
    lost.cancel()                                                                   # the driver dies in phase (b)
    await asyncio.wait([lost])
    await cluster.terminate_leases()
    b = await cluster.instance("worker-b")
    await b.claim(run)

    collector = CallCollector()
    result = await b.durable_call(s, FacadeThunk(snapshot, collector, run), hooks=hooks_for(blob_store, collector))

    assert result == {"text": "hello"}
    rows = await cluster.sql(LEDGER, (s.call_key,))
    by_issue = {issue: sorted((phase, kind) for i, kind, phase, *_ in rows if i == issue) for issue in (1, 2)}
    assert by_issue[1] == [("release", "llm_calls"), ("release", "llm_usd"), ("reserve", "llm_calls"), ("reserve", "llm_usd")]
    assert by_issue[2] == sorted([("commit", "llm_calls"), ("commit", "llm_usd"), ("release", "llm_calls"),
                                  ("release", "llm_usd"), ("reserve", "llm_calls"), ("reserve", "llm_usd")])
    released = {kind: qty for issue, kind, phase, qty, *_ in rows if issue == 1 and phase == "release"}
    assert released == {"llm_calls": D(1), "llm_usd": D("0.05")}                                    # nothing was spent on issue 1
    assert await cluster.sql("SELECT count(*) FROM core.ledger_open") == [(0,)]                       # nothing stays open
    kinds = [kind for kind, _, _ in await cluster.events(run)]
    assert kinds == ["step.started", "budget.reserved", "budget.reserved", "call.reissued_uncommitted", "budget.reserved",
                     "budget.reserved", "llm.call"]
    [(_, _, call)] = await cluster.events(run, "llm.call")
    assert call["issue"] == 2


async def test_a_refused_reservation_leaves_no_journal_row_and_never_runs_the_thunk(cluster, blob_store, snapshot, driver):
    scripted = driver({("p1", "m1"): ["hello"]})
    run, sub = await cluster.started_run(budget={"llm_usd": 0.01})
    s, collector = spec(run), CallCollector()
    thunk = FacadeThunk(snapshot, collector, run)
    with pytest.raises(CapExceeded) as refused:
        await sub.durable_call(s, thunk, hooks=hooks_for(blob_store, collector))
    assert refused.value.scope == "run" and thunk.n == 0 and scripted.calls == []
    assert await cluster.sql("SELECT count(*) FROM core.journal") == [(0,)]
    assert await cluster.sql("SELECT count(*) FROM core.ledger") == [(0,)]
    assert [kind for kind, _, _ in await cluster.events(run)] == ["step.started"]


def grounded(**extra) -> DriverResponse:
    """A reply whose `extra` the driver copied from the provider unchanged (the Noetrix driver does so for its sources)."""
    return DriverResponse(text="grounded", served_model="m1", routed_via="", finish_reason="stop",
                          usage=usage(prompt=1000, completion=100), headers={}, raw=None, extra=extra)


async def test_a_large_call_record_is_offloaded_to_the_cas_and_the_call_still_commits(cluster, blob_store, snapshot, driver):
    sources = [{"title": "t" * 100, "url": "https://example.invalid/" + "u" * 100} for _ in range(60)]
    driver({("p1", "m1"): [grounded(sources=sources)]})
    run, sub = await cluster.started_run()
    s, collector = spec(run), CallCollector()
    assert await sub.durable_call(s, FacadeThunk(snapshot, collector, run), hooks=hooks_for(blob_store, collector)) == {
        "text": "grounded"}
    [(_, _, stub)] = await cluster.events(run, "llm.call")
    assert set(stub) == {"$blob", "bytes", "keys"}
    stored = await blob_store.get_bytes(stub["$blob"].removeprefix("sha256:"))
    assert len(stored) == stub["bytes"] > 8192 and b"example.invalid" in stored
    assert await cluster.sql("SELECT status FROM core.journal WHERE call_key = %s", (s.call_key,)) == [("ok",)]


@pytest.mark.parametrize("extra", [{"sources": [{"label": "scan\x00.pdf"}]}, {"retrieval": {"index_id": 2**63 - 1}},
                                   {"sources": [{"label": "broken\ud800"}]}],
                         ids=["a NUL character", "an integer beyond 2**53 - 1", "a lone surrogate"])
@pytest.mark.parametrize("after", [None, RuntimeError("the step broke")], ids=["thunk returns", "thunk raises"])
async def test_a_record_the_event_log_cannot_store_as_it_is_never_leaves_a_paid_call_issued(
        cluster, blob_store, snapshot, driver, extra, after):
    """Phase (c) and (c') roll back when a hook raises: the call would stay `issued`, be re-issued by every later invocation, and
    be paid for again each time while the ledger commits nothing."""
    scripted = driver({("p1", "m1"): [grounded(**extra)]})
    run, sub = await cluster.started_run()
    s, collector = spec(run), CallCollector()
    thunk = FacadeThunk(snapshot, collector, run, after=after)
    with nullcontext() if after is None else pytest.raises(RuntimeError, match="the step broke"):
        await sub.durable_call(s, thunk, hooks=hooks_for(blob_store, collector))

    journal = await cluster.sql("SELECT status, issue_count FROM core.journal WHERE call_key = %s", (s.call_key,))
    assert journal == [("ok" if after is None else "error", 1)]
    commit = {kind: qty for _, kind, phase, qty, *_ in await cluster.sql(LEDGER, (s.call_key,)) if phase == "commit"}
    assert commit == {"llm_usd": D("0.003"), "llm_calls": D(1)}
    assert await cluster.sql("SELECT count(*) FROM core.ledger_open") == [(0,)]
    assert len(await cluster.events(run, "llm.call")) == 1
    assert "call.reissued_uncommitted" not in [kind for kind, _, _ in await cluster.events(run)]

    # asked again: the recorded outcome, no thunk, no provider call, no ledger row, no event
    before = await counts(cluster)
    again = FacadeThunk(snapshot, CallCollector(), run)
    with nullcontext() if after is None else pytest.raises(RecordedCallError):
        await sub.durable_call(s, again, hooks=hooks_for(blob_store, CallCollector()))
    assert again.n == 0 and thunk.n == 1 and scripted.calls == [("p1", "m1")] and await counts(cluster) == before
