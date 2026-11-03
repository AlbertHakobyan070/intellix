"""The artifact registry over ``core.artifacts`` (docs/contracts/M1.md sections 6.1 and 6.3; M1-D16, M1-D24).

Contract:
- References. An alias ``art://<project>/<run_id>/<step>/<name>`` (``<step>`` a STEP_ID, or ``_run`` for a run input) is a row of
  ``core.artifacts``. An identity ``art://<project>/sha256/<hex>`` is computed, never stored, and resolves to the earliest created
  row of that project with that sha256 (the bytes are the same). ``parse_ref`` returns an ``AliasRef`` or an ``IdentityRef`` and
  raises ``ValueError`` on anything else.
- Binding moves only forward. ``register`` runs the contract's upsert, which rebinds an alias only to a later (revision, attempt),
  so a zombie attempt can never overwrite a newer output. A returned row is a new binding: ``artifact.registered`` (section 8.3,
  with ``previous_sha256``) is appended through ``core.append_event`` in the same transaction. No row returned means the alias is
  bound at the same or a later binding: the bound row is returned when its sha256 equals the new one (idempotent, no event),
  otherwise ``AliasConflict``. The previous sha256 is read first with ``FOR UPDATE``, so the event names the binding it replaced.
- Arguments are checked before any SQL (a refused call sends nothing, so it cannot abort the caller's transaction): the alias,
  the sha256, the ``ArtifactKind``, the storage, the size, and the binding (``(0, 0)`` for ``_run``, both at least 1 otherwise;
  the table's CHECKs alone let a step output through at revision 0).
- Every function takes the caller's connection and runs inside the caller's (fenced) transaction. Nothing here commits.
  OPEN (raised to the architect): the contract's upsert leaves ``checks_passed`` and ``published_path`` as the replaced bytes
  had them, so an alias moved to new bytes keeps their check results and published path until their writers (M3, M4) overwrite
  them. Section 6.3 needs ``checks_passed = '{}', published_path = NULL`` in its DO UPDATE SET; the strict-xfail test
  ``test_a_forward_rebind_does_not_inherit_...`` in tests/artifacts/test_registry.py states the intended behaviour.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ds_agents.plan.ir import NAME, PROJECT_ID, RUN_ID, SHA256, STEP_ID, ArtifactKind, Json

__all__ = ["AliasConflict", "AliasRef", "ArtifactNotFound", "ArtifactRow", "IdentityRef", "identity", "parse_ref", "register",
           "resolve"]

_PREFIX = "art://"
_KINDS = frozenset(get_args(ArtifactKind))
_LOCK = "SELECT sha256 FROM core.artifacts WHERE alias = %s FOR UPDATE"
_UPSERT = """
INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, size_bytes,
                            storage, location, contract, meta, lineage)
VALUES (%(alias)s, %(sha256)s, %(project_id)s, %(run_id)s, %(revision)s, %(attempt)s, %(kind)s, %(media_type)s, %(size_bytes)s,
        %(storage)s, %(location)s, %(contract)s, %(meta)s, %(lineage)s)
ON CONFLICT (alias) DO UPDATE SET sha256 = EXCLUDED.sha256, revision = EXCLUDED.revision,
    attempt = EXCLUDED.attempt, kind = EXCLUDED.kind, media_type = EXCLUDED.media_type,
    size_bytes = EXCLUDED.size_bytes, storage = EXCLUDED.storage, location = EXCLUDED.location,
    contract = EXCLUDED.contract, meta = EXCLUDED.meta, lineage = EXCLUDED.lineage, bound_at = now()
WHERE (core.artifacts.revision, core.artifacts.attempt) < (EXCLUDED.revision, EXCLUDED.attempt)
RETURNING *"""
_EVENT = ("SELECT core.append_event(p_run => %s, p_kind => 'artifact.registered', p_actor => %s, p_data => %s, p_step => %s, "
          "p_attempt => %s, p_level => 'info', p_summary => %s)")
_BY_ALIAS = "SELECT * FROM core.artifacts WHERE alias = %s"
_BY_IDENTITY = "SELECT * FROM core.artifacts WHERE project_id = %s AND sha256 = %s ORDER BY created_at, alias LIMIT 1"


class AliasConflict(RuntimeError):
    """``alias`` is bound to ``bound_sha256`` at ``bound`` = (revision, attempt); ``new_sha256`` at ``new`` cannot replace it."""

    def __init__(self, alias: str, bound_sha256: str, new_sha256: str, bound: tuple[int, int], new: tuple[int, int]):
        super().__init__(f"{alias} is bound to {bound_sha256} at (revision, attempt) {bound}; refusing {new_sha256} at {new}")
        self.alias = alias
        self.bound_sha256 = bound_sha256
        self.new_sha256 = new_sha256
        self.bound = bound
        self.new = new


class ArtifactNotFound(LookupError):
    """No row of ``core.artifacts`` has the alias, or none of the project has the identity's sha256."""


@dataclass(frozen=True)
class AliasRef:
    project: str
    run_id: str
    step: str          # a STEP_ID, or "_run" for a run input
    name: str


@dataclass(frozen=True)
class IdentityRef:
    project: str
    sha256: str


@dataclass(frozen=True)
class ArtifactRow:
    """Every column of ``core.artifacts``, in table order (a test keeps the two equal)."""

    alias: str
    sha256: str
    project_id: str
    run_id: str
    revision: int
    attempt: int
    kind: str
    media_type: str
    size_bytes: int
    storage: str
    location: str
    contract: str | None
    meta: dict[str, Json]
    lineage: dict[str, Json]
    checks_passed: tuple[str, ...]
    published_path: str | None
    created_at: datetime
    bound_at: datetime


