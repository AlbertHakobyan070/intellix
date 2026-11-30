"""M6-1 router (docs/contracts/M6.md section 2.2, 2.5): ROUTE_TABLE, next_routes, the data guard, rules_routing.csv.

Hermetic. The env fixture points ``config.paths()`` at this checkout (container view), so the table is read from here and never
from the live app checkout."""
from __future__ import annotations

import csv
import itertools
from pathlib import Path

import pytest

from ds_agents.knowledge import router
from ds_agents.knowledge.router import ARGUS_FALLBACK, ROUTE_TABLE, data_guard, features, next_routes, rules_route

ROOT = Path(__file__).resolve().parents[2]
ROUTES = ("compute", "noetrix", "light_web", "argus", "ask_owner", "memory", "model")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    monkeypatch.setenv("DS_AGENTS_HOME", str(ROOT))
    router._rules_table.cache_clear()
    yield
    router._rules_table.cache_clear()


SECTION_2_2 = {   # kind: (primary, then, never, preset, then_when)
    "empirical": ("compute", (), ("model", "noetrix", "light_web", "argus"), None, "always"),
    "method": ("noetrix", ("model",), (), "concept", "always"),
    "procedure": ("noetrix", ("light_web",), (), "code", "always"),
    "definition": ("noetrix", ("model",), (), "concept", "always"),
    "current_fact": ("light_web", ("argus",), ("model",), None, "decision_critical"),
    "literature": ("noetrix", ("argus",), (), "synthesis", "always"),       # ADR-0020: the vault first
    "owner_context": ("ask_owner", ("memory",), ("model",), None, "always"),
    "derivation": ("compute", ("noetrix",), ("model",), "concept", "always"),
    "tooling": ("light_web", ("noetrix",), (), "code", "always"),
}


def test_route_table_equals_section_2_2_row_for_row():
    assert set(ROUTE_TABLE) == set(SECTION_2_2)
    for kind, expected in SECTION_2_2.items():
        r = ROUTE_TABLE[kind]
        assert (r.primary, r.then, r.never, r.preset, r.then_when) == expected, kind


@pytest.mark.parametrize("kind", list(SECTION_2_2))
def test_next_routes_never_returns_a_tried_or_refused_route_keeps_order_and_has_no_duplicates(kind):
    rule = ROUTE_TABLE[kind]
    for n in range(128):
        tried = {r for i, r in enumerate(ROUTES) if n >> i & 1}
        for critical, failed in itertools.product((False, True), repeat=2):
            out = next_routes(kind, tried, decision_critical=critical, argus_failed=failed)
            assert len(set(out)) == len(out)
            assert not set(out) & (tried | set(rule.never))
            chain = (rule.then if rule.then_when == "always" or critical else ()) + (ARGUS_FALLBACK if failed else ())
            assert list(out) == [r for i, r in enumerate(chain) if r not in chain[:i] and r not in tried and r not in rule.never]


def test_current_fact_without_decision_critical_has_no_argus():
    assert "argus" not in next_routes("current_fact", (), decision_critical=False)
    assert next_routes("current_fact", (), decision_critical=True) == ("argus",)


def test_current_fact_decision_critical_after_argus_failed_still_has_the_vault_and_never_the_model():
    out = next_routes("current_fact", ("light_web", "argus"), decision_critical=True, argus_failed=True)
    assert out == ("noetrix",)


def test_empirical_is_never_answered_from_a_source_or_the_model():
    assert next_routes("empirical", (), decision_critical=True, argus_failed=True) == ()


def test_literature_goes_to_the_vault_first_and_argus_is_its_then_route():                  # ADR-0020
    assert (ROUTE_TABLE["literature"].primary, ROUTE_TABLE["literature"].preset) == ("noetrix", "synthesis")
    assert next_routes("literature", ("noetrix",), decision_critical=False) == ("argus",)
    assert next_routes("literature", ("noetrix", "argus"), decision_critical=False, argus_failed=True) == ("light_web", "model")


