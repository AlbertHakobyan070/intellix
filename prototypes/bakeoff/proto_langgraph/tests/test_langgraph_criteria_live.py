"""Live: shared criteria 3, 5 and 6 against the LangGraph adapter at time_scale 0.01 with real worker processes.

Needs Linux (kill -9), Postgres and `.[bakeoff,bakeoff-langgraph]`: run inside the bakeoff-runner container with
DSA_BAKEOFF_DB_URL set (an admin URL) and `-m live`. Criteria 1, 2 and 4 wait for the 900 s call; they run in the full
`python -m harness.run --proto langgraph` instead.
"""
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

pytestmark = [pytest.mark.live, pytest.mark.skipif(sys.platform == "win32", reason="kill points need Linux")]
pytest.importorskip("langgraph.checkpoint.postgres", exc_type=ImportError)  # psycopg without libpq raises ImportError

from harness import db  # noqa: E402
from harness.adapter import Ctx  # noqa: E402
from harness.criteria import SHARED  # noqa: E402
from harness.plan import load_plan  # noqa: E402
from harness.recorder import PgRecorder  # noqa: E402
from harness.run import ProcWorker  # noqa: E402
from proto_langgraph.adapter import ADAPTER  # noqa: E402

SCALE = 0.01


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    admin = os.environ.get("DSA_BAKEOFF_DB_URL")
    if not admin:
        pytest.fail("DSA_BAKEOFF_DB_URL is not set; live tests need the compose postgres")
    url, sys_url = db.reset(admin)
    art = tmp_path_factory.mktemp("art")
    e = {"BAKEOFF_DB_URL": url, "BAKEOFF_DBOS_SYS_URL": sys_url, "BAKEOFF_TIME_SCALE": str(SCALE), "BAKEOFF_ART_DIR": str(art)}
    ADAPTER.setup(e)
    return e


def _ctx(env, cid):
    art = Path(env["BAKEOFF_ART_DIR"])
    rec = PgRecorder(env["BAKEOFF_DB_URL"], art)
    ids = iter(range(1, 100))

    def spawn(kill_at):
        wid = f"w{next(ids)}"
        proc = subprocess.Popen(ADAPTER.worker_argv(), env={**os.environ, **env, "BAKEOFF_WORKER_ID": wid,
                                                            "BAKEOFF_KILL_AT": kill_at})
        return ProcWorker(proc, wid, rec)

    return Ctx(ADAPTER, load_plan(), f"lg-live-c{cid}-{uuid.uuid4().hex[:6]}", art, SCALE, rec, spawn)


@pytest.mark.parametrize("cid", [3, 5, 6])
def test_shared_criterion_passes(env, cid):
    res = SHARED[cid](_ctx(env, cid))
    assert res.status == "pass", res.evidence
