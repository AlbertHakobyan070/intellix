"""The command pump, run references, results and notices (docs/contracts/M2a.md §4) and ``ds_agents.outbox`` (§6.1).

The first half is hermetic: the pure functions, registration, and the pump's per-command logic over a fake connection (the
savepoint and the settle order). The second half (the ``pg`` fixture ``env``) runs the real pump against a throwaway database:
the apply transaction, the singleton lock, notices and their dedupe keys, nudges after the commit, and the cancel sweep."""
import asyncio
import datetime as dt
import logging

import psycopg
import pytest
from psycopg.types.json import Jsonb

from ds_agents import ids, outbox
from ds_agents.engine import commands
from ds_agents.engine.commands import (
    Applied,
    CommandPump,
    CommandRow,
    PumpContext,
    PumpLockUnavailable,
    cancel_result,
    normalise_ref,
    notice_text,
    origin_of,
    register_handler,
    resume_result,
    title_of,
)
from ds_agents.engine.lifecycle import CancelOutcome, ResumeOutcome, RunRow
from ds_agents.payloads import CommandResult, TgEdit, TgSend, TgTarget

NOW = dt.datetime(2026, 11, 4, 12, 0, tzinfo=dt.UTC)
TITLE = "Analyse the sales data"


def run_id(n: int) -> str:
    return f"run_01JC{n:022d}"


def row_of(status: str, *, n: int = 1, title: str = TITLE) -> RunRow:
    return RunRow(run_id(n), "chat", "T0", status, title, "telegram", {}, False, NOW, None, 1)


def command(kind="cancel", *, id=5, payload=None, actor="telegram:42", run=None) -> CommandRow:
    return CommandRow(id, kind, run, {"reply_to": {"chat_id": 42, "message_id": 9}} if payload is None else payload, actor,
                      f"tg:42:{id}", 1_793_793_600_501)


# --- run references (§4.3) --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("ref", "expected"), [
    ("01JC0000000000000000000001", "01JC0000000000000000000001"),
    ("run_01JC0000000000000000000001", "01JC0000000000000000000001"),
    ("RUN_01jc0000000000000000000001", "01JC0000000000000000000001"),
    ("…000001", "000001"), ("...000001", "000001"), ("  …abcdef  ", "ABCDEF"), ("… abcdef", "ABCDEF"), ("abcdef", "ABCDEF"),
    ("ABCDEFGHJKMNPQRSTVWXYZ0123", "ABCDEFGHJKMNPQRSTVWXYZ0123")])
def test_normalise_ref_accepts_the_forms_the_bot_shows_and_the_full_id(ref, expected):
    assert normalise_ref(ref) == expected


@pytest.mark.parametrize("ref", ["", " ", "…", "...", "abcde", "ABCDEFGHJKMNPQRSTVWXYZ01234", "abc def", "abcde!", "run_",
                                 "ßßßßßß", "աբգդեզ", "…..abcdef", "…%", "a" * 27, "; DROP TABLE core.runs"])
def test_normalise_ref_refuses_what_cannot_name_a_run(ref):
    assert normalise_ref(ref) is None


def test_only_one_leading_ellipsis_is_dropped():
    assert normalise_ref("……abcdef") is None


# --- titles and origins (§5.2) ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("text", "title"), [
    ("Analyse the sales data", "Analyse the sales data"),
    ("  Analyse   the\tsales \n data in Q3  ", "Analyse the sales"),
    ("first line\nsecond line", "first line"),
    ("\n\n  after blank lines\nsecond", "after blank lines"),
    ("x" * 80, "x" * 80), ("x" * 81, "x" * 79 + "…"), ("é" * 200, "é" * 79 + "…"), ("a\r\nb", "a")])
def test_title_of_is_the_first_line_collapsed_and_cut_to_80(text, title):
    assert title_of(text) == title


def test_title_of_a_blank_text_is_empty():
    assert title_of("  \n ") == ""


@pytest.mark.parametrize(("actor", "origin"), [("telegram:1", "telegram"), ("console:2", "console"), ("cli", "cli")])
def test_origin_of_maps_the_actors_that_have_one(actor, origin):
    assert origin_of(actor) == origin


@pytest.mark.parametrize("actor", ["system", "api:3", "", "owner:1"])
def test_origin_of_raises_for_an_actor_with_no_origin(actor):
    with pytest.raises(ValueError, match="no run origin"):
        origin_of(actor)


# --- results and notices (§4.5, the frozen texts) ---------------------------------------------------------------------

R = "…000001"


def cancel_out(code, status, mode="drain", refs=()):
    return CancelOutcome(code, row_of(status), refs, mode)


@pytest.mark.parametrize(("out", "ok", "code", "text"), [
    (cancel_out("applied", "draining"), True, "applied",
     f"⏹ Cancelling {TITLE} ({R}): the running steps finish, then it stops. State is kept; /continue {R} resumes it."),
    (cancel_out("applied", "cancelled"), True, "applied", f"⏹ Cancelled {TITLE} ({R}). State is kept; /continue {R} resumes it."),
    (cancel_out("applied", "draining", "now", ("r:1:s:1",)), True, "applied",
     f"⏹ Stopping {TITLE} ({R}) now: the call in flight finishes and is kept. /continue {R} resumes it."),
    (cancel_out("already", "draining"), True, "already",
     f"⏹ {TITLE} ({R}) is already cancelling. /cancel {R} now stops it at the next call."),
    (cancel_out("already", "cancelled"), True, "already", f"⏹ {TITLE} ({R}) is already cancelled."),
    (cancel_out("invalid_state", "completed"), False, "invalid_state", f"{TITLE} ({R}) is done; it cannot be cancelled."),
    (cancel_out("invalid_state", "failed"), False, "invalid_state", f"{TITLE} ({R}) is failed; it cannot be cancelled.")])
