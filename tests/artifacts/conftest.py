import pytest

from ds_agents.artifacts.cas import LocalCas


@pytest.fixture(autouse=True)
def _outside_synced_folders(monkeypatch):
    """A developer's OneDrive variables must not make tmp_path look synced; a test that wants a provider sets its own."""
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def cas(tmp_path) -> LocalCas:
    return LocalCas(tmp_path / "cas")


@pytest.fixture
def lake_root(tmp_path):
    return tmp_path / "projects"


@pytest.fixture
def store(cas, lake_root):
    # imported here, so that the CAS tests need no database driver
    from ds_agents.artifacts.store import LocalStore

    return LocalStore(cas, lake_root=lake_root)


@pytest.fixture
async def run(pg_conn) -> str:
    """The project `demo` and a running run of it, committed, in a fresh migrated database."""
    from tests.artifacts.db_support import seed_run

    return await seed_run(pg_conn)