def test_a_vault_gap_is_fewer_than_vault_min_citable_citable_items_and_only_literature_tops_up():   # ADR-0020
    assert router.VAULT_MIN_CITABLE == 2
    assert router.vault_gap("literature", 0) == "vault gap: 0 citable items < 2"
    assert router.vault_gap("literature", 1) == "vault gap: 1 citable item < 2"
    assert router.vault_gap("literature", 2) is None and router.vault_gap("literature", 5) is None
    assert [k for k in ROUTE_TABLE if router.vault_gap(k, 0)] == ["literature"]


def test_the_csv_row_order_puts_every_model_refusing_kind_before_every_kind_that_may_fall_back_to_model():
    with (ROOT / "skills/knowledge.navigator/tables/rules_routing.csv").open(encoding="utf-8", newline="") as f:
        kinds = [row["out.kind"] for row in csv.DictReader(f)]
    refusing = [i for i, k in enumerate(kinds) if "model" in ROUTE_TABLE[k].never]
    falling = [i for i, k in enumerate(kinds) if "model" in ROUTE_TABLE[k].then]
    assert refusing and falling and max(refusing) < min(falling)
    assert kinds[-1] == "method" and len(kinds) == 9


LABELLED = [
    ("What is the median tenure of customers?", "empirical"),                    # column 'tenure'
    ("Summarise the dataset", "empirical"),
    ("Derive the variance of a Bernoulli", "derivation"),
    ("Prove that OLS is unbiased", "derivation"),
    ("What is the business definition of an active user?", "owner_context"),
    ("Should we drop the outliers?", "owner_context"),
    ("What is the latest pandas version?", "current_fact"),
    ("latest pandas version", "current_fact"),
    ("What does the literature say about SMOTE?", "literature"),
    ("State of the art for tabular models", "literature"),
    ("How do I read a parquet file in chunks?", "procedure"),
    ("What is the signature of numpy.linalg.solve?", "tooling"),
    ("Define heteroscedasticity", "definition"),
    ("Why does regularisation help?", "method"),
]


@pytest.mark.parametrize(("text", "kind"), LABELLED)
def test_rules_route_labelled_questions(text, kind):
    assert rules_route(text, input_names=("churn.csv",), column_names=("tenure",)) == kind


def test_data_guard_names():
    kw = {"input_names": ("churn.csv",), "column_names": ("tenure", "age")}
    assert data_guard("What is the median tenure of customers?", **kw) is True
    assert data_guard("plot churn by region", **kw) is True               # the input without its extension
    assert data_guard("open churn.csv", **kw) is True
    assert data_guard("how big is the database", **kw) is False           # 'the data' is not a prefix match
    assert data_guard("what is the average age", **kw) is False           # a 3-letter column is ignored
    assert data_guard("describe my data", input_names=(), column_names=()) is True


def test_keywords_match_across_extra_whitespace_and_in_any_case():
    f = features("SHOW   THAT  it holds", input_names=(), column_names=())
    assert f["derivation_words"] is True and f["procedure_words"] is False
    assert features("How\tDo   I do it", input_names=(), column_names=())["procedure_words"] is True


def test_features_has_one_key_per_keyword_group_and_names_data():
    f = features("x", input_names=(), column_names=())
    assert set(f) == set(router.KEYWORDS) | {"names_data"} and not any(f.values())


def test_a_snake_case_column_matches_its_words_in_the_question():
    kind = rules_route("What is the average order value?", input_names=("orders.csv",), column_names=("order_value",))
    assert kind == "empirical"
    cols = ("churn_rate", "plan_type")
    assert data_guard("What is the latest churn rate by plan type?", input_names=(), column_names=cols) is True
    assert data_guard("plot churn-rate by week", input_names=(), column_names=("churn_rate",)) is True


def test_a_separated_name_still_matches_whole_words_only():
    assert rules_route("What is data leakage in the database?", column_names=("name",)) == "definition"
    assert data_guard("what is the reordering value", input_names=(), column_names=("order_value",)) is False
