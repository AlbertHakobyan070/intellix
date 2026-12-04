"""Data through the tunnel: what the api may show of a project's content (docs/contracts/M7.md section 4; M7-D14; W0g).

Contract:
- The one module every M7 package calls for section 4's rule; none re-implements it (section 1.4). Its surface is section
  4's code block: `strictest`, `effective_policy` (with `NotBound`), `event_view`, `gate_payload_view`, `plan_ir_view`,
  `check_detail`, `cell_view`, `download_allowed`, `blob_flags` and `BlobFlags`.
- **The effective policy** of an object is the strictest (`local_only` > `redacted` > `cloud_ok`) of its project's, read
  when asked, and its run's own copy; of an identity, the strictest of the project's and of every run of that project
  that binds the hash. Nothing is cached: a tightened project withholds its older runs at once.
- **A view** is a new value; its argument is never changed (a gate's stored payload and its sha stay, the decision binds
  through M7-D10's tag). What section 4's table answers "no" to is null (or `{}`, `""`) and its path is named in the
  returned `withheld`. A name says what the policy withholds, not that something was there: `local_only` names
  `summary` and `data` of an event that holds neither.
- **Fail closed.** An unknown policy is a `ValueError` in every view and admits no download. A value of an unexpected
  shape in a withheld place is blanked, never passed on. In `blob_flags` a candidate profile that is unreadable, larger
  than 8 MiB or invalid flags the blob and is not its profile.
- The profile model, the profiled kinds and the PII reading are `policy/data_policy.py`'s (`validate_profile`,
  `PROFILED_KINDS`, `flagged_columns`), as the model-side filter reads them. A filtered profile is that module's
  `DataPolicyFilter().filter_text(raw, data_policy="redacted", source="profiler.profile")`, called by M7-6.
- `blob_flags` reads the CAS at `config.paths().cas` (the container view, as the api runs; the host view raises
  `PathUnavailable`), each candidate in a worker thread. The views are pure: no I/O, no clock, no randomness.
- No message and no log line of this module holds a hash (section 4's hashes bullet; C6-1).
- **Plan params under `redacted`** (section 32.15 B.3, UX-9): `plan_ir_view(ir, policy, hidden=)` shows every whole-word
  occurrence of a name of `hidden` (the flagged columns of the plan's inputs, as the gate fields alias them) in any string of
  the IR as `data_policy.column_alias(name)`, wherever it stands (params, step args, the pre-registration, a claim the
  compiler wrote a param into); keys are unchanged and the stored IR keeps the real name (section 32.4). A whole word: no
  letter, digit or `_` on either side; the longest name wins; an empty name matches nothing. `gate_payload_view(..., hidden=)`
  does the same to a plan gate's `body.preregistration` and `body.diff` under `redacted` (one plan answer never aliases a
  name in `ir` and shows it in `gate`); nothing is named in `withheld` for an alias. `agents.critic._aliased` is the same
  rule for the `plan.review` prompt (a parity test pins the two)."""
from __future__ import annotations

import asyncio
import copy
import functools
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from ds_agents.api.models import DataPolicy, EventView
from ds_agents.artifacts.cas import LocalCas
from ds_agents.config import paths
from ds_agents.plan.ir import Json
from ds_agents.policy.data_policy import PROFILED_KINDS, column_alias, flagged_columns, validate_profile

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.events.listen import EventRow

__all__ = ["BlobFlags", "NotBound", "blob_flags", "cell_view", "check_detail", "download_allowed", "effective_policy",
           "event_view", "gate_payload_view", "plan_ir_view", "strictest"]

_ORDER: tuple[DataPolicy, ...] = ("cloud_ok", "redacted", "local_only")
_REDACTED, _LOCAL_ONLY = 1, 2
PROFILE_READ_MAX = 8 * 1024 * 1024                  # section 7.3: a profile is read from the CAS at most 8 MiB (S2-9)
FLAG_NOTICE = "withheld: data_policy local_only"    # what replaces a DeviationBody side whose *_withheld flag is true


class NotBound(LookupError):
    """Nothing binds what was asked for: the project or the run does not exist (or the run is another project's), or no
    `core.artifacts` row of the project binds the sha256. The route answers 404."""


def _rank(policy: str) -> int:
    try:
        return _ORDER.index(policy)                 # type: ignore[arg-type]
    except ValueError:
        raise ValueError(f"unknown data_policy {policy!r}") from None


def strictest(*policies: DataPolicy) -> DataPolicy:
    """The strictest of `policies` (`local_only` > `redacted` > `cloud_ok`); `ValueError` for none or an unknown one."""
    if not policies:
        raise ValueError("strictest needs at least one policy")
    return _ORDER[max(map(_rank, policies))]


