"""The gateway's senders: the outbox consumer (docs/contracts/M2a.md §6.2-§6.4) and the card follower (§8.4).

Contract:
- ``OutboxConsumer``: ``recover()`` once at start (``core.outbox_recover``: rows a dead gateway left ``in_flight`` are sent
  again, at least once). ``run_once()`` takes up to 20 rows (``core.outbox_take``, 120 s lease) in a transaction of its own and
  sends them chat by chat, serially within a chat in id order, chats concurrently; each settlement is its own transaction.
  ``run()`` loops, woken by ``wake()`` (the ``outbox`` NOTIFY) or every ``poll_s``.
- ``tg.document`` (M4b §8): ``send_document`` (``send_photo`` when ``as_photo``) from ``workspace / published_path``, opened
  read-only, with ``read_timeout`` and ``write_timeout`` set to ``media_timeout_s()`` (``DSA_TELEGRAM_MEDIA_TIMEOUT_S``, default
  1800). A missing file, or a path that leaves the workspace through a link, settles ``dead`` with no retry, as a ``BadRequest``
  does; the Bot API's errors are sorted as for ``tg.send``. A track is recorded like a ``tg.send``'s.
- Owner only: a row for another chat is settled ``dead`` ``{"error": "refused: not the owner's chat"}`` and never sent.
- ``tg.send`` with ``track`` records a ``core.tg_messages`` row in the transaction that settles it ``done``, in a savepoint: a
  track the database refuses (an ``IntegrityError``) is logged and the row still settles ``done`` with ``track_error`` in its
  result, because Telegram already has the message. A payload that is not an object is ``dead``. ``tg.edit`` targets a
  message, or the newest live tracked message of its kind and the ids it names; a target not recorded yet defers the row 5 s while
  the row is under an hour old, then it is ``dead``. The edit follows ``edit_text`` (§6.4): a gone message gets ``gone_at`` and
  ``done`` ``{"gone": true}``.
- A problem card (``tg.send`` with ``track.kind`` ``problem``; the lead's security fix of 2026-11-17, ruling 2; M4b §8): its
  run's ``data_policy`` is read from ``core.runs`` at send time, the column the publisher reads. Under ``local_only`` or
  ``redacted`` a text of more than one line is sent as its first line (the glyph, title, ref and "failed.") and the line
  ``The details stay on the PC under <policy>: open the run in the console or the logs.``, with the same buttons, so the
  problem card carries no failure message (the last attempt's ``error.message``, which can quote a data value). A one-line
  card (paused), a ``cloud_ok`` run's card and every other tracked card (result, notice, gate) are sent unchanged. A run with
  no row fails closed: it is treated as ``local_only`` and an error is logged. The transform is deterministic, so a replay of
  the row sends the same text; the stored payload and the dedupe key stay as enqueued, and the render sha recorded in
  ``core.tg_messages`` is ``card_sha`` of the text actually sent. A ``tg.edit`` is sent as enqueued: the engine applies the
  same rule where it builds a cancelled gate's or question's card edit (``engine/questions.py`` ``shown_reason``, round 5,
  ruling 1), whose note is the cancel reason under ``cloud_ok`` only and this sentence otherwise.
- §6.3 sorts the Bot API call's errors only: ``RetryAfter`` defers the row and blocks its chat (``ChatGate``) for every row and
  card edit, for at most 86400 s; ``BadRequest``, ``Forbidden``, ``InvalidToken`` and any other exception are ``dead``;
  ``NetworkError`` and ``TimedOut`` retry after ``min(300, 5 * 3^(attempts-1))`` s. A database error propagates (the task ends
  the gateway).
- Card deep links (docs/contracts/M7.md §8.6, M7-D11): with ``console_url`` set, every ``tg.send`` and ``tg.edit`` of a card
  tracked as ``gate``, ``question``, ``result`` or ``problem`` that has no ``web_app`` button yet gets one row, a ``web_app``
  button to ``console_route``'s route through §6.3's builder: for an open ``question`` or ``gate`` card (a send, or an edit that
  still has buttons) the **first** row, named ``Answer in the form`` / ``Review in the form`` (M7 §32.5, ADR-0018 1.4); for
  ``result``, ``problem`` and a closed card's edit (no buttons) the last row, ``[Open in console]``. A send reads the ids from
  its track; an edit from its target, else from the tracked message's ``core.tg_messages`` row (the step always from the row).
  ``notice`` and progress cards get none. A card with no run id, or with an id that does not fit its pattern, is sent as its
  builder made it, with one warning: never a broken link. The row is added at send time only: the stored payload, the dedupe
  key and the render sha stay the builder's, so a redelivery builds the same keyboard.
- ``CardFollower``: one progress card per run whose ``request.reply_to.chat_id`` is the owner's, sent on the first fold that sees
  the run and recorded as ``tg_messages`` kind ``progress``; edited only when the render sha changes, at most once per 3 s
  (updates inside the window are coalesced into one edit at its end). Bot API errors never end it: ``RetryAfter`` blocks the
  chat, ``NetworkError``/``TimedOut`` back off per card, any other Bot API error drops the run until the next start. A run whose
  terminal render is shown is no longer followed (a new event follows it again); a gone card is never edited again (logged once).
  With ``widgets`` (M2a §16 Revision 1; ``DSA_TELEGRAM_WIDGETS=progress``) the card of a run above T0 is a status widget
  (``gateway/widgets.py``): same row, same triggers and window. A refused widget is the named degradation
  ``widgets_unavailable``: one log line, one notice to the owner, then text cards until the next start. The follower reads
  the run's ``data_policy`` with its row; under ``local_only`` or ``redacted`` (the lead's security fix of 2026-11-17, round
  4, ruling 3; M4b §8) a failed run's card and widget are rendered from a copy of the folded state whose error is the
  problem card's sentence, so neither shows ``run.failed``'s reason (``<reason>: <message>``); ``cloud_ok`` renders as before.
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import stat
import time
import warnings
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO
from urllib.parse import quote

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import ValidationError
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, ReplyParameters, WebAppInfo
from telegram.error import (
    BadRequest,
    EndPointNotFound,
    Forbidden,
    InvalidToken,
    NetworkError,
    RetryAfter,
    TelegramError,
    TimedOut,
)
from telegram.warnings import PTBDeprecationWarning

from ds_agents.config import paths
from ds_agents.engine.lifecycle import TERMINAL
from ds_agents.events.listen import read_events
from ds_agents.gateway import widgets
from ds_agents.gateway.cards import CardEvent, CardState, RunView, card_sha, fold, render_progress
from ds_agents.gateway.config import GatewayConfigError
from ds_agents.gateway.menu import deep_link
from ds_agents.payloads import Button, TgDocument, TgEdit, TgSend, cut_chars
from ds_agents.plan.ir import GATE_ID, RUN_ID
from ds_agents.redact import scrub_text

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool
    from telegram import Bot

__all__ = ["CardFollower", "ChatGate", "OutboxConsumer", "console_route", "edit_text", "markup", "retry_delay_s"]

log = logging.getLogger("ds_agents.gateway")

_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
_REFUSED = {"error": "refused: not the owner's chat"}
TAKE, LEASE_S, POLL_S, EDIT_WINDOW_S, TARGET_WAIT_S = 20, 120, 5.0, 3.0, 5
DEFAULT_MEDIA_TIMEOUT_S = 1800.0                        # F-06 (ARGUS's value)
MAX_DELAY_S = 86400                                     # outbox_settle refuses a longer delay (22023)


class OutsideWorkspace(OSError):
    """A document path that, with its links followed, is not under the workspace."""


class NotRegularFile(OSError):
    """A document path whose open descriptor is not a regular file (a FIFO, a device, a directory)."""


_DOC_FLAGS = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def open_published(real: str) -> BinaryIO:
    """`real` opened read-only without following a final link and without blocking on a FIFO (`O_NOFOLLOW | O_NONBLOCK` where
    `os` defines them), then checked with `fstat` on the open descriptor: only a regular file is returned (M4b Revision 10)."""
    fd = os.open(real, _DOC_FLAGS)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise NotRegularFile("not a regular file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _inside(real: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.normcase(real), os.path.normcase(root)]) == os.path.normcase(root)
    except ValueError:                                  # another drive
        return False


def media_timeout_s(env: Mapping[str, str] | None = None) -> float:
    """`DSA_TELEGRAM_MEDIA_TIMEOUT_S` (F-06; default 1800): how long an upload may take. A value that is not a positive finite
    number raises `GatewayConfigError` naming the variable."""
    raw = (os.environ if env is None else env).get("DSA_TELEGRAM_MEDIA_TIMEOUT_S", "").strip()
    if not raw:
        return DEFAULT_MEDIA_TIMEOUT_S
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and value > 0):
        raise GatewayConfigError("DSA_TELEGRAM_MEDIA_TIMEOUT_S must be a positive number of seconds")
    return value


def retry_delay_s(attempts: int) -> int:
    """§6.3: ``min(300, 5 * 3^(attempts-1))`` seconds."""
    return min(300, 5 * 3 ** max(attempts - 1, 0))


def _retry_after_s(err: RetryAfter) -> int:
    """Telegram's wait in whole seconds, at least 1 and at most ``MAX_DELAY_S``."""
    with warnings.catch_warnings():                     # PTB 22 warns that retry_after becomes a timedelta
        warnings.simplefilter("ignore", PTBDeprecationWarning)
        wait = err.retry_after
    seconds = wait.total_seconds() if isinstance(wait, timedelta) else float(wait)
    return min(MAX_DELAY_S, max(1, math.ceil(seconds)))


