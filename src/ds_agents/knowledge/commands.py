"""M6's command handlers (docs/contracts/M6.md §3.4, M6-D34; M6-2b implements ``resolve_conflict``).

``ResolveConflict`` is the command's payload model (schema ``resolve_conflict``). ``register(pool=...)`` is a no-op until M6-2b:
``resolve_conflict`` is not in ``engine/commands.py``'s ``KINDS`` until W0k-b adds it, and ``register_handler`` refuses a kind
it does not hold. A handler gets its connection from the command pump, so the pool is only for what it cannot read through that.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from pydantic import Field

from ds_agents.plan.ir import Frozen, RunIdStr, Sha256Str

if TYPE_CHECKING:
    from psycopg_pool import AsyncConnectionPool


class ResolveConflict(Frozen):               # resolve_conflict.v1.json
    run_id: RunIdStr
    bundle_sha256: Sha256Str
    conflict_id: Annotated[str, Field(min_length=1, max_length=128)]
    winner: Annotated[str, Field(pattern=r"^(nx|ar|wb|af|cp|ow|mk)[0-9]{3}$")]     # an item of the conflict (the handler checks)


def register(*, pool: AsyncConnectionPool) -> None:
    """Registers the ``resolve_conflict`` handler (M6-2b). A no-op until then."""
