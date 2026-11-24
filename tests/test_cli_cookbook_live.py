# ruff: noqa: E501, F811
"""M4-7l (docs/contracts/M4b.md, "The live runner", Revision 21): `DbLiveRunner` over a throwaway database, called directly.

The stack is test_t1_flow's: `serve()` over the disposable database, the scripted LLM, `FakeSandboxd`, the shipped stats cookbooks
set to `stable`. The runner is what `dsa cookbook test --live` builds, with an injected inbox, a fast poll and, per test, a short
`timeout_s` or settle window. Its login is `dsa_api` (`options=-c role=dsa_api`), the role the contract names; the plain admin
login is the `too_privileged` case. The disposable stack's setup is done here: the project `cookbook-test` (`redacted`) and the
setting `projects.default`. Hermetic: no Docker, no network, no real LLM; a password never appears in an assertion.
"""
from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from psycopg.conninfo import make_conninfo
from psycopg.types.json import Jsonb

from ds_agents import cli_cookbook
from ds_agents.artifacts.cas import LocalCas
from ds_agents.cli_cookbook import CookbookTestError, DbLiveRunner, Expect, Golden, GoldenInput
from ds_agents.payloads import RUN_LABEL
from ds_agents.plan.catalogue import load_catalogue
from tests.engine.test_t1_flow import (  # noqa: F401  (stack and engines_file are fixtures)
    GIB,
    HYP,
    PLANTED_CSV,
    REAL_PARAMS,
    REPORT,
    Llm,
    classification,
    dsa_pii_mask,
    echoed,
    engines_file,
    exec_turn,
    serve_kernel,
    sha_of,
    stack,
)

AB = "stats.ab_test"
PROFILE = f"{HYP}.profile"
CLUSTERED = (Path(__file__).parent / "fixtures" / "stats" / "clustered_null.csv").read_text(encoding="utf-8")
SELECT = {"select": {"rule_id": "cont2", "out.test": "welch_t"}}


def analyst_script() -> list:
    """test_t1_flow's analyst turns, with the refs of this run's project (`cookbook-test`, not `chat`). `result.json` echoes the
    contract's method and `# prereg` line (test_t1_flow.echoed: the T1 checks run, M5b Revision 10 item 7)."""
    def both(messages) -> dict:
        return {"type": "act", "calls": [
            {"id": "w1", "tool": "artifact.write", "args": {"name": "result", "media_type": "application/json",
                                                             "text": echoed(messages)}},
            {"id": "w2", "tool": "artifact.write", "args": {"name": "report", "media_type": "text/markdown", "text": REPORT}}]}

    def done(messages) -> dict:
        return {"type": "submit", "outputs": [{"name": n, "ref": f"art://cookbook-test/sha256/{sha_of(t)}"}
                                              for n, t in (("result", echoed(messages)), ("report", REPORT))]}
    return [exec_turn("print(df.head(1).to_string())"), both, done]


def golden(name: str = "known", *, params: dict | None = None, cookbook: str = HYP, csv: str = PLANTED_CSV, **expect) -> Golden:
    return Golden(golden=f"{cookbook}/{name}", cookbook=cookbook, params=REAL_PARAMS[HYP] if params is None else params,
                  inputs={"data": GoldenInput(csv=csv)}, expect=Expect(**expect))


def run_with(g: Golden, runner: DbLiveRunner):
    return runner.run(g, {"data": g.inputs["data"].csv.encode()})


@pytest.fixture
async def runners():
    made: list[DbLiveRunner] = []
    yield made
    for runner in made:
        await runner.aclose()


async def make_stack(stack, *, llm_=None, project: bool = True, **kw):
    s = await stack("real", llm_=llm_ or Llm([classification(HYP, params=REAL_PARAMS)], turns=analyst_script()), **kw)
    if project:                                                      # the check stack's setup (the lead's, in B9)
        await s.sql("INSERT INTO core.projects (id, title, data_policy) VALUES ('cookbook-test', 'cookbook test', 'redacted')")
        await s.sql("UPDATE core.settings SET value = %s WHERE key = 'projects.default'", (Jsonb("cookbook-test"),))
    return s


async def ready(s, runners, goldens, *, role: str | None = "dsa_api", cookbook: str = HYP, catalogue=None, cas=None, **kw) -> DbLiveRunner:
    conninfo = s.dsn if role is None else make_conninfo(s.dsn, options=f"-c role={role}")
    runner = DbLiveRunner(conninfo=conninfo, cas=cas or s.cas, inbox=s.home / "workspace" / "inbox", poll_s=0.1, **kw)
    runners.append(runner)
    catalogue = catalogue or load_catalogue(s.home)
    await runner.prepare(catalogue.cookbooks[cookbook], goldens, catalogue)
    return runner


async def cancels(s, run: str) -> list[tuple]:
    return await s.sql("SELECT status, actor FROM core.commands WHERE kind = 'cancel' AND payload->>'run_ref' = %s", (run,))


