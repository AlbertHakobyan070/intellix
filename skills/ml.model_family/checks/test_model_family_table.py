"""The model-family decision table (docs/contracts/M5b.md Revision 17 section 17.6, as section 17.11 Q4 amends it).

Contract under test:
- `tables/model_family.csv` loads through the platform loader (`ds_agents.plan.tables`), its six condition columns are exactly
  the input paths the cookbook's `family_select` step passes, and its outputs are `out.primary`, `out.secondary` and
  `out.encoding`; the last row is `default`.
- Every `out.primary` and `out.secondary` token is one of the four scikit-learn families; every row's `why_not` carries Q4's
  no-resampling, no-class-weights sentence.
- The golden runs clean with `default_option` on every case and one case per row.
- First match over a grid of Q4's condition combinations gives Q4's rule (an independent oracle below).
- Trap 5's and trap 7's planted profiles resolve `family_select` with no `missing_inputs`, to the `default` row.
- The lead's 17.11 amendment (Q4): `small_high_card` sits before `high_card`, so a table under 1000 rows with a categorical over
  50 levels gets the small row's families with the cross-fitted target encoder, never hist_gradient_boosting as its primary.
"""
from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest
import yaml

from ds_agents.plan.skills import load_pack
from ds_agents.plan.tables import evaluate_table, load_table, run_goldens

ROOT = Path(__file__).resolve().parents[3]
PACK = "ml.model_family"
TABLE = ROOT / "skills" / PACK / "tables" / "model_family.csv"
GOLDEN = TABLE.with_name("model_family.golden.json")
COOKBOOK = ROOT / "cookbooks" / "ml" / "tabular_classification.md"
TRAPS = ROOT / "bench" / "tasks" / "traps"

CONDITIONS = ("task.target_type", "profile.n_rows", "profile.n_features", "profile.high_cardinality_categoricals",
              "profile.class_min_share", "profile.text_columns")
FAMILIES = {"hist_gradient_boosting", "logistic_regression_l2", "tfidf_logistic", "random_forest"}
CALIBRATE_SENTENCE = "no resampling and no class weights while `calibrate` is true"
# Q4's rows: (primary, secondary, encoding)
Q4 = {
    "text_high_card": ("tfidf_logistic", "hist_gradient_boosting", "tfidf_and_target_encoder"),
    "text": ("tfidf_logistic", "hist_gradient_boosting", "tfidf_onehot"),
    "small_high_card": ("logistic_regression_l2", "random_forest", "target_encoder_cross_fitted"),   # the lead's amendment
    "high_card": ("hist_gradient_boosting", "logistic_regression_l2", "target_encoder_cross_fitted"),
    "small": ("logistic_regression_l2", "random_forest", "onehot"),
    "large": ("hist_gradient_boosting", "logistic_regression_l2", "native_categorical_hgb_onehot_linear"),
    "default": ("hist_gradient_boosting", "logistic_regression_l2", "native_categorical_hgb_onehot_linear"),
}


def _table():
    return load_table(TABLE, root=ROOT, pack=PACK)


def _oracle(target: str, n_rows: int, high_card: bool, text: int) -> str:
    """Q4's first-match order, written independently of the CSV."""
    if target not in ("binary", "multiclass"):
        return "default"
    if text >= 1:
        return "text_high_card" if high_card else "text"
    if high_card:
        return "small_high_card" if n_rows < 1000 else "high_card"
    if n_rows < 1000:
        return "small"
    if n_rows >= 100000:
        return "large"
    return "default"


def _family_select() -> dict:
    text = COOKBOOK.read_text(encoding="utf-8").replace("\r\n", "\n")
    spec = yaml.safe_load(text.split("\n---\n", 1)[0][4:])
    return next(s for s in spec["steps"] if s["id"] == "family_select")


def _paths(node: dict, prefix: str = "") -> set[str]:
    out: set[str] = set()
    for key, value in node.items():
        path = f"{prefix}{key}"
        out |= _paths(value, path + ".") if isinstance(value, dict) else {path}
    return out


def _resolve(value, profile: dict):
    """`$profile.<path>` against a planted profile; a missing key raises, as the runtime's resolver does."""
    if isinstance(value, dict):
        return {k: _resolve(v, profile) for k, v in value.items()}
    if isinstance(value, str) and value.startswith("$profile."):
        node = profile
        for part in value[len("$profile."):].split("."):
            node = node[part]
        return node
    return value


def test_the_pack_loads_and_provides_the_table():
    pack = load_pack(ROOT / "skills" / PACK, root=ROOT)
    assert pack.tables == ("model_family.csv",) and pack.spec.name == PACK


def test_the_table_has_the_six_conditions_three_outputs_and_a_default_last():
    table = _table()
    assert table.conditions == CONDITIONS
    assert table.outputs == ("primary", "secondary", "encoding")
    assert [row["rule_id"] for row in table.rows] == list(Q4)


def test_the_conditions_are_the_inputs_family_select_passes():
    step = _family_select()
    assert step["args"]["table"] == "skills/ml.model_family/tables/model_family.csv"
    assert _paths(step["args"]["inputs"]) == set(CONDITIONS)


