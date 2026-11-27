"""The librarian: episodes, memory search, the sweep, pins (docs/contracts/M6.md §8, §13 M6-7; Erratum 3 §19.4).

Contract:
- ``Episode`` (schema ``episode``), ``PinMemory`` (``pin_memory``), ``episode_id`` and ``pin_key`` are W0k-a's. An episode always
  has its structured ``facts`` and, in M6, no summary (M6-D43, named ``memory_structured_only``): ``summary`` is null and
  ``summary_status`` is ``"skipped"``. Nothing here makes an LLM call. Every string of ``title`` and ``facts`` passes
  ``scrub``/``scrub_text`` when it is written (§1.4 rule 4).
- ``sweep_loop(pool)`` is started by ``serve`` and cancelled at ``stopping`` (never by ``knowledge.setup``, never in a replay).
  Every ``LIBRARIAN_POLL_S`` it runs ``sweep_once``: each ended run (``completed``, ``failed``, ``cancelled``) with no
  ``run_summary`` episode gets, in one transaction, a ``decision`` per decided gate of the kinds ``plan``,
  ``method_choice``, ``deviation`` and ``argus_plan``, an ``owner_answer`` per answered or defaulted question, and the
  ``run_summary`` last (the mark that the run is done). Inserts are ``ON CONFLICT (id) DO NOTHING``, so a crash mid-sweep
  repeats nothing. A run whose ``finished_at`` is later than its summary (it ended again after a ``/continue``) is swept
  again: the missing episodes are added and only the ``run_summary`` is replaced (``DO UPDATE``). A pass that fails for one
  run is logged at error with the run id and retried at the next pass; it never stops the loop or the other runs.
- ``created_at`` is the database time of the fact: a gate's ``decided_at``, a question's ``answered_at``, the run's
  ``finished_at`` (else its ``updated_at``), a pin's ``now()``.
- Facts by kind (§8.1). ``run_summary``: ``request`` (the request's text), ``tier``, ``cookbooks`` (the ids pinned by the run's
  current plan revision), ``status``, ``outputs`` (the aliases of its ``step.completed`` events), ``degradations`` (the names of
  its ``step.degraded`` and ``service.degraded`` events), ``open_conflicts`` (conflicts whose latest ``knowledge.conflict`` is
  ``open``). ``decision``: ``gate_kind``, ``action``, ``decided_by``, ``option``, ``step_id``. ``owner_answer``: ``question`` and
  ``answer`` from ``core.questions`` (the chosen option's stored label when the question has options, else the stored value:
  a string as it is, other JSON as JSON text), ``defaulted``, ``answered_by``. ``pin``: ``ref``, ``note``, ``pinned_by``.
  An event the sweep reads that was offloaded to a blob raises ``LibrarianError`` (that run is retried and
  logged; it is never summarised without it).
- ``memory.search`` (``SearchArgs``: ``q`` 3-200 characters, ``kinds`` default all four, ``limit`` 1-10 default 5) and ``search``
  read ``websearch_to_tsquery('simple', q)`` ranked by ``ts_rank``, then ``created_at`` descending, then id. Scope: the calling
  run's project for episodes whose copied policy is no stricter than the run's (``local_only`` reads all, ``redacted`` reads
  ``redacted`` and ``cloud_ok``, ``cloud_ok`` only ``cloud_ok``), plus another project's episode only when the episode's
  copied policy, the calling run's policy and that project's current ``core.projects.data_policy`` are all ``cloud_ok``
  (§8.3; review w33b). The result is
  ``{retrieved_at, episodes: [{id, kind, key, title, summary, facts, refs, created_at}]}``, times as ISO 8601 text.
- ``owner_item(hit, item_id=, retrieved_at=)`` is the one rule for what a hit is as evidence (M6-D32): an ``owner_answer`` with
  ``defaulted`` false (quote ``facts.answer``) or a ``decision`` whose ``decided_by`` starts ``owner:`` (quote ``facts.option``)
  is an ``owner`` item, ``quote_verified``, locator ``{question_id: key, answered_by}``, flagged ``stale`` when older than 180
  days at ``retrieved_at``. Everything else (a defaulted answer, an ``auto:*`` or ``timeout`` decision, a run summary, a pin,
  an owner decision with no option, a quote outside 1..1200 characters) is None: found, never evidence.
- ``episodes(project_id, conn=)`` lists every kind newest first; ``decisions(project_id, conn=)`` the ``decision`` and
  ``owner_answer`` episodes in time order. Both run on the caller's connection.
- ``pin_memory`` (``register_commands``): ``ref`` is an alias ``{project}/{run}/{step}/{name}`` or an identity
  ``{project}/sha256/{hex}`` that a ``core.artifacts`` row of the project binds (the newest binding's run), or a run id of the
  project; anything else is ``not_found`` and writes nothing. The pin's key is ``sha256(ref)``, its policy the ref's effective
  policy at that moment (``api.policy.effective_policy``, Erratum 4 item 4: the strictest of the project's current policy
  and the ref's run's copy, or for an identity of every run of the project that binds it), its title the note or the ref cut
  to 120 characters, ``refs`` the ``art://`` URI (or the run id). A second identical pin of the same ref in the project is
  ``already`` and changes nothing, whichever run binds it now.
- ``register`` and ``register_commands`` register only what is missing, so a second call doubles nothing. The tool's thunk needs
  the pool (``require_pool``: a replay has none and runs no thunk).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Literal

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from ds_agents.api.policy import effective_policy
from ds_agents.engine import commands
from ds_agents.engine.commands import Applied, CommandRow, PumpContext
from ds_agents.engine.lifecycle import event_actor
from ds_agents.knowledge import require_pool
from ds_agents.knowledge.credibility import credibility
from ds_agents.knowledge.evidence import QUOTE_MAX, EvidenceItem
from ds_agents.payloads import CommandResult
from ds_agents.plan.canonical import digest
from ds_agents.plan.ir import RUN_ID, DataPolicy, Frozen, Json, ProjectIdStr, RunIdStr
from ds_agents.redact import scrub, scrub_text
from ds_agents.tools import registry as tool_registry

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

    from ds_agents.knowledge.noetrix import NoetrixGate

log = logging.getLogger("ds_agents.librarian")

TOOLS: tuple[str, ...] = ("memory.search",)
LIBRARIAN_POLL_S = 30
STALE_AFTER = timedelta(days=180)
EpisodeKind = Literal["run_summary", "decision", "owner_answer", "pin"]
EPISODE_KINDS: tuple[EpisodeKind, ...] = ("run_summary", "decision", "owner_answer", "pin")
DECISION_GATES = ("plan", "method_choice", "deviation", "argus_plan")
_TITLE_MAX = 120


class LibrarianError(RuntimeError):
    """The sweep could not build a run's episodes from its rows (the run is retried at the next pass)."""


