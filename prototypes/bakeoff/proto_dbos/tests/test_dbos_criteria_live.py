"""Live (needs the Linux runner container, Postgres and DBOS): runs the criteria through the real runner at a small time scale.

    docker compose -f compose.yaml -f prototypes/bakeoff/compose.bakeoff.yaml run --rm --entrypoint sh bakeoff-runner -c \
        "pip install -q uv && uv pip install --system -q -e '.[dev,bakeoff,bakeoff-dbos]' &&"
        " python -m pytest -m live -q prototypes/bakeoff/proto_dbos"
"""

import json
import os

import pytest
from harness import run

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.name == "nt", reason="the DBOS live criteria need the Linux runner container"),
]


def _run(tmp_path, criteria: str, scale: float):
    if "DSA_BAKEOFF_DB_URL" not in os.environ:
        pytest.fail("DSA_BAKEOFF_DB_URL is not set: the live criteria cannot run (a skip would read as green)")
    out = tmp_path / "dbos.json"
    assert run.main(["--proto", "dbos", "--criteria", criteria, "--time-scale", str(scale), "--out", str(out)]) == 0
    return {c["id"]: c for c in json.loads(out.read_text())["criteria"]}


def test_criteria_1_to_6_and_8_to_11_pass(tmp_path):
    res = _run(tmp_path, "1,2,3,4,5,6,8,9,10,11", 0.05)
    assert {i: res[i]["status"] for i in res if res[i]["status"] != "n/a"} == {
        i: "pass" for i in (1, 2, 3, 4, 5, 6, 8, 9, 10, 11)
    }, res


def test_criterion_7_at_a_scaled_overnight_timer(tmp_path):
    c = _run(tmp_path, "7", 0.0005)[7]
    assert c["status"] == "fail", c["evidence"]  # contract §6: no pass without the real 86400 s leg
    assert c["measurements"]["timer"] == "shortened 86400→30"
