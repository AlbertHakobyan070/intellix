"""The real content tree (not a fixture) resolves every contract and schema id that any cookbook names."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.conditions import evaluate, parse
from ds_agents.plan.ir import MethodChoice

# schemas named by cookbooks whose packs another work package has not landed yet; the test fails when one lands, to drop its entry
KNOWN_GAPS = {
    "ml.tabular_classification": {"classification_metrics.v1", "cv_metrics.v1"},
    "ts.forecast_univariate": {"ts_backtest.v1", "ts_backtest_spec.v1", "ts_diagnostics.v1"},
}
ROOT = Path(__file__).resolve().parents[2]


def _ids(node, out: set[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("contract", "schema") and isinstance(value, str):
                out.add(value)
            _ids(value, out)
    elif isinstance(node, (list, tuple)):
        for value in node:
            _ids(value, out)


def test_every_cookbook_loads_and_every_named_schema_resolves():
    cat = load_catalogue(ROOT)
    # a cookbook that does not load (another owner's defect) is reported by `dsa cookbook test`, not here
    assert "stats.hypothesis_test" in cat.cookbooks
    for cookbook_id, loaded in cat.cookbooks.items():
        named: set[str] = set()
        _ids(loaded.spec.model_dump(by_alias=True), named)
        assert named, cookbook_id
        assert named - cat.schema_ids == KNOWN_GAPS.get(cookbook_id, set()), cookbook_id


def test_the_platform_checks_are_registered_and_no_pack_declares_one():
    # M5a Revision 16, M5-3 ruling 1: stats.test_selection no longer declares stat.method_matches_choice, which is the platform's
    cat = load_catalogue(ROOT)
    assert [issue for issue in cat.issues if issue.code == "L014"] == []
    assert cat.checks["stat.method_matches_choice"].pack == "platform"
    prereg = cat.checks["stat.prereg_followed"]
    assert (prereg.on_fail_default, prereg.blocking_default) == ("gate", True)


def _registry(pack: str) -> dict:
    return yaml.safe_load((ROOT / "skills" / pack / "checks" / "checks.yaml").read_text(encoding="utf-8"))


def test_the_bootstrap_seed_is_bound_to_the_step_seed_and_the_args_stay_literal_defaults():
    # M5a Revision 16, M5-2 ruling 2 (a): an `args` default is a literal and 6.2 resolves only `binds`
    entry = _registry("stats.test_selection")["stat.two_sample_mann_whitney_cliffs"]
    assert entry["binds"]["seed"] == "$run.seed"
    assert entry["args"] == {"alpha": 0.05, "alternative": "two-sided", "n_boot": 2000}


def _profile(present):
    return {"profile": {"time_index": {"present": present}}}


@pytest.mark.parametrize(
    "args,artifact,skip",
    [
        ({"time_column": None}, _profile(False), True),     # no time column and no time index: not applicable
        ({}, _profile(False), True),
        ({"time_column": None}, _profile(True), False),     # Revision 3: a param left null never skips on time-indexed data
        ({"time_column": "ts"}, _profile(False), False),
        ({"time_column": None}, _profile(None), False),     # only a profile that says false skips
        ({"time_column": None}, {"profile": {}}, False),    # a profile path that does not resolve runs the floor check
        ({"time_column": None}, {}, False),
    ],
)
def test_temporal_split_skips_only_with_no_time_column_and_no_time_index(args, artifact, skip):
    # M5a Revision 16, M5-2 ruling 2 (c), evaluated as 6.2's runner does: with the platform's condition grammar
    cond = parse(_registry("ml.validation_design")["leak.temporal_split"]["skip_when"])
    assert evaluate(cond, {"args": args, "artifact": artifact}) is skip


@pytest.mark.parametrize("args,skip", [({"label_time_column": None}, True), ({}, True), ({"label_time_column": "t"}, False)])
def test_feature_after_label_skips_only_with_no_label_time_column(args, skip):
    cond = parse(_registry("ml.validation_design")["leak.feature_after_label"]["skip_when"])
    assert evaluate(cond, {"args": args, "artifact": _profile(True)}) is skip


def test_method_choice_schema_is_the_models_own():
    expected = (json.dumps(MethodChoice.model_json_schema(), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    # a Windows checkout writes CRLF (core.autocrlf); the sibling schema tests compare the same way
    assert (ROOT / "contracts" / "schemas" / "method_choice.v1.json").read_bytes().replace(b"\r\n", b"\n") == expected
