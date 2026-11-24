"""Owner questions: batches, answers, timeouts and cancellation (docs/contracts/M3b.md §9; M3b-D25, D26; M3a-D48, L-37).

Contract:
- Every function runs on the caller's connection and commits nothing. `open_batch` and `cancel_where` run in the driver's fenced
  transaction, `expire_due` on the driver's tick, `handle_answer` (the pump's `answer` command) in the pump's transaction, which
  takes the run-row lock first, as `gates.handle_gate_decision` does.
- Ids are slot hashes (`state.question_id`); `batch_id(run, slot)` is `"b_" + _ulid_shaped(f"{run}|{slot}")`. A re-drive inserts
  nothing twice: `INSERT ... ON CONFLICT (id) DO NOTHING`, and the events and the card run only for rows that were inserted. The
  card's dedupe key is `<run_id>:question:<first new seq>`, a settlement's is `<run_id>:notice:<seq>` (M2a §6.1).
- An item's reply name is the `name` of a text that starts `name: ` (`gate_cards.item_name`), else its 1-based position in the
  batch, items ordered by id (the order every card of the batch uses). A free-text item (no options) stores its default as text,
  read as JSON when it decodes and as the text otherwise; an item with options stores the option id.
- A question whose deadline passed and that has no default stays open ("No default: waiting for you" is on its card from the
  start). A parameter batch (no step, no owner attempt) defaults together: all its open
  questions, or none when one has no default.
- Only the owner answers: a `cli` or `system` command is `invalid_payload`. `answered_by` is `owner:<id>`, also for
  "Use defaults".
- A cancelled card's note (the lead's security fix of 2026-11-17, round 5, ruling 1; M4b §8): `shown_reason(conn, run_id,
  reason)` is `reason` for a `cloud_ok` run and, under `local_only` and `redacted`, the sentence `The details stay on the PC
  under <policy>: open the run in the console or the logs.`, because a cancel reason is a failed run's `<reason>: <message>` or
  an attempt's `error.message` and can quote a data value. A run with no row reads as `local_only` (it fails closed). The cost:
  under those two policies a benign reason ("run ended") is replaced by the sentence too. `cancel_where` and `gates._cancel`
  put its first 100 characters on the card; the `question.cancelled` and `gate.cancelled` events keep `reason[:140]` for the
  console under every policy.
"""
from __future__ import annotations

import json
import math
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from psycopg.types.json import Jsonb

from ds_agents.engine.commands import Applied, CommandRow, PumpContext, register_handler
from ds_agents.engine.lifecycle import event_actor
from ds_agents.engine.program import QuestionAnswer, QuestionBatch, QuestionItem
from ds_agents.engine.state import _ulid_shaped, question_id
from ds_agents.events.append import append_event
from ds_agents.gateway import gate_cards
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import AnswerCommand, CommandResult, TgRef

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.engine.actions import AskOwner
    from ds_agents.plan.compiler import ParamQuestion
    from ds_agents.plan.ir import Json

__all__ = ["answers_of", "batch_id", "cancel_where", "chat_of", "default_value", "expire_due", "handle_answer", "lock_run",
           "open_batch", "open_params", "question_id", "questions_for", "restore_card", "shown_reason"]

ORCHESTRATOR = "service:orchestrator"
_COLUMNS = ("id, batch_id, run_id, step_id, question, options, default_option, consequence, status, answer, deadline_at, "
            "owner_attempt")
_DETAILS_KEPT = "The details stay on the PC under {policy}: open the run in the console or the logs."     # the problem card's


def batch_id(run_id: str, slot: str) -> str:
    return "b_" + _ulid_shaped(f"{run_id}|{slot}")


def questions_for(action: AskOwner, timeout_s: int) -> QuestionBatch:
    """The one-question batch of an `AskOwner`: its batch id is its question id's hash under the `b_` prefix."""
    item = QuestionItem(question_id=action.question_id, text=action.prompt, options=tuple(action.options),
                        default_option=action.default, consequence=f"Default: {action.default}")
    return QuestionBatch(batch_id="b_" + action.question_id.removeprefix("q_"), items=(item,), timeout_s=timeout_s)


