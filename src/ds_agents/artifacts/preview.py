"""The table preview the api serves (docs/contracts/M7.md sections 3.3, 4 and 7.3; S2-2, S2-9, C3-2; M7-D18; M7-6).

Contract:
- **No table is parsed here** (S2-2): this module never imports or calls DuckDB, pandas, pyarrow or a csv reader. The
  columns and statistics come from the blob's `profile.json`, the rows only from a kernel-written `TablePreviewDoc`
  (`table_preview.json`, M7-14), both JSON read from the CAS.
- `table_preview(conn, cas, ref=, row=, effective=)` answers `TablePreview`'s fields as a dict, which the api's route
  validates as `api.models.TablePreview`, for the artifact `row` (its `ref` echoed). The artifacts package never imports
  the api package (tests/api/test_models.py), so `PreviewDoc` here is `api.models.TablePreviewDoc`'s copy, pinned equal by
  tests/artifacts/test_preview.py, and a column is a dict of `ColumnView`'s fields:
  - `effective` `local_only`: no columns, no rows, `withheld: "local_only"`.
  - a kind other than `dataset.tabular` and `table.parquet`, or a media type other than CSV, TSV and Parquet:
    `withheld: "unsupported:<media type>"`.
  - the profile is a `profile.json` artifact of the same project whose lineage inputs name the blob's sha256, read at
    most `READ_MAX` bytes, whose bytes match its name, valid by `validate_profile`, and whose own `sha256` is the blob's.
    None: `withheld: "not_profiled"`. `columns` and `n_rows` come from it.
  - `redacted`: the columns of the filtered profile, `DataPolicyFilter().filter_text(raw, data_policy="redacted",
    source="profiler.profile")`, no rows, `withheld: "redacted"`.
  - `cloud_ok`: the rows of the first `table_preview.json` of the same project found as the profile is, valid as
    `TablePreviewDoc`, whose `sha256` is the blob's, whose `columns` equal the profile's names, whose `masked` holds every
    column any profile of the blob flags (every `profile.json` of any project whose lineage inputs name the blob and whose
    own `sha256` is the blob's, as `api.policy.blob_flags` reads them), every cell of a masked column `"***"`, at most
    `ROWS_MAX` rows of exactly one cell per column, no cell over `CELL_MAX` characters. None, or any profile candidate
    unreadable, over `READ_MAX` or invalid (fail closed, as `blob_flags`): `withheld: "no_preview"`, the columns and
    statistics kept.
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
from pathlib import Path
from typing import TYPE_CHECKING, Any

from psycopg.types.json import Jsonb

from ds_agents.plan.ir import Frozen, Sha256Str
from ds_agents.policy.data_policy import PROFILED_KINDS, DataPolicyFilter, flagged_columns, validate_profile

if TYPE_CHECKING:
    from psycopg import AsyncConnection

    from ds_agents.artifacts.cas import LocalCas
    from ds_agents.artifacts.registry import ArtifactRow

__all__ = ["CELL_MAX", "MASK", "READ_MAX", "ROWS_MAX", "SUPPORTED", "PreviewDoc", "table_preview"]

log = logging.getLogger("ds_agents.api")

SUPPORTED = frozenset({"text/csv", "text/tab-separated-values", "application/vnd.apache.parquet"})   # DROP_MEDIA_TYPES'
ROWS_MAX, CELL_MAX = 50, 64              # section 12.4
READ_MAX = 8 * 1024 * 1024               # a profile or a preview document (section 12.4)
MASK = "***"
# the candidates of one kind in the project: lineage inputs that name the blob, flat or as [name, sha256] pairs (as
# policy.blob_flags finds profiles)
_FOUND = ("SELECT DISTINCT sha256 FROM core.artifacts WHERE project_id = %(project)s AND kind = %(kind)s "
          "AND (lineage -> 'inputs' @> %(flat)s OR lineage -> 'inputs' @> %(pairs)s) ORDER BY sha256")
# every profile candidate in any project, and whether one is the project's own (as policy.blob_flags' _CANDIDATES)
_PROFILES = ("SELECT sha256, bool_or(project_id = %(project)s) FROM core.artifacts WHERE kind = 'profile.json' "
             "AND (lineage -> 'inputs' @> %(flat)s OR lineage -> 'inputs' @> %(pairs)s) GROUP BY sha256 ORDER BY sha256")



class PreviewDoc(Frozen):                    # api.models.TablePreviewDoc's copy (section 3.3)
    sha256: Sha256Str
    columns: tuple[str, ...]
    masked: tuple[str, ...]
    rows: tuple[tuple[str | None, ...], ...]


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
    names = [column["name"] for column in profile["columns"]]
    masked = set(doc.masked)
    if list(doc.columns) != names or not flagged <= masked or not masked <= set(names):
        return False
    if len(doc.rows) > ROWS_MAX or any(len(row) != len(names) for row in doc.rows):
        return False
    for row in doc.rows:
        for name, cell in zip(names, row, strict=True):
            if (cell != MASK) if name in masked else (cell is not None and len(cell) > CELL_MAX):
                return False
    return True


def _columns(profile: dict[str, Any], masked: frozenset[str]) -> tuple[dict[str, Any], ...]:
    """`ColumnView`'s fields for each column of `profile`."""
    return tuple({"name": c["name"], "dtype": c["dtype"], "pii": bool(c.get("pii")), "masked": c["name"] in masked,
                  "n_null": c.get("n_null"), "n_unique": c.get("n_unique"),
                  "numeric": None if c.get("numeric") is None
                  else {k: None if v is None else float(v) for k, v in c["numeric"].items()}}
                 for c in profile["columns"])


