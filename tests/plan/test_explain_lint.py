"""The cookbook's plain and technical explanations and their lint codes (docs/contracts/M5a.md Revision 21; M7.md section 32.11,
UX-1): the keys `explain`, `label` and `value_labels`, L015 (presence) and L016 (contradiction, rules i to iii).

Hermetic: it reads the fixtures under tests/fixtures/plan/explain and the repository's own content tree, and writes only under
pytest's tmp_path (as bytes, so LF line ends stay LF on Windows)."""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import pytest

from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.content import ContentError
from ds_agents.plan.cookbooks import load_cookbook

from .test_compiler import compiled, make_request, run_input, select

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "tests" / "fixtures" / "plan" / "explain"
STABLE = ("eda.profile", "math.derive_verify", "stats.ab_test", "stats.hypothesis_test", "viz.chart")


def load(name: str):
    return load_cookbook(FIX / "cookbooks" / "demo" / f"{name}.md", root=FIX)


def issues_of(name: str) -> list[tuple[str, str]]:
    with pytest.raises(ContentError) as error:
        load(name)
    return [(issue.code, issue.message) for issue in error.value.issues]


# --- the keys ----------------------------------------------------------------------------------------------------------------


def test_a_labelled_stable_cookbook_loads_with_its_keys():
    spec = load("labelled").spec
    assert spec.explain is not None and spec.explain.plain.startswith("Checks whether")
    assert spec.params["alpha"].label == "Significance level"
    assert spec.params["layout"].value_labels == {"long": "One row per measurement", "wide": "One column per group"}


def test_a_draft_without_any_explanation_loads():
    spec = load("draft_bare").spec
    assert spec.explain is None and all(p.label is None and p.explain is None for p in spec.params.values())


def test_value_labels_on_a_param_that_is_not_an_enum_is_l004(tmp_path):
    text = (FIX / "cookbooks" / "demo" / "labelled.md").read_bytes().replace(
        b'    label: "Significance level"\n', b'    label: "Significance level"\n    value_labels: {a: "A"}\n')
    path = tmp_path / "cookbooks" / "demo" / "labelled.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(text)
    with pytest.raises(ContentError) as error:
        load_cookbook(path, root=tmp_path)
    assert [(i.code, "`value_labels` is for enum params only" in i.message) for i in error.value.issues] == [("L004", True)]


@pytest.mark.parametrize("key,value", [("label", "x" * 61), ("label", ""), ("plain", "x" * 401), ("technical", "x" * 601)])
def test_the_text_bounds_are_l004(tmp_path, key, value):
    source = (FIX / "cookbooks" / "demo" / "labelled.md").read_bytes()
    old = {"label": b'"Table shape"', "plain": b'"How your table is laid out."',
           "technical": b'"Whether arms are rows sharing an arm column or separate columns."'}[key]
    path = tmp_path / "cookbooks" / "demo" / "labelled.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(source.replace(old, f'"{value}"'.encode()))
    with pytest.raises(ContentError) as error:
        load_cookbook(path, root=tmp_path)
    assert {i.code for i in error.value.issues} == {"L004"}


# --- L015, presence ----------------------------------------------------------------------------------------------------------


def test_a_stable_cookbook_without_explain_is_l015():
    assert issues_of("no_explain") == [("L015", "a stable cookbook needs `explain` (plain and technical)")]


def test_a_stable_cookbooks_param_without_label_is_l015():
    assert issues_of("no_label") == [("L015", "param 'alpha' of a stable cookbook needs `label`")]


# --- L016, contradiction ------------------------------------------------------------------------------------------------------


def test_a_param_text_with_its_own_default_is_l016_ii():
    assert issues_of("own_default") == [
        ("L016", "param 'alpha': explain.plain states its own default 0.05; the form shows it from the spec")]


