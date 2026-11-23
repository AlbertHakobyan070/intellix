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
from pathlib import Path, PurePosixPath
from typing import Any

from psycopg import AsyncConnection, sql
from psycopg.types.json import Jsonb

from ds_agents.artifacts import registry
from ds_agents.artifacts.cas import BlobStore, SyncedFolderError, synced_folder
from ds_agents.artifacts.media import CSV_MAX_BYTES, NOTEBOOK_MEDIA, OPAQUE, csv_neutral, png_ok, published_as
from ds_agents.artifacts.notebook import CellRecord, build_notebook
from ds_agents.artifacts.numbers import number_sources, trace_numbers
from ds_agents.artifacts.store import ArtifactStore
from ds_agents.config import Paths, paths
from ds_agents.db.pool import connect
from ds_agents.engine.state import question_id
from ds_agents.events.append import append_event
from ds_agents.gateway.cards import RunView, cut_text, result_t1_card
from ds_agents.outbox import enqueue_tg
from ds_agents.payloads import TgDocument, TgRef, Track
from ds_agents.plan.canonical import jcs, step_seed
from ds_agents.plan.ir import Json, MethodChoice, PlanRevision
from ds_agents.plan.tables import DecisionTable, TableError, _get_path, evaluate_table, parse_cell

__all__ = ["PublishConflict", "PublishError", "Publisher", "decisive_nulls", "degradations", "limitations_block",
           "params_defaulted", "write_once"]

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


def _method_reasons(choice: MethodChoice, used: str | None, tables: Mapping[str, DecisionTable]) -> list[str]:
    """The reasons one `MethodChoice` gives, in the fixed order of section 6.4: the tie, the inputs, then at most one method
    reason. `used` is the executor's `method_used`; None when it has no `result.json` or no such key."""
    cid = choice.choice_id
    out: list[str] = []
    if choice.tie:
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
    if choice.tie:
        if used not in (None, "none"):
            out.append(f"method_deviation:{cid}")
        return out
    test, fallback = choice.selected.get("test"), choice.selected.get("fallback", "none")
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
                 untraced: int = 0, unreadable: Sequence[str] = ()) -> tuple[str, ...]:
    """Section 6.4, sorted. `events` are `(kind, data)` of the run's `service.degraded`, `check.warn` events; `choices` each
    `MethodChoice` with the `method_used` of its executor (None when absent); `reports` the traced `report.md` texts;
    `profiled` whether the plan has a `profiler.profile` step; `defaulted` the `params_defaulted` names; `unreadable` the
    `<step>/<name>` of each collected JSON artifact that does not parse (Revision 14)."""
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
        out.update(_method_reasons(choice, used, tables))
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
            card = result_t1_card(reply.chat_id, RunView(run_id, run[2], run[1], run[3]), text=None, folder=None,
                                  degradations=(FAILING,), reply_to_message_id=reply.message_id)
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
        traced: dict[str, tuple[str, int]] = {}
        for d in deliverables:
            if d.kind == "report.md":
                text, untraced = trace_numbers(d.data.decode("utf-8"), sources)
                traced[d.alias] = (text, len(untraced))
        reports = [text for text, _ in traced.values()]
        profiled = any(step.tool == "profiler.profile" for step in plan.steps)
        cookbooks = {s.origin.cookbook for s in plan.steps if s.origin is not None}
        asked = {data.get("question_id") for kind, data in events if kind == "question.defaulted"}      # section 6.4: the events
        rows = [QuestionRow(i, s, a, t) for i, s, a, t in await (await conn.execute(_QUESTIONS, (run_id,))).fetchall()
                if i in asked]
        defaulted = params_defaulted(run_id, {c: sorted(plan.params.get(c) or {}) for c in cookbooks
                                              if isinstance(plan.params.get(c), dict)}, rows)
        reasons = degradations(events=events, choices=picked, tables=self._tables, reports=reports, profiled=profiled,
                               defaulted=defaulted, untraced=sum(n for _, n in traced.values()), unreadable=unreadable)
        block = limitations_block(reasons)
        files = await self._files(conn, plan, chosen, deliverables, traced, block, cells, project, run_id, invalid)
        return await self._write(conn, run_id, project, title, tier, policy, request, plan, plan_digest, reasons, files, traced,
                                 settings, invalid)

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
                     deliverables: Sequence[_Deliverable], traced: Mapping[str, tuple[str, int]], block: str, cells: _Cells,
                     project: str, run_id: str, invalid: list[str]) -> list[_File]:
        """Step 2 of section 6.2: the traced reports, the neutralised CSVs and the notebooks are put in the CAS and registered;
        every file to write. A CSV over `CSV_MAX_BYTES` adds its `csv_too_large` reason to `invalid`."""
        files: list[_File] = []
        for d in deliverables:
            original = await registry.resolve(conn, d.alias)
            ext, media_type = published_as(d.kind, original.media_type)     # by kind; dataset.tabular reads it for CSV or Parquet
            alias, data, sha = d.alias, d.data, original.sha256
            if d.kind == "report.md":
                data = _neutral(block + traced[d.alias][0]).encode("utf-8")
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
                     traced: Mapping[str, tuple[str, int]], settings: Mapping[str, float], invalid: Sequence[str]) -> int:
        """Steps 3-4 of section 6.2: the files and the manifest, the rows and events, the card and the documents. `invalid` holds
        the `figure_invalid` reasons of the figures left out and the `csv_too_large` reasons of the CSVs published opaque."""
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
            published_reports = {f"{alias}_published": t[0] for alias, t in traced.items()}
            body = next((published_reports[f.alias] for f, _ in written if f.alias in published_reports), None)
            text = cut_text(body, int(settings["t1.result_text_chars"])) if sent and body is not None else None
            card_reasons = tuple(sorted({*reasons, *invalid, *([CONFLICT] if conflicts else [])}))
            card = result_t1_card(reply.chat_id, RunView(run_id, title, tier, "completed"), text=text, folder=folder,
                                  degradations=card_reasons, reply_to_message_id=reply.message_id,
                                  kept=len(written) if policy == "redacted" else 0)
            await enqueue_tg(conn, card, dedupe_key=f"{run_id}:result:t1", run_id=run_id)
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
