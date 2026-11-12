"""Fixtures of M4-8's red team. Every one fails loudly (``pytest.fail``, never a skip) when the check stack is not there.

Run (the lead, after the owner's A9 and with the check stack up, M4a §12):
``DSA_STACK=dsa-m4a-check DSA_SANDBOXD_URL=<sandboxd> DSA_SANDBOXD_TOKEN=<token> DSA_DB_ADMIN_URL=<the check stack's Postgres> uv run pytest -m live tests/security``
Add ``--junitxml=<path>`` to record ``RLIMIT_NOFILE`` and the admission figures as properties (a passing run also shows them in
pytest's warnings summary). sandboxd has no published port in M4a: ``DSA_SANDBOXD_URL`` must be reachable from this host (a published
override port on the check project); the in-network port is read from sandboxd's container env. The two disk-stop cells read
sandboxd's log with ``docker logs`` to prove the watcher (not the idle reaper) ended the kernel.
The check stack's ``DSA_SANDBOX_REAP_EVERY_S`` (at least 300 s, exported here) and ``DSA_SANDBOX_WORK_QUOTA_BYTES`` (at least 3.5 GiB
for the 3 GiB cell; below ``VM free - floor`` for the quota phase, above it for the floor phase: see test_a8_disk.py), plus, for the
cells that need them: ``DSA_M4A_DNS_ZONE`` and ``DSA_M4A_DNS_LOG`` (the DNS cell), and the check stack's
``DSA_SANDBOX_DISK_FLOOR_GIB`` set just below the VM's free space (the floor cell).
Project ids are recycled over a small pool (support.POOL_SIZE): a run makes at most 16 project networks. Restart sandboxd
between runs (it removes stale project networks at startup, M4a 3.5).
"""
# ruff: noqa: E501
from __future__ import annotations

import itertools
import os
from collections.abc import Iterator

import pytest

from ds_agents.config import paths
from tests.security.support import Api, Project, StackEnv, StackNotConfigured, load_env, pool_project_id


@pytest.fixture(scope="session")
def env() -> StackEnv:
    try:
        return load_env(os.environ, paths().images / "images.v1.json")
    except StackNotConfigured as error:
        pytest.fail(str(error), pytrace=False)


@pytest.fixture(scope="session")
def api(env: StackEnv) -> Iterator[Api]:
    client = Api(env)
    try:
        health = client.health()
    except StackNotConfigured as error:
        client.close()
        pytest.fail(str(error), pytrace=False)
    if health.stack != env.stack:
        client.close()
        pytest.fail(f"sandboxd reports stack {health.stack!r}, not {env.stack!r}: refusing to run a red team against it", pytrace=False)
    if health.host_unpatched or not health.docker:
        client.close()
        pytest.fail(f"the stack is not usable (host_unpatched={health.host_unpatched}, docker={health.docker}); finish A9 first",
                    pytrace=False)
    yield client
    client.close()


_counter = itertools.count()


@pytest.fixture
def project(env: StackEnv, api: Api) -> Iterator[Project]:
    p = Project(env, api, pool_project_id(next(_counter), "a"))
    yield p
    p.cleanup()


@pytest.fixture
def second_project(env: StackEnv, api: Api) -> Iterator[Project]:
    p = Project(env, api, pool_project_id(next(_counter), "b"))
    yield p
    p.cleanup()
