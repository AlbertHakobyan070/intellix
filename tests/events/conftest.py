import pytest

from tests.events.support import Cluster, MemoryBlobs, seed_run


@pytest.fixture(autouse=True)
def _outside_synced_folders(monkeypatch):
    """A developer's OneDrive variables must not make tmp_path look synced; a test that wants a provider sets its own."""
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def blobs() -> MemoryBlobs:
    return MemoryBlobs()


@pytest.fixture
async def run(pg_conn) -> str:
    """The project `demo` and a running T2 run of it, committed, in a fresh migrated database."""
    return await seed_run(pg_conn)


@pytest.fixture
def blob_store(blobs):
    """The blob store the cluster's substrates use (a module may override it with a real one)."""
    return blobs


@pytest.fixture
async def cluster(pg_dsn, blob_store):
    cluster = Cluster(pg_dsn, blob_store)
    try:
        yield cluster
    finally:
        await cluster.close()
