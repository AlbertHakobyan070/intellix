"""The studio service as the api runs it (M7-8; M7-9's `setup`): every connection it opens is under `SET ROLE dsa_api`
(tests/db/test_0070.py's `as_role` pattern, applied to the service's own `connect`), on the migrated clone. It folds a run,
serves a snapshot and a poll, and reads the run's plan revisions with the api's grants alone (0004_roles_grants.sql)."""
from __future__ import annotations

import pytest

from ds_agents.db import pool
from ds_agents.studio import projector as p
from ds_agents.studio import service as svc
from tests.studio import scenarios as sc
from tests.studio.test_service import ALL, WAIT, Clock, bare, load, seed, texts


@pytest.fixture()
def as_api(monkeypatch):
    """The service's connections run `SET ROLE dsa_api` before it uses them (the loop's reconnect too)."""
    roles: list[str] = []

    async def connect(conninfo: str, **kw):
        conn = await pool.connect(conninfo, **kw)
        await conn.execute("SET ROLE dsa_api")
        cur = await conn.execute("SELECT current_user")
        roles.append((await cur.fetchone())[0])
        return conn

    monkeypatch.setattr(svc, "connect", connect)
    return roles


async def test_the_service_under_dsa_api_folds_a_run_serves_a_snapshot_and_a_poll_and_reads_plan_revisions(pg_dsn, as_api):
    s = sc.SCENARIOS["t1_step"]
    admin = await pool.connect(pg_dsn, autocommit=True)
    service = svc.StudioService(pg_dsn, monotonic=Clock())
    try:
        await seed(admin, s)
        upto = next(i for i, e in enumerate(s.events, 1) if e.kind == "step.progress")
        await load(admin, s, upto - 1)
        await service.open()
        assert as_api == ["dsa_api"]
        first = service.snapshot(ALL)
        assert [chip.run_id for chip in first.runs] == [sc.RUN_A] and service.plans == s.plans     # core.plan_revisions read
        assert service.state.last_seq(sc.RUN_A) == upto - 1
        await load(admin, s, upto, upto - 1)                                 # the note, with its notification
        await service.turn(WAIT)
        poll = service.poll(ALL, first.cursor)
        assert poll.snapshot is None and "running a cell" in texts(poll.deltas)
        assert bare(service.snapshot(ALL)) == p.project(s.events[:upto], service.plans, service.snapshot(ALL).at, ALL)
        assert service.healthy and service.counters()["studio_plans_unreadable"] == 0
    finally:
        await service.close()
        await admin.close()
