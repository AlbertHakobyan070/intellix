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
    `unreviewed` plan with default `approve` has no default line (it is never auto-approved). Each of `notes` (platform text,
    M4b Revision 31 F1) is one line before `Steps:`, under every data policy.
  - `method_choice`: `why_not` under its option; the timeout line names the default's label; the last button row is `Use default
    (<label>)` (`choose` of the default's index, when there is a default) and `Stop` (`reject`).
  - `deviation`: a `Field:` line unless `*`; a scheduler (`*`) deviation leaves out a None side with no withheld flag and the
    `Reason:` that copies the prompt; buttons `Acknowledge deviation` and `Keep the plan`.
  - `review` with findings: a `Findings:` block, buttons `Continue anyway` and `Stop this step`.
  - `report`: the preview is printed only when it differs from the prompt.
- Plain cards (docs/contracts/M7.md §32.5, M4b Revision 30 item 5; ADR-0018 1.4, 1.5). Every builder takes the required keyword
  `console: bool` (no default): true when the console URL is configured, which `console_configured()` reads from
  `DS_WEBAPP_PUBLIC_URL` by `gateway/config.py`'s rule (empty or unset: false; not an https URL without a trailing "/":
  `ValueError`, as the gateway refuses to start). With `console` false every card is exactly as before (the header first, the
  `name=value` hints), because a reply is then the only way to answer. With `console` true:
  - the run header is the **last** line of every card and edit, never cut off (the body is cut to leave room for it);
  - a question card opens with one plain sentence: `"<step title>" stopped: <failure_sentence>` when an item is a
    `StepFailedAsk`; else `The crew needs <n> answer(s) to plan your run.` when the batch has no step or every item is a
    `ParamAsk`; else `The crew needs <n> answer(s) for "<step title>".` (`question_card` and `question_settled_edit` take the
    optional `step_title`; a caller that gives none gets the step id there). Each item is `<k>. <label>` (`ParamAsk.label`,
    else its bare `param`; a `StepFailedAsk`'s step title; the stored text when `ask` is None), then
    `   Default: <option_label of the default>` or `   No default: waiting for you.`; options are listed (by label) only when
    their buttons do not fit. No line prints `name=value`, `not_sure` or a `<cookbook>.<param>` id of a `ParamAsk`. Option
    buttons carry `option_label`, cut at 40 characters; their callbacks are unchanged. A settled edit shows an answer by its
    option's label; a batch with nothing open opens with `✅ Settled.`;
  - a gate card has no `✏️ Edit` button and no `CHOICE_REPLY` line (the form edits and chooses); every other button stays.
  `option_label` is §32.2's table (`not_sure`, a bool's Yes/No, an enum's `value_labels`, a failed step's three answers, else the
  id); `FAILURE_WORDS` is the fixed sentence of each `Failure`, `budget`'s naming the `short_of` kinds by `_KIND_WORDS` (a copy
  of `engine/schedule.py`'s, pinned by a parity test), or "budget" when the ask names none.
- M7 §32.15 B.3 in Telegram (UX-9, wave 25b): `chat_payload(payload, data_policy)` is the payload a gate card of a run under
  `data_policy` renders (the caller reads the run's policy; the builders stay pure). `cloud_ok`, or a kind other than `plan`:
  the payload itself. Otherwise each `body.diff` line `param <id>: <old> -> <new>` (`engine.gates.plan_diff`'s) either side of
  which holds a string, or which does not parse back, is `param <id> changed`, with no values: it reads no profile and no
  catalogue, so it fails closed (every column type's value is a string or a list of strings; a string enum is masked too), and
  a number or bool line keeps its values. The plan review's `critic_notes` (a judge's finding quotes what it read, a real
  column name under `local_only` or one the critic saw unaliased) become one line `<n> review notes withheld: data_policy
  <policy>` (none: none); `critic_status` and its line stay. A plan with `notes` (M4b Revision 31 F1: an escalated plan whose
  planner-written claims the owner approves) and a masked diff line gains the last note `Changed values: on the PC (not sent
  to Telegram), data_policy <policy>`. Any other policy is a `ValueError`. The payload hash and the tag
  are the stored payload's, unchanged.
- A reply to a tracked card of kind `gate` or `question` (`on_card_reply`) is parsed by `parse_assignments` (one `name=value` per
  line, the value JSON-decoded, else a string). A reply to a question card also splits a line at whitespace followed by
  `<a reply name of its batch>=` (not `==`; `TrackedCard.names`, which `read_tracked_card` reads from the batch), outside a
  value's leading JSON, since Telegram may join pasted lines with a space; any other ` word=` stays in the value (F3, the lead,
  2026-11-26; docs/contracts/M7.md §32.5's note). A gate reply stays one item per line (its payload names no parameters). A gate
  reply is an `edit` of the plan's parameters; a question reply is `values`.
  It keeps working with the console configured, unadvertised.
- `register()` adds the `gate` and `q` namespaces to `handlers.CALLBACKS`. The store behind `Deps.store` must offer `gate_row`,
  `question_row` and `tracked_card` (the `read_*` functions below are their SQL).
"""
from __future__ import annotations

import hmac
import json
import math
import os
import re
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from ds_agents.engine.program import ParamAsk, QuestionAnswer, QuestionItem, StepFailedAsk
from ds_agents.engine.state import Failure, shown_under_local_only
from ds_agents.gateway.callbacks import format_callback
from ds_agents.payloads import (
    TG_LIMIT,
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
    tg_len,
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

__all__ = ["FAILURE_WORDS", "UNREVIEWED_PLAN",
           "AssignmentSyntax", "GateCardRow", "QuestionCardRow", "TrackedCard", "chat_payload", "chat_tag", "console_configured",
           "failure_sentence", "gate_card", "gate_restored_edit", "gate_settled_edit", "item_name",
           "on_card_reply", "option_label", "parse_assignments", "question_card", "question_hidden_edit",
           "question_settled_edit", "read_gate_row", "read_question_row", "read_tracked_card", "register", "run_header"]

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
_CONSOLE_URL = re.compile(r"https://[^\s/][^\s]*[^\s/]")      # gateway/config.py's rule for DS_WEBAPP_PUBLIC_URL

# --- plain cards (M7 §32.2, §32.5) ---------------------------------------------------------------------------------------------

FAILURE_WORDS: dict[Failure, str] = {
    "transient": "A temporary problem stopped it several times.",
    "acceptance_failed": "Its results did not pass their checks.",
    "timeout": "It ran out of time.",
    "oom": "It ran out of memory.",
    "budget": "It needs more {need} than the run has left.",
    "error": "It stopped with an error.",
    "drained": "It was stopped.", "superseded": "It was stopped.", "cancelled": "It was stopped.", "rejected": "It was stopped.",
}
_KIND_WORDS = {"llm_usd": "model spend", "tool_calls": "tool calls", "sandbox_seconds": "sandbox CPU time"}   # schedule.py's
NOT_SURE = "not_sure"                                         # M4b-D4's sentinel option (agents/intake.py NOT_SURE)
_NOT_SURE_LABEL = "I don't know: stop the run here"
_STEP_FAILED_LABELS = {"retry": "Try the step again", "skip": "Skip this step and go on without it", "abort": "Stop the run here"}
_BOOL_LABELS = {"true": "Yes", "false": "No"}
_SETTLED = "✅ Settled."


def console_configured() -> bool:
    """True when `DS_WEBAPP_PUBLIC_URL` holds the console's URL, by `gateway/config.py`'s rule: unset or blank is False; a value
    that is not an `https://` URL without a trailing "/" is a `ValueError` naming the variable (the gateway refuses it too)."""
    url = os.environ.get("DS_WEBAPP_PUBLIC_URL", "").strip()
    if not url:
        return False
    if not _CONSOLE_URL.fullmatch(url):
        raise ValueError("DS_WEBAPP_PUBLIC_URL must be an https:// URL without a trailing '/' (or unset)")
    return True


