"""The publisher: a completed T1+ run's deliverables to disk, its notebook and a result card (docs/contracts/M4b.md
sections 6.2-6.4; M4b-D11, D25, D26, D28; M4-5p).

Contract:
- `Publisher(conninfo, store=, cas=, tables=)`: `run_once()` claims a `core.outbox` row `<run>:publish` (kind `publish`, L1,
  consumer `orchestrator`) for each `completed` run of tier T1 or above, then publishes every due row in ONE transaction per
  run: the row is taken `FOR UPDATE SKIP LOCKED` while `pending` or `failed` and due, `SAVEPOINT publish` follows at once, and
  the row is set `done` (or `failed` with a backoff of `publish.poll_s` times its attempts) in the same transaction. **The row
  is never `in_flight`**: the frozen reconciler would read it as an interrupted L3 write. `serve(stop)` is the task `serve()`
  runs: woken by `LISTEN run_events` and polling every `publish.poll_s`.
- Any error of the publishing steps (a database error aborts the transaction, a Python one does not) runs `ROLLBACK TO
  SAVEPOINT publish`, undoing every row, event and outbox insert of the pass, while the files already written stay
  (write-once). A `SyncedFolderError`, or the third consecutive failure, also appends `service.degraded {service: publisher,
  reason: publish_failing}` once and, with a `reply_to`, enqueues `result_t1_card` without files (dedupe `<run>:result:t1`).
- Files go under `paths().published(project) / "runs" / run_id`: `<step_id>/<name><ext>` (the extension and the media type
  from the deliverable's kind, `media.published_as`; only `dataset.tabular` reads the registered type, to tell CSV from Parquet:
  M5a Revision 17), `notebooks/<step_id>.ipynb`, `manifest.json`. A `figure.png` whose bytes fail `media.png_ok` is neither
  written nor sent: `service.degraded {service: publisher, reason: figure_invalid:<step>.<name>}` is appended and the card
  names it.
  Write-once (M4b-D11): the same bytes are a no-op, other bytes
  `PublishConflict` (the file is skipped; `service.degraded {service: publisher, reason: publish_conflict, path: <path>}` is
  appended and the manifest lists the paths under `conflicts`), and every write goes through a temporary file and `os.replace`
  in the same directory. A target inside a synced
  folder is refused.
- A `report.md` deliverable is replaced by its traced form (`numbers.trace_numbers`, M4b-D25) with a limitations block at its
  top, registered as `art://<p>/<run>/<step>/<name>_published`; the original stays as written. The published text is
  neutralised under every `data_policy` (the lead's security fix of 2026-11-17): each `<` followed by an ASCII letter, `/`, `!`
  or `?` becomes `&lt;` and each `![` becomes `!&#91;` (an entity is never structure in CommonMark), so no raw HTML, comment,
  image (inline or reference-style) or URI autolink survives, whatever backslashes precede it (an email autolink stays a mailto
  link, and a link destination written in `<...>` breaks). Why: a Markdown viewer that renders raw HTML or images fetches their
  remote URLs when the owner opens the file, which carries a cell's data out; and a relative figure path never resolves in a
  file opened from Telegram anyway. Other links stay, and a report holding neither pattern keeps its bytes. It runs on the
  traced text, as tracing can make an image itself (`!12(url)`). Under `cloud_ok` the card's text is the first published
  report's traced body (a report skipped by `PublishConflict` is never quoted) without that block, cut by `cards.cut_text`, and
  each written file goes as a `tg.document` (at most `t1.result_documents_max`).
- A `dataset.tabular` published as `.csv` is written and sent as `media.csv_neutral` of its bytes, under every `data_policy`
  (the lead's security fix of 2026-11-17: round 3's ruling 3, round 4's ruling 1): no spreadsheet runs a formula from it. When
  that changes the bytes, they are registered `<name>_published` as a report's are, so the manifest, `artifact.published` and
  the document's dedupe key carry the sha256 of the written bytes and the original keeps its own; a CSV with no formula keeps
  its alias and bytes. One `csv_neutral` refuses (not strict UTF-8, a NUL, a `sep=` hint naming the apostrophe, `=` or nothing)
  is published opaque (`.bin`, `application/octet-stream`) with its own bytes and alias. One larger than `media.CSV_MAX_BYTES`
  (32 MiB) is not read for formulas but published opaque the same way and named as a figure is: `service.degraded {service:
  publisher, reason: csv_too_large:<step>.<name>}` (warn) and a card banner.
- Under `local_only` (M4b-D28) and `redacted` (round 4, ruling 2: `report.md`, `result.json` and `figure.png` are a cell's
  output too, so they can hold rows) the card has no report text and no `tg.document` is enqueued. Every file is still written
  and in the manifest; under `redacted` the card's `Files:` line counts every file in the manifest as kept on the PC (`kept`;
  `manifest.json` itself is not counted, nor a file skipped by `PublishConflict`, which is not written). The policy is the
  run's `core.runs.data_policy`: the project's, copied when the run is created, which no code changes afterwards and which
  the engine, the filter and the compiled plan read too.
- `degradations(...)` is pure and sorted (section 6.4). The ETA service's `service.degraded` (`eta_beyond_support`) is left out:
  a time estimate is not a limitation of the deliverable (M8 Revision 6, R6-1).
  The publisher's own reasons (`publish_failing`, `publish_conflict`, `figure_invalid`, `csv_too_large`) go to the card only,
  so a retry writes the same bytes.
- Paths come from `config.paths()`; database rows store workspace-relative `/`-separated paths. No secret is read or logged.
- T1 (docs/contracts/M5b.md Revision 10 item 5, the only T1 changes): each `report.md` text has every anchor `[^<id>]` removed
  first (so a number the strip joins, `1[^a]2` -> `12`, is traced or cut), then `redact.scrub_text`, then `trace_numbers`, the
  limitations block and the neutralisation as before. The re-check: when `scrub_text(t) != t` for `t` = the visible text of
  `render.markup.to_html(<the .md>, verify=None, figures={}, banners=())`, `markup_text(<the .md>)` and, under `cloud_ok`, the
  card text that report would give, joined by line breaks, the `.md` is not written, registered or sent, the card does not
  quote it, and the card names `secret_suspect:<step>.<name>` (`service.degraded {service: renderer, reason: secret_suspect}`,
  actor `service:publisher`). T1 renders no HTML or PDF.
- T2 (M5b §6 with Revision 10 items 1 to 4 and 10), for each `report.md` deliverable `<name>` of a plan with a step
  `critic.grounding`, steps a to i:
  a. the base text is that step's `<name>_grounded` when it succeeded and wrote it; else `trace_numbers(scrub_text(<text>),
     sources)` and `ungrounded_report`, which is also in that report's limitations reasons;
  b. the blocks, each ending with a blank line: the limitations block; `## Checks overridden, warned or skipped`, one line
     `- <step>: <check_id> (<effect>): <message> [check:<result_sha256[:12]>]` (brackets escaped) per `overridden` or
     `warned` outcome and
     `- <step>: <check_id> (skipped): not applicable (skip_when)` per `not_applicable` one of each chosen attempt's `checks`
     artifact, in plan order, else `None.`; and, for a plan with a pre-registration, `## Deviations from the pre-registration`:
     an in-step `plan.deviation` printed only when its (step, attempt) is that step's chosen attempt, `- <field>: <locked json>
     -> <proposed json> (acknowledged by <owner>, <UTC time>, gate <id>)`, and a scheduler `*` one as every line of
     `state.prereg_diff(<the first locked pre-registration>, <the first at or after its revision with no $steps. reference>,
     limit=None)`, each `locked` key's CR and LF written as a space first (two keys that then meet raise
     `PublishError("prereg_key_collision")`, so the pass fails and, the third time, `publish_failing` is named); never a
     reason; `None.` for a confirmatory plan with no line. Every quoted value is escaped: a backslash, `[` and `]` get a
     backslash, `&`, `<` and `>` become entities, CR and LF become spaces;
  c. `text = scrub_text(<blocks> + <a line "---" and a blank line> + <base>)`;
  d. `strip_urls(text, figures=F)`, `F` the aliases of the producer step's bound `figure.png` inputs; a fail-closed result
     (the one marker line) is replaced by the blocks' own stripped text, the separator and the marker, with `report_unclean`;
  e. the `.md` is the neutralisation of that result, registered `<name>_published`;
  f. the HTML: `verify` is `<name>_verify` validated (`verify_invalid` and None when it does not validate or is absent; None
     on the fallback); `P` maps each published figure's alias to `../<step>/<name>.png`, its path relative to the HTML at
     `<step>/<name>.html` (a design choice: the files sit side by side under the run folder, so the HTML opens with its
     figures from disk); an image of `text` (step c, before `strip_urls`) that `to_html` could not show with `P` adds
     `figure_unavailable`, so an unbound or external image that `strip_urls` turns into its alt text is named (M5b Revision 12
     A10); the banners are the report's limitations
     reasons, each `method_replanned:<choice>` and this report's `verify_invalid`, `figure_unavailable` and `report_unclean`;
  g. the re-check over five texts (the HTML's visible text, the result's markup text, the `.md`'s two, and under `cloud_ok`
     the card text of item 4): a mismatch withholds all three files and names `secret_suspect:<step>.<name>`;
  h. the PDF: `to_pdf` in a thread; `RenderError` gives no PDF and `pdf_unavailable`, its event's `detail` the error's code up
     to the first `:` (nothing else is logged); figures above `FIGURE_MAX_PIXELS` together give `pdf_unavailable` without a
     call, `detail: figures_too_large` (M5b Revision 12 A3); characters the fonts lack give `pdf_glyph_missing` and the PDF is
     still made (A2: the event holds no counts, which `glyphs_missing` recomputes from the registered HTML);
  i. `<step>/<name>.html` and `.pdf`, registered `<name>_html` (`report.html`) and `<name>_pdf` (`report.pdf`) after the
     deliverables, written once and listed in the manifest; sent as `tg.document` only under `cloud_ok`.
  Each code of steps a to h but `ungrounded_report` appends one `service.degraded {service: renderer, reason: <code>}` per
  report (`secret_suspect` for the withheld one; only `ServiceDegraded`'s fields), and the pass gives the codes to the card
  itself (no event is re-read). The T2 card also names `check_overridden`, each `method_replanned:<choice>`, `deviations:<n>`
  (the lines of the deviations block, when there is one; M5b Revision 12 A7) and `injection_suspect:<n>` (the run's
  `security.injection_suspect` events), and its header reads the plan's revision. Its text, for the first report written and
  not withheld, under `cloud_ok`, is `strip_urls(scrub_text(<base>), figures=F)` with every remaining bare URL (code included)
  as `(url removed)`, then `cut_text`.
  Every renderer, `strip_urls` and the re-check run through `asyncio.to_thread` (ruling 21). At T2 and T3 a tie resolved by
  `chosen` reads as a non-tie choice of `chosen` with no fallback (`degradations(..., tier=...)`, M5b §6.2 Revision 5).
- The data card run (docs/contracts/M4b.md Revision 30 item 1; M7 §32.11 UX-6): a plan whose steps come from `eda.data_card`
  only (`engine.ingest.DATA_CARD`) publishes its files as any T1 run, but its result card (same target and dedupe key) is
  `data_card_send`'s and no `tg.document` is enqueued (the profile is never served, M7 §4). `data_card_send` is pure; the
  file name's whitespace collapses first (no line break in it forges a card line); under `local_only` the text is
  `render.data_card.withheld_text(<file name>)` with no button; otherwise `chat_text(data_card(<the profile deliverable>),
  file_name=)` (counts only, never a value or a column name) and, when `DS_WEBAPP_PUBLIC_URL` is set
  (`gate_cards.console_configured`), two `web_app` rows: `Open the data card` to `/artifact/<project>/sha256/<hex>` and
  `What can I do with it?` to `/recipes?data_kind=tabular&file=<hex>` (in `gateway.menu.deep_link`'s form). The card's
  degradations follow as `⚠️ <reason>` lines. A profile that does not validate, or a run with no profile deliverable or no
  `RunFile`, is a `PublishError`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from psycopg import AsyncConnection, sql
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from ds_agents.artifacts import registry
from ds_agents.artifacts.cas import BlobStore, SyncedFolderError, synced_folder
from ds_agents.artifacts.media import CSV_MAX_BYTES, FIGURE_MAX_PIXELS, NOTEBOOK_MEDIA, OPAQUE, csv_neutral, png_ok, published_as
from ds_agents.artifacts.notebook import CellRecord, build_notebook
from ds_agents.artifacts.numbers import number_sources, trace_numbers
from ds_agents.artifacts.store import ArtifactStore
from ds_agents.checks.claims import _BARE, strip_urls  # _BARE: S1's bare-URL forms, the card's marker (Revision 10 item 4)
from ds_agents.checks.models import CheckOutcome, ChecksReport
from ds_agents.config import Paths, paths
from ds_agents.db.pool import connect
from ds_agents.engine.ingest import DATA_CARD
from ds_agents.engine.state import _steps_refs, prereg_diff, question_id
from ds_agents.events.append import append_event
from ds_agents.gateway.cards import RunView, cut_text, result_t1_card
from ds_agents.gateway.gate_cards import console_configured
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import Button, RunFile, TgDocument, TgRef, TgSend, Track, tg_cut
from ds_agents.plan.canonical import jcs, step_seed
from ds_agents.plan.ir import Json, MethodChoice, PlanRevision, Preregistration
from ds_agents.plan.tables import DecisionTable, TableError, _get_path, evaluate_table, parse_cell
from ds_agents.redact import scrub_text
from ds_agents.render.data_card import chat_text, data_card, withheld_text
from ds_agents.render.markup import markup_text, to_html, unavailable_figures, visible_text
from ds_agents.render.pdf import RenderError, glyphs_missing, to_pdf
from ds_agents.render.verify import ReportVerify

__all__ = ["PublishConflict", "PublishError", "Publisher", "data_card_send", "decisive_nulls", "degradations",
           "limitations_block", "params_defaulted", "write_once"]

log = logging.getLogger("ds_agents.publisher")

ACTOR = "service:publisher"
SERVICE = "publisher"
FAILING = "publish_failing"
CONFLICT = "publish_conflict"
NO_METHOD_USED = ""            # a result.json that has no `method_used` string (None means no result.json at all)
NOT_AVAILABLE = "check not available until M5-2"
NOTEBOOK_TOOLS = ("sandbox.exec", "profiler.profile")
MAX_ATTEMPTS_BEFORE_BANNER = 3
_UNIT_LINE = re.compile(r"(?m)^[ \t]*Unit of analysis:")
_HEADING = re.compile(r"(?m)^## Assumptions and limitations[ \t]*$")
_ANY_H2 = re.compile(r"(?m)^## ")
_TAG_OPEN = re.compile(r"<(?=[A-Za-z/!?])")              # a `<` that may open raw HTML, an autolink or a comment
_ANCHOR = re.compile(r"\[\^[a-z][a-z0-9_]*\]")              # M5-1 ruling 26: a T1 report's anchors are stripped first
GROUNDING = "critic.grounding"                           # the step whose presence makes a plan's reports T2's (§6.1)
RENDERER = "renderer"                                    # the service of the renderer's degradations (Revision 10 item 2)
MARKER = "(url removed)"                                 # strip_urls' fail-closed line, and the card's bare-URL marker
SEPARATOR = "---\n\n"                                    # between the blocks and the base text (step c)

_CLAIM = ("INSERT INTO core.outbox (dedupe_key, kind, side_effect, consumer, run_id, payload) "
          "SELECT r.id || ':publish', 'publish', 'L1', 'orchestrator', r.id, '{}'::jsonb FROM core.runs r "
          "WHERE r.status = 'completed' AND r.tier IN ('T1', 'T2', 'T3') "
          "AND NOT EXISTS (SELECT 1 FROM core.outbox o WHERE o.dedupe_key = r.id || ':publish') "
          "ON CONFLICT (dedupe_key) DO NOTHING")
_DUE = ("SELECT id, run_id, attempts FROM core.outbox WHERE consumer = 'orchestrator' AND kind = 'publish' "
        "AND status IN ('pending', 'failed') AND next_attempt_at <= now() ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED")
_DONE = "UPDATE core.outbox SET status = 'done', result = %s, done_at = now(), lease_until = NULL WHERE id = %s"
_FAILED = ("UPDATE core.outbox SET status = 'failed', attempts = %s, result = %s, lease_until = NULL, "
           "next_attempt_at = now() + make_interval(secs => %s::float8) WHERE id = %s")
_SETTINGS = ("SELECT key, value FROM core.settings WHERE key IN ('publish.poll_s', 't1.result_documents_max', "
             "'t1.result_text_chars')")
_RUN = "SELECT project_id, tier, title, status, data_policy, request FROM core.runs WHERE id = %s"
_PLAN = ("SELECT digest, ir FROM core.plan_revisions WHERE run_id = %s AND status = 'approved' "
         "ORDER BY revision DESC LIMIT 1")
_ATTEMPTS = ("SELECT revision, step_id, attempt, outputs FROM core.step_attempts WHERE run_id = %s AND status = 'succeeded' "
             "ORDER BY revision, attempt")
_EVENTS = ("SELECT kind, data FROM core.events WHERE run_id = %s AND kind IN ('service.degraded', 'check.warn', "
           "'question.defaulted') ORDER BY seq")
_QUESTIONS = "SELECT id, step_id, owner_attempt, question FROM core.questions WHERE run_id = %s AND status = 'defaulted'"
_COLLECTED = ("SELECT alias, kind FROM core.artifacts WHERE run_id = %s "
              "AND lower(btrim(split_part(media_type, ';', 1))) = 'application/json' "
              "AND jsonb_typeof(lineage -> 'cells') = 'array' AND jsonb_array_length(lineage -> 'cells') > 0 ORDER BY alias")
_JOURNAL = ("SELECT call_key, revision, step_id, attempt, call_seq, name, request_sha256, response_sha256 FROM core.journal "
            "WHERE run_id = %s AND status = 'ok' AND name = ANY(%s) ORDER BY revision, step_id, attempt, call_seq")
_EXEC_INPUTS = "SELECT call_key, inputs FROM core.sandbox_executions WHERE run_id = %s"
_PUBLISHED = "UPDATE core.artifacts SET published_path = %s WHERE alias = %s"
_DEGRADED_ONCE = ("SELECT 1 FROM core.events WHERE run_id = %s AND kind = 'service.degraded' AND data ->> 'service' = %s "
                  "AND data ->> 'reason' = %s LIMIT 1")
_DEVIATIONS = "SELECT step_id, attempt, ts, data FROM core.events WHERE run_id = %s AND kind = 'plan.deviation' ORDER BY seq"
_INJECTIONS = "SELECT count(*) FROM core.events WHERE run_id = %s AND kind = 'security.injection_suspect'"
_PREREGS_FROM = ("SELECT ir -> 'preregistration' FROM core.plan_revisions WHERE run_id = %s AND revision >= %s "
                 "ORDER BY revision")


class PublishError(RuntimeError):
    """The run cannot be published as the contract asks (a missing artifact, a clash of two paths, a malformed journal body)."""


class PublishConflict(RuntimeError):
    """`path` exists with other bytes than the ones to publish: write-once (M4b-D11) never overwrites."""

    def __init__(self, path: Path | str):
        super().__init__(f"{path} exists with other bytes; published files are write-once")
        self.path = Path(path)


# --- writing -------------------------------------------------------------------------------------------------------------------


def write_once(path: Path, data: bytes) -> bool:
    """Write `data` to `path` through a temporary file and `os.replace` in its directory. True when it wrote; False when the
    target already held the same bytes; `PublishConflict` when it holds other bytes (nothing is overwritten)."""
    if path.exists():
        if path.read_bytes() == data:
            return False
        raise PublishConflict(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        with open(tmp, "xb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)        # one publisher per run (the outbox row's lock), so nothing can appear since the check
    finally:
        tmp.unlink(missing_ok=True)
    return True


# --- the data card (M4b Revision 30 item 1) -----------------------------------------------------------------------------------


def data_card_send(chat_id: int, run_id: str, *, policy: str, profile: Mapping[str, Any] | bytes, file_name: str, ref: str,
                   degradations: Sequence[str] = (), console_url: str | None = None,
                   reply_to_message_id: int | None = None) -> TgSend:
    """The result card of a data card run (module docstring); `ref` is the dataset's `art://<project>/sha256/<hex>`."""
    try:
        card = data_card(json.loads(profile) if isinstance(profile, bytes) else profile)
    except (ValueError, ValidationError) as exc:            # a JSON or pydantic error: its type only, never the content
        raise PublishError(f"the data card's profile does not validate ({type(exc).__name__})") from None
    file_name = " ".join(file_name.split())                  # a line break in a Telegram file name never forges a card line
    buttons: tuple[tuple[Button, ...], ...] = ()
    if policy == "local_only":
        text = withheld_text(file_name)
    else:
        text = chat_text(card, file_name=file_name)
        if console_url is not None:                          # gateway.menu.deep_link's form: the console reads `r`
            target = ref.removeprefix("art://")
            routes = (("Open the data card", f"/artifact/{target}"),
                      ("What can I do with it?", f"/recipes?data_kind=tabular&file={target.rsplit('/', 1)[-1]}"))
            buttons = tuple((Button(text=label, web_app_url=f"{console_url}/?r={quote(route, safe='')}"),)
                            for label, route in routes)
    text = "\n".join([text, *(f"⚠️ {reason}" for reason in dict.fromkeys(degradations))])
    return TgSend(chat_id=chat_id, text=tg_cut(scrub_text(text, secrets={})), buttons=buttons,
                  track=Track(kind="result", run_id=run_id), reply_to_message_id=reply_to_message_id)


