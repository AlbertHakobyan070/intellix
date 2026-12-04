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
- ``t1_accepted_card``, ``result_t1_card`` and ``cut_text`` are M4b §8's: both cards open with ``gate_cards.run_header``
  (M4b-D17); ``cut_text`` cuts a report at a paragraph or sentence boundary, else at whitespace, never inside a token, and
  the banners of ``result_t1_card`` come after the text and are never cut. Its ``Files:`` line names the files kept on the PC
  under ``redacted`` (``kept``; the lead's security fix of 2026-11-17).
- ``t2_none_card`` (M5b §5, M5a §10.2) and ``T2_BANNERS`` (the fixed text of each T2 degradation code): at ``run.tier == "T2"``
  ``result_t1_card`` adds the line ``T2 workflow`` and renders a banner by its text. A code the table does not know, or a
  parametric code without its argument, renders as its code (M4b's T1 form): shown, never dropped.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Literal, NamedTuple

from ds_agents.engine.lifecycle import CANCELLABLE, TERMINAL
from ds_agents.gateway.callbacks import format_callback
from ds_agents.gateway.gate_cards import UNREVIEWED_PLAN, run_header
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

__all__ = ["CUT_NOTE", "MAX_STEPS", "STEP_GLYPH", "T1_REVISION", "Card", "CardEvent", "CardState", "Chip", "RunView", "card_sha",
           "console_link", "cut_text", "fold", "notice", "problem_card", "render_progress", "result_t0_card", "result_t1_card",
           "t1_accepted_card", "T2_BANNERS", "t2_none_card"]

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


T1_REVISION = 2                       # a T1 plan is always revision 2 (M4b §3.1 step 5: intake is revision 1)
CUT_NOTE = "… (full report in Files)"
_SENTENCE_END = re.compile(r"[.!?…][\"')\]]*(?=\s)")        # "0.0412" and "e.g.x" hold no boundary: no whitespace follows
_BARE_MARKER = re.compile(r"(?:^|\n)[ \t]*\d+[.)]?\Z")
_PARAGRAPH = re.compile(r"\n[ \t]*\n")


def cut_text(text: str, limit: int) -> str:
    """`text` cut to at most `limit` characters at the last paragraph or sentence boundary, else at the last whitespace, never
    inside a token, then `CUT_NOTE`. A text within the limit is returned as it is. When not even one token fits, the result is
    `CUT_NOTE` alone (a half token would be a number without its digits)."""
    if len(text) <= limit:
        return text
    window = text[: limit + 1]                                  # the character at `limit` decides whether a token ends there
    boundaries = [m.end() for m in _SENTENCE_END.finditer(window) if m.end() <= limit]
    boundaries += [m.start() for m in _PARAGRAPH.finditer(window) if m.start() <= limit]
    if boundaries:
        cut = max(boundaries)
    else:
        spaces = [i for i, char in enumerate(window) if char.isspace()]
        cut = spaces[-1] if spaces else 0
    head = _BARE_MARKER.sub("", text[:cut].rstrip()).rstrip()      # a list number alone on the last line has lost its item
    return f"{head}\n{CUT_NOTE}" if head else CUT_NOTE


def t1_accepted_card(chat_id: int, run: RunView, *, cookbook: str, budget_usd: float, eta_p50_s: float | None,
                     eta_p80_s: float | None, reply_to_message_id: int | None = None) -> TgSend:
    """The notice of an accepted T1 run (M4b-D5, D17): header, title, cookbook, the ETA band and the budget cap. The ETA is the
    cookbook prior's, a rough estimate, and the cost line is a cap, never a cost estimate."""
    eta = (f"ETA ~{fmt_duration(eta_p50_s)}–{fmt_duration(eta_p80_s)} (rough estimate, cookbook prior)"
           if eta_p50_s is not None and eta_p80_s is not None else "ETA unknown")
    cap = fmt_usd(Decimal(str(budget_usd))) or "$0"
    lines = [run_header(run.id, T1_REVISION), f"{RUN_GLYPH[run.status]} {cut_chars(run.title, 80)}", f"Quick task: {cookbook}",
             eta, f"Budget cap {cap}"]
    return TgSend(chat_id=chat_id, text=tg_cut(scrub_text("\n".join(lines), secrets={})),
                  track=Track(kind="notice", run_id=run.id), reply_to_message_id=reply_to_message_id)


T2_BANNERS: dict[str, str] = {
    "unreviewed_plan": UNREVIEWED_PLAN,
    "not_reviewed": "Results not reviewed: the results critic could not run",
    "same_family": "The critic is from the analyst's model family, so its review is weaker",
    "check_overridden": "A failed check was overridden by your decision",
    "ungrounded_report": "Report not grounded: the basic checked report was published instead",
    "pdf_unavailable": "No PDF: the report could not be rendered as PDF",
    "figure_unavailable": "A figure could not be shown in the report",
    "verify_invalid": "The report's number verification could not be read",
    "report_unclean": "Part of the report text could not be made safe and was left out",
    "timeout_default": "No answer in time for {arg}: its default was used",
    "method_replanned": "Method for {arg} was switched by a replan after a failed check",
    "deviations": "Deviations from the pre-registration: {arg} (listed in the report)",
    "injection_suspect": "Suspected prompt injection in this run's inputs or tool output: {arg} (treat its text with care)",
    "figure_invalid": "Figure {arg} was not a valid image and was not published",
    "secret_suspect": "Report {arg} looked like it held a secret and was not published",
}


def _banner(code: str) -> str:
    """The T2 text of a degradation `code` (`<name>` or `<name>:<arg>`); the code itself when the table has no such entry or the
    code's shape (with or without an argument) does not match the template's: M4b's T1 rendering, never dropped."""
    name, sep, arg = code.partition(":")
    template = T2_BANNERS.get(name)
    if template is None or ("{arg}" in template) != bool(sep):
        return code
    return template.format(arg=arg)


def result_t1_card(chat_id: int, run: RunView, *, text: str | None, folder: str | None, degradations: Sequence[str],
                   reply_to_message_id: int | None = None, kept: int = 0, revision: int | None = None) -> TgSend:
    """The result of a T1 run (M4b §8): header and status, the report's text (already through `cut_text`; None under
    `local_only` and `redacted`), the `Files:` line, then one banner line per degradation. The banners come after the text and
    are never cut: only the text gives way when the card would pass Telegram's limit. `kept` (the lead's security fix of
    2026-11-17) counts the published files kept on the PC under `redacted` (every file in the manifest: round 4's ruling 2 sends
    none there); when it is above 0 the `Files:` line says so. `revision` (M5b Revision 11 B2) is the revision of the run's
    current plan: at T2 the header reads `rev <revision>`, or has no revision part when it is None; at T1 the header is
    `rev T1_REVISION` whatever is passed."""
    t2 = run.tier == "T2"
    rev = revision if t2 else T1_REVISION
    head = f"{RUN_GLYPH[run.status]} {cut_chars(run.title, 80)} · {run.tier} · {RUN_LABEL[run.status]}"
    top = "\n".join([run_header(run.id, rev), head, *(["T2 workflow"] if t2 else [])])
    files = f"Files: {folder}" if folder else "Files: not published yet"
    if folder and kept > 0:
        files += f" (kept on the PC under redacted: {kept} file{'' if kept == 1 else 's'})"
    tail = "\n".join([files, *(f"⚠️ {_banner(reason) if t2 else reason}" for reason in dict.fromkeys(degradations))])
    tail = scrub_text(tail, secrets={})
    if not text:
        return TgSend(chat_id=chat_id, text=tg_cut(scrub_text(top, secrets={}) + "\n\n" + tail),
                      track=Track(kind="result", run_id=run.id), reply_to_message_id=reply_to_message_id)
    top = scrub_text(top, secrets={})
    room = TG_LIMIT - tg_len(top) - tg_len(tail) - tg_len("\n\n\n\n")
    body = scrub_text(text, secrets={})
    if tg_len(body) > room:                       # never tg_cut: it cuts inside a number. Re-cut at a token boundary, or drop it
        raw = body.removesuffix("\n" + CUT_NOTE)
        lo, hi = 0, len(raw)             # binary search for the largest limit whose cut fits (a longer limit never cuts shorter)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if tg_len(cut_text(raw, mid)) <= room:
                lo = mid
            else:
                hi = mid - 1
        body = cut_text(raw, lo) if lo > 0 else ""
    return TgSend(chat_id=chat_id, text=tg_cut(f"{top}\n\n{body}\n\n{tail}") if body else tg_cut(f"{top}\n\n{tail}"),
                  track=Track(kind="result", run_id=run.id), reply_to_message_id=reply_to_message_id)


def t2_none_card(chat_id: int, run: RunView, *, request: str, rejections: Sequence[str],
                 reply_to_message_id: int | None = None) -> TgSend:
    """The notice of a T2 request no cookbook fits (M5b §5; M5a §10.2). `rejections` are `PlannerOutcome.rejections`
    (`<cookbook id>:<first code>`, or `<cookbook>.<param>:not_sure`); the first three show as `<cookbook>: <reason>`, split at
    the first `:`. A `t2_param_unwritten:<param>` reason (the planner could not write a json param) replaces the /task hint,
    which would fail the same way (W33 F1b R6). No plan revision was proposed, so the header has no revision; no buttons."""
    lines = [run_header(run.id, None),
             f"{RUN_GLYPH[run.status]} {cut_chars(run.title, 80)} · {run.tier} · {RUN_LABEL[run.status]}",
             "No workflow fits this request yet"]
    for i, entry in enumerate(rejections):
        cookbook, sep, reason = entry.partition(":")
        if not sep:
            raise ValueError(f"rejection {i} is not <cookbook>:<reason>")
        if i < 3:
            lines.append(f" • {cookbook}: {reason}")
    unwritten = [r.split(":", 2)[2] for r in rejections if r.partition(":")[2].startswith("t2_param_unwritten:")]
    if unwritten:
        lines.append(f"The planner could not write {unwritten[0]}; rephrase the request with the expressions to check.")
    else:
        lines += [f"Try a quick task: /task {cut_chars(request.strip(), 300)}", "Or rephrase the request and send it again."]
    return TgSend(chat_id=chat_id, text=tg_cut(scrub_text("\n".join(lines), secrets={})),
                  track=Track(kind="result", run_id=run.id), reply_to_message_id=reply_to_message_id)


def result_t0_card(chat_id: int, run: RunView, *, answer: str, route_label: str, console_url: str | None,
                   reply_to_message_id: int | None = None) -> TgSend:
    tail = "\n\n— " + scrub_text(route_label, secrets={})
    text = tg_cut(scrub_text(answer, secrets={}), TG_LIMIT - tg_len(tail)) + tail
    buttons = ((console_link(console_url, run.id),),) if console_url else ()
    return TgSend(chat_id=chat_id, text=text, buttons=buttons, track=Track(kind="result", run_id=run.id),
                  reply_to_message_id=reply_to_message_id)
