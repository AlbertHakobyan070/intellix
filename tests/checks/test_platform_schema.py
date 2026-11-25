"""`schema.json` against the pinned pack's template (Revision 16's M5-2 ruling 13, N3) and `schema.scheme_matches_choice`
(docs/contracts/M5a.md 6.4, Revisions 3 and 4; S3)."""
from __future__ import annotations

import hashlib
import json
import socket
from pathlib import Path
from typing import Any

import pytest

from ds_agents.engine.protocol import StepKindUnavailable
from ds_agents.plan.canonical import jcs
from ds_agents.plan.catalogue import Catalogue, load_catalogue
from ds_agents.plan.ir import MethodChoice
from ds_agents.plan.tables import evaluate_table
from tests.checks.support import ROOT, Fixture, leaks, make_plan, make_step, out, plain, table

PACK = "ml.validation_design"
TEMPLATE = ROOT / f"skills/{PACK}/templates/split_spec.v1.schema.json"
SKILL = (f"---\nname: {PACK}\nversion: 1.0.0\ndescription: A test copy of the validation design pack's template.\n"
         "provides:\n  templates: [templates/split_spec.v1.schema.json]\n---\n\n# ml.validation_design\n")
SPEC = {"schema_version": 1, "method_choice": {}, "scheme": "stratified_kfold", "n_splits": 5, "repeats": 1, "tuning": "nested",
        "holdout": "stratified_random_20pct", "holdout_fingerprint": "a" * 64,
        "holdout_fingerprint_basis": {"v": 1, "form": "holdout", "key": "_row", "key_type": "int", "n_holdout": 20, "n_purged": 0,
                                      "n_folds": None, "repeat": None, "repeats": None},
        "fold_assignment_digest": "b" * 64, "checks": [], "seed": 7}
ARGS = {"output": "split_spec", "schema": "split_spec.v1"}


def content(root: Path, template: str | None = None) -> Catalogue:
    """A content root holding the pack (its SKILL.md and the template) and one schema of `contracts/schemas`."""
    for name in ("cookbooks", "contracts/schemas", f"skills/{PACK}/templates"):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / f"skills/{PACK}/SKILL.md").write_text(SKILL, encoding="utf-8", newline="\n")
    text = TEMPLATE.read_text(encoding="utf-8") if template is None else template
    (root / f"skills/{PACK}/templates/split_spec.v1.schema.json").write_text(text, encoding="utf-8", newline="\n")
    (root / "contracts/schemas/check_result.v1.json").write_text("{}", encoding="utf-8", newline="\n")
    catalogue = load_catalogue(root)
    assert catalogue.issues == ()
    return catalogue


def split(catalogue: Catalogue, *, pin: str | None = None) -> Fixture:
    step = make_step("ml.split", outputs=(out("split_spec", "spec.json"),))
    digest = catalogue.packs[PACK].digest if pin is None and PACK in catalogue.packs else pin
    return Fixture(make_plan([step], skills=((PACK, digest),) if digest else ()), "ml.split")


async def validate(fx: Fixture, catalogue: Catalogue, instance: Any, args: dict = ARGS):
    return await fx.run("schema.json", args, outputs=fx.written(split_spec=instance), catalogue=catalogue)


async def test_the_pinned_packs_template_validates_the_output(tmp_path):
    catalogue = content(tmp_path)
    assert json.loads(catalogue.packs[PACK].templates["split_spec.v1"]) == json.loads(TEMPLATE.read_text(encoding="utf-8"))
    fx = split(catalogue)
    result = await validate(fx, catalogue, SPEC)
    assert (result.status, result.message, plain(result.details)) == ("pass", "output split_spec matches split_spec.v1", {})


