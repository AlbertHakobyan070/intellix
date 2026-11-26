"""M8-5a: the suite manifests (docs/contracts/M8.md section 7.2; EVALUATION section 1; section 13 Q1 B for nightly k).

Hermetic. Every manifest under the repository's `bench/suites/` validates, names only task files that exist in its suite (or
none), and carries EVALUATION section 1's target n and cadence (frozen below); the schema and golden regenerate byte-equal
(`DSA_WRITE_SCHEMAS=1` rewrites them)."""
import json
import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from ds_agents.bench import suites
from ds_agents.bench.models import BenchSetupError, load_task
from ds_agents.bench.suites import SuiteManifest

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "bench"
SCHEMAS, GOLDEN = ROOT / "contracts" / "schemas", ROOT / "contracts" / "golden"

# file stem -> (suite, tier, target_n, layer, cadence, k, gating, gates), EVALUATION section 1 and M8 sections 7.2, 8.1, 13 Q1 B
FROZEN = {
    "quick-qa": ("quick-qa", "T0", 60, "live", "weekly", 1, True,
                 ("suite_success", "grounding_precision", "cost", "judge_agreement")),
    "single-step": ("single-step", "T1", 40, "live", "nightly", 1, True, ("suite_success", "cost", "judge_agreement")),
    "workflow": ("workflow", "T2", 25, "live", "nightly", 1, True,
                 ("suite_success", "grounding_precision", "cost", "judge_agreement")),
    "project": ("project", "T3", 5, "live", "weekly", 3, True, ("cost", "judge_agreement")),
    "traps": ("traps", "T2", 22, "hermetic", "every_pr", 1, True, ("trap_recall",)),
    "traps-live": ("traps", "T2", 22, "live", "nightly", 1, True, ("trap_recall", "cost")),
    "external": ("external", "T2", 50, "live", "quarterly", 3, False, ()),
    "ops": ("ops", None, 1, "live", "weekly", 1, True, ("eta_calibration",)),
}


def manifest(**over) -> dict:
    return {"suite": "workflow", "version": 1, "tier": "T2", "target_n": 25, "layer": "live", "cadence": "nightly", "k": 1,
            "gating": True, "gates": ["suite_success", "cost"], "tasks": ["wf.eda_profile_churn_01"]} | over


def serialise(value) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def check_file(path: Path, expected: bytes) -> None:
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        path.write_bytes(expected)
    assert path.is_file(), f"{path} is missing; run with DSA_WRITE_SCHEMAS=1"
    assert path.read_bytes().replace(b"\r\n", b"\n") == expected


def test_one_manifest_per_suite_with_the_frozen_values():
    loaded = suites.load_manifests(BENCH)
    assert set(loaded) == set(FROZEN)
    for stem, m in loaded.items():
        assert (m.suite, m.tier, m.target_n, m.layer, m.cadence, m.k, m.gating, m.gates) == FROZEN[stem], stem
    assert loaded["quick-qa"].private_tasks is True
    assert not any(m.private_tasks for stem, m in loaded.items() if stem != "quick-qa")


def test_every_manifest_names_only_existing_task_files_of_its_suite():
    for stem, m in suites.load_manifests(BENCH).items():
        tasks = suites.suite_tasks(m, BENCH)
        assert [t.id for t in tasks] == list(m.tasks), stem
        assert all(t.suite == m.suite for t in tasks), stem


def test_the_trap_manifests_list_every_trap_file_and_workflow_its_two_tasks():
    loaded = suites.load_manifests(BENCH)
    trap_ids = sorted(t.id for t in (load_task(p) for p in (BENCH / "tasks" / "traps").glob("trap_*.yaml")))
    assert sorted(loaded["traps"].tasks) == sorted(loaded["traps-live"].tasks) == trap_ids
    assert set(loaded["workflow"].tasks) == {"wf.eda_profile_churn_01", "wf.ab_conversion_lift_01"}


def test_a_missing_task_file_is_a_setup_error(tmp_path):
    (tmp_path / "tasks").mkdir()
    m = SuiteManifest.model_validate(manifest(tasks=["wf.absent_01"]))
    with pytest.raises(BenchSetupError) as error:
        suites.suite_tasks(m, tmp_path)
    assert error.value.code == "task_missing" and "wf.absent_01" in error.value.message


def test_a_task_of_another_suite_is_a_setup_error():
    m = SuiteManifest.model_validate(manifest(suite="single-step", tier="T1", tasks=["wf.eda_profile_churn_01"]))
    with pytest.raises(BenchSetupError) as error:
        suites.suite_tasks(m, BENCH)
    assert error.value.code == "task_missing"


def test_an_invalid_manifest_file_is_a_setup_error(tmp_path):
    (tmp_path / "suites").mkdir()
    (tmp_path / "suites" / "workflow.yaml").write_text("suite: workflow\nversion: 1\n", encoding="utf-8")
    with pytest.raises(BenchSetupError) as error:
        suites.load_manifests(tmp_path)
    assert error.value.code == "suite_invalid" and "workflow.yaml" in error.value.message


@pytest.mark.parametrize(("over", "fragment"), [
    ({"tier": None}, "tier"),
    ({"suite": "ops", "tier": "T1", "gates": ["eta_calibration"], "tasks": []}, "tier"),
    ({"suite": "external", "gating": True, "gates": [], "tasks": []}, "external"),
    ({"gates": ["no_such_gate"]}, "gates"),
    ({"cadence": "hourly"}, "cadence"),
    ({"k": 0}, "k"),
    ({"tasks": ["a", "a"]}, "twice"),
    ({"extra": 1}, "extra"),
])
def test_the_manifest_validators(over, fragment):
    with pytest.raises(ValidationError) as error:
        SuiteManifest.model_validate(manifest(**over))
    assert fragment in str(error.value)


def test_bench_root_follows_the_paths_view(monkeypatch):
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    monkeypatch.setenv("DS_AGENTS_HOME", "/srv/dsa")
    assert suites.bench_root() == Path("/srv/dsa") / "app-bench"
    monkeypatch.setenv("DSA_PATHS_VIEW", "host")
    assert suites.bench_root() == ROOT / "bench"


def test_the_schema_file_is_the_generated_one():
    check_file(SCHEMAS / "bench_suite.v1.json", serialise(SuiteManifest.model_json_schema()))


def test_the_golden_instance_validates_and_regenerates_byte_equal():
    built = SuiteManifest.model_validate(manifest(gates=["suite_success", "grounding_precision", "cost", "judge_agreement"],
                                                  tasks=["wf.ab_conversion_lift_01", "wf.eda_profile_churn_01"]))
    check_file(GOLDEN / "bench_suite.v1.json", serialise(built.model_dump(mode="json")))
    assert SuiteManifest.model_validate_json((GOLDEN / "bench_suite.v1.json").read_bytes()) == built
