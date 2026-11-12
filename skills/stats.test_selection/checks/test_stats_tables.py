"""The test-selector decision table: specification conformance and goldens."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from _shared.decision_table import DecisionTable, run_goldens  # noqa: E402

TABLE = Path(__file__).resolve().parents[1] / "tables" / "test_selector.csv"
GOLDEN = TABLE.with_name("test_selector.golden.json")


def test_table_conforms_to_spec():
    table = DecisionTable.load(TABLE)
    assert table.validate() == []
    assert table.rows[-1].rule_id == "default"
    assert "why_not" in table.header and "source" in table.header
    assert all(row.source.strip() for row in table.rows)


def test_goldens():
    failures = run_goldens(TABLE, GOLDEN)
    assert not failures, "\n".join(failures)


def test_welch_is_the_default_two_sample_test_not_student():
    table = DecisionTable.load(TABLE)
    tests = {row.outs["test"] for row in table.rows}
    assert "welch_t" in tests and "student_t" not in tests


def test_every_non_default_row_has_an_effect_size_and_a_citation():
    table = DecisionTable.load(TABLE)
    for row in table.rows[:-1]:
        assert row.outs["effect_size"] not in ("", "*"), row.rule_id
        assert row.outs["ci_method"] not in ("", "*"), row.rule_id
        assert any(ch.isdigit() for ch in row.source), f"{row.rule_id}: source should carry a year"


def test_every_row_is_reached_by_a_golden():
    import json

    table = DecisionTable.load(TABLE)
    reached = {c["expect"].get("rule_id") for c in json.loads(GOLDEN.read_text(encoding="utf-8"))["cases"]}
    assert [r.rule_id for r in table.rows if r.rule_id not in reached] == []


def test_primary_effect_is_the_estimand_the_test_inverts():
    """Revision 16 (a): cont2 and cont2_paired report the mean difference with the interval the test inverts (it excludes 0
    exactly when p < alpha); the standardized effect is a companion in out.report (Lakens 2013; Delacre et al. 2021;
    Bonett 2008)."""
    table = DecisionTable.load(TABLE)
    rows = {row.rule_id: row for row in table.rows}
    for rule, companion in (("cont2", "hedges_g_star_s"), ("cont2_paired", "hedges_g_av")):
        outs = rows[rule].outs
        assert outs["effect_size"] == outs["fallback_effect_size"] == "mean_difference", rule
        assert companion in outs["report"].split(";"), rule
    assert rows["cont2"].outs["ci_method"] == "welch_t_interval"
    assert rows["cont2_paired"].outs["ci_method"] == "t_interval_on_mean_difference"
    assert "Bonett 2008" in rows["cont2"].source and "Delacre" in rows["cont2"].source
    assert "Algina & Keselman 2003" in rows["cont2_paired"].source