async def cancelled_once(s, run: str) -> bool:
    """Exactly one cancel, from the cli, confirmed as "The live runner" says: `done`, or `rejected` as `invalid_state` with the
    run `failed` or `completed` (it ended by itself between the runner's poll and the pump taking the cancel)."""
    rows = await s.sql("SELECT status, actor, result->>'code', result->>'message' FROM core.commands WHERE kind = 'cancel' AND payload->>'run_ref' = %s",
                       (run,))
    ((ended,),) = await s.sql("SELECT status FROM core.runs WHERE id = %s", (run,))
    if len(rows) != 1 or rows[0][1] != "cli":
        return False
    seen = f" is {RUN_LABEL[ended]}; it cannot be cancelled."           # the status the engine saw when it rejected it
    return rows[0][0] == "done" or ((rows[0][0], rows[0][2]) == ("rejected", "invalid_state") and ended in ("failed", "completed")
                                     and rows[0][3].endswith(seen))


def drop_files(s) -> list:
    return [p for p in (s.home / "workspace" / "inbox" / "drop").rglob("*") if p.is_file()]


# --- one golden end to end --------------------------------------------------------------------------------------------------


async def test_a_golden_runs_end_to_end_through_the_command_path_and_leaves_nothing_but_its_run(stack, runners):
    s = await make_stack(stack)
    await serve_kernel(s, PLANTED_CSV, dsa_pii_mask(PLANTED_CSV.splitlines()[1]))
    g = golden(method_choices=SELECT, truth={"p": 0.5, "tolerance": {"p": 0.01}}, deliverables=("report",))
    runner = await ready(s, runners, [g])
    live = await run_with(g, runner)
    assert (live.status, live.plan_mismatch, live.failure_code) == ("completed", None, None), live
    assert live.run_id is not None and runner.run_ids == [live.run_id] and live.wall_s is not None and live.usd > 0
    assert {k: live.result[k] for k in ("p", "method_used")} == {"p": 0.5, "method_used": "welch_t"} and "prereg" in live.result and live.report.startswith("# Report")
    assert live.deliverables == ("report",)
    report = cli_cookbook._live_check(HYP, g, live)
    assert report.status == "pass", report.assertions
    commands = await s.sql("SELECT kind, actor FROM core.commands ORDER BY id")
    assert commands == [("ingest", "cli")]                           # no answer, gate_decision or cancel
    assert await s.sql("SELECT count(*) FROM core.outbox WHERE kind LIKE 'tg.%%'") == [(0,)]
    assert await s.sql("SELECT project_id, origin FROM core.runs WHERE id = %s", (live.run_id,)) == [("cookbook-test", "cli")]
    assert drop_files(s) == []
    (dedupe,) = await s.sql("SELECT dedupe_key FROM core.commands WHERE kind = 'ingest'")
    assert dedupe[0] == f"cookbook-test:{runner.tag}:{g.golden}"


async def test_a_trap_golden_that_ends_failed_gives_the_failure_code_of_the_profile_step(stack, runners):
    s = await make_stack(stack)
    s.sd.executes[:] = [{"status": "error", "outputs": [], "error": {
        "ename": "ValueError", "evalue": "clustered_units: 40 units for 400 rows", "traceback_tail": ""}}]
    g = golden("clustered_null", csv=CLUSTERED, failure="clustered_units")
    live = await run_with(g, await ready(s, runners, [g]))
    assert (live.status, live.failure_code, live.plan_mismatch) == ("failed", "clustered_units", None), live
    assert cli_cookbook._live_check(HYP, g, live).status == "pass"


# --- a plan that is not the golden's --------------------------------------------------------------------------------------------


async def test_a_run_of_another_cookbook_is_cookbook_mismatch_and_cancelled_once(stack, runners):
    s = await make_stack(stack)
    other = golden(cookbook=AB)
    runner = await ready(s, runners, [other], cookbook=AB)
    live = await run_with(other, runner)
    assert live.status == "cancelled" and live.plan_mismatch == f"cookbook_mismatch:{HYP}", live
    assert await cancelled_once(s, live.run_id) and live.wall_s is not None


async def test_params_that_differ_from_the_goldens_compile_are_params_mismatch_and_cancelled_once(stack, runners):
    s = await make_stack(stack)
    g = golden(params={**REAL_PARAMS[HYP], "outcome_column": "z"})
    live = await run_with(g, await ready(s, runners, [g]))
    assert live.status == "cancelled" and live.plan_mismatch == "params_mismatch:outcome_column", live
    assert await cancelled_once(s, live.run_id) and live.wall_s is not None


async def test_pins_that_differ_from_the_stacks_are_a_catalogue_mismatch_refusal_and_the_run_is_cancelled(stack, runners, tmp_path):
    s = await make_stack(stack)
    other = tmp_path / "other"
    other.mkdir()
    for name in ("cookbooks", "contracts", "skills"):
        shutil.copytree(s.home / name, other / name, ignore=shutil.ignore_patterns("__pycache__"))
    book = other / "cookbooks" / "stats" / "hypothesis_test.md"
    book.write_text(book.read_text(encoding="utf-8").replace("title: ", "title: Changed ", 1), encoding="utf-8")
    g = golden()
    runner = await ready(s, runners, [g], catalogue=load_catalogue(other))
    with pytest.raises(CookbookTestError) as caught:
        await run_with(g, runner)
    assert caught.value.code == "catalogue_mismatch" and "cookbooks" in caught.value.message
    (run,) = runner.run_ids
    assert await cancelled_once(s, run)