def failure_sentence(failure: Failure, short_of: Sequence[str] = ()) -> str:
    """`FAILURE_WORDS`' sentence of a failure; `budget` names the `short_of` kinds in words joined by "and" (as
    `Schedule.exhausted`'s prompt does), or "budget" when the ask names none."""
    return FAILURE_WORDS[failure].format(need=" and ".join(_KIND_WORDS[k] for k in short_of) or "budget")


def option_label(item: QuestionItem, option: str) -> str:
    """§32.2's label of an option id: `not_sure`'s sentence; a bool param's Yes/No; an enum value's `value_labels` entry; a failed
    step's three answers in words; anything else the id itself (so a free-text default shows as typed)."""
    ask = item.ask
    if option == NOT_SURE:
        return _NOT_SURE_LABEL
    if isinstance(ask, StepFailedAsk):
        return _STEP_FAILED_LABELS.get(option, option)
    if isinstance(ask, ParamAsk):
        if ask.type == "bool" and option in _BOOL_LABELS:
            return _BOOL_LABELS[option]
        return ask.value_labels.get(option, option)
    return option


def _item_label(item: QuestionItem) -> str:
    ask = item.ask
    if isinstance(ask, ParamAsk):
        return ask.label or ask.param
    if isinstance(ask, StepFailedAsk):
        return ask.step_title
    return item.text


