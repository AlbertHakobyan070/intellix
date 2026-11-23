"""Gate and question cards, their callbacks and the reply route (docs/contracts/M3b.md §10; M3b-D20, D29).

Contract:
- The four builders are pure: no clock, no database, no environment. A card states the prompt, the body and what a timeout does
  ("Default at <UTC time>: reject": the builder has no clock, so it names the instant, not a countdown), except the report card
  (L-36: no countdown, no default line) and `confirm_l4` ("Reject if unanswered"). Text is plain, scrubbed of secret-shaped
  strings (pattern redaction only, so no environment read) and cut with `tg_cut`.
- Every card about a run opens with `run_header(run_id, revision, step_id)` (M4b-D17, B-49): `#<last 6 of the run id> · rev <n> ·
  <step_id>`. A gate card, its settled and restored edits take it from the payload; a question card and its edits take the run,
  revision and step they are given and have none without a run.
- Callback data follows M2a §9.5: `gate:<approve|reject|edit>:<26 of gate_id>-<sha8>`, `gate:choose:<26>-<sha8>-<i>`,
  `q:opt:<26 of question_id>-<i>` and `q:default:<26 of batch_id>`; at most 53 bytes. `sha8` is the keyed tag
  `chat_tag(k_chat, payload_sha256)`: the first 8 hex digits of `HMAC_SHA256(k_chat, <the gate's payload_sha256 as ASCII>)`,
  never a prefix of the plain digest (docs/contracts/M7.md §16 item 31). `k_chat` is `tag_key.derive(<DSA_TAG_KEY's 32
  bytes>, tag_key.CHAT)`; `gate_card` and `gate_restored_edit` take it as the required keyword `chat_key` (the caller reads
  the key, so the builders stay pure), and `chat_tag` refuses anything but 32 `bytes`, the key never in its message.
- A button press reads the row (`dsa_gateway` has SELECT on `core.gates` and `core.questions`). A `sha8` that differs from
  `chat_tag(derive(config.tag_key, CHAT), <the row's payload_sha256>)` answers "This card is out of date" and writes no
  command. Otherwise it inserts a `gate_decision` or `answer` command with the row's FULL sha (the pump checks it again).
  `gate:edit` writes none: it asks for a reply.
- M5b Revision 11 B6 (text and buttons only; the payload, its hash and the callback grammar are unchanged; the builders read no
  `data_policy`):
  - `plan`: with a pre-registration (validated as `plan.ir.Preregistration`, else `ValueError`) a `Pre-registration:` block comes
    after the budget line. Each value is printed only when `engine.state.shown_under_local_only` shows it under every policy,
    else `withheld`; hypothesis claims and the primary metric are never printed. `Locks when you approve.`, or `Locks after
    <producer ids>.` when a value is a `$steps.` reference (a reference that names no step of the plan is a `ValueError`). With
    a `critic_status` the `Critic notes:` block becomes `Plan review: <status>` (or `UNREVIEWED_PLAN`) and at most three notes; an
    `unreviewed` plan with default `approve` has no default line (it is never auto-approved).
  - `method_choice`: `why_not` under its option; the timeout line names the default's label; the last button row is `Use default
    (<label>)` (`choose` of the default's index, when there is a default) and `Stop` (`reject`).
  - `deviation`: a `Field:` line unless `*`; a scheduler (`*`) deviation leaves out a None side with no withheld flag and the
    `Reason:` that copies the prompt; buttons `Acknowledge deviation` and `Keep the plan`.
  - `review` with findings: a `Findings:` block, buttons `Continue anyway` and `Stop this step`.
  - `report`: the preview is printed only when it differs from the prompt.
- A reply to a tracked card of kind `gate` or `question` (`on_card_reply`) is parsed by `parse_assignments` (one `name=value` per
  line, the value JSON-decoded, else a string). A gate reply is an `edit` of the plan's parameters; a question reply is `values`.
- `register()` adds the `gate` and `q` namespaces to `handlers.CALLBACKS`. The store behind `Deps.store` must offer `gate_row`,
  `question_row` and `tracked_card` (the `read_*` functions below are their SQL).
"""
from __future__ import annotations

