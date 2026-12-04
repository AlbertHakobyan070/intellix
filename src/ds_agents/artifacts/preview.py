"""The table preview the api serves (docs/contracts/M7.md sections 3.3, 4, 7.3 and 32.8; S2-2, S2-9, C3-2; M7-D18; M7-6; UX-5).

Contract:
- **No table is parsed here** (S2-2): this module never imports or calls DuckDB, pandas, pyarrow or a csv reader. The
  columns and statistics come from the blob's `profile.json`, the rows only from a kernel-written `TablePreviewDoc`
  (`table_preview.json`, M7-14), both JSON read from the CAS.
- `table_preview(conn, cas, ref=, row=, effective=, viewed=)` answers `TablePreview`'s fields as a dict, which the api's route
  validates as `api.models.TablePreview`, for the artifact `row` (its `ref` echoed). The artifacts package never imports
  the api package (tests/api/test_models.py), so `PreviewDoc` here is the kernel document's model,
  `services.profiler.TablePreviewDoc`, pinned equal to `api.models.TablePreviewDoc` by tests/artifacts/test_preview.py, and a
  column is a dict of `ColumnView`'s fields. `flags` is `render.data_card.data_card` over the profile served (the filtered
  one under `redacted`), None when no profile is served; rows are `head` and `tail` (`PreviewRowView`'s fields), `()` unless
  served:
  - `outcome_columns` is `outcome_columns(profile)` over the profile served (the filtered one under `redacted`) on every path
    that serves columns, `()` otherwise: the wide layout's value columns, with no statistic in the outcome-blind profile.
  - `effective` `local_only`: no columns, no rows, no flags, `withheld: "local_only"`.
  - a kind other than `dataset.tabular` and `table.parquet`, or a media type other than CSV, TSV and Parquet:
    `withheld: "unsupported:<media type>"`.
  - the profile is a `profile.json` artifact of the same project whose lineage inputs name the blob's sha256, read at
    most `READ_MAX` bytes, whose bytes match its name, valid by `validate_profile`, and whose own `sha256` is the blob's.
    None: `withheld: "not_profiled"`. `columns` and `n_rows` come from it.
  - `redacted`: the columns of the filtered profile, `DataPolicyFilter().filter_text(raw, data_policy="redacted",
    source="profiler.profile")`, no rows, `withheld: "redacted"`. Before filtering, every column that any valid profile of
    the blob flags (`profile_of`'s union; UX-9) is flagged in the profile served (its own entities, else `UNION_PII`) and has
    no `numeric`, so an older profile that flags less (one written before the phone flag) never shows the name or a
    quantile of a column a newer one flags.
  - `cloud_ok`: the rows of the first `table_preview.json` of the same project found as the profile is, valid as
    `TablePreviewDoc` (its bounds: head and tail of at most 25 rows each, one cell per column, no cell over 64 characters),
    whose `sha256` is the blob's, whose `n_rows` is the profile's, whose `columns` equal the profile's names, whose `masked`
    holds every column any profile of the blob flags (every `profile.json` of any project whose lineage inputs name the blob
    and whose own `sha256` is the blob's, as `api.policy.blob_flags` reads them) and only columns of the profile, every cell of
    a masked column `"***"`. None, or any profile candidate unreadable, over `READ_MAX` or invalid (fail closed, as
    `blob_flags`): `withheld: "no_preview"`, the columns, statistics and flags kept.
  - `cloud_ok` with an **open confirmatory binding** of the blob (section 32.9, before the document is read): a run of any
    project that is not terminal (`completed`, `failed`, `cancelled`), one of whose plan revisions in `draft`, `gated` or
    `approved` has a pre-registration object (`jsonb_typeof(ir -> 'preregistration') = 'object'`: a stored JSON null is not
    one) and inputs naming the blob's sha256, and none of whose revisions has `locked_at` set. Then `withheld: "before_lock"`,
    the columns, statistics and flags kept. Reading "current plan revision" as any of those three statuses is stricter than
    the contract's word: a gated plan is not current yet (section 32.15 B.7), and the plan gate is where rows must stay hidden.
    A run that has **not planned yet** binds the blob too: not terminal, a `request -> 'files'` ref ending in the blob's
    sha256, and no plan revision but its intake one (`approved_by = 'auto:intake'`, substrate_reconciler's bootstrap). That
    covers the window from the run's start through intake's or the planner's compile (where `rows_seen_before_lock` is read)
    and the T2 plan review, to `open_plan_gate`'s first gated revision; from there the rule above decides. Any run with a
    file is blind in that window, before it is known to be confirmatory (fail closed).
  - **Before any row is returned** `viewed(run_id, project_id, sha256, n)` is awaited, with the run owning the served
    `table_preview.json` artifact (its earliest binding in the project), the project, the blob's sha256 and
    `len(head) + len(tail)`; the route records `data.rows_viewed` and commits there. Its exception passes through: no row
    leaves. A served answer with no row (an empty table) calls nothing.
- `profile_of(conn, cas, project_id=, sha256=)` is the lookup above, for any caller (UX-3's columns): (the first valid profile
  of the blob in the project, with its bytes, or None; the columns any valid profile of the blob in any project flags; whether
  every candidate read back). It takes no lock; `table_preview` calls it under its own.
- Each profile or document is read in a worker thread; one preview runs at a time in the api (`asyncio.Lock`); a larger or
  unreadable one is `not_profiled` or `no_preview`, never an error (S2-9). A log line names only an exception's type or a
  fixed reason, never a value, a name or a hash.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import weakref
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from psycopg.types.json import Jsonb

from ds_agents.policy.data_policy import PROFILED_KINDS, DataPolicyFilter, flagged_columns, validate_profile
from ds_agents.render.data_card import data_card
from ds_agents.services.profiler import TablePreviewDoc as PreviewDoc

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.artifacts.cas import LocalCas
    from ds_agents.artifacts.registry import ArtifactRow

__all__ = ["MASK", "READ_MAX", "SUPPORTED", "PreviewDoc", "outcome_columns", "profile_of", "table_preview"]

log = logging.getLogger("ds_agents.api")

SUPPORTED = frozenset({"text/csv", "text/tab-separated-values", "application/vnd.apache.parquet"})   # DROP_MEDIA_TYPES'
READ_MAX = 8 * 1024 * 1024               # a profile or a preview document (section 12.4)
MASK = "***"
# the candidates of one kind in the project: lineage inputs that name the blob, flat or as [name, sha256] pairs (as
# policy.blob_flags finds profiles)
_FOUND = ("SELECT DISTINCT sha256 FROM core.artifacts WHERE project_id = %(project)s AND kind = %(kind)s "
          "AND (lineage -> 'inputs' @> %(flat)s OR lineage -> 'inputs' @> %(pairs)s) ORDER BY sha256")
# every profile candidate in any project, and whether one is the project's own (as policy.blob_flags' _CANDIDATES)
_PROFILES = ("SELECT sha256, bool_or(project_id = %(project)s) FROM core.artifacts WHERE kind = 'profile.json' "
             "AND (lineage -> 'inputs' @> %(flat)s OR lineage -> 'inputs' @> %(pairs)s) GROUP BY sha256 ORDER BY sha256")
# section 32.9: an open confirmatory binding of the blob, in any project (the module docstring)
_BOUND = ("SELECT EXISTS (SELECT 1 FROM core.runs r JOIN core.plan_revisions p ON p.run_id = r.id "
          "WHERE r.status NOT IN ('completed', 'failed', 'cancelled') AND p.status IN ('draft', 'gated', 'approved') "
          "AND jsonb_typeof(p.ir -> 'preregistration') = 'object' AND p.ir -> 'inputs' @> %s "
          "AND NOT EXISTS (SELECT 1 FROM core.plan_revisions l WHERE l.run_id = r.id AND l.locked_at IS NOT NULL)) "
          # not planned yet: the request's files name the blob, no revision but the intake one (the compile-to-gate window)
          "OR EXISTS (SELECT 1 FROM core.runs r WHERE r.status NOT IN ('completed', 'failed', 'cancelled') "
          "AND EXISTS (SELECT 1 FROM jsonb_array_elements(coalesce(r.request -> 'files', '[]'::jsonb)) f "
          "WHERE right(f ->> 'ref', 64) = %s) "
          "AND NOT EXISTS (SELECT 1 FROM core.plan_revisions n WHERE n.run_id = r.id "
          "AND n.approved_by IS DISTINCT FROM 'auto:intake'))")
# the run owning the served document: its earliest binding in the project
_OWNER = ("SELECT run_id FROM core.artifacts WHERE project_id = %s AND kind = 'table_preview.json' AND sha256 = %s "
          "ORDER BY created_at, alias LIMIT 1")

Viewed = Callable[[str, str, str, int], Awaitable[None]]     # (run_id, project_id, sha256, n_rows_shown)
UNION_PII = "PII"           # redacted: the entity a column gets when only another profile of the blob flags it (docstring)


_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _read(path: Path, sha256: str) -> bytes | None:
    """The blob, when readable, at most `READ_MAX` bytes and the bytes its name says. Runs in a worker thread."""
    try:
        with path.open("rb") as source:
            data = source.read(READ_MAX + 1)
    except OSError:
        return None
    return data if len(data) <= READ_MAX and hashlib.sha256(data).hexdigest() == sha256 else None


def _profile(data: bytes) -> dict[str, Any] | None:
    try:
        profile = json.loads(data)
        validate_profile(profile)
    except (ValueError, RecursionError) as err:                      # ValidationError, JSON and UTF-8 errors alike
        log.warning("a table profile does not read back: error=%s", type(err).__name__)
        return None
    return profile


def _doc(data: bytes, sha256: str) -> PreviewDoc | None:
    try:
        doc = PreviewDoc.model_validate_json(data)
    except (ValueError, RecursionError) as err:
        log.warning("a table preview document does not read back: error=%s", type(err).__name__)
        return None
    return doc if doc.sha256 == sha256 else None


def _servable(doc: PreviewDoc, profile: dict[str, Any], flagged: frozenset[str]) -> bool:
    """The checks beyond the model's bounds (which `PreviewDoc` validated): the profile's names and `n_rows`, the flags, the
    masked cells."""
    names = [column["name"] for column in profile["columns"]]
    masked = set(doc.masked)
    if list(doc.columns) != names or doc.n_rows != profile["n_rows"] or not flagged <= masked or not masked <= set(names):
        return False
    hidden = [i for i, name in enumerate(names) if name in masked]
    return all(row.cells[i] == MASK for row in (*doc.head, *doc.tail) for i in hidden)


def _columns(profile: dict[str, Any], masked: frozenset[str]) -> tuple[dict[str, Any], ...]:
    """`ColumnView`'s fields for each column of `profile`."""
    return tuple({"name": c["name"], "dtype": c["dtype"], "pii": bool(c.get("pii")), "masked": c["name"] in masked,
                  "n_null": c.get("n_null"), "n_unique": c.get("n_unique"),
                  "numeric": None if c.get("numeric") is None
                  else {k: None if v is None else float(v) for k, v in c["numeric"].items()}}
                 for c in profile["columns"])