def _plain_sentence(items: Sequence[QuestionItem], n_open: int, step_id: str | None, step_title: str | None) -> str:
    """The first line of a question card with the console (§32.5 item 1): a step batch is named by its title, by its id only
    when the caller gave no title."""
    failed = next((i.ask for i in items if isinstance(i.ask, StepFailedAsk)), None)
    if failed is not None:
        return f'"{failed.step_title}" stopped: {failure_sentence(failed.failure, failed.short_of)}'
    answers = f"{n_open} answer" + ("" if n_open == 1 else "s")
    if step_id is None or all(isinstance(i.ask, ParamAsk) for i in items):
        return f"The crew needs {answers} to plan your run."
    return f'The crew needs {answers} for "{step_title or step_id}".'


def _shown(body: str, footer: str | None) -> str:
    """The card's text: scrubbed and cut to Telegram's limit; a footer (the run header, with the console) is kept whole as the
    last line, the body cut to leave room for it."""
    if footer is None:
        return _fit(body)
    tail = "\n" + scrub_text(footer, secrets={})
    return tg_cut(scrub_text(body, secrets={}), TG_LIMIT - tg_len(tail)) + tail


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


_PARAM_LINE = re.compile(r"param (\S+?): (.*)", re.S)               # engine.gates.plan_diff's param line
_POLICIES = ("cloud_ok", "redacted", "local_only")


def _holds_text(value: Any) -> bool:
    if isinstance(value, str):
        return True
    if isinstance(value, dict):
        return any(_holds_text(v) for v in value.values())
    return isinstance(value, list) and any(_holds_text(v) for v in value)


def _masked(line: str) -> str:
    """A diff line as a run that is not `cloud_ok` shows it (module docstring, B.3)."""
    if (m := _PARAM_LINE.fullmatch(line)) is None:
        return line
    decoder = json.JSONDecoder()
    try:
        old, end = decoder.raw_decode(m[2])
        if m[2][end:end + 4] != " -> ":
            raise ValueError("no arrow")
        new = json.loads(m[2][end + 4:])
    except ValueError:                             # json.JSONDecodeError is one; fail closed
        return f"param {m[1]} changed"
    return f"param {m[1]} changed" if _holds_text(old) or _holds_text(new) else line


def chat_payload(payload: GatePayload, data_policy: str) -> GatePayload:
    """The payload a gate card of a run under `data_policy` renders: a column-typed param's diff line has no values and the
    review notes are withheld unless the run is `cloud_ok` (module docstring, M7 §32.15 B.3)."""
    if data_policy not in _POLICIES:
        raise ValueError(f"unknown data_policy {data_policy!r}")
    if data_policy == "cloud_ok" or payload.body.kind != "plan":
        return payload
    notes = payload.body.critic_notes           # a judge's finding quotes what it read: real names under local_only (review)
    diff = tuple(_masked(line) for line in payload.body.diff)
    pointer = (f"Changed values: on the PC (not sent to Telegram), data_policy {data_policy}",) if (
        payload.body.notes and diff != payload.body.diff) else ()          # M4b Rev 31 F1: the owner approves what is masked
    body = payload.body.model_copy(update={"diff": diff, "notes": (*payload.body.notes, *pointer), "critic_notes": (
        f"{len(notes)} review note{'s' if len(notes) != 1 else ''} withheld: data_policy {data_policy}",) if notes else ()})
    return payload.model_copy(update={"body": body})


def _body_lines(payload: GatePayload) -> list[str]:
    body = payload.body
    kind = body.kind
    if kind == "plan":
        steps = [f"{s.id}: {s.title} ({s.level}, {_money(s.usd)}" + (f", ~{fmt_duration(s.eta_s)}" if s.eta_s is not None else "")
                 + ")" for s in body.steps]
        lines = [*body.notes, *_bullets("Steps:", steps)]           # M4b Rev 31 F1 (L-164 R1): one line per note, first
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