import hmac
import json
import math
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from ds_agents.engine.program import QuestionAnswer, QuestionItem
from ds_agents.engine.state import shown_under_local_only
from ds_agents.gateway.callbacks import format_callback
from ds_agents.payloads import (
    AnswerCommand,
    Button,
    GateDecisionCommand,
    TgEdit,
    TgRef,
    TgSend,
    TgTarget,
    Track,
    cut_chars,
    fmt_duration,
    fmt_usd,
    tg_cut,
)
from ds_agents.plan.ir import Preregistration
from ds_agents.redact import scrub_text
from ds_agents.tag_key import CHAT, derive

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from telegram import CallbackQuery, Message

    from ds_agents.engine.gates import GatePayload
    from ds_agents.gateway.handlers import Deps
    from ds_agents.plan.ir import Json

__all__ = ["UNREVIEWED_PLAN",
           "AssignmentSyntax", "GateCardRow", "QuestionCardRow", "TrackedCard", "chat_tag", "gate_card", "gate_restored_edit",
           "gate_settled_edit", "item_name",
           "on_card_reply", "parse_assignments", "question_card", "question_hidden_edit", "question_settled_edit",
           "read_gate_row", "read_question_row", "read_tracked_card", "register", "run_header"]

UNREVIEWED_PLAN = "Plan not reviewed: the plan critic could not run, so the plan waited for your approval"
HIDDEN_NOTE = "No longer needed: the plan changed"
STALE = "This card is out of date"
EDIT_HELP = "Reply to this card with `name=value` lines"
EXAMPLE = "Reply with one name=value per line, for example:\nalpha=0.05\nmetric=\"auc\""
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*|[0-9]+")        # a name, or an item's position
_ITEM_NAME = re.compile(r"([A-Za-z_][A-Za-z0-9_.-]*): ")
_GATE_ARG = re.compile(r"([0-9A-HJKMNP-TV-Z]{26})-([0-9a-f]{8})(?:-([0-9]{1,3}))?")
_Q_ARG = re.compile(r"([0-9A-HJKMNP-TV-Z]{26})-([0-9]{1,3})")
_ID26 = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
_STATUS_LINE = {
    "approved": "✅ Approved", "rejected": "❌ Rejected", "edited": "✏️ Edited", "expired": "⌛ Expired",
    "cancelled": "🚫 Cancelled", "hidden": "➖ " + HIDDEN_NOTE}
_GLYPH = {"plan": "📋", "approve_l2": "🔐", "approve_l3": "🔐", "confirm_l4": "⛔", "review": "🔎", "deviation": "⚠️",
          "method_choice": "🔀", "report": "📄", "phase": "🚦"}
_MAX_BUTTON_ROWS = 7                         # one row of eight is kept for "Use defaults" / "Reject"


# --- rendering ---------------------------------------------------------------------------------------------------------------


def run_header(run_id: str, revision: int | None, step_id: str | None = None) -> str:
    """The first line of every card about a run (M4b-D17, B-49): `#<run tag> · rev <revision> · <step_id>`. The tag is the last
    6 characters of the run id (random in a ULID), so two runs with one goal are told apart. A part that is None is left out."""
    parts = [f"#{run_id[-6:]}"]
    if revision is not None:
        parts.append(f"rev {revision}")
    if step_id:
        parts.append(step_id)
    return " · ".join(parts)


def _money(usd: float) -> str:
    return fmt_usd(Decimal(str(usd))) or "$0"


def _header(payload: GatePayload) -> str:
    return run_header(payload.run_id, payload.revision, payload.step_id)


def _fit(text: str) -> str:
    return tg_cut(scrub_text(text, secrets={}))


def _bullets(title: str, lines: Sequence[str]) -> list[str]:
    return [title, *(f" • {line}" for line in lines)] if lines else []


def _steps_strings(value: Any) -> Iterator[str]:
    """Every string anywhere in a JSON value that starts with `$steps.` (a reference to a step's output)."""
    if isinstance(value, str):
        if value.startswith("$steps."):
            yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _steps_strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _steps_strings(item)