def default_value(options: Sequence[str], default_option: str) -> Json:
    """What a default answers: the option id, or for a free-text question its JSON decoded, else the text as typed (the rule of
    a `name=value` reply, `gate_cards.parse_assignments`)."""
    if options:
        return default_option
    try:
        return json.loads(default_option, parse_constant=_no_constant, parse_float=_finite)
    except ValueError:
        return default_option


def _no_constant(name: str) -> Json:
    raise ValueError(f"{name} is not JSON")


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):        # 1e999 overflows to inf
        raise ValueError(f"{text} is not finite")
    return value


class _Row:
    __slots__ = ("answer", "batch_id", "consequence", "default_option", "deadline_at", "id", "options", "owner_attempt",
                 "question", "run_id", "status", "step_id")

    def __init__(self, values: tuple) -> None:
        (self.id, self.batch_id, self.run_id, self.step_id, self.question, options, self.default_option, self.consequence,
         self.status, self.answer, self.deadline_at, self.owner_attempt) = values
        self.options = tuple(o["id"] for o in options)

    def item(self) -> QuestionItem:
        return QuestionItem(self.id, self.question, self.options, self.default_option, self.consequence)

    def settled(self) -> QuestionAnswer | None:
        if self.status not in ("answered", "defaulted"):
            return None
        return QuestionAnswer(self.id, self.status, self.answer.get("option"), self.answer.get("value"))

    @property
    def is_param(self) -> bool:
        return self.step_id is None and self.owner_attempt is None


async def _batch(conn: AsyncConnection, batch: str, *, lock: bool = False) -> list[_Row]:
    cur = await conn.execute(f"SELECT {_COLUMNS} FROM core.questions WHERE batch_id = %s ORDER BY id"
                             + (" FOR UPDATE" if lock else ""), (batch,))
    return [_Row(values) for values in await cur.fetchall()]


async def lock_run(conn: AsyncConnection, run_id: str) -> None:
    """The run-row lock a pump transaction takes first (M3b-D21)."""
    await conn.execute("SELECT 1 FROM core.runs WHERE id = %s FOR NO KEY UPDATE", (run_id,))


async def chat_of(conn: AsyncConnection, run_id: str) -> TgRef | None:
    """The chat a run's cards go to: `run.request.reply_to`; None when the run has none (M3b-D29)."""
    cur = await conn.execute("SELECT request -> 'reply_to' FROM core.runs WHERE id = %s", (run_id,))
    row = await cur.fetchone()
    return None if row is None or row[0] is None else TgRef.model_validate(row[0])


async def _revision_of(conn: AsyncConnection, run_id: str) -> int | None:
    """The run's current plan revision (None before the first approval): the `rev` of a question card's header."""
    cur = await conn.execute("SELECT current_revision FROM core.runs WHERE id = %s", (run_id,))
    row = await cur.fetchone()
    return None if row is None else row[0]


async def _no_chat(conn: AsyncConnection, run_id: str) -> None:
    await append_event(conn, run_id, "service.degraded", actor=ORCHESTRATOR, level="warn",
                       data={"service": "gateway_cards", "reason": "gate_card_no_chat"})


def _answers(rows: Sequence[_Row]) -> list[QuestionAnswer]:
    return [a for r in rows if (a := r.settled()) is not None]


async def _edit_card(conn: AsyncConnection, run_id: str, rows: Sequence[_Row], seq: int) -> None:
    """Edit a batch's card after a settlement (`seq` is the last settlement event's)."""
    if await chat_of(conn, run_id) is None:
        return
    edit = gate_cards.question_settled_edit(rows[0].batch_id, [r.item() for r in rows], _answers(rows), run_id=run_id,
                                            revision=await _revision_of(conn, run_id), step_id=rows[0].step_id,
                                            console=gate_cards.console_configured())
    await enqueue_tg(conn, edit, dedupe_key=f"{run_id}:notice:{seq}", run_id=run_id)


# --- opening ------------------------------------------------------------------------------------------------------------------