def _console_url() -> str | None:
    """`DS_WEBAPP_PUBLIC_URL` when the console is configured (a malformed value raises, as `console_configured` does)."""
    return os.environ["DS_WEBAPP_PUBLIC_URL"].strip() if console_configured() else None


# --- degradations (section 6.4) ------------------------------------------------------------------------------------------------


def decisive_nulls(table: DecisionTable, inputs: Mapping[str, Json]) -> tuple[str, ...]:
    """The condition paths that hold null and alone kept a row above the winner from matching (section 6.4). `evaluate_table`
    treats a null input as present and stays as M3a froze it."""
    winner = evaluate_table(table, inputs)["rule_id"]
    out: set[str] = set()
    for row in table.rows:
        if row.get("rule_id") == winner:
            break
        cells = {c: parse_cell(row[c]) for c in table.conditions}
        blocked = [c for c, cell in cells.items() if not cell.matches(*_get_path(inputs, c))]
        if blocked and all(_get_path(inputs, c) == (True, None) for c in blocked):
            out.update(blocked)
    return tuple(sorted(out))


def _method_reasons(choice: MethodChoice, used: str | None, tables: Mapping[str, DecisionTable], *,
                    tier: str = "T1") -> list[str]:
    """The reasons one `MethodChoice` gives, in the fixed order of section 6.4: the tie, the inputs, then at most one method
    reason. `used` is the executor's `method_used`; None when it has no `result.json` or no such key. At T2 and T3 a tie with
    `chosen` set (resolved) is a non-tie choice whose test is `chosen` and whose fallback is none (M5b §6.2, Revision 5)."""
    cid = choice.choice_id
    out: list[str] = []
    resolved = tier != "T1" and choice.tie and choice.chosen is not None
    tie = choice.tie and not resolved
    if tie:
        out.append(f"method_tie:{cid}")
    paths = set(choice.missing_inputs)
    table = tables.get(choice.table)
    unchecked = table is None or table.digest != choice.digest
    if not unchecked:
        try:
            paths |= set(decisive_nulls(table, choice.inputs))
        except TableError:
            unchecked = True
    if unchecked:                                           # instead of method_inputs_missing, never both (section 6.4)
        out.append(f"method_inputs_unchecked:{cid}")
    elif paths:
        out.append(f"method_inputs_missing:{cid}:{','.join(sorted(paths))}")
    if tie:
        if used not in (None, "none"):
            out.append(f"method_deviation:{cid}")
        return out
    test, fallback = ((choice.chosen, "none") if resolved
                      else (choice.selected.get("test"), choice.selected.get("fallback", "none")))
    if test is None:                                        # not a method table: no test to compare with
        return out
    if used == "none":
        out.append(f"method_not_run:{cid}")
    elif fallback != "none" and used == fallback:
        out.append(f"method_fallback:{cid}")
    elif used != test:
        out.append(f"method_deviation:{cid}")
    return out