def _error(err: BaseException) -> dict[str, Any]:
    return {"error": {"type": type(err).__name__, "message": cut_chars(scrub_text(str(err)), 300)}}


def markup(buttons: tuple[tuple[Button, ...], ...]) -> InlineKeyboardMarkup | None:
    if not buttons:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(
        b.text, callback_data=b.callback_data, url=b.url, web_app=WebAppInfo(b.web_app_url) if b.web_app_url else None)
        for b in row] for row in buttons])


async def edit_text(bot: Bot, chat_id: int, message_id: int, text: str, buttons: tuple[tuple[Button, ...], ...]) -> bool:
    """§6.4 (ARGUS ``progress.edit_text``): True when the message shows the text ("message is not modified" included), False when
    it is gone; ``RetryAfter`` and every other error propagate."""
    try:
        await bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, reply_markup=markup(buttons),
                                    link_preview_options=_NO_PREVIEW)
    except BadRequest as err:
        reason = str(err).lower()
        if "message is not modified" in reason:
            return True
        if "message to edit not found" in reason or "message can't be edited" in reason:
            return False
        raise
    return True


class ChatGate:
    """A chat that answered ``RetryAfter`` waits that long for every row and card edit; other chats go on (§6.3)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock, self._until = clock, {}

    def block(self, chat_id: int, seconds: float) -> None:
        self._until[chat_id] = max(self._until.get(chat_id, 0.0), self._clock() + seconds)

    def wait_s(self, chat_id: int) -> float:
        """Seconds the chat is still blocked (0 when it is not)."""
        return max(0.0, self._until.get(chat_id, 0.0) - self._clock())


# --- card deep links (M7 §8.6) ----------------------------------------------------------------------------------------------

CONSOLE_BUTTON = "Open in console"
FORM_BUTTON = {"question": "Answer in the form", "gate": "Review in the form"}     # M7 §32.5: the first row of these cards
_RUN_ID, _GATE_ID = re.compile(RUN_ID), re.compile(GATE_ID)
_BATCH_ID = re.compile(r"^b_[0-9A-HJKMNP-TV-Z]{26}$")   # engine/questions.py's batch ids (api/models.py's BatchIdStr)
_ROUTED = frozenset({"gate", "question", "result", "problem"})


def console_route(kind: str | None, run_id: str | None, *, gate_id: str | None = None, batch_id: str | None = None,
                  step_id: str | None = None) -> str | None:
    """§8.6's table: the console route of a card of this tracked kind. None for a kind with no route (``notice``,
    ``progress``, untracked) and when the run id, or the gate or batch id the route needs, is missing or does not fit its
    pattern. A step id is quoted as one segment."""
    if kind not in _ROUTED or not (run_id and _RUN_ID.fullmatch(run_id)):
        return None
    run = f"/run/{run_id}"
    if kind == "gate":
        return f"{run}/gate/{gate_id}" if gate_id and _GATE_ID.fullmatch(gate_id) else None
    if kind == "question":
        return f"{run}/gate/{batch_id}" if batch_id and _BATCH_ID.fullmatch(batch_id) else None
    if kind == "problem" and step_id:
        return f"{run}/step/{quote(step_id, safe='')}"
    return run


def _has_web_app(buttons: tuple[tuple[Button, ...], ...]) -> bool:
    return any(b.web_app_url is not None for row in buttons for b in row)


# --- the outbox consumer ----------------------------------------------------------------------------------------------------

_TAKE = "SELECT * FROM core.outbox_take('gateway', %s, %s)"
_SETTLE = "SELECT core.outbox_settle(%s, %s, %s, %s)"
_TRACK = ("INSERT INTO core.tg_messages (chat_id, message_id, kind, run_id, gate_id, batch_id, step_id, revision, "
          "last_render_sha256, last_edit_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, now())")
_TARGET = ("SELECT m.chat_id, m.message_id, now() - %s::timestamptz < interval '1 hour' FROM (SELECT 1) AS one "
           "LEFT JOIN LATERAL (SELECT chat_id, message_id FROM core.tg_messages WHERE kind = %s AND gone_at IS NULL "
           "AND (%s::text IS NULL OR run_id = %s) AND (%s::text IS NULL OR gate_id = %s) AND (%s::text IS NULL OR batch_id = %s) "
           "ORDER BY created_at DESC, message_id DESC LIMIT 1) AS m ON true")
_EDITED = "UPDATE core.tg_messages SET last_render_sha256 = %s, last_edit_at = now() WHERE chat_id = %s AND message_id = %s"
_GONE = "UPDATE core.tg_messages SET gone_at = now() WHERE chat_id = %s AND message_id = %s AND gone_at IS NULL"
_POLICY = "SELECT data_policy FROM core.runs WHERE id = %s"
_DETAILS_KEPT = "The details stay on the PC under {policy}: open the run in the console or the logs."
_TRACKED = "SELECT kind, run_id, gate_id, batch_id, step_id FROM core.tg_messages WHERE chat_id = %s AND message_id = %s"


class OutboxConsumer:
    def __init__(self, pool: AsyncConnectionPool, bot: Bot, *, owner_id: int, gate: ChatGate, poll_s: float = POLL_S,
                 workspace: Path | None = None, media_timeout_s: float | None = None, console_url: str | None = None) -> None:
        self._console = console_url                      # M7 §8.6: None adds no row
        self._pool, self._bot, self._owner, self._gate, self._poll_s = pool, bot, owner_id, gate, poll_s
        self._workspace = workspace                      # None: paths().workspace when a document is sent
        # a bad DSA_TELEGRAM_MEDIA_TIMEOUT_S fails here, at startup (the parameter shadows the function: go through globals)
        self._media_timeout_s = media_timeout_s if media_timeout_s is not None else globals()["media_timeout_s"]()
        self._wake = asyncio.Event()
        self.counters = {"outbox_sent": 0, "outbox_deferred": 0, "outbox_dead": 0}

    def wake(self) -> None:
        self._wake.set()

    async def recover(self) -> int:
        async with self._pool.connection() as conn:
            return (await (await conn.execute("SELECT core.outbox_recover('gateway')")).fetchone())[0]

    async def run(self, stopping: asyncio.Event | None = None) -> None:
        """Loop until ``stopping`` is set (then ``wake()``): the batch in flight finishes first (§9.2 step 6)."""
        while stopping is None or not stopping.is_set():
            self._wake.clear()
            if await self.run_once() == TAKE:
                continue                                   # a full batch: more may be due
            try:
                await asyncio.wait_for(self._wake.wait(), self._poll_s)
            except TimeoutError:
                pass

    async def run_once(self) -> int:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(_TAKE, (TAKE, LEASE_S))
            rows = await cur.fetchall()
        chats: dict[int, list[dict]] = {}
        for row in rows:
            chats.setdefault(self._chat_of(row), []).append(row)
        async with asyncio.TaskGroup() as group:
            for chat_rows in chats.values():
                group.create_task(self._chat(chat_rows))
        return len(rows)

    def _chat_of(self, row: dict) -> int:
        payload = row["payload"] if isinstance(row["payload"], dict) else {}   # not an object: settled dead by _row (B-40)
        target = payload.get("target") if row["kind"] == "tg.edit" else None
        chat_id = target.get("chat_id") if isinstance(target, dict) else payload.get("chat_id")
        return chat_id if isinstance(chat_id, int) else self._owner     # an edit by kind lands in the owner's chat

    async def _chat(self, rows: list[dict]) -> None:
        for row in rows:                                   # serially, in id order (outbox_take returns them so)
            await self._row(row)

    async def _settle(self, row: dict, outcome: str, result: dict | None, delay_s: int = 0,
                      before: Callable[[AsyncConnection], Awaitable[dict | None]] | None = None) -> None:
        """One transaction: ``before`` (its writes, and the fields it adds to ``result``), then ``outbox_settle``. A row no
        longer in flight settles nothing and keeps none of ``before``'s writes."""
        settled = False
        async with self._pool.connection() as conn, conn.transaction():
            if before is not None:
                result = {**(result or {}), **(await before(conn) or {})}
            settled = (await (await conn.execute(_SETTLE, (row["id"], outcome, delay_s, Jsonb(result)))).fetchone())[0]
            if not settled:
                raise psycopg.Rollback()
        if not settled:
            log.error("outbox row %s was no longer in flight; its %s was not recorded", row["id"], outcome)
            return
        key = {"done": "outbox_sent", "defer": "outbox_deferred", "dead": "outbox_dead"}.get(outcome)
        if key:
            self.counters[key] += 1

    async def _row(self, row: dict) -> None:
        chat_id = self._chat_of(row)
        if (wait := self._gate.wait_s(chat_id)) > 0:
            await self._settle(row, "defer", row["result"], math.ceil(wait))
            return
        try:
            model = {"tg.send": TgSend, "tg.edit": TgEdit, "tg.document": TgDocument}[row["kind"]]
            message = model.model_validate(row["payload"])
        except (KeyError, ValidationError) as err:
            log.error("outbox row %s (%s) is not a valid chat message: %s", row["id"], row["kind"], type(err).__name__)
            await self._settle(row, "dead", _error(err))
            return
        if isinstance(message, TgSend):
            await self._send(row, message)
        elif isinstance(message, TgDocument):
            await self._send_document(row, message)
        else:
            await self._edit(row, message)

    def _linked(self, row: dict, buttons: tuple[tuple[Button, ...], ...], kind: str | None, run_id: str | None,
                gate_id: str | None, batch_id: str | None, step_id: str | None) -> tuple[tuple[Button, ...], ...]:
        """§8.6: ``buttons`` with the one console row, or as they are. An open ``question`` or ``gate`` card (a send, or an edit
        that still has buttons) gets it **first**, named ``Answer in the form`` / ``Review in the form`` (M7 §32.5); ``result``,
        ``problem`` and a closed card (an edit with no buttons: settled, cancelled, hidden) get ``[Open in console]`` last.
        What is sent only: the payload and the render sha keep the builder's buttons."""
        if self._console is None or kind not in _ROUTED or _has_web_app(buttons):
            return buttons
        route = console_route(kind, run_id, gate_id=gate_id, batch_id=batch_id, step_id=step_id)
        if route is None:
            log.warning("outbox row %s gets no console link: its %s card has no run id or an id that does not fit its pattern",
                        row["id"], kind)
            return buttons
        # ponytail: an edit of a batch whose open items are all free text without a default has no buttons either, so it gets
        # the neutral row (same link, other name); exact needs the batch's open count on TgEdit (payloads.py, not UX-2's)
        if kind in FORM_BUTTON and (row["kind"] == "tg.send" or buttons):
            return ((Button(text=FORM_BUTTON[kind], web_app_url=deep_link(self._console, route)),), *buttons)
        return (*buttons, (Button(text=CONSOLE_BUTTON, web_app_url=deep_link(self._console, route)),))

    async def _send(self, row: dict, msg: TgSend) -> None:
        if msg.chat_id != self._owner:
            log.error("outbox row %s refused: chat %s is not the owner's", row["id"], msg.chat_id)
            await self._settle(row, "dead", _REFUSED)
            return
        reply = (ReplyParameters(message_id=msg.reply_to_message_id, allow_sending_without_reply=True)
                 if msg.reply_to_message_id is not None else None)
        text = await self._shown(row, msg)
        t = msg.track
        buttons = msg.buttons if t is None else self._linked(row, msg.buttons, t.kind, t.run_id, t.gate_id, t.batch_id,
                                                             t.step_id)
        try:
            sent = await self._bot.send_message(msg.chat_id, text, reply_markup=markup(buttons),
                                                link_preview_options=_NO_PREVIEW, reply_parameters=reply)
        except Exception as err:  # noqa: BLE001 - sorted by §6.3
            await self._failed(row, msg.chat_id, err)
            return
        await self._settle(row, "done", {"message_id": sent.message_id},
                           before=self._recorder(row, msg.chat_id, sent.message_id, msg.track, card_sha(text, msg.buttons)))

    async def _shown(self, row: dict, msg: TgSend) -> str:
        """The text sent for `msg`: a problem card of several lines keeps its details on the PC unless its run is `cloud_ok`
        (see the module docstring)."""
        if msg.track is None or msg.track.kind != "problem" or "\n" not in msg.text:
            return msg.text
        async with self._pool.connection() as conn:
            found = await (await conn.execute(_POLICY, (msg.track.run_id,))).fetchone()
        if found is None:
            log.error("outbox row %s: the problem card's run %s has no row; its details stay on the PC, as under local_only",
                      row["id"], msg.track.run_id)
        policy = "local_only" if found is None else found[0]
        if policy == "cloud_ok":
            return msg.text
        return msg.text.split("\n", 1)[0] + "\n" + _DETAILS_KEPT.format(policy=policy)

    def _recorder(self, row: dict, chat_id: int, message_id: int, track, sha: str):
        async def record(conn: AsyncConnection) -> dict | None:
            if track is None:
                return None
            try:                                           # a savepoint: Telegram has the message, the row settles done anyway
                async with conn.transaction():
                    await conn.execute(_TRACK, (chat_id, message_id, track.kind, track.run_id, track.gate_id,
                                                track.batch_id, track.step_id, track.revision, sha))
            except psycopg.IntegrityError as err:
                log.error("outbox row %s was sent but its track could not be recorded: %s", row["id"], _error(err)["error"])
                return {"track_error": _error(err)["error"]}
            return None

        return record

    async def _send_document(self, row: dict, msg: TgDocument) -> None:
        """`tg.document` (M4b §8): `send_document`, or `send_photo` when `as_photo`, from `workspace / published_path` opened
        read-only, with the media write timeout. A file that is missing, or that resolves outside the workspace, settles `dead`
        at once (never retried, like a `BadRequest`); the Bot API's errors are sorted as for `tg.send` (§6.3)."""
        if msg.chat_id != self._owner:
            log.error("outbox row %s refused: chat %s is not the owner's", row["id"], msg.chat_id)
            await self._settle(row, "dead", _REFUSED)
            return
        workspace = self._workspace if self._workspace is not None else paths().workspace
        target = workspace / msg.published_path
        reply = (ReplyParameters(message_id=msg.reply_to_message_id, allow_sending_without_reply=True)
                 if msg.reply_to_message_id is not None else None)
        timeout = self._media_timeout_s
        try:
            real = os.path.realpath(target)
            if not _inside(real, os.path.realpath(workspace)):
                raise OutsideWorkspace(f"{msg.published_path} resolves outside the workspace")
            with open_published(real) as handle:
                send = self._bot.send_photo if msg.as_photo else self._bot.send_document
                kind = {"photo": handle} if msg.as_photo else {"document": handle}
                sent = await send(msg.chat_id, caption=msg.caption or None, reply_parameters=reply, filename=msg.file_name,
                                  read_timeout=timeout, write_timeout=timeout, **kind)
        except OSError as err:                             # no file, no retry: it will not appear by waiting
            log.error("outbox row %s dead: %s", row["id"], type(err).__name__)
            detail = str(err) if isinstance(err, OutsideWorkspace | NotRegularFile) else "cannot be read"
            # never the OSError text: it holds an absolute path
            await self._settle(row, "dead", {"error": {"type": type(err).__name__,
                                                       "message": f"{msg.published_path}: {detail}"}})
            return
        except Exception as err:  # noqa: BLE001 - sorted by §6.3
            await self._failed(row, msg.chat_id, err)
            return
        sha = card_sha(f"{msg.file_name}\n{msg.caption}", ())
        await self._settle(row, "done", {"message_id": sent.message_id},
                           before=self._recorder(row, msg.chat_id, sent.message_id, msg.track, sha))

    async def _edit(self, row: dict, msg: TgEdit) -> None:
        t = msg.target
        if t.kind is None:
            chat_id, message_id = t.chat_id, t.message_id
        else:
            async with self._pool.connection() as conn:
                chat_id, message_id, young = (await (await conn.execute(_TARGET, (
                    row["created_at"], t.kind, t.run_id, t.run_id, t.gate_id, t.gate_id, t.batch_id, t.batch_id))).fetchone())
            if message_id is None:
                if young:
                    await self._settle(row, "defer", row["result"], TARGET_WAIT_S)
                else:
                    log.error("outbox row %s: the %s message to edit was never recorded", row["id"], t.kind)
                    await self._settle(row, "dead", {"error": "edit target not found"})
                return
        if chat_id != self._owner:
            log.error("outbox row %s refused: chat %s is not the owner's", row["id"], chat_id)
            await self._settle(row, "dead", _REFUSED)
            return
        buttons = msg.buttons
        if self._console is not None and not _has_web_app(buttons):    # §8.6: the tracked message's row names the card
            async with self._pool.connection() as conn:
                tracked = await (await conn.execute(_TRACKED, (chat_id, message_id))).fetchone()
            if tracked is not None:
                kind, run_id, gate_id, batch_id, step_id = tracked
                buttons = self._linked(row, buttons, t.kind or kind, t.run_id or run_id, t.gate_id or gate_id,
                                       t.batch_id or batch_id, step_id)
        try:
            shown = await edit_text(self._bot, chat_id, message_id, msg.text, buttons)
        except Exception as err:  # noqa: BLE001 - sorted by §6.3
            await self._failed(row, chat_id, err)
            return
        sha = card_sha(msg.text, msg.buttons)

        async def record(conn: AsyncConnection) -> None:
            if shown:
                await conn.execute(_EDITED, (sha, chat_id, message_id))
            else:
                await conn.execute(_GONE, (chat_id, message_id))

        await self._settle(row, "done", {"message_id": message_id} if shown else {"gone": True}, before=record)

    async def _failed(self, row: dict, chat_id: int, err: BaseException) -> None:
        if isinstance(err, RetryAfter):
            seconds = _retry_after_s(err)
            self._gate.block(chat_id, seconds)
            log.warning("chat %s is rate limited for %s s; outbox row %s deferred", chat_id, seconds, row["id"])
            await self._settle(row, "defer", row["result"], seconds)
        elif isinstance(err, BadRequest | Forbidden | InvalidToken):
            log.error("outbox row %s dead: %s", row["id"], _error(err)["error"])
            await self._settle(row, "dead", _error(err))
        elif isinstance(err, NetworkError | TimedOut):
            delay = retry_delay_s(row["attempts"])
            log.warning("outbox row %s: %s; retried in %s s", row["id"], type(err).__name__, delay)
            await self._settle(row, "retry", _error(err), delay)
        else:
            log.error("outbox row %s dead after an unexpected error", row["id"], exc_info=err)
            await self._settle(row, "dead", _error(err))