async def open_batch(conn: AsyncConnection, *, run_id: str, batch: QuestionBatch, step_id: str | None,
                     owner_attempt: int | None, revision: int | None = None) -> list[str]:
    """Insert the batch's questions once; the ids of the rows this call inserted. One `question.asked` per inserted row and one
    card for the batch when any was inserted (§9.1)."""
    inserted: list[str] = []
    first_seq: int | None = None
    deadline: datetime | None = None
    for item in batch.items:
        options = [{"id": o, "label": o} for o in item.options]
        cur = await conn.execute(
            "INSERT INTO core.questions (id, batch_id, run_id, step_id, question, options, default_option, consequence, "
            "deadline_at, owner_attempt) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now() + make_interval(secs => %s::float8), %s) "
            "ON CONFLICT (id) DO NOTHING RETURNING deadline_at",
            (item.question_id, batch.batch_id, run_id, step_id, item.text, Jsonb(options), item.default_option,
             item.consequence, batch.timeout_s, owner_attempt))
        row = await cur.fetchone()
        if row is None:
            continue
        inserted.append(item.question_id)
        deadline = row[0]
        seq = await append_event(
            conn, run_id, "question.asked", actor=ORCHESTRATOR,
            data={"question_id": item.question_id, "batch_id": batch.batch_id, "owner_attempt": owner_attempt,
                  "default_option": item.default_option, "deadline_at": deadline.isoformat()})
        first_seq = seq if first_seq is None else first_seq
    if inserted:
        chat = await chat_of(conn, run_id)
        if chat is None:
            await _no_chat(conn, run_id)
        else:
            card = gate_cards.question_card(chat.chat_id, batch.batch_id, sorted(batch.items, key=lambda i: i.question_id),
                                            deadline_at=deadline, reply_to_message_id=chat.message_id, run_id=run_id,
                                            revision=revision if revision is not None else await _revision_of(conn, run_id),
                                            step_id=step_id, console=gate_cards.console_configured())
            await enqueue_tg(conn, card, dedupe_key=f"{run_id}:question:{first_seq}", run_id=run_id)
    return inserted


async def open_params(conn: AsyncConnection, run_id: str, questions: Sequence[ParamQuestion], *, revision: int,
                      timeout_s: int) -> list[str]:
    """The parameter questions of a `NeedsAnswers` as one batch; slots `<revision>:_run:params:<cookbook>:<param>`."""
    items = []
    for q in questions:
        default = None
        if q.has_default and (q.default is not None or not q.options):     # a null default of a free-text question is "null"
            default = str(q.default) if q.options else json.dumps(q.default)
        items.append(QuestionItem(
            question_id=question_id(run_id, f"{revision}:_run:params:{q.cookbook}:{q.param}"),
            text=f"{q.cookbook}.{q.param}: {q.prompt or 'Value for ' + q.param + ' (' + q.type + ')'}",
            options=q.options, default_option=default,
            consequence="" if default is None else f"Default: {default}"))
    batch = QuestionBatch(batch_id(run_id, f"{revision}:_run:params"), tuple(items), timeout_s)
    return await open_batch(conn, run_id=run_id, batch=batch, step_id=None, owner_attempt=None, revision=revision)


async def restore_card(conn: AsyncConnection, run_id: str, batch: str, dedupe_key: str) -> None:
    """Edit a batch's card back to its open form (it was hidden, its key returned)."""
    rows = await _batch(conn, batch)
    edit = gate_cards.question_settled_edit(batch, [r.item() for r in rows], _answers(rows), run_id=run_id,
                                            revision=await _revision_of(conn, run_id), step_id=rows[0].step_id if rows else None,
                                            console=gate_cards.console_configured())
    await enqueue_tg(conn, edit, dedupe_key=dedupe_key, run_id=run_id)


async def answers_of(conn: AsyncConnection, batch: str) -> dict[str, QuestionAnswer] | None:
    """The settled answers of a batch by question id; None while any question is open. A cancelled question is absent."""
    rows = await _batch(conn, batch)
    if not rows or any(r.status == "open" for r in rows):
        return None
    return {a.question_id: a for a in _answers(rows)}


