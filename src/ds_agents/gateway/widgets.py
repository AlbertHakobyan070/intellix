"""The run-status widget (docs/contracts/M2a.md §16 Revision 1; Bot API 10.4 `sendWidget`).

Contract:
- Pure part (no I/O, no clock, no PTB call): `progress_view` builds what a widget progress card shows from the same inputs as
  `cards.render_progress`: the state (`chat_data`, RFC 8785 JSON of `ProgressState`, fitted to `STATE_MAX_BYTES`), the plain
  caption, the text card's buttons and the render sha. The state holds no field the text card does not show, and every text
  field passes `redact.scrub_text(text, secrets={})`.
- `progress_html()` reads the constant widget file next to this module and checks it with `check_widget_html` (Telegram's
  limits: the UTF-8 size, the size after `zlib.compress(..., 9)`, no NUL). Nothing is ever interpolated into the HTML.
- Bot calls: `send_progress` and `edit_progress` are the only code that names the 10.4 methods; they go through
  `Bot.do_api_request` because python-telegram-bot 22.8 does not know them (CONSENSUS D2). `edit_progress` follows
  `outbox_consumer.edit_text`: "message is not modified" is success, "message to edit not found" is a gone message (False),
  every other error propagates.
- The limits below are Telegram's, re-read by the lead from core.telegram.org/bots/api (Bot API 10.4, 2026-11-09) on
  2026-11-12: html 1-32768 bytes and at most 4096 bytes after zlib level 9, chat_data 0-1024 bytes, caption 0-1024 characters;
  `editMessageWidgetData` returns True. Production sends widgets to private chats only.
"""
from __future__ import annotations

import zlib
from dataclasses import dataclass
from decimal import Decimal
from importlib import resources
from typing import TYPE_CHECKING, Literal

from pydantic import Field
from telegram.error import BadRequest

from ds_agents.engine.lifecycle import TERMINAL
from ds_agents.gateway.cards import CardState, RunView, _eta_line, card_sha
from ds_agents.payloads import RUN_GLYPH, RUN_LABEL, Button, Frozen, cut_chars, fmt_usd, short_ref, tg_cut
from ds_agents.plan.canonical import digest, jcs
from ds_agents.redact import scrub_text

if TYPE_CHECKING:
    from telegram import Bot, InlineKeyboardMarkup

__all__ = ["CAPTION_MAX", "HTML_MAX_BYTES", "HTML_MAX_ZLIB_BYTES", "MAX_WIDGET_STEPS", "STATE_MAX_BYTES", "UNAVAILABLE",
           "ProgressState", "ProgressView", "StepState", "check_widget_html", "edit_progress", "progress_html",
           "progress_view", "send_progress"]

HTML_MAX_BYTES = 32768
HTML_MAX_ZLIB_BYTES = 4096
STATE_MAX_BYTES = 1024
CAPTION_MAX = 1024
MAX_WIDGET_STEPS = 40                        # the bubble is clipped at 600 px and nothing scrolls inside it
UNAVAILABLE = ("⚠️ widgets_unavailable: Telegram refused the status widget ({error}). Progress cards are text until the "
               "gateway restarts.")
_HTML_FILE = "widget_progress.html"


class StepState(Frozen):
    i: str                                   # the step id
    s: str                                   # the chip's state (cards.STEP_GLYPH's keys)
    a: int | None = None                     # the attempt, when above 1
    d: str | None = None                     # the degradation


class ProgressState(Frozen):                 # widget_progress_state.v1.json: what the widget's script reads from chatData
    v: Literal[1] = 1
    ref: str
    title: str
    tier: str
    status: str
    label: str
    steps: tuple[StepState, ...] = ()
    more: int | None = Field(default=None, ge=1)     # steps left out (the oldest)
    eta: str | None = None
    spend: str | None = None
    note: str | None = None
    err: str | None = None


@dataclass(frozen=True)
class ProgressView:
    chat_data: str
    caption: str
    buttons: tuple[tuple[Button, ...], ...]
    caption_sha256: str                      # of the caption and the buttons: what editMessageCaption changes
    sha256: str                              # core.tg_messages.last_render_sha256


def _scrub(text: str) -> str:
    return scrub_text(text, secrets={})


def _encode(state: ProgressState) -> str:
    return jcs(state.model_dump(mode="json", exclude_none=True)).decode("utf-8")


def _fit(state: ProgressState) -> str:
    """The state as JSON within `STATE_MAX_BYTES`: drop the note, then the oldest steps one by one, then cut the error and
    the title (§16 Revision 1)."""
    def fits(candidate: ProgressState) -> bool:
        return len(_encode(candidate).encode("utf-8")) <= STATE_MAX_BYTES

    if not fits(state):
        state = state.model_copy(update={"note": None})
    while not fits(state) and state.steps:
        state = state.model_copy(update={"steps": state.steps[1:], "more": (state.more or 0) + 1})
    if not fits(state) and state.err:
        state = state.model_copy(update={"err": cut_chars(state.err, 100)})
    if not fits(state):
        state = state.model_copy(update={"title": cut_chars(state.title, 30)})
    if not fits(state):
        raise ValueError(f"the widget state does not fit {STATE_MAX_BYTES} bytes")
    return _encode(state)


