"""Property tests of the ledger on real concurrent connections (docs/contracts/M1.md §7.2, §7.3).

A scenario is two runs, each with its own caps, two steps with caller-given step caps, the account caps, and a list of
operations spread over four workers. Every worker holds its own connection and runs its operations in order, each reservation
in a transaction of its own, so the workers race for the caps on the server. Afterwards the ledger is read back and the
invariants are recomputed from the raw rows (committed rows plus reservations nothing closed), not through `PgLedger`:

* no step, run, day or month total is above its cap (commits never exceed their reservation here, so the only way over is a race);
* a refused reservation wrote nothing; an accepted one wrote exactly its reserve rows, and its commit and release rows are the
  per-issue arithmetic (release = max(0, reserved - actual), or the whole reservation);
* when nothing is ever released, usage only grows, so a refusal must still be justified at the end (no spurious refusals);
* events: gapless `seq` per run, one `budget.reserved` per reserve row.

Checked once by breaking the ledger on purpose: with the lock replaced by a no-op, or without its day, month or step limit,
or refusing a reservation that lands exactly on a cap, this test fails within a few seconds.
"""
import asyncio
import itertools
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from ds_agents.budget.pg_ledger import CapExceeded, PgLedger
from ds_agents.db.pool import connect
from tests.budget.support import call_key, ledger_rows, open_reservations, run_async, seed_run, set_account_caps