def test_cancel_results_have_the_frozen_texts(out, ok, code, text):
    result = cancel_result(out)
    assert (result.ok, result.code, result.message, result.run_id) == (ok, code, text, run_id(1))


@pytest.mark.parametrize(("out", "ok", "code", "text"), [
    (ResumeOutcome("applied", row_of("created")), True, "applied", f"▶ Resuming {TITLE} ({R})."),
    (ResumeOutcome("already", row_of("running")), True, "already", f"▶ {TITLE} ({R}) is already running."),
    (ResumeOutcome("invalid_state", row_of("draining")), False, "invalid_state",
     f"{TITLE} ({R}) is cancelling; it cannot be resumed."),
    (ResumeOutcome("invalid_state", row_of("completed")), False, "invalid_state",
     f"{TITLE} ({R}) is done; it cannot be resumed."),
    (ResumeOutcome("invalid_state", row_of("cancelled")), False, "invalid_state",
     f"{TITLE} ({R}) is cancelled; it cannot be resumed.")])
def test_resume_results_have_the_frozen_texts(out, ok, code, text):
    result = resume_result(out)
    assert (result.ok, result.code, result.message, result.run_id) == (ok, code, text, run_id(1))


def test_a_long_title_is_cut_to_40_characters_in_a_text():
    out = CancelOutcome("applied", row_of("cancelled", title="t" * 60), (), "drain")
    assert f"Cancelled {'t' * 39}… ({R})" in cancel_result(out).message


def test_every_text_fits_the_result_message_limit():
    longest = row_of("draining", title="é" * 200)
    for out in (CancelOutcome("applied", longest, ("a",), "now"), CancelOutcome("already", longest, (), "drain"),
                CancelOutcome("invalid_state", longest, (), "drain")):
        assert len(cancel_result(out).message) <= 500


def test_notice_text_is_the_handlers_text_for_ok_and_prefixed_for_a_rejection():
    ok = CommandResult(ok=True, code="applied", message="▶ Resuming x (…000001).")
    assert notice_text(command(), ok) == "▶ Resuming x (…000001)."
    no = CommandResult(ok=False, code="not_found", message='No run matches "zzz".')
    assert notice_text(command(), no) == '⚠️ No run matches "zzz".'


def test_the_internal_error_notice_is_fixed_text_naming_the_command():
    result = CommandResult(ok=False, code="internal_error", message="RuntimeError: secret detail")
    assert notice_text(command(id=77), result) == "⚠️ Something went wrong applying this command (command 77); it is logged."


# --- registration (§4.4) ----------------------------------------------------------------------------------------------


@pytest.fixture
def handlers(monkeypatch):
    registry = dict(commands._HANDLERS)
    monkeypatch.setattr(commands, "_HANDLERS", registry)
    return registry


async def noop(ctx, conn, row):
    return Applied(CommandResult(ok=True, code="applied", message="ok"))


def test_the_builtin_handlers_are_start_run_cancel_and_continue():
    assert {"cancel", "continue", "start_run"} <= set(commands._HANDLERS)   # importing gates adds gate_decision and answer
    assert commands.KINDS >= set(commands._HANDLERS)


def test_register_handler_adds_a_kind_once(handlers):
    register_handler("ingest", noop)
    assert handlers["ingest"] == (noop, None)
    with pytest.raises(ValueError, match="already registered"):
        register_handler("ingest", noop)


@pytest.mark.parametrize("kind", ["start_run", "cancel", "continue"])
def test_register_handler_refuses_a_builtin_kind(handlers, kind):
    with pytest.raises(ValueError, match="already registered"):
        register_handler(kind, noop)


@pytest.mark.parametrize("kind", ["bogus", "", "START_RUN", "tg.send"])
def test_register_handler_refuses_a_kind_the_table_does_not_allow(handlers, kind):
    with pytest.raises(ValueError, match="not a command kind"):
        register_handler(kind, noop)
    assert kind not in handlers


# --- ds_agents.outbox.enqueue_tg --------------------------------------------------------------------------------------


class Cursor:
    def __init__(self, rows):
        self._rows = rows

    async def fetchone(self):
        return self._rows[0] if self._rows else None


class RecordingConn:
    def __init__(self, rows=((7,),)):
        self.rows, self.executed, self.log = list(rows), [], []

    async def execute(self, sql, params=()):
        self.executed.append((sql, params))
        return Cursor(self.rows)

    def transaction(self):
        conn = self

        class Tx:
            async def __aenter__(self):
                conn.log.append("begin")

            async def __aexit__(self, exc_type, exc, tb):
                conn.log.append("rollback" if exc_type else "commit")
                return False
        return Tx()


async def test_enqueue_tg_inserts_a_send_row_for_the_gateway():
    conn = RecordingConn()
    message = TgSend(chat_id=42, text="hi", reply_to_message_id=9)
    got = await outbox.enqueue_tg(conn, message, dedupe_key="cmd:5", run_id=run_id(1))
    assert got == 7
    (sql, params), = conn.executed
    assert "ON CONFLICT (dedupe_key) DO NOTHING RETURNING id" in sql and "'L1', 'gateway'" in sql
    assert params[:4] == ("cmd:5", "tg.send", run_id(1), None)
    assert params[4].obj == {"chat_id": 42, "text": "hi", "buttons": [], "reply_to_message_id": 9}


async def test_enqueue_tg_inserts_an_edit_row_and_returns_none_when_the_key_exists():
    conn = RecordingConn(rows=())
    message = TgEdit(target=TgTarget(kind="notice", run_id=run_id(1)), text="edited")
    assert await outbox.enqueue_tg(conn, message, dedupe_key="k", gate_id=None) is None
    assert conn.executed[0][1][:4] == ("k", "tg.edit", None, None)
    assert conn.executed[0][1][4].obj["target"] == {"kind": "notice", "run_id": run_id(1)}


