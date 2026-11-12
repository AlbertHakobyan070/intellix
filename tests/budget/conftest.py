import pytest

from ds_agents.budget.pg_ledger import PgLedger
from tests.budget.support import seed_run


@pytest.fixture
def ledger() -> PgLedger:
    return PgLedger()


@pytest.fixture
async def run(pg_conn) -> str:
    """A running T2 run with no budget of its own (the tier defaults apply), in a fresh migrated database."""
    return await seed_run(pg_conn)