# --- the effective policy ----------------------------------------------------------------------------------------------------

_PROJECT = "SELECT data_policy FROM core.projects WHERE id = %s"
_RUN = "SELECT data_policy FROM core.runs WHERE id = %s AND project_id = %s"
_BINDERS = ("SELECT DISTINCT r.data_policy FROM core.artifacts a JOIN core.runs r ON r.id = a.run_id "
            "WHERE a.project_id = %s AND a.sha256 = %s")           # index artifacts_identity (0001_core_tables.sql:274)


async def effective_policy(conn: AsyncConnection, *, project_id: str, run_id: str | None = None,
                           sha256: str | None = None) -> DataPolicy:
    """The strictest of the project's policy, read now, of `run_id`'s copy and, for an identity, of every run of the project
    that binds `sha256`. `NotBound` when `sha256` is given and no `core.artifacts` row binds `(project_id, sha256)`, and
    for an unknown project or a run that is not the project's (never the other project's policy alone)."""
    async with conn.cursor(row_factory=tuple_row) as cur:
        found = await (await cur.execute(_PROJECT, (project_id,))).fetchall()
        if not found:
            raise NotBound(f"no project {project_id}")
        if run_id is not None:
            of_run = await (await cur.execute(_RUN, (run_id, project_id))).fetchall()
            if not of_run:
                raise NotBound(f"no run {run_id} of project {project_id}")
            found += of_run
        if sha256 is not None:
            binders = await (await cur.execute(_BINDERS, (project_id, sha256))).fetchall()
            if not binders:
                raise NotBound(f"no artifact of project {project_id} binds that sha256")    # names no hash (C6-1)
            found += binders
    return strictest(*(row[0] for row in found))


# --- events ------------------------------------------------------------------------------------------------------------------

_ERROR_KINDS = frozenset({"step.failed", "step.cancelled"})         # StepEnded.error.message (events/models.py)
_CANCEL_KINDS = frozenset({"gate.cancelled", "question.cancelled"})  # the failure text gates.cancel_all copies on (S2-3)


def _redacted_data(kind: str, data: dict[str, Any]) -> tuple[str, ...]:
    """Blanks check and error text in `data` (a copy) and returns the paths the kind withholds under `redacted`."""
    if kind.startswith("check."):
        if "detail" in data:
            data["detail"] = ""
        return ("data.detail",)
    if kind in _ERROR_KINDS:
        error = data.get("error")
        if isinstance(error, dict):
            error["message"] = ""                                  # the failure code stays
        elif error is not None:
            data["error"] = None
        return ("data.error.message",)
    if kind == "run.failed":
        reason = data.get("reason")
        if "reason" in data:                                       # f"{reason}: {message}": only the code stays
            data["reason"] = reason.split(": ", 1)[0] if isinstance(reason, str) else ""
        return ("data.reason",)
    if kind in _CANCEL_KINDS:
        if "reason" in data:
            data["reason"] = ""
        return ("data.reason",)
    return ()


def event_view(row: EventRow, policy: DataPolicy) -> EventView:
    """One `core.events` row as section 4 shows it: whole under `cloud_ok`; under `redacted` less check and error text (the
    `detail` of `check.*`, the `error.message` of `step.failed` and `step.cancelled`, `run.failed`'s `reason` cut to its
    code, the `reason` of `gate.cancelled` and `question.cancelled`); under `local_only` with no `summary` and no `data`.
    `withheld` names the paths the policy withholds for the row's kind (FC-4)."""
    rank = _rank(policy)
    summary, data, withheld = row.summary, copy.deepcopy(row.data), ()
    if rank == _LOCAL_ONLY:
        summary, data, withheld = "", {}, ("summary", "data")
    elif rank == _REDACTED:
        withheld = _redacted_data(row.kind, data)
    return EventView(id=row.id, seq=row.seq, ts=row.ts, kind=row.kind, step_id=row.step_id, attempt=row.attempt,
                     call_seq=row.call_seq, actor=row.actor, level=row.level, summary=summary, data=data, cost=row.cost,
                     withheld=withheld)


# --- gate payloads -----------------------------------------------------------------------------------------------------------