# --- a run that does not end -------------------------------------------------------------------------------------------------


async def test_a_run_that_asks_a_question_is_awaiting_owner_and_cancelled_once(stack, runners):
    s = await make_stack(stack, llm_=Llm([classification(HYP, params={})], turns=analyst_script()))
    g = golden()
    live = await run_with(g, await ready(s, runners, [g]))
    assert (live.status, live.failure_code) == ("awaiting_owner", "owner_question:intake.t0"), live
    assert live.plan_mismatch == "no_plan" and live.wall_s is not None
    assert await cancels(s, live.run_id) == [("done", "cli")]
    assert await s.sql("SELECT count(*) FROM core.commands WHERE kind IN ('answer', 'gate_decision')") == [(0,)]


async def test_a_plan_gate_is_awaiting_owner_and_cancelled_once(stack, runners):
    s = await stack("real", llm_=Llm([classification(HYP, params=REAL_PARAMS)], turns=analyst_script()), edit=gated_real)
    await s.sql("INSERT INTO core.projects (id, title, data_policy) VALUES ('cookbook-test', 'cookbook test', 'redacted')")
    await s.sql("UPDATE core.settings SET value = %s WHERE key = 'projects.default'", (Jsonb("cookbook-test"),))
    g = golden()
    live = await run_with(g, await ready(s, runners, [g]))
    assert (live.status, live.failure_code) == ("awaiting_owner", "gate_open:plan"), live
    assert await cancels(s, live.run_id) == [("done", "cli")] and live.wall_s is not None


def gated_real(home) -> None:
    file = home / "cookbooks" / "stats" / "hypothesis_test.md"
    file.write_text(file.read_text(encoding="utf-8").replace("side_effect_max: L1", "side_effect_max: L2", 1), encoding="utf-8")


async def test_a_run_past_its_timeout_is_cancelled_once_and_reads_timeout(stack, runners):
    s = await make_stack(stack)
    g = golden()
    live = await run_with(g, await ready(s, runners, [g], timeout_s=0.0))
    # M4b: "no_plan" only when the runner saw no approved revision above 1; on a fast machine the plan is there by the first
    # poll, is checked and matches, so plan_mismatch is None (CI run 44241075660, L-133). A None needs that revision.
    assert live.status == "timeout" and live.plan_mismatch in ("no_plan", None), live
    if live.plan_mismatch is None:
        assert await s.sql("SELECT 1 FROM core.plan_revisions WHERE run_id = %s AND status = 'approved' AND revision > 1",
                           (live.run_id,)), live
    assert await cancelled_once(s, live.run_id) and live.wall_s is not None


async def test_a_timeout_with_no_plan_seen_reads_no_plan(stack, runners, monkeypatch):
    async def none(self, run_id):                       # the runner never sees an approved plan: the slow ordering, forced
        return None

    monkeypatch.setattr(DbLiveRunner, "_approved_plan", none)
    s = await make_stack(stack)
    g = golden()
    live = await run_with(g, await ready(s, runners, [g], timeout_s=0.0))
    assert (live.status, live.plan_mismatch) == ("timeout", "no_plan"), live
    assert await cancelled_once(s, live.run_id)


async def test_a_timeout_after_the_plan_was_checked_reads_no_mismatch(stack, runners, monkeypatch):
    real = DbLiveRunner._approved_plan

    async def waited(self, run_id):                     # the first poll sees the approved revision above 1: the fast ordering
        for _ in range(600):
            ir = await real(self, run_id)
            if ir is not None and ir["revision"] > 1:
                return ir
            await asyncio.sleep(0.05)
        raise AssertionError("no approved plan")

    monkeypatch.setattr(DbLiveRunner, "_approved_plan", waited)
    s = await make_stack(stack)
    g = golden()
    live = await run_with(g, await ready(s, runners, [g], timeout_s=0.0))
    assert (live.status, live.plan_mismatch) == ("timeout", None), live
    assert await cancelled_once(s, live.run_id)


async def test_an_interrupted_wait_cancels_the_run_and_re_raises(stack, runners):
    async def held(*a, **kw):
        """The classify call never returns: the run stays live with no question, gate or plan, so the wait cannot end first."""
        await asyncio.Event().wait()

    s = await make_stack(stack, llm_=held)
    g = golden()
    runner = await ready(s, runners, [g])
    waiting, follow = asyncio.Event(), runner._follow

    async def followed(*a):
        waiting.set()                                               # the ingest settled and `_start` returned the run
        return await follow(*a)

    runner._follow = followed
    task = asyncio.create_task(run_with(g, runner))
    await asyncio.wait_for(waiting.wait(), 60)
    task.cancel()                                                   # lands in the real wait: its poll or its sleep
    with pytest.raises(asyncio.CancelledError):
        await task
    (run,) = runner.run_ids
    assert await cancels(s, run) == [("done", "cli")]