# --- answering ----------------------------------------------------------------------------------------------------------------


def _bad(code: str, message: str, run_id: str | None = None) -> Applied:
    return Applied(CommandResult(ok=False, code=code, message=message[:500], run_id=run_id))


def _reconcile(run_id: str):
    async def nudge(substrate) -> None:
        await substrate.reconcile(run_id)
    return nudge


def _key_of(row: _Row, position: int) -> str:
    return gate_cards.item_name(row.item()) or str(position)


async def handle_answer(ctx: PumpContext, conn: AsyncConnection, row: CommandRow) -> Applied:
    cmd = AnswerCommand.model_validate(row.payload)
    if sum((cmd.option is not None, cmd.values is not None, cmd.use_defaults)) != 1:
        return _bad("invalid_payload", "Give exactly one of option, values and use_defaults.")
    cur = await conn.execute("SELECT run_id FROM core.questions WHERE batch_id = %s LIMIT 1", (cmd.batch_id,))
    found = await cur.fetchone()
    if found is None:
        return _bad("not_found", "No such question.")
    run_id = found[0]
    if row.actor.split(":", 1)[0] not in ("telegram", "console"):
        return _bad("invalid_payload", "Only the owner answers a question.", run_id)
    answered_by = event_actor(row.actor)
    await lock_run(conn, run_id)
    rows = await _batch(conn, cmd.batch_id, lock=True)

    todo: list[tuple[_Row, str | None, Json]] = []         # (row, option, value) still to write
    if cmd.option is not None:
        target = next((r for r in rows if r.id == cmd.question_id), None)
        if target is None:
            return _bad("not_found", "No such question.", run_id)
        if cmd.option not in target.options:
            return _bad("invalid_payload", f"{cmd.option!r} is not one of the options.", run_id)
        wanted = [(target, cmd.option, cmd.option)]
    elif cmd.values is not None:
        keys = {_key_of(r, n): r for n, r in enumerate(rows, 1)}
        wanted = []
        for name, value in cmd.values.items():
            target = keys.get(name)
            if target is None:
                return _bad("invalid_payload", f"No question named {name!r} in this batch.", run_id)
            if target.options:
                if value not in target.options:
                    return _bad("invalid_payload", f"{value!r} is not one of the options of {name}.", run_id)
                wanted.append((target, value, value))
            else:
                wanted.append((target, None, value))
    else:
        wanted = [(r, r.default_option, default_value(r.options, r.default_option)) for r in rows
                  if r.status == "open" and r.default_option is not None]
        if not wanted:
            if all(r.status == "answered" and r.default_option is not None
                   and r.answer == {"option": r.default_option, "value": default_value(r.options, r.default_option)}
                   for r in rows):
                return Applied(CommandResult(ok=True, code="already", message="Already settled.", run_id=run_id))
            return _bad("invalid_state", "Nothing left to default: the open questions have no default.", run_id)
    for target, option, value in wanted:
        if target.status == "open":
            todo.append((target, option, value))
        elif not (target.status == "answered" and target.answer == {"option": option, "value": value}):
            return _bad("invalid_state", f"That question is already {target.status}.", run_id)
    if not todo:
        return Applied(CommandResult(ok=True, code="already", message="Already answered.", run_id=run_id))
    last = 0
    for target, option, value in todo:
        answer = {"option": option, "value": value}
        await conn.execute("UPDATE core.questions SET status = 'answered', answer = %s, answered_by = %s, answered_at = now() "
                           "WHERE id = %s", (Jsonb(answer), answered_by, target.id))
        last = await append_event(conn, run_id, "question.answered", actor=answered_by,
                                  data={"question_id": target.id, "batch_id": cmd.batch_id, "option": option,
                                        "answered_by": answered_by})
        target.status, target.answer = "answered", answer
    await _edit_card(conn, run_id, rows, last)
    return Applied(CommandResult(ok=True, code="applied", message="Answer recorded.", run_id=run_id), (_reconcile(run_id),))


# --- timeouts and cancellation -----------------------------------------------------------------------------------------------