# --- the card follower ------------------------------------------------------------------------------------------------------

_RUN = ("SELECT r.title, r.tier, r.status, r.last_seq, s.usd, r.data_policy FROM core.runs r "
        "LEFT JOIN core.run_spend s ON s.run_id = r.id WHERE r.id = %s AND r.request->'reply_to'->>'chat_id' = %s")
_CARD = ("SELECT message_id, last_render_sha256, gone_at IS NOT NULL FROM core.tg_messages "
         "WHERE chat_id = %s AND run_id = %s AND kind = 'progress'")
_NEW_CARD = ("INSERT INTO core.tg_messages (chat_id, message_id, kind, run_id, last_render_sha256, last_edit_at) "
             "VALUES (%s, %s, 'progress', %s, %s, now())")
# a run updated in the last 5 minutes is read at start too, so that the first poll knows a terminal run that gets no card
_STARTING = ("SELECT r.id, r.status IN ('completed', 'failed', 'cancelled') FROM core.runs r "
             "WHERE r.request->'reply_to'->>'chat_id' = %s AND (r.status NOT IN ('completed', 'failed', 'cancelled') "
             "OR r.updated_at > now() - interval '5 minutes' OR (r.updated_at > now() - interval '48 hours' AND EXISTS ("
             "SELECT 1 FROM core.tg_messages m WHERE m.run_id = r.id AND m.chat_id = %s AND m.kind = 'progress' "
             "AND m.gone_at IS NULL))) ORDER BY r.created_at, r.id")