def gate_payload_view(payload: dict[str, Json], policy: DataPolicy, *, run_policy: DataPolicy,
                      hidden: frozenset[str] = frozenset()) -> tuple[dict[str, Json], tuple[str, ...]]:
    """`core.gates.payload` as its card shows it, and the withheld paths inside it (Q-7). `policy` is the effective one,
    `run_policy` the run's own copy, under which M5 filled the payload.

    - A `DeviationBody` side whose `*_withheld` flag is true is `FLAG_NOTICE`, under every policy (the card's reading,
      gateway/gate_cards.py `_body_lines`).
    - Under `local_only` a plan body's `preregistration` is null (section 16.32) and each `body.outputs[*].sha256` of a
      review payload is null, named once (C6-1); names, aliases and `body.diff` stay.
    - When `policy` is stricter than `run_policy` (a tightened project; C7-2) a deviation payload's `prompt`,
      `body.reason`, `body.locked` and `body.proposed` and a review payload's `body.findings` are null: M5 filled them
      as the weaker copy allowed.
    - Under `redacted` a plan body's `preregistration` and `diff` show each name of `hidden` as its column alias (section
      32.15 B.3; the module docstring)."""
    rank, tightened = _rank(policy), _rank(policy) > _rank(run_policy)
    shown = copy.deepcopy(payload)
    withheld: list[str] = []

    def blank(holder: dict[str, Any], key: str, path: str, value: Json = None) -> None:
        holder[key] = value
        if path not in withheld:
            withheld.append(path)

    kind, body = shown.get("kind"), shown.get("body")
    if not isinstance(body, dict):                  # never written by GatePayload: nothing of it is passed on
        body = {}
        if shown.get("body") is not None:
            blank(shown, "body", "body", body)
    if kind == "deviation":
        if tightened:
            blank(shown, "prompt", "prompt")
            for side in ("reason", "locked", "proposed"):
                blank(body, side, f"body.{side}")
        else:
            for side in ("locked", "proposed"):
                if body.get(f"{side}_withheld"):
                    blank(body, side, f"body.{side}", FLAG_NOTICE)
    elif kind == "review":
        if rank == _LOCAL_ONLY:
            outputs = body.get("outputs")
            hidden = [{**o, "sha256": None} for o in outputs if isinstance(o, dict)] if isinstance(outputs, list) else []
            blank(body, "outputs", "body.outputs[*].sha256", hidden)
        if tightened:
            blank(body, "findings", "body.findings")
    elif kind == "plan" and rank == _LOCAL_ONLY:
        blank(body, "preregistration", "body.preregistration")
    elif kind == "plan" and rank == _REDACTED and hidden:
        for key in ("preregistration", "diff"):
            if key in body:
                body[key] = _aliased(body[key], hidden)
    return shown, tuple(withheld)


# --- the plan IR, check text, cells ------------------------------------------------------------------------------------------


@functools.lru_cache(maxsize=64)
def _names(hidden: frozenset[str]) -> re.Pattern[str] | None:
    """One pattern for every non-empty name of `hidden` as a whole word, the longest first."""
    names = sorted((n for n in hidden if n), key=lambda n: (-len(n), n))
    return re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, names)) + r")(?!\w)") if names else None


def _aliased(value: Any, hidden: frozenset[str]) -> Any:
    """A new `value` with every whole-word name of `hidden` in its strings as its column alias, at any depth (keys
    unchanged). The same rule as `agents.critic._aliased` (module docstring)."""
    if isinstance(value, str):
        pattern = _names(hidden)
        return value if pattern is None else pattern.sub(lambda m: column_alias(m.group(0)), value)
    if isinstance(value, list):
        return [_aliased(v, hidden) for v in value]
    if isinstance(value, dict):
        return {k: _aliased(v, hidden) for k, v in value.items()}
    return value


def plan_ir_view(ir: dict[str, Json], policy: DataPolicy, *, hidden: frozenset[str] = frozenset()) -> dict[str, Json] | None:
    """`PlanView.ir`: the PlanRevision JSON, None under `local_only` (section 4's plan IR row); under `redacted` each value in
    `hidden` as its column alias (section 32.15 B.3)."""
    rank = _rank(policy)
    if rank == _LOCAL_ONLY:
        return None
    return _aliased(ir, hidden) if rank == _REDACTED and hidden else ir


def check_detail(event_detail: str, outcome_message: str | None, policy: DataPolicy) -> str | None:
    """`CheckRow.detail`: the event's `detail` under `cloud_ok`; under `redacted` the attempt's `CheckOutcome.message` only
    (None when no `ChecksReport` gave one); None under `local_only`. Never a `CheckResult`'s text from the CAS."""
    rank = _rank(policy)
    return event_detail if rank == 0 else outcome_message if rank == _REDACTED else None


def cell_view(code: str | None, output: str | None, policy: DataPolicy) -> tuple[str | None, str | None]:
    """`CellRow`'s `(code, output)`: both under `cloud_ok`, the code only under `redacted`, neither under `local_only`."""
    rank = _rank(policy)
    return (code, output) if rank == 0 else (code, None) if rank == _REDACTED else (None, None)


# --- downloads ---------------------------------------------------------------------------------------------------------------