async def expire_due(conn: AsyncConnection, run_id: str) -> int:
    """Default the run's open questions whose deadline passed (§9.3); the number defaulted. In the driver's fenced transaction."""
    await lock_run(conn, run_id)
    cur = await conn.execute("SELECT DISTINCT batch_id FROM core.questions WHERE run_id = %s AND status = 'open' "
                             "AND deadline_at <= now() ORDER BY batch_id", (run_id,))
    count = 0
    for (batch,) in await cur.fetchall():
        rows = await _batch(conn, batch, lock=True)
        cur = await conn.execute("SELECT id FROM core.questions WHERE batch_id = %s AND status = 'open' AND deadline_at <= now()",
                                 (batch,))
        due = {i for (i,) in await cur.fetchall()}
        open_rows = [r for r in rows if r.id in due]
        if not open_rows or (open_rows[0].is_param and any(r.default_option is None for r in open_rows)):
            continue                                    # a parameter batch defaults together or not at all
        last = None
        for r in open_rows:
            if r.default_option is None:
                continue
            value = default_value(r.options, r.default_option)
            answer = {"option": r.default_option, "value": value}
            await conn.execute("UPDATE core.questions SET status = 'defaulted', answer = %s, answered_at = now() WHERE id = %s",
                               (Jsonb(answer), r.id))
            last = await append_event(conn, run_id, "question.defaulted", actor="system", level="warn",
                                      data={"question_id": r.id, "batch_id": batch, "option": r.default_option})
            r.status, r.answer = "defaulted", answer
            count += 1
        if last is not None:
            await _edit_card(conn, run_id, rows, last)
    return count


async def shown_reason(conn: AsyncConnection, run_id: str, reason: str) -> str:
    """What a cancelled card of the run shows for `reason`: the reason itself under `cloud_ok`, else where the details are."""
    row = await (await conn.execute("SELECT data_policy FROM core.runs WHERE id = %s", (run_id,))).fetchone()
    policy = "local_only" if row is None else row[0]                 # a run with no row fails closed
    return reason if policy == "cloud_ok" else _DETAILS_KEPT.format(policy=policy)


async def cancel_where(conn: AsyncConnection, run_id: str, reason: str, *, step_id: str | None = None,
                       attempt: int | None = None) -> int:
    """Cancel the run's open questions: those owned by `(step_id, attempt)`, or all of them when `attempt` is None."""
    await lock_run(conn, run_id)
    if attempt is None:
        cur = await conn.execute("SELECT batch_id FROM core.questions WHERE run_id = %s AND status = 'open' "
                                 "ORDER BY id FOR UPDATE", (run_id,))
    else:
        cur = await conn.execute("SELECT batch_id FROM core.questions WHERE run_id = %s AND status = 'open' AND step_id = %s "
                                 "AND owner_attempt = %s ORDER BY id FOR UPDATE", (run_id, step_id, attempt))
    batches = sorted({b for (b,) in await cur.fetchall()})
    count = 0
    chat = await chat_of(conn, run_id) if batches else None
    shown = await shown_reason(conn, run_id, reason) if chat is not None else ""         # once per cancel
    for batch in batches:
        rows = await _batch(conn, batch, lock=True)
        mine = [r for r in rows if r.status == "open"
                and (attempt is None or (r.step_id == step_id and r.owner_attempt == attempt))]
        last = None
        for r in mine:
            await conn.execute("UPDATE core.questions SET status = 'cancelled' WHERE id = %s", (r.id,))
            last = await append_event(conn, run_id, "question.cancelled", actor=ORCHESTRATOR,
                                      data={"question_id": r.id, "batch_id": batch, "reason": reason[:140]})
            count += 1
        if last is not None and chat is not None:
            edit = gate_cards.question_hidden_edit(batch, [r.item() for r in rows], note=f"Cancelled: {shown[:100]}",
                                                   run_id=run_id, revision=await _revision_of(conn, run_id),
                                                   step_id=rows[0].step_id, console=gate_cards.console_configured())
            await enqueue_tg(conn, edit, dedupe_key=f"{run_id}:notice:{last}", run_id=run_id)
    return count


register_handler("answer", handle_answer, AnswerCommand)
