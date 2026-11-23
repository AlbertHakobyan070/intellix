"""Tests for stat.multiplicity_applied: Holm over {primary, guardrails}, every member present with p and p_adjusted."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from multiplicity import holm_adjust, multiplicity_applied  # noqa: E402

NAMES = ["converted"] + [f"m{i:02d}" for i in range(1, 13)]          # a 13-member family
P = [0.003, 0.2, 0.04, 0.5, 0.9, 0.01, 0.33, 0.7, 0.048, 0.61, 0.15, 0.8, 0.02]


def _result(names=NAMES, ps=P, adjusted=True) -> dict:
    adj = holm_adjust(ps) if adjusted else list(ps)
    return {"family": [{"metric": n, "p": p, "p_adjusted": a} for n, p, a in zip(names, ps, adj, strict=True)]}


def test_holm_step_down_matches_the_textbook_values() -> None:
    assert holm_adjust([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])
    assert holm_adjust([1.0]) == [1.0]
    assert all(a >= p for a, p in zip(holm_adjust(P), P, strict=True)) and max(holm_adjust(P)) <= 1.0


def test_a_holm_corrected_13_member_family_passes() -> None:
    res = multiplicity_applied(_result(), family=["converted", NAMES[1:]], method="holm")
    assert res["status"] == "pass" and res["check_id"] == "stat.multiplicity_applied"
    assert res["details"]["mismatches"] == [] and len(res["details"]["family"]) == 13
    json.dumps(res, allow_nan=False)


def test_the_same_family_with_p_adjusted_equal_p_fails() -> None:
    res = multiplicity_applied(_result(adjusted=False), family=["converted", NAMES[1:]], method="holm")
    assert res["status"] == "fail" and res["details"]["mismatches"]


def test_a_missing_guardrail_and_an_extra_metric_fail() -> None:
    fam = ["converted", NAMES[1:]]
    full = _result()
    short = {"family": full["family"][:-1]}
    assert multiplicity_applied(short, family=fam, method="holm")["status"] == "fail"
    extra = {"family": [*full["family"], {"metric": "surprise", "p": 0.5, "p_adjusted": 0.5}]}
    assert multiplicity_applied(extra, family=fam, method="holm")["status"] == "fail"


def test_a_p_outside_0_1_fails() -> None:
    res = _result(names=["a", "b"], ps=[0.2, 0.4])
    res["family"][0]["p"] = 1.5
    assert multiplicity_applied(res, family=["a", ["b"]], method="holm")["status"] == "fail"


def test_a_family_of_one_with_p_adjusted_equal_p_passes_and_nested_empty_flattens() -> None:
    res = {"family": [{"metric": "m", "p": 0.03, "p_adjusted": 0.03}]}
    assert multiplicity_applied(res, family=["m", []], method="holm")["status"] == "pass"
    assert multiplicity_applied(res, family=("m", ()), method="holm")["status"] == "pass"


def test_errors_for_an_unsupported_method_and_a_missing_family() -> None:
    res = _result()
    got = multiplicity_applied(res, family=["converted", NAMES[1:]], method="bonferroni")
    assert got["status"] == "error" and got["details"]["error"] == "method_unsupported"
    for bad in ({}, {"family": "x"}, {"family": [{"metric": "converted", "p": 0.1}]}, None):
        got = multiplicity_applied(bad, family=["converted", []], method="holm")
        assert got["status"] == "error" and got["details"]["error"] == "family_missing"


def test_the_primary_must_come_first_and_the_registered_family_must_not_repeat_a_metric() -> None:
    res = _result(names=["m01", "converted"], ps=[0.2, 0.01])
    assert multiplicity_applied(res, family=["converted", ["m01"]], method="holm")["status"] == "fail"
    dup = _result(names=["converted"], ps=[0.01])
    res = multiplicity_applied(dup, family=["converted", ["converted"]], method="holm")
    assert res["status"] == "error" and res["details"]["error"] == "family_invalid"


TRAP3 = Path(__file__).resolve().parents[3] / "bench" / "tasks" / "traps" / "fixtures" / "trap_03_positive_result.json"
TRAP3_FAMILY = ["converted", [f"m{i:02d}" for i in range(1, 13)]]


def test_the_primary_row_repeats_result_p_estimate_and_method() -> None:
    raw = json.loads(TRAP3.read_text(encoding="utf-8"))
    assert multiplicity_applied(raw, family=TRAP3_FAMILY, method="holm")["status"] == "pass"
    assert raw["p"] == raw["family"][0]["p"] and raw["estimate"] == raw["family"][0]["estimate"]
    lowered = json.loads(json.dumps(raw))
    lowered["family"][0]["p"] = raw["p"] / 10                       # top-level p unchanged; Holm recomputed so only the tie fails
    for row, adj in zip(lowered["family"], holm_adjust([r["p"] for r in lowered["family"]]), strict=True):
        row["p_adjusted"] = adj
    res = multiplicity_applied(lowered, family=TRAP3_FAMILY, method="holm")
    assert res["status"] == "fail" and "the primary's p is not result.p" in res["message"]


def test_a_family_whose_primary_is_not_the_confirmatory_test_fails() -> None:
    fam = [{"metric": "converted", "p": 0.003, "p_adjusted": 0.009, "estimate": -0.5, "method_used": "welch_t"},
           {"metric": "g1", "p": 0.5, "p_adjusted": 0.8}, {"metric": "g2", "p": 0.4, "p_adjusted": 0.8}]
    res = multiplicity_applied({"p": 0.03, "estimate": 0.02, "method_used": "two_proportion_z", "family": fam},
                               family=["converted", ["g1", "g2"]], method="holm")
    assert res["status"] == "fail"
    for why in ("the primary's p is not result.p", "the primary's estimate is not result.estimate",
                "the primary's method is not result.method_used"):
        assert why in res["message"], why


# --- verify.m57b (wave 12) minor: a result where no test ran on the primary ---------------------------------------------------

NONE_RUN = {"method_used": "none", "not_run_reason": "constant_sample",
            "family": [{"metric": "converted", "p": None, "p_adjusted": None}, {"metric": "g1", "p": 0.02, "p_adjusted": 0.04}]}


def test_m57b_no_test_on_the_primary_has_a_null_p_and_holm_takes_it_as_1():
    res = multiplicity_applied(NONE_RUN, family=["converted", ["g1"]], method="holm")
    assert res["status"] == "pass", res
    assert res["details"]["holm"] == [1.0, 0.04]                         # m stays 2: the guardrail is adjusted as if p1 = 1
    raw = {**NONE_RUN, "family": [NONE_RUN["family"][0], {"metric": "g1", "p": 0.02, "p_adjusted": 0.02}]}
    assert multiplicity_applied(raw, family=["converted", ["g1"]], method="holm")["status"] == "fail"


def test_m57b_a_p_for_a_primary_that_was_not_tested_fails():
    invented = {**NONE_RUN, "family": [{"metric": "converted", "p": 1e-4, "p_adjusted": 2e-4},
                                       {"metric": "g1", "p": 0.02, "p_adjusted": 0.02}]}
    res = multiplicity_applied(invented, family=["converted", ["g1"]], method="holm")
    assert res["status"] == "fail" and "a p for a primary that was not tested" in res["message"]
    half = {**NONE_RUN, "family": [{"metric": "converted", "p": None, "p_adjusted": 0.5}, NONE_RUN["family"][1]]}
    assert multiplicity_applied(half, family=["converted", ["g1"]], method="holm")["status"] == "fail"
    # a tested primary still needs its numbers
    tested = {**NONE_RUN, "method_used": "two_proportion_z"}
    assert multiplicity_applied(tested, family=["converted", ["g1"]], method="holm")["details"]["error"] == "family_missing"
    guard = {**NONE_RUN, "family": [NONE_RUN["family"][0], {"metric": "g1", "p": None, "p_adjusted": None}]}
    assert multiplicity_applied(guard, family=["converted", ["g1"]], method="holm")["details"]["error"] == "family_missing"
