"""Fixtures of the substrate tests: `h`, a harness over the implementation named by an indirect parameter ("fake", or
"reconciler" on a fresh migrated database), and `rh`, a reconciler harness for the cases only the reconciler has."""
import pytest

from tests.engine.support import FakeHarness, ReconcilerHarness


@pytest.fixture
async def h(request):
    if request.param == "fake":
        harness = FakeHarness()
    else:
        harness = ReconcilerHarness(request.getfixturevalue("pg_dsn"))
        await harness.start()
    try:
        yield harness
    finally:
        await harness.close()


@pytest.fixture
async def rh(pg_dsn):
    harness = ReconcilerHarness(pg_dsn)
    await harness.start()
    try:
        yield harness
    finally:
        await harness.close()