# --- refusals ----------------------------------------------------------------------------------------------------------------------


async def test_an_admin_login_is_too_privileged_and_nothing_is_written(stack, runners):
    s = await make_stack(stack)
    g = golden()
    with pytest.raises(CookbookTestError) as caught:
        await ready(s, runners, [g], role=None)
    assert caught.value.code == "too_privileged"
    assert await s.sql("SELECT count(*) FROM core.commands") == [(0,)] and drop_files(s) == []


async def test_a_stack_whose_default_project_is_not_cookbook_test_is_refused_and_nothing_is_written(stack, runners):
    s = await make_stack(stack, project=False)                       # projects.default stays `chat`
    g = golden()
    with pytest.raises(CookbookTestError) as caught:
        await ready(s, runners, [g])
    assert caught.value.code == "not_a_test_stack" and "chat" in caught.value.message
    assert await s.sql("SELECT count(*) FROM core.commands") == [(0,)] and not (s.home / "workspace" / "inbox" / "drop" / "cookbook-test").exists()


async def test_a_rejected_ingest_is_refused_with_the_handlers_code_and_message(stack, runners, monkeypatch):
    s = await make_stack(stack)
    monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(f_bavail=0, f_frsize=GIB), raising=False)     # no disk
    g = golden()
    with pytest.raises(CookbookTestError) as caught:
        await run_with(g, await ready(s, runners, [g]))
    assert caught.value.code == "ingest_rejected" and caught.value.message.startswith("invalid_state: ")
    assert drop_files(s) == [] and await s.sql("SELECT count(*) FROM core.runs") == [(0,)]


async def test_an_ingest_that_settles_after_the_file_was_removed_cancels_its_run_and_names_it(stack, runners, monkeypatch):
    from ds_agents.config import paths
    from ds_agents.engine import ingest

    real = ingest.handle_ingest
    released, read = asyncio.Event(), asyncio.Event()

    async def slow(ctx, conn, row):
        """Reads the file, then holds the pump's transaction open until the runner has removed it (the injected unlink fails
        until this handler has read the file, then sets the event), and puts the file back: no timing decides the order."""
        path = paths().inbox / row.payload["inbox_path"]
        data, seen = path.read_bytes(), os.lstat(path)
        read.set()
        await asyncio.wait_for(released.wait(), 30)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, ns=(seen.st_atime_ns, seen.st_mtime_ns))
        return await real(ctx, conn, row)

    monkeypatch.setattr(ingest, "handle_ingest", slow)
    monkeypatch.setattr(cli_cookbook, "SETTLE_S", 1.0)
    monkeypatch.setattr(cli_cookbook, "DROP_S", 30.0)              # the removal waits for the handler's read, however late the pump is
    s = await make_stack(stack)
    g = golden()
    runner = await ready(s, runners, [g])
    unlinks = []

    def unlink(path):
        if not read.is_set():                                       # held until the handler has read it (the runner retries)
            raise PermissionError("held")
        path.unlink(missing_ok=True)
        unlinks.append(path)
        monkeypatch.setattr(cli_cookbook, "SETTLE_S", 30.0)        # the second window: the handler settles in its own time
        released.set()                                              # the handler may now settle the row

    runner._unlink = unlink
    with pytest.raises(CookbookTestError) as caught:
        await run_with(g, runner)
    (run,) = runner.run_ids
    assert unlinks and caught.value.code == "ingest_not_applied" and run in caught.value.message
    assert await cancelled_once(s, run) and drop_files(s) == []


async def test_a_cas_that_lacks_the_input_is_cas_mismatch_and_the_run_is_cancelled(stack, runners, tmp_path):
    s = await make_stack(stack)
    (tmp_path / "elsewhere").mkdir()
    g = golden()
    runner = await ready(s, runners, [g], cas=LocalCas(tmp_path / "elsewhere"))
    with pytest.raises(CookbookTestError) as caught:
        await run_with(g, runner)
    assert caught.value.code == "cas_mismatch"
    (run,) = runner.run_ids
    assert await cancelled_once(s, run)


# --- a run that ends non-terminal without a CookbookTestError (no database needed) --------------------------------------------------


class Scripted(DbLiveRunner):
    """DbLiveRunner with `_start`, `_follow` and `_cancel` scripted: records the cancels it is asked for."""

    def __init__(self, follow_error: BaseException, *, cancel_fails: bool = False, start_error: BaseException | None = None,
                 pending: bool = True) -> None:
        super().__init__(conninfo="postgresql://unused", cas=None, inbox=Path("unused"))
        self._conn, self.tag, self._index = object(), "tagx", {"g/1": 0}
        self.follow_error, self.cancel_fails, self.start_error, self.cancel_calls = follow_error, cancel_fails, start_error, []
        self.pending = pending

    async def _start(self, golden, name, data):
        if self.start_error is not None:
            self._pending = (41, self.tag) if self.pending else None
            raise self.start_error
        return "run_X"

    async def _follow(self, golden, run_id, data):
        raise self.follow_error

    async def _cancel(self, run_id, golden_name):
        self.cancel_calls.append(run_id)
        if self.cancel_fails:
            raise CookbookTestError("cancel_unconfirmed", f"{run_id} the cancel could not be sent: stop it by hand")