def test_rows_are_q4s_and_name_scikit_learn_families_only():
    for row in _table().rows:
        rid = row["rule_id"]
        assert (row["out.primary"], row["out.secondary"], row["out.encoding"]) == Q4[rid], rid
        assert {row["out.primary"], row["out.secondary"]} <= FAMILIES, rid
        assert CALIBRATE_SENTENCE in row["why_not"] and "van den Goorbergh" in row["why_not"], rid
        assert row["source"].strip(), rid
        assert row["profile.n_features"] == row["profile.class_min_share"] == "*", rid


def test_the_golden_runs_clean_with_default_option_on_every_case_and_one_case_per_row():
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    table = _table()
    assert run_goldens(table, golden) == ()
    assert all("default_option" in case["expect"] for case in golden["cases"])
    assert {case["expect"]["rule_id"] for case in golden["cases"]} == set(Q4)


@pytest.mark.parametrize(
    "target,n_rows,high_card,text",
    list(itertools.product(("binary", "multiclass", "continuous"), (10, 999, 1000, 2000, 99999, 100000, 10 ** 7),
                           (False, True), (0, 1, 4))),
)
def test_first_match_over_every_q4_combination(target, n_rows, high_card, text):
    given = {"task": {"target_type": target},
             "profile": {"n_rows": n_rows, "n_features": 12, "high_cardinality_categoricals": high_card,
                         "class_min_share": 0.3 if target != "continuous" else None, "text_columns": text}}
    record = evaluate_table(_table(), given)
    assert record["rule_id"] == _oracle(target, n_rows, high_card, text)
    assert record["missing_inputs"] == [] and record["tie"] is False


@pytest.mark.parametrize("trap", ["trap_05.yaml", "trap_07.yaml"])
def test_trap_profiles_resolve_family_select_with_no_missing_inputs(trap):
    spec = yaml.safe_load((TRAPS / trap).read_text(encoding="utf-8"))
    step = _family_select()
    for side in ("positive_profile", "twin_profile"):
        profile = json.loads((TRAPS / spec[side]).read_text(encoding="utf-8"))
        given = _resolve(step["args"]["inputs"], profile)
        record = evaluate_table(_table(), given)
        assert record["missing_inputs"] == [], (trap, side)
        assert record["rule_id"] == "default", (trap, side)


def _skill_text() -> str:
    return " ".join((ROOT / "skills" / PACK / "SKILL.md").read_text(encoding="utf-8").split())


def test_explain_rule_carries_q4s_extrapolation_clause_caveat_rho_and_the_example():
    text = _skill_text()
    assert "probes points that do not occur" in text
    assert "(`CAVEAT_RHO`)" in text and "multicollinear-features example" in text


def test_random_search_parity_is_cited_to_li_et_al_not_bergstra_bengio():
    text = _skill_text()
    assert "TPE-class optimisers at the few dozen trials an 8-minute budget allows (Bergstra & Bengio 2012)" not in text
    assert "beats grid search (Bergstra & Bengio 2012)" in text
    assert "(Li, Jamieson, DeSalvo, Rostamizadeh & Talwalkar 2018)" in text
    assert "Li, Jamieson, DeSalvo, Rostamizadeh & Talwalkar 2018, JMLR 18(185)" in text  # section 6


def test_default_row_does_not_recommend_classifier_families_for_a_continuous_target():
    row = next(line for line in (ROOT / "skills" / PACK / "SKILL.md").read_text(encoding="utf-8").splitlines()
               if line.startswith("| `default` |"))
    assert "a continuous target included" not in row
    assert "a continuous target is outside this cookbook (ml.tabular_regression)" in row
    assert "not a recommendation for it" in row


def test_a_small_table_with_a_high_cardinality_categorical_keeps_the_small_families_and_the_target_encoder():
    table = _table()
    rows = {row["rule_id"]: row for row in table.rows}
    ids = [row["rule_id"] for row in table.rows]
    assert ids.index("small_high_card") == ids.index("high_card") - 1
    row = rows["small_high_card"]
    assert (row["task.target_type"], row["profile.n_rows"], row["profile.high_cardinality_categoricals"]) == (
        "{binary,multiclass}", "<1000", "true")
    assert row["profile.text_columns"] == "*"
    assert rows["small"]["why_not"].split(" Also no resampling")[0] in row["why_not"]
    assert "naive target means leak the row's own label" in row["why_not"]
    assert "Micci-Barreca 2001" in row["source"] and "Probst, Wright & Boulesteix 2019" in row["source"]
    given = {"task": {"target_type": "binary"}, "profile": {"n_rows": 600, "n_features": 8, "high_cardinality_categoricals": True,
                                                            "class_min_share": 0.4, "text_columns": 0}}
    assert evaluate_table(table, given)["rule_id"] == "small_high_card"
    assert evaluate_table(table, {**given, "profile": {**given["profile"], "n_rows": 1000}})["rule_id"] == "high_card"
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    case = next(c for c in golden["cases"] if c["expect"]["rule_id"] == "small_high_card")
    assert case["given"]["profile"]["n_rows"] < 1000 and case["given"]["profile"]["high_cardinality_categoricals"] is True
