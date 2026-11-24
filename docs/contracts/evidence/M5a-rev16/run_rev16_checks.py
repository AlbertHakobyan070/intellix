"""Rev16 M5-2 ruling 4: run the pack's claimed G-case results and O4's case for real (records from the real table)."""
import importlib.util as U
import json
import sys
from pathlib import Path

R = Path(__file__).resolve().parents[4]
K = R / "skills/stats.test_selection"
sys.path.insert(0, str(R / "src"))
from ds_agents.plan.ir import MethodChoice  # noqa: E402
from ds_agents.plan.tables import evaluate_table, load_table  # noqa: E402


def ld(name):
    s = U.spec_from_file_location(name, K / "checks" / f"{name}.py")
    m = U.module_from_spec(s)
    s.loader.exec_module(m)
    return m


hc, TB = ld("hypothesis_checks"), load_table(K / "tables/test_selector.csv", root=R, pack="stats.test_selection")
# rule -> (outcome type, groups, n_min, skew_severe), unpaired; rec() asserts the row reached
RW = {"cont1": ("continuous", 1, 50, False), "ord_tie": ("ordinal", 1, 50, False),
      "contk": ("continuous", 3, 50, False), "ord2": ("ordinal", 2, 50, False),
      "default": ("multivariate", 2, 50, False), "count": ("count", 2, 50, False),
      "cont2_tiny_skew": ("continuous", 2, 5, True), "ord2_small": ("ordinal", 2, 5, False),
      "bin_tie": ("binary", 1, 50, False), "cont2": ("continuous", 2, 50, False)}


def rec(rule, chosen=None, resolved=False):
    """evaluate_table's record as a valid MethodChoice: T1 shape (selected.test tie), or resolved (selected.test = chosen)."""
    t, g, n, s = RW[rule]
    i = {"profile": {"outcome": {"type": t}, "n_min": n, "skew_severe": s, "min_expected_count": 10},
         "design": {"groups": g, "paired": False}}
    d = evaluate_table(TB, i)
    assert d["rule_id"] == rule, (rule, d["rule_id"])
    d.update(choice_id="ht.select:test_selector.csv", inputs=i, decided_by="owner" if chosen else "table", chosen=chosen)
    if resolved:
        d["selected"] = {**d["selected"], "test": chosen}
    return MethodChoice.model_validate(d).model_dump(mode="json")


NF = {"method_used": "none", "not_run_reason": "non_finite_no_fallback", "primary_statistic": None}
NF2 = {**NF, "fallback_statistic": None}
PE = {"method_used": "poisson_exact_test", "fallback_reason": "zero_arm_total"}
W = "wilson_interval_only"
TIE = {"rule_id": "bin_tie", "tie": True, "chosen": None, "selected": {"test": "tie"}}  # test_hypothesis_checks.py:32
CH = {"rule_id": "cont2", "tie": False,  # test_hypothesis_checks.py:26-30
      "selected": {"test": "welch_t", "fallback": "mann_whitney_u", "effect_size": "mean_difference"}}
MW = {"method_used": "mann_whitney_u", "estimate": 0.3, "ci": [0.01, 0.6], "ci_level": 0.95, "p": 0.03}
C = [  # MW: test_hypothesis_checks.py:126
    ("G-A t1", "pass", rec("cont1", "one_sample_t"), NF2),
    ("G-A resolved", "pass", rec("cont1", "one_sample_t", True), NF2),
    ("G-A probe, test-file tie shape", None, {**TIE, "rule_id": "cont1", "chosen": "one_sample_t"}, NF2),
    ("G-B t1", "fail", rec("ord_tie", "sign_test"), NF),
    ("G-C", "pass", rec("contk"),
     {"method_used": "kruskal_wallis", "fallback_reason": "zero_arm_total", "arm_totals": {"a": 0, "b": 3.2, "c": 1.1}}),
    ("G-D", "pass", rec("ord2"), {"method_used": "brunner_munzel_studentized_permutation",
                                  "fallback_reason": "non_finite_statistic", "primary_statistic": "2.1"}),
    ("G-F none tie", None, rec("default"), {"method_used": "none", "not_run_reason": "tie"}),
    ("G-F welch_t", None, rec("default"), {"method_used": "welch_t"}),
    ("G-F non_finite_no_fallback", "fail", rec("default"), NF),
    ("G-I cont2_tiny_skew", "pass", rec("cont2_tiny_skew"), NF),
    ("G-I ord2_small", "pass", rec("ord2_small"), NF),
    ("G-J t1", "fail", rec("bin_tie", W), NF),
    ("G-J resolved", "fail", rec("bin_tie", W, True), NF),
    ("G-J probe, + fallback_statistic null", "pass", rec("bin_tie", W), NF2),
    ("G-J probe, test-file tie shape", "pass", {**TIE, "chosen": W}, NF),
    ("G-K cont2 constant_value true", "fail", rec("cont2"),
     {"method_used": "none", "not_run_reason": "constant_sample", "constant_value": True}),
    ("G-K count arm_totals a false", "pass", rec("count"), {**PE, "arm_totals": {"a": False, "b": 4}}),
    ("G-K count only n, a 0", "pass", rec("count"), {**PE, "n": {"a": 0, "b": 5}}),
    ("G-K count arm_totals a 0", "pass", rec("count"), {**PE, "arm_totals": {"a": 0, "b": 4}}),
    (":138", "pass", CH, {**MW, "fallback_reason": "zero_arm_total", "arm_totals": {"a": 0, "b": 4}}),
]
bad = 0
for cid, claim, ch, res in C:
    got = hc.method_matches_choice(res, ch)
    v = "info" if claim is None else ("MATCH" if got["status"] == claim else "MISMATCH")
    bad += v == "MISMATCH"
    sel = ch["selected"]
    print(f"{cid} | rule {ch.get('rule_id')} tie {ch.get('tie')} chosen {ch.get('chosen')} "
          f"test {sel.get('test')} fallback {sel.get('fallback')}")
    print(f"  result {json.dumps(res)}\n  pack -> {got['status']}: {got['message']} | claim {claim} | {v}")
ts = ld("two_sample")
a, b = [float(v) for v in range(11, 21)], [float(v) for v in range(1, 11)]
for cid, x, y in (("O4 10 v 10, x above y", a, b), ("O4 10 v 10, x below y", b, a), ("O4 5 v 5, x above y", a[:5], b[:5])):
    got = ts.mann_whitney_cliffs(x, y)
    e = got["details"]
    v = "MATCH" if got["status"] == "pass" and e["ci_cliffs_delta"][0] == e["ci_cliffs_delta"][1] else "EDGE"
    print(f"{cid} -> {got['status']}, delta {e['cliffs_delta']}, ci {e['ci_cliffs_delta']}, p {e['p_value']:.3g}, "
          f"warnings {e['warnings']} | claim zero-width, pass | {v}")
sep = {"method_used": "brunner_munzel_studentized_permutation", "effect_size": "cliffs_delta", "estimate": 1.0,
       "ci_method": "brunner_munzel_ci_for_delta", "ci": [1.0, 1.0], "ci_level": 0.95, "p": 0.008,
       "n": {"a": 5, "b": 5}, "limitations": ["complete separation"]}
got = hc.effect_ci_present(sep, rec("cont2_tiny_skew"), 0.05)
print(f"O4 probe, effect_ci_present on cont2_tiny_skew {json.dumps(sep)}\n  -> {got['status']}: {got['message']}")
print(f"mismatches: {bad}")
sys.exit(1 if bad else 0)
