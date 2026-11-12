"""Live (the Linux runner container, Postgres): the reconciler criteria through the real runner at a small time scale.

DSA_BAKEOFF_DB_URL must be a CREATEDB-only role's URL (harness.db.require_createdb_only; review M0 #26), host as seen
from the container; see prototypes/bakeoff/compose.bakeoff.yaml for the role. About 10 minutes:

    docker compose -f compose.yaml -f prototypes/bakeoff/compose.bakeoff.yaml run --rm bakeoff-runner \
        python -m pytest -m live -q -p no:cacheprovider prototypes/bakeoff/proto_reconciler
"""
import json
import os

import pytest
from harness import run

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.name == "nt", reason="kill points need Linux (the runner container)"),
]


def _run(tmp_path, criteria: str, scale: float) -> dict:
    if "DSA_BAKEOFF_DB_URL" not in os.environ:
        pytest.fail("DSA_BAKEOFF_DB_URL is not set: the live criteria cannot run (a skip would read as green)")
    out = tmp_path / "reconciler.json"
    assert run.main(["--proto", "reconciler", "--criteria", criteria, "--time-scale", str(scale), "--out", str(out)]) == 0
    return {c["id"]: c for c in json.loads(out.read_text(encoding="utf-8"))["criteria"]}


def test_criteria_1_to_6_8_9_11_pass(tmp_path):
    res = _run(tmp_path, "1,2,3,4,5,6,8,9,11", 0.05)
    assert {i: c["status"] for i, c in res.items() if c["status"] != "n/a"} == \
        {i: "pass" for i in (1, 2, 3, 4, 5, 6, 8, 9, 11)}, {i: c["evidence"] for i, c in res.items()}
    assert res[10]["status"] == "n/a" and "lease-kill fence" in res[6]["evidence"]


def test_criterion_7_cannot_pass_with_a_scaled_overnight_timer(tmp_path):
    c = _run(tmp_path, "7", 0.0005)[7]
    assert c["status"] == "fail", c["evidence"]   # contract §6: no pass without the real 86400 s leg
    assert c["measurements"]["timer"] == "shortened 86400→30"
    assert "approve: gate survived SIGKILL" in c["evidence"] and c["measurements"]["approve_effects"] == 1
