"""The librarian: episodes, memory search, the sweep (docs/contracts/M6.md §8; M6-7 implements the behaviour).

Real here (W0k-a): ``Episode`` (schema ``episode``), ``PinMemory`` (``pin_memory``), ``episode_id`` and ``pin_key``. An episode
always has its structured ``facts`` and, in M6, no summary (M6-D43): ``summary`` and ``summary_status`` agree as 0061's CHECK
has them.
Stubs: ``sweep_loop`` (started by ``serve``, never by ``knowledge.setup``), ``episodes``, ``decisions``, and the two registrars
(``memory.search``; the ``pin_memory`` handler), which register nothing.
"""
from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from ds_agents.knowledge import NotBuilt
from ds_agents.plan.canonical import digest
from ds_agents.plan.ir import DataPolicy, Frozen, Json, ProjectIdStr, RunIdStr

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool

    from ds_agents.knowledge.noetrix import NoetrixGate

TOOLS: tuple[str, ...] = ("memory.search",)
LIBRARIAN_POLL_S = 30
EpisodeKind = Literal["run_summary", "decision", "owner_answer", "pin"]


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
    data_policy: DataPolicy                  # the run's, copied; memory.search also reads the project's current one (§8.3)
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


def episode_id(project_id: str, run_id: str | None, kind: str, key: str) -> str:
    return "ep_" + digest([project_id, run_id, kind, key])[:26]


def pin_key(ref: str) -> str:
    """A pin's key: ``sha256(ref)`` (§8.1)."""
    return hashlib.sha256(ref.encode("utf-8")).hexdigest()


async def sweep_loop(pool: AsyncConnectionPool) -> None:
    raise NotBuilt("librarian.sweep_loop", "M6-7")


async def episodes(project_id: str) -> tuple[Episode, ...]:
    raise NotBuilt("librarian.episodes", "M6-7")


async def decisions(project_id: str) -> tuple[Episode, ...]:
    raise NotBuilt("librarian.decisions", "M6-7")


def register(*, gate: NoetrixGate | None = None, pool: AsyncConnectionPool | None = None) -> None:
    """Registers ``memory.search`` when missing (M6-7; §8.3). A no-op until then."""


def register_commands(*, pool: AsyncConnectionPool) -> None:
    """Registers the ``pin_memory`` handler (M6-7). A no-op until then."""