def _fits(pattern: str, text: str) -> bool:
    return re.fullmatch(pattern, text) is not None


def _is_step(step: str) -> bool:
    return step == "_run" or (len(step) <= 128 and _fits(STEP_ID, step))


def parse_ref(ref: str) -> AliasRef | IdentityRef:
    """The segments of an alias or an identity; ``ValueError`` on anything else."""
    parts = ref[len(_PREFIX):].split("/") if isinstance(ref, str) and ref.startswith(_PREFIX) else []
    if len(parts) == 3 and parts[1] == "sha256" and _fits(PROJECT_ID, parts[0]) and _fits(SHA256, parts[2]):
        return IdentityRef(parts[0], parts[2])
    if len(parts) == 4 and _fits(PROJECT_ID, parts[0]) and _fits(RUN_ID, parts[1]):
        if _is_step(parts[2]) and _fits(NAME, parts[3]):
            return AliasRef(*parts)
    raise ValueError(f"not an artifact reference: {ref!r} (art://<project>/<run_id>/<step>/<name> or art://<project>/sha256/<hex>)")


def identity(project: str, sha256: str) -> str:
    """``art://<project>/sha256/<hex>``; ``ValueError`` unless both parts are well formed."""
    ref = f"{_PREFIX}{project}/sha256/{sha256}"
    if parse_ref(ref) != IdentityRef(project, sha256):
        raise ValueError(f"not a project and a sha256: {project!r}, {sha256!r}")
    return ref


def _row(record: Mapping[str, object]) -> ArtifactRow:
    return ArtifactRow(**{**record, "checks_passed": tuple(record["checks_passed"])})      # type: ignore[arg-type]


async def _one(conn: AsyncConnection, sql: str, params: tuple, ref: str) -> ArtifactRow:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, params)
        record = await cur.fetchone()
    if record is None:
        raise ArtifactNotFound(f"no artifact {ref}")
    return _row(record)


async def resolve(conn: AsyncConnection, ref: str) -> ArtifactRow:
    """An alias's row, or an identity's earliest created row; ``ArtifactNotFound`` when there is none."""
    parsed = parse_ref(ref)
    if isinstance(parsed, AliasRef):
        return await _one(conn, _BY_ALIAS, (ref,), ref)
    return await _one(conn, _BY_IDENTITY, (parsed.project, parsed.sha256), ref)


def _alias_of(alias: str, sha256: str, kind: str, storage: str, size_bytes: int, revision: int, attempt: int) -> AliasRef:
    """The alias's segments, after checking the arguments of ``register`` that need no database."""
    ref = parse_ref(alias)
    if not isinstance(ref, AliasRef):
        raise ValueError(f"{alias!r} is an identity: only an alias can be registered")
    if not _fits(SHA256, sha256):
        raise ValueError(f"not a sha256 (64 lower-case hex digits): {sha256!r}")
    if kind not in _KINDS:
        raise ValueError(f"unknown artifact kind {kind!r} (known: {', '.join(sorted(_KINDS))})")
    if storage not in ("cas", "lake"):
        raise ValueError(f"storage is 'cas' or 'lake', not {storage!r}")
    if size_bytes < 0:
        raise ValueError(f"size_bytes is not negative, got {size_bytes}")
    if ref.step == "_run":
        if (revision, attempt) != (0, 0):
            raise ValueError(f"a run input ({alias}) is bound at (0, 0), not at ({revision}, {attempt})")
    elif revision < 1 or attempt < 1:
        raise ValueError(f"a step output ({alias}) is bound at a revision and an attempt of 1 or more, not {(revision, attempt)}")
    return ref


async def register(conn: AsyncConnection, *, alias: str, sha256: str, kind: ArtifactKind, media_type: str, size_bytes: int,
                   revision: int, attempt: int, storage: Literal["cas", "lake"] = "cas", location: str,
                   contract: str | None = None, meta: Mapping[str, Json] | None = None,
                   lineage: Mapping[str, Json] | None = None, actor: str = "system") -> ArtifactRow:
    """Bind ``alias`` to ``sha256`` at (``revision``, ``attempt``), forward only; see the module docstring for the rules.

    Returns the new row, or the bound row on an idempotent repeat; ``AliasConflict`` for different bytes at the same or a later
    binding; ``ValueError`` for an argument the contract refuses."""
    ref = _alias_of(alias, sha256, kind, storage, size_bytes, revision, attempt)
    params = {
        "alias": alias, "sha256": sha256, "project_id": ref.project, "run_id": ref.run_id, "revision": revision,
        "attempt": attempt, "kind": kind, "media_type": media_type, "size_bytes": size_bytes, "storage": storage,
        "location": location, "contract": contract, "meta": Jsonb(dict(meta or {})), "lineage": Jsonb(dict(lineage or {}))}
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_LOCK, (alias,))
        previous = await cur.fetchone()
        await cur.execute(_UPSERT, params)
        record = await cur.fetchone()
    if record is None:                      # the alias is bound at the same or a later (revision, attempt)
        bound = await _one(conn, _BY_ALIAS, (alias,), alias)
        if bound.sha256 == sha256:
            return bound
        raise AliasConflict(alias, bound.sha256, sha256, (bound.revision, bound.attempt), (revision, attempt))
    data = {"alias": alias, "sha256": sha256, "kind": kind, "size": size_bytes, "revision": revision, "attempt": attempt,
            "previous_sha256": previous["sha256"] if previous else None}
    run_input = ref.step == "_run"
    await conn.execute(_EVENT, (ref.run_id, actor, Jsonb(data), None if run_input else ref.step, None if run_input else attempt,
                                f"registered {kind}"))
    return _row(record)