@pytest.mark.parametrize("message", ["text", {"chat_id": 1, "text": "x"}, None])
async def test_enqueue_tg_takes_only_the_two_chat_models(message):
    conn = RecordingConn()
    with pytest.raises(TypeError, match="TgSend or a TgEdit"):
        await outbox.enqueue_tg(conn, message, dedupe_key="k")
    assert conn.executed == []


# --- the pump's per-command logic over a fake connection -----------------------------------


def pump_of() -> CommandPump:
    return CommandPump(PumpContext("unused", None, lambda: "free-proxy"))


async def test_a_handler_runs_inside_its_own_savepoint(handlers):
    conn = RecordingConn()

    async def handler(ctx, c, row):
        c.log.append("handler")
        return Applied(CommandResult(ok=True, code="applied", message="ok"))
    handlers["ingest"] = (handler, None)
    applied = await pump_of()._handle(conn, command("ingest"))
    assert applied.result.ok and conn.log == ["begin", "handler", "commit"]


async def test_a_payload_that_fails_its_model_is_rejected_with_field_paths_and_no_values(handlers):
    secret = "sk-ant-api03-SECRETSECRETSECRET"
    row = command("start_run", payload={"text": "hi", "tier": secret, "bogus": secret})
    applied = await pump_of()._handle(RecordingConn(), row)
    result = applied.result
    assert (result.ok, result.code) == (False, "invalid_payload")
    assert result.message == "The request was malformed (bogus, tier)."
    assert secret not in result.message and applied.nudges == ()


async def test_a_model_level_failure_names_the_payload_itself(handlers):
    result = (await pump_of()._handle(RecordingConn(), command("start_run", payload={"text": "   "}))).result
    assert result.message == "The request was malformed (payload)."


@pytest.mark.parametrize("payload", [{"text": "hi", "k" * 600: 1},                                  # one very long key
                                     {"text": "hi", **{f"unknown_key_{i:03d}": i for i in range(120)}}])  # many keys
async def test_a_long_list_of_failing_paths_is_cut_so_the_result_still_fits(handlers, payload):
    # review: an uncut list overflowed CommandResult.message (500), the ValidationError rolled the transaction back, and the
    # row stayed `new`: the pump retried it forever and every later command waited behind it
    result = (await pump_of()._handle(RecordingConn(), command("start_run", payload=payload))).result
    assert (result.ok, result.code) == (False, "invalid_payload")
    assert len(result.message) <= 500 and result.message.endswith("…).")


async def test_an_error_while_building_the_result_is_settled_as_internal_error(handlers, monkeypatch):
    def broken(err):
        raise RuntimeError("cannot format the paths")
    monkeypatch.setattr(commands, "_paths", broken)
    result = (await pump_of()._handle(RecordingConn(), command("start_run", payload={"text": "hi", "bogus": 1}))).result
    assert (result.ok, result.code, result.message) == (False, "internal_error", "RuntimeError: cannot format the paths")


async def test_the_handler_is_not_called_for_an_invalid_payload(handlers):
    called = []

    async def handler(ctx, conn, row):
        called.append(row)
    handlers["start_run"] = (handler, commands.StartRun)
    await pump_of()._handle(RecordingConn(), command("start_run", payload={}))
    assert called == []


async def test_a_failing_handler_rolls_its_savepoint_back_and_settles_internal_error(handlers, caplog):
    conn = RecordingConn()

    async def handler(ctx, c, row):
        c.log.append("write")
        raise RuntimeError("boom " + "x" * 400)
    handlers["ingest"] = (handler, None)
    with caplog.at_level(logging.ERROR, logger="ds_agents.engine"):
        applied = await pump_of()._handle(conn, command("ingest", id=9))
    result = applied.result
    assert conn.log == ["begin", "write", "rollback"]
    assert (result.ok, result.code) == (False, "internal_error")
    assert result.message.startswith("RuntimeError: boom ") and len(result.message) == len("RuntimeError: ") + 300
    assert any("command 9" in r.getMessage() and r.exc_info for r in caplog.records)