def _gate_buttons(gate_id: str, payload: GatePayload, tag: str, *, console: bool,
                  confirmable: bool = True) -> tuple[tuple[Button, ...], ...]:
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
    if kind == "plan" and not console:
        return ((approve, button("✏️ Edit", "edit"), button("❌ Reject", "reject")),)
    return ((approve, button("❌ Reject", "reject")),)                # with the console the plan is edited in the form


def gate_card(chat_id: int, gate_id: str, payload: GatePayload, payload_sha256: str, *, chat_key: bytes, default_action: str,
              deadline_at: datetime | None, console: bool, reply_to_message_id: int | None = None) -> TgSend:
    """The card of an open gate: prompt, body, the timeout's consequence, and the buttons of its kind, each carrying
    `chat_tag(chat_key, payload_sha256)` (M7 §16 item 31; `chat_key` is k_chat, required, no default). With `console` (required)
    the run header is the last line, and neither Edit nor the choice reply is offered (M7 §32.5)."""
    tag = chat_tag(chat_key, payload_sha256)
    lines = [f"{_GLYPH[payload.kind]} {payload.title}", payload.prompt, *_body_lines(payload)]
    if not console and payload.kind == "method_choice" and (len(payload.body.options) + 1) // 2 > _MAX_BUTTON_ROWS:
        lines.append(CHOICE_REPLY)                                  # no option buttons fit: the reply route is the way to choose
    if (default := _default_line(payload, default_action, deadline_at)) is not None:
        lines.append(default)
    footer = _header(payload) if console else None
    if footer is None:
        lines.insert(0, _header(payload))
    track = Track(kind="gate", run_id=payload.run_id, gate_id=gate_id, step_id=payload.step_id, revision=payload.revision)
    full = "\n".join(line for line in lines if line)
    text, confirmable = _shown(full, footer), True
    uncut = scrub_text(full, secrets={}) + ("" if footer is None else "\n" + scrub_text(footer, secrets={}))
    if payload.kind == "confirm_l4" and text != uncut:                  # the list was cut: never offer Confirm (D17)
        notice = "The list of objects is too long for one card, so it cannot be confirmed here. Reject it, or ask for fewer."
        at = 2 if footer is None else 1                                   # after the title (and the header when it leads)
        text, confirmable = _shown("\n".join([*lines[:at], notice, *lines[at:]]), footer), False
    return TgSend(chat_id=chat_id, text=text,
                  buttons=_gate_buttons(gate_id, payload, tag, console=console, confirmable=confirmable),
                  track=track, reply_to_message_id=reply_to_message_id)


def gate_restored_edit(gate_id: str, payload: GatePayload, payload_sha256: str, *, chat_key: bytes, default_action: str,
                       deadline_at: datetime | None, console: bool) -> TgEdit:
    """The card of an open gate whose buttons come back (it was hidden, its key returned): the card as `gate_card` made it,
    under the same required `chat_key` and `console`."""
    card = gate_card(0, gate_id, payload, payload_sha256, chat_key=chat_key, default_action=default_action,
                     deadline_at=deadline_at, console=console)
    return TgEdit(target=TgTarget(kind="gate", gate_id=gate_id), text=card.text, buttons=card.buttons)


def gate_settled_edit(gate_id: str, payload: GatePayload, status: str, decided_by: str, *, console: bool,
                      note: str = "") -> TgEdit:
    """The card of a gate that is no longer open: its title and outcome, no buttons; the run header last with `console`."""
    if status not in _STATUS_LINE:
        raise ValueError(f"unknown gate status {status!r}")
    outcome = _STATUS_LINE[status] + (f" by {decided_by}" if decided_by and status != "hidden" else "")
    lines = [f"{_GLYPH[payload.kind]} {payload.title}", outcome + (f". {note}" if note else "")]
    text = _shown("\n".join(lines), _header(payload)) if console else _fit("\n".join([_header(payload), *lines]))
    return TgEdit(target=TgTarget(kind="gate", gate_id=gate_id), text=text)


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


