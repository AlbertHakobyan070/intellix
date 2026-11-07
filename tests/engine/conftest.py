"""Fixtures of the substrate tests: `h`, a harness over the implementation named by an indirect parameter ("fake", or
"reconciler" on a fresh migrated database); `rh`, a reconciler harness with a claimed-capable substrate `sub` (worker-a) for the
cases only the reconciler has; and `env`, the same harness with no `sub`, for tests that start real `Worker`s."""
import pytest

from tests.engine.support import Env, FakeHarness


@pytest.fixture
async def h(request):
    if request.param == "fake":
        harness = FakeHarness()
    else:
        harness = Env(request.getfixturevalue("pg_dsn"))
        await harness.start()
    try:
        yield harness
    finally:
        await harness.close()


@pytest.fixture
async def rh(pg_dsn):
    harness = Env(pg_dsn)
    await harness.start()
    try:
        yield harness
    finally:
        await harness.close()


@pytest.fixture
async def env(pg_dsn):
    harness = Env(pg_dsn)
    try:
        yield harness
    finally:
        await harness.close()