async def test_the_stored_internal_error_message_is_scrubbed(handlers, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-live-0123456789abcdef")

    async def handler(ctx, conn, row):
        raise ValueError("failed with key sk-live-0123456789abcdef")
    handlers["ingest"] = (handler, None)
    result = (await pump_of()._handle(RecordingConn(), command("ingest"))).result
    assert "sk-live-0123456789abcdef" not in result.message and result.message.startswith("ValueError: failed with key ")


async def test_an_operational_error_propagates_and_is_not_settled(handlers):
    async def handler(ctx, conn, row):
        raise psycopg.OperationalError("server closed the connection")
    handlers["ingest"] = (handler, None)
    conn = RecordingConn()
    with pytest.raises(psycopg.OperationalError):
        await pump_of()._handle(conn, command("ingest"))
    assert conn.log == ["begin", "rollback"]


async def test_a_cancelled_handler_is_not_turned_into_a_rejection(handlers):
    async def handler(ctx, conn, row):
        raise asyncio.CancelledError
    handlers["ingest"] = (handler, None)
    with pytest.raises(asyncio.CancelledError):
        await pump_of()._handle(RecordingConn(), command("ingest"))


async def test_a_notice_is_enqueued_for_a_cancel_with_reply_to():
    conn = RecordingConn()
    result = CommandResult(ok=True, code="applied", run_id=run_id(1),
                           message="⏹ Cancelled x (…000001). State is kept; /continue …000001 resumes it.")
    await pump_of()._notify(conn, command("cancel", id=5), result)
    (sql, params), = conn.executed
    assert params[:4] == ("cmd:5", "tg.send", run_id(1), None)
    assert params[4].obj == {"chat_id": 42, "text": result.message, "buttons": []}


async def test_a_rejection_notice_is_prefixed_and_has_no_run_when_none_was_found():
    conn = RecordingConn()
    result = CommandResult(ok=False, code="not_found", message="No run to cancel.")
    await pump_of()._notify(conn, command("cancel", id=6), result)
    assert conn.executed[0][1][:3] == ("cmd:6", "tg.send", None) and conn.executed[0][1][4].obj["text"] == "⚠️ No run to cancel."


@pytest.mark.parametrize("pin", [{}, {"cookbook": "stats.hypothesis_test", "params": {"alpha": 0.05, "paired": False}}])
async def test_start_run_copies_the_pin_into_the_run_request_as_it_copies_files(monkeypatch, pin):
    """M7 §32.6: `_start_run` copies `cookbook` and `params` into `RunRequest`; an unpinned request dumps as before."""
    created = []

    async def create_run(conn, **kw):
        created.append(kw)
        return row_of("created"), True
    monkeypatch.setattr(commands.lifecycle, "create_run", create_run)
    payload = {"text": "compare the groups", "project_id": "sales", **pin}
    ctx = PumpContext("unused", None, lambda: "free-proxy")
    await commands._start_run(ctx, RecordingConn(), command("start_run", payload=payload, actor="console:7"))
    (kw,) = created
    request = kw["request"]
    assert (request.cookbook, request.params) == (pin.get("cookbook"), pin.get("params", {}))
    dumped = request.model_dump(mode="json")
    assert ("cookbook" in dumped, "params" in dumped) == (bool(pin), bool(pin))


@pytest.mark.parametrize("code", ["applied", "already"])
async def test_an_ok_start_run_gets_no_notice(code):
    conn = RecordingConn()
    await pump_of()._notify(conn, command("start_run"), CommandResult(ok=True, code=code, message="Created …000001."))
    assert conn.executed == []


@pytest.mark.parametrize("code", ["applied", "already"])
async def test_an_ok_ingest_with_a_run_gets_no_notice_the_progress_card_answers(code):
    conn = RecordingConn()
    run_id = ids.run_id_for_command(1, 1_793_793_600_501)
    await pump_of()._notify(conn, command("ingest"), CommandResult(ok=True, code=code, message="Created …000001.", run_id=run_id))
    assert conn.executed == []


async def test_an_ok_ingest_without_a_run_gets_one_notice_under_cmd_key():
    conn = RecordingConn()
    await pump_of()._notify(conn, command("ingest", id=8), CommandResult(ok=True, code="applied", message="Saved a.csv (abc)."))
    assert len(conn.executed) == 1 and conn.executed[0][1][:3] == ("cmd:8", "tg.send", None)
    assert conn.executed[0][1][4].obj["text"] == "Saved a.csv (abc)."


async def test_a_rejected_start_run_gets_a_notice():
    conn = RecordingConn()
    await pump_of()._notify(conn, command("start_run"), CommandResult(ok=False, code="not_found", message='No project "x".'))
    assert conn.executed[0][1][4].obj["text"] == '⚠️ No project "x".'


@pytest.mark.parametrize("payload", [{}, {"reply_to": None}, {"reply_to": {"chat_id": "x"}}, {"reply_to": 5}])
async def test_a_command_without_a_usable_reply_to_gets_no_notice(payload):
    conn = RecordingConn()
    await pump_of()._notify(conn, command("cancel", payload=payload), CommandResult(ok=True, code="applied", message="x"))
    assert conn.executed == []


async def test_nudges_run_in_order_and_a_failure_is_logged_with_the_command_id(caplog):
    seen = []

    async def a(sub):
        seen.append("a")

    async def bad(sub):
        raise RuntimeError("nudge failed")

    async def b(sub):
        seen.append("b")
    with caplog.at_level(logging.ERROR, logger="ds_agents.engine"):
        await pump_of()._nudge(command(id=12), Applied(CommandResult(ok=True, code="applied", message="x"), (a, bad, b)))
    assert seen == ["a", "b"]
    assert any("command 12" in r.getMessage() and r.exc_info for r in caplog.records)


async def test_a_nudge_that_hangs_times_out_and_the_next_one_still_runs(monkeypatch, caplog):
    monkeypatch.setattr(commands, "NUDGE_TIMEOUT_S", 0.05)
    seen = []

    async def hangs(sub):
        await asyncio.sleep(10)

    async def after(sub):
        seen.append("after")
    with caplog.at_level(logging.ERROR, logger="ds_agents.engine"):
        await pump_of()._nudge(command(id=13), Applied(CommandResult(ok=True, code="applied", message="x"), (hangs, after)))
    assert seen == ["after"] and any("command 13" in r.getMessage() for r in caplog.records)


# --- the real pump (pg) -----------------------------------------------------------------------------------------------


class Substrate:
    """The two calls the pump drives, recorded. ``cancel_step`` marks the attempt cancelled, as the reconciler's does (M1 §9.3);
    ``marks = False`` models a cancel that has not taken effect yet."""

    def __init__(self, dsn=None):
        self.dsn, self.marks = dsn, True
        self.cancelled, self.reconciled = [], []
        self.fail = None
        self.hang = False

    async def cancel_step(self, ref, reason):
        if self.fail:
            raise self.fail
        self.cancelled.append((ref, reason))
        if self.marks and self.dsn is not None:
            with psycopg.connect(self.dsn, autocommit=True) as conn:
                conn.execute("UPDATE core.step_attempts SET status = 'cancelled' WHERE substrate_ref = %s", (ref,))

    async def reconcile(self, run):
        if self.hang:
            await asyncio.sleep(3600)
        if self.fail:
            raise self.fail
        self.reconciled.append(run)


class Env:
    def __init__(self, dsn):
        self.dsn, self.substrate, self.pumps = dsn, Substrate(dsn), []

    def sql(self, query, params=()):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            cur = conn.execute(query, params)
            return cur.fetchall() if cur.description else []

    def pump(self, **kw) -> CommandPump:
        pump = CommandPump(PumpContext(self.dsn, self.substrate, lambda: "free-proxy"), **kw)
        self.pumps.append(pump)
        return pump

    def add(self, kind, payload, *, actor="telegram:42", run=None, key=None) -> int:
        return self.sql("INSERT INTO core.commands (kind, run_id, payload, actor, dedupe_key) VALUES (%s, %s, %s, %s, %s) "
                        "RETURNING id", (kind, run, Jsonb(payload), actor, key))[0][0]

    def settled(self, cid):
        return self.sql("SELECT status, result, done_at IS NOT NULL, taken_at IS NULL FROM core.commands WHERE id = %s",
                        (cid,))[0]

    def add_run(self, n, status="running", title=TITLE):
        self.sql("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile, "
                 "drain_requested) VALUES (%s, 'chat', 'T0', %s, %s, '{}', 'telegram', 'redacted', 'free-proxy', %s)",
                 (run_id(n), status, title, status == "draining"))
        return run_id(n)

    def add_attempt(self, run, step="s1", attempt=1, status="running"):
        self.sql("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status) "
                 "VALUES (%s, 1, %s, '{}', 'initial', 'approved') ON CONFLICT DO NOTHING", (run, "a" * 64))
        ref = f"{run}:1:{step}:{attempt}"
        self.sql("INSERT INTO core.step_attempts (run_id, revision, step_id, attempt, step_key, status, substrate_ref, resource) "
                 "VALUES (%s, 1, %s, %s, %s, %s, %s, 'interactive')", (run, step, attempt, "a" * 64, status, ref))
        return ref

    def event(self, run, kind, data):
        self.sql("SELECT core.append_event(p_run => %s, p_kind => %s, p_actor => %s, p_data => %s, p_step => %s, "
                 "p_attempt => %s, p_call_seq => %s, p_level => %s, p_summary => %s, p_cost => %s)",
                 (run, kind, "system", Jsonb(data), None, None, None, "info", "", None))

    def events(self, run):
        return self.sql("SELECT kind, actor, data FROM core.events WHERE run_id = %s AND seq > 0 ORDER BY seq", (run,))

    def runs(self):
        return self.sql("SELECT id, status, title, tier, origin, engines_profile, request FROM core.runs ORDER BY id")

    def notices(self):
        return self.sql("SELECT dedupe_key, kind, side_effect, consumer, run_id, payload FROM core.outbox ORDER BY id")


@pytest.fixture
async def env(pg_dsn):
    e = Env(pg_dsn)
    try:
        yield e
    finally:
        for pump in e.pumps:
            await pump.close()


REPLY = {"chat_id": 42, "message_id": 9}


async def test_start_run_creates_the_run_from_the_command_and_sends_no_notice(env):
    cid = env.add("start_run", {"text": "  Analyse the sales data\nsecond line", "reply_to": REPLY}, key="tg:42:9")
    assert await env.pump().run_once() == 1
    (status, result, done, untaken), = [env.settled(cid)]
    expected = ids.run_id_for_command(cid, env.sql("SELECT floor(extract(epoch FROM created_at) * 1000)::bigint "
                                                   "FROM core.commands WHERE id = %s", (cid,))[0][0])
    assert (status, done, untaken) == ("done", True, True)
    assert result == {"ok": True, "code": "applied", "message": f"Created …{expected[-6:]}.", "run_id": expected,
                      "candidates": []}
    (rid, rstatus, title, tier, origin, profile, request), = env.runs()
    assert (rid, rstatus, title, tier, origin, profile) == (expected, "created", TITLE, "T0", "telegram", "free-proxy")
    assert request == {"text": "  Analyse the sales data\nsecond line", "attachments": [], "reply_to": REPLY,
                       "actor": "telegram:42", "command_id": cid, "files": []}
    assert env.events(expected) == [("run.created", "owner:42", {"tier": "T0", "origin": "telegram", "project_id": "chat",
                                                                 "title": TITLE, "actor": "telegram:42"})]
    assert env.notices() == []
    assert env.substrate.reconciled == [expected]


async def test_start_run_takes_the_forced_tier_and_the_default_project_of_the_settings(env):
    env.sql("INSERT INTO core.projects (id, title) VALUES ('demo', 'Demo')")
    env.sql("UPDATE core.settings SET value = '\"demo\"' WHERE key = 'projects.default'")
    env.add("start_run", {"text": "what is a p-value", "tier": "T0"})
    env.add("start_run", {"text": "profile it", "tier": "T2", "project_id": "chat"})
    await env.pump().run_once()
    assert sorted(env.sql("SELECT project_id, tier FROM core.runs")) == [("chat", "T2"), ("demo", "T0")]


async def test_a_created_at_with_a_fraction_of_a_millisecond_gives_one_stable_run_id(env):
    cid = env.add("start_run", {"text": "x"})
    env.sql("UPDATE core.commands SET created_at = '2026-11-04 12:00:00.501999+00' WHERE id = %s", (cid,))
    await env.pump().run_once()
    ms = (dt.datetime(2026, 11, 4, 12, 0, 0, 501999, tzinfo=dt.UTC) - dt.datetime(1970, 1, 1, tzinfo=dt.UTC)) // dt.timedelta(
        milliseconds=1)
    assert env.settled(cid)[1]["run_id"] == ids.run_id_for_command(cid, ms)