class Episode(Frozen):                       # episode.v1.json
    schema_v: Literal[1] = 1
    id: Annotated[str, Field(pattern=r"^ep_[0-9a-f]{26}$")]   # "ep_" + sha256(jcs([project_id, run_id, kind, key]))[:26]
    project_id: ProjectIdStr
    run_id: RunIdStr | None
    kind: EpisodeKind
    key: Annotated[str, Field(max_length=128)]                # "summary", a gate id, a question id, a pin's ref sha256
    title: Annotated[str, Field(min_length=1, max_length=120)]
    facts: dict[str, Json]                   # always present; built from tables with no LLM (M6-D24)
    summary: Annotated[str, Field(max_length=1200)] | None    # always None in M6 (M6-D43)
    summary_status: Literal["ok", "skipped"]
    refs: tuple[str, ...] = ()               # art:// aliases, gate ids, bundle refs
    data_policy: DataPolicy                  # the run's, copied; a pin's, its ref's effective policy (§8.1); memory.search
    #                                          also reads the project's current one (§8.3)
    created_at: AwareDatetime

    @model_validator(mode="after")
    def _summary_agrees_with_its_status(self) -> Episode:
        if (self.summary is None) != (self.summary_status == "skipped"):
            raise ValueError("summary is null exactly when summary_status is 'skipped' (0061's memory_episodes_summary_status)")
        return self


class PinMemory(Frozen):                     # pin_memory.v1.json; the payload of the command (M6-D40)
    project: ProjectIdStr
    ref: Annotated[str, Field(max_length=512)]
    note: Annotated[str, Field(max_length=400)] = ""