def test_value_labels_keys_unequal_to_values_is_l016_iii():
    assert issues_of("value_labels_keys") == [
        ("L016", "param 'layout': the `value_labels` keys are not the `values`: missing wide; not a value: tall")]


@pytest.mark.parametrize("text,hit", [
    ("the default 0.05 means", True), ("at 0.05.", True), ("level 0.050", False), ("10.05", False), ("0.05%", True),
])
def test_a_number_literal_is_bounded_by_non_digits(tmp_path, text, hit):
    source = (FIX / "cookbooks" / "demo" / "labelled.md").read_bytes()
    path = tmp_path / "cookbooks" / "demo" / "labelled.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(source.replace(b"Smaller is stricter.", text.encode()))
    if hit:
        with pytest.raises(ContentError) as error:
            load_cookbook(path, root=tmp_path)
        assert {i.code for i in error.value.issues} == {"L016"}
    else:
        load_cookbook(path, root=tmp_path)


def content_root(tmp_path: Path, *cookbooks: tuple[str, bytes, bytes]) -> Path:
    """A content tree with the repository's skills and contracts and only the named cookbooks, each with one text edit."""
    root = tmp_path / "root"
    shutil.copytree(ROOT / "skills", root / "skills", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "contracts", root / "contracts")
    for rel, old, new in cookbooks:
        source = (ROOT / rel).read_bytes()
        assert source.count(old) == 1, (rel, old)
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(source.replace(old, new))
    return root


def technical_of(rel: str) -> bytes:
    for line in (ROOT / rel).read_bytes().split(b"\n"):
        if line.startswith(b"  technical: "):
            return line
    raise AssertionError(f"{rel} has no cookbook-level explain.technical line")


def test_a_method_token_of_the_cookbooks_table_in_its_explain_is_l016_i(tmp_path):
    rel = "cookbooks/stats/hypothesis_test.md"
    root = content_root(tmp_path, (rel, technical_of(rel), b'  technical: "compares the group means with a Welch t test"'))
    catalogue = load_catalogue(root)
    assert "stats.hypothesis_test" not in catalogue.cookbooks
    found = [(i.code, i.path, i.message) for i in catalogue.issues if i.code == "L016"]
    assert found == [("L016", rel, "explain.technical names the method token 'welch_t' of test_selector.csv; a table picks the "
                                   "method, the text does not")]


def test_a_chart_word_of_chart_choice_in_viz_chart_is_l016_i(tmp_path):
    rel = "cookbooks/viz/chart.md"
    root = content_root(tmp_path, (rel, technical_of(rel), b'  technical: "one line per group"'))
    catalogue = load_catalogue(root)
    assert "viz.chart" not in catalogue.cookbooks
    assert [(i.code, "'line' of chart_choice.csv" in i.message) for i in catalogue.issues] == [("L016", True)]


@pytest.mark.parametrize("text", ["compares the baseline with a t-test", "a guideline", "welch_tests are not a token"])
def test_a_token_is_found_only_when_bounded(tmp_path, text):
    rel = "cookbooks/stats/hypothesis_test.md"
    root = content_root(tmp_path, (rel, technical_of(rel), f'  technical: "{text}"'.encode()))
    catalogue = load_catalogue(root)
    assert "stats.hypothesis_test" in catalogue.cookbooks, catalogue.issues


@pytest.mark.parametrize("text", ["Welch-T", "WELCH   t", "via welch_t."])
def test_a_token_is_normalised_like_the_text(tmp_path, text):
    rel = "cookbooks/stats/hypothesis_test.md"
    root = content_root(tmp_path, (rel, technical_of(rel), f'  technical: "{text}"'.encode()))
    catalogue = load_catalogue(root)
    assert [i.code for i in catalogue.issues] == ["L016"]