async def test_a_start_run_applied_again_finds_its_run_and_appends_nothing_more(env):
    cid = env.add("start_run", {"text": "x", "reply_to": REPLY})
    pump = env.pump()
    await pump.run_once()
    first = env.settled(cid)[1]
    env.sql("UPDATE core.commands SET status = 'new', result = NULL, done_at = NULL WHERE id = %s", (cid,))
    await pump.run_once()
    again = env.settled(cid)[1]
    assert (again["code"], again["run_id"]) == ("already", first["run_id"])
    assert len(env.runs()) == 1 and len(env.events(first["run_id"])) == 1 and env.notices() == []


async def test_start_run_in_an_unknown_project_is_rejected_with_a_notice(env):
    cid = env.add("start_run", {"text": "x", "project_id": "nope", "reply_to": REPLY})
    await env.pump().run_once()
    status, result, *_ = env.settled(cid)
    assert (status, result["code"], result["message"]) == ("rejected", "not_found", 'No project "nope".')
    (key, kind, side, consumer, run, payload), = env.notices()
    assert (key, kind, side, consumer, run) == (f"cmd:{cid}", "tg.send", "L1", "gateway", None)
    assert payload == {"chat_id": 42, "text": '⚠️ No project "nope".', "buttons": []}
    assert env.runs() == []