@dataclass(frozen=True)
class QuestionRow:
    id: str
    step_id: str | None
    owner_attempt: int | None
    text: str


def params_defaulted(run_id: str, cookbook_params: Mapping[str, Sequence[str]], rows: Sequence[QuestionRow]) -> tuple[str, ...]:
    """The names of the params the owner never answered: the defaulted questions of the selected cookbook's `t1_params:<id>`
    batch (M4b-D4). A question belongs to a cookbook and a param when its id is `question_id(run, "<step>:<attempt>:t1_params:
    <cookbook>:<param>")` (the slot of section 3.1); no other rule."""
    names: set[str] = set()
    for row in rows:
        for cookbook, params in cookbook_params.items():
            for param in params:
                slot = f"{row.step_id}:{row.owner_attempt}:t1_params:{cookbook}:{param}"
                if row.id == question_id(run_id, slot):
                    names.add(param)
    return tuple(sorted(names))


def degradations(*, events: Sequence[tuple[str, Mapping[str, Any]]], choices: Sequence[tuple[MethodChoice, str | None]],
                 tables: Mapping[str, DecisionTable], reports: Sequence[str], profiled: bool, defaulted: Sequence[str] = (),
                 untraced: int = 0, unreadable: Sequence[str] = (), tier: str = "T1") -> tuple[str, ...]:
    """Section 6.4, sorted. `events` are `(kind, data)` of the run's `service.degraded`, `check.warn` events; `choices` each
    `MethodChoice` with the `method_used` of its executor (None when absent); `reports` the traced `report.md` texts;
    `profiled` whether the plan has a `profiler.profile` step; `defaulted` the `params_defaulted` names; `unreadable` the
    `<step>/<name>` of each collected JSON artifact that does not parse (Revision 14); `tier` the plan's (a resolved tie)."""
    out: set[str] = set()
    unavailable: set[str] = set()
    for kind, data in events:
        # a time estimate is not a limitation of the deliverable: the ETA service's degradation stays on the run page
        if kind == "service.degraded" and data.get("service") not in (SERVICE, "eta") and isinstance(data.get("reason"), str):
            out.add(data["reason"])
        elif kind == "check.warn" and data.get("detail") == NOT_AVAILABLE and isinstance(data.get("check_id"), str):
            if data["check_id"] == "critic":
                out.add("not_reviewed")
            else:
                unavailable.add(data["check_id"])
    if unavailable:
        out.add(f"checks_not_run:{','.join(sorted(unavailable))}")
    if untraced > 0:
        out.add(f"numbers_untraced:{untraced}")
    out.update(f"collected_unreadable:{name}" for name in unreadable)
    for choice, used in choices:
        out.update(_method_reasons(choice, used, tables, tier=tier))
    if defaulted:
        out.add(f"params_defaulted:{','.join(sorted(defaulted))}")
    for report in reports:
        heading = _HEADING.search(report)
        if heading is None:
            out.add("limitations_missing")
            continue
        rest = report[heading.end():]
        following = _ANY_H2.search(rest)
        section = rest if following is None else rest[:following.start()]
        if profiled and _UNIT_LINE.search(section) is None:
            out.add("limitations_missing")
    return tuple(sorted(out))