def _prereg_lines(raw: Any, step_ids: Sequence[str]) -> list[str]:
    """B6.1's block: only what `shown_under_local_only` shows under every policy; texts and the metric stay on the PC."""
    try:
        block = Preregistration.model_validate(raw)
    except ValueError:                             # pydantic's ValidationError; its message can quote the values, so none is kept
        raise ValueError("the plan's pre-registration does not validate as a Preregistration") from None
    ids = tuple(h.id for h in block.hypotheses)

    def shown(path: str, value: Any) -> str:
        return str(value) if shown_under_local_only(path, value, locked_ids=ids) else "withheld"

    lines = ["Pre-registration:"]
    for h in block.hypotheses:
        alpha = shown(f"hypotheses.{h.id}.alpha", h.alpha) if h.alpha is not None else shown("alpha", block.alpha)
        lines.append(f" • {h.id}: {shown(f'hypotheses.{h.id}.sided', h.sided)}, α {alpha}")
    lines.append(f" • α {shown('alpha', block.alpha)} · multiplicity {shown('multiplicity', block.multiplicity)}"
                 f" · stop rule {shown('stop_rule', block.stop_rule)}")
    lines.append(" • Primary metric and hypothesis texts: on the PC (not sent to Telegram)")
    producers: set[str] = set()
    for ref in _steps_strings(raw):
        owners = [i for i in step_ids if ref.startswith(f"$steps.{i}.")]
        if not owners:
            raise ValueError("a $steps. reference of the pre-registration names no step of the plan")
        producers.add(max(owners, key=len))
    lines.append(f"Locks after {', '.join(sorted(producers))}." if producers else "Locks when you approve.")
    return lines


def _body_lines(payload: GatePayload) -> list[str]:
    body = payload.body
    kind = body.kind
    if kind == "plan":
        steps = [f"{s.id}: {s.title} ({s.level}, {_money(s.usd)}" + (f", ~{fmt_duration(s.eta_s)}" if s.eta_s is not None else "")
                 + ")" for s in body.steps]
        lines = _bullets("Steps:", steps)
        lines.append(f"Budget {_money(body.budget_usd)}" + (f" · ~{fmt_duration(body.eta_s)}" if body.eta_s is not None else ""))
        if body.preregistration is not None:
            lines += _prereg_lines(body.preregistration, [s.id for s in body.steps])
        lines += _bullets("Side effects:", body.side_effects)
        if body.critic_status is None:
            lines += _bullets("Critic notes:", body.critic_notes)
        else:
            lines.append("⚠️ " + UNREVIEWED_PLAN if body.critic_status == "unreviewed" else f"Plan review: {body.critic_status}")
            lines += [f" • {note}" for note in body.critic_notes[:3]]
        lines += _bullets("Changed since the last revision:", body.diff)
        if body.cookbooks:
            lines.append("Editable parameters of: " + ", ".join(body.cookbooks))
        return lines
    if kind == "approve_l2":
        return [f"Target: {body.target}", f"Purpose: {body.purpose}", f"Cost: {_money(body.usd)}"]
    if kind == "approve_l3":
        return _bullets("Writes:", [f"{w.target}" + (f", {w.rows} rows" if w.rows is not None else "")
                                    + (f", {w.files} files" if w.files is not None else "") for w in body.writes])
    if kind == "confirm_l4":
        return _bullets("This will affect, exactly:", body.objects)
    if kind == "deviation":
        scheduler = body.field == "*"
        lines = [] if scheduler else [f"Field: {body.field}"]
        if body.locked_withheld:
            lines.append("locked withheld: data_policy local_only")
        elif not (scheduler and body.locked is None):
            lines.append(f"Locked: {json.dumps(body.locked, sort_keys=True)}")
        if body.proposed_withheld:
            lines.append("proposed withheld: data_policy local_only")
        elif not (scheduler and body.proposed is None):
            lines.append(f"Proposed: {json.dumps(body.proposed, sort_keys=True)}")
        if not (scheduler and body.reason == payload.prompt[:500]):
            lines.append(f"Reason: {body.reason}")
        return lines
    if kind == "method_choice":
        lines = ["Options:"]
        for o in body.options:
            lines.append(f" • {o.label}")
            if o.why_not:
                lines.append(f"   {o.why_not}")
        return lines
    if kind == "report":
        lines = [body.preview] if body.preview and body.preview != payload.prompt else []
        lines += _bullets("Numbers cut for lack of a source:", body.cut_numbers)
        lines += _bullets("Conflicts:", body.conflicts)
        return lines
    if kind == "review":
        return _bullets("Outputs:", [o.name for o in body.outputs]) + _bullets("Findings:", body.findings)
    return [body.summary, f"Next: {body.next_phase}"]            # phase