async def test_only_registered_kinds_are_applied_and_in_id_order(env):
    other = env.add("ingest", {"inbox_path": "x"})
    first, second = env.add("start_run", {"text": "one"}), env.add("start_run", {"text": "two"})
    pump = env.pump()
    assert await pump.run_once() == 2
    assert env.settled(other)[0] == "new" and env.settled(first)[0] == env.settled(second)[0] == "done"
    assert [r[0] for r in env.sql("SELECT title FROM core.runs ORDER BY created_at, id")] == ["one", "two"]
    assert await pump.run_once() == 0


async def test_the_dedupe_key_of_a_command_is_unique(env):
    env.add("start_run", {"text": "x"}, key="tg:42:9")
    with pytest.raises(psycopg.errors.UniqueViolation):
        env.add("start_run", {"text": "y"}, key="tg:42:9")


async def test_an_invalid_payload_is_rejected_and_the_pump_goes_on(env):
    bad = env.add("start_run", {"text": "hi", "tier": "T9", "reply_to": REPLY})
    good = env.add("start_run", {"text": "ok"})
    assert await env.pump().run_once() == 2
    status, result, *_ = env.settled(bad)
    assert (status, result["code"], result["message"]) == ("rejected", "invalid_payload", "The request was malformed (tier).")
    assert env.settled(good)[0] == "done"
    assert env.notices()[0][5]["text"] == "⚠️ The request was malformed (tier)."


async def test_a_payload_with_a_600_character_key_is_rejected_and_does_not_block_the_next_command(env):
    bad = env.add("start_run", {"text": "hi", "k" * 600: 1, "reply_to": REPLY})
    good = env.add("start_run", {"text": "ok"})
    assert await env.pump().run_once() == 2
    status, result, *_ = env.settled(bad)
    assert (status, result["code"]) == ("rejected", "invalid_payload") and len(result["message"]) <= 500
    assert env.settled(good)[0] == "done"


async def test_a_failing_handler_is_rolled_back_to_its_savepoint_and_the_rejection_is_committed(env, monkeypatch):
    async def handler(ctx, conn, row):
        await conn.execute("INSERT INTO core.projects (id, title) VALUES ('leak', 'Leak')")
        raise RuntimeError("boom")
    monkeypatch.setitem(commands._HANDLERS, "ingest", (handler, None))
    cid = env.add("ingest", {"reply_to": REPLY})
    await env.pump().run_once()
    status, result, *_ = env.settled(cid)
    assert (status, result["code"], result["message"]) == ("rejected", "internal_error", "RuntimeError: boom")
    assert env.sql("SELECT count(*) FROM core.projects WHERE id = 'leak'") == [(0,)]
    assert env.notices()[0][5]["text"] == f"⚠️ Something went wrong applying this command (command {cid}); it is logged."


async def test_a_lost_connection_before_the_commit_leaves_the_command_new_with_nothing_applied(env, monkeypatch):
    async def handler(ctx, conn, row):
        await conn.execute("INSERT INTO core.projects (id, title) VALUES ('leak', 'Leak')")
        await conn.execute("SELECT pg_terminate_backend(pg_backend_pid())")
    monkeypatch.setitem(commands._HANDLERS, "ingest", (handler, None))
    cid = env.add("ingest", {"reply_to": REPLY})
    with pytest.raises(psycopg.OperationalError):
        await env.pump().run_once()
    assert env.settled(cid)[0] == "new" and env.notices() == []
    assert env.sql("SELECT count(*) FROM core.projects WHERE id = 'leak'") == [(0,)]


async def test_a_second_pump_cannot_take_the_lock_until_the_first_closes(env):
    first = env.pump()
    await first.run_once()
    with pytest.raises(PumpLockUnavailable):
        await env.pump().run_once()
    await first.close()
    assert await env.pump().run_once() == 0


async def test_nudges_run_after_the_commit_and_their_failures_leave_the_command_settled(env, monkeypatch, caplog):
    seen = []

    async def handler(ctx, conn, row):
        async def check(sub):
            seen.append(env.settled(row.id)[0])                # read from another connection: the commit has happened

        async def fails(sub):
            raise RuntimeError("nudge failed")
        return Applied(CommandResult(ok=True, code="applied", message="ok"), (check, fails, check))
    monkeypatch.setitem(commands._HANDLERS, "ingest", (handler, None))
    cid = env.add("ingest", {})
    with caplog.at_level(logging.ERROR, logger="ds_agents.engine"):
        await env.pump().run_once()
    assert seen == ["done", "done"] and env.settled(cid)[0] == "done"
    assert any(f"command {cid}" in r.getMessage() for r in caplog.records)