def outcome_columns(profile: dict[str, Any]) -> tuple[str, ...]:
    """The columns the wide layout holds as the outcome (M4b-D18): the profile is outcome-blind, so it computes no unique count or
    summary for them (the kernel's `role` stays "numeric"). Empty for any other layout or profile."""
    if (profile.get("arms") or {}).get("column") != "layout_wide":
        return ()
    return tuple(c["name"] for c in profile["columns"]
                 if c.get("role") == "numeric" and c.get("n_unique") is None and c.get("numeric") is None)


async def _first(conn: AsyncConnection, cas: LocalCas, row: ArtifactRow, kind: str,
                 parse: Any) -> tuple[str, bytes, Any] | None:
    """The first candidate of `kind` that reads back through `parse`: (its sha256, its bytes, what `parse` made of them)."""
    cur = await conn.execute(_FOUND, {"project": row.project_id, "kind": kind, "flat": Jsonb([row.sha256]),
                                      "pairs": Jsonb([[row.sha256]])})
    for (candidate,) in await cur.fetchall():
        data = await asyncio.to_thread(_read, cas.path(candidate), candidate)
        if data is None:
            log.warning("a table preview candidate is unreadable or over 8 MiB")
            continue
        if (parsed := parse(data, row.sha256)) is not None:
            return candidate, data, parsed
    return None


