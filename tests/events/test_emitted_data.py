"""The data that M1-3, M1-4 and M1-7 append validates against `events/models.py` (docs/contracts/M1.md §8.3 and §11).

Each emitter runs for real, on a migrated database (the reconciler) or in memory (the fake). Every event of a modelled kind is
read back and validated against its model, with the level the §8.3 table gives it. If an emitter changes a shape, this fails here
and not in a consumer."""
import asyncio
from typing import Any

import pytest

from ds_agents.artifacts.registry import register
from ds_agents.budget import PgLedger
from ds_agents.engine.substrate import Fenced
from ds_agents.engine.substrate_fake import FakeSubstrate
from ds_agents.events.models import EVENT_MODELS
from tests.events.support import STEP, STEP_KEY, event_rows, run_id, seed_run, sha, spec

# docs/contracts/M1.md §8.3, "Level", transcribed here on its own
LEVELS = {"artifact.registered": "info", "budget.reserved": "debug", "budget.warning_80": "warn", "step.started": "info",
          "run.fenced": "warn", "call.reissued_uncommitted": "warn", "llm.call": "info"}


def validated(kind: str, level: str, data: dict) -> Any:
    assert level == LEVELS[kind], f"{kind} is appended at level {level}, the table says {LEVELS[kind]}"
    return EVENT_MODELS[kind].model_validate(data)


async def modelled(cluster, run: str, kind: str) -> list:
    """The run's events of one kind, each validated."""
    return [validated(k, level, data) for k, level, data in await cluster.events(run, kind)]


class Gate:
    """A thunk that waits to be released, then returns `result` or raises `error`."""

    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self.started, self.release, self.result, self.error = asyncio.Event(), asyncio.Event(), result, error

    async def __call__(self) -> Any:
        self.started.set()
        await self.release.wait()
        if self.error is not None:
            raise self.error
        return self.result


class Released(Gate):
    """A gate that is already open."""

    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        super().__init__(result, error)
        self.release.set()


# --- M1-3: artifact.registered --------------------------------------------------------------------------------------------------


async def test_artifact_registered_by_the_registry_validates(pg_conn, run):
    def where(digest: str) -> str:
        return f"sha256/{digest[:2]}/{digest[2:4]}/{digest}"

    await register(pg_conn, alias=f"art://demo/{run}/_run/dataset", sha256=sha("d"), kind="dataset.tabular",
                   media_type="text/csv", size_bytes=10, revision=0, attempt=0, location=where(sha("d")))
    for attempt, data in ((1, "one"), (2, "two")):                      # a step output, then rebound by a later attempt
        await register(pg_conn, alias=f"art://demo/{run}/{STEP}/result", sha256=sha(data), kind="result.json",
                       media_type="application/json", size_bytes=3, revision=1, attempt=attempt, location=where(sha(data)),
                       actor="agent:analyst")
    await pg_conn.commit()
    events = await event_rows(pg_conn, run, "artifact.registered")
    models = [validated(e.kind, e.level, e.data) for e in events]
    assert [m.previous_sha256 for m in models] == [None, None, sha("one")]
    assert [(m.revision, m.attempt) for m in models] == [(0, 0), (1, 1), (1, 2)]
    assert [e.step_id for e in events] == [None, STEP, STEP]


# --- M1-4: budget.reserved and budget.warning_80 --------------------------------------------------------------------------------


async def test_budget_events_of_the_ledger_validate_for_every_scope(pg_conn):
    run = await seed_run(pg_conn, 1, budget={"llm_usd": 1.0})
    await pg_conn.execute("UPDATE core.settings SET value = '1'::jsonb WHERE key IN ('budget.daily_usd', 'budget.monthly_usd')")
    await pg_conn.commit()
    ledger = PgLedger()
    await ledger.reserve(pg_conn, run_id=run, step_id=STEP, call_key=sha("k"), issue=1,
                         estimate={"llm_usd": 0.85, "llm_calls": 1}, step_caps={"llm_usd": 1.0})
    await ledger.commit(pg_conn, run_id=run, step_id=STEP, call_key=sha("k"), issue=1, actual={"llm_usd": 0.9, "llm_calls": 1})
    await pg_conn.commit()
    reserved = [validated(e.kind, e.level, e.data) for e in await event_rows(pg_conn, run, "budget.reserved")]
    warnings = [validated(e.kind, e.level, e.data) for e in await event_rows(pg_conn, run, "budget.warning_80")]
    assert sorted(m.kind for m in reserved) == ["llm_calls", "llm_usd"] and {m.issue for m in reserved} == {1}
    assert sorted(m.scope for m in warnings) == ["day", "month", "run", "step"]            # each crossed once, at the reservation


