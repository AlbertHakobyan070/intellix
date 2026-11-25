"""The core routes: me, home, the dry run, projects, runs, gates and commands (docs/contracts/M7.md sections 3.1 to 3.3, 4,
5.2 and 5.3; M7-D2, M7-D10, M7-D12 to M7-D14; M7-2a).

Contract:
- `routes` holds the slice's routes, mounted by `api.routes.add_routes` (section 3.1). Reads: `GET /api/me`,
  `GET /api/home`, `POST /api/requests/dry_run`, `GET /api/projects`, `GET /api/runs`, `GET /api/runs/{run}`,
  `GET /api/runs/{run}/plan`, `GET /api/runs/{run}/steps/{step}`, `GET /api/gates/{id}` and `GET /api/commands/{id}`.
  Writes: `POST /api/runs`, `POST /api/runs/{run}/cancel`, `POST /api/runs/{run}/continue`, `POST /api/runs/{run}/fork`
  and `POST /api/gates/{id}`. This module needs no start or cleanup hook, so it defines no `setup` (the lead's W0g
  ruling 10).
- `home_view(conn, deps)` is the one builder of `HomeView`: `GET /api/home` calls it and M7-3's home stream imports it
  (section 5.3; F2-5). Its signature is frozen.
- `GET /api/projects` lists no `bench*` project (`^bench(-|$)`, M8-D40, R6-3): the benchmark's projects are not the owner's.
- Section 3.1: an id in a path is checked against its pattern before any query, and a malformed one is 404 `not_found`.
  Each handler validates its own query and body: an unknown, repeated or invalid field is 400 `bad_request` naming the
  field path and never a value (`_fields`; a part of a path that is not a plain name, such as a key the client chose, is
  `?`). An empty query value is no value. No pydantic `ValidationError` of a request leaves a handler.
- A handler's refusal is `server.ApiFailure(code, message)`; no message holds a data value. The owner is
  `request["owner"]`.
- Section 4 through `api/policy.py`, never re-implemented here (section 1.4): a run's answers are judged by
  `policy.effective_policy` (`NotBound` is 404), a list's cards by `policy.strictest` of the project's and the run's
  policy read in the same statement, and what is shown goes through `event_view`, `gate_payload_view` (with the run's own
  `core.runs.data_policy` as `run_policy`; C7-2), `plan_ir_view`, `check_detail` and `cell_view`. What a policy withholds
  is null and named in `withheld` in section 4's spelling (ruling 21 for `StepDetail`). What `local_only` withholds of a
  cell or a check is not read from the CAS at all.
- §32.15 B.3 (UX-9): under `redacted`, `GET /api/runs/{run}/plan` (its `ir` and its `gate` alike) and `GET /api/gates/gate_...`
  of a plan gate show the names `_hidden_names` reads (the flagged columns of the revision's inputs, as the gate fields alias
  them) as their `column_alias`; the stored plan and payload keep the real names.
- §32.16 C.9 (UX-8): a plan gate, from `GET /api/gates/gate_...` and in `GET /api/runs/{run}/plan` alike (`_plan_gate_view`),
  adds `body.params`, its revision's `ir.params` (the plan Edit's current values; the gate route reads them with the inputs
  by `_GATE_INPUTS`), through `plan_ir_view` (the aliases above under `redacted`); under `local_only` nothing more is read
  and `body.params` is named in `withheld`. The stored payload, its digest
  and its tag do not change. A question's `default_label` for a default with no stored option (a required typed param's
  `not_sure`) is `gate_cards.option_label`'s, the fixed sentence, never the raw id.
- M7-D10: `GateView.payload_sha256` is the hex of `HMAC_SHA256(k_gate, <the row's payload_sha256 as ASCII>)` with
  `k_gate = tag_key.derive(config.tag_key, tag_key.GATE)`, under every policy on one code path (`_tag`); no answer
  holds a gate's plain digest.
- Writes are commands (M7-D9; sections 3.1 and 3.4), all through `_write`. The header `Idempotency-Key` must match
  `^[A-Za-z0-9_-]{16,64}$`, else 400, before the body is read. Then, in order: (1) the row whose `dedupe_key` is
  `api:<key>`: the same kind and the same `plan.canonical.digest` of the payload less a top-level `expect` (section 3.5;
  `SetSetting`, `SetProject`) answers 202 with its id (a replay),
  anything else is 409 `conflict`; (2) only for a new key, the route's refusal; (3) `SQL_INSERT`, whose conflict (two
  requests racing) is answered as (1). The payload is `model_dump(mode="json")` of M2a's or M3b's command model, `actor`
  is `console:<owner id>`, `reply_to` is null (M7-D20), the `run_id` column is section 3.4's. The answer is 202
  `Accepted`; a `start_run`'s `run_id` is `ids.run_id_for_command` of the row, new or replayed. A run's cancel and
  continue are not pre-checked: the pump's handler answers for a run that is not there, in the command's result.
- `POST /api/runs` (M7-6's lines, section 3.4): a non-empty `uploads` gives `StartRun.files` from `api.uploads.run_files`,
  each `RunFile` taken from the upload's `ingest` command as recorded; its refusal (400 naming `project_id` or
  `uploads.<i>`, 409 for an ingest still pending) is (2). A key whose earlier command cannot be matched to every named
  upload is 409, so a key never replays a command without the files the request names (FC-3).
- `POST /api/runs` and `POST /api/requests/dry_run` with a pin (§32.6; ADR-0018 3.2): `cookbook` names a `stable`,
  `tier_min: T1` cookbook of the mounted catalogue, else 400 naming `cookbook`; with a cookbook a `tier` other than null or
  `T1` is 400 naming `tier`; `params` without `cookbook` is the model's 400 naming `params`. A run's refusals come before
  any query. `StartRun` carries `cookbook` and `params`, each `params` value of a column type (the pinned cookbook's
  `ParamSpec`) mapped back as §32.4 says over the named uploads' profiles, under the project's `redacted` only. A pinned dry
  run runs no rules: tier `T1`, `confidence` null, `cookbooks` the pin, the T1 cap.
- `POST /api/runs/{run}/fork` is 503 `unavailable` after its request is validated: no handler serves `fork` (M7-D9).
- `POST /api/gates/{id}` (M7-D10): a gate takes a decision and a batch an `answer`, else 400 naming `action`. A gate's
  posted `payload_sha256` is compared with the row's tag by `hmac.compare_digest` before (1), under any key: any other
  value, the plain digest included, is 409 (`STALE`) and nothing is written or looked up; the command carries the row's
  own digest. For a new key, a gate whose `status != 'open'` is 409 (`CLOSED`) and a hidden one 409 (`HIDDEN`); a batch
  with no open item is `CLOSED`, and one whose open items are all hidden is `HIDDEN`.
- `GET /api/gates/<batch>`'s `QuestionView.field` (§32.3; ADR-0018 1.2) is built only from the stored row (`ask`, `options`,
  `default_option`): no catalogue is read, so a later cookbook version changes nothing an open question shows; an `ask`-null
  row has none. A type that takes columns (`COLUMN_TYPES`) lists the columns of the run's current plan revision's inputs of a
  `PROFILED_KINDS` kind (while that revision binds none, as during intake and planning, the inputs intake binds the files of
  `core.runs.request` to: names by `intake.input_names`, kinds by `kind_for`; §32.15 B.6), input by input in name order,
  each in profile order from `artifacts.preview.profile_of`'s profile:
  `local_only` lists none and reads nothing (`withheld:local_only`); no profile for any input is `not_profiled`. Under
  `redacted` a column that any profile of its blob flags, or every column when a profile of the blob did not read back (fail
  closed), is shown as `data_policy.column_alias(name)` with `HIDDEN_COLUMN`, and so is each such name in the `answer.value`
  (a string or list elements) of an item of that type: the stored answer holds the real name the POST mapped back.
- §32.4: under `redacted` only, a posted string (or list element) that begins `col_` is mapped back before the command is
  built: on `POST /api/gates/<batch>` for a `values` item whose stored `ParamAsk.type` takes columns, over the inputs the
  field lists (the run's current plan inputs, else its request's files); on a gate's `edit` for a
  `changes.params.<cookbook>.<param>` whose type in the mounted catalogue takes columns, over the inputs of the gate's own
  plan revision (a plan gate's revision is not the current one yet). The flagged names F
  and the shown names A are read as the field lists them; an alias of exactly one name of F that is not in A becomes that
  name; an alias of two names of F, or of one that is also in A, is 400 `bad_request` `column_ref_ambiguous: <field path>` and
  nothing is written; any other value passes unchanged. A post with no such value reads nothing more than before.
- No message of a write holds a data value, a digest, a tag or a key.
- `GET /api/commands/{id}` shows only a command whose actor is `console:<owner id>`; any other id answers as one that
  does not exist (C6-2). An `internal_error` result's message is `""` and named unless the command's effective policy is
  `cloud_ok`; a command that names no run and no known project is judged `local_only` (fail closed; ruling 14).
- `GET /api/home?poll=<reason>` adds 1 to the counter `live_polling:<reason>` (section 5.2; FC-6); the api's own
  `HealthItem.detail` names each non-zero one (LR5), the named degradation's record outside the view that degraded.
- A degradation is shown by its name: a `service.degraded` reason or a step's degradation that is not a name (free
  text) is shown as `unnamed_degradation`, under every policy, so no data value reaches `RunDetail.banners`.
- The dry run calls `agents.intake.rules_classification` (which calls `match_candidates`) on the catalogue section 8.1
  mounts, `load_catalogue(paths().cookbooks.parent)` as the orchestrator loads it, read once per process in a worker
  thread. It calls no model (section 1.4). A catalogue that is not mounted is 503 `unavailable`.
- The only row this module writes is a `core.commands` row (M7-D26): no event, no setting. Times are the database's; no
  log line holds a value, a hash or a key.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import hmac
import json
import logging
import re
from collections.abc import Iterable, Mapping
from datetime import datetime
from decimal import Decimal
from importlib import metadata
from pathlib import Path
from typing import Any, Literal

from aiohttp import web
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import Field, TypeAdapter, ValidationError

from ds_agents import tag_key
from ds_agents.agents.intake import input_names, kind_for, rules_classification
from ds_agents.api import DEPS, ApiDeps, policy
from ds_agents.api.auth import is_local
from ds_agents.api.models import (
    Accepted,
    Appearance,
    AttemptRow,
    CallRow,
    CancelIn,
    CellRow,
    CheckCounts,
    CheckRow,
    ColumnChoice,
    CommandView,
    DataPolicy,
    DryRunIn,
    DryRunOut,
    Estimate,
    FieldView,
    ForkIn,
    GateActionIn,
    GateView,
    HealthItem,
    HomeView,
    MeOut,
    OutputRef,
    PlanView,
    ProjectCard,
    ProjectList,
    QuestionBatchView,
    QuestionOption,
    QuestionView,
    RunCard,
    RunDetail,
    RunPage,
    SpendView,
    StartRunIn,
    StepDetail,
    StepRow,
    ValueChoice,
    WaitingItem,
)
from ds_agents.api.server import ApiFailure
from ds_agents.artifacts import preview
from ds_agents.artifacts.cas import LocalCas
from ds_agents.budget.kinds import LedgerKind, load_ledger_kinds
from ds_agents.budget.reservation import quantity
from ds_agents.checks.models import ChecksReport
from ds_agents.config import paths
from ds_agents.engine.program import ParamAsk, QuestionAsk, QuestionItem, StepFailedAsk
from ds_agents.engine.questions import COLUMN_TYPES
from ds_agents.events.listen import EventRow
from ds_agents.gateway.gate_cards import failure_sentence, item_name, option_label
from ds_agents.health.status import ComponentHealth, read_health
from ds_agents.ids import run_id_for_command
from ds_agents.payloads import (
    RUN_LABEL,
    AnswerCommand,
    Cancel,
    CommandPayload,
    CommandResult,
    Continue,
    GateDecisionCommand,
    RunFile,
    StartRun,
)
from ds_agents.plan.canonical import digest as canonical_digest
from ds_agents.plan.catalogue import Catalogue, load_catalogue
from ds_agents.plan.content import ContentError
from ds_agents.plan.ir import GATE_ID, RUN_ID, STEP_ID, Frozen, Json, PlanRevision, ProjectIdStr, RunIdStr, Step, Tier
from ds_agents.policy.data_policy import PROFILED_KINDS, column_alias

__all__ = ["CLOSED", "COLUMN_TYPES", "HIDDEN", "HIDDEN_COLUMN", "SQL_BATCH_STATE", "SQL_DEDUPE", "SQL_GATE_STATE", "SQL_INSERT",
           "SQL_SETTING", "STALE", "home_view", "routes"]

log = logging.getLogger("ds_agents.api")
routes = web.RouteTableDef()

POLLING = ("live_polling:ios", "live_polling:quick_tunnel", "live_polling:failures")   # section 2.7's names, in its order
ACTIVE_MAX, RECENT_MAX = 20, 5                       # HomeView (section 3.3)
STEP_EVENTS_MAX = 50                                 # section 12.4: a step's last 50 events
CELL_OUTPUT_MAX = 4096                               # section 12.4: a cell's text output
BODY_READ_MAX = 8 * 1024 * 1024                      # a journal body or a ChecksReport read from the CAS, as a profile is
UNNAMED = "unnamed_degradation"

_RUN, _GATE, _STEP = re.compile(RUN_ID), re.compile(GATE_ID), re.compile(STEP_ID)
_BATCH = re.compile(r"^b_[0-9A-HJKMNP-TV-Z]{26}$")   # models.BatchIdStr
_COMMAND = re.compile(r"^[0-9]{1,18}$")              # core.commands.id, a bigserial
_NAME = re.compile(r"[A-Za-z0-9_]{1,40}")            # a part of a field path the answer may repeat
_FLOAT_MAX = 2**53 - 1                               # the largest number jsonb returns as it was written (as `Json`'s integers)
_DEGRADATION = re.compile(r"[a-z][a-z0-9_]*(:[a-z0-9_.:-]{1,120})?")     # a name, or `<name>:<an id of the plan>`
_TERMINAL = "('completed', 'failed', 'cancelled')"


# --- requests: ids, queries, bodies (section 3.1) ----------------------------------------------------------------------------


class _NoQuery(Frozen):
    pass


class _HomeQuery(Frozen):
    poll: Literal["ios", "quick_tunnel", "failures"] | None = None        # section 5.2


class _RunsQuery(Frozen):
    status: Literal["active", "completed", "failed", "cancelled"] | None = None
    project: ProjectIdStr | None = None
    tier: Tier | None = None
    before: RunIdStr | None = None
    limit: int = Field(default=50, ge=1, le=200)


class _PlanQuery(Frozen):
    revision: int | None = Field(default=None, ge=1, le=2**31 - 1)


def _not_found(what: str) -> ApiFailure:
    return ApiFailure("not_found", f"no such {what}")


def _fields(names: Iterable[str]) -> ApiFailure:
    """400 naming the refused fields; a list longer than ApiErrorBody's 500 characters is cut at a name and ends ", ..."."""
    text = "invalid or unknown field: " + ", ".join(sorted(set(names)))
    return ApiFailure("bad_request", text if len(text) <= 500 else text[:text.rfind(", ", 0, 495)] + ", ...")