def progress_view(run: RunView, state: CardState, spend_usd: Decimal | None,
                  buttons: tuple[tuple[Button, ...], ...]) -> ProgressView:
    """`buttons` are `render_progress(...).buttons`: the widget keeps the text card's keyboard."""
    terminal = run.status in TERMINAL
    title = _scrub(cut_chars(run.title, 80))
    error = _scrub(cut_chars(state.error, 300)) if run.status == "failed" and state.error else None
    left_out = max(0, len(state.steps) - MAX_WIDGET_STEPS)
    steps = tuple(StepState(i=_scrub(step_id), s=chip.state, a=chip.attempt if chip.attempt and chip.attempt > 1 else None,
                            d=_scrub(chip.degradation) if chip.degradation else None)
                  for step_id, chip in state.steps[-MAX_WIDGET_STEPS:])
    chat_data = _fit(ProgressState(
        ref=short_ref(run.id), title=title, tier=run.tier, status=run.status, label=RUN_LABEL[run.status], steps=steps,
        more=left_out or None, eta=_eta_line(state.eta) if state.eta is not None and not terminal else None,
        spend=fmt_usd(spend_usd), note=_scrub(state.last_note) if state.last_note and not terminal else None, err=error))
    lines = [f"{RUN_GLYPH[run.status]} {title}".rstrip(), f"{short_ref(run.id)} · {run.tier} · {RUN_LABEL[run.status]}"]
    if error:
        lines.append(f"⚠️ {error}")
    caption = tg_cut("\n".join(lines), CAPTION_MAX)
    dumped = [[b.model_dump(mode="json", exclude_none=True) for b in row] for row in buttons]
    return ProgressView(chat_data, caption, buttons, card_sha(caption, buttons),
                        digest({"caption": caption, "chat_data": chat_data, "buttons": dumped}))


def check_widget_html(html: str) -> None:
    """Telegram's limits on a widget's code; a `ValueError` says which one is broken."""
    raw = html.encode("utf-8")
    if not 1 <= len(raw) <= HTML_MAX_BYTES:
        raise ValueError(f"the widget HTML is {len(raw)} bytes; Telegram takes 1 to {HTML_MAX_BYTES}")
    if "\x00" in html:
        raise ValueError("the widget HTML holds a NUL character")
    packed = len(zlib.compress(raw, 9))          # counted as the server does (core.telegram.org/bots/widgets)
    if packed > HTML_MAX_ZLIB_BYTES:
        raise ValueError(f"the widget HTML is {packed} bytes compressed; Telegram takes at most {HTML_MAX_ZLIB_BYTES}")


def progress_html() -> str:
    """The widget's code, checked. `OSError` when the file is missing, `ValueError` when it breaks a limit."""
    html = resources.files(__package__).joinpath(_HTML_FILE).read_text(encoding="utf-8")
    check_widget_html(html)
    return html


async def send_progress(bot: Bot, chat_id: int, html: str, view: ProgressView,
                        reply_markup: InlineKeyboardMarkup | None) -> int:
    """`sendWidget`; returns the message id. Every error propagates."""
    kwargs = {"chat_id": chat_id, "html": html, "chat_data": view.chat_data, "caption": view.caption, "protect_content": True}
    if reply_markup is not None:
        kwargs["reply_markup"] = reply_markup
    sent = await bot.do_api_request("sendWidget", api_kwargs=kwargs)
    return int(sent["message_id"])


async def _shown(call) -> bool:
    try:
        await call
    except BadRequest as err:
        reason = str(err).lower()
        if "message is not modified" in reason:
            return True
        if "message to edit not found" in reason:
            return False
        raise
    return True


async def edit_progress(bot: Bot, chat_id: int, message_id: int, view: ProgressView, shown: tuple[str, str] | None,
                        reply_markup: InlineKeyboardMarkup | None) -> bool:
    """Bring a widget message to `view`. `shown` is the `(chat_data, caption_sha256)` this process last showed, or None for
    a card read from the database, which gets both edits. True when the message shows the view, False when it is gone."""
    if shown is None or shown[0] != view.chat_data:
        if not await _shown(bot.do_api_request("editMessageWidgetData", api_kwargs={
                "chat_id": chat_id, "message_id": message_id, "chat_data": view.chat_data})):
            return False
    if shown is None or shown[1] != view.caption_sha256:
        return await _shown(bot.edit_message_caption(chat_id=chat_id, message_id=message_id, caption=view.caption,
                                                     reply_markup=reply_markup))
    return True