def limitations_block(reasons: Sequence[str]) -> str:
    """The block at the top of a published report: one line per degradation; empty when there is none."""
    if not reasons:
        return ""
    lines = "\n".join(f"> - `{reason}`" for reason in reasons)
    return f"> **Limitations of this run** (added automatically; not part of the analyst's report)\n>\n{lines}\n\n"


def _neutral(text: str) -> str:
    """A report's published text: no raw HTML, comment, image or URI autolink survives (see the module docstring)."""
    return _TAG_OPEN.sub("&lt;", text).replace("![", "!&#91;")


def _esc(value: str) -> str:
    """A quoted value of a 6.2 line, as text (Revision 10 item 2b): `\\`, `[`, `]` escaped, `&<>` as entities, CR/LF spaces."""
    out = value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
    out = out.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return out.replace("\r", " ").replace("\n", " ")


def _json(value: Json) -> str:
    """A value as `state.prereg_diff` writes it."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def checks_block(outcomes: Sequence[tuple[str, CheckOutcome]]) -> str:
    """M5b §6.2's checks block for `(step_id, outcome)` pairs in plan order; `None.` when no line applies."""
    lines = []
    for step_id, o in outcomes:
        if o.effect in ("overridden", "warned"):
            suffix = f" \\[check:{o.result_sha256[:12]}\\]" if o.result_sha256 else ""
            lines.append(f"- {step_id}: {o.check_id} ({o.effect}): {_esc(o.message)}{suffix}")
        elif o.effect == "not_applicable":
            lines.append(f"- {step_id}: {o.check_id} (skipped): not applicable (skip_when)")
    return "## Checks overridden, warned or skipped\n" + ("\n".join(lines) or "None.") + "\n\n"


def deviations_block(lines: Sequence[str], *, confirmatory: bool) -> str:
    """M5b §6.2's deviations block; `None.` for a confirmatory plan with no line."""
    body = "\n".join(lines) or ("None." if confirmatory else "")
    return "## Deviations from the pre-registration\n" + (body + "\n" if body else "") + "\n"


def _keyed(*preregs: Preregistration | None) -> tuple[Preregistration | None, ...]:
    """Revision 10 item 10: each `locked` key with CR and LF as spaces; two distinct keys that meet are a `PublishError`."""
    seen: dict[str, str] = {}
    for prereg in preregs:
        for key in prereg.locked if prereg is not None else ():
            if seen.setdefault(key.replace("\r", " ").replace("\n", " "), key) != key:
                raise PublishError("prereg_key_collision")
    return tuple(None if p is None else p.model_copy(update={
        "locked": {k.replace("\r", " ").replace("\n", " "): v for k, v in p.locked.items()}}) for p in preregs)


def _pixels(data: bytes) -> int:
    """A PNG's width times height, from its IHDR (the figure passed `media.png_ok`)."""
    return int.from_bytes(data[16:20], "big") * int.from_bytes(data[20:24], "big")


@dataclass(frozen=True)
class _Rendered:
    """One report's published forms: `md` None when the re-check withheld it; `card` the card's text before `cut_text`;
    `codes` its card banners; `events` its `service.degraded` data."""
    md: str | None
    html: bytes | None
    pdf: bytes | None
    card: str
    codes: tuple[str, ...]
    events: tuple[dict[str, Json], ...]


# --- the publisher -------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Attempt:
    revision: int
    attempt: int
    outputs: tuple[tuple[str, str, str], ...]               # (name, alias, sha256)


@dataclass(frozen=True)
class _Cells:
    bodies: list[dict[str, Any]]
    by_step: dict[tuple[str, int, int], list[CellRecord]]


@dataclass(frozen=True)
class _Deliverable:
    step_id: str
    name: str
    kind: str
    alias: str
    attempt: _Attempt
    data: bytes


@dataclass(frozen=True)
class _File:
    alias: str
    sha256: str
    rel: str                                                # under the run folder, "/"-separated
    data: bytes
    media_type: str
    file_name: str
    as_photo: bool