def _default_line(payload: GatePayload, default_action: str, deadline_at: datetime | None) -> str | None:
    kind = payload.kind
    if kind == "report":
        return None                                               # L-36: no countdown, no "default: approve"
    if kind == "confirm_l4":
        return "Reject if unanswered."
    if kind == "plan" and payload.body.critic_status == "unreviewed" and default_action == "approve":
        return None                                               # never auto-approved (M5a §10.2's _reviewed)
    if deadline_at is None:
        return "No deadline: this waits for you."
    when = deadline_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
    if default_action == "choose_default" and getattr(payload.body, "default_option", None) is not None:
        label = next(o.label for o in payload.body.options if o.id == payload.body.default_option)
        return f"If you do not answer by {when}, {label} is used and flagged."
    if default_action == "choose_default":
        what = f"choose {getattr(payload.body, 'default_option', None)}"
    else:
        what = default_action
    return f"Default at {when}: {what}."


CHOICE_REPLY = "Too many options for buttons: reply to this card with choice=<option id>."
_CHAT_KEY_BYTES = 32


def chat_tag(chat_key: bytes, payload_sha256: str) -> str:
    """The 8 hex digits a gate button carries (M7 §16 item 31): the first 8 of `HMAC_SHA256(chat_key, <the digest as ASCII>)`,
    so no guess at a payload can be checked against a button. `chat_key` is k_chat, exactly 32 `bytes`, else `ValueError`
    (its message never holds the key)."""
    if type(chat_key) is not bytes or len(chat_key) != _CHAT_KEY_BYTES:
        raise ValueError(f"chat_key must be exactly {_CHAT_KEY_BYTES} bytes (k_chat, derived from DSA_TAG_KEY)")
    return hmac.new(chat_key, payload_sha256.encode("ascii"), "sha256").hexdigest()[:8]


def _gate_arg(gate_id: str, tag: str) -> str:
    return f"{gate_id.removeprefix('gate_')}-{tag}"


def _gate_buttons(gate_id: str, payload: GatePayload, tag: str, *, confirmable: bool = True) -> tuple[tuple[Button, ...], ...]:
    arg = _gate_arg(gate_id, tag)

    def button(text: str, action: str, suffix: str = "") -> Button:
        return Button(text=text, callback_data=format_callback("gate", action, arg + suffix))

    kind = payload.kind
    if not confirmable:
        return ((button("❌ Reject", "reject"),),)
    if kind == "method_choice":
        options = [button(cut_chars(o.label, 30), "choose", f"-{i}") for i, o in enumerate(payload.body.options)]
        rows = [tuple(options[i:i + 2]) for i in range(0, len(options), 2)]
        if len(rows) > _MAX_BUTTON_ROWS:
            rows = []                      # too many for one card: the options stay listed in the text, Reject stays
        last = (button("⏹ Stop", "reject"),)
        if (default := payload.body.default_option) is not None:
            index = next(i for i, o in enumerate(payload.body.options) if o.id == default)
            use = button(cut_chars(f"✅ Use default ({payload.body.options[index].label})", 40), "choose", f"-{index}")
            last = (use, *last)
        return (*rows, last)
    if kind == "deviation":
        return ((button("✅ Acknowledge deviation", "approve"), button("↩️ Keep the plan", "reject")),)
    if kind == "review" and payload.body.findings:
        return ((button("▶️ Continue anyway", "approve"), button("⏹ Stop this step", "reject")),)
    approve = button("✅ Confirm" if kind == "confirm_l4" else "✅ Approve", "approve")
    if kind == "plan":
        return ((approve, button("✏️ Edit", "edit"), button("❌ Reject", "reject")),)
    return ((approve, button("❌ Reject", "reject")),)