# M5a Revision 21 addendum A: NFKC, a `Pd` dash made `-`, the two apostrophe forms, the pick columns, the own-key exemption.
@pytest.mark.parametrize("text,token", [
    ("Welch's t-test", "welch_t"), ("Welch’s t test", "welch_t"), ("Brunner–Munzel test", "brunner_munzel"),
    ("Cliff’s delta", "cliffs_delta"),
])
def test_a_possessive_or_a_unicode_dash_still_names_the_token(tmp_path, text, token):
    rel = "cookbooks/stats/hypothesis_test.md"
    root = content_root(tmp_path, (rel, technical_of(rel), f'  technical: "{text}"'.encode()))
    catalogue = load_catalogue(root)
    assert [(i.code, f"token {token!r} of" in i.message) for i in catalogue.issues] == [("L016", True)]


def test_a_pick_column_value_is_a_token(tmp_path):
    rel = "cookbooks/viz/chart.md"
    root = content_root(tmp_path, (rel, technical_of(rel), b'  technical: "draws a pie chart"'))
    catalogue = load_catalogue(root)
    assert [(i.code, "'pie' of chart_choice.csv" in i.message) for i in catalogue.issues] == [("L016", True)]


@pytest.mark.parametrize("old,new,found", [
    (b'pie: "Pie"}', b'pie: "Pie chart"}', []),
    (b'bar: "Bars"', b'bar: "Pie chart"', [("L016", "params.requested_chart.value_labels.bar names the method token 'pie' "
                                                     "of chart_choice.csv; a table picks the method, the text does not")]),
])
def test_a_value_label_is_not_checked_against_its_own_key(tmp_path, old, new, found):
    rel = "cookbooks/viz/chart.md"
    catalogue = load_catalogue(content_root(tmp_path, (rel, old, new)))
    assert [(i.code, i.message) for i in catalogue.issues] == found


# --- the real tree ------------------------------------------------------------------------------------------------------------


def test_the_real_tree_has_no_l015_or_l016_issue_and_every_stable_cookbook_is_explained():
    catalogue = load_catalogue(ROOT)
    assert [i for i in catalogue.issues if i.code in ("L015", "L016")] == []
    for cookbook_id in STABLE:
        if cookbook_id not in catalogue.cookbooks:
            assert any(i.path == f"cookbooks/{cookbook_id.replace('.', '/')}.md" for i in catalogue.issues), cookbook_id
            continue
        spec = catalogue.cookbooks[cookbook_id].spec
        assert spec.status == "stable" and spec.explain is not None, cookbook_id
        for name, param in spec.params.items():
            assert param.label and param.explain, (cookbook_id, name)
            assert param.type != "enum" or param.value_labels is not None, (cookbook_id, name)


def test_the_explanations_are_display_only_the_compiled_plan_is_unchanged():
    catalogue = load_catalogue(ROOT)
    loaded = catalogue.cookbooks["stats.hypothesis_test"]
    bare_params = {name: p.model_copy(update={"label": None, "explain": None, "value_labels": None})
                   for name, p in loaded.spec.params.items()}
    bare = loaded.model_copy(update={"spec": loaded.spec.model_copy(update={"explain": None, "params": bare_params})})
    without = dataclasses.replace(catalogue, cookbooks={**catalogue.cookbooks, "stats.hypothesis_test": bare})
    params = {"paired": False, "layout": "long", "outcome_type": "continuous", "arm_column": "arm", "outcome_column": "y"}
    request = make_request(select(("stats.hypothesis_test", params), tier="T1"), inputs=(run_input("data"),))
    one, two = compiled(request, catalogue=catalogue).plan, compiled(request, catalogue=without).plan
    assert one.steps == two.steps and one.choices == two.choices and one.preregistration == two.preregistration