def _console_item_lines(n: int, item: QuestionItem, answer: QuestionAnswer | None, *, list_options: bool) -> list[str]:
    """An item with the console (§32.5 item 2): its label, then its answer or its default, each by label."""
    lines = [f"{n}. {_item_label(item)}"]
    if answer is not None:
        shown = option_label(item, answer.option) if answer.option is not None else json.dumps(answer.value)
        return [*lines, f"   → {shown} ({answer.status})"]
    if item.options and list_options:
        lines.append("   Options: " + ", ".join(option_label(item, o) for o in item.options))
    if item.default_option is not None:
        lines.append(f"   Default: {option_label(item, item.default_option)}")
    else:
        lines.append("   No default: waiting for you.")
    return lines


def _question_buttons(items: Sequence[QuestionItem], answered: set[str], *,
                      console: bool) -> tuple[tuple[Button, ...], ...] | None:
    """The option buttons (with `console`, by `option_label`); None when they do not fit one card. Three per row, but with
    `console` a `step_failed` item's long answer labels go one per row (§32.14.2 ruling 2.8)."""
    rows: list[tuple[Button, ...]] = []
    for n, item in enumerate(items, 1):
        if item.question_id in answered or not item.options:
            continue
        qid = item.question_id.removeprefix("q_")
        row = [Button(text=cut_chars((f"{n}. " if len(items) > 1 else "") + (option_label(item, option) if console else option),
                                     40),
                      callback_data=format_callback("q", "opt", f"{qid}-{i}")) for i, option in enumerate(item.options)]
        per_row = 1 if console and isinstance(item.ask, StepFailedAsk) else 3
        rows += [tuple(row[i:i + per_row]) for i in range(0, len(row), per_row)]
    return tuple(rows) if len(rows) <= _MAX_BUTTON_ROWS else None


def _defaults_row(batch_id: str, items: Sequence[QuestionItem], answered: set[str]) -> tuple[Button, ...]:
    if any(i.default_option is not None and i.question_id not in answered for i in items):
        return (Button(text="✅ Use defaults", callback_data=format_callback("q", "default", batch_id.removeprefix("b_"))),)
    return ()