def gate_card(chat_id: int, gate_id: str, payload: GatePayload, payload_sha256: str, *, chat_key: bytes, default_action: str,
              deadline_at: datetime | None, reply_to_message_id: int | None = None) -> TgSend:
    """The card of an open gate: prompt, body, the timeout's consequence, and the buttons of its kind, each carrying
    `chat_tag(chat_key, payload_sha256)` (M7 §16 item 31; `chat_key` is k_chat, required, no default)."""
    tag = chat_tag(chat_key, payload_sha256)
    lines = [_header(payload), f"{_GLYPH[payload.kind]} {payload.title}", payload.prompt, *_body_lines(payload)]
    if payload.kind == "method_choice" and (len(payload.body.options) + 1) // 2 > _MAX_BUTTON_ROWS:
        lines.append(CHOICE_REPLY)                                  # no option buttons fit: the reply route is the way to choose
    if (default := _default_line(payload, default_action, deadline_at)) is not None:
        lines.append(default)
    track = Track(kind="gate", run_id=payload.run_id, gate_id=gate_id, step_id=payload.step_id, revision=payload.revision)
    full = "\n".join(line for line in lines if line)
    text, confirmable = _fit(full), True
    if payload.kind == "confirm_l4" and text != scrub_text(full, secrets={}):       # the list was cut: never offer Confirm (D17)
        notice = "The list of objects is too long for one card, so it cannot be confirmed here. Reject it, or ask for fewer."
        text, confirmable = _fit("\n".join([*lines[:2], notice, *lines[2:]])), False
    return TgSend(chat_id=chat_id, text=text, buttons=_gate_buttons(gate_id, payload, tag, confirmable=confirmable),
                  track=track, reply_to_message_id=reply_to_message_id)


def gate_restored_edit(gate_id: str, payload: GatePayload, payload_sha256: str, *, chat_key: bytes, default_action: str,
                       deadline_at: datetime | None) -> TgEdit:
    """The card of an open gate whose buttons come back (it was hidden, its key returned): the card as `gate_card` made it,
    under the same required `chat_key`."""
    card = gate_card(0, gate_id, payload, payload_sha256, chat_key=chat_key, default_action=default_action,
                     deadline_at=deadline_at)
    return TgEdit(target=TgTarget(kind="gate", gate_id=gate_id), text=card.text, buttons=card.buttons)


def gate_settled_edit(gate_id: str, payload: GatePayload, status: str, decided_by: str, *, note: str = "") -> TgEdit:
    """The card of a gate that is no longer open: its title and outcome, no buttons."""
    if status not in _STATUS_LINE:
        raise ValueError(f"unknown gate status {status!r}")
    outcome = _STATUS_LINE[status] + (f" by {decided_by}" if decided_by and status != "hidden" else "")
    lines = [_header(payload), f"{_GLYPH[payload.kind]} {payload.title}", outcome + (f". {note}" if note else "")]
    return TgEdit(target=TgTarget(kind="gate", gate_id=gate_id), text=_fit("\n".join(lines)))


def item_name(item: QuestionItem) -> str | None:
    """The reply name of an item: the `name` of a text that starts `name: `; None for an item with no such lead."""
    found = _ITEM_NAME.match(item.text)
    return found.group(1) if found else None


def _item_lines(n: int, item: QuestionItem, answer: QuestionAnswer | None) -> list[str]:
    lines = [f"{n}. {item.text}"]
    if answer is not None:
        shown = answer.option if answer.option is not None else json.dumps(answer.value)
        return [*lines, f"   → {shown} ({answer.status})"]
    if item.options:
        lines.append("   Options: " + ", ".join(item.options))
    if item.default_option is not None:
        lines.append(f"   Default: {item.default_option}" + (f" ({item.consequence})" if item.consequence else ""))
    else:
        lines.append("   No default: waiting for you.")
    return lines


def _question_buttons(items: Sequence[QuestionItem], answered: set[str]) -> tuple[tuple[Button, ...], ...] | None:
    """The option buttons; None when they do not fit one card (the name=value reply route remains)."""
    rows: list[tuple[Button, ...]] = []
    for n, item in enumerate(items, 1):
        if item.question_id in answered or not item.options:
            continue
        qid = item.question_id.removeprefix("q_")
        row = [Button(text=cut_chars((f"{n}. " if len(items) > 1 else "") + option, 40),
                      callback_data=format_callback("q", "opt", f"{qid}-{i}")) for i, option in enumerate(item.options)]
        rows += [tuple(row[i:i + 3]) for i in range(0, len(row), 3)]
    return tuple(rows) if len(rows) <= _MAX_BUTTON_ROWS else None