_POLL = ("SELECT id, last_seq FROM core.runs WHERE request->'reply_to'->>'chat_id' = %s "
         "AND (id = ANY(%s::text[]) OR updated_at > now() - interval '5 minutes')")


@dataclass
class _Card:
    state: CardState
    message_id: int | None = None
    sha: str | None = None
    shown_at: float | None = None                    # clock of the last send or edit (the 3 s window)
    failures: int = 0
    retry_at: float = 0.0
    widget: tuple[str, str] | None = None            # the (chat_data, caption sha) this process last showed in a widget
    text_only: bool = False                          # a text card from before DSA_TELEGRAM_WIDGETS was set


class CardFollower:
    def __init__(self, pool: AsyncConnectionPool, bot: Bot, *, owner_id: int, console_url: str | None, gate: ChatGate,
                 poll_s: float = POLL_S, window_s: float = EDIT_WINDOW_S, clock: Callable[[], float] = time.monotonic,
                 widgets: bool = False) -> None:
        self._pool, self._bot, self._owner, self._console, self._gate = pool, bot, owner_id, console_url, gate
        self._poll_s, self._window_s, self._clock = poll_s, window_s, clock
        self._widgets = widgets                      # M2a §16 Revision 1: a widget progress card for runs above T0
        self._configured = widgets                   # stays set after widgets_unavailable: a card from the database may be one
        self._notice: str | None = None              # the widgets_unavailable notice until it is delivered
        self._notice_at, self._notice_failures = 0.0, 0
        self._html: str | None = None                # the widget's code, read and checked at its first use
        self._cards: dict[str, _Card] = {}           # the runs followed
        # ponytail: one int per run seen since start, so the 5-minute poll knows them; prune if uptime ever makes it matter
        self._cursor: dict[str, int] = {}
        self._dropped: set[str] = set()              # a Bot API error ended its card until the next start
        self._dirty: set[str] = set()
        self._wake = asyncio.Event()
        self._poll_at = 0.0

    def mark(self, run_id: str) -> None:
        """A ``run_events`` notification (``<run_id>:<seq>``) arrived for the run."""
        self._dirty.add(run_id)
        self._wake.set()

    async def start(self) -> None:
        """Fold every run that is not terminal or that has a live card updated in the last 48 hours; send missing cards for
        runs that are not terminal, edit cards whose sha differs. A terminal run without a card gets none."""
        async with self._pool.connection() as conn:
            rows = await (await conn.execute(_STARTING, (str(self._owner), self._owner))).fetchall()
        for run_id, terminal in rows:
            await self._process(run_id, starting_terminal=terminal)
        self._poll_at = self._clock() + self._poll_s

    async def run(self) -> None:
        await self.start()
        while True:
            self._wake.clear()
            await self.tick()
            try:
                await asyncio.wait_for(self._wake.wait(), self._next_wait())
            except TimeoutError:
                pass

    def _next_wait(self) -> float:
        now = self._clock()
        due = [self._poll_at]
        for run_id in self._dirty:
            card = self._cards.get(run_id)
            due.append(max(now + self._gate.wait_s(self._owner),
                           card.retry_at if card else now, (card.shown_at or 0.0) + self._window_s if card else now))
        if self._notice is not None:
            due.append(max(now + self._gate.wait_s(self._owner), self._notice_at))
        return max(0.05, min(due) - now)

    async def tick(self) -> None:
        now = self._clock()
        if now >= self._poll_at:
            self._poll_at = now + self._poll_s
            async with self._pool.connection() as conn:
                rows = await (await conn.execute(_POLL, (str(self._owner), list(self._cards)))).fetchall()
            self._dirty.update(run_id for run_id, last_seq in rows if last_seq > self._cursor.get(run_id, -1))
        if self._gate.wait_s(self._owner) > 0:
            return                                       # rate limited: every card stays dirty
        await self._send_notice()
        for run_id in sorted(self._dirty):
            card = self._cards.get(run_id)
            if card is None or now >= card.retry_at:
                await self._process(run_id)

    def _forget(self, run_id: str, last_seq: int | None = None) -> None:
        self._dirty.discard(run_id)
        self._cards.pop(run_id, None)
        if last_seq is not None:
            self._cursor[run_id] = max(self._cursor.get(run_id, -1), last_seq)

    async def _process(self, run_id: str, *, starting_terminal: bool = False) -> None:
        if run_id in self._dropped:
            self._dirty.discard(run_id)
            return
        async with self._pool.connection() as conn:
            row = await (await conn.execute(_RUN, (run_id, str(self._owner)))).fetchone()
            if row is None:                              # not a run with the owner's reply_to: no card
                self._dirty.discard(run_id)
                return
            title, tier, status, last_seq, spend, policy = row
            card = self._cards.get(run_id)
            if card is None:
                found = await (await conn.execute(_CARD, (self._owner, run_id))).fetchone()
                if (found is not None and found[2]) or (found is None and starting_terminal):
                    self._forget(run_id, last_seq)       # a gone card, or a terminal run that gets none at start
                    return
                card = _Card(CardState.empty(run_id), *(found[:2] if found else ()))
                self._cards[run_id] = card
            for event in await read_events(conn, run_id, after_seq=card.state.seq):
                card.state = fold(card.state, CardEvent(event.seq, event.kind, event.step_id, event.attempt, event.data))
        self._cursor[run_id] = max(self._cursor.get(run_id, -1), card.state.seq, last_seq)
        run = RunView(run_id, title, tier, status)
        state = card.state                           # run.failed's reason can quote a data value: the problem card's rule
        if policy != "cloud_ok" and state.error:
            state = replace(state, error=_DETAILS_KEPT.format(policy=policy))
        rendered = render_progress(run, state, spend, console_url=self._console)
        view = await self._widget_view(run, card, state, spend, rendered)
        if (view.sha256 if view is not None else rendered.sha256) == card.sha:
            self._shown(run_id, status)
            return
        now = self._clock()
        if (card.shown_at is not None and now < card.shown_at + self._window_s) or self._gate.wait_s(self._owner) > 0:
            self._dirty.add(run_id)                      # coalesced into one edit at the window's end (or after the block)
            return
        new, shown = card.message_id is None, True
        try:
            if view is not None:
                try:
                    if new:
                        card.message_id = await widgets.send_progress(self._bot, self._owner, self._html, view,
                                                                      markup(view.buttons))
                    else:
                        shown = await widgets.edit_progress(self._bot, self._owner, card.message_id, view, card.widget,
                                                            markup(view.buttons))
                except (BadRequest, EndPointNotFound) as err:
                    if new or card.widget is not None:   # Telegram refused a widget: text cards from now on
                        await self._widgets_unavailable(err)
                        if not new:
                            raise                        # a widget cannot become text: dropped below, as any refused edit
                        if self._gate.wait_s(self._owner) > 0:
                            self._dirty.add(run_id)      # the notice was rate limited: the card waits for the block too
                            return
                    else:
                        card.text_only = True            # a card from before the flag was set is a text message
                    view = None
            if view is None:
                if new:
                    sent = await self._bot.send_message(self._owner, rendered.text, reply_markup=markup(rendered.buttons),
                                                        link_preview_options=_NO_PREVIEW)
                    card.message_id = sent.message_id
                else:
                    shown = await edit_text(self._bot, self._owner, card.message_id, rendered.text, rendered.buttons)
            sha = view.sha256 if view is not None else rendered.sha256
            if new:
                async with self._pool.connection() as conn:
                    await conn.execute(_NEW_CARD, (self._owner, card.message_id, run_id, sha))
            elif shown:
                async with self._pool.connection() as conn:
                    await conn.execute(_EDITED, (sha, self._owner, card.message_id))
            else:
                async with self._pool.connection() as conn:
                    await conn.execute(_GONE, (self._owner, card.message_id))
                log.warning("the progress card of %s is gone; it is not edited again", run_id)
                self._forget(run_id)
                return
        except RetryAfter as err:
            self._gate.block(self._owner, _retry_after_s(err))
            self._dirty.add(run_id)
            return
        except (BadRequest, Forbidden, InvalidToken) as err:
            self._drop(run_id, err)
            return
        except NetworkError as err:                      # TimedOut included
            card.failures += 1
            card.retry_at = now + retry_delay_s(card.failures)
            log.warning("the progress card of %s failed (%s); retried in %s s", run_id, type(err).__name__,
                        retry_delay_s(card.failures))
            self._dirty.add(run_id)
            return
        except TelegramError as err:
            self._drop(run_id, err)
            return
        card.sha, card.shown_at, card.failures, card.retry_at = sha, now, 0, 0.0
        card.widget = (view.chat_data, view.caption_sha256) if view is not None else None
        card.text_only = view is None                    # a text message Telegram took is never tried as a widget
        self._shown(run_id, status)

    async def _widget_view(self, run: RunView, card: _Card, state: CardState, spend, rendered) -> widgets.ProgressView | None:
        """The widget render of `state` (the card's, as the text card shows it), or None when the card is a text card (M2a §16
        Revision 1)."""
        if (run.tier == "T0" and card.widget is None) or card.text_only or not (self._widgets or card.widget is not None
                                                      or (self._configured and card.message_id is not None)):
            return None                                  # a widget already shown stays one after widgets_unavailable
        if self._html is None and card.message_id is None:   # only a send needs the widget's code
            try:
                self._html = widgets.progress_html()
            except (OSError, ValueError) as err:
                await self._widgets_unavailable(err)
                return None
        return widgets.progress_view(run, state, spend, rendered.buttons)

    async def _widgets_unavailable(self, err: Exception) -> None:
        """The named degradation: one log line and one notice to the owner, then text cards until the next start."""
        if not self._widgets:
            return                                       # already said, once per process
        self._widgets = False
        detail ="" if isinstance(err, OSError) else f": {cut_chars(scrub_text(str(err)), 300)}"    # an OSError holds a path
        log.warning("widgets_unavailable (%s%s); progress cards are text until the gateway restarts", type(err).__name__, detail)
        self._notice = widgets.UNAVAILABLE.format(error=type(err).__name__)
        await self._send_notice()

    async def _send_notice(self) -> None:
        """Send the pending widgets_unavailable notice under the cards' rules (§6.3): ``RetryAfter`` blocks the chat and a
        network error backs off, the notice staying pending; any other refusal is logged and ends it."""
        now = self._clock()
        if self._notice is None or now < self._notice_at or self._gate.wait_s(self._owner) > 0:
            return
        try:
            await self._bot.send_message(self._owner, self._notice, link_preview_options=_NO_PREVIEW)
        except RetryAfter as error:
            self._gate.block(self._owner, _retry_after_s(error))
            log.warning("the widgets_unavailable notice waits %s s (RetryAfter)", _retry_after_s(error))
            return
        except NetworkError as error:                    # TimedOut included
            self._notice_failures += 1
            self._notice_at = now + retry_delay_s(self._notice_failures)
            log.warning("the widgets_unavailable notice failed (%s); retried in %s s", type(error).__name__,
                        retry_delay_s(self._notice_failures))
            return
        except TelegramError as error:
            log.error("could not send the widgets_unavailable notice: %s", type(error).__name__)
        self._notice = None

    def _shown(self, run_id: str, status: str) -> None:
        self._dirty.discard(run_id)
        if status in TERMINAL:                           # its terminal render is shown: no longer followed
            self._cards.pop(run_id, None)

    def _drop(self, run_id: str, err: TelegramError) -> None:
        log.error("the progress card of %s is dropped until the next start: %s", run_id, _error(err)["error"])
        self._dropped.add(run_id)
        self._forget(run_id)