async def profile_of(conn: AsyncConnection, cas: LocalCas, *, project_id: str,
                     sha256: str) -> tuple[tuple[bytes, dict[str, Any]] | None, frozenset[str], bool]:
    """(the first valid profile of the blob in `project_id` with its bytes, or None; the columns any valid profile of the blob
    in any project flags; whether every candidate read back). A profile of another blob is skipped."""
    cur = await conn.execute(_PROFILES, {"project": project_id, "flat": Jsonb([sha256]), "pairs": Jsonb([[sha256]])})
    own: tuple[bytes, dict[str, Any]] | None = None
    flagged: frozenset[str] = frozenset()
    intact = True
    for candidate, same_project in await cur.fetchall():
        data = await asyncio.to_thread(_read, cas.path(candidate), candidate)
        if data is None:
            log.warning("a table preview candidate is unreadable or over 8 MiB")
        profile = None if data is None else _profile(data)
        if profile is None:
            intact = False
        elif profile["sha256"] == sha256:                               # else a profile of another blob the same call staged
            flagged |= flagged_columns([profile])
            if same_project and own is None:
                own = data, profile
    return own, flagged, intact


async def table_preview(conn: AsyncConnection, cas: LocalCas, *, ref: str, row: ArtifactRow, effective: str,
                        viewed: Viewed) -> dict[str, Any]:
    def withheld(reason: str, columns: tuple[dict[str, Any], ...] = (), n_rows: int | None = None,
                 flags: Any = None, outcome: tuple[str, ...] = ()) -> dict[str, Any]:
        return {"ref": ref, "columns": columns, "head": (), "tail": (), "n_rows": n_rows, "flags": flags, "withheld": reason,
                "outcome_columns": outcome}

    if effective == "local_only":
        return withheld("local_only")
    if row.kind not in PROFILED_KINDS or row.media_type not in SUPPORTED:
        return withheld(f"unsupported:{row.media_type}")
    async with _LOCKS.setdefault(asyncio.get_running_loop(), asyncio.Lock()):      # one preview at a time (S2-9)
        found, flagged, intact = await profile_of(conn, cas, project_id=row.project_id, sha256=row.sha256)
        if found is None:
            return withheld("not_profiled")
        _raw, profile = found
        if effective == "redacted":
            # fail closed on every profile's flags (an older profile of the blob may flag less): flagged, no summary
            marked = {**profile, "columns": [{**c, "pii": c.get("pii") or [UNION_PII], "numeric": None} if c["name"] in flagged
                                             else c for c in profile["columns"]]}
            text = DataPolicyFilter().filter_text(json.dumps(marked), data_policy="redacted", source="profiler.profile")
            try:
                shown = json.loads(text)
                columns = _columns(shown, frozenset(c["name"] for c in shown["columns"] if c.get("pii")))
                flags = data_card(shown)                               # a ValidationError is a ValueError
            except (ValueError, KeyError, TypeError) as err:          # the filter's fixed text for a profile it refused
                log.warning("a filtered table profile does not read back: error=%s", type(err).__name__)
                return withheld("not_profiled")
            return withheld("redacted", columns, shown.get("n_rows"), flags, outcome_columns(shown))
        if effective != "cloud_ok":
            raise ValueError("unknown data_policy")                   # fail closed
        flags = data_card(profile)
        if (await (await conn.execute(_BOUND, (Jsonb([{"sha256": row.sha256}]), row.sha256))).fetchone())[0]:
            return withheld("before_lock", _columns(profile, flagged), profile["n_rows"], flags,
                            outcome_columns(profile))      # section 32.9
        found_doc = await _first(conn, cas, row, "table_preview.json", _doc) if intact else None    # fail closed (S3-1)
        if found_doc is None or not _servable(found_doc[2], profile, flagged):
            return withheld("no_preview", _columns(profile, flagged), profile["n_rows"], flags,
                            outcome_columns(profile))
        candidate, _data, doc = found_doc
        if shown := len(doc.head) + len(doc.tail):                                # section 32.9: recorded before any row
            (owner,) = await (await conn.execute(_OWNER, (row.project_id, candidate))).fetchone()
            await viewed(owner, row.project_id, row.sha256, shown)
        return {"ref": ref, "columns": _columns(profile, frozenset(doc.masked)),
                "head": tuple(r.model_dump() for r in doc.head), "tail": tuple(r.model_dump() for r in doc.tail),
                "n_rows": profile["n_rows"], "flags": flags, "withheld": None,
                "outcome_columns": outcome_columns(profile)}