# The methodologist's review of the texts (2026-11-24): each phrase misstated the method, and none may come back.
@pytest.mark.parametrize("rel, phrase", [
    ("stats/ab_test.md", "the primary metric is tested at the Holm threshold"),     # Holm is step-down, not Bonferroni
    ("stats/ab_test.md", "the primary is tested at alpha divided by"),
    ("stats/ab_test.md", "inversely proportional to its square"),   # a binary V moves with the MDE
    ("stats/ab_test.md", "a difference real"),                                      # alpha is a false-alarm rate (ASA 2016)
    ("stats/hypothesis_test.md", "a difference real"),
    ("stats/ab_test.md", "How the units were meant to be split"),   # stat.srm refuses unequal lists
    ("stats/ab_test.md", "the design sizes equal allocations only and refuses"),
    ("ts/forecast_univariate.md", "never picked by default"),                        # select may choose one
    ("ts/forecast_univariate.md", "never fewer than three"),                         # restates min: 3 in words
    # Second review (2026-11-24); the first is refused only with a unit column:
    ("stats/hypothesis_test.md", "so it is declared; a unit repeated in an unpaired design is refused as clustered"),
    ("stats/ab_test.md", "at a Holm-adjusted alpha"),                               # Holm has no single alpha; sized at alpha/m
    ("stats/hypothesis_test.md", "columns to compare. The difference is reported"),  # three or more columns: a k-group effect
    ("stats/hypothesis_test.md", "one column per arm, the effect oriented second minus first"),
    ("ts/forecast_univariate.md", "raised to the minimum the form shows"),          # too few windows is a gate
    ("viz/chart.md", "sorted comparison of the means, and the report"),             # agg=median draws medians
    ("viz/chart.md", "when yours would mislead, and the change"),                   # comparison_bar overrides for legibility
    ("eda/profile.md", "plain labels and value labels"),                            # no enum param, no value_labels
    # Re-review (ruling 1.11, 2026-11-24):
    ("viz/chart.md", "Horizontal axis column"),             # a sorted comparison draws x down the vertical axis
    ("viz/chart.md", "the horizontal axis column has"),
    ("viz/chart.md", "one point on the horizontal axis"),
    ("viz/chart.md", "The column along the bottom of the chart"),
    ("viz/chart.md", "The y variable, combined per x value by agg;"),               # a relationship plots every pair
    ("viz/chart.md", "The per-x aggregate, stated in the caption."),                # a distribution ignores agg
    ("viz/chart.md", "is kept only for two to five slices"),                        # and only for a composition
    ("eda/profile.md", "Goodman-Kruskal lambda only"),                              # the screen has four rules
    ("stats/hypothesis_test.md", "The power at which the minimum detectable effect is reported"),   # nothing binds it
    ("stats/hypothesis_test.md", "Used to state the smallest difference this study could reliably detect"),
    ("stats/ab_test.md", "the analysis reads a null result against the minimum detectable effect at this power"),
    ("stats/ab_test.md", "equal arms, rounded up to whole weeks"),                  # the duration is rounded, not n
    ("stats/ab_test.md", "as a duration in whole weeks"),
    ("ts/forecast_univariate.md", "the smaller of eight and n over twice the horizon"),             # the floor
    ("ts/forecast_univariate.md", "Fewer than the form's minimum stops the run"),  # only a short series' default
    ("ts/forecast_univariate.md", "the smaller of eight and the floor of n over twice the horizon"),  # 2.1.0: 18.13 Q6's e_min
    ("ts/forecast_univariate.md", "Also try pretrained models"),                    # 2.1.0 E5: the param is removed (M9-1)
    # Wave 32 (t4's review): MASE < 1 is the in-sample scale, not a win over seasonal naive; conformal coverage is descriptive
    ("ts/forecast_univariate.md", "below 1 beats the naive benchmark"),
    ("ts/forecast_univariate.md", "a 28 % reduction in error over repeating last year"),
    ("ts/forecast_univariate.md", "covered 76 % of backtest origins"),
    ("ts/forecast_univariate.md", "compares them with the empirical coverage on the backtest windows"),
    ("stats/hypothesis_test.md", "compares within-unit differences over complete units"),
    ("stats/hypothesis_test.md", "one column per arm, compared second minus first"),  # with two arms only
    ("stats/hypothesis_test.md", "the outcome column's name in the long layout"),   # an empty name keeps the default
    # Wave 24 (L-155 follow-up): the target power is wired, and the body fixes
    ("stats/hypothesis_test.md", "For now the run uses its standard setting whatever you enter here."),
    ("stats/hypothesis_test.md", "No step, check or pre-registration field binds it yet"),
    ("stats/ab_test.md", "An analysis does not read it yet"),
    ("stats/ab_test.md", "an analysis does not use it yet"),
    ("stats/ab_test.md", "from the expected traffic"),                              # no param held the traffic
    ("eda/profile.md", "reports column names and lambda only"),                     # the screen has four rules
    ("viz/chart.md", "variable on the x axis"),                                     # a sorted comparison is vertical
])
def test_a_reviewed_misstatement_is_gone(rel, phrase):
    assert phrase not in (ROOT / "cookbooks" / rel).read_text(encoding="utf-8")