def _path(loc: Iterable[object]) -> str:
    return ".".join(part if _NAME.fullmatch(part := str(p)) else "?" for p in loc)


def _invalid(err: ValidationError, whole: str = "body") -> ApiFailure:
    """400 naming each refused field's path (engine/commands.py `_paths`' form) and never its value. `whole` names a
    refusal of the model as a whole (a model validator's, whose `loc` is empty)."""
    return _fields(_path(e["loc"]) or whole
                   for e in err.errors(include_url=False, include_context=False, include_input=False))


def _path_id(request: web.Request, name: str, pattern: re.Pattern[str], what: str, max_length: int = 128) -> str:
    value = request.match_info[name]
    if len(value) > max_length or pattern.fullmatch(value) is None:
        raise _not_found(what)                                           # before any query (section 3.1)
    return value


def _query[M: Frozen](request: web.Request, model: type[M]) -> M:
    query = request.query
    repeated = {name for name in query if len(query.getall(name)) > 1}
    if repeated:
        raise _fields(name if _NAME.fullmatch(name) else "?" for name in repeated)
    try:
        return model.model_validate({name: value for name, value in query.items() if value != ""})
    except ValidationError as err:
        raise _invalid(err) from None


def _no_constant(name: str) -> None:
    raise ValueError("not JSON")                                         # NaN, Infinity


def _unstorable(data: object) -> list[str]:
    """The paths of what jsonb would not hand back as written, so what a command's payload may not hold: a float beyond
    +-(2^53 - 1), which it returns as an integer that `Json` and plan.canonical refuse (the replay of section 3.1 (1) would
    fail and the pump could not read the command), and a string or a key holding U+0000, which it cannot store."""
    bad: list[tuple] = []
    todo: list[tuple[tuple, object]] = [((), data)]
    while todo:                                                          # no recursion: the depth is the client's
        path, value = todo.pop()
        if isinstance(value, dict):
            bad += [(*path, name) for name in value if "\x00" in name]
            todo += [((*path, name), item) for name, item in value.items()]
        elif isinstance(value, list):
            todo += [((*path, index), item) for index, item in enumerate(value)]
        elif isinstance(value, float) and abs(value) > _FLOAT_MAX or isinstance(value, str) and "\x00" in value:
            bad.append(path)
    return [_path(path) for path in bad]