async def test_errors_are_counted_named_by_keyword_and_schema_path_and_sorted(tmp_path):
    catalogue = content(tmp_path)
    bad = {**{k: v for k, v in SPEC.items() if k != "seed"}, "scheme": "kfold_x", "n_splits": 0}
    result = await validate(split(catalogue), catalogue, bad)
    assert result.status == "fail"
    assert result.message == ("3 schema errors: minimum at /properties/n_splits/minimum, enum at /properties/scheme/enum, "
                              "required at /required")
    errors = plain(result.details["errors"])
    assert [e["path"] for e in errors] == [["n_splits"], ["scheme"], []]                # jcs of the instance path, then keyword
    assert errors[0] == {"path": ["n_splits"], "keyword": "minimum", "schema_path": ["properties", "n_splits", "minimum"],
                         "found": 0}
    assert errors[2]["found"] == {"sha256": hashlib.sha256(jcs(bad)).hexdigest()}
    assert result.details["count"] == 3 and result.details["schema"] == "split_spec.v1"


async def test_a_template_changed_after_pinning_ends_the_attempt(tmp_path):
    catalogue = content(tmp_path)
    fx = split(catalogue)
    changed = content(tmp_path, TEMPLATE.read_text(encoding="utf-8").replace('"minimum": 1', '"minimum": 2'))
    assert changed.packs[PACK].digest != fx.plan.pins.skills[0][1]
    with pytest.raises(StepKindUnavailable, match=f"^pack_changed:{PACK}$"):
        await validate(fx, changed, SPEC)
    unpinned = split(catalogue, pin="")
    with pytest.raises(StepKindUnavailable, match=f"^pack_changed:{PACK}$"):         # a missing pin is a change too (N4)
        await validate(unpinned, catalogue, SPEC)


async def test_a_pinned_pack_left_out_of_the_live_catalogue_ends_the_attempt(tmp_path):
    catalogue = content(tmp_path)
    fx = split(catalogue)
    gone = Catalogue(cookbooks={}, packs={}, tables={}, checks={}, schema_ids=catalogue.schema_ids - {"split_spec.v1"}, issues=())
    with pytest.raises(StepKindUnavailable, match=f"^pack_changed:{PACK}$"):
        await validate(fx, gone, SPEC)


async def test_a_schema_found_only_in_contracts_is_error(tmp_path):
    catalogue = content(tmp_path)
    result = await validate(split(catalogue), catalogue, SPEC, {"output": "split_spec", "schema": "check_result.v1"})
    assert (result.status, result.details["reason"]) == ("error", "schema_unpinned")
    unknown = await validate(split(catalogue), catalogue, SPEC, {"output": "split_spec", "schema": "nothing.v1"})
    assert (unknown.status, unknown.details["reason"]) == ("error", "schema_unknown")


async def test_a_non_local_ref_is_error_and_opens_no_socket(tmp_path, monkeypatch):
    template = {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": "art-contract:split_spec.v1", "type": "object",
                "properties": {"scheme": {"$ref": "http://127.0.0.1:9/x"}}}
    catalogue = content(tmp_path, json.dumps(template))
    calls: list[Any] = []

    def refuse(self, *args):
        calls.append(args)
        raise AssertionError("no socket may open")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    result = await validate(split(catalogue), catalogue, SPEC)
    assert (result.status, result.details["reason"]) == ("error", "non_local_ref") and calls == []


async def test_a_malformed_template_is_error(tmp_path):
    catalogue = content(tmp_path, json.dumps({"$id": "art-contract:split_spec.v1", "type": "objekt"}))
    result = await validate(split(catalogue), catalogue, SPEC)
    assert (result.status, result.details["reason"]) == ("error", "schema_error")


async def test_an_output_that_is_missing_or_not_strict_json_is_error(tmp_path):
    catalogue = content(tmp_path)
    fx = split(catalogue)
    missing = await fx.run("schema.json", ARGS, catalogue=catalogue)
    assert (missing.status, missing.details["reason"]) == ("error", "output_missing")
    nan = await validate(fx, catalogue, b'{"seed": NaN}')
    assert (nan.status, nan.message) == ("error", "output split_spec: not strict JSON")


async def test_planted_keys_and_values_reach_no_prompt(tmp_path):
    catalogue = content(tmp_path)
    planted = {**SPEC, "scheme": "ZQX-SENTINEL-41 alice@example.com", "n_splits": "7319.8642", "seed": 7319.8642,
               "checks": [{"check_id": "alice@example.com", "status": "ZQX-SENTINEL-41"}],
               "time_column": {"ZQX-SENTINEL-41": "alice@example.com", "alice@example.com": 7319.8642}}
    result = await validate(split(catalogue), catalogue, planted)
    assert result.status == "fail" and leaks(result) == []