class SearchArgs(BaseModel):                 # memory.search's arguments (§8.3)
    model_config = ConfigDict(extra="forbid", frozen=True)
    q: Annotated[str, Field(min_length=3, max_length=200)]
    kinds: Annotated[tuple[EpisodeKind, ...], Field(min_length=1)] = EPISODE_KINDS
    limit: Annotated[int, Field(ge=1, le=10)] = 5


def episode_id(project_id: str, run_id: str | None, kind: str, key: str) -> str:
    return "ep_" + digest([project_id, run_id, kind, key])[:26]


def pin_key(ref: str) -> str:
    """A pin's key: ``sha256(ref)`` (§8.1)."""
    return hashlib.sha256(ref.encode("utf-8")).hexdigest()


def _title(*candidates: str | None) -> str:
    """The first candidate with words, scrubbed, whitespace collapsed, cut to 120 characters."""
    for text in candidates:
        words = " ".join(scrub_text(text or "").split())
        if words:
            return words[:_TITLE_MAX]
    raise LibrarianError("an episode needs a title")


def _episode(*, project_id: str, run_id: str | None, kind: EpisodeKind, key: str, title: str, facts: dict[str, Json],
             refs: tuple[str, ...], data_policy: str, created_at: datetime) -> Episode:
    return Episode(id=episode_id(project_id, run_id, kind, key), project_id=project_id, run_id=run_id, kind=kind, key=key,
                   title=title, facts=scrub(facts), summary=None, summary_status="skipped",
                   refs=tuple(scrub_text(r) for r in refs), data_policy=data_policy, created_at=created_at)


_INSERT = ("INSERT INTO core.memory_episodes (id, project_id, run_id, kind, key, title, facts, summary, summary_status, refs, "
           "data_policy, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (id) ")
_NOTHING = "DO NOTHING"
_RESUMMARISE = ("DO UPDATE SET title = excluded.title, facts = excluded.facts, refs = excluded.refs, "
                "created_at = excluded.created_at")


async def _insert(conn: AsyncConnection, ep: Episode) -> bool:
    sql = _INSERT + (_RESUMMARISE if ep.kind == "run_summary" else _NOTHING)
    cur = await conn.execute(sql, (ep.id, ep.project_id, ep.run_id, ep.kind, ep.key, ep.title, Jsonb(ep.facts), ep.summary,
                                       ep.summary_status, Jsonb(list(ep.refs)), ep.data_policy, ep.created_at))
    return cur.rowcount == 1


# --- the sweep (§8.4) -------------------------------------------------------------------------------------------------------

_ENDED = ("SELECT r.id FROM core.runs r WHERE r.status IN ('completed', 'failed', 'cancelled') AND NOT EXISTS "
          "(SELECT 1 FROM core.memory_episodes e WHERE e.run_id = r.id AND e.kind = 'run_summary' "
          "AND e.created_at >= coalesce(r.finished_at, e.created_at)) ORDER BY r.id")
_RUN = ("SELECT project_id, tier, status, title, request, data_policy, coalesce(finished_at, updated_at), "
        "(SELECT p.ir -> 'pins' -> 'cookbooks' FROM core.plan_revisions p WHERE p.run_id = r.id "
        "AND p.revision = r.current_revision) FROM core.runs r WHERE id = %s")
_EVENTS = ("SELECT seq, kind, data FROM core.events WHERE run_id = %s AND seq > 0 AND kind IN "
           "('step.completed', 'step.degraded', 'service.degraded', 'knowledge.conflict') ORDER BY seq")
_GATES = ("SELECT id, kind, step_id, decision, decided_by, decided_at FROM core.gates WHERE run_id = %s AND kind = ANY(%s) "
          "AND status NOT IN ('open', 'cancelled') ORDER BY decided_at, id")
_QUESTIONS = ("SELECT id, question, options, status, answer, answered_by, answered_at FROM core.questions WHERE run_id = %s "
              "AND status IN ('answered', 'defaulted') ORDER BY answered_at, id")


def _answer_text(options: list[dict[str, Json]], answer: Mapping[str, Json]) -> str:
    option, value = answer.get("option"), answer.get("value")
    if option is not None and options:
        return next((str(o.get("label", option)) for o in options if o.get("id") == option), str(option))
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


