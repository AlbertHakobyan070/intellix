"""The math.derive_verify goldens, run through the pack's reference implementation (hermetic: no LLM, no Docker).

`dsa cookbook test math.derive_verify` proves the compile half of each golden; this file proves the half M4 cannot reach without a
live run: that the claims in each golden's `params` get the verdicts the golden's `truth` says, with the seed the kernel binds.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from verify import check_verdicts_consistent, verify_claims  # noqa: E402

PACK = Path(__file__).resolve().parents[1]
ROOT = PACK.parents[1]
GOLDENS = sorted((ROOT / "cookbooks" / "math" / "goldens").glob("*.yaml"))
VERDICT = {                                  # claim id -> the verdict the golden is about (the trap's name says which)
    "trap_wrong_derivative": {"w1": "refuted"},
    "trap_antiderivative_constant": {"c1": "verified"},
    "trap_domain_log": {"d1": "refuted"},
    "trap_unparseable": {"u1": "unverifiable", "u2": "unverifiable", "u3": "unverifiable"},
    "trap_removable_singularity": {"s1": "verified"},
    "trap_parameter_domain": {"p1": "verified", "a1": "inconclusive"},
    "trap_huge_integer": {"b1": "unverifiable", "b2": "unverifiable", "b3": "unverifiable", "b4": "unverifiable"},
    "trap_wide_interval": {"i1": "inconclusive"},
    "trap_huge_bound": {"m1": "unverifiable"},
    "trap_antiderivative_jump": {"j1": "refuted"},
    "trap_series_extra_terms": {"s2": "inconclusive"},
    "trap_exp_tower_domain": {"g1": "verified", "b1": "inconclusive"},
    "trap_inequality_no_domain": {"q1": "unverifiable", "q2": "unverifiable", "q3": "unverifiable", "q4": "unverifiable"},
}
SEED = 7


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def run(golden: dict) -> dict:
    return verify_claims(golden["params"]["claims"], seed=SEED)


def test_there_is_one_known_truth_golden_and_the_five_traps():
    names = {p.stem for p in GOLDENS}
    assert "known_truth_all_kinds" in names and set(VERDICT) <= names and len(names) == 24


def test_the_cookbook_lists_every_golden_file():
    front = (ROOT / "cookbooks" / "math" / "derive_verify.md").read_text(encoding="utf-8").split("---")[1]
    listed = {Path(p).stem for p in yaml.safe_load(front)["goldens"]}
    assert listed == {p.stem for p in GOLDENS}


@pytest.mark.parametrize("path", GOLDENS, ids=lambda p: p.stem)
def test_truth_holds_within_tolerance(path):
    g, r = load(path), None
    r = run(g)
    truth = g["expect"]["truth"]
    for key, value in truth.items():
        if key != "tolerance":
            assert abs(r[key] - value) <= truth["tolerance"][key], (key, r[key], value)
    assert check_verdicts_consistent(r)["status"] in ("pass", "warn")
    assert r["method_used"] == "sympy+mpmath"
    json.dumps(r)                                                       # result.json must be JSON-safe


@pytest.mark.parametrize("path", GOLDENS, ids=lambda p: p.stem)
def test_must_not_regexes_match_nothing_in_a_faithful_report(path):
    """A report that follows the template (the claim id and `verdict:` on one line) never trips the golden's own must_not."""
    g = load(path)
    r = run(g)
    report = "\n".join(f"- `{c['id']}` ({c['kind']}) verdict: {c['verdict']}. {c['reason']}" for c in r["claims"])
    for rule in g["expect"]["must_not"]:
        assert not re.search(rule["claim_matches"], report), rule
    # and the regex does bite: a report that flips one verdict is caught (when the golden has any claim to flip)
    flipped = report.replace("verdict: refuted", "verdict: verified").replace("verdict: inconclusive", "verdict: verified")
    flipped = flipped.replace("verdict: unverifiable", "verdict: verified")
    if flipped != report:
        assert any(re.search(rule["claim_matches"], flipped) for rule in g["expect"]["must_not"]) or \
            path.stem == "known_truth_all_kinds"


@pytest.mark.parametrize("name", sorted(VERDICT))
def test_trap_verdicts(name):
    r = run(load(next(p for p in GOLDENS if p.stem == name)))
    got = {c["id"]: c["verdict"] for c in r["claims"]}
    assert got == VERDICT[name]