async def _first(conn: AsyncConnection, cas: LocalCas, row: ArtifactRow, kind: str, parse: Any) -> tuple[bytes, Any] | None:
    """The first candidate of `kind` that reads back through `parse`: (its bytes, what `parse` made of them)."""
    cur = await conn.execute(_FOUND, {"project": row.project_id, "kind": kind, "flat": Jsonb([row.sha256]),
                                      "pairs": Jsonb([[row.sha256]])})
    for (candidate,) in await cur.fetchall():
        data = await asyncio.to_thread(_read, cas.path(candidate), candidate)
        if data is None:
            log.warning("a table preview candidate is unreadable or over 8 MiB")
            continue
        if (parsed := parse(data, row.sha256)) is not None:
            return data, parsed
    return None


async def _profiles(conn: AsyncConnection, cas: LocalCas,
                    row: ArtifactRow) -> tuple[tuple[bytes, dict[str, Any]] | None, frozenset[str], bool]:
    """(the first valid profile of the blob in its own project with its bytes, or None; the columns any valid profile of
    the blob in any project flags; whether every candidate read back). A profile of another blob is skipped."""
    cur = await conn.execute(_PROFILES, {"project": row.project_id, "flat": Jsonb([row.sha256]),
                                         "pairs": Jsonb([[row.sha256]])})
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
        elif profile["sha256"] == row.sha256:                           # else a profile of another blob the same call staged
            flagged |= flagged_columns([profile])
            if same_project and own is None:
                own = data, profile
    return own, flagged, intact


async def table_preview(conn: AsyncConnection, cas: LocalCas, *, ref: str, row: ArtifactRow,
                        effective: str) -> dict[str, Any]:
    def withheld(reason: str, columns: tuple[dict[str, Any], ...] = (), n_rows: int | None = None) -> dict[str, Any]:
        return {"ref": ref, "columns": columns, "rows": (), "n_rows": n_rows, "withheld": reason}

    if effective == "local_only":
        return withheld("local_only")
    if row.kind not in PROFILED_KINDS or row.media_type not in SUPPORTED:
        return withheld(f"unsupported:{row.media_type}")
    async with _LOCKS.setdefault(asyncio.get_running_loop(), asyncio.Lock()):      # one preview at a time (S2-9)
        found, flagged, intact = await _profiles(conn, cas, row)
        if found is None:
            return withheld("not_profiled")
        raw, profile = found
        if effective == "redacted":
            text = DataPolicyFilter().filter_text(raw.decode("utf-8"), data_policy="redacted", source="profiler.profile")
            try:
                shown = json.loads(text)
                columns = _columns(shown, frozenset(c["name"] for c in shown["columns"] if c.get("pii")))
            except (ValueError, KeyError, TypeError) as err:          # the filter's fixed text for a profile it refused
                log.warning("a filtered table profile does not read back: error=%s", type(err).__name__)
                return withheld("not_profiled")
            return withheld("redacted", columns, shown.get("n_rows"))
        if effective != "cloud_ok":
            raise ValueError("unknown data_policy")                   # fail closed
        doc = await _first(conn, cas, row, "table_preview.json", _doc) if intact else None    # fail closed (S3-1)
        if doc is None or not _servable(doc[1], profile, flagged):
            return withheld("no_preview", _columns(profile, flagged), profile["n_rows"])
        return {"ref": ref, "columns": _columns(profile, frozenset(doc[1].masked)), "rows": doc[1].rows,
                "n_rows": profile["n_rows"], "withheld": None}