# The same review: conditions a text left out, which must be stated.
@pytest.mark.parametrize("rel, phrase", [
    ("ts/forecast_univariate.md",
     "The logarithm needs every value above zero, and the choice made from the data may need it too."),
    ("ts/forecast_univariate.md", "lambda at or below zero need strictly positive values"),
    ("eda/profile.md", "so passing it is no guarantee"),                            # the leakage screen has residuals
    ("eda/profile.md", "id or free-text columns, which are not assessed"),
    ("stats/hypothesis_test.md", "without one, rows are assumed independent and the report says so"),
    # Re-review (ruling 1.11, 2026-11-24):
    ("viz/chart.md", "so x is not always the horizontal axis"),
    ("viz/chart.md", "for a relationship every complete pair is plotted as it is"),
    ("viz/chart.md", "a distribution and a relationship do not use it"),
    ("viz/chart.md", "is kept only for parts of a whole with two to five slices"),
    ("eda/profile.md", "(lambda, AUC, equal share or Spearman's rho), never a cell value"),
    ("eda/profile.md", "a non-monotone numeric leak inside a bin"),
    # Wave 24 (L-155 follow-up): the target power is locked and checked, and the design reads the daily traffic
    ("stats/hypothesis_test.md", "locked in the pre-registration as target_power"),
    ("stats/ab_test.md", "locked in the pre-registration as target_power"),
    ("stats/ab_test.md", "duration_days = 7 ceil(n_total / (7 daily_units))"),
    ("skills/stats.experiment_design/SKILL.md", "duration_days = 7 ceil(n_total / (7 daily_units))"),
    ("stats/ab_test.md", "and a duration rounded up to whole weeks"),
    ("ts/forecast_univariate.md", "the floor of what is left after the first window's minimum training length"),   # 18.13 Q6
    ("ts/forecast_univariate.md", "A short series whose default falls below the form's minimum stops the run"),
    ("ts/forecast_univariate.md", "as does a requested number that leaves the first window too short"),
    ("ts/forecast_univariate.md", "two backtest scores, never from MASE < 1"),                    # wave 32 (t4's review)
    ("ts/forecast_univariate.md", "MASE of the chosen model and of seasonal naive side by side"),
    ("ts/forecast_univariate.md", "it recomputes the bounds and reports the leave-one-origin-out coverage descriptively"),
    ("ts/forecast_univariate.md", "back-transformed medians; any sMAPE term at y = ŷ = 0 and its count."),   # 18.13 Q4, Q8
    ("stats/hypothesis_test.md", "(with two arms, compared second minus first)"),
    ("stats/hypothesis_test.md", "Left empty, it keeps the generic default label"),
])
def test_a_reviewed_condition_is_stated(rel, phrase):
    path = ROOT / rel if rel.startswith("skills/") else ROOT / "cookbooks" / rel
    assert phrase in path.read_text(encoding="utf-8")