async def _body[M: Frozen](request: web.Request, model: type[M], whole: str = "body") -> M:
    raw = await request.read()                                           # over 64 KiB: M7-1's 413 (section 3.1)
    try:
        data = json.loads(raw, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise _fields(["body"]) from None
    if not isinstance(data, dict):
        raise _fields(["body"])
    if bad := _unstorable(data):
        raise _fields(bad)
    try:
        return model.model_validate(data)
    except ValidationError as err:
        raise _invalid(err, whole) from None


def _json(answer: Frozen, status: int = 200) -> web.Response:
    return web.Response(status=status, text=answer.model_dump_json(), content_type="application/json", charset="utf-8")


# --- shared reads ------------------------------------------------------------------------------------------------------------

SQL_SETTING = "SELECT value FROM core.settings WHERE key = %s"


async def _setting(conn: AsyncConnection, key: str) -> Any:
    row = await (await conn.execute(SQL_SETTING, (key,))).fetchone()
    return None if row is None else row[0]


@functools.lru_cache(maxsize=1)
def _kinds() -> Mapping[str, LedgerKind]:
    return load_ledger_kinds()                                           # the package's own kinds.d: it does not change


# ponytail: read once per process, as the orchestrator reads it; a changed cookbook needs an api restart.
@functools.lru_cache(maxsize=1)
def _load_catalogue(root: Path) -> Catalogue:
    return load_catalogue(root)


async def _effective(conn: AsyncConnection, project_id: str, run_id: str | None = None, what: str = "run") -> DataPolicy:
    try:
        return await policy.effective_policy(conn, project_id=project_id, run_id=run_id)
    except policy.NotBound:
        raise _not_found(what) from None


# --- run cards ---------------------------------------------------------------------------------------------------------------

# usd: core.run_spend (commits); reserved: the run's open llm_usd reservations (core.ledger_open); needs: open, unhidden
# gates plus batches with an open, unhidden question (section 3.3; a hidden row counts nowhere, M3b section 8.8), and 0 for a
# terminal run: the predicate `_waiting` reads (L-155), so a card and the waiting list never disagree.
_CARDS = f"""
SELECT r.id, r.title, r.tier, r.project_id, r.status, r.origin, r.data_policy, p.data_policy, r.created_at, r.updated_at,
       r.finished_at, r.budget, r.request ->> 'text', r.current_revision, r.last_seq,
       coalesce((SELECT s.usd FROM core.run_spend s WHERE s.run_id = r.id), 0),
       coalesce((SELECT sum(o.qty) FROM core.ledger_open o WHERE o.run_id = r.id AND o.kind = 'llm_usd'), 0),
       CASE WHEN r.status IN {_TERMINAL} THEN 0 ELSE
       (SELECT count(*) FROM core.gates g WHERE g.run_id = r.id AND g.status = 'open' AND g.hidden_at IS NULL)
       + (SELECT count(DISTINCT q.batch_id) FROM core.questions q
           WHERE q.run_id = r.id AND q.status = 'open' AND q.hidden_at IS NULL) END
  FROM core.runs r JOIN core.projects p ON p.id = r.project_id
 WHERE (%(run)s::text IS NULL OR r.id = %(run)s)
   AND (%(status)s::text IS NULL OR CASE %(status)s::text WHEN 'active' THEN r.status NOT IN {_TERMINAL}
                                                          WHEN 'terminal' THEN r.status IN {_TERMINAL}
                                                          ELSE r.status = %(status)s END)
   AND (%(project)s::text IS NULL OR r.project_id = %(project)s)
   AND (%(tier)s::text IS NULL OR r.tier = %(tier)s)
   AND (%(before)s::text IS NULL
        OR (r.created_at, r.id) < (SELECT b.created_at, b.id FROM core.runs b WHERE b.id = %(before)s))
 ORDER BY r.created_at DESC, r.id DESC LIMIT %(limit)s"""


async def _card_rows(conn: AsyncConnection, *, run: str | None = None, status: str | None = None, project: str | None = None,
                     tier: str | None = None, before: str | None = None, limit: int = 1) -> list[tuple]:
    cur = await conn.execute(_CARDS, {"run": run, "status": status, "project": project, "tier": tier, "before": before,
                                      "limit": limit})
    return await cur.fetchall()


def _card(row: tuple, effective: DataPolicy | None = None) -> RunCard:
    """One `_CARDS` row as a `RunCard`; `effective` is the policy a run route already read, else section 4's rule over the
    row's two policies. The cap is `llm_usd` as `PgLedger.caps` reads it: the run's budget, else its tier's default."""
    (run_id, title, tier, project_id, status, origin, run_policy, project_policy, created_at, updated_at, finished_at, budget,
     _text, _revision, _last_seq, usd, reserved, needs_you) = row
    cap = budget["llm_usd"] if "llm_usd" in budget else _kinds()["llm_usd"].caps[tier]
    return RunCard(
        run_id=run_id, title=title, tier=tier, project_id=project_id, status=status,
        status_label="waiting for your approval" if needs_you > 0 else RUN_LABEL[status], origin=origin,
        data_policy=effective or policy.strictest(project_policy, run_policy), created_at=created_at, updated_at=updated_at,
        finished_at=finished_at, usd=float(usd), reserved_usd=float(reserved), cap_usd=float(quantity(cap)),
        needs_you=needs_you)


# a run that is not terminal: a resumable cancel keeps its open gates and questions for /continue (M3a-D29), and the rows a
# cancel left open before L-155 are never shown either (this read is their repair: cancelling them would break /continue)
_LIVE_RUN = f"SELECT r.id FROM core.runs r WHERE r.status NOT IN {_TERMINAL}"
_WAITING_GATES = f"""
SELECT g.id, g.run_id, g.kind, coalesce(g.payload ->> 'title', ''), g.step_id, g.created_at, g.deadline_at
  FROM core.gates g
 WHERE g.status = 'open' AND g.hidden_at IS NULL AND (%(run)s::text IS NULL OR g.run_id = %(run)s)
   AND g.run_id IN ({_LIVE_RUN})"""
# a batch with an open, unhidden question: its first question (by id, the order every card uses), when it opened, and
# the earliest deadline of what is still open
_WAITING_BATCHES = f"""
SELECT q.batch_id, q.run_id, (array_agg(q.question ORDER BY q.id))[1], (array_agg(q.step_id ORDER BY q.id))[1],
       min(q.created_at), min(q.deadline_at) FILTER (WHERE q.status = 'open' AND q.hidden_at IS NULL)
  FROM core.questions q
 WHERE q.batch_id IN (SELECT o.batch_id FROM core.questions o
                       WHERE o.status = 'open' AND o.hidden_at IS NULL AND (%(run)s::text IS NULL OR o.run_id = %(run)s)
                         AND o.run_id IN ({_LIVE_RUN}))
 GROUP BY q.batch_id, q.run_id"""


async def _waiting(conn: AsyncConnection, run: str | None = None) -> tuple[WaitingItem, ...]:
    """What waits for the owner, oldest first: open gates and batches with an open question; hidden rows and the items of a
    terminal run never."""
    gates = await (await conn.execute(_WAITING_GATES, {"run": run})).fetchall()
    batches = await (await conn.execute(_WAITING_BATCHES, {"run": run})).fetchall()
    items = [WaitingItem(object="gate", id=gate, run_id=run_id, gate_kind=kind, title=title, step_id=step_id,
                         opened_at=opened_at, deadline_at=deadline_at)
             for gate, run_id, kind, title, step_id, opened_at, deadline_at in gates]
    items += [WaitingItem(object="questions", id=batch, run_id=run_id, gate_kind=None, title=text[:120], step_id=step_id,
                          opened_at=opened_at, deadline_at=deadline_at)
              for batch, run_id, text, step_id, opened_at, deadline_at in batches]
    return tuple(sorted(items, key=lambda item: (item.opened_at, item.id)))


# --- GET /api/me -------------------------------------------------------------------------------------------------------------


@routes.get("/api/me")
async def me(request: web.Request) -> web.Response:
    _query(request, _NoQuery)
    deps, owner = request.app[DEPS], request["owner"]
    async with deps.pool.connection() as conn:
        stored = await _setting(conn, "console.appearance")
    return _json(MeOut(
        user_id=owner.user_id, version=metadata.version("ds-agents"), public_url=deps.config.public_url,
        session_expires_at=owner.expires_at,                             # the session row's own (R3-7)
        appearance=Appearance.model_validate({} if stored is None else stored),
        local=owner.local and is_local(request),                         # a local session on a local request (S3-4)
        upload_max_bytes=deps.config.upload_max_bytes))


# --- Home (sections 3.3, 5.2, 5.3) -------------------------------------------------------------------------------------------

# as the daily cap counts it (budget/pg_ledger.py `_ACCOUNT_USED`): llm_usd commits plus open reservations of the UTC day
_TODAY = """
SELECT coalesce(sum(u.qty), 0)
  FROM (SELECT qty FROM core.ledger
         WHERE kind = 'llm_usd' AND phase = 'commit' AND ts >= date_trunc('day', now(), 'UTC')
        UNION ALL
        SELECT qty FROM core.ledger_open WHERE kind = 'llm_usd' AND ts >= date_trunc('day', now(), 'UTC')) u"""


def _age(at: str, now: datetime) -> float | None:
    try:
        return (now - datetime.fromisoformat(at)).total_seconds()
    except (ValueError, TypeError):                                      # not a time, or one with no zone
        return None


def _health(components: Iterable[ComponentHealth], now: datetime, counters: Mapping[str, int]) -> tuple[HealthItem, ...]:
    """`read_health`'s services, each orchestrator probe after its service, and the api's own item, whose detail names
    each non-zero `live_polling:<reason>` counter (LR5). The api's item is there even before its first heartbeat."""
    polling = ",".join(f"{name}={counters[name]}" for name in POLLING if counters.get(name))
    items: list[HealthItem] = []
    for component in components:
        items.append(HealthItem(name=component.service, state=component.state, age_s=component.age_s,
                                detail=polling if component.service == "api" else ""))
        if component.service == "orchestrator" and component.detail is not None:
            items += [HealthItem(name=f"probe:{name}", state="up" if probe.ok else "down", age_s=_age(probe.at, now),
                                 detail=probe.detail) for name, probe in sorted(component.detail.probes.items())]
    if not any(item.name == "api" for item in items):
        items.append(HealthItem(name="api", state="absent", age_s=None, detail=polling))
    return tuple(items)


async def home_view(conn: AsyncConnection, deps: ApiDeps) -> HomeView:
    """`HomeView` for both Home routes (section 5.3; F2-5): `GET /api/home` and M7-3's `GET /api/stream`."""
    components, now = await read_health(conn)
    active = await _card_rows(conn, status="active", limit=ACTIVE_MAX)
    recent = await _card_rows(conn, status="terminal", limit=RECENT_MAX)
    (today,) = await (await conn.execute(_TODAY)).fetchone()
    stored = await _setting(conn, "budget.daily_usd")
    cap = None if stored is None else quantity(stored)
    return HomeView(
        at=now, active=tuple(map(_card, active)), recent=tuple(map(_card, recent)), waiting=await _waiting(conn),
        spend=SpendView(today_usd=float(today), cap_usd=None if cap is None else float(cap),
                        warn=cap is not None and today >= Decimal("0.8") * cap),             # D12's 80 % alert
        health=_health(components, now, deps.counters))


@routes.get("/api/home")
async def home(request: web.Request) -> web.Response:
    query = _query(request, _HomeQuery)
    deps = request.app[DEPS]
    if query.poll is not None:                                           # a polling client: the named degradation (FC-6)
        name = f"live_polling:{query.poll}"
        deps.counters[name] = deps.counters.get(name, 0) + 1
    async with deps.pool.connection() as conn:
        return _json(await home_view(conn, deps))


# --- POST /api/requests/dry_run (M7-D2) --------------------------------------------------------------------------------------


@routes.post("/api/requests/dry_run")
async def dry_run(request: web.Request) -> web.Response:
    _query(request, _NoQuery)
    body = await _body(request, DryRunIn)
    deps = request.app[DEPS]
    async with deps.pool.connection() as conn:
        project = body.project_id if body.project_id is not None else await _setting(conn, "projects.default")
        if not isinstance(project, str):                                 # no default project is set
            raise _not_found("project")
        data_policy = await _effective(conn, project, what="project")
    catalogue = await _mounted()
    if body.cookbook is not None:                                        # §32.6: a pin runs no rules
        _pin(catalogue, body.cookbook)
        tier, confidence, cookbooks = "T1", None, (body.cookbook,)
    else:
        found = rules_classification(body.text, body.attachments, catalogue)     # pure: the rules and match_candidates only
        tier, confidence, cookbooks = found.tier, found.confidence, tuple(c.id for c in found.cookbook_candidates)
    return _json(DryRunOut(
        tier=tier, confidence=confidence, cookbooks=cookbooks, missing_params=(), data_policy=data_policy,
        estimate=Estimate(cap_usd=float(_kinds()["llm_usd"].caps[tier]), eta_p50_s=None, eta_p80_s=None, eta_source=None)))


async def _mounted() -> Catalogue:
    """The mounted catalogue (section 8.1), read once per process in a worker thread; 503 when it is not mounted."""
    try:
        return await asyncio.to_thread(_load_catalogue, paths().cookbooks.parent)
    except ContentError:
        raise ApiFailure("unavailable", "the cookbook catalogue is not mounted") from None


def _pin(catalogue: Catalogue, cookbook: str) -> None:
    """§32.6: a pinned cookbook is a `stable`, `tier_min: T1` one of the mounted catalogue, else 400 naming `cookbook`."""
    loaded = catalogue.cookbooks.get(cookbook)
    if loaded is None or loaded.spec.status != "stable" or loaded.spec.tier_min != "T1":
        raise _fields(["cookbook"])


# --- GET /api/projects (R3-2) ------------------------------------------------------------------------------------------------

_PROJECTS = """
SELECT p.id, p.title, p.goal, p.data_policy, p.created_at, count(r.id), max(r.created_at)
  FROM core.projects p LEFT JOIN core.runs r ON r.project_id = p.id
 WHERE p.id !~ '^bench(-|$)'
 GROUP BY p.id ORDER BY p.created_at DESC, p.id DESC"""


@routes.get("/api/projects")
async def projects(request: web.Request) -> web.Response:
    _query(request, _NoQuery)
    async with request.app[DEPS].pool.connection() as conn:
        rows = await (await conn.execute(_PROJECTS)).fetchall()
        default = await _setting(conn, "projects.default")
    return _json(ProjectList(projects=tuple(
        ProjectCard(project_id=project_id, title=title, goal=goal, data_policy=policy.strictest(data_policy),
                    created_at=created_at, runs=runs, last_run_at=last_run_at, default=project_id == default)
        for project_id, title, goal, data_policy, created_at, runs, last_run_at in rows)))


# --- GET /api/runs -----------------------------------------------------------------------------------------------------------


@routes.get("/api/runs")
async def runs(request: web.Request) -> web.Response:
    query = _query(request, _RunsQuery)
    async with request.app[DEPS].pool.connection() as conn:
        rows = await _card_rows(conn, status=query.status, project=query.project, tier=query.tier, before=query.before,
                                limit=query.limit + 1)                   # one more: is there a next page
    page = rows[:query.limit]
    return _json(RunPage(runs=tuple(map(_card, page)), next_before=page[-1][0] if len(rows) > query.limit else None))


# --- steps of a plan ---------------------------------------------------------------------------------------------------------

_LATEST_ATTEMPTS = """
SELECT DISTINCT ON (step_id) step_id, revision, attempt, status, started_at, finished_at, degradation, outputs
  FROM core.step_attempts WHERE run_id = %s AND revision <= %s ORDER BY step_id, revision DESC, attempt DESC"""
_STEP_USD = """
SELECT step_id, sum(qty) FROM core.ledger
 WHERE run_id = %s AND kind = 'llm_usd' AND phase = 'commit' AND step_id IS NOT NULL GROUP BY step_id"""
# the model of each step's last committed llm call, with the attempt it belongs to
_STEP_ENGINE = """
SELECT DISTINCT ON (j.step_id) j.step_id, j.revision, j.attempt, l.model
  FROM core.journal j JOIN core.ledger l ON l.call_key = j.call_key AND l.kind = 'llm_usd' AND l.phase = 'commit'
 WHERE j.run_id = %s AND j.kind = 'llm' AND l.model IS NOT NULL
 ORDER BY j.step_id, j.revision DESC, j.attempt DESC, j.call_seq DESC, l.issue DESC"""


def _depths(steps: Iterable[Step]) -> dict[str, int]:
    """Each step's longest path from a root, 0-based (the DAG layer)."""
    needs = {step.id: step.depends_on for step in steps}
    depths: dict[str, int] = {}

    def depth(step_id: str) -> int:
        if step_id not in depths:
            depths[step_id] = 0                                          # a cycle ends here: a plan has none
            depths[step_id] = 1 + max((depth(d) for d in needs[step_id] if d in needs), default=-1)
        return depths[step_id]

    return {step_id: depth(step_id) for step_id in needs}


async def _step_rows(conn: AsyncConnection, plan: PlanRevision, project_id: str, effective: DataPolicy) -> tuple[StepRow, ...]:
    """The plan's steps in plan order, each with its latest attempt of this revision or an earlier one. Under
    `local_only` no output hash is shown (section 4's hashes bullet; C6-1)."""
    run_id = plan.run_id
    attempts = {row[0]: row[1:] for row in await (await conn.execute(_LATEST_ATTEMPTS, (run_id, plan.revision))).fetchall()}
    spent = dict(await (await conn.execute(_STEP_USD, (run_id,))).fetchall())
    engines = {row[0]: row[1:] for row in await (await conn.execute(_STEP_ENGINE, (run_id,))).fetchall()}
    depths = _depths(plan.steps)
    hashes = effective != "local_only"
    rows = []
    for step in plan.steps:
        revision, attempt, status, started_at, finished_at, degradation, outputs = attempts.get(step.id, (None,) * 6 + ([],))
        bound = {entry["name"]: entry["sha256"] for entry in outputs} if hashes else {}
        engine_revision, engine_attempt, model = engines.get(step.id, (None, None, None))
        rows.append(StepRow(
            step_id=step.id, title=step.title, kind=step.kind, agent=step.agent, desk=step.desk, skills=step.skills,
            inputs=tuple(binding.source for binding in step.inputs),
            engine=model if attempt is not None and (engine_revision, engine_attempt) == (revision, attempt) else None,
            depends_on=step.depends_on, depth=depths[step.id], side_effect_max=step.side_effect_max,
            gated=step.gate is not None, state=status or "pending", attempt=attempt, started_at=started_at,
            finished_at=finished_at, usd=float(spent.get(step.id, 0)), degradation=degradation,
            outputs=tuple(OutputRef(name=contract.name, ref=f"{project_id}/{run_id}/{step.id}/{contract.name}",
                                    kind=contract.kind, sha256=bound.get(contract.name)) for contract in step.outputs)))
    return tuple(rows)


_PLAN = """
SELECT revision, parent_revision, digest, ir, reason, status, created_at, approved_by, locked_at
  FROM core.plan_revisions WHERE run_id = %s AND revision = %s"""


async def _run(conn: AsyncConnection, run_id: str) -> tuple[tuple, DataPolicy]:
    """The run's `_CARDS` row and its effective policy, read now (section 4); 404 when there is no such run, which is also
    the answer while a just-written `start_run` is unapplied (section 3.2)."""
    rows = await _card_rows(conn, run=run_id)
    if not rows:
        raise _not_found("run")
    return rows[0], await _effective(conn, rows[0][3], run_id)


# --- GET /api/runs/{run} -----------------------------------------------------------------------------------------------------

# check.pass, check.warn and check.fail events of each step's latest attempt, the last one per check id (F2-10)
_CHECK_COUNTS = """
SELECT c.kind, count(*)
  FROM (SELECT DISTINCT ON (e.step_id, e.data ->> 'check_id') e.kind
          FROM core.events e
          JOIN (SELECT DISTINCT ON (step_id) step_id, revision, attempt FROM core.step_attempts
                 WHERE run_id = %(run)s ORDER BY step_id, revision DESC, attempt DESC) a
            ON a.step_id = e.step_id AND a.attempt = e.attempt AND a.revision::text = e.data ->> 'revision'
         WHERE e.run_id = %(run)s AND e.kind IN ('check.pass', 'check.warn', 'check.fail')
           AND e.data ->> 'check_id' IS NOT NULL
         ORDER BY e.step_id, e.data ->> 'check_id', e.seq DESC) c
 GROUP BY c.kind"""
_DEGRADED = "SELECT DISTINCT data ->> 'reason' FROM core.events WHERE run_id = %s AND kind = 'service.degraded'"
_PUBLISHED = "SELECT published_path FROM core.artifacts WHERE run_id = %s AND published_path IS NOT NULL LIMIT 1"


def _banner(name: object) -> str:
    return name if isinstance(name, str) and _DEGRADATION.fullmatch(name) else UNNAMED


@routes.get("/api/runs/{run}")
async def run_detail(request: web.Request) -> web.Response:
    run_id = _path_id(request, "run", _RUN, "run")
    _query(request, _NoQuery)
    async with request.app[DEPS].pool.connection() as conn:
        row, effective = await _run(conn, run_id)
        project_id, request_text, revision, last_seq = row[3], row[12], row[13], row[14]
        steps: tuple[StepRow, ...] = ()
        if revision is not None:
            plan = await (await conn.execute(_PLAN, (run_id, revision))).fetchone()
            if plan is not None:
                steps = await _step_rows(conn, PlanRevision.model_validate(plan[3]), project_id, effective)
        counts = dict(await (await conn.execute(_CHECK_COUNTS, {"run": run_id})).fetchall())
        reasons = [reason for (reason,) in await (await conn.execute(_DEGRADED, (run_id,))).fetchall()]
        published = await (await conn.execute(_PUBLISHED, (run_id,))).fetchone()
        waiting = await _waiting(conn, run_id)
    folder = None                                                        # workspace-relative: projects/<slug>/runs/<run>
    if published is not None and (cut := published[0].find(f"/runs/{run_id}/")) >= 0:
        folder = published[0][:cut] + f"/runs/{run_id}"
    banners = {_banner(reason) for reason in reasons} | {_banner(s.degradation) for s in steps if s.degradation is not None}
    return _json(RunDetail(
        run=_card(row, effective), request_text=request_text or "", current_revision=revision,
        checks=CheckCounts(passed=counts.get("check.pass", 0), warned=counts.get("check.warn", 0),
                           failed=counts.get("check.fail", 0)),
        steps=steps, waiting=waiting, banners=tuple(sorted(banners)), published_path=folder, last_seq=last_seq,
        withheld=("steps[*].outputs[*].sha256",) if effective == "local_only" else ()))


# --- gates and question batches (M7-D10) -------------------------------------------------------------------------------------

_GATE_COLUMNS = ("g.id, g.run_id, g.kind, g.status, g.hidden_at IS NOT NULL, g.payload, g.payload_sha256, g.default_action, "
                 "g.deadline_at, g.created_at, g.decided_by, g.decided_at")
_GATES = f"SELECT {_GATE_COLUMNS}, r.project_id, r.data_policy FROM core.gates g JOIN core.runs r ON r.id = g.run_id "
_GATE_ROW = _GATES + "WHERE g.id = %s"
_PLAN_GATE = (_GATES + "WHERE g.run_id = %s AND g.revision = %s AND g.kind = 'plan' "
              "ORDER BY g.created_at DESC, g.id DESC LIMIT 1")               # the revision's plan gate, the newest
_BATCH_ITEMS = """
SELECT q.id, q.run_id, q.step_id, q.question, q.options, q.default_option, q.consequence, q.status, q.hidden_at IS NOT NULL,
       q.answer, q.deadline_at, r.project_id, q.ask
  FROM core.questions q JOIN core.runs r ON r.id = q.run_id WHERE q.batch_id = %s ORDER BY q.id"""
# §32.3-§32.4: the inputs of the run's current plan revision; of a gate's own revision, with the run's project
_RUN_INPUTS = ("SELECT p.ir -> 'inputs' FROM core.runs r JOIN core.plan_revisions p ON p.run_id = r.id "
               "AND p.revision = r.current_revision WHERE r.id = %s")
_GATE_INPUTS = ("SELECT p.ir -> 'inputs', r.project_id, p.ir -> 'params' FROM core.gates g JOIN core.runs r ON r.id = g.run_id "
                "JOIN core.plan_revisions p ON p.run_id = g.run_id AND p.revision = g.revision WHERE g.id = %s")
_BATCH_ASKS = ("SELECT q.id, q.question, q.ask, r.project_id FROM core.questions q JOIN core.runs r ON r.id = q.run_id "
               "WHERE q.batch_id = %s ORDER BY q.id")
_RUN_FILES = "SELECT request -> 'files' FROM core.runs WHERE id = %s"            # §32.15 B.6: before the plan binds inputs
HIDDEN_COLUMN = "personal-data column (name hidden)"
_ASK: TypeAdapter[ParamAsk | StepFailedAsk] = TypeAdapter(QuestionAsk)
_ColumnsState = Literal["listed", "not_profiled", "withheld:local_only"]


def _tag(deps: ApiDeps, digest: str) -> str:
    """M7-D10's tag of a gate row's digest: the one place a digest becomes its tag, for the answer and for the decision's
    pre-check alike, under every policy."""
    k_gate = tag_key.derive(deps.config.tag_key, tag_key.GATE)
    return hmac.new(k_gate, digest.encode("ascii"), "sha256").hexdigest()


def _gate_view(row: tuple, deps: ApiDeps, effective: DataPolicy, names: frozenset[str] = frozenset()) -> GateView:
    """A `_GATE_COLUMNS` row (with the run's project and its own policy) as section 4 shows it: the tag, never the plain
    digest (M7-D10; C6-1); a plan gate's names in `names` as their alias under `redacted` (§32.15 B.3)."""
    (gate_id, run_id, kind, status, hidden, payload, digest, default_action, deadline_at, created_at, decided_by, decided_at,
     _project_id, run_policy) = row
    shown, withheld = policy.gate_payload_view(payload, effective, run_policy=run_policy,     # the run's own copy (C7-2)
                                               hidden=names)
    return GateView(
        gate_id=gate_id, run_id=run_id, kind=kind, status=status, hidden=hidden, payload=shown,
        payload_sha256=_tag(deps, digest), default_action=default_action,
        deadline_at=deadline_at, created_at=created_at, decided_by=decided_by, decided_at=decided_at, withheld=withheld)


def _plan_gate_view(row: tuple, deps: ApiDeps, effective: DataPolicy, names: frozenset[str], params: Json) -> GateView:
    """A plan gate's `_gate_view` with §32.16 C.9's `body.params`, its revision's `ir.params` (None: not read, none shown)
    through `plan_ir_view` with `names`; under `local_only` none, and `body.params` named in `withheld`."""
    view = _gate_view(row, deps, effective, names)
    if effective == "local_only":
        return view.model_copy(update={"withheld": (*view.withheld, "body.params")})
    body = view.payload.get("body")
    if params is None or not isinstance(body, dict):
        return view
    shown = policy.plan_ir_view({"params": params}, effective, hidden=names)["params"]
    return view.model_copy(update={"payload": {**view.payload, "body": {**body, "params": shown}}})


async def _profiled_columns(conn: AsyncConnection, project_id: str, inputs: Json,
                            effective: DataPolicy) -> list[tuple[str, str, str, bool]] | None:
    """(input, column name, dtype, shown as its alias) of every profiled input, input by input, in profile order; None when
    no input has a profile. Not for `local_only` (its columns are withheld unread)."""
    profiled = [i for i in inputs or () if i["kind"] in PROFILED_KINDS]
    cas = LocalCas(paths().cas) if profiled else None
    found: list[tuple[str, str, str, bool]] | None = None
    for item in profiled:
        own, flagged, intact = await preview.profile_of(conn, cas, project_id=project_id, sha256=item["sha256"])
        if own is None:
            continue
        found = found or []
        found += [(item["name"], c["name"], c["dtype"], effective == "redacted" and (not intact or c["name"] in flagged))
                  for c in own[1]["columns"]]
    return found


async def _hidden_names(conn: AsyncConnection, project_id: str, inputs: Json, effective: DataPolicy) -> frozenset[str]:
    """§32.15 B.3: under `redacted`, the column names of `inputs`' profiles that the gate fields show as their alias (the plan
    api's alias set); empty, with nothing read, under any other policy."""
    if effective != "redacted":
        return frozenset()
    listed = await _profiled_columns(conn, project_id, inputs, effective) or []
    return frozenset(column for _, column, _, alias in listed if alias)


def _file_inputs(files: Iterable[RunFile]) -> list[dict[str, str]]:
    """The run inputs intake binds `files` to (`name`, `kind`, `sha256`; agents/intake.py `_t1_select`), sorted by name as
    a plan's inputs are."""
    files = list(files)
    names = input_names([f.file_name for f in files])
    return sorted(({"name": name, "kind": kind_for(f.media_type), "sha256": f.ref.rsplit("/", 1)[-1]}
                   for name, f in zip(names, files, strict=True)), key=lambda i: i["name"])


async def _question_inputs(conn: AsyncConnection, run_id: str) -> Json:
    """§32.3's inputs of a run's question: the current plan revision's; while it binds none (intake and planning run on the
    bootstrap revision), the inputs of `core.runs.request`'s files (§32.15 B.6)."""
    row = await (await conn.execute(_RUN_INPUTS, (run_id,))).fetchone()
    if row is not None and row[0]:
        return row[0]
    found = await (await conn.execute(_RUN_FILES, (run_id,))).fetchone()
    return _file_inputs(RunFile.model_validate(f) for f in (found[0] if found is not None and found[0] else ()))


async def _run_columns(conn: AsyncConnection, run_id: str, project_id: str,
                       effective: DataPolicy) -> tuple[tuple[ColumnChoice, ...], _ColumnsState, frozenset[str]]:
    """§32.3's `columns` and `columns_state` of a run's question, with the names it shows as their alias (§32.4)."""
    if effective == "local_only":
        return (), "withheld:local_only", frozenset()
    found = await _profiled_columns(conn, project_id, await _question_inputs(conn, run_id), effective)
    if found is None:
        return (), "not_profiled", frozenset()
    return tuple(ColumnChoice(input=name, value=column_alias(column) if alias else column,
                              label=HIDDEN_COLUMN if alias else column, dtype=dtype)
                 for name, column, dtype, alias in found), "listed", frozenset(c for _, c, _, alias in found if alias)


def _shown_answer(answer: Json, ask: ParamAsk | StepFailedAsk | None, hidden: frozenset[str]) -> Json:
    """A stored answer as §32.4 shows it: a column answer's names in `hidden` (aliased under `redacted`) as their alias, the
    way the field lists them; any other answer as stored."""
    if not hidden or not _takes_columns(ask) or not isinstance(answer, dict):
        return answer

    def shown(value: Json) -> Json:
        return column_alias(value) if isinstance(value, str) and value in hidden else value
    value = answer.get("value")
    return answer | {"value": [shown(v) for v in value] if isinstance(value, list) else shown(value)}


def _field(ask: ParamAsk | StepFailedAsk | None, options: list[dict[str, str]], default: str | None,
           columns: tuple[tuple[ColumnChoice, ...], _ColumnsState, frozenset[str]] | None) -> FieldView | None:
    """§32.3's `FieldView` of a stored row; `columns` is the run's (read when a type of the batch takes them)."""
    if ask is None:
        return None
    labels = {o["id"]: o["label"] for o in options}
    common = {"values": tuple(ValueChoice(value=o["id"], label=o["label"]) for o in options), "default": default,
              "default_label": None if default is None else labels[default] if default in labels
              else option_label(QuestionItem("", "", ask=ask), default)}                  # §32.16 C.9: not_sure's sentence
    if isinstance(ask, StepFailedAsk):
        technical = ask.failure + (" short of " + " and ".join(ask.short_of) if ask.short_of else "")
        return FieldView(kind="step_failed", label=ask.step_title, plain=failure_sentence(ask.failure, ask.short_of),
                         technical=technical, note=None, param=None, type="choice", min=None, max=None, columns=(),
                         columns_state=None, **common)
    listed, state = columns[:2] if ask.type in COLUMN_TYPES and columns is not None else ((), None)
    return FieldView(kind="param", label=ask.label or ask.param, plain=None if ask.explain is None else ask.explain.plain,
                     technical=None if ask.explain is None else ask.explain.technical,
                     note="no_plain_explanation" if ask.explain is None else None, param=f"{ask.cookbook}.{ask.param}",
                     type=ask.type, min=ask.min, max=ask.max, columns=listed, columns_state=state, **common)


def _takes_columns(ask: ParamAsk | StepFailedAsk | None) -> bool:
    return isinstance(ask, ParamAsk) and ask.type in COLUMN_TYPES


@routes.get("/api/gates/{id}")
async def gate(request: web.Request) -> web.Response:
    given = request.match_info["id"]
    if _GATE.fullmatch(given) is None and _BATCH.fullmatch(given) is None:
        raise _not_found("gate")                                         # before any query (section 3.1)
    _query(request, _NoQuery)
    deps = request.app[DEPS]
    async with deps.pool.connection() as conn:
        if given.startswith("gate_"):
            row = await (await conn.execute(_GATE_ROW, (given,))).fetchone()
            if row is None:
                raise _not_found("gate")
            effective = await _effective(conn, row[12], row[1], "gate")
            if row[2] != "plan":
                return _json(_gate_view(row, deps, effective))
            if effective == "local_only":                                   # §32.16 C.9: the params withheld, unread
                return _json(_plan_gate_view(row, deps, effective, frozenset(), None))
            found = await (await conn.execute(_GATE_INPUTS, (given,))).fetchone()   # the gate revision's inputs and params
            if found is None:                                               # no revision row: no names, no params to show
                return _json(_plan_gate_view(row, deps, effective, frozenset(), None))
            names = await _hidden_names(conn, row[12], found[0], effective)  # §32.15 B.3: empty unless redacted
            return _json(_plan_gate_view(row, deps, effective, names, found[2]))
        rows = await (await conn.execute(_BATCH_ITEMS, (given,))).fetchall()
        if not rows:
            raise _not_found("gate")
        effective = await _effective(conn, rows[0][11], rows[0][1], "gate")   # a question is shown as its card shows it (§4)
        asks = [None if row[12] is None else _ASK.validate_python(row[12]) for row in rows]
        columns = await _run_columns(conn, rows[0][1], rows[0][11], effective) if any(map(_takes_columns, asks)) else None
    items = tuple(
        QuestionView(question_id=question_id, text=text, options=tuple(QuestionOption(**option) for option in options),
                     name=item_name(QuestionItem(question_id, text)) or str(position),       # AnswerCommand.values' key
                     default_option=default_option, consequence=consequence, status=status, hidden=hidden,
                     answer=_shown_answer(answer, ask, frozenset() if columns is None else columns[2]),
                     field=_field(ask, options, default_option, columns))
        for position, ((question_id, _run, _step, text, options, default_option, consequence, status, hidden, answer, _due, _p,
                        _ask), ask) in enumerate(zip(rows, asks, strict=True), start=1))
    open_deadlines = [row[10] for row in rows if row[7] == "open" and not row[8] and row[10] is not None]
    return _json(QuestionBatchView(
        batch_id=given, run_id=rows[0][1], step_id=rows[0][2], items=items, deadline_at=min(open_deadlines, default=None),
        open=any(item.status == "open" and not item.hidden for item in items)))


# --- GET /api/runs/{run}/plan ------------------------------------------------------------------------------------------------


@routes.get("/api/runs/{run}/plan")
async def plan_view(request: web.Request) -> web.Response:
    run_id = _path_id(request, "run", _RUN, "run")
    query = _query(request, _PlanQuery)
    deps = request.app[DEPS]
    async with deps.pool.connection() as conn:
        row, effective = await _run(conn, run_id)
        revision = query.revision if query.revision is not None else row[13]        # default: the current revision
        found = None if revision is None else await (await conn.execute(_PLAN, (run_id, revision))).fetchone()
        if found is None:
            raise _not_found("plan")
        revision, parent_revision, digest, ir, reason, status, created_at, approved_by, locked_at = found
        steps = await _step_rows(conn, PlanRevision.model_validate(ir), row[3], effective)
        gate_row = await (await conn.execute(_PLAN_GATE, (run_id, revision))).fetchone()
        hidden = await _hidden_names(conn, row[3], ir.get("inputs"), effective)      # §32.15 B.3: in `ir` and `gate` alike
    local = effective == "local_only"
    return _json(PlanView(
        revision=revision, parent_revision=parent_revision, digest=None if local else digest, status=status, reason=reason,
        created_at=created_at, approved_by=approved_by, locked_at=locked_at, steps=steps,
        gate=None if gate_row is None else _plan_gate_view(gate_row, deps, effective, hidden, ir.get("params")),
        ir=policy.plan_ir_view(ir, effective, hidden=hidden),
        withheld=("digest", "ir", "steps[*].outputs[*].sha256") if local else ()))


# --- GET /api/runs/{run}/steps/{step} ----------------------------------------------------------------------------------------

_ATTEMPTS = """
SELECT revision, attempt, status, started_at, finished_at, degradation, error ->> 'failure'
  FROM core.step_attempts WHERE run_id = %s AND step_id = %s ORDER BY revision, attempt"""
# the latest attempt's journal: each call with its llm_usd commit (the latest issue's) and, for a cell, its execution row
_CALLS = """
SELECT j.call_seq, j.kind, j.name, j.side_effect, j.status, j.started_at, j.finished_at, j.request_sha256, j.response_sha256,
       l.qty, l.model, l.usage, x.status, x.duration_ms
  FROM core.journal j
  LEFT JOIN LATERAL (SELECT c.qty, c.model, c.usage FROM core.ledger c
                      WHERE c.call_key = j.call_key AND c.kind = 'llm_usd' AND c.phase = 'commit'
                      ORDER BY c.issue DESC LIMIT 1) l ON true
  LEFT JOIN core.sandbox_executions x ON x.call_key = j.call_key
 WHERE j.run_id = %s AND j.step_id = %s AND j.revision = %s AND j.attempt = %s ORDER BY j.call_seq"""
_STEP_CHECKS = """
SELECT DISTINCT ON (e.data ->> 'check_id') e.data ->> 'check_id', e.kind, coalesce(e.data ->> 'detail', '')
  FROM core.events e
 WHERE e.run_id = %s AND e.step_id = %s AND e.attempt = %s AND e.data ->> 'revision' = %s
   AND e.kind IN ('check.pass', 'check.warn', 'check.fail') AND e.data ->> 'check_id' IS NOT NULL
 ORDER BY e.data ->> 'check_id', e.seq DESC"""
_EVENT_COLUMNS = ", ".join(EventRow.model_fields)                        # the row model's own fields, as events/listen.py reads
_STEP_EVENTS = (f"SELECT * FROM (SELECT {_EVENT_COLUMNS} FROM core.events WHERE run_id = %s AND step_id = %s "
                f"ORDER BY seq DESC LIMIT {STEP_EVENTS_MAX}) e ORDER BY seq")
_CHECKS_REPORT = "SELECT sha256 FROM core.artifacts WHERE alias = %s"


def _read_json(path: Path, sha256: str) -> object:
    """The CAS blob at `path` as JSON; None when it is unreadable, larger than `BODY_READ_MAX`, not the bytes its name says
    or not JSON. Runs in a worker thread (section 1.4: no blocking work on the event loop)."""
    try:
        with path.open("rb") as source:
            data = source.read(BODY_READ_MAX + 1)
        if len(data) > BODY_READ_MAX or hashlib.sha256(data).hexdigest() != sha256:
            return None
        return json.loads(data)
    except (OSError, ValueError, RecursionError):
        return None


def _cell_text(outputs: object) -> str:
    """A cell's text outputs (nbformat v4): stream text, `text/plain` results and an error's name and value, one per line,
    cut to `CELL_OUTPUT_MAX` characters."""
    parts: list[str] = []
    for output in outputs if isinstance(outputs, list) else ():
        if not isinstance(output, dict):
            continue
        kind, text = output.get("output_type"), None
        if kind == "stream":
            text = output.get("text")
        elif kind in ("execute_result", "display_data"):
            data = output.get("data")
            text = data.get("text/plain") if isinstance(data, dict) else None
        elif kind == "error":
            text = f"{output.get('ename', '')}: {output.get('evalue', '')}"
        if isinstance(text, list):
            text = "".join(str(piece) for piece in text)
        if isinstance(text, str):
            parts.append(text.removesuffix("\n"))
    return "\n".join(parts)[:CELL_OUTPUT_MAX]


async def _cell(cas: LocalCas | None, call: tuple, effective: DataPolicy) -> CellRow:
    """One journaled `sandbox.exec` as section 4 shows it. A body the policy withholds is not read; one that cannot be
    read gives a null field and a warning that names the call's number only."""
    call_seq, status, request_sha, response_sha, cell_status, ms = call[0], call[4], call[7], call[8], call[12], call[13]
    code = output = None
    if cas is not None and effective != "local_only":
        body = await asyncio.to_thread(_read_json, cas.path(request_sha), request_sha)
        args = body.get("args") if isinstance(body, dict) else None
        code = args.get("code") if isinstance(args, dict) and isinstance(args.get("code"), str) else None
        if code is None:
            log.warning("a cell's journaled request holds no readable code: call_seq=%d", call_seq)
    if cas is not None and effective == "cloud_ok" and response_sha is not None:
        body = await asyncio.to_thread(_read_json, cas.path(response_sha), response_sha)
        data = body.get("data") if isinstance(body, dict) else None
        response = data.get("response") if isinstance(data, dict) else None
        if isinstance(response, dict):
            output = _cell_text(response.get("outputs"))
        else:
            log.warning("a cell's journaled response is unreadable: call_seq=%d", call_seq)
    code, output = policy.cell_view(code, output, effective)
    return CellRow(call_seq=call_seq, code=code, output=output, status=cell_status or status, ms=ms)


async def _outcome_messages(conn: AsyncConnection, cas: LocalCas, alias: str, attempt: int) -> dict[str, str]:
    """`CheckOutcome.message` by check id, from the attempt's `ChecksReport` (`art://<p>/<run>/<step>/checks`, M5a section
    7.4): the only check text `redacted` shows. {} when the attempt has none, or none that reads back."""
    found = await (await conn.execute(_CHECKS_REPORT, (alias,))).fetchone()
    if found is None:
        return {}
    try:
        report = ChecksReport.model_validate(await asyncio.to_thread(_read_json, cas.path(found[0]), found[0]))
    except ValidationError:
        log.warning("a step's ChecksReport does not read back: attempt=%d", attempt)
        return {}
    return {outcome.check_id: outcome.message for outcome in report.outcomes} if report.attempt == attempt else {}


@routes.get("/api/runs/{run}/steps/{step}")
async def step_detail(request: web.Request) -> web.Response:
    run_id = _path_id(request, "run", _RUN, "run")
    step_id = _path_id(request, "step", _STEP, "step")
    _query(request, _NoQuery)
    async with request.app[DEPS].pool.connection() as conn:
        row, effective = await _run(conn, run_id)
        project_id, revision = row[3], row[13]
        plan = None if revision is None else await (await conn.execute(_PLAN, (run_id, revision))).fetchone()
        steps = () if plan is None else await _step_rows(conn, PlanRevision.model_validate(plan[3]), project_id, effective)
        step = next((s for s in steps if s.step_id == step_id), None)
        if step is None:
            raise _not_found("step")                                     # not a step of the current revision
        attempts = await (await conn.execute(_ATTEMPTS, (run_id, step_id))).fetchall()
        calls: list[tuple] = []
        checks: list[tuple] = []
        messages: dict[str, str] = {}
        cells: list[CellRow] = []
        if attempts:
            latest_revision, latest = attempts[-1][0], attempts[-1][1]
            calls = await (await conn.execute(_CALLS, (run_id, step_id, latest_revision, latest))).fetchall()
            checks = await (await conn.execute(_STEP_CHECKS, (run_id, step_id, latest, str(latest_revision)))).fetchall()
            executed = [call for call in calls if call[2] == "sandbox.exec"]
            if executed or (checks and effective == "redacted"):
                # the api's read-only mount (section 8.1); local_only reads nothing from it
                cas = None if effective == "local_only" else LocalCas(paths().cas)
                cells = [await _cell(cas, call, effective) for call in executed]
                if cas is not None and checks and effective == "redacted":
                    messages = await _outcome_messages(conn, cas, f"art://{project_id}/{run_id}/{step_id}/checks", latest)
        async with conn.cursor(row_factory=dict_row) as cur:
            events = await (await cur.execute(_STEP_EVENTS, (run_id, step_id))).fetchall()
    check_rows = tuple(CheckRow(id=check_id, status=kind.removeprefix("check."),
                                detail=policy.check_detail(detail, messages.get(check_id), effective))
                       for check_id, kind, detail in checks)
    withheld: tuple[str, ...] = ()                                       # ruling 21's spelling
    if effective == "local_only":
        withheld = ("step.outputs[*].sha256", "checks[*].detail", "cells[*].code", "cells[*].output")
    elif effective == "redacted":                                        # a name says a blank field: no ChecksReport text
        blank = bool(check_rows) and all(check.detail is None for check in check_rows)
        withheld = (("checks[*].detail",) if blank else ()) + ("cells[*].output",)
    return _json(StepDetail(
        step=step,
        attempts=tuple(AttemptRow(attempt=attempt, status=status, started_at=started_at, finished_at=finished_at,
                                  degradation=degradation, error_code=failure)
                       for _revision, attempt, status, started_at, finished_at, degradation, failure in attempts),
        calls=tuple(CallRow(call_seq=call_seq, kind=kind, name=name, side_effect=side_effect, status=status,
                            started_at=started_at, finished_at=finished_at, usd=None if qty is None else float(qty),
                            model=model,
                            tokens=None if usage is None else {k: v for k, v in usage.items() if type(v) is int})
                    for call_seq, kind, name, side_effect, status, started_at, finished_at, _req, _resp, qty, model, usage,
                    _cell_status, _ms in calls),
        checks=check_rows, cells=tuple(cells),
        events=tuple(policy.event_view(EventRow.model_validate(event), effective) for event in events), withheld=withheld))


# --- GET /api/commands/{id} (C6-2) -------------------------------------------------------------------------------------------

_COMMAND_ROW = """
SELECT id, kind, status, run_id, payload ->> 'project_id', result, created_at, done_at
  FROM core.commands WHERE id = %s AND actor = %s"""
_RUN_PROJECT = "SELECT project_id FROM core.runs WHERE id = %s"


@routes.get("/api/commands/{id}")
async def command(request: web.Request) -> web.Response:
    command_id = int(_path_id(request, "id", _COMMAND, "command"))
    _query(request, _NoQuery)
    actor = f"console:{request['owner'].user_id}"                        # only what this console wrote (section 3.2)
    async with request.app[DEPS].pool.connection() as conn:
        row = await (await conn.execute(_COMMAND_ROW, (command_id, actor))).fetchone()
        if row is None:
            raise _not_found("command")
        _id, kind, status, run_id, project_id, raw, created_at, done_at = row
        result = None if raw is None else CommandResult.model_validate(raw)
        if run_id is None or _RUN.fullmatch(run_id) is None:           # else the result's run (section 4)
            run_id = None if result is None else result.run_id
        try:                                                             # its run's policy, else its payload's project's
            if run_id is not None:
                found = await (await conn.execute(_RUN_PROJECT, (run_id,))).fetchone()
                if found is None:
                    raise policy.NotBound("no such run")
                effective = await policy.effective_policy(conn, project_id=found[0], run_id=run_id)
            elif isinstance(project_id, str):
                effective = await policy.effective_policy(conn, project_id=project_id)
            else:
                raise policy.NotBound("the command names no run and no project")
        except policy.NotBound:
            effective = "local_only"                                     # fail closed (section 4; ruling 14)
    withheld: tuple[str, ...] = ()
    if result is not None and result.code == "internal_error" and effective != "cloud_ok":
        result, withheld = result.model_copy(update={"message": ""}), ("result.message",)    # its code stays
    return _json(CommandView(id=command_id, kind=kind, status=status, run_id=run_id, result=result, created_at=created_at,
                             done_at=done_at, withheld=withheld))


# --- writes: one path for every command (sections 3.1, 3.4; M7-D9) ------------------------------------------------------------

_IDEMPOTENCY = re.compile(r"[A-Za-z0-9_-]{16,64}")
_CREATED_MS = "floor(extract(epoch FROM created_at) * 1000)::bigint"     # as the pump reads it (engine/commands.py `_NEXT`)
SQL_DEDUPE = f"SELECT id, kind, run_id, payload, {_CREATED_MS} FROM core.commands WHERE dedupe_key = %s"
SQL_INSERT = ("INSERT INTO core.commands (kind, run_id, payload, actor, dedupe_key) VALUES (%s, %s, %s, %s, %s) "
              f"ON CONFLICT (dedupe_key) DO NOTHING RETURNING id, {_CREATED_MS}")
# the pre-check tests `status != 'open'`, never a list of closed statuses (R9-5)
SQL_GATE_STATE = "SELECT run_id, payload_sha256, status != 'open', hidden_at IS NOT NULL FROM core.gates WHERE id = %s"
# a batch: is any item open, and is any open item shown
SQL_BATCH_STATE = ("SELECT run_id, bool_or(status = 'open'), bool_or(status = 'open' AND hidden_at IS NULL) "
                   "FROM core.questions WHERE batch_id = %s GROUP BY run_id")
STALE = "this page is out of date: reload"                               # section 3.2's three fixed messages
CLOSED = "already decided or closed: reload"
HIDDEN = "no longer needed: the plan changed"


def _dedupe_key(request: web.Request) -> str:
    """`api:<the Idempotency-Key header>`; 400 when the header is missing or not a key (section 3.1)."""
    value = request.headers.get("Idempotency-Key", "")
    if _IDEMPOTENCY.fullmatch(value) is None:
        raise ApiFailure("bad_request", "the Idempotency-Key header is missing or malformed")
    return "api:" + value


def _less_expect(payload: Any) -> Any:
    """A payload less its top-level `expect` (section 3.5): the stored value the api read, which a retry may find changed."""
    return {k: v for k, v in payload.items() if k != "expect"} if isinstance(payload, dict) else payload


def _accepted(command_id: int, kind: str, run_id: str | None, created_ms: int) -> web.Response:
    if kind == "start_run":                                              # the run the pump will create (ids.py; M7-D9)
        run_id = run_id_for_command(command_id, created_ms)
    return _json(Accepted(command_id=command_id, kind=kind, run_id=run_id), status=202)


async def _write(request: web.Request, conn: AsyncConnection, dedupe_key: str, kind: str, command: CommandPayload,
                 run_id: str | None, refusal: ApiFailure | None = None) -> web.Response:
    """Section 3.1's order. `refusal` is the route's pre-check, already judged: it is raised only for a new key, so a retry
    of an applied command replays it. `run_id` is the row's column (section 3.4)."""
    payload = command.model_dump(mode="json")

    async def replay() -> web.Response | None:
        row = await (await conn.execute(SQL_DEDUPE, (dedupe_key,))).fetchone()
        if row is None:
            return None
        command_id, stored_kind, stored_run, stored_payload, created_ms = row
        if stored_kind != kind or canonical_digest(_less_expect(stored_payload)) != canonical_digest(_less_expect(payload)):
            raise ApiFailure("conflict", "this Idempotency-Key was used for another request")
        return _accepted(command_id, kind, stored_run, created_ms)

    if (answer := await replay()) is not None:                           # (1)
        return answer
    if refusal is not None:                                              # (2)
        raise refusal
    actor = f"console:{request['owner'].user_id}"                        # payloads.ACTOR
    row = await (await conn.execute(SQL_INSERT, (kind, run_id, Jsonb(payload), actor, dedupe_key))).fetchone()   # (3)
    if row is not None:
        return _accepted(row[0], kind, run_id, row[1])
    if (answer := await replay()) is not None:                           # another request won the key: as (1)
        return answer
    raise ApiFailure("conflict", "this Idempotency-Key was used for another request")       # a row is never deleted


@routes.post("/api/runs")
async def start_run(request: web.Request) -> web.Response:
    _query(request, _NoQuery)
    dedupe_key = _dedupe_key(request)
    body = await _body(request, StartRunIn, whole="text")       # its model rule; params without cookbook: its field's
    catalogue = None
    if body.cookbook is not None:                               # §32.6: a pin is a stable T1 cookbook, at T1
        if body.tier not in (None, "T1"):
            raise _fields(["tier"])
        catalogue = await _mounted()
        _pin(catalogue, body.cookbook)
    # uploads: M7-6's lines (section 3.4; S3-1, R3-2): `files` from the owner's own upload ingests, as recorded
    if body.uploads:
        from ds_agents.api.uploads import run_files  # here: api.uploads imports this module
        async with request.app[DEPS].pool.connection() as conn:
            files, refusal, complete = await run_files(conn, request["owner"].user_id, body.project_id, body.uploads)
            if not complete and await (await conn.execute(SQL_DEDUPE, (dedupe_key,))).fetchone() is not None:
                raise ApiFailure("conflict", "this Idempotency-Key was used for another request")   # never a partial replay
            params = body.params
            if catalogue is not None and refusal is None:
                params = await _start_params(conn, body, catalogue, files)                       # §32.4
            command = StartRun(text=body.text, tier=body.tier, project_id=body.project_id, files=files,
                               cookbook=body.cookbook, params=params)
            return await _write(request, conn, dedupe_key, "start_run", command, None, refusal)
    # end of uploads
    command = StartRun(text=body.text, tier=body.tier, project_id=body.project_id, cookbook=body.cookbook,
                       params=body.params)                      # no file: no profile an alias could name
    async with request.app[DEPS].pool.connection() as conn:
        return await _write(request, conn, dedupe_key, "start_run", command, None)


async def _start_params(conn: AsyncConnection, body: StartRunIn, catalogue: Catalogue,
                        files: tuple[RunFile, ...]) -> dict[str, Json]:
    """§32.4 on `POST /api/runs`: under `redacted`, each alias in a column-type param of the pinned cookbook mapped back over
    the profiles of the named uploads, as the gate POST maps a batch's values. `redacted` is the project's, or (§32.11,
    2026-11-26) a file's under file.ref's judge, the strictest of the project and every run binding it, which is how
    `GET /api/uploads/{id}` aliased the columns the console shows."""
    specs = catalogue.cookbooks[body.cookbook].spec.params
    wanted = {name for name, value in body.params.items()
              if name in specs and specs[name].type in COLUMN_TYPES and _maybe_alias(value)}
    if not wanted:
        return body.params
    redacted = (judged := await _effective(conn, body.project_id, what="project")) == "redacted"
    for f in files if judged == "cloud_ok" else ():                      # a stricter project already decided
        try:
            redacted = redacted or await policy.effective_policy(
                conn, project_id=body.project_id, sha256=f.ref.rsplit("/", 1)[-1]) == "redacted"
        except policy.NotBound:                                          # nothing binds the hash: the project's policy decides
            continue
    if not redacted:
        return body.params
    mapped = await _unaliaser(conn, body.project_id, _file_inputs(files))
    return {name: mapped(f"params.{name}", value) if name in wanted else value for name, value in body.params.items()}


@routes.post("/api/runs/{run}/cancel")
async def cancel(request: web.Request) -> web.Response:
    run_id = _path_id(request, "run", _RUN, "run")
    _query(request, _NoQuery)
    dedupe_key = _dedupe_key(request)
    body = await _body(request, CancelIn)
    async with request.app[DEPS].pool.connection() as conn:
        return await _write(request, conn, dedupe_key, "cancel", Cancel(run_ref=run_id, mode=body.mode), run_id)


@routes.post("/api/runs/{run}/continue")
async def resume(request: web.Request) -> web.Response:
    run_id = _path_id(request, "run", _RUN, "run")
    _query(request, _NoQuery)
    dedupe_key = _dedupe_key(request)
    if await request.read():                                             # no body; an empty object is none
        await _body(request, _NoQuery)
    async with request.app[DEPS].pool.connection() as conn:
        return await _write(request, conn, dedupe_key, "continue", Continue(run_ref=run_id), run_id)


@routes.post("/api/runs/{run}/fork")
async def fork(request: web.Request) -> web.Response:
    _path_id(request, "run", _RUN, "run")
    _query(request, _NoQuery)
    _dedupe_key(request)
    await _body(request, ForkIn)
    raise ApiFailure("unavailable", "fork has no handler yet")           # the pump never takes an unregistered kind (M7-D9)


def _maybe_alias(value: Any) -> bool:
    """Whether a posted value may hold a column alias: a string, or a list element, that begins `col_` (§32.4)."""
    values = value if isinstance(value, list | tuple) else [value]                     # `Json` holds a list as a tuple
    return any(isinstance(v, str) and v.startswith("col_") for v in values)


async def _unaliaser(conn: AsyncConnection, project_id: str, inputs: Json):
    """§32.4's mapping over the flagged (F) and shown (A) names of `inputs`' profiles, under `redacted`: a function of the
    field path and the posted value."""
    found = await _profiled_columns(conn, project_id, inputs, "redacted") or []
    flagged = {column for _, column, _, alias in found if alias}
    shown = {column for _, column, _, alias in found if not alias}

    def one(path: str, value: Any) -> Any:
        if not isinstance(value, str) or not value.startswith("col_"):
            return value
        hits = {f for f in flagged if column_alias(f) == value}
        if len(hits) > 1 or (hits and value in shown):
            raise ApiFailure("bad_request", f"column_ref_ambiguous: {path}")
        return hits.pop() if hits else value

    def mapped(path: str, value: Any) -> Any:
        if isinstance(value, list | tuple):
            return [one(f"{path}.{i}", v) for i, v in enumerate(value)]
        return one(path, value)
    return mapped


async def _answer_values(conn: AsyncConnection, batch: str, run_id: str, values: dict[str, Json]) -> dict[str, Json]:
    """A batch answer's `values` with each column alias mapped back (§32.4); the reply names are the GET's."""
    rows = await (await conn.execute(_BATCH_ASKS, (batch,))).fetchall()
    types = {item_name(QuestionItem(qid, text)) or str(n): (ask or {}).get("type")
             for n, (qid, text, ask, _project) in enumerate(rows, start=1)}
    wanted = {name for name, value in values.items() if types.get(name) in COLUMN_TYPES and _maybe_alias(value)}
    if not wanted or await _effective(conn, rows[0][3], run_id, "gate") != "redacted":
        return values
    mapped = await _unaliaser(conn, rows[0][3], await _question_inputs(conn, run_id))       # the inputs the field lists
    return {name: mapped(f"values.{name}", value) if name in wanted else value for name, value in values.items()}


async def _edit_changes(conn: AsyncConnection, gate_id: str, run_id: str, changes: dict[str, Json]) -> dict[str, Json]:
    """A plan edit's `changes` with each column alias of `params.<cookbook>.<param>` mapped back (§32.4); a shape the
    engine refuses passes unchanged (its handler names the problem)."""
    params = changes.get("params")
    if not isinstance(params, dict) or not any(isinstance(v, dict) and any(map(_maybe_alias, v.values()))
                                               for v in params.values()):
        return changes
    found = await (await conn.execute(_GATE_INPUTS, (gate_id,))).fetchone()
    if found is None or await _effective(conn, found[1], run_id, "gate") != "redacted":
        return changes
    try:
        catalogue = await asyncio.to_thread(_load_catalogue, paths().cookbooks.parent)
    except ContentError:
        raise ApiFailure("unavailable", "the cookbook catalogue is not mounted") from None
    mapped = await _unaliaser(conn, found[1], found[0])

    def typed(cookbook: str, param: str) -> str | None:
        loaded = catalogue.cookbooks.get(cookbook)
        spec = None if loaded is None else loaded.spec.params.get(param)
        return None if spec is None else spec.type

    return {**changes, "params": {
        cookbook: {param: mapped(f"changes.params.{cookbook}.{param}", value)
                   if typed(cookbook, param) in COLUMN_TYPES and _maybe_alias(value) else value for param, value in given.items()}
        if isinstance(given, dict) else given for cookbook, given in params.items()}}


@routes.post("/api/gates/{id}")
async def decide(request: web.Request) -> web.Response:
    given = request.match_info["id"]
    if _GATE.fullmatch(given) is None and _BATCH.fullmatch(given) is None:
        raise _not_found("gate")                                         # before any query (section 3.1)
    _query(request, _NoQuery)
    dedupe_key = _dedupe_key(request)
    body = await _body(request, GateActionIn, whole="action")            # its own rules: rulings 7 and 8
    is_gate = given.startswith("gate_")
    if is_gate == (body.action == "answer"):                             # a gate is decided, a batch answered
        raise _fields(["action"])
    deps = request.app[DEPS]
    async with deps.pool.connection() as conn:
        if is_gate:
            row = await (await conn.execute(SQL_GATE_STATE, (given,))).fetchone()
            if row is None:
                raise _not_found("gate")
            run_id, row_digest, closed, hidden = row
            if not hmac.compare_digest(_tag(deps, row_digest), body.payload_sha256):
                raise ApiFailure("conflict", STALE)                      # before (1), under any key (M7-D10; C6-1)
            kind = "gate_decision"                                       # the row's own digest, as the chat inserts it
            changes = body.changes if body.action != "edit" or body.changes is None else await _edit_changes(
                conn, given, run_id, body.changes)                           # §32.4, after the tag check
            command: CommandPayload = GateDecisionCommand(gate_id=given, action=body.action, payload_sha256=row_digest,
                                                          changes=changes, feedback=body.feedback, option=body.option)
        else:
            row = await (await conn.execute(SQL_BATCH_STATE, (given,))).fetchone()
            if row is None:
                raise _not_found("gate")
            run_id, any_open, open_shown = row
            closed, hidden = not any_open, not open_shown
            kind = "answer"
            values = body.values
            if values is not None and any(map(_maybe_alias, values.values())):
                values = await _answer_values(conn, given, run_id, values)   # §32.4
            command = AnswerCommand(batch_id=given, question_id=body.question_id, option=body.option, values=values,
                                    use_defaults=body.use_defaults)
        refusal = ApiFailure("conflict", CLOSED if closed else HIDDEN) if closed or hidden else None
        return await _write(request, conn, dedupe_key, kind, command, run_id, refusal)