def _defaults_row(batch_id: str, items: Sequence[QuestionItem], answered: set[str]) -> tuple[Button, ...]:
    if any(i.default_option is not None and i.question_id not in answered for i in items):
        return (Button(text="✅ Use defaults", callback_data=format_callback("q", "default", batch_id.removeprefix("b_"))),)
    return ()


def question_card(chat_id: int, batch_id: str, items: Sequence[QuestionItem], *, deadline_at: datetime | None,
                  reply_to_message_id: int | None = None, run_id: str | None = None, revision: int | None = None,
                  step_id: str | None = None) -> TgSend:
    """One card for a batch: each question with its options and default, a button per option and "Use defaults". `run_id` and
    `step_id` (not in §10.1's signature) fill the `Track` and the run header; `revision` is the batch's plan revision, if any."""
    lines = [run_header(run_id, revision, step_id)] if run_id is not None else []
    lines.append("❓ " + ("Question" if len(items) == 1 else f"{len(items)} questions"))
    for n, item in enumerate(items, 1):
        lines += _item_lines(n, item, None)
    buttons = _question_buttons(items, set())
    if buttons is None or any(not i.options for i in items):
        lines.append("Reply to this card with name=value lines (a number works for an item with no name).")
    if deadline_at is not None:
        lines.append("Defaults apply at " + deadline_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC") + ".")
    rows = (*(buttons or ()), *(r for r in (_defaults_row(batch_id, items, set()),) if r))
    return TgSend(chat_id=chat_id, text=_fit("\n".join(lines)), buttons=rows,
                  track=Track(kind="question", run_id=run_id, batch_id=batch_id, step_id=step_id),
                  reply_to_message_id=reply_to_message_id)


def question_settled_edit(batch_id: str, items: Sequence[QuestionItem], answers: Sequence[QuestionAnswer], *,
                          run_id: str | None = None, revision: int | None = None, step_id: str | None = None) -> TgEdit:
    """The batch card after some questions were settled: the answers shown, buttons only for what is still open. With `run_id`
    the edit keeps the B-49 run header, as `question_card` has it (the edit replaces the whole text)."""
    done = {a.question_id: a for a in answers}
    lines = [run_header(run_id, revision, step_id)] if run_id is not None else []
    lines += ["❓ " + ("Question" if len(items) == 1 else f"{len(items)} questions")]
    for n, item in enumerate(items, 1):
        lines += _item_lines(n, item, done.get(item.question_id))
    if len(done) == len(items):
        lines.append("✅ Settled.")
    answered = set(done)
    buttons = _question_buttons(items, answered)
    if buttons is None and len(done) < len(items):
        lines.append("Reply to this card with name=value lines (a number works for an item with no name).")
    rows = (*(buttons or ()), *(r for r in (_defaults_row(batch_id, items, answered),) if r))
    return TgEdit(target=TgTarget(kind="question", batch_id=batch_id), text=_fit("\n".join(lines)), buttons=rows)


def question_hidden_edit(batch_id: str, items: Sequence[QuestionItem], note: str = HIDDEN_NOTE, *,
                         run_id: str | None = None, revision: int | None = None, step_id: str | None = None) -> TgEdit:
    """A question card with no buttons and a note: a scheduler question the plan no longer derives (its row stays open), or a
    cancelled one. With `run_id` it keeps the B-49 run header."""
    head = run_header(run_id, revision, step_id) + "\n" if run_id is not None else ""
    text = head + "❓ " + " / ".join(cut_chars(i.text, 60) for i in items) + "\n➖ " + note
    return TgEdit(target=TgTarget(kind="question", batch_id=batch_id), text=_fit(text))


# --- replies -----------------------------------------------------------------------------------------------------------------


class AssignmentSyntax(ValueError):
    """A reply that is not `name=value` lines."""


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):        # 1e999 overflows to inf
        raise ValueError(f"{text} is not finite")
    return value


