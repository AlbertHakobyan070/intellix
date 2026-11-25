"""The cards of the gates and questions a resumable cancel keeps open (M3a-D29; L-154, L-155): `gates.close_kept` edits each to
a closed form once per cancel and `gates.reopen_kept` gives back the buttons of exactly those at `/continue`; neither changes a
row. Hermetic: `Conn` interprets exactly the statements the two functions run (any other statement fails the test, so neither
writes a gate or question row); the `pg` proof is in tests/engine/test_questions.py."""
import datetime as dt

import pytest

from ds_agents.engine import gates
from tests.gateway.test_gate_cards import RUN, samples

STEP = "viz.chart.plot"
QID, OTHER_Q, GID, NO_CARD = "q_" + "A" * 26, "q_" + "B" * 26, "gate_" + "C" * 26, "gate_" + "D" * 26
BATCH, OTHER_BATCH = "b_" + "A" * 26, "b_" + "B" * 26
DEADLINE = dt.datetime(2026, 11, 24, 12, 0, tzinfo=dt.UTC)
OPTIONS = [{"id": o, "label": o.title()} for o in ("retry", "skip", "abort")]


class _Cursor:
    def __init__(self, rows):
        self._rows = rows

    async def fetchone(self):
        return self._rows[0] if self._rows else None

    async def fetchall(self):
        return list(self._rows)


def _question(qid, batch, status="open"):
    return (qid, batch, RUN, STEP, f"Step {STEP} failed (error). Retry, skip or abort?", OPTIONS, "abort", "Default: abort",
            status, None if status == "open" else {"option": "skip", "value": "skip"}, DEADLINE, None, None)


class Conn:
    def __init__(self, *, chat=True):
        self.chat = {"chat_id": 42, "message_id": 9} if chat else None
        payload = samples()["review"][0].model_dump(mode="json")
        step = "stats.ab_test.fit"
        self.gates = [(GID, RUN, 2, step, "review", "open", payload, "a" * 64, "approve", None, None, DEADLINE, None),
                      (NO_CARD, RUN, 2, step, "review", "open", payload, "b" * 64, "approve", None, None, None, None)]
        self.questions = [_question(QID, BATCH), _question(OTHER_Q, OTHER_BATCH, "answered")]
        self.outbox: list[tuple[str, str, str | None, dict]] = [(f"{RUN}:gate:1", "tg.send", GID, {}),
                                                                 (f"{RUN}:question:2", "tg.send", None, {})]
        self.statements: list[str] = []

    def keys(self):
        return [o[0] for o in self.outbox]

    def added(self, since):
        return self.outbox[since:]

    async def execute(self, sql, params=()):
        self.statements.append(sql)
        if sql.startswith("SELECT request -> 'reply_to' FROM core.runs"):
            return _Cursor([(self.chat,)])
        if "FROM core.gates g" in sql:
            sent = {o[2] for o in self.outbox if o[1] == "tg.send"}
            return _Cursor([g for g in self.gates if g[1] == params[0] and g[5] == "open" and g[0] in sent])
        if sql.startswith("SELECT starts_with(dedupe_key"):
            first, hide, unhide = params
            found = [k for k in self.keys() if k.startswith((hide, unhide))]
            return _Cursor([(found[-1].startswith(first),)] if found else [])
        if sql.startswith("SELECT batch_id, id, question, ask, step_id FROM core.questions"):
            batches = {q[1] for q in self.questions if q[2] == params[0] and q[8] == "open"}
            return _Cursor(sorted((q[1], q[0], q[4], q[12], q[3]) for q in self.questions if q[1] in batches))
        if "FROM core.questions WHERE batch_id = %s ORDER BY id" in sql:                     # questions.restore_card
            return _Cursor(sorted(q for q in self.questions if q[1] == params[0]))
        if sql.startswith("SELECT current_revision FROM core.runs"):
            return _Cursor([(2,)])
        if "core.plan_revisions" in sql:                                                    # questions._step_title
            return _Cursor([])
        if sql.startswith("SELECT data_policy FROM core.runs"):
            return _Cursor([("redacted",)])
        if sql.startswith("INSERT INTO core.outbox"):
            key, kind, _run, gate, payload = params
            if key in self.keys():
                return _Cursor([])
            self.outbox.append((key, kind, gate, payload.obj))
            return _Cursor([(len(self.outbox),)])
        raise AssertionError(f"Conn does not know this statement: {sql}")


def _buttons(payload):
    return payload.get("buttons")


async def test_a_resumable_cancel_closes_each_open_card_once_and_changes_no_row():
    conn = Conn()
    assert await gates.close_kept(conn, RUN, 7) == 2
    (gate_key, _, gate_id, gate_edit), (q_key, _, _, q_edit) = conn.added(2)
    assert (gate_key, gate_id, q_key) == (f"{RUN}:hide:{GID}:cancelled:7", GID, f"{RUN}:hide:{QID}:cancelled:7")
    assert {o[1] for o in conn.added(2)} == {"tg.edit"}
    assert not _buttons(gate_edit) and not _buttons(q_edit)                            # closed: no buttons
    assert gates.KEPT_NOTE in gate_edit["text"] and gates.KEPT_NOTE in q_edit["text"]
    assert q_edit["target"] == {"kind": "question", "batch_id": BATCH}
    # the gate with no card and the settled batch are not edited
    assert not any(NO_CARD in k or OTHER_Q in k for k in conn.keys())
    assert await gates.close_kept(conn, RUN, 7) == 0 and len(conn.outbox) == 4            # the same cancel: at most once
    assert not any(s.lstrip().upper().startswith(("UPDATE", "DELETE")) for s in conn.statements)


async def test_continue_gives_back_the_buttons_of_the_cards_that_cancel_closed():
    conn = Conn()
    await gates.close_kept(conn, RUN, 7)
    assert await gates.reopen_kept(conn, RUN, 8) == 2
    (gate_key, _, gate_id, gate_edit), (q_key, _, _, q_edit) = conn.added(4)
    assert (gate_key, gate_id, q_key) == (f"{RUN}:unhide:{GID}:resumed:8", GID, f"{RUN}:unhide:{QID}:resumed:8")
    assert _buttons(gate_edit) and _buttons(q_edit)
    assert await gates.reopen_kept(conn, RUN, 9) == 0 and len(conn.outbox) == 6           # nothing is closed any more
    # a second cancel and /continue: fresh keys, so both edits are sent again
    assert await gates.close_kept(conn, RUN, 10) == 2 and await gates.reopen_kept(conn, RUN, 11) == 2
    assert conn.keys()[-4:] == [f"{RUN}:hide:{GID}:cancelled:10", f"{RUN}:hide:{QID}:cancelled:10",
                                f"{RUN}:unhide:{GID}:resumed:11", f"{RUN}:unhide:{QID}:resumed:11"]


async def test_a_card_the_plan_already_hid_stays_as_it_is():
    conn = Conn()
    conn.outbox += [(f"{RUN}:hide:{QID}:2", "tg.edit", None, {}), (f"{RUN}:hide:{GID}:2", "tg.edit", GID, {})]
    assert await gates.close_kept(conn, RUN, 7) == 0
    assert await gates.reopen_kept(conn, RUN, 8) == 0 and len(conn.outbox) == 4


@pytest.mark.parametrize("call", ["close_kept", "reopen_kept"])
async def test_a_run_with_no_chat_has_no_card_to_edit(call):
    conn = Conn(chat=False)
    assert await getattr(gates, call)(conn, RUN, 7) == 0
    assert len(conn.outbox) == 2 and len(conn.statements) == 1