_NEVER_SERVED = frozenset({"table_preview.json", "profile.json"})  # S3-3, C3-2: the preview route's, never the artifact routes'
_REDACTED_DOWNLOADS = frozenset({"report.md", "report.html", "report.pdf", "figure.png", "result.json", "spec.json",
                                 "ddl.sql", "evidence.json"})      # an allow-list: a later kind is never served by default
_MODEL_KINDS = frozenset({"model.sklearn", "model.sklearn_pipeline"})   # no profile, may hold training rows: unprofiled


def download_allowed(kind: str, policy: DataPolicy, *, profiled: bool, flagged: bool, run_input: bool) -> bool:
    """Section 4's "Downloads by kind" (S3-3) for an artifact of `kind` whose blob has `blob_flags`' three facts.

    Refused under every policy, whatever the kind: a `table_preview.json`, a `profile.json`, a flagged blob and a run
    input (C3-1, C3-2, O-1). `local_only` and an unknown policy serve nothing. `redacted` serves only its allow-list.
    `cloud_ok` serves every other kind except an unprofiled table and the model kinds. So `redacted` admits nothing that
    `cloud_ok` refuses."""
    if flagged or run_input or kind in _NEVER_SERVED:
        return False
    if policy == "redacted":
        return kind in _REDACTED_DOWNLOADS
    if policy == "cloud_ok":
        return profiled if kind in PROFILED_KINDS else kind not in _MODEL_KINDS
    return False


@dataclass(frozen=True)
class BlobFlags:                       # download_allowed's three facts about one blob
    profiled: bool
    flagged: bool
    run_input: bool


_RUN_INPUT = ("SELECT EXISTS (SELECT 1 FROM core.artifacts WHERE project_id = %s AND sha256 = %s AND kind = 'file.blob' "
              "AND split_part(alias, '/', 5) = '_run')")           # one read on artifacts_identity (C3-1)
# Section 7.3's candidates: the profile.json artifacts whose lineage inputs name the blob, in every project. The lineage a
# sandbox call writes holds [name, sha256] pairs (tools/sandbox_tools.py); a flat list of hashes is read too.
# ponytail: a scan of the profile.json rows (no index on lineage); a GIN index in a later migration if core.artifacts grows.
_CANDIDATES = ("SELECT sha256, bool_or(project_id = %(project)s) FROM core.artifacts WHERE kind = 'profile.json' "
               "AND (lineage -> 'inputs' @> %(flat)s OR lineage -> 'inputs' @> %(pairs)s) GROUP BY sha256 ORDER BY sha256")


def _read_profile(path: Path, sha256: str) -> dict[str, Any] | None:
    """The CAS blob at `path` as a validated DataProfile; None when it is unreadable, larger than `PROFILE_READ_MAX`, not
    the bytes its name says, or not a DataProfile. Runs in a worker thread."""
    try:
        with path.open("rb") as source:
            data = source.read(PROFILE_READ_MAX + 1)
        if len(data) > PROFILE_READ_MAX or hashlib.sha256(data).hexdigest() != sha256:
            return None
        profile = json.loads(data)
        validate_profile(profile)
    except (OSError, ValueError, RecursionError):   # pydantic's ValidationError and the JSON and UTF-8 errors are ValueErrors
        return None
    return profile


async def blob_flags(conn: AsyncConnection, *, project_id: str, sha256: str) -> BlobFlags:
    """`download_allowed`'s three facts about the blob `sha256` in `project_id`: the one lookup of M7-6 and M7-13 (O1-SEND).

    `run_input`: a `file.blob` row under the step segment `_run` binds `(project_id, sha256)`. `profiled`: a valid
    `profile.json` of the same project whose own `sha256` field names the blob. `flagged`: such a profile of any project
    lists a PII column, or a candidate is unreadable, larger than 8 MiB or invalid (which is then no profile)."""
    cas = LocalCas(paths().cas)
    async with conn.cursor(row_factory=tuple_row) as cur:
        (run_input,) = await (await cur.execute(_RUN_INPUT, (project_id, sha256))).fetchone()
        candidates = await (await cur.execute(
            _CANDIDATES, {"project": project_id, "flat": Jsonb([sha256]), "pairs": Jsonb([[sha256]])})).fetchall()
    profiled = flagged = False
    for candidate, own in candidates:
        profile = await asyncio.to_thread(_read_profile, cas.path(candidate), candidate)
        if profile is None:
            flagged = True
        elif profile["sha256"] == sha256:           # a profile of another blob the same call staged is neither
            profiled = profiled or own
            flagged = flagged or bool(flagged_columns([profile]))
    return BlobFlags(profiled=profiled, flagged=flagged, run_input=run_input)