class Publisher:
    """See the module docstring. `tables` is `catalogue.tables`; `paths_` defaults to `config.paths()`."""

    def __init__(self, conninfo: str, *, store: ArtifactStore, cas: BlobStore, tables: Mapping[str, DecisionTable],
                 paths_: Paths | None = None):
        self._conninfo = conninfo
        self._store = store
        self._cas = cas
        self._tables = tables
        self._paths = paths_ if paths_ is not None else paths()

    # --- the loop --------------------------------------------------------------------------------------------------------------

    async def run_once(self) -> int:
        """Claim every completed T1+ run without a publish row, then publish each due row once. The number of rows done."""
        conn = await connect(self._conninfo, application_name="dsa-publisher")
        try:
            await conn.execute(_CLAIM)
            await conn.commit()
            seen: set[str] = set()
            done = 0
            while True:
                row = await (await conn.execute(_DUE)).fetchone()
                if row is None or row[1] in seen:           # a row that failed with a zero backoff waits for the next call
                    await conn.rollback()
                    return done
                seen.add(row[1])
                done += await self._one(conn, row[0], row[1], row[2])
        finally:
            await conn.close()

    async def serve(self, stop: asyncio.Event) -> None:
        """Publish whenever a run event is notified and at least every `publish.poll_s`, until `stop` is set (it is looked at
        once per wake-up, so a stop takes effect within `publish.poll_s`; the orchestrator cancels the task to stop at once).
        An error of `run_once` itself (a dropped connection, a missing setting) ends the task: the supervisor (M4-7) must log it
        and restart `serve`; a failing publish never reaches here (it is backed off on its outbox row)."""
        listener = await connect(self._conninfo, autocommit=True, application_name="dsa-publisher-listen")
        try:
            await listener.execute(sql.SQL("LISTEN run_events"))
            while not stop.is_set():
                await self.run_once()
                poll_s = (await self._settings(listener))["publish.poll_s"]
                async for _ in listener.notifies(timeout=poll_s, stop_after=1):
                    break
        finally:
            await listener.close()

    @staticmethod
    async def _settings(conn: AsyncConnection) -> dict[str, float]:
        found = {key: value for key, value in await (await conn.execute(_SETTINGS)).fetchall()}
        missing = {"publish.poll_s", "t1.result_documents_max", "t1.result_text_chars"} - set(found)
        if missing:
            raise PublishError(f"core.settings has no {', '.join(sorted(missing))} (migration 0046 seeds them)")
        return {key: float(value) for key, value in found.items()}

    async def _one(self, conn: AsyncConnection, row_id: int, run_id: str, attempts: int) -> int:
        settings = await self._settings(conn)
        await conn.execute("SAVEPOINT publish")
        try:
            count = await self._publish(conn, run_id, settings)
        except Exception as error:
            await conn.execute("ROLLBACK TO SAVEPOINT publish")
            await self._failed(conn, row_id, run_id, attempts + 1, error, settings["publish.poll_s"])
            await conn.commit()
            return 0
        await conn.execute(_DONE, (Jsonb({"files": count}), row_id))
        await conn.commit()
        return 1

    async def _failed(self, conn: AsyncConnection, row_id: int, run_id: str, attempts: int, error: Exception,
                      poll_s: float) -> None:
        log.warning("publish of %s failed (attempt %d): %s", run_id, attempts, type(error).__name__)
        await conn.execute(_FAILED, (attempts, Jsonb({"error": type(error).__name__}), poll_s * attempts, row_id))
        if isinstance(error, SyncedFolderError) or attempts >= MAX_ATTEMPTS_BEFORE_BANNER:
            await conn.execute("SAVEPOINT publish_failing")        # the backoff above survives a failing banner or card
            try:
                await self._banner(conn, run_id)
            except Exception as banner_error:
                await conn.execute("ROLLBACK TO SAVEPOINT publish_failing")
                log.error("publish_failing banner of %s not written: %s", run_id, type(banner_error).__name__)

    async def _banner(self, conn: AsyncConnection, run_id: str) -> None:
        if await (await conn.execute(_DEGRADED_ONCE, (run_id, SERVICE, FAILING))).fetchone() is None:
            await append_event(conn, run_id, "service.degraded", actor=ACTOR, level="warn",
                               data={"service": SERVICE, "reason": FAILING})
        run = await (await conn.execute(_RUN, (run_id,))).fetchone()
        reply = _reply_to(run[5]) if run else None
        if run and reply is not None:
            plan_row = await (await conn.execute(_PLAN, (run_id,))).fetchone()      # M5b Revision 11 B2: the T2 header's revision
            revision = plan_row[1].get("revision") if plan_row is not None else None
            card = result_t1_card(reply.chat_id, RunView(run_id, run[2], run[1], run[3]), text=None, folder=None,
                                  degradations=(FAILING,), reply_to_message_id=reply.message_id, revision=revision)
            await enqueue_tg(conn, card, dedupe_key=f"{run_id}:result:t1", run_id=run_id)

    # --- one run ---------------------------------------------------------------------------------------------------------------

    async def _json(self, sha: str) -> Any:
        return json.loads(await self._cas.get_bytes(sha))

    async def _publish(self, conn: AsyncConnection, run_id: str, settings: Mapping[str, float]) -> int:
        project, tier, title, status, policy, request = await (await conn.execute(_RUN, (run_id,))).fetchone()
        plan_row = await (await conn.execute(_PLAN, (run_id,))).fetchone()
        if plan_row is None:
            raise PublishError(f"run {run_id} has no approved plan revision")
        plan_digest, plan = plan_row[0], PlanRevision.model_validate(plan_row[1])
        chosen = await self._chosen(conn, run_id)
        events = [(kind, data) for kind, data in await (await conn.execute(_EVENTS, (run_id,))).fetchall()]
        collected, unreadable = await self._collected(conn, run_id)
        cells = await self._cells(conn, run_id, plan)
        sources = number_sources(
            outputs=[o for body in cells.bodies for o in ((body.get("data") or {}).get("response") or {}).get("outputs") or ()],
            collected=[(kind, value) for kind, value, _ in collected.values()], params=plan.params,
            request_text=str(request.get("text", "")) if isinstance(request, dict) else "")
        picked = await self._choices(conn, plan, chosen, collected)
        deliverables: list[_Deliverable] = []
        invalid: list[str] = []
        for d in await self._deliverables(conn, plan, chosen):
            if d.kind == "figure.png" and not png_ok(d.data):           # neither written nor sent (M5a Revision 17)
                invalid.append(f"figure_invalid:{d.step_id}.{d.name}")
            else:
                deliverables.append(d)
        t2 = any(step.id == GROUNDING for step in plan.steps)
        grounding = chosen.get(GROUNDING)
        grounded = {name: alias for name, alias, _ in grounding.outputs} if t2 and grounding is not None else {}
        traced: dict[str, tuple[str, int]] = {}
        ungrounded: set[str] = set()
        for d in deliverables:
            if d.kind != "report.md":
                continue
            if f"{d.name}_grounded" in grounded:                       # §6.1: the grounding pass's text is the base
                traced[d.alias] = ((await self._store.get(conn, grounded[f"{d.name}_grounded"])).decode("utf-8"), 0)
                continue
            text = d.data.decode("utf-8")
            if not t2:
                text = _ANCHOR.sub("", text)                           # Revision 10 item 5: the strip, then the scrub
            body, untraced = trace_numbers(scrub_text(text), sources)
            traced[d.alias] = (body, len(untraced))
            if t2:
                ungrounded.add(d.alias)
        reports = [text for text, _ in traced.values()]
        profiled = any(step.tool == "profiler.profile" for step in plan.steps)
        cookbooks = {s.origin.cookbook for s in plan.steps if s.origin is not None}
        asked = {data.get("question_id") for kind, data in events if kind == "question.defaulted"}      # section 6.4: the events
        rows = [QuestionRow(i, s, a, t) for i, s, a, t in await (await conn.execute(_QUESTIONS, (run_id,))).fetchall()
                if i in asked]
        defaulted = params_defaulted(run_id, {c: sorted(plan.params.get(c) or {}) for c in cookbooks
                                              if isinstance(plan.params.get(c), dict)}, rows)
        reasons = degradations(events=events, choices=picked, tables=self._tables, reports=reports, profiled=profiled,
                               defaulted=defaulted, untraced=sum(n for _, n in traced.values()), unreadable=unreadable,
                               tier=plan.tier)
        chars = int(settings["t1.result_text_chars"])
        extras: list[str] = []
        if t2:
            outcomes = await self._outcomes(conn, plan, chosen)
            lines = await self._deviation_lines(conn, run_id, chosen) if plan.preregistration is not None else []
            blocks = checks_block(outcomes) + (deviations_block(lines, confirmatory=any(s.confirmatory for s in plan.steps))
                                               if plan.preregistration is not None else "")
            injected = (await (await conn.execute(_INJECTIONS, (run_id,))).fetchone())[0]
            replanned = [f"method_replanned:{c.choice_id}" for c in plan.choices if c.decided_by == "replan"]
            extras = [*(["check_overridden"] if any(o.effect == "overridden" for _, o in outcomes) else []), *replanned,
                      *([f"deviations:{len(lines)}"] if lines else []), *([f"injection_suspect:{injected}"] if injected else [])]
            rendered = {d.alias: await self._render_t2(d, plan, project, run_id, traced[d.alias][0], d.alias in ungrounded,
                                                       reasons, blocks, replanned, grounded, deliverables,
                                                       await self._verify_blob(conn, grounded, d.name), policy, chars)
                        for d in deliverables if d.kind == "report.md"}
        else:
            block = limitations_block(reasons)
            rendered = {d.alias: await self._render_t1(d, traced[d.alias][0], block, policy, chars)
                        for d in deliverables if d.kind == "report.md"}
        card: tuple[bytes, RunFile] | None = None
        if cookbooks == {DATA_CARD}:                                    # M4b Revision 30 item 1: the data card is the result
            profile = next((d.data for d in deliverables if d.kind == "profile.json"), None)
            files_in = request.get("files") if isinstance(request, dict) else None
            if profile is None or not files_in:
                raise PublishError(f"data card run {run_id} has no profile deliverable or no file")
            card = (profile, RunFile.model_validate(files_in[0]))
        files = await self._files(conn, plan, chosen, deliverables, rendered, cells, project, run_id, invalid)
        return await self._write(conn, run_id, project, title, tier, policy, request, plan, plan_digest, reasons, files,
                                 rendered, settings, invalid, extras, card)

    # --- the renders (M5b §6, Revision 10 items 1 to 5) ------------------------------------------------------------------------

    @staticmethod
    async def _recheck(texts: Sequence[str]) -> bool:
        """Ruling 25's re-check: True when the joined texts hold nothing `scrub_text` would change."""
        t = "\n".join(texts)
        return await asyncio.to_thread(scrub_text, t) == t

    @staticmethod
    async def _shown(markdown: str) -> list[str]:
        """The visible text of a text's plain render and its markup text: the `.md`'s two re-check texts."""
        html = await asyncio.to_thread(to_html, markdown, verify=None, figures={}, banners=())
        return [await asyncio.to_thread(visible_text, html), await asyncio.to_thread(markup_text, markdown)]

    async def _render_t1(self, d: _Deliverable, body: str, block: str, policy: str, chars: int) -> _Rendered:
        """Revision 10 item 5: the `.md` as before, withheld when the re-check finds a secret."""
        md = _neutral(block + body)
        texts = [*await self._shown(md), *([cut_text(body, chars)] if policy == "cloud_ok" else [])]
        if await self._recheck(texts):
            return _Rendered(md, None, None, body, (), ())
        return _Rendered(None, None, None, body, (f"secret_suspect:{d.step_id}.{d.name}",),
                         ({"service": RENDERER, "reason": "secret_suspect"},))

    async def _verify_blob(self, conn: AsyncConnection, grounded: Mapping[str, str], name: str) -> bytes | None:
        alias = grounded.get(f"{name}_verify")
        return None if alias is None else await self._store.get(conn, alias)

    async def _render_t2(self, d: _Deliverable, plan: PlanRevision, project: str, run_id: str, base: str, ungrounded: bool,
                         reasons: Sequence[str], blocks: str, replanned: Sequence[str], grounded: Mapping[str, str],
                         deliverables: Sequence[_Deliverable], verify_blob: bytes | None, policy: str,
                         chars: int) -> _Rendered:
        """Steps a to h of Revision 10 item 2 for one report (the module docstring states them)."""
        codes: list[str] = []
        extra: dict[str, dict[str, Json]] = {}
        own = sorted({*reasons, *(["ungrounded_report"] if ungrounded else [])})
        head = limitations_block(own) + blocks
        by_id = {step.id: step for step in plan.steps}
        bound = []                                                  # (alias, producer step, output) of each figure input
        for binding in by_id[d.step_id].inputs:
            src, _, out = binding.source.rpartition(".")
            producer = by_id.get(src)
            if producer is not None and any(o.name == out and o.kind == "figure.png" for o in producer.outputs):
                bound.append((f"art://{project}/{run_id}/{src}/{out}", src, out))
        figures = [alias for alias, _, _ in bound]
        published = {(f.step_id, f.name): f.data for f in deliverables if f.kind == "figure.png"}
        paths_ = {alias: f"../{src}/{out}.png" for alias, src, out in bound if (src, out) in published}
        data_of = {paths_[alias]: published[(src, out)] for alias, src, out in bound if alias in paths_}
        text = scrub_text(head + SEPARATOR + base)
        result = (await asyncio.to_thread(strip_urls, text, figures=figures))[0]
        if result.rstrip("\n") == MARKER:                           # step d: strip_urls failed closed on the whole text
            result = (await asyncio.to_thread(strip_urls, scrub_text(head), figures=figures))[0] + SEPARATOR + MARKER + "\n"
            codes.append("report_unclean")
        md = _neutral(result)
        verify = None
        if not ungrounded:
            try:
                verify = None if verify_blob is None else ReportVerify.model_validate_json(verify_blob)
            except (ValidationError, ValueError):
                verify = None
            if verify is None:
                codes.append("verify_invalid")
        if await asyncio.to_thread(unavailable_figures, text, figures=paths_) > 0:     # Revision 12 A10: before strip_urls
            codes.append("figure_unavailable")
        banners = sorted({*own, *replanned, *codes})
        html = await asyncio.to_thread(to_html, result, verify=verify, figures=paths_, banners=banners)
        card_md = (await asyncio.to_thread(strip_urls, scrub_text(base), figures=figures))[0]
        card = await asyncio.to_thread(_BARE.sub, MARKER, card_md)
        texts = [await asyncio.to_thread(visible_text, html), await asyncio.to_thread(markup_text, result),
                 *await self._shown(md), *([cut_text(card, chars)] if policy == "cloud_ok" else [])]
        pdf = None
        if not await self._recheck(texts):
            codes.append(f"secret_suspect:{d.step_id}.{d.name}")
            md = html = None
        elif sum(_pixels(b) for b in data_of.values()) > FIGURE_MAX_PIXELS:
            codes.append("pdf_unavailable")
            extra["pdf_unavailable"] = {"detail": "figures_too_large"}
        else:
            if await asyncio.to_thread(glyphs_missing, html):        # Revision 12 A2: the counts are recomputed from the html
                codes.append("pdf_glyph_missing")
            try:
                pdf = await asyncio.to_thread(to_pdf, html, figures=data_of)
            except RenderError as error:                             # its text is a fixed code: nothing else is logged
                codes.append("pdf_unavailable")
                extra["pdf_unavailable"] = {"detail": str(error).partition(":")[0]}     # Revision 12 A3: a NameStr
        events = tuple({"service": RENDERER, "reason": "secret_suspect" if code.startswith("secret_suspect:") else code,
                        **extra.get(code, {})} for code in codes)
        return _Rendered(md, html, pdf, card, (*(["ungrounded_report"] if ungrounded else []), *codes), events)

    async def _outcomes(self, conn: AsyncConnection, plan: PlanRevision,
                        chosen: Mapping[str, _Attempt]) -> list[tuple[str, CheckOutcome]]:
        """Each chosen attempt's `checks` outcomes, in plan order."""
        out: list[tuple[str, CheckOutcome]] = []
        for step in plan.steps:
            attempt = chosen.get(step.id)
            alias = next((a for name, a, _ in attempt.outputs if name == "checks"), None) if attempt else None
            if alias is not None:
                report = ChecksReport.model_validate_json(await self._store.get(conn, alias))
                out += [(step.id, o) for o in report.outcomes]
        return out

    async def _deviation_lines(self, conn: AsyncConnection, run_id: str,
                               chosen: Mapping[str, _Attempt]) -> list[str]:
        """§6.2's deviation lines in event order."""
        lines: list[str] = []
        first: Preregistration | None = None
        for step_id, attempt, ts, data in await (await conn.execute(_DEVIATIONS, (run_id,))).fetchall():
            suffix = (f" (acknowledged by {data['acknowledged_by']}, {ts.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}, "
                      f"gate {data['gate_id']})")
            if data["field"] != "*":
                held = chosen.get(step_id)
                if held is None or held.attempt != attempt:          # approved on an attempt whose outputs were not used
                    continue
                lines.append(f"- {_esc(data['field'])}: {_esc(_json(data['locked']))} -> {_esc(_json(data['proposed']))}"
                             f"{suffix}")
                continue
            if first is None:
                first = await self._first_locked(conn, run_id)
            later = await self._prereg_from(conn, run_id, int(data["revision"]))
            diff = [line for line in prereg_diff(*_keyed(first, later), limit=None).split("\n") if line]
            lines += [f"- {_esc(line)}{suffix}" for line in diff]
        return lines

    @staticmethod
    async def _first_locked(conn: AsyncConnection, run_id: str) -> Preregistration:
        from ds_agents.engine.gates import _LOCKED_PREREGS  # the gate's own query (gates.py): the same first lock

        for (raw,) in await (await conn.execute(_LOCKED_PREREGS, (run_id,))).fetchall():
            prereg = Preregistration.model_validate(raw)
            if not _steps_refs(prereg):
                return prereg
        raise PublishError(f"run {run_id} has a scheduler deviation but no locked pre-registration")

    @staticmethod
    async def _prereg_from(conn: AsyncConnection, run_id: str, revision: int) -> Preregistration:
        for (raw,) in await (await conn.execute(_PREREGS_FROM, (run_id, revision))).fetchall():
            prereg = None if raw is None else Preregistration.model_validate(raw)
            if prereg is not None and not _steps_refs(prereg):
                return prereg
        raise PublishError(f"run {run_id} has no pre-registration without $steps. at or after revision {revision}")

    async def _chosen(self, conn: AsyncConnection, run_id: str) -> dict[str, _Attempt]:
        """The latest succeeded attempt of each step, with its outputs."""
        chosen: dict[str, _Attempt] = {}
        for revision, step_id, attempt, outputs in await (await conn.execute(_ATTEMPTS, (run_id,))).fetchall():
            chosen[step_id] = _Attempt(revision, attempt, tuple((o["name"], o["alias"], o["sha256"]) for o in outputs))
        return chosen

    async def _collected(self, conn: AsyncConnection, run_id: str) -> tuple[dict[str, tuple[str, Any, bytes]], list[str]]:
        """alias -> (kind, parsed JSON, bytes) of every collected JSON artifact (lineage has `cells`), and the `<step>/<name>`
        of each one that does not parse. Its CAS bytes never change, so failing the pass would retry forever: it is no number
        source (which can only remove numbers) and becomes the named degradation `collected_unreadable` (Revision 14)."""
        out: dict[str, tuple[str, Any, bytes]] = {}
        unreadable: list[str] = []
        for alias, kind in await (await conn.execute(_COLLECTED, (run_id,))).fetchall():
            data = await self._store.get(conn, alias)
            try:
                out[alias] = (kind, json.loads(data), data)
            except (ValueError, RecursionError):
                unreadable.append("/".join(alias.split("/")[4:]))        # art://<project>/<run>/<step>/<name>
        return out, sorted(unreadable)

    async def _choices(self, conn: AsyncConnection, plan: PlanRevision, chosen: Mapping[str, _Attempt],
                       collected: Mapping[str, tuple[str, Any, bytes]]) -> list[tuple[MethodChoice, str | None]]:
        """Every `MethodChoice` of the plan and of its `tables.evaluate` steps, with the executor's `method_used`."""
        found: dict[str, MethodChoice] = {c.choice_id: c for c in plan.choices}
        for step in plan.steps:
            attempt = chosen.get(step.id)
            if step.tool == "tables.evaluate" and attempt is not None and attempt.outputs:
                choice = MethodChoice.model_validate(json.loads(await self._store.get(conn, attempt.outputs[0][1])))
                found[choice.choice_id] = choice
        out: list[tuple[MethodChoice, str | None]] = []
        for choice_id in sorted(found):
            choice, used = found[choice_id], None
            select = choice_id.partition(":")[0]
            for step in plan.steps:
                attempt = chosen.get(step.id)
                if select not in step.depends_on or attempt is None:
                    continue
                for _name, alias, _sha in attempt.outputs:
                    kind, value, _data = collected.get(alias, (None, None, b""))
                    if kind == "result.json" and isinstance(value, dict):
                        method = value.get("method_used")
                        used = method if isinstance(method, str) else NO_METHOD_USED
                        break
                if used is not None:
                    break
            out.append((choice, used))
        return out

    async def _deliverables(self, conn: AsyncConnection, plan: PlanRevision,
                            chosen: Mapping[str, _Attempt]) -> list[_Deliverable]:
        """Each deliverable output of a succeeded attempt, in plan order."""
        out: list[_Deliverable] = []
        for step in plan.steps:
            attempt = chosen.get(step.id)
            if attempt is None:
                continue
            for contract in step.outputs:
                entry = next((o for o in attempt.outputs if o[0] == contract.name), None)
                if contract.deliverable and entry is not None:
                    out.append(_Deliverable(step.id, contract.name, contract.kind, entry[1], attempt,
                                            await self._store.get(conn, entry[1])))
        return out

    async def _cells(self, conn: AsyncConnection, run_id: str, plan: PlanRevision) -> _Cells:
        inputs = {k: tuple((n, s) for n, s in v) for k, v in await (await conn.execute(_EXEC_INPUTS, (run_id,))).fetchall()}
        cells = _Cells([], {})
        for key, revision, step_id, attempt, seq, name, req_sha, resp_sha in await (
                await conn.execute(_JOURNAL, (run_id, list(NOTEBOOK_TOOLS)))).fetchall():
            body = await self._json(resp_sha)
            data = body.get("data") if isinstance(body, dict) else None
            response = data.get("response") if isinstance(data, dict) else None
            if not isinstance(response, dict):
                continue                                    # a refused body: no cell ran
            if name == "sandbox.exec":
                cells.bodies.append(body)                   # number sources: sandbox.exec only (section 6.3)
            code = data.get("code") if name == "profiler.profile" else (await self._json(req_sha)).get("args", {}).get("code")
            if not isinstance(code, str):
                raise PublishError(f"call {key[:12]} of {step_id} has no code to put in the notebook")
            cells.by_step.setdefault((step_id, revision, attempt), []).append(CellRecord(
                run_id=run_id, revision=revision, step_id=step_id, attempt=attempt, call_seq=seq, cell_id=key,
                seed=step_seed(plan.pins.seed_root, step_id), image_digest=response["image_digest"],
                kernel_seq=response.get("kernel_seq"), profile=response["profile"], inputs=inputs.get(key, ()), code=code,
                outputs=tuple(response.get("outputs") or ()), execution_count=response.get("execution_count"),
                setup_code=response.get("setup_code")))
        return cells

    async def _files(self, conn: AsyncConnection, plan: PlanRevision, chosen: Mapping[str, _Attempt],
                     deliverables: Sequence[_Deliverable], rendered: Mapping[str, _Rendered], cells: _Cells,
                     project: str, run_id: str, invalid: list[str]) -> list[_File]:
        """Step 2 of section 6.2: the traced reports, the neutralised CSVs and the notebooks are put in the CAS and registered;
        every file to write. A CSV over `CSV_MAX_BYTES` adds its `csv_too_large` reason to `invalid`. A report the re-check
        withheld is neither registered nor written; a T2 report's HTML and PDF follow the deliverables (step i)."""
        files: list[_File] = []
        renders: list[tuple[_Deliverable, Any, _Rendered]] = []
        for d in deliverables:
            original = await registry.resolve(conn, d.alias)
            ext, media_type = published_as(d.kind, original.media_type)     # by kind; dataset.tabular reads it for CSV or Parquet
            alias, data, sha = d.alias, d.data, original.sha256
            if d.kind == "report.md":
                shown = rendered[d.alias]
                if shown.md is None:                                       # secret_suspect: nothing of it leaves
                    continue
                data = shown.md.encode("utf-8")
                renders.append((d, original, shown))
            elif media_type == "text/csv":
                neutral = await asyncio.to_thread(csv_neutral, d.data, cap=CSV_MAX_BYTES)
                if neutral is None:
                    ext, media_type = OPAQUE
                    if len(d.data) > CSV_MAX_BYTES:                # named, as figure_invalid is (round 4, ruling 1e)
                        invalid.append(f"csv_too_large:{d.step_id}.{d.name}")
                else:
                    data = neutral
            if d.kind == "report.md" or data != d.data:     # the published bytes get their own identity (section 6.2 step 2)
                alias = f"{d.alias}_published"
                row = await self._store.put(conn, data=data, alias=alias, kind=d.kind, media_type=media_type,
                                            revision=d.attempt.revision, attempt=d.attempt.attempt,
                                            meta={"published_from": d.alias}, lineage=original.lineage, actor=ACTOR)
                sha = row.sha256
            files.append(_File(alias, sha, f"{d.step_id}/{d.name}{ext}", data, media_type, f"{d.name}{ext}",
                               d.kind == "figure.png"))
        for d, original, shown in renders:                                  # Revision 10 item 2 step i
            for suffix, kind, media, payload in (("html", "report.html", "text/html", shown.html),
                                                 ("pdf", "report.pdf", "application/pdf", shown.pdf)):
                if payload is None:
                    continue
                row = await self._store.put(conn, data=payload, alias=f"{d.alias}_{suffix}", kind=kind, media_type=media,
                                            revision=d.attempt.revision, attempt=d.attempt.attempt,
                                            meta={"published_from": d.alias}, lineage=original.lineage, actor=ACTOR)
                files.append(_File(f"{d.alias}_{suffix}", row.sha256, f"{d.step_id}/{d.name}.{suffix}", payload, media,
                                   f"{d.name}.{suffix}", False))
        for step in plan.steps:
            attempt = chosen.get(step.id)
            records = cells.by_step.get((step.id, attempt.revision, attempt.attempt)) if attempt else None
            if not records:
                continue
            data = build_notebook(records)
            alias = f"art://{project}/{run_id}/{step.id}/notebook"
            row = await self._store.put(conn, data=data, alias=alias, kind="notebook.ipynb", media_type=NOTEBOOK_MEDIA,
                                        revision=attempt.revision, attempt=attempt.attempt, actor=ACTOR)
            files.append(_File(alias, row.sha256, f"notebooks/{step.id}.ipynb", data, NOTEBOOK_MEDIA, f"{step.id}.ipynb", False))
        rels = [f.rel for f in files]
        if len(set(rels)) != len(rels):
            raise PublishError("two files of the run publish to the same path")
        return files

    async def _write(self, conn: AsyncConnection, run_id: str, project: str, title: str, tier: str, policy: str, request: Any,
                     plan: PlanRevision, plan_digest: str, reasons: Sequence[str], files: Sequence[_File],
                     rendered: Mapping[str, _Rendered], settings: Mapping[str, float], invalid: Sequence[str],
                     extras: Sequence[str] = (), card: tuple[bytes, RunFile] | None = None) -> int:
        """Steps 3-4 of section 6.2: the files and the manifest, the rows and events, the card and the documents. `invalid` holds
        the `figure_invalid` reasons of the figures left out and the `csv_too_large` reasons of the CSVs published opaque;
        `rendered` each report's forms and renderer codes; `extras` the T2 card's own codes; `card` a data card run's profile
        bytes and file (its card replaces the result card, and no document is sent)."""
        published = self._paths.published(project)
        run_dir = published / "runs" / run_id
        provider = synced_folder(run_dir)
        if provider is not None:
            raise SyncedFolderError(run_dir, provider)
        workspace = self._paths.workspace
        base = PurePosixPath(*published.relative_to(workspace).parts, "runs", run_id)
        conflicts: list[str] = []
        written: list[tuple[_File, str]] = []
        for file in files:
            relative = (base / file.rel).as_posix()
            try:
                await asyncio.to_thread(write_once, run_dir.joinpath(*file.rel.split("/")), file.data)
            except PublishConflict:
                conflicts.append(file.rel)
                await append_event(conn, run_id, "service.degraded", actor=ACTOR, level="warn",
                                   data={"service": SERVICE, "reason": CONFLICT, "path": file.rel[:300]})
                continue
            await conn.execute(_PUBLISHED, (relative, file.alias))
            await append_event(conn, run_id, "artifact.published", actor=ACTOR,
                               data={"alias": file.alias, "sha256": file.sha256, "published_path": relative},
                               summary=f"published {file.file_name}"[:140])
            written.append((file, relative))
        for reason in invalid:
            await append_event(conn, run_id, "service.degraded", actor=ACTOR, level="warn",
                               data={"service": SERVICE, "reason": reason})
        for shown in rendered.values():                                     # Revision 10 item 2: one per code per report
            for data in shown.events:
                await append_event(conn, run_id, "service.degraded", actor=ACTOR, level="warn", data=data)
        manifest = {"run_id": run_id, "revision": plan.revision, "digest": plan_digest, "degradations": list(reasons),
                    "files": [{"alias": f.alias, "sha256": f.sha256, "path": rel}
                              for f, rel in sorted(written, key=lambda w: w[1])]}
        if conflicts:
            manifest["conflicts"] = sorted(conflicts)
        try:
            await asyncio.to_thread(write_once, run_dir / "manifest.json", jcs(manifest))
        except PublishConflict:
            conflicts.append("manifest.json")
            await append_event(conn, run_id, "service.degraded", actor=ACTOR, level="warn",
                               data={"service": SERVICE, "reason": CONFLICT, "path": "manifest.json"})
        reply = _reply_to(request)
        if reply is not None:
            folder = "\\".join(("workspace", *base.parts)) + "\\"
            sent = policy == "cloud_ok"          # local_only (M4b-D28) and redacted (round 4, ruling 2): no text and no file
            published_reports = {f"{alias}_published": r.card for alias, r in rendered.items() if r.md is not None}
            body = next((published_reports[f.alias] for f, _ in written if f.alias in published_reports), None)
            text = cut_text(body, int(settings["t1.result_text_chars"])) if sent and body is not None else None
            codes = {code for r in rendered.values() for code in r.codes}
            card_reasons = tuple(sorted({*reasons, *invalid, *([CONFLICT] if conflicts else []), *extras, *codes}))
            if card is not None:                                            # the data card run: no document (module docstring)
                profile, file = card
                await enqueue_tg(conn, data_card_send(
                    reply.chat_id, run_id, policy=policy, profile=profile, file_name=file.file_name, ref=file.ref,
                    degradations=card_reasons, console_url=_console_url(), reply_to_message_id=reply.message_id),
                    dedupe_key=f"{run_id}:result:t1", run_id=run_id)
                return len(written)
            result = result_t1_card(reply.chat_id, RunView(run_id, title, tier, "completed"), text=text, folder=folder,
                                    degradations=card_reasons, reply_to_message_id=reply.message_id,
                                    kept=len(written) if policy == "redacted" else 0, revision=plan.revision)
            await enqueue_tg(conn, result, dedupe_key=f"{run_id}:result:t1", run_id=run_id)
            if sent:
                for file, relative in written[: int(settings["t1.result_documents_max"])]:
                    doc = TgDocument(chat_id=reply.chat_id, published_path=relative, caption=file.file_name,
                                     file_name=file.file_name, media_type=file.media_type, as_photo=file.as_photo,
                                     track=Track(kind="result", run_id=run_id), reply_to_message_id=reply.message_id)
                    await enqueue_tg(conn, doc, dedupe_key=f"{run_id}:doc:{file.sha256[:16]}", run_id=run_id)
        return len(written)


def _reply_to(request: Any) -> TgRef | None:
    reply = request.get("reply_to") if isinstance(request, dict) else None
    return TgRef.model_validate(reply) if isinstance(reply, dict) else None