async def _run_episodes(conn: AsyncConnection, run_id: str) -> list[Episode]:
    row = await (await conn.execute(_RUN, (run_id,))).fetchone()
    if row is None:
        raise LibrarianError(f"run {run_id} has no row")
    project, tier, status, run_title, request, policy, ended_at, pinned = row
    common = {"project_id": project, "run_id": run_id, "data_policy": policy}
    out: list[Episode] = []
    for gate_id, kind, step_id, decision, decided_by, decided_at in await (await conn.execute(
            _GATES, (run_id, list(DECISION_GATES)))).fetchall():
        action, option = decision.get("action"), decision.get("option")
        facts = {"gate_kind": kind, "action": action, "decided_by": decided_by, "option": option, "step_id": step_id}
        out.append(_episode(**common, kind="decision", key=gate_id, facts=facts, refs=(gate_id,), created_at=decided_at,
                            title=_title(f"{kind} gate: {action}" + (f" {option}" if option is not None else ""))))
    for q_id, text, options, q_status, answer, answered_by, answered_at in await (await conn.execute(
            _QUESTIONS, (run_id,))).fetchall():
        facts = {"question": text, "answer": _answer_text(options, answer), "defaulted": q_status == "defaulted",
                 "answered_by": answered_by}
        out.append(_episode(**common, kind="owner_answer", key=q_id, facts=facts, refs=(), created_at=answered_at,
                            title=_title(text, q_id)))
    outputs: set[str] = set()
    degradations: set[str] = set()
    conflicts: dict[tuple[str, str], str] = {}
    for seq, kind, data in await (await conn.execute(_EVENTS, (run_id,))).fetchall():
        if "$blob" in data:
            raise LibrarianError(f"event {seq} ({kind}) of run {run_id} is offloaded to a blob; the sweep reads rows only")
        if kind == "step.completed":
            outputs.update(o["alias"] for o in data.get("outputs", ()))
        elif kind == "step.degraded":
            degradations.add(data["degradation"])
        elif kind == "service.degraded":
            degradations.add(data["reason"])
        else:
            conflicts[(data["bundle_id"], data["conflict_id"])] = data["status"]
    text = request.get("text") if isinstance(request, dict) else None
    facts = {"request": text, "tier": tier, "cookbooks": sorted({c[0] for c in pinned or ()}), "status": status,
             "outputs": sorted(outputs), "degradations": sorted(degradations),
             "open_conflicts": sum(1 for s in conflicts.values() if s == "open")}
    out.append(_episode(**common, kind="run_summary", key="summary", facts=facts, refs=tuple(sorted(outputs)),
                        created_at=ended_at, title=_title(run_title, text, run_id)))
    return out


async def sweep_once(pool: AsyncConnectionPool) -> tuple[str, ...]:
    """One pass: the ids of the ended runs whose episodes this pass wrote (the run summary last, in one transaction each)."""
    async with require_pool(pool).connection() as conn:
        ended = [r for (r,) in await (await conn.execute(_ENDED)).fetchall()]
    done: list[str] = []
    for run_id in ended:
        try:
            async with pool.connection() as conn, conn.transaction():
                episodes_ = await _run_episodes(conn, run_id)
                for ep in episodes_:
                    await _insert(conn, ep)
        except Exception:  # noqa: BLE001 - one run's failure never blocks the others; logged at error, retried next pass
            log.exception("librarian_sweep_failed run=%s", run_id)
            continue
        done.append(run_id)
    return tuple(done)


async def sweep_loop(pool: AsyncConnectionPool) -> None:
    """``serve``'s task: ``sweep_once`` every ``LIBRARIAN_POLL_S`` until cancelled; a failed pass is logged and retried."""
    require_pool(pool)
    while True:
        try:
            await sweep_once(pool)
        except Exception:  # noqa: BLE001 - the loop outlives one failed pass; the failure is logged at error
            log.exception("librarian_pass_failed")
        await asyncio.sleep(LIBRARIAN_POLL_S)


# --- reading (§8.3) ---------------------------------------------------------------------------------------------------------