def _scripted_golden() -> Golden:
    return Golden(golden="g/1", cookbook=HYP, params={}, inputs={"data": GoldenInput(csv="a\n1\n")}, expect=Expect())


@pytest.mark.parametrize("error, code", [(__import__("psycopg").OperationalError("x"), "db_unavailable"), (ValueError("boom"), "live_error")])
async def test_any_other_error_while_following_cancels_the_started_run(error, code):
    runner = Scripted(error)
    with pytest.raises(CookbookTestError) as raised:
        await runner.run(_scripted_golden(), {"data": b"a\n1\n"})
    assert runner.cancel_calls == ["run_X"] and raised.value.code == code
    if code == "live_error":
        assert raised.value.message == "g/1 (tag tagx, run run_X): ValueError: boom" and raised.value.__cause__ is error


async def test_a_failed_cancel_after_another_error_is_cancel_unconfirmed_naming_the_run():
    runner = Scripted(ValueError("boom"), cancel_fails=True)
    with pytest.raises(CookbookTestError) as raised:
        await runner.run(_scripted_golden(), {"data": b"a\n1\n"})
    assert raised.value.code == "cancel_unconfirmed" and "run_X" in raised.value.message


@pytest.mark.parametrize("error", [ValueError("boom"), __import__("psycopg").OperationalError("x")], ids=["other", "driver"])
async def test_a_failed_cancel_is_chained_from_the_error_unless_it_is_the_drivers(error):
    runner = Scripted(error, cancel_fails=True)
    with pytest.raises(CookbookTestError) as raised:
        await runner.run(_scripted_golden(), {"data": b"a\n1\n"})
    assert raised.value.code == "cancel_unconfirmed" and runner.cancel_calls == ["run_X"]
    assert raised.value.__cause__ is (error if isinstance(error, ValueError) else None)