def parse_assignments(text: str) -> dict[str, Json]:
    """One `name=value` per line (blank lines ignored); the value is JSON-decoded, else the string as typed."""
    out: dict[str, Json] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        name, eq, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if not eq or not _NAME.fullmatch(name) or not value:
            raise AssignmentSyntax(f"I could not read {cut_chars(line, 60)!r}. {EXAMPLE}")
        try:
            out[name] = json.loads(value, parse_constant=_no_constant, parse_float=_finite)
        except ValueError:
            out[name] = value
    if not out:
        raise AssignmentSyntax(EXAMPLE)
    return out


# --- reads (the SQL of the store's methods) ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class GateCardRow:
    gate_id: str
    run_id: str
    payload_sha256: str
    status: str
    payload: dict[str, Json]


@dataclass(frozen=True)
class QuestionCardRow:
    question_id: str
    batch_id: str
    run_id: str
    options: tuple[str, ...]


@dataclass(frozen=True)
class TrackedCard:
    kind: str                      # "gate" or "question"
    run_id: str | None
    gate_id: str | None
    batch_id: str | None


async def read_gate_row(conn: AsyncConnection, gate_id: str) -> GateCardRow | None:
    cur = await conn.execute("SELECT id, run_id, payload_sha256, status, payload FROM core.gates WHERE id = %s", (gate_id,))
    row = await cur.fetchone()
    return None if row is None else GateCardRow(*row)


async def read_question_row(conn: AsyncConnection, question_id: str) -> QuestionCardRow | None:
    cur = await conn.execute("SELECT id, batch_id, run_id, options FROM core.questions WHERE id = %s", (question_id,))
    row = await cur.fetchone()
    return None if row is None else QuestionCardRow(row[0], row[1], row[2], tuple(o["id"] for o in row[3]))


async def read_tracked_card(conn: AsyncConnection, chat_id: int, message_id: int) -> TrackedCard | None:
    cur = await conn.execute(
        "SELECT kind, run_id, gate_id, batch_id FROM core.tg_messages WHERE chat_id = %s AND message_id = %s "
        "AND kind IN ('gate', 'question') AND gone_at IS NULL", (chat_id, message_id))
    row = await cur.fetchone()
    return None if row is None else TrackedCard(*row)


# --- callbacks and replies ---------------------------------------------------------------------------------------------------

_PRESSED = {"approve": "Approve requested", "reject": "Reject requested", "choose": "Choice requested"}


async def _queue(deps: Deps, query: CallbackQuery, kind: str, payload: GateDecisionCommand | AnswerCommand, run_id: str | None,
                 answer: str) -> str:
    from ds_agents.gateway import handlers

    inserted = await deps.store.insert_command(kind, payload.model_dump(mode="json", exclude_none=True),
                                               actor=f"telegram:{query.from_user.id}", run_id=run_id,
                                               dedupe_key=f"cb:{query.id}")
    if inserted and query.message is not None and (warning := await handlers._queued_warning(deps)):
        await handlers._send(query.get_bot(), query.message.chat.id, warning)
    return answer


async def _gate_button(deps: Deps, query: CallbackQuery, action: str, arg: str) -> str | None:
    found = _GATE_ARG.fullmatch(arg)
    if found is None or action not in ("approve", "reject", "edit", "choose") or query.message is None:
        return None
    row = await deps.store.gate_row("gate_" + found.group(1))
    if row is None:
        return None
    if chat_tag(derive(deps.config.tag_key, CHAT), row.payload_sha256) != found.group(2):      # M7 §16 item 31: keyed tag
        return STALE
    if action == "edit":
        return EDIT_HELP
    option = None
    if action == "choose":
        from ds_agents.engine.gates import GatePayload

        options = getattr(GatePayload.model_validate(row.payload).body, "options", ())
        index = found.group(3)
        if index is None or int(index) >= len(options):
            return None
        option = options[int(index)].id
    elif found.group(3) is not None:
        return None
    command = GateDecisionCommand(gate_id=row.gate_id, action=action, payload_sha256=row.payload_sha256, option=option,
                                  reply_to=TgRef(chat_id=query.message.chat.id, message_id=query.message.message_id))
    return await _queue(deps, query, "gate_decision", command, row.run_id, _PRESSED[action])


