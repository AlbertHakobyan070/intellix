"""Plan loading, DAG validation, and sync of the shipped files with docs/contracts/M0.md."""
import re
from pathlib import Path

import pytest
import yaml
from harness import db
from harness.plan import Plan, load_plan
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[4]
CONTRACT = (ROOT / "docs" / "contracts" / "M0.md").read_text(encoding="utf-8")


def _block(section_marker: str, lang: str) -> str:
    after = CONTRACT[CONTRACT.index(section_marker):]
    return re.search(rf"```{lang}\n(.*?)```", after, re.S).group(1)


def _step(id_, needs=(), **body):
    body = body or {"calls": [{"kind": "tool", "latency_s": 1}]}
    return {"id": id_, "name": id_, "needs": list(needs), **body}


def _plan(*steps):
    return {"plan_id": "p", "gate_timeout_s": 10, "steps": list(steps)}


def test_shipped_plan_matches_contract_section_4_verbatim():
    assert yaml.safe_load((ROOT / "prototypes/bakeoff/plan.yaml").read_text(encoding="utf-8")) == \
        yaml.safe_load(_block("## 4. The bake-off plan", "yaml"))


def test_shipped_plan_has_the_two_branches():
    plan = load_plan()
    assert [s.id for s in plan.steps] == ["s1", "s2", "s3", "s4", "s5", "s6", "s7"]
    assert plan.step("s4").gate.branch == "A" and plan.step("s7").effect.effect_key == "publish:{run_id}"
    assert plan.step("s6").needs == ["s4", "s5"]


def test_ddl_matches_contract_section_5_4_verbatim():
    def norm(sql):
        return re.sub(r"\s+", " ", sql).strip()

    assert norm(db.DDL) == norm(_block("### 5.4 SQL DDL", "sql"))


def test_compose_overlay_has_the_runner_service():
    compose = yaml.safe_load((ROOT / "prototypes/bakeoff/compose.bakeoff.yaml").read_text(encoding="utf-8"))
    svc = compose["services"]["bakeoff-runner"]
    assert svc["image"].startswith("python:3.12-slim")
    assert svc["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert svc["networks"] == ["dsa_core"] and svc["working_dir"] == "/work"
    assert all(v.endswith(":ro") for v in svc["volumes"] if "bakeoff-results" not in v)
    assert any(v.startswith("./var/bakeoff-results:") for v in svc["volumes"]) and ".:/work" not in svc["volumes"]
    assert "DSA_BAKEOFF_DB_URL" in svc["environment"]
    assert [k for k in svc["environment"] if "PASSWORD" in k or "TOKEN" in k or "KEY" in k] == []


@pytest.mark.parametrize("body", [
    {},                                                                                   # none of calls/gate/effect
    {"calls": [{"kind": "tool", "latency_s": 1}],
     "gate": {"kind": "approve_l3", "branch": "A", "default_on_timeout": "reject"}},      # calls + gate
    {"gate": {"kind": "approve_l3", "branch": "A", "default_on_timeout": "reject"},
     "effect": {"kind": "outbox", "level": "L3", "effect_key": "k"}},                     # gate + effect
])
def test_exactly_one_of_calls_gate_effect(body):
    step = {"id": "a", "name": "a", "needs": [], **body}
    with pytest.raises(ValidationError, match="exactly one of calls/gate/effect"):
        Plan.model_validate(_plan(step))


@pytest.mark.parametrize("steps, msg", [
    ([_step("a"), _step("a")], "duplicate"),
    ([_step("a", ["zz"])], "unknown"),
    ([_step("a", ["b"]), _step("b", ["a"])], "cycle"),
    ([_step("a", ["a"])], "cycle"),
])
def test_dag_validation(steps, msg):
    with pytest.raises(ValidationError, match=msg):
        Plan.model_validate(_plan(*steps))


def test_bad_enum_values_are_rejected():
    with pytest.raises(ValidationError):
        Plan.model_validate(_plan(_step("a", calls=[{"kind": "db", "latency_s": 1}])))


def test_load_plan_from_a_path(tmp_path):
    p = tmp_path / "p.yaml"
    p.write_text(yaml.safe_dump(_plan(_step("a"), _step("b", ["a"]))), encoding="utf-8")
    assert [s.id for s in load_plan(p).steps] == ["a", "b"]
    p.write_text(yaml.safe_dump(_plan(_step("a", ["b"]), _step("b", ["a"]))), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_plan(p)