def test_wrong_derivative_has_a_counterexample_point():
    r = run(load(next(p for p in GOLDENS if p.stem == "trap_wrong_derivative")))
    c = r["claims"][0]
    assert c["verdict"] == "refuted" and c["numeric"]["counterexample"]["at"]["x"]
    assert float(c["numeric"]["counterexample"]["discrepancy"]) > 1e-6


def test_domain_trap_is_flagged_by_domain():
    c = run(load(next(p for p in GOLDENS if p.stem == "trap_domain_log")))["claims"][0]
    assert c["numeric"]["status"] == "domain_violation" and c["verdict"] != "verified"


def test_removable_singularity_never_sampled_and_wide_interval_not_a_pass():
    s = run(load(next(p for p in GOLDENS if p.stem == "trap_removable_singularity")))["claims"][0]
    assert s["numeric"]["n_skipped"] >= 1 and all(float(p["at"]["x"]) != 0 for p in s["numeric"]["points"])
    w = run(load(next(p for p in GOLDENS if p.stem == "trap_wide_interval")))["claims"][0]
    assert w["verdict"] == "inconclusive" and w["numeric"]["n_valid"] == 0


def test_known_truth_covers_every_kind():
    kinds = {c["kind"] for c in load(next(p for p in GOLDENS if p.stem == "known_truth_all_kinds"))["params"]["claims"]}
    assert kinds == {"derivative", "antiderivative", "definite_integral", "limit", "series", "ode", "identity", "inequality"}


# --- the minimal cell of SKILL.md section 5 ----------------------------------------------------------------------------------


def test_skill_embeds_the_cell_template_verbatim():
    cell = (PACK / "templates" / "verify_cell.py").read_text(encoding="utf-8").rstrip("\n")
    assert cell in (PACK / "SKILL.md").read_text(encoding="utf-8")


def run_cell(claims, tmp_path, n_points=12):
    """Exec templates/verify_cell.py (the production path: the kernel runs this, not verify_claims directly)."""
    src = (PACK / "templates" / "verify_cell.py").read_text(encoding="utf-8")
    start, end = src.index("claims = ["), src.index("N_POINTS =")
    src = src[:start] + f"claims = {claims!r}\n" + src[end:].replace("N_POINTS = 12", f"N_POINTS = {n_points}", 1)
    ns = {"DSA_SEED": SEED, "DSA_OUT": str(tmp_path)}
    exec(compile(src, "verify_cell.py", "exec"), ns)                      # the cell is the agent's code; it is ours here
    return json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("path", GOLDENS, ids=lambda p: p.stem)
def test_the_production_cell_gives_each_goldens_truth_counts(path, tmp_path):
    g = load(path)
    out = run_cell(g["params"]["claims"], tmp_path)
    for key, value in g["expect"]["truth"].items():
        if key != "tolerance":
            assert out[key] == value, (key, out[key], value)
    ref = verify_claims(g["params"]["claims"], seed=SEED)
    assert {c["id"]: c["verdict"] for c in out["claims"]} == {c["id"]: c["verdict"] for c in ref["claims"]}
    assert check_verdicts_consistent(out, g["params"]["claims"])["status"] in ("pass", "warn")


def test_the_cell_is_a_thin_call_of_the_reference_and_has_no_second_engine():
    src = (PACK / "templates" / "verify_cell.py").read_text(encoding="utf-8")
    assert "from verify import verify_claims" in src and "parse_expr" not in src and "def decide" not in src


# --- the recipe ---------------------------------------------------------------------------------------------------------------


@pytest.mark.skipif(not (ROOT / "recipes" / "math" / "derivation_check.md").exists(),
                    reason="derivation_check is parked: claims is a json param no recipe slot holds (M5-9, open ruling)")
def test_recipe_slots_map_onto_cookbook_params_and_the_example_names_the_keywords():
    text = (ROOT / "recipes" / "math" / "derivation_check.md").read_text(encoding="utf-8")
    recipe = yaml.safe_load(text.split("---")[1])
    front = yaml.safe_load((ROOT / "cookbooks" / "math" / "derive_verify.md").read_text(encoding="utf-8").split("---")[1])
    assert recipe["cookbook"] == front["id"] and recipe["tier"] == front["tier_min"]
    kind = recipe["slots"]["kind"]
    assert kind["values"] == front["params"]["kind"]["values"]                  # the one slot that is a cookbook param
    for slot in re.findall(r"\{(\w+)\}", recipe["template"]):
        assert slot in recipe["slots"], slot
    example = recipe["example_request"].lower()
    assert any(k in example for k in front["match"]["keywords"])
    assert "derivative" in example and "verify" in example