# --- schema.scheme_matches_choice -----------------------------------------------------------------------------------------------


def cv_record(*, time_index: bool = False, target_type: Any = "binary", n_rows: int = 5000, rule: str) -> dict:
    given = {"profile": {"time_index": time_index, "groups_present": False, "class_min_share": 0.4, "n_rows": n_rows},
             "task": {} if target_type is None else {"target_type": target_type}}
    record = evaluate_table(table(PACK, "cv_scheme.csv"), given)
    assert record["rule_id"] == rule, record["rule_id"]
    record.update(choice_id="ml.cv_select:cv_scheme.csv", inputs=given, decided_by="table", chosen=None)
    return MethodChoice.model_validate(record).model_dump(mode="json")


def ml(record: dict, *, producer: str = "tool") -> Fixture:
    select = make_step("ml.cv_select", kind=producer, tool="tables.evaluate" if producer == "tool" else None,
                       outputs=(out("cv_choice", "method_choice.json"),))
    step = make_step("ml.split", inputs=(("cv_choice", "ml.cv_select.cv_choice"),), outputs=(out("split_spec", "spec.json"),))
    fx = Fixture(make_plan([select, step]), "ml.split")
    fx.produce("ml.cv_select", cv_choice=record)
    return fx


async def scheme(record: dict, found: Any, *, producer: str = "tool"):
    fx = ml(record, producer=producer)
    return await fx.run("schema.scheme_matches_choice", {"output": "split_spec", "choice": "$steps.ml.cv_select.cv_choice"},
                        outputs=fx.written(split_spec={**SPEC, "scheme": found}))


async def test_a_kfold_split_against_a_time_row_fails():
    time = cv_record(time_index=True, rule="time")
    result = await scheme(time, "kfold")
    assert result.status == "fail"
    assert result.message == 'output split_spec: scheme "kfold" is not expanding_window_forward_chaining (row time)'
    assert (await scheme(time, "expanding_window_forward_chaining")).status == "pass"


async def test_the_default_rows_compound_value_maps_to_one_concrete_scheme():
    binary = cv_record(rule="default")
    assert binary["selected"]["scheme"] == "stratified_kfold_if_classification_else_kfold"
    assert (await scheme(binary, "stratified_kfold")).status == "pass"
    assert (await scheme(binary, "kfold")).status == "fail"
    assert (await scheme(binary, "stratified_kfold_if_classification_else_kfold")).status == "fail"
    assert (await scheme(cv_record(target_type="continuous", rule="default"), "kfold")).status == "pass"
    small = cv_record(n_rows=500, rule="small")
    assert (await scheme(small, "repeated_stratified_kfold")).status == "pass"


async def test_a_compound_value_without_a_target_type_is_error():
    result = await scheme(cv_record(target_type=None, rule="default"), "kfold")
    assert (result.status, result.details["reason"]) == ("error", "no_target_type")


async def test_kfold_and_group_kfold_fail_with_different_bytes():
    time = cv_record(time_index=True, rule="time")
    first, second = await scheme(time, "kfold"), await scheme(time, "group_kfold")
    assert jcs(first.model_dump(mode="json")) != jcs(second.model_dump(mode="json"))
    assert first == await scheme(time, "kfold")


async def test_a_choice_an_agent_wrote_is_error():
    result = await scheme(cv_record(rule="default"), "stratified_kfold", producer="agent_task")
    assert (result.status, result.details["reason"]) == ("error", "not_a_platform_record")


async def test_a_planted_scheme_reaches_no_prompt():
    for found in ("ZQX-SENTINEL-41 alice@example.com 7319.8642", {"ZQX-SENTINEL-41": 7319.8642, "alice@example.com": 1}):
        result = await scheme(cv_record(rule="default"), found)
        assert result.status == "fail" and leaks(result) == [], found
