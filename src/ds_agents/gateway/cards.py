"""Telegram cards (docs/contracts/M2a.md §8): pure functions, with no I/O, no clock and no PTB import.

Contract:
- ``fold(state, event)`` builds a run's ``CardState`` from its events in ``seq`` order, starting from ``CardState.empty(run_id)``
  (§8.3's table). It ignores the kinds and fields it does not read; a field that is missing or of the wrong type is absent, so an
  event whose data was offloaded (``{"$blob": …}``) folds as if it had no fields. Steps keep the order of their first event.
- ``render_progress`` lays out §8.3's lines and buttons. Every card text passes through ``redact.scrub_text(text, secrets={})``
  (the patterns only, so it stays pure) before it is fitted to Telegram's 4096 UTF-16 units and hashed: a progress card shows at
  most ``MAX_STEPS`` steps, then ``tg_cut`` applies. A cut card keeps its buttons.
- ``card_sha(text, buttons)`` is ``digest({"text", "buttons"})`` (RFC 8785), the render sha ``core.tg_messages`` keeps (§8.2).
- ``notice``, ``problem_card`` and ``result_t0_card`` build the ``TgSend`` payloads of §8.5.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Literal, NamedTuple

from ds_agents.engine.lifecycle import CANCELLABLE, TERMINAL
from ds_agents.gateway.callbacks import format_callback
from ds_agents.payloads import (
    RUN_GLYPH,
    RUN_LABEL,
    TG_LIMIT,
    Button,
    TgSend,
    Track,
    cut_chars,
    fmt_duration,
    fmt_usd,
    short_ref,
    tg_cut,
    tg_len,
)
from ds_agents.plan.canonical import digest
from ds_agents.redact import scrub_text

__all__ = ["MAX_STEPS", "STEP_GLYPH", "Card", "CardEvent", "CardState", "Chip", "RunView", "card_sha", "console_link", "fold",
           "notice", "problem_card", "render_progress", "result_t0_card"]

MAX_STEPS = 20
STEP_GLYPH = {"ready": "⏳", "queued": "⏳", "running": "🔄", "waiting_gate": "⏸", "waiting_question": "❓", "succeeded": "✅",
              "degraded": "⚠️", "failed": "❌", "skipped": "⏭", "cancelled": "🚫"}
_SUFFIX = {"queued": " (queued)", "waiting_gate": " — waiting for you", "waiting_question": " — question for you"}
_STEP_KINDS = {"step.ready": "ready", "step.queued": "queued", "step.started": "running", "step.retry": "running",
               "step.completed": "succeeded", "step.degraded": "degraded", "step.failed": "failed", "step.skipped": "skipped",
               "step.cancelled": "cancelled", "step.slot_acquired": "running"}   # the last: M2b §8.5 (ADR-0008 §1.2)
_WAIT_STARTS = {"gate.opened": "waiting_gate", "question.asked": "waiting_question"}
_WAIT_ENDS = {"gate.decided": "waiting_gate", "gate.expired": "waiting_gate", "question.answered": "waiting_question",
              "question.defaulted": "waiting_question"}


@dataclass(frozen=True)
class RunView:
    """The columns of ``core.runs`` a card shows."""
    id: str
    title: str
    tier: str
    status: str


class CardEvent(NamedTuple):
    """The columns of a ``core.events`` row a card reads."""
    seq: int
    kind: str
    step_id: str | None = None
    attempt: int | None = None
    data: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class Chip:
    state: str
    attempt: int | None = None
    degradation: str | None = None
    before: str | None = None                    # the state a gate or question wait goes back to


@dataclass(frozen=True)
class CardState:
    run_id: str
    seq: int = 0                                 # the newest event folded
    steps: tuple[tuple[str, Chip], ...] = ()     # in the order of each step's first event
    last_note: str | None = None
    eta: tuple[float, float, str | None, int | None] | None = None      # p50_s, p80_s, basis, n
    error: str | None = None
    resumable: bool | None = None

    @classmethod
    def empty(cls, run_id: str) -> CardState:
        return cls(run_id=run_id)


@dataclass(frozen=True)
class Card:
    text: str
    buttons: tuple[tuple[Button, ...], ...]
    sha256: str


# --- fold -------------------------------------------------------------------------------------------------------------------


def _str(data: Mapping[str, Any], key: str) -> str | None:
    value = data.get(key)
    return value if isinstance(value, str) else None


def _num(data: Mapping[str, Any], key: str) -> float | None:
    value = data.get(key)
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _put(state: CardState, step_id: str, chip: Chip) -> CardState:
    steps = dict(state.steps)                    # dicts keep insertion order: a step stays where its first event put it
    steps[step_id] = chip
    return replace(state, steps=tuple(steps.items()))


def fold(state: CardState, event: CardEvent) -> CardState:
    data = event.data if isinstance(event.data, Mapping) else {}
    state = replace(state, seq=max(state.seq, event.seq))
    kind, step_id = event.kind, event.step_id
    chip = dict(state.steps).get(step_id) if step_id else None
    if kind in _STEP_KINDS and step_id:
        attempt = event.attempt if event.attempt is not None else (chip.attempt if chip else None)
        return _put(state, step_id, Chip(_STEP_KINDS[kind], attempt, _str(data, "degradation")))
    if kind in _WAIT_STARTS and step_id:
        chip = chip or Chip("ready")
        if chip.state == _WAIT_STARTS[kind]:
            return state
        return _put(state, step_id, replace(chip, state=_WAIT_STARTS[kind], before=chip.state))
    if kind in _WAIT_ENDS and step_id:
        if chip is None or chip.state != _WAIT_ENDS[kind]:
            return state
        return _put(state, step_id, replace(chip, state=chip.before or "ready", before=None))
    if kind == "step.progress":
        note = _str(data, "note")
        return state if note is None else replace(state, last_note=cut_chars(note, 140))
    if kind == "eta.updated":
        p50, p80, n = _num(data, "p50_s"), _num(data, "p80_s"), _num(data, "n")
        if p50 is None or p80 is None:
            return state
        return replace(state, eta=(p50, p80, _str(data, "basis"), None if n is None else int(n)))
    if kind == "run.failed":
        return replace(state, error=_str(data, "reason"))
    if kind == "run.cancelled":
        resumable = data.get("resumable")
        return replace(state, resumable=resumable if isinstance(resumable, bool) else None)
    return state


# --- render -----------------------------------------------------------------------------------------------------------------


def card_sha(text: str, buttons: tuple[tuple[Button, ...], ...]) -> str:
    return digest({"text": text, "buttons": [[b.model_dump(mode="json", exclude_none=True) for b in row] for row in buttons]})


def _card(text: str, buttons: tuple[tuple[Button, ...], ...]) -> Card:
    text = tg_cut(scrub_text(text, secrets={}))
    return Card(text, buttons, card_sha(text, buttons))


def console_link(console_url: str, run_id: str) -> Button:
    return Button(text="Open in console", web_app_url=f"{console_url}/#/runs/{run_id}")


def _run_button(text: str, action: str, run_id: str) -> Button:
    return Button(text=text, callback_data=format_callback("run", action, run_id))


def _step_line(step_id: str, chip: Chip) -> str:
    line = f"{STEP_GLYPH[chip.state]} {step_id}"
    if chip.attempt is not None and chip.attempt > 1:
        line += f" (attempt {chip.attempt})"
    line += _SUFFIX.get(chip.state, "")
    if chip.degradation:
        line += f" — {chip.degradation}"
    return line


def _eta_line(eta: tuple[float, float, str | None, int | None]) -> str:
    p50, p80, basis, n = eta
    line = f"ETA {fmt_duration(p50)}–{fmt_duration(p80)}"
    if basis == "history" and n is not None:
        line += f" (from {n} past runs)"
    elif basis == "prior":
        line += " (prior)"
    return line


def render_progress(run: RunView, state: CardState, spend_usd: Decimal | None, *, console_url: str | None) -> Card:
    terminal = run.status in TERMINAL
    lines = [f"{RUN_GLYPH[run.status]} {cut_chars(run.title, 80)}".rstrip(),
             f"{short_ref(run.id)} · {run.tier} · {RUN_LABEL[run.status]}"]
    lines += [_step_line(step_id, chip) for step_id, chip in state.steps[-MAX_STEPS:]]
    if len(state.steps) > MAX_STEPS:
        lines.append(f"… and {len(state.steps) - MAX_STEPS} more steps")
    spend = fmt_usd(spend_usd)
    if state.eta is not None and not terminal:
        lines.append(_eta_line(state.eta) + (f" · spend {spend}" if spend else ""))
    elif spend:
        lines.append(f"spend {spend}")
    if state.last_note and not terminal:
        lines.append(f"Last: {state.last_note}")
    if run.status == "draining":
        lines.append("⏹ Cancelling: the running steps finish, then the run stops.")
    if run.status == "failed" and state.error:
        lines.append(f"⚠️ {cut_chars(state.error, 300)}")

    row = []
    if run.status in CANCELLABLE:
        row.append(_run_button("⏹ Cancel", "cancel", run.id))
    if run.status == "draining":
        row.append(_run_button("⏹ Stop now", "stop", run.id))
    if run.status in ("paused", "paused_quota") or (run.status == "cancelled" and state.resumable is True):
        row.append(_run_button("▶ Continue", "continue", run.id))
    if console_url:
        row.append(console_link(console_url, run.id))
    return _card("\n".join(lines), (tuple(row),) if row else ())


# --- other cards (§8.5) -----------------------------------------------------------------------------------------------------


def notice(chat_id: int, text: str, *, buttons: tuple[tuple[Button, ...], ...] = (),
           reply_to_message_id: int | None = None) -> TgSend:
    return TgSend(chat_id=chat_id, text=tg_cut(scrub_text(text, secrets={})), buttons=buttons,
                  reply_to_message_id=reply_to_message_id)


def problem_card(chat_id: int, run: RunView, *, kind: Literal["failed", "paused_quota"], detail: str,
                 console_url: str | None) -> TgSend:
    r = short_ref(run.id)
    if kind == "failed":
        text, row = f"❌ {run.title} ({r}) failed.\n{cut_chars(detail, 1000)}", []
    else:
        text = f"⏸ {run.title} ({r}) is paused: every provider is out of quota. It resumes when quota returns."
        row = [_run_button("▶ Continue", "continue", run.id)]
    if console_url:
        row.append(console_link(console_url, run.id))
    return TgSend(chat_id=chat_id, text=tg_cut(scrub_text(text, secrets={})), buttons=(tuple(row),) if row else (),
                  track=Track(kind="problem", run_id=run.id))


def result_t0_card(chat_id: int, run: RunView, *, answer: str, route_label: str, console_url: str | None,
                   reply_to_message_id: int | None = None) -> TgSend:
    tail = "\n\n— " + scrub_text(route_label, secrets={})
    text = tg_cut(scrub_text(answer, secrets={}), TG_LIMIT - tg_len(tail)) + tail
    buttons = ((console_link(console_url, run.id),),) if console_url else ()
    return TgSend(chat_id=chat_id, text=text, buttons=buttons, track=Track(kind="result", run_id=run.id),
                  reply_to_message_id=reply_to_message_id)