D = Decimal
WORKERS = 4
STEPS = ("eda.profile", "model.fit")
# Every example opens its own connections and writes its own runs, so the count is kept small: the file runs in about a minute.
PROFILE = settings(max_examples=60, deadline=None, database=None,
                   suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
_tags = itertools.count(1)                       # one per example: run ids and call keys never repeat in a test database


@dataclass(frozen=True)
class Op:
    worker: int
    run: int
    step: int
    cents: int            # the llm_usd estimate, in cents
    calls: int            # the llm_calls estimate
    settle: str           # "open" (stays reserved), "commit" or "release"
    pct: int              # a commit's actual, as a percentage of the estimate (never above it)

    @property
    def usd(self) -> Decimal:
        return D(self.cents) / 100

    @property
    def estimate(self) -> dict:
        return {"llm_usd": self.usd, "llm_calls": self.calls}

    @property
    def actual(self) -> dict:
        return {"llm_usd": self.usd * self.pct / 100, "llm_calls": self.calls * self.pct // 100}


@dataclass(frozen=True)
class Scenario:
    run_usd: tuple[int, int]                         # per run, in cents
    run_calls: tuple[int, int]
    step_usd: tuple[int | None, int | None]          # per step, in cents; None: the caller gives no cap
    step_calls: tuple[int | None, int | None]
    daily: int                                       # in cents
    monthly: int
    ops: tuple[Op, ...]

    def step_caps(self, step: int) -> dict:
        caps = {}
        if self.step_usd[step] is not None:
            caps["llm_usd"] = D(self.step_usd[step]) / 100
        if self.step_calls[step] is not None:
            caps["llm_calls"] = D(self.step_calls[step])
        return caps


def pair(strategy):
    return st.tuples(strategy, strategy)


@st.composite
def scenarios(draw):
    settles = draw(st.sampled_from([("open",), ("open", "commit", "release")]))
    op = st.builds(Op, worker=st.integers(0, WORKERS - 1), run=st.integers(0, 1), step=st.integers(0, 1),
                   cents=st.integers(0, 150), calls=st.integers(0, 3), settle=st.sampled_from(settles), pct=st.integers(0, 100))
    return Scenario(
        run_usd=draw(pair(st.integers(50, 400))), run_calls=draw(pair(st.integers(1, 8))),
        step_usd=draw(pair(st.none() | st.integers(20, 300))), step_calls=draw(pair(st.none() | st.integers(1, 6))),
        daily=draw(st.integers(100, 600)), monthly=draw(st.integers(100, 800)),
        ops=tuple(draw(st.lists(op, min_size=4, max_size=20))))


async def work(conn, ledger, sc, runs, tag, mine, outcome) -> None:
    """One worker: its operations in order; a reservation is one transaction, its settlement another."""
    for i, op in mine:
        run, step, key = runs[op.run], STEPS[op.step], call_key(f"{tag}:{i}")
        try:
            await ledger.reserve(conn, run_id=run, step_id=step, call_key=key, issue=1, estimate=op.estimate,
                                 step_caps=sc.step_caps(op.step))
            await conn.commit()
        except CapExceeded:
            await conn.rollback()
            outcome[i] = "refused"
            continue
        outcome[i] = "accepted"
        if op.settle == "commit":
            await ledger.commit(conn, run_id=run, step_id=step, call_key=key, issue=1, actual=op.actual)
            await conn.commit()
        elif op.settle == "release":
            await ledger.release(conn, call_key=key, issue=1)
            await conn.commit()


async def verify(owner, sc, runs, tag, outcome) -> None:
    cur = await owner.execute("SELECT run_id, step_id, call_key, issue, kind, phase, qty, ts FROM core.ledger")
    rows = await cur.fetchall()
    cur = await owner.execute("SELECT date_trunc('day', now(), 'UTC'), date_trunc('month', now(), 'UTC')")
    day, month = await cur.fetchone()
    closed = {(r[2], r[3], r[4]) for r in rows if r[5] != "reserve"}
    used = [r for r in rows if r[5] == "commit" or (r[5] == "reserve" and (r[2], r[3], r[4]) not in closed)]

    def total(kind, *, run=None, step=None, since=None) -> Decimal:
        return sum((r[6] for r in used if r[4] == kind and (run is None or r[0] == run) and (step is None or r[1] == step)
                    and (since is None or r[7] >= since)), D(0))

    # the caps held
    for r, run in enumerate(runs):
        assert total("llm_usd", run=run) <= D(sc.run_usd[r]) / 100, "run llm_usd cap exceeded"
        assert total("llm_calls", run=run) <= sc.run_calls[r], "run llm_calls cap exceeded"
        for s, step in enumerate(STEPS):
            for kind, cap in sc.step_caps(s).items():
                assert total(kind, run=run, step=step) <= cap, f"step {kind} cap exceeded"
    assert total("llm_usd", since=day) <= D(sc.daily) / 100, "daily cap exceeded"
    assert total("llm_usd", since=month) <= D(sc.monthly) / 100, "monthly cap exceeded"

    # what each operation left behind
    by_key = defaultdict(dict)                       # call key -> {(kind, phase): qty}
    for r in rows:
        by_key[r[2]][(r[4], r[5])] = r[6]
    for i, op in enumerate(sc.ops):
        got = by_key.get(call_key(f"{tag}:{i}"), {})
        by_phase = {phase: {k: q for (k, p), q in got.items() if p == phase} for phase in ("reserve", "commit", "release")}
        if outcome[i] == "refused":
            assert got == {}, "a refusal wrote rows"
            continue
        reserved = {k: D(q) for k, q in op.estimate.items() if q > 0}
        assert by_phase["reserve"] == reserved
        if op.settle == "open":
            assert by_phase["commit"] == by_phase["release"] == {}
        elif op.settle == "release":
            assert by_phase["commit"] == {} and by_phase["release"] == reserved
        else:
            assert by_phase["commit"] == {k: D(q) for k, q in op.actual.items()}
            assert by_phase["release"] == {k: max(D(0), q - by_phase["commit"][k]) for k, q in reserved.items()}

    # nothing is ever released: usage only grows, so every refusal still needs a cap that is over at the end
    if all(op.settle == "open" for op in sc.ops):
        for i, op in enumerate(sc.ops):
            if outcome[i] != "refused":
                continue
            run, r, step = runs[op.run], op.run, STEPS[op.step]
            over = []
            for kind, q, cap in (("llm_usd", op.usd, D(sc.run_usd[r]) / 100), ("llm_calls", D(op.calls), D(sc.run_calls[r]))):
                if q > 0:
                    over.append(total(kind, run=run) + q > cap)
                    if kind in sc.step_caps(op.step):
                        over.append(total(kind, run=run, step=step) + q > sc.step_caps(op.step)[kind])
            if op.usd > 0:
                over.append(total("llm_usd", since=day) + op.usd > D(sc.daily) / 100)
                over.append(total("llm_usd", since=month) + op.usd > D(sc.monthly) / 100)
            assert any(over), f"operation {i} was refused with room left"

    # events: gapless per run, one budget.reserved per reserve row
    for run in runs:
        cur = await owner.execute("SELECT seq FROM core.events WHERE run_id = %s ORDER BY seq", (run,))
        seqs = [row[0] for row in await cur.fetchall()]
        assert seqs == list(range(1, len(seqs) + 1))
        cur = await owner.execute("SELECT last_seq FROM core.runs WHERE id = %s", (run,))
        assert (await cur.fetchone())[0] == len(seqs)
    cur = await owner.execute("SELECT count(*) FROM core.events WHERE kind = 'budget.reserved' AND run_id = ANY(%s)", (runs,))
    assert (await cur.fetchone())[0] == len([r for r in rows if r[5] == "reserve"])


async def race(dsn: str, sc: Scenario, tag: int) -> None:
    ledger = PgLedger()
    conns = [await connect(dsn) for _ in range(WORKERS + 1)]
    owner = conns[WORKERS]
    try:
        await owner.execute("DELETE FROM core.ledger")                                   # the account totals start at zero
        runs = [await seed_run(owner, tag * 2 + i, budget={"llm_usd": sc.run_usd[i] / 100, "llm_calls": sc.run_calls[i]})
                for i in (0, 1)]
        await set_account_caps(owner, daily=sc.daily / 100, monthly=sc.monthly / 100)
        outcome: dict[int, str] = {}
        await asyncio.gather(*(
            work(conns[w], ledger, sc, runs, tag, [(i, op) for i, op in enumerate(sc.ops) if op.worker == w], outcome)
            for w in range(WORKERS)))
        await verify(owner, sc, runs, tag, outcome)
    finally:
        for conn in conns:
            await conn.close()


@PROFILE
@given(scenario=scenarios())
def test_concurrent_reservations_never_exceed_a_step_run_day_or_month_cap(pg_dsn, scenario):
    run_async(race(pg_dsn, scenario, next(_tags)))


async def settle_one(dsn: str, reserved: int, actual: int, reissue: bool, tag: int) -> None:
    ledger, conn = PgLedger(), await connect(dsn)
    try:
        await conn.execute("DELETE FROM core.ledger")
        run = await seed_run(conn, tag, tier="T3")                                       # llm_usd 10: no cap is in the way
        key = call_key(f"arithmetic:{tag}")
        ids = {"run_id": run, "step_id": "s", "call_key": key}
        r, a = D(reserved) / 100, D(actual) / 100
        issue = 1
        if reissue:                                   # the first issue was lost: released, then reserved and settled again
            await ledger.reserve(conn, **ids, issue=1, estimate={"llm_usd": r})
            assert await ledger.release(conn, call_key=key, issue=1) == {"llm_usd": r}
            issue = 2
        await ledger.reserve(conn, **ids, issue=issue, estimate={"llm_usd": r})
        assert (await ledger.used(conn, run))["llm_usd"] == r
        await ledger.commit(conn, **ids, issue=issue, actual={"llm_usd": a})
        mine = [(x.phase, x.qty) for x in await ledger_rows(conn, key) if x.issue == issue]
        assert mine == [("reserve", r), ("commit", a), ("release", max(D(0), r - a))]
        assert (await ledger.used(conn, run))["llm_usd"] == a
        assert await open_reservations(conn) == []
        await conn.commit()
    finally:
        await conn.close()


@settings(max_examples=30, deadline=None, database=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(reserved=st.integers(1, 500), actual=st.integers(0, 1000), reissue=st.booleans())
def test_reserve_commit_release_arithmetic_per_issue(pg_dsn, reserved, actual, reissue):
    run_async(settle_one(pg_dsn, reserved, actual, reissue, next(_tags)))