async def test_a_hanging_reconcile_times_out_and_the_command_stays_done(env, monkeypatch):
    monkeypatch.setattr(commands, "NUDGE_TIMEOUT_S", 0.1)
    env.substrate.hang = True
    cid = env.add("start_run", {"text": "x"})
    await env.pump().run_once()
    assert env.settled(cid)[0] == "done" and env.substrate.reconciled == []


# cancel and continue through the pump ----------------------------------------


def last_notice(env):
    return env.notices()[-1][5]["text"]


async def test_cancel_drain_with_a_live_attempt_says_the_steps_finish_and_nudges_nothing(env):
    run = env.add_run(1)
    env.add_attempt(run)
    cid = env.add("cancel", {"run_ref": run, "mode": "drain", "reply_to": REPLY}, run=run, key="cb:q1")
    await env.pump().run_once()
    status, result, *_ = env.settled(cid)
    assert (status, result["code"], result["run_id"]) == ("done", "applied", run)
    assert env.sql("SELECT status, drain_requested FROM core.runs WHERE id = %s", (run,)) == [("draining", True)]
    assert last_notice(env) == (f"⏹ Cancelling {TITLE} (…000001): the running steps finish, then it stops. State is kept; "
                                "/continue …000001 resumes it.")
    assert env.notices()[-1][:5] == (f"cmd:{cid}", "tg.send", "L1", "gateway", run)
    assert env.substrate.cancelled == []


async def test_cancel_now_nudges_cancel_step_for_each_live_attempt(env):
    run = env.add_run(1)
    refs = [env.add_attempt(run, "s1"), env.add_attempt(run, "s2")]
    env.add("cancel", {"run_ref": "…000001", "mode": "now", "reply_to": REPLY})
    await env.pump().run_once()
    assert env.substrate.cancelled == [(refs[0], "owner"), (refs[1], "owner")]
    assert last_notice(env).startswith(f"⏹ Stopping {TITLE} (…000001) now:")
    assert [e[0] for e in env.events(run)] == ["run.draining"] and env.events(run)[0][2]["mode"] == "now"


async def test_cancel_of_a_run_with_nothing_running_cancels_it_at_once(env):
    run = env.add_run(1)
    env.add("cancel", {"run_ref": run, "reply_to": REPLY})
    await env.pump().run_once()
    assert env.sql("SELECT status FROM core.runs WHERE id = %s", (run,)) == [("cancelled",)]
    assert last_notice(env) == f"⏹ Cancelled {TITLE} (…000001). State is kept; /continue …000001 resumes it."
    assert [e[0] for e in env.events(run)] == ["run.draining", "run.cancelled"]
    assert {e[1] for e in env.events(run)} == {"owner:42"}


async def test_cancel_without_reply_to_sends_no_notice(env):
    run = env.add_run(1)
    env.add("cancel", {"run_ref": run})
    await env.pump().run_once()
    assert env.notices() == []


async def test_cancel_without_a_ref_takes_the_single_cancellable_run(env):
    run = env.add_run(1)
    env.add_run(2, "completed")
    env.add("cancel", {"reply_to": REPLY})
    await env.pump().run_once()
    assert env.sql("SELECT status FROM core.runs WHERE id = %s", (run,)) == [("cancelled",)]


async def test_cancel_with_no_run_and_no_ref_is_not_found(env):
    env.add_run(1, "completed")
    cid = env.add("cancel", {"reply_to": REPLY})
    await env.pump().run_once()
    status, result, *_ = env.settled(cid)
    assert (status, result["code"], result["message"]) == ("rejected", "not_found", "No run to cancel.")
    assert last_notice(env) == "⚠️ No run to cancel."


async def test_cancel_without_a_ref_and_several_runs_lists_up_to_five(env):
    for n in range(1, 8):
        env.add_run(n, title=f"run number {n}")
    cid = env.add("cancel", {"reply_to": REPLY})
    await env.pump().run_once()
    status, result, *_ = env.settled(cid)
    assert (status, result["code"]) == ("rejected", "ambiguous") and len(result["candidates"]) == 5
    lines = result["message"].split("\n")
    assert lines[0] == "Several runs match; name one:" and len(lines) == 6
    assert all(line.startswith("…") and "run number" in line for line in lines[1:])


async def test_cancel_with_a_ref_that_matches_two_runs_is_ambiguous(env):
    one, two = "run_01JC0000000000000000AAAAAA", "run_01JD0000000000000000AAAAAA"
    for rid in (one, two):
        env.sql("INSERT INTO core.runs (id, project_id, tier, status, title, request, origin, data_policy, engines_profile) "
                "VALUES (%s, 'chat', 'T0', 'running', 'twin', '{}', 'telegram', 'redacted', 'free-proxy')", (rid,))
    cid = env.add("cancel", {"run_ref": "aaaaaa", "reply_to": REPLY})
    await env.pump().run_once()
    result = env.settled(cid)[1]
    assert result["code"] == "ambiguous" and sorted(result["candidates"]) == [one, two]
    cid = env.add("cancel", {"run_ref": two})
    await env.pumps[0].run_once()
    assert env.settled(cid)[1]["code"] == "applied" and env.settled(cid)[1]["run_id"] == two


@pytest.mark.parametrize("ref", ["…000001", "...000001", "000001", "  …000001 ", "run_01JC0000000000000000000001"])
async def test_a_ref_resolves_in_every_form_the_bot_shows(env, ref):
    run = env.add_run(1)
    env.add_run(2)
    env.add("cancel", {"run_ref": ref})
    await env.pump().run_once()
    assert env.sql("SELECT id, status FROM core.runs ORDER BY id") == [(run, "cancelled"), (run_id(2), "running")]


async def test_a_ref_that_matches_nothing_is_not_found_and_quotes_it(env):
    env.add_run(1)
    cid = env.add("cancel", {"run_ref": "zzzzzz", "reply_to": REPLY})
    await env.pump().run_once()
    assert env.settled(cid)[1]["message"] == 'No run matches "zzzzzz".'