_SEARCH = ("SELECT e.id, e.kind, e.key, e.title, e.summary, e.facts, e.refs, e.created_at "
           "FROM core.memory_episodes e JOIN core.projects p ON p.id = e.project_id "
           "CROSS JOIN websearch_to_tsquery('simple', %(q)s) AS query "
           "WHERE e.search @@ query AND e.kind = ANY(%(kinds)s) AND ((e.project_id = %(project)s AND "
           "(%(policy)s = 'local_only' OR e.data_policy IN ('cloud_ok', %(policy)s))) OR "
           "(%(policy)s = 'cloud_ok' AND e.data_policy = 'cloud_ok' AND p.data_policy = 'cloud_ok')) "
           "ORDER BY ts_rank(e.search, query) DESC, e.created_at DESC, e.id LIMIT %(limit)s")


async def search(conn: AsyncConnection, *, project_id: str, data_policy: DataPolicy, args: SearchArgs) -> dict[str, Json]:
    """§8.3's query: ``project_id``'s episodes no stricter than ``data_policy``, and the three-policy rule for other projects."""
    retrieved_at = (await (await conn.execute("SELECT now()")).fetchone())[0]
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(_SEARCH, {"q": args.q, "kinds": list(args.kinds), "project": project_id, "policy": data_policy,
                                    "limit": args.limit})
        hits = [{**r, "created_at": r["created_at"].isoformat()} for r in await cur.fetchall()]
    return {"retrieved_at": retrieved_at.isoformat(), "episodes": hits}


def _text(data: Mapping[str, Json]) -> str:
    hits = data["episodes"]
    if not hits:
        return "No episode of project memory matched."
    return "\n\n".join(f"[{n}] {h['kind']} {h['key']} ({h['created_at']}): {h['title']}\n"
                       f"{json.dumps(h['facts'], ensure_ascii=False, sort_keys=True)}" for n, h in enumerate(hits, 1))


def owner_item(hit: Mapping[str, Json], *, item_id: str, retrieved_at: datetime | str) -> EvidenceItem | None:
    """The ``owner`` evidence item a ``memory.search`` hit is, or None when it is never evidence (M6-D32; §8.3)."""
    facts = hit["facts"]
    if hit["kind"] == "owner_answer" and facts.get("defaulted") is False:
        quote, answered_by = facts.get("answer"), facts.get("answered_by")
    elif hit["kind"] == "decision" and str(facts.get("decided_by", "")).startswith("owner:"):
        quote, answered_by = facts.get("option"), facts.get("decided_by")
    else:
        return None
    if not isinstance(quote, str) or not 1 <= len(quote) <= QUOTE_MAX:
        return None
    at = datetime.fromisoformat(retrieved_at) if isinstance(retrieved_at, str) else retrieved_at
    created = hit["created_at"]
    created = datetime.fromisoformat(created) if isinstance(created, str) else created
    return EvidenceItem(id=item_id, source_kind="owner", locator={"question_id": hit["key"], "answered_by": answered_by},
                        provenance="owner", quote=quote, quote_verified=True,
                        credibility=credibility({"source_kind": "owner", "provenance": "owner"}, "owner_context"),
                        retrieved_at=at, content_sha256=hashlib.sha256(quote.encode("utf-8")).hexdigest(),
                        flags=("stale",) if at - created > STALE_AFTER else ())


_COLUMNS = ("SELECT id, project_id, run_id, kind, key, title, facts, summary, summary_status, refs, data_policy, created_at "
            "FROM core.memory_episodes WHERE project_id = %s")


async def _read(conn: AsyncConnection, sql: str, project_id: str) -> tuple[Episode, ...]:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, (project_id,))
        return tuple(Episode.model_validate({**r, "refs": tuple(r["refs"])}) for r in await cur.fetchall())


async def episodes(project_id: str, *, conn: AsyncConnection) -> tuple[Episode, ...]:
    """The memory tab: every episode of the project, newest first."""
    return await _read(conn, _COLUMNS + " ORDER BY created_at DESC, id DESC", project_id)


async def decisions(project_id: str, *, conn: AsyncConnection) -> tuple[Episode, ...]:
    """The decisions log: the project's gate decisions and owner answers in time order."""
    return await _read(conn, _COLUMNS + " AND kind IN ('decision', 'owner_answer') ORDER BY created_at, id", project_id)