async def test_an_interrupt_during_the_ingest_settle_names_the_pending_command(capsys):
    runner = Scripted(ValueError("unused"), start_error=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await runner.run(_scripted_golden(), {"data": b"a\n1\n"})
    err = capsys.readouterr().err
    assert "41" in err and "tagx" in err and runner.cancel_calls == []


# --- a run that exists but whose `_start` has not returned yet ---------------------------------------------------------------


class _Cur:
    def __init__(self, row):
        self.row = row

    async def fetchone(self):
        return self.row


class _Conn:
    def __init__(self, project_error):
        self.project_error = project_error

    async def execute(self, q, p=()):
        if self.project_error is not None:
            raise self.project_error
        return _Cur(("cookbook-test",))


class _Cas:
    def __init__(self, err):
        self.err = err

    async def has(self, sha):
        raise self.err


def _window_runner(tmp_path, project_error=None, cas_error=None) -> DbLiveRunner:
    r = DbLiveRunner(conninfo="postgresql://u@h/d", cas=_Cas(cas_error), inbox=tmp_path)
    r._conn, r.tag, r._index = _Conn(project_error), "tagx", {"g/1": 0}
    r._cookbook = SimpleNamespace(spec=SimpleNamespace(id=HYP))
    r.sent = []

    async def insert(kind, payload, key):
        return 7

    async def settle(cmd, s):
        return ("done", {"run_id": "run_LEAK"})

    async def cancel(run_id, g):
        r.sent.append(run_id)

    r._insert, r._settle, r._cancel = insert, settle, cancel
    return r


_WG = Golden(golden="g/1", cookbook=HYP, params={}, inputs={"data": GoldenInput(csv="a\n1\n")}, expect=Expect())


async def test_an_interrupt_after_the_run_exists_but_before_start_returns_cancels_it(tmp_path):
    r = _window_runner(tmp_path, cas_error=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await r.run(_WG, {"data": b"a\n1\n"})
    assert r.run_ids == ["run_LEAK"] and r.sent == ["run_LEAK"]


async def test_a_database_error_after_the_run_exists_but_before_start_returns_cancels_it(tmp_path):
    import psycopg

    r = _window_runner(tmp_path, project_error=psycopg.OperationalError("x"))
    with pytest.raises(CookbookTestError) as info:
        await r.run(_WG, {"data": b"a\n1\n"})
    assert info.value.code == "db_unavailable" and r.sent == ["run_LEAK"]


# --- M4-7m (Revision 22): other errors, a pending ingest, the drop file, unreadable outputs ------------------------------------------


@pytest.mark.parametrize("error", [OSError("disk full"), ValueError("boom"), __import__("psycopg").OperationalError("x")])
async def test_any_error_while_the_ingest_is_pending_is_ingest_not_applied_naming_the_command_and_the_tag(error):
    runner = Scripted(ValueError("unused"), start_error=error)
    with pytest.raises(CookbookTestError) as raised:
        await runner.run(_scripted_golden(), {"data": b"a\n1\n"})
    assert raised.value.code == "ingest_not_applied" and "41" in raised.value.message and "tagx" in raised.value.message
    driver = isinstance(error, __import__("psycopg").Error)        # a driver error's text never travels with a refusal
    assert runner.cancel_calls == [] and raised.value.__cause__ is (None if driver else error)


async def test_an_error_before_any_run_or_ingest_is_live_error_with_run_none():
    runner = Scripted(ValueError("unused"), start_error=RuntimeError("no inbox"), pending=False)
    with pytest.raises(CookbookTestError) as raised:
        await runner.run(_scripted_golden(), {"data": b"a\n1\n"})
    assert raised.value.code == "live_error"
    assert raised.value.message == "g/1 (tag tagx, run none): RuntimeError: no inbox"


class _OkCas:
    async def has(self, sha):
        return True


def _drop_runner(tmp_path) -> DbLiveRunner:
    r = _window_runner(tmp_path)
    r._cas, r._poll_s = _OkCas(), 0.01

    async def follow(golden, run_id, data):
        return "completed", None, None, False

    async def result(run_id, status, failure, mismatch):
        return cli_cookbook.LiveResult("completed", run_id=run_id)

    r._follow, r._result = follow, result
    return r


def _files(root) -> list:
    return [p for p in root.rglob("*") if p.is_file()]


async def test_an_unlink_that_fails_twice_is_retried_and_the_flow_is_unchanged(tmp_path):
    r = _drop_runner(tmp_path)
    attempts = []

    def unlink(path):
        attempts.append(path)
        if len(attempts) <= 2:
            raise PermissionError("held by the handler")
        path.unlink(missing_ok=True)

    r._unlink = unlink
    live = await r.run(_WG, {"data": b"a\n1\n"})
    assert live.status == "completed" and live.run_id == "run_LEAK" and len(attempts) == 3 and _files(tmp_path) == []


async def test_a_drop_file_that_cannot_be_removed_is_drop_not_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_cookbook, "DROP_S", 0.2)
    r = _drop_runner(tmp_path)

    def unlink(path):
        raise PermissionError("held")

    r._unlink = unlink
    with pytest.raises(CookbookTestError) as raised:
        await r.run(_WG, {"data": b"a\n1\n"})
    (left,) = _files(tmp_path)
    assert raised.value.code == "drop_not_removed" and left.as_posix() in raised.value.message


async def test_drop_not_removed_comes_after_the_cancel_of_a_run_that_needs_it(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_cookbook, "DROP_S", 0.1)
    r = _drop_runner(tmp_path)

    async def follow(golden, run_id, data):
        return "awaiting_owner", "gate_open:plan", None, True

    def unlink(path):
        raise PermissionError("held")

    r._follow, r._unlink = follow, unlink
    with pytest.raises(CookbookTestError) as raised:
        await r.run(_WG, {"data": b"a\n1\n"})
    assert raised.value.code == "drop_not_removed" and r.sent == ["run_LEAK"]


# --- unreadable outputs ---------------------------------------------------------------------------------------------------------


def _plan_ir() -> dict:
    from ds_agents.plan.compiler import Compiled
    from tests.test_cli_cookbook import ID, ROOT

    catalogue = load_catalogue(ROOT)
    cookbook, goldens = cli_cookbook.load_goldens(ROOT, catalogue, ID)
    g = goldens[0]
    context = cli_cookbook._context()
    data = cli_cookbook._input_bytes(g, Path(__file__).resolve().parents[1])
    compiled = cli_cookbook.compile_plan(cli_cookbook._request(cookbook, g, data, cli_cookbook._snapshot(context)), catalogue, context)
    assert isinstance(compiled, Compiled)
    return compiled.plan.model_dump(mode="json")


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    async def fetchone(self):
        return self.rows[0] if self.rows else None

    async def fetchall(self):
        return self.rows


class _ResultConn:
    def __init__(self, ir, attempts):
        self.ir, self.attempts = ir, attempts

    async def execute(self, query, params=()):
        if query == cli_cookbook._PLAN:
            return _Rows([("digest", self.ir)])
        if query == cli_cookbook._ATTEMPTS:
            return _Rows(self.attempts)
        if query == cli_cookbook._SPEND:
            return _Rows([])
        if query == cli_cookbook._WALL:
            return _Rows([(1.0,)])
        raise AssertionError(query)


class _BytesCas:
    def __init__(self, data: bytes):
        self.data = data

    async def get_bytes(self, sha):
        return self.data


def _output_runner(ir: dict, bad: bytes, kind: str):
    """A runner whose `tables.evaluate` record (kind 'tables.evaluate') or `result.json` (kind 'result.json') reads as `bad`."""
    from tests.test_cli_cookbook import ID, ROOT

    plan = cli_cookbook.PlanRevision.model_validate(ir)
    if kind == "tables.evaluate":
        step = next(s for s in plan.steps if s.tool == "tables.evaluate")
        out = step.outputs[0].name
    else:
        step = next(s for s in plan.steps if s.id.startswith(ID + ".") and any(c.kind == "result.json" for c in s.outputs))
        out = next(c.name for c in step.outputs if c.kind == "result.json")
    r = DbLiveRunner(conninfo="postgresql://u@h/d", cas=_BytesCas(bad), inbox=Path("unused"))
    r._conn, r.tag = _ResultConn(ir, [(2, step.id, 1, [{"name": out, "sha256": "a" * 64}])]), "tagx"
    r._cookbook = load_catalogue(ROOT).cookbooks[ID]
    return r, step.id, out


BAD_BYTES = [b"p = 0.03, not JSON", b"\xff\xfe not utf-8 \x80", b"[1, 2]", b"[" * 200_000,
             b'{"a":' * 1200 + b"1" + b"}" * 1200]              # the last one parses; the checks would overflow on it


@pytest.mark.parametrize("bad", BAD_BYTES, ids=["text", "not-utf8", "array", "nested-too-deep", "object-too-deep"])
@pytest.mark.parametrize("kind", ["tables.evaluate", "result.json"])
async def test_an_unreadable_output_is_the_failed_assertion_live_readable_naming_the_step_and_the_artifact(kind, bad):
    r, step, out = _output_runner(_plan_ir(), bad, kind)
    live = await r._result("run_X", "completed", None, None)
    assert live.result is None
    assert any(step in u and out in u for u in live.unreadable) and "not JSON" not in " ".join(live.unreadable)
    report = cli_cookbook._live_check("stats.mini_test", _scripted_golden(), live)
    (readable,) = [a for a in report.assertions if a["name"] == "live.readable"]
    assert readable["status"] == "fail" and step in readable["detail"] and out in readable["detail"]
    assert "not JSON" not in readable["detail"] and report.status == "fail"


async def test_a_recorded_plan_that_fails_validation_is_live_readable_and_the_plan_is_missing():
    r, _step, _out = _output_runner(_plan_ir(), b"{}", "result.json")
    r._conn.ir = {"revision": 2, "junk": True}
    live = await r._result("run_X", "completed", None, None)
    assert live.choices == () and live.result is None and len(live.unreadable) == 1
    report = cli_cookbook._live_check("stats.mini_test", _scripted_golden(), live)
    assert {a["name"]: a["status"] for a in report.assertions}["live.readable"] == "fail"


async def test_a_readable_run_passes_live_readable():
    r, _step, _out = _output_runner(_plan_ir(), b'{"method_used": "welch_t"}', "result.json")
    live = await r._result("run_X", "completed", None, None)
    assert live.unreadable == () and live.result == {"method_used": "welch_t"}
    report = cli_cookbook._live_check("stats.mini_test", _scripted_golden(), live)
    assert {a["name"]: a["status"] for a in report.assertions}["live.readable"] == "pass"


# --- M4-7m round 2 -------------------------------------------------------------------------------------------------------------


class _FollowConn(_ResultConn):
    status = "running"

    async def execute(self, query, params=()):
        if query == cli_cookbook._RUN_STATE:
            return _Rows([(self.status, 1.0)])
        if query == cli_cookbook._FAILED_REASON:
            return _Rows([("abort:s1:x",)])
        if query == cli_cookbook._FAILED_ATTEMPT:
            return _Rows([("profile_bad: x",)])
        return await super().execute(query, params)


def _nested(depth: int) -> list:
    value: list = []
    for _ in range(depth):
        value = [value]
    return value


@pytest.mark.parametrize("ir", [{"junk": True}, [1, 2], {"revision": "2"}, {"revision": 2, "junk": _nested(1200)}],
                         ids=["no-revision", "array", "str-revision", "too-deep"])
async def test_a_recorded_plan_that_does_not_validate_is_live_readable_through_run_never_a_refusal(ir):
    from tests.test_cli_cookbook import ID, ROOT

    r = DbLiveRunner(conninfo="postgresql://u@h/d", cas=_BytesCas(b"{}"), inbox=Path("unused"))
    r._conn, r.tag, r._index = _FollowConn(ir, []), "tagx", {"g/1": 0}
    r._cookbook, sent = load_catalogue(ROOT).cookbooks[ID], []

    async def start(golden, name, data):
        return "run_X"

    async def cancel(run_id, golden_name):
        sent.append(run_id)

    r._start, r._cancel = start, cancel
    live = await r.run(_scripted_golden(), {"data": b"a\n1\n"})
    assert sent == ["run_X"] and live.plan_mismatch == "plan_unreadable" and len(live.unreadable) == 1
    assert live.status == "cancelled"
    report = cli_cookbook._live_check(ID, _scripted_golden(), live)
    assert {a["name"]: a["status"] for a in report.assertions}["live.readable"] == "fail"


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
async def test_an_unreadable_plan_on_a_run_that_already_ended_keeps_its_status_and_cancels_nothing(status):
    from tests.test_cli_cookbook import ID, ROOT

    r = DbLiveRunner(conninfo="postgresql://u@h/d", cas=_BytesCas(b"{}"), inbox=Path("unused"))
    r._conn, r.tag, r._index = _FollowConn({"junk": True}, []), "tagx", {"g/1": 0}
    r._conn.status = status
    r._cookbook, sent = load_catalogue(ROOT).cookbooks[ID], []

    async def start(golden, name, data):
        return "run_X"

    async def cancel(run_id, golden_name):
        sent.append(run_id)

    r._start, r._cancel = start, cancel
    live = await r.run(_scripted_golden(), {"data": b"a\n1\n"})
    assert sent == [] and live.status == status and live.plan_mismatch == "plan_unreadable"
    assert len(live.unreadable) == 1 and live.failure_code == ("profile_bad" if status == "failed" else None)


class _RealCancel(Scripted):
    """Scripted, with the real `_cancel` over a scripted `_insert` and `_settle`; the run waits at a gate unless told to raise."""

    _cancel = DbLiveRunner._cancel
    settle_error: BaseException = asyncio.CancelledError()

    async def _follow(self, golden, run_id, data):
        if self.follow_error is not None:
            raise self.follow_error
        return "awaiting_owner", "gate_open:plan", None, True

    async def _insert(self, kind, payload, key):
        return 7

    async def _settle(self, command, seconds):
        raise self.settle_error


@pytest.mark.parametrize("follow, settle", [(None, asyncio.CancelledError()), (asyncio.CancelledError(), KeyboardInterrupt())],
                         ids=["while-the-cancel-settles", "a-second-interrupt"])
async def test_an_interrupt_before_a_cancel_is_confirmed_names_the_run(capsys, follow, settle):
    runner = _RealCancel(follow)
    runner.settle_error = settle
    with pytest.raises((asyncio.CancelledError, KeyboardInterrupt)):
        await runner.run(_scripted_golden(), {"data": b"a\n1\n"})
    err = capsys.readouterr().err
    assert "cancel_unconfirmed" in err and "run_X" in err


def test_a_result_value_beyond_float_range_fails_its_truth_check_and_does_not_raise():
    golden = Golden(golden="g/1", cookbook=HYP, params={}, inputs={"data": GoldenInput(csv="a\n1\n")},
                    expect=Expect(truth={"p": 0.125, "tolerance": {"p": 0.01}}))
    report = cli_cookbook.GoldenReport("g/1", "digest", [])
    cli_cookbook._truth(golden, {"p": 10**400}, report)
    assert [(a["name"], a["status"]) for a in report.assertions] == [("truth.p", "fail")]


async def test_a_drop_file_left_when_cancel_unconfirmed_ends_the_golden_is_named_on_stderr(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli_cookbook, "DROP_S", 0.1)
    r = _drop_runner(tmp_path)

    async def follow(golden, run_id, data):
        return "awaiting_owner", "gate_open:plan", None, True

    async def cancel(run_id, g):
        raise CookbookTestError("cancel_unconfirmed", f"{run_id} stop it by hand")

    def unlink(path):
        raise PermissionError("held")

    r._follow, r._cancel, r._unlink = follow, cancel, unlink
    with pytest.raises(CookbookTestError) as raised:
        await r.run(_WG, {"data": b"a\n1\n"})
    (left,) = _files(tmp_path)
    assert raised.value.code == "cancel_unconfirmed" and f"drop_not_removed: {left.as_posix()}" in capsys.readouterr().err


async def test_a_run_live_refusal_keeps_its_cause_to_the_edge():
    from tests.test_cli_cookbook import ID, REPO, ROOT

    cause = ValueError("boom")

    class Refuses:
        tag, run_ids = "tagx", []

        async def run(self, golden, inputs):
            raise CookbookTestError("live_error", "g: ValueError: boom") from cause

    with pytest.raises(CookbookTestError) as raised:
        await cli_cookbook.run_live(ROOT, ID, Refuses(), checkout=REPO)
    assert raised.value.code == "live_error" and raised.value.__cause__ is not None
    assert raised.value.__cause__.__cause__ is cause


class _NoCas:
    async def has(self, sha):
        return False


async def test_a_drop_file_left_while_another_refusal_is_in_flight_chains_it_and_still_cancels(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_cookbook, "DROP_S", 0.1)
    r = _drop_runner(tmp_path)
    r._cas = _NoCas()

    def unlink(path):
        raise PermissionError("held")

    r._unlink = unlink
    with pytest.raises(CookbookTestError) as raised:
        await r.run(_WG, {"data": b"a\n1\n"})
    assert raised.value.code == "drop_not_removed" and "cas_mismatch" in raised.value.message
    assert raised.value.__cause__.code == "cas_mismatch" and set(r.sent) == {"run_LEAK"}


async def test_a_late_settle_still_waits_again_and_cancels_when_the_file_will_not_go(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_cookbook, "DROP_S", 0.1)
    r = _drop_runner(tmp_path)
    answers = iter([None, ("done", {"run_id": "run_LEAK"})])

    async def settle(cmd, s):
        return next(answers)

    def unlink(path):
        raise PermissionError("held")

    r._settle, r._unlink = settle, unlink
    with pytest.raises(CookbookTestError) as raised:
        await r.run(_WG, {"data": b"a\n1\n"})
    assert raised.value.code == "drop_not_removed" and raised.value.__cause__.code == "ingest_not_applied"
    assert set(r.sent) == {"run_LEAK"} and next(answers, "spent") == "spent"