async def test_cancel_of_a_finished_run_is_invalid_state(env):
    run = env.add_run(1, "completed")
    cid = env.add("cancel", {"run_ref": run, "reply_to": REPLY})
    await env.pump().run_once()
    status, result, *_ = env.settled(cid)
    assert (status, result["code"]) == ("rejected", "invalid_state")
    assert last_notice(env) == f"⚠️ {TITLE} (…000001) is done; it cannot be cancelled."


async def test_cancel_again_says_it_is_already_cancelling_or_cancelled(env):
    run = env.add_run(1)
    env.add_attempt(run)
    env.add("cancel", {"run_ref": run, "reply_to": REPLY})
    env.add("cancel", {"run_ref": run, "reply_to": REPLY})
    await env.pump().run_once()
    assert last_notice(env) == f"⏹ {TITLE} (…000001) is already cancelling. /cancel …000001 now stops it at the next call."
    env.sql("UPDATE core.step_attempts SET status = 'cancelled' WHERE run_id = %s", (run,))
    env.sql("UPDATE core.runs SET status = 'cancelled' WHERE id = %s", (run,))
    env.add("cancel", {"run_ref": run, "reply_to": REPLY})
    await env.pumps[0].run_once()
    assert last_notice(env) == f"⏹ {TITLE} (…000001) is already cancelled."


async def test_continue_resumes_a_cancelled_run_and_reconciles_it(env):
    run = env.add_run(1)
    env.add("cancel", {"run_ref": run})
    env.add("continue", {"run_ref": run, "reply_to": REPLY})
    await env.pump().run_once()
    assert env.sql("SELECT status, drain_requested FROM core.runs WHERE id = %s", (run,)) == [("created", False)]
    assert last_notice(env) == f"▶ Resuming {TITLE} (…000001)."
    assert env.substrate.reconciled == [run]


async def test_continue_without_a_ref_takes_the_single_paused_run(env):
    run = env.add_run(1, "paused")
    env.add("continue", {})
    await env.pump().run_once()
    assert env.sql("SELECT status FROM core.runs WHERE id = %s", (run,)) == [("running",)]


async def test_continue_of_a_running_run_is_already_and_still_reconciles(env):
    run = env.add_run(1)
    env.add("continue", {"run_ref": run, "reply_to": REPLY})
    await env.pump().run_once()
    assert last_notice(env) == f"▶ {TITLE} (…000001) is already running."
    assert env.substrate.reconciled == [run]


async def test_continue_of_a_draining_run_is_invalid_state_and_reconciles_nothing(env):
    run = env.add_run(1, "draining")
    cid = env.add("continue", {"run_ref": run, "reply_to": REPLY})
    await env.pump().run_once()
    assert env.settled(cid)[1]["code"] == "invalid_state" and env.substrate.reconciled == []
    assert last_notice(env) == f"⚠️ {TITLE} (…000001) is cancelling; it cannot be resumed."


# the cancel sweep (§4.4 step 4) ----------------------------------------


async def test_the_sweep_cancels_the_live_attempts_of_a_draining_run_with_mode_now_at_every_tick(env):
    run = env.add_run(1, "draining")
    ref = env.add_attempt(run)
    env.event(run, "run.draining", {"status": "draining", "reason": "owner", "mode": "now"})
    env.substrate.marks = False                     # the cancel has not taken effect yet: the attempt stays live
    pump = env.pump()
    await pump.run_once()
    await pump.run_once()
    assert env.substrate.cancelled == [(ref, "owner"), (ref, "owner")]
    env.substrate.marks = True
    await pump.run_once()                           # this one takes: the attempt is no longer live
    await pump.run_once()
    assert env.substrate.cancelled == [(ref, "owner")] * 3


async def test_the_sweep_leaves_a_drain_alone_and_follows_the_latest_event(env):
    drain, now = env.add_run(1, "draining"), env.add_run(2, "draining")
    env.add_attempt(drain)
    env.event(drain, "run.draining", {"status": "draining", "reason": "owner", "mode": "drain"})
    ref = env.add_attempt(now)
    env.event(now, "run.draining", {"status": "draining", "reason": "owner", "mode": "drain"})
    env.event(now, "run.draining", {"status": "draining", "reason": "owner", "mode": "now"})
    await env.pump().run_once()
    assert env.substrate.cancelled == [(ref, "owner")]


async def test_the_sweep_skips_runs_that_are_not_draining_and_attempts_that_are_not_live(env):
    done = env.add_run(1, "cancelled")
    env.add_attempt(done)
    env.event(done, "run.draining", {"status": "draining", "reason": "owner", "mode": "now"})
    run = env.add_run(2, "draining")
    env.add_attempt(run, status="succeeded")
    env.event(run, "run.draining", {"status": "draining", "reason": "owner", "mode": "now"})
    await env.pump().run_once()
    assert env.substrate.cancelled == []


async def test_a_failing_cancel_step_in_the_sweep_is_logged_and_the_pump_goes_on(env, caplog):
    run = env.add_run(1, "draining")
    env.add_attempt(run)
    env.event(run, "run.draining", {"status": "draining", "reason": "owner", "mode": "now"})
    env.substrate.fail = RuntimeError("substrate down")
    with caplog.at_level(logging.ERROR, logger="ds_agents.engine"):
        assert await env.pump().run_once() == 0
    assert any(run in r.getMessage() for r in caplog.records)


def test_handler_for_names_the_holder_of_a_kind_or_none():
    assert "handler_for" in commands.__all__ and commands.handler_for("cancel") is commands._HANDLERS["cancel"][0]
    assert commands.handler_for("no_such_kind") is None


def test_reconcile_nudge_is_a_public_export():
    assert "reconcile_nudge" in commands.__all__ and commands.reconcile_nudge is commands._reconcile_nudge