async def _question_button(deps: Deps, query: CallbackQuery, action: str, arg: str) -> str | None:
    if query.message is None:
        return None
    reply_to = TgRef(chat_id=query.message.chat.id, message_id=query.message.message_id)
    if action == "default":
        if _ID26.fullmatch(arg) is None:
            return None
        command = AnswerCommand(batch_id="b_" + arg, use_defaults=True, reply_to=reply_to)
        return await _queue(deps, query, "answer", command, None, "Defaults requested")
    found = _Q_ARG.fullmatch(arg)
    if action != "opt" or found is None:
        return None
    row = await deps.store.question_row("q_" + found.group(1))
    if row is None or int(found.group(2)) >= len(row.options):
        return None
    command = AnswerCommand(batch_id=row.batch_id, question_id=row.question_id, option=row.options[int(found.group(2))],
                            reply_to=reply_to)
    return await _queue(deps, query, "answer", command, row.run_id, "Answer sent")


async def on_card_reply(deps: Deps, message: Message, card: TrackedCard) -> None:
    """A reply to a gate or question card: `name=value` lines become an `edit` of the plan's parameters or the `values` of an
    answer. Bad syntax is answered with an example and writes nothing."""
    from ds_agents.engine.gates import GatePayload
    from ds_agents.gateway import handlers

    bot, chat_id = message.get_bot(), message.chat_id
    try:
        assignments = parse_assignments(message.text or "")
    except AssignmentSyntax as error:
        await handlers._send(bot, chat_id, str(error))
        return
    reply_to = TgRef(chat_id=chat_id, message_id=message.message_id)
    key = f"tg:{chat_id}:{message.message_id}"
    actor = f"telegram:{message.from_user.id}"
    if card.kind == "question":
        answer = AnswerCommand(batch_id=card.batch_id, values=assignments, reply_to=reply_to)
        await deps.store.insert_command("answer", answer.model_dump(mode="json", exclude_none=True), actor=actor,
                                        run_id=card.run_id, dedupe_key=key)
        return
    row = await deps.store.gate_row(card.gate_id)
    if row is None:
        await handlers._send(bot, chat_id, handlers.INVALID_BUTTON)
        return
    payload = GatePayload.model_validate(row.payload)
    if payload.kind == "method_choice":
        ids = {o.id for o in payload.body.options}
        if set(assignments) != {"choice"} or str(assignments["choice"]) not in ids:
            await handlers._send(bot, chat_id, CHOICE_REPLY)
            return
        command = GateDecisionCommand(gate_id=row.gate_id, action="choose", payload_sha256=row.payload_sha256,
                                      option=str(assignments["choice"]), reply_to=reply_to)
        await deps.store.insert_command("gate_decision", command.model_dump(mode="json", exclude_none=True), actor=actor,
                                        run_id=row.run_id, dedupe_key=key)
        return
    cookbooks = getattr(payload.body, "cookbooks", ())
    params: dict[str, dict[str, Json]] = {}
    for name, value in assignments.items():
        if len(cookbooks) == 1:
            cookbook, param = cookbooks[0], name
        else:
            cookbook, dot, param = name.rpartition(".")
            if not dot:
                await handlers._send(bot, chat_id, f"This plan has several cookbooks ({', '.join(cookbooks)}): write "
                                                   "cookbook.param=value.")
                return
        params.setdefault(cookbook, {})[param] = value
    command = GateDecisionCommand(gate_id=row.gate_id, action="edit", payload_sha256=row.payload_sha256,
                                  changes={"params": params}, reply_to=reply_to)
    await deps.store.insert_command("gate_decision", command.model_dump(mode="json", exclude_none=True), actor=actor,
                                    run_id=row.run_id, dedupe_key=key)


def register() -> None:
    """Add the `gate` and `q` namespaces to the gateway's callback table (once; calling it again changes nothing)."""
    from ds_agents.gateway import handlers

    handlers.CALLBACKS["gate"] = _gate_button
    handlers.CALLBACKS["q"] = _question_button