# --- registration -----------------------------------------------------------------------------------------------------------


def register(*, gate: NoetrixGate | None = None, pool: AsyncConnectionPool | None = None) -> None:
    """Registers ``memory.search`` when missing (§8.3)."""
    if tool_registry.implementation("memory.search") is not None:
        return

    async def run(call: tool_registry.ToolCall) -> tool_registry.ToolOutput:
        run_ = call.ctx.run
        async with require_pool(pool).connection() as conn:
            data = await search(conn, project_id=run_.project_id, data_policy=run_.data_policy, args=call.args)
        return tool_registry.ToolOutput(text=_text(data), data=data)

    tool_registry.register(tool_registry.ToolImpl("memory.search", SearchArgs, run))


_ALIAS = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}/" + RUN_ID.strip("^$")
                    + r"/(_run|[a-z][a-z0-9_]*(\.[a-z0-9_]+)+)/[a-z][a-z0-9_]*$")
_IDENTITY = re.compile(r"^([a-z0-9][a-z0-9-]{1,39})/sha256/([0-9a-f]{64})$")


async def _ref_run(conn: AsyncConnection, project: str, ref: str) -> tuple[str, str, str | None] | None:
    """``(run id, refs entry, sha256 of an identity else None)`` of a pin's ref in ``project``, or None when the project has no
    such artifact or run."""
    if re.fullmatch(RUN_ID, ref):
        row = await (await conn.execute("SELECT id FROM core.runs WHERE id = %s AND project_id = %s", (ref, project))).fetchone()
        return None if row is None else (row[0], ref, None)
    if found := _IDENTITY.fullmatch(ref):
        if found.group(1) != project:
            return None
        row = await (await conn.execute("SELECT run_id FROM core.artifacts WHERE project_id = %s AND sha256 = %s "
                                        "ORDER BY bound_at DESC, alias LIMIT 1", (project, found.group(2)))).fetchone()
        return None if row is None else (row[0], "art://" + ref, found.group(2))
    if _ALIAS.fullmatch(ref):
        row = await (await conn.execute("SELECT run_id FROM core.artifacts WHERE alias = %s AND project_id = %s",
                                        ("art://" + ref, project))).fetchone()
        return None if row is None else (row[0], "art://" + ref, None)
    return None


async def _pin_memory(ctx: PumpContext, conn: AsyncConnection, row: CommandRow) -> Applied:
    cmd = PinMemory.model_validate(row.payload)
    pinned_by = event_actor(row.actor)
    project = await (await conn.execute("SELECT now() FROM core.projects WHERE id = %s",
                                        (cmd.project,))).fetchone()
    found = None if project is None else await _ref_run(conn, cmd.project, cmd.ref)
    if found is None:
        return Applied(CommandResult(ok=False, code="not_found", message="No such artifact or run in this project."))
    run_id, ref_uri, sha = found
    policy = await effective_policy(conn, project_id=cmd.project, run_id=run_id, sha256=sha)   # A5.4
    key = pin_key(cmd.ref)
    if await (await conn.execute("SELECT 1 FROM core.memory_episodes WHERE project_id = %s AND kind = 'pin' AND key = %s",
                                 (cmd.project, key))).fetchone():
        return Applied(CommandResult(ok=True, code="already", message="Already pinned.", run_id=run_id))
    ep = _episode(project_id=cmd.project, run_id=run_id, kind="pin", key=key, title=_title(cmd.note, cmd.ref),
                  facts={"ref": cmd.ref, "note": cmd.note, "pinned_by": pinned_by}, refs=(ref_uri,), data_policy=policy,
                  created_at=project[0])
    if await _insert(conn, ep):
        return Applied(CommandResult(ok=True, code="applied", message="Pinned to project memory.", run_id=run_id))
    return Applied(CommandResult(ok=True, code="already", message="Already pinned.", run_id=run_id))


def register_commands(*, pool: AsyncConnectionPool) -> None:
    """Registers the ``pin_memory`` handler when missing (M6-D40). It writes on the pump's connection."""
    if commands.handler_for("pin_memory") is None:
        commands.register_handler("pin_memory", _pin_memory, PinMemory)
