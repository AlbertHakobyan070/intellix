"""M5-8: the task model reads every task file, the generated schema, the frozen split and its golden, the held-out list
(docs/contracts/M5b.md 8.1, 8.2 and Revision 13 C2). Hermetic: files only."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.bench import models as m

ROOT = Path(__file__).resolve().parents[2]
TASKS = ROOT / "bench" / "tasks"
SPLIT_GOLDEN = Path(__file__).parent / "split_golden.json"


def _trap(name: str) -> dict:
    return m.read_yaml(TASKS / "traps" / name)


@pytest.mark.parametrize("path", sorted(TASKS.glob("*/*.yaml")), ids=lambda p: p.name)
def test_bench_task_reads_every_task_file(path: Path) -> None:
    assert m.load_task(path).suite == path.parent.name


def test_every_task_file_is_found_and_the_trap_and_workflow_suites_are_not_empty() -> None:
    tasks = m.load_tasks(TASKS)
    assert {t.suite for t in tasks.values()} == {"traps", "workflow"}
    assert len([t for t in tasks.values() if t.suite == "traps"]) == len(list((TASKS / "traps").glob("trap_*.yaml")))


def test_a_trap_outcome_reads_class_and_dumps_it_by_alias() -> None:
    task = m.load_task(TASKS / "traps" / "trap_03.yaml")
    assert task.twin is not None and task.twin.class_ == "retry"
    assert task.model_dump(mode="json", by_alias=True)["twin"] == {"status": "fail", "class": "retry"}


def test_a_trap_needs_its_scoring_keys_and_another_suite_may_not_carry_them() -> None:
    raw = _trap("trap_01.yaml")
    for key in ("cookbook", "step", "check", "plant", "positive"):
        with pytest.raises(ValidationError, match=key):
            m.BenchTask.model_validate({k: v for k, v in raw.items() if k != key})
    with pytest.raises(ValidationError, match="patch"):
        m.BenchTask.model_validate({**raw, "patch": {"step": "profile", "set": {"args.x": 1}}})
    with pytest.raises(ValidationError, match="patch"):
        m.BenchTask.model_validate({**_trap("trap_16.yaml"), "patch": None})
    with pytest.raises(ValidationError, match="rule_id"):
        m.BenchTask.model_validate({k: v for k, v in _trap("trap_15.yaml").items() if k != "rule_id"})
    wf = {k: v for k, v in raw.items() if k in m.EVALUATION_KEYS} | {"suite": "workflow", "id": "wf.x"}
    m.BenchTask.model_validate(wf)
    with pytest.raises(ValidationError, match="suite traps"):
        m.BenchTask.model_validate({**wf, "check": "stat.srm"})


def test_an_unknown_key_is_refused() -> None:
    with pytest.raises(ValidationError):
        m.BenchTask.model_validate({**_trap("trap_01.yaml"), "surprise": 1})
    with pytest.raises(m.BenchSetupError, match="task_invalid"):
        m.load_task(_write(Path(os.environ.get("TMP", ".")), "bad.yaml", "id: x\n"))


def _write(directory: Path, name: str, text: str) -> Path:
    path = directory / f"_bench_{os.getpid()}_{name}"
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def test_the_schema_file_is_the_models_generated_text() -> None:
    path = ROOT / "contracts" / "schemas" / "bench_task.v1.json"
    expected = (json.dumps(m.BenchTask.model_json_schema(), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


# --- the split (8.2, frozen) ---------------------------------------------------------------------------------------------------


def _golden_ids() -> list[str]:
    ids = sorted(m.load_tasks(TASKS))
    return ids + [f"trap_{n:02d}" for n in range(1, 23)] + ["wf.ab_conversion_lift_01", "wf.ab_conversion_lift_02"]


def test_the_split_golden() -> None:
    got = {i: m.split(i) for i in _golden_ids()}
    text = json.dumps(got, indent=1, sort_keys=True) + "\n"
    if os.environ.get("DSA_WRITE_GOLDENS") == "1":
        SPLIT_GOLDEN.write_text(text, encoding="utf-8", newline="\n")
    assert SPLIT_GOLDEN.read_bytes().replace(b"\r\n", b"\n") == text.encode()


def test_the_split_is_the_frozen_hash() -> None:
    # M5b section 13 item 10 and Revision 3: over trap_01..trap_22 the function selects these nine
    assert [n for n in range(1, 23) if m.split(f"trap_{n:02d}") == "test"] == [2, 5, 6, 8, 10, 13, 15, 19, 21]
    assert m.split("wf.ab_conversion_lift_01") == "dev" and m.split("wf.ab_conversion_lift_02") == "test"


def test_every_workflow_task_on_disk_is_in_the_dev_split() -> None:
    for task in m.load_tasks(TASKS).values():
        if task.suite == "workflow":
            assert m.split(task.id) == "dev", task.id


# --- the held-out traps -----------------------------------------------------------------------------------------------------


def test_held_out_reads_five_trap_numbers_and_refuses_anything_else(tmp_path: Path) -> None:
    path = tmp_path / "held_out.txt"
    path.write_text("# the lead's five\ntrap.01_srm\ntrap.10\n\ntrap.14\ntrap.17\ntrap.22_vault\n", encoding="utf-8")
    assert m.held_out(path) == frozenset({1, 10, 14, 17, 22})
    for text in ("trap.01\n", "trap.01\ntrap.01\ntrap.02\ntrap.03\ntrap.04\n", "trap.01\ntrap.02\ntrap.03\ntrap.04\nx\n",
                 "trap.01\ntrap.02\ntrap.03\ntrap.04\ntrap.23\n"):
        path.write_text(text, encoding="utf-8")
        with pytest.raises(m.BenchSetupError, match="held_out_invalid"):
            m.held_out(path)
    with pytest.raises(m.BenchSetupError, match="held_out_missing"):
        m.held_out(tmp_path / "absent.txt")