def question_card(chat_id: int, batch_id: str, items: Sequence[QuestionItem], *, deadline_at: datetime | None, console: bool,
                  reply_to_message_id: int | None = None, run_id: str | None = None, revision: int | None = None,
                  step_id: str | None = None, step_title: str | None = None, timeout_s: int | None = None) -> TgSend:
    """One card for a batch: each question with its options and default, a button per option and "Use defaults". `run_id` and
    `step_id` (not in §10.1's signature) fill the `Track` and the run header; `revision` is the batch's plan revision, if any.
    With `console` (required) the card is §32.5's plain card: a plain first line (naming the step by `step_title`, else its
    id), labels, the run header last. The deadline line is shown only when an item has a default, with `timeout_s` (the batch's)
    as how long after the ask it is (F2, 2026-11-26: a UTC time alone was read as local time)."""
    header = run_header(run_id, revision, step_id) if run_id is not None else None
    buttons = _question_buttons(items, set(), console=console)
    if console:
        lines = [_plain_sentence(items, len(items), step_id, step_title)]
        for n, item in enumerate(items, 1):
            lines += _console_item_lines(n, item, None, list_options=buttons is None)
    else:
        lines = [header] if header is not None else []
        lines.append("❓ " + ("Question" if len(items) == 1 else f"{len(items)} questions"))
        for n, item in enumerate(items, 1):
            lines += _item_lines(n, item, None)
        if buttons is None or any(not i.options for i in items):
            lines.append("Reply to this card with name=value lines (a number works for an item with no name).")
    if deadline_at is not None and any(i.default_option is not None for i in items):
        after = "" if timeout_s is None else f" ({fmt_duration(timeout_s)} after it was asked)"
        lines.append("Defaults apply at " + deadline_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC") + after + ".")
    rows = (*(buttons or ()), *(r for r in (_defaults_row(batch_id, items, set()),) if r))
    return TgSend(chat_id=chat_id, text=_shown("\n".join(lines), header if console else None), buttons=rows,
                  track=Track(kind="question", run_id=run_id, batch_id=batch_id, step_id=step_id),
                  reply_to_message_id=reply_to_message_id)


def question_settled_edit(batch_id: str, items: Sequence[QuestionItem], answers: Sequence[QuestionAnswer], *, console: bool,
                          run_id: str | None = None, revision: int | None = None, step_id: str | None = None,
                          step_title: str | None = None) -> TgEdit:
    """The batch card after some questions were settled: the answers shown, buttons only for what is still open. With `run_id`
    the edit keeps the B-49 run header, as `question_card` has it (the edit replaces the whole text): first without the
    console, last with it. `step_title` as `question_card`'s."""
    done = {a.question_id: a for a in answers}
    header = run_header(run_id, revision, step_id) if run_id is not None else None
    answered = set(done)
    buttons = _question_buttons(items, answered, console=console)
    if console:
        n_open = sum(1 for i in items if i.question_id not in done)
        failed = any(isinstance(i.ask, StepFailedAsk) for i in items)
        lines = [_plain_sentence(items, n_open, step_id, step_title) if n_open or failed else _SETTLED]
        for n, item in enumerate(items, 1):
            lines += _console_item_lines(n, item, done.get(item.question_id), list_options=buttons is None)
        if not n_open and lines[0] != _SETTLED:
            lines.append(_SETTLED)
    else:
        lines = [header] if header is not None else []
        lines += ["❓ " + ("Question" if len(items) == 1 else f"{len(items)} questions")]
        for n, item in enumerate(items, 1):
            lines += _item_lines(n, item, done.get(item.question_id))
        if len(done) == len(items):
            lines.append(_SETTLED)
        if buttons is None and len(done) < len(items):
            lines.append("Reply to this card with name=value lines (a number works for an item with no name).")
    rows = (*(buttons or ()), *(r for r in (_defaults_row(batch_id, items, answered),) if r))
    return TgEdit(target=TgTarget(kind="question", batch_id=batch_id), text=_shown("\n".join(lines), header if console else None),
                  buttons=rows)


def question_hidden_edit(batch_id: str, items: Sequence[QuestionItem], note: str = HIDDEN_NOTE, *, console: bool,
                         run_id: str | None = None, revision: int | None = None, step_id: str | None = None) -> TgEdit:
    """A question card with no buttons and a note: a scheduler question the plan no longer derives (its row stays open), or a
    cancelled one. With `run_id` it keeps the B-49 run header: first without the console; last, items by label, with it."""
    header = run_header(run_id, revision, step_id) if run_id is not None else None
    if console:
        text = "❓ " + " / ".join(cut_chars(_item_label(i), 60) for i in items) + "\n➖ " + note
        return TgEdit(target=TgTarget(kind="question", batch_id=batch_id), text=_shown(text, header))
    head = header + "\n" if header is not None else ""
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


_DECODER = json.JSONDecoder()


def _line_items(line: str, next_item: re.Pattern[str] | None) -> list[str]:
    """A line's `name=value` items: it splits where `next_item` (whitespace before `<a name of the card>=`) matches (Telegram may
    join pasted lines with a space; F3, 2026-11-26), never inside a value's leading JSON (a quoted string, an array or an
    object); without `next_item` the line is one item."""
    items: list[str] = []
    while line:
        name, eq, value = line.partition("=")
        start = len(name) + len(eq) + len(value) - len(value.lstrip())
        try:
            start = _DECODER.raw_decode(line, start)[1]
        except ValueError:
            pass                                  # a plain-text value: the next item may start right after it
        found = next_item.search(line, start) if eq and next_item is not None else None
        if found is None:
            items.append(line)
            break
        items.append(line[:found.start()])
        line = line[found.end():]
    return items


def parse_assignments(text: str, names: Collection[str] = ()) -> dict[str, Json]:
    """One `name=value` per line (blank lines ignored), and a line splits again before each of the card's `names` written
    `name=` after whitespace (not `name==`); the value is JSON-decoded, else the string as typed."""
    out: dict[str, Json] = {}
    next_item = re.compile(r"\s+(?=(?:" + "|".join(map(re.escape, names)) + r")=(?!=))") if names else None
    for line in (item for raw in text.splitlines() for item in _line_items(raw.strip(), next_item)):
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
    names: tuple[str, ...] = ()    # a question card's reply names in the batch's order (`item_name`, else the position)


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
    if row is None or row[0] != "question" or row[3] is None:
        return None if row is None else TrackedCard(*row)
    cur = await conn.execute("SELECT question FROM core.questions WHERE batch_id = %s ORDER BY id", (row[3],))
    texts = [r[0] for r in await cur.fetchall()]
    return TrackedCard(*row, tuple((m.group(1) if (m := _ITEM_NAME.match(t)) else str(n)) for n, t in enumerate(texts, 1)))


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
        assignments = parse_assignments(message.text or "", card.names)     # a gate card has no names: one item per line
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