# --- M1-7: the reconciler's events ----------------------------------------------------------------------------------------------


async def test_step_started_by_the_reconciler_validates(cluster):
    run, _ = await cluster.started_run()
    [started] = await modelled(cluster, run, "step.started")
    assert (started.revision, started.attempt, started.resource) == (1, 1, "batch")


async def test_run_fenced_validates_at_every_place_the_fence_can_fail(cluster):
    run, a = await cluster.started_run("worker-a")
    held_result, held_error = Gate({"v": 1}), Gate(error=ValueError("late"))
    in_flight = [asyncio.create_task(a.durable_call(spec(run, call_seq=1), held_result)),
                 asyncio.create_task(a.durable_call(spec(run, call_seq=2), held_error))]
    await held_result.started.wait()
    await held_error.started.wait()                                    # both passed (a); their thunks are in flight
    await cluster.terminate_leases()
    b = await cluster.instance("worker-b")
    assert await b.claim(run) == 2
    never_claimed = await cluster.instance("worker-c")                 # an instance that never held the run
    other = "stats.other.step"
    with pytest.raises(Fenced):
        await a.durable_call(spec(run, call_seq=3), Gate({"v": 3}))
    with pytest.raises(Fenced):
        await a.start_step(run, 1, other, 1, "batch", STEP_KEY)
    with pytest.raises(Fenced) as never:
        await never_claimed.start_step(run, 1, other, 1, "batch", STEP_KEY)
    assert never.value.epoch is None
    held_result.release.set()
    held_error.release.set()
    results = await asyncio.gather(*in_flight, return_exceptions=True)
    assert all(isinstance(r, Fenced) for r in results)
    fenced = await modelled(cluster, run, "run.fenced")
    assert sorted((m.at, m.worker) for m in fenced) == [
        ("commit", "worker-a"), ("error", "worker-a"), ("issue", "worker-a"), ("start_step", "worker-a"),
        ("start_step", "worker-c")]
    by_place = {(m.at, m.worker): m for m in fenced}
    assert by_place[("issue", "worker-a")].call_key == spec(run, call_seq=3).call_key
    assert by_place[("commit", "worker-a")].call_key == spec(run, call_seq=1).call_key
    assert by_place[("error", "worker-a")].call_key == spec(run, call_seq=2).call_key
    assert by_place[("start_step", "worker-a")].call_key is None and by_place[("start_step", "worker-a")].epoch == 1
    assert by_place[("start_step", "worker-c")].epoch is None                              # never claimed: epoch is null
    assert {m.current_epoch for m in fenced} == {2}


async def test_call_reissued_uncommitted_by_the_reconciler_validates(cluster):
    run, a = await cluster.started_run("worker-a")
    s, hanging = spec(run), Gate()
    task = asyncio.create_task(a.durable_call(s, hanging))
    await hanging.started.wait()
    task.cancel()                                                      # the driver dies in phase (b)
    await asyncio.wait([task])
    await cluster.terminate_leases()
    b = await cluster.instance("worker-b")
    await b.claim(run)
    assert await b.durable_call(s, Released({"v": 2})) == {"v": 2}
    [again] = await modelled(cluster, run, "call.reissued_uncommitted")
    assert (again.call_key, again.prior_epoch, again.prior_issue, again.issue) == (s.call_key, 1, 1, 2)


# --- M1-7: the in-memory fake ---------------------------------------------------------------------------------------------------


async def test_the_fakes_events_validate_too():
    fake, run = FakeSubstrate(), run_id(1)
    await fake.start_step(run, 1, STEP, 1, "interactive", STEP_KEY)
    s, hanging = spec(run), Gate()
    task = asyncio.create_task(fake.durable_call(s, hanging))
    await hanging.started.wait()
    fake.crash()
    await asyncio.wait([task])
    assert await fake.durable_call(s, Released({"v": 2})) == {"v": 2}
    by_kind = dict(fake.events)
    assert set(by_kind) == {"step.started", "call.reissued_uncommitted"}
    for kind, data in by_kind.items():
        EVENT_MODELS[kind].model_validate(data)
    assert by_kind["step.started"]["resource"] == "interactive"
