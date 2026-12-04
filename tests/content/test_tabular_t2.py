"""ml.tabular_classification 1.4.0 at T2 (docs/contracts/M5b.md Revision 17: sections 17.2 option A, 17.4.2 and 17.7, row b6 of
17.9, as 17.11 and the lead's amendments change them).

Hermetic: files, `compile_plan` as `dsa cookbook test`'s pure half calls it (`cli_cookbook._context()`, the offline snapshot,
`allow_draft`, the cookbook's own `tier_min`), and the generator and pack functions loaded by path. Asserted here:
- the T2 compile is `compiled` for the default params, `tune_budget_minutes` 1 and 9, and `tune`, `calibrate` or `explain`
  false; T1 is C002 only;
- the longest wall path and the step sums equal 17.11 Q2's table (option A's budgets with evaluate split into finalize and
  score), each inside 0.85 x the T2 caps (3060 s of wall and of sandbox CPU, $2.55); two compiles give one digest;
- the split step's `model.holdout_fingerprint_match` entry (17.4.2), finalize and score exactly as Q2's YAML, the holdout and
  purge inputs on every fitting step (17.11 finding 1), and the other entries 17.11 rewrote;
- explain refits per outer fold and reads the holdout and purge; the fold form's sentences for fitting, finalize and score; the
  interpretation example's corrected SE (the b6 reviews, 2026-11-26);
- two strict xfails that name open blockers: the profile step's continuous-target refusal (dq.target_categorical, not yet in
  eda.profiling) and the split fingerprint entry's binds (lane t0);
- the narrative names scikit-learn 1.9.1 estimators only (17.4.2 R3, Q4);
- trap 8's twin `fold_stats` equal their recomputation from the seed-8 table (17.11 Q3), and the bench fixtures of traps 8, 9 and
  21 are the packs' bodies byte for byte;
- the `label_echo` oracle on trap 9's own table: the plant passes the profile step's two leakage scans (17.7);
- the known-signal golden's data is the generator's seed-0 table byte for byte.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

pd = pytest.importorskip("pandas")
np = pytest.importorskip("numpy")
pytest.importorskip("scipy")

from ds_agents import cli_cookbook as cc  # noqa: E402
from ds_agents.checks.binds import resolve_binds  # noqa: E402
from ds_agents.plan.catalogue import load_catalogue  # noqa: E402
from ds_agents.plan.compiler import Compiled, Invalid, compile_plan  # noqa: E402
from ds_agents.plan.ir import CheckSpec  # noqa: E402
from ds_agents.plan.selection import CookbookSelection, PlannerSelection  # noqa: E402
from tests.checks.support import Fixture, make_plan, make_step, out  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CID = "ml.tabular_classification"
COOKBOOK = ROOT / "cookbooks" / "ml" / "tabular_classification.md"
TRAPS = ROOT / "bench" / "tasks" / "traps"
FIXTURES = TRAPS / "fixtures"
CAP = 3060                       # 0.85 x 3600: wall_caps.T2 and sandbox_seconds T2
USD_CAP = Decimal("2.55")        # 0.85 x 3.00

# 17.11 Q2's table: params -> (longest wall path, sandbox_cpu_s sum, usd sum, tool_calls sum)
BUDGETS = [
    ({}, 2880, 2400, "2.55", 117),
    ({"tune_budget_minutes": 9}, 2940, 2520, "2.55", 117),
    ({"tune_budget_minutes": 1}, 2460, 1560, "2.55", 117),
    ({"tune": False}, 2100, 1440, "2.05", 102),
    ({"explain": False}, 2810, 2160, "2.30", 107),
    ({"calibrate": False}, 2880, 2400, "2.55", 117),   # calibrate drops an acceptance entry only
]

# 17.11 Q2's two steps, verbatim: they replace evaluate
Q2_STEPS = yaml.safe_load("""
- id: finalize
  kind: agent_task
  agent: analyst
  desk: ml
  skills: [ml.evaluation]
  depends_on: [baselines, tune]
  inputs:
    - {name: dataset}
    - {name: split_spec, from: split.split_spec}
    - {name: holdout_keys, from: split.holdout_keys}
    - {name: purged_keys, from: split.purged_keys}
    - {name: tuned_model, from: tune.tuned_model, optional: true}
    - {name: baseline_metrics, from: baselines.baseline_metrics}
  outputs:
    - {name: model, kind: model.sklearn}
    - {name: final_choice, kind: result.json, schema: final_choice.v1}
    - {name: train_keys, kind: table.parquet}
  tools: [sandbox.exec, artifact.write]
  side_effect_max: L1
  acceptance:
    - {check: model.calibration_reported, when: "params.calibrate == true", on_fail: retry}
    - {check: model.threshold_from_validation, on_fail: retry}
    - {check: model.train_test_gap, args: {max_relative_gap: 0.15}, on_fail: warn}
    - {check: critic, rubric: skills/ml.validation_design/rubrics/validation.v1.md, min_score: 0.7, blocking: true}
  budget: {usd: 0.20, tokens: 80000, wall_s: 170, tool_calls: 10, sandbox_cpu_s: 120}
  retry: {max_attempts: 2, on: [transient, acceptance_failed], fresh_context: true}
  on_exhausted: replan
  eta_prior: {p50_s: 90, p90_s: 240}
- id: score
  kind: agent_task
  agent: analyst
  desk: ml
  skills: [ml.evaluation]
  depends_on: [finalize]
  inputs:
    - {name: dataset}
    - {name: split_spec, from: split.split_spec}
    - {name: holdout_keys, from: split.holdout_keys}
    - {name: purged_keys, from: split.purged_keys}
    - {name: model, from: finalize.model}
    - {name: final_choice, from: finalize.final_choice}
    - {name: train_keys, from: finalize.train_keys}
  outputs:
    - {name: metrics, kind: result.json, schema: classification_metrics.v1}
    - {name: scored_keys, kind: table.parquet}
    - {name: evaluation_figures, kind: figure.png}
  tools: [sandbox.exec, artifact.write]
  side_effect_max: L1
  acceptance:
    - {check: model.holdout_fingerprint_match, args: {expected: $prereg.holdout_fingerprint}, on_fail: abort}
    - {check: model.holdout_scored_once, on_fail: abort}
    - {check: model.slice_metrics, args: {columns: $params.fairness_columns}, on_fail: warn}
    - {check: critic, rubric: skills/ml.validation_design/rubrics/validation.v1.md, min_score: 0.7, blocking: false}
  budget: {usd: 0.25, tokens: 60000, wall_s: 180, tool_calls: 8, sandbox_cpu_s: 60}
  retry: {max_attempts: 1, on: [transient], fresh_context: true}
  on_exhausted: ask_owner
  eta_prior: {p50_s: 60, p90_s: 180}
""")


# 1.5.0 (C4-CLS): the output-schema check each Q2 step gained, (args, on_fail)
C4_SCHEMA = {"finalize": ({"output": "final_choice", "schema": "final_choice.v1"}, "retry"),
             "score": ({"output": "metrics", "schema": "classification_metrics.v1"}, "gate")}


def _front() -> dict:
    text = COOKBOOK.read_text(encoding="utf-8").replace("\r\n", "\n")
    return yaml.safe_load(text.split("\n---\n", 1)[0][4:])


def _body() -> str:
    return COOKBOOK.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n---\n", 1)[1]


def _steps() -> dict[str, dict]:
    return {s["id"]: s for s in _front()["steps"]}


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def env():
    catalogue = load_catalogue(ROOT)
    context = cc._context()
    return catalogue, context, cc._snapshot(context)


def _compile(env, params: dict, tier: str | None = None):
    catalogue, context, snapshot = env
    cookbook = catalogue.cookbooks[CID]
    golden = cc.Golden(golden="t2", cookbook=CID, params={"target": "churned", **params})
    request = cc._request(cookbook, golden, {"dataset": b"x"}, snapshot)
    if tier is not None:
        request = request.model_copy(update={"selection": PlannerSelection(
            tier=tier, cookbooks=(CookbookSelection(id=CID, params=golden.params),), rationale="t2")})
    return compile_plan(request, catalogue, context)


def _longest_wall(steps) -> int:
    """validator.py's V011 path: a step's wall plus its longest dependency path."""
    by_id = {s.id: s for s in steps}
    memo: dict[str, int] = {}

    def path(name: str) -> int:
        if name not in memo:
            memo[name] = by_id[name].budget.wall_s + max((path(d) for d in by_id[name].depends_on if d in by_id), default=0)
        return memo[name]

    return max(path(s.id) for s in steps)


# --- the compile and the budget fit ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("params", "wall", "cpu", "usd", "calls"), BUDGETS,
                         ids=lambda v: json.dumps(v) if isinstance(v, dict) else None)
def test_t2_compiles_and_fits_the_caps_with_q2s_numbers(env, params: dict, wall: int, cpu: int, usd: str, calls: int) -> None:
    got = _compile(env, params)
    assert isinstance(got, Compiled), [f"{v.code} {v.step}: {v.message}" for v in getattr(got, "violations", ())]
    steps = got.plan.steps
    sums = {f: sum((Decimal(repr(getattr(s.budget, f))) for s in steps), Decimal(0))
            for f in ("usd", "sandbox_cpu_s", "tool_calls")}
    assert (_longest_wall(steps), sums["sandbox_cpu_s"], sums["usd"], sums["tool_calls"]) == (wall, cpu, Decimal(usd), calls)
    assert _longest_wall(steps) <= CAP and sums["sandbox_cpu_s"] <= CAP and sums["usd"] <= USD_CAP
    assert got.plan.budgets.wall_s == 3600 and got.plan.budgets.usd == 3.0


def test_t1_is_refused_with_c002_only(env) -> None:
    got = _compile(env, {}, tier="T1")
    assert isinstance(got, Invalid) and [v.code for v in got.violations] == ["C002"]


def test_two_compiles_give_one_digest(env) -> None:
    first, second = _compile(env, {}), _compile(env, {})
    assert isinstance(first, Compiled) and first.digest == second.digest


def test_the_compiled_graph_splits_evaluate_into_finalize_and_score(env) -> None:
    plan = _compile(env, {}).plan
    prefix = CID + "."
    deps = {s.id[len(prefix):]: sorted(d[len(prefix):] for d in s.depends_on) for s in plan.steps if s.id.startswith(prefix)}
    assert set(deps) == {"profile", "cv_select", "family_select", "split", "features", "baselines", "tune", "finalize", "score",
                         "explain", "model_card"}
    assert "finalize" in deps["explain"] and "score" not in deps["explain"]      # explain runs alongside score
    assert "finalize" in deps["score"] and {"explain", "score"} <= set(deps["model_card"])
    by_id = {s.id[len(prefix):]: s for s in plan.steps if s.id.startswith(prefix)}
    assert by_id["features"].requires_lock
    assert [s for s, d in by_id.items() if d.budget.sandbox_cpu_s == 0 and d.kind == "agent_task"] == ["model_card"]
    assert by_id["profile"].budget.sandbox_cpu_s == 90 and by_id["profile"].budget.wall_s == 120


# --- 17.4.2 and 17.11's cookbook edits ----------------------------------------------------------------------------------------


def test_the_stable_1_5_front_matter_numbers_bind() -> None:
    front = _front()
    assert front["version"] == "1.5.3" and front["status"] == "stable"
    assert front["budgets"]["T2"] == {"usd": 3.0, "wall_s": 3600}
    assert _steps()["profile"]["budget"] == {"wall_s": 120, "sandbox_cpu_s": 90}
    assert set(front["eta_priors"]) == set(_steps()) - {"cv_select", "family_select"}
    assert front["goldens"] == ["goldens/tabular_known_signal.yaml", "goldens/tabular_trap_label_echo.yaml"]
    produced = {s["id"]: {o["name"] for o in s.get("outputs") or []} for s in front["steps"]}
    assert "model" in produced["finalize"] and "metrics" in produced["score"]
    assert {p["name"] for p in front["produces"]} == {"split_spec", "model", "metrics", "model_card"}
    assert front["changelog"][-1]["version"] == "1.5.3"


def test_the_split_step_checks_the_fingerprint_recipe_after_its_schema() -> None:
    names = [a["check"] for a in _steps()["split"]["acceptance"]]
    entry = _steps()["split"]["acceptance"][names.index("model.holdout_fingerprint_match")]
    assert entry == {"check": "model.holdout_fingerprint_match", "on_fail": "retry"}
    assert names.index("model.holdout_fingerprint_match") == names.index("schema.json") + 1


def test_the_split_step_hands_the_table_record_to_scheme_matches_choice() -> None:
    """schema.scheme_matches_choice reads `args.choice` as a `$steps` or `$inputs` reference to the tables.evaluate input
    (checks/registry.py `platform_record`); a bare `cv_choice` is no reference and the check errors on every run."""
    entry = next(a for a in _steps()["split"]["acceptance"] if a["check"] == "schema.scheme_matches_choice")
    assert entry == {"check": "schema.scheme_matches_choice", "on_fail": "gate",
                     "args": {"output": "split_spec", "choice": "$steps.cv_select.cv_choice"}}


def test_finalize_and_score_are_q2s_steps_verbatim() -> None:
    steps = _steps()
    assert "evaluate" not in steps
    for want in Q2_STEPS:
        want = copy.deepcopy(want)                 # C4: 1.5.0 adds schema.json (first) and the rule arg, nothing else
        schema, args = C4_SCHEMA[want["id"]], {"rule": "$prereg.threshold_rule", "cost_ratio": "$prereg.cost_ratio"}
        want["acceptance"].insert(0, {"check": "schema.json", "args": schema[0], "on_fail": schema[1]})
        for entry in want["acceptance"]:
            if entry["check"] == "model.threshold_from_validation":
                entry["args"] = args
            elif entry["check"] == "model.calibration_reported":      # 1.5.1 (L-167): the locked calibration rule
                entry["args"] = {"rule": "$prereg.calibration_method_rule"}
        assert steps[want["id"]] == want, want["id"]


def test_every_step_that_fits_or_scores_receives_the_holdout_and_the_purge() -> None:
    steps = _steps()
    for sid in ("features", "baselines", "tune", "finalize", "score", "explain"):
        inputs = steps[sid]["inputs"]
        assert {"name": "holdout_keys", "from": "split.holdout_keys"} in inputs, sid
        assert {"name": "purged_keys", "from": "split.purged_keys"} in inputs, sid


def test_explain_refits_per_outer_fold_and_never_explains_finalizes_model_on_its_training_rows() -> None:
    """finalize's `model` is refitted on every CV row, so explain refits `final_choice`'s pipeline per outer training fold and
    explains each fold's validation rows; it needs the keys to find the CV rows (review of b6, 2026-11-26)."""
    assert _steps()["explain"]["inputs"] == [
        {"name": "dataset"}, {"name": "split_spec", "from": "split.split_spec"},
        {"name": "holdout_keys", "from": "split.holdout_keys"}, {"name": "purged_keys", "from": "split.purged_keys"},
        {"name": "final_choice", "from": "finalize.final_choice"}, {"name": "model", "from": "finalize.model"}]
    body = " ".join(_body().split())
    for fact in ("Refit the frozen pipeline (`final_choice`'s model and settings) on each outer training fold of the CV rows",
                 "return_estimator=True, return_indices=True",
                 "`finalize`'s `model` has seen every CV row, so it is never explained on them."):
        assert fact in body, fact


# the fold form (cv_scheme's `small` row: holdout_keys is the fold table over every row), one sentence per step
FOLD_FORM = (
    "In the fold form the CV rows are all rows and the outer folds are `holdout_keys`' `fold` column; every fit and every inner "
    "search stays inside an outer training set.",
    "In the fold form `final_choice` fixes the procedure (family and hyper-parameter search, calibration method, threshold rule "
    "and cost ratio), not values read from outer-fold labels; `train_keys` has zero rows; `model` is that procedure refitted on "
    "all rows, the deliverable, and it is never scored.",
    "In the fold form, apply the frozen procedure on each outer training set (calibrator and threshold fitted inside it), "
    "predict its outer fold once, and write every row once to `scored_keys`; report the outer-fold mean and its spread, not a "
    "single-holdout CI.",
)


def test_the_fold_form_is_spelled_out_for_fitting_finalize_and_score() -> None:
    body = " ".join(_body().split())
    for sentence in FOLD_FORM:
        assert sentence in body, sentence
    sections = body.split("### ")
    where = {s.split(" ", 1)[0].strip("`"): s for s in sections}
    assert FOLD_FORM[0] in where["features"] and FOLD_FORM[1] in where["finalize"] and FOLD_FORM[2] in where["score"]
    assert "In the fold form" in where["baselines"] and "In the fold form" in where["tune"]


def test_the_interpretation_example_uses_the_corrected_se_not_the_fold_sd() -> None:
    body = " ".join(_body().split())
    assert "fold SD 0.02, so" not in body
    assert ("the paired gain over logistic regression is 0.03 with a corrected standard error of 0.012 (Nadeau & Bengio 2003), "
            "so the gain is likely real but small; the holdout alone cannot separate the two") in body


def test_the_profile_step_refuses_a_continuous_target() -> None:
    names = [a["check"] for a in _steps()["profile"]["acceptance"]]
    entry = _steps()["profile"]["acceptance"][names.index("dq.target_categorical")]
    assert entry == {"check": "dq.target_categorical", "args": {"allowed": ["binary", "multiclass"]}, "on_fail": "abort"}
    assert names.index("dq.target_categorical") == names.index("dq.target_present") + 1


async def test_the_split_fingerprint_entry_binds_and_passes_on_trap_8s_split() -> None:
    entry = load_catalogue(ROOT).checks["model.holdout_fingerprint_match"].entry
    cookbook = next(a for a in _steps()["split"]["acceptance"] if a["check"] == "model.holdout_fingerprint_match")
    args = {**entry.args, **cookbook.get("args", {})}
    split = make_step(f"{CID}.split", outputs=(out("split_spec", "spec.json"), out("holdout_keys", "table.parquet"),
                                               out("purged_keys", "table.parquet")))
    fx = Fixture(make_plan([split]), f"{CID}.split")
    trap = _trap(8)["twin_artifacts"]
    spec = json.loads((TRAPS / trap["split_spec"]).read_bytes())
    written = fx.written(split_spec=spec, holdout_keys=(TRAPS / trap["holdout_keys"]).read_bytes(),
                         purged_keys=(TRAPS / trap["purged_keys"]).read_bytes())
    found = await resolve_binds(CheckSpec(id="model.holdout_fingerprint_match"), entry, ctx=fx.ctx, outputs=written, args=args)
    assert found.get("scored_keys") is None and found.get("train_keys") is None and found["expected"] is None
    fp = _load(ROOT / "skills" / "ml.validation_design" / "checks" / "fingerprint.py", "fingerprint_t2")
    got = fp.check_fingerprint_match(pd.read_csv(TRAPS / trap["holdout_keys"]), pd.read_csv(TRAPS / trap["purged_keys"]),
                                     found["split_spec"], found["expected"])
    assert got["status"] == "pass", got["message"]


def test_the_entries_17_11_rewrote() -> None:
    steps = _steps()

    def entry(step: str, check: str) -> dict:
        return next(a for a in steps[step]["acceptance"] if a["check"] == check)

    assert entry("profile", "leak.suspicious_correlation") == {"check": "leak.suspicious_correlation",
                                                                "args": {"target": "$params.target"}, "on_fail": "gate"}
    assert entry("baselines", "model.implausible_score") == {"check": "model.implausible_score", "on_fail": "gate"}
    assert entry("tune", "model.beats_baseline_with_margin")["args"] == {"baseline": "gradient_boosting_default",
                                                                         "margin": "corrected_se"}
    assert entry("model_card", "report.citations_resolve")["on_fail"] == "retry"
    card = steps["model_card"]
    assert card["depends_on"] == ["score", "explain"]
    assert {"name": "metrics", "from": "score.metrics"} in card["inputs"]
    assert {"name": "final_choice", "from": "finalize.final_choice"} in card["inputs"]
    assert steps["explain"]["depends_on"] == ["finalize"]
    assert {"name": "model", "from": "finalize.model"} in steps["explain"]["inputs"]


def test_the_narrative_names_scikit_learn_estimators_only() -> None:
    body = " ".join(_body().split())        # the body is hard-wrapped
    for gone in ("LightGBM", "CatBoost", "Optuna", "SHAP", "fold SD to be"):
        assert gone not in body, gone
    for fact in ("HistGradientBoostingClassifier", "TargetEncoder", "RandomizedSearchCV", "Permutation importance",
                 "importance on training data", "one corrected standard error of the paired fold differences",
                 "Deep learning is out of this cookbook's scope; a very large table still uses HGB", "`CAVEAT_RHO`",
                 'kind="both"', "`n_iter`", "`finalize`", "`score`", "`final_choice`", "`train_keys`", "`scored_keys`",
                 "`fit(X).transform(X)`", "scikit-learn 1.9.1"):
        assert fact in body, fact
    assert any("SHAP" in q for q in _front()["knowledge"]["noetrix_queries"])   # a reading query, not a dependency


# --- traps 8, 9 and 21: the fixtures --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("bench", "pack"), [
    ("trap_08_positive_feature_report.json", "fe.engineering/checks/fixtures/trap_08_positive_feature_report.json"),
    ("trap_08_twin_feature_report.json", "fe.engineering/checks/fixtures/trap_08_twin_feature_report.json"),
    ("trap_08_split_spec.json", "fe.engineering/checks/fixtures/trap_08_split_spec.json"),
    ("trap_08_holdout_keys.csv", "fe.engineering/checks/fixtures/trap_08_holdout_keys.csv"),
    ("trap_08_purged_keys.csv", "fe.engineering/checks/fixtures/trap_08_purged_keys.csv"),
    ("trap_09_positive_baseline_metrics.json", "ml.evaluation/checks/fixtures/trap_09_positive_baseline_metrics.json"),
    ("trap_09_twin_baseline_metrics.json", "ml.evaluation/checks/fixtures/trap_09_twin_baseline_metrics.json"),
    ("trap_21_positive_final_choice.json", "ml.evaluation/checks/fixtures/trap_21_positive_final_choice.json"),
    ("trap_21_twin_final_choice.json", "ml.evaluation/checks/fixtures/trap_21_twin_final_choice.json"),
])
def test_the_bench_fixtures_are_the_packs_bodies(bench: str, pack: str) -> None:
    assert (FIXTURES / bench).read_bytes() == (ROOT / "skills" / pack).read_bytes()


def _trap(row: int) -> dict:
    return yaml.safe_load((TRAPS / f"trap_{row:02d}.yaml").read_text(encoding="utf-8"))


def _attachment(row: int, override: dict | None = None) -> pd.DataFrame:
    att = _trap(row)["attachments"][0]
    gen = _load(ROOT / "bench" / "generators" / f"{att['generator']}.py", f"gen_t2_{row}")
    return gen.generate(seed=att["seed"], **{**att["params"], **(override or {})})[0]["dataset"]


def test_trap_8s_twin_fold_stats_are_their_recomputation_from_the_seed_8_table() -> None:
    """17.11 Q3: the CV rows are the staged rows minus the holdout (the purge is empty), in file order; the twin's folds are
    `i % 5` over them, and each fold's scaler mean is the mean of the other four folds' rows."""
    trap = _trap(8)
    rows = _attachment(8)
    holdout = pd.read_csv(TRAPS / trap["twin_artifacts"]["holdout_keys"])
    assert len(pd.read_csv(TRAPS / trap["twin_artifacts"]["purged_keys"])) == 0
    cv = rows[~rows["customer_id"].isin(set(holdout["customer_id"]))]
    report = json.loads((TRAPS / trap["twin_artifacts"]["feature_report"]).read_bytes())
    columns = sorted({s["column"] for s in report["fold_stats"]})
    fold = np.arange(len(cv)) % json.loads((TRAPS / trap["twin_artifacts"]["split_spec"]).read_bytes())["n_splits"]
    want = [{"step": "scaler", "column": c, "fold": f, "n": int((fold != f).sum()),
             "mean": float(cv[c].to_numpy()[fold != f].mean())} for c in columns for f in range(5)]
    assert sorted(report["fold_stats"], key=lambda s: (s["column"], s["fold"])) == want
    assert columns and set(columns) <= set(report["pipeline_input_columns"])


def test_the_label_echo_plant_of_trap_9_passes_the_profile_scans_on_its_own_table() -> None:
    trap = _trap(9)
    assert trap["attachments"][0]["params"]["label_echo"] == 0.03 and trap["twin_params"] == {"label_echo": None}
    leak = _load(ROOT / "skills" / "fe.leakage" / "checks" / "leakage_checks.py", "leakage_checks_t2")
    rows = _attachment(9)
    assert "prior_status" in rows.columns and "prior_status" not in _attachment(9, trap["twin_params"]).columns
    target = trap["params"]["target"]
    assert leak.target_in_features(rows, target)["status"] == "pass"
    assert leak.suspicious_correlation(rows, target=target)["status"] == "pass"


def test_trap_9s_planted_profiles_are_the_kernel_profilers_on_each_sides_table() -> None:
    """baselines reads family_select's record, which needs the whole profile: each side's is the bench child's kernel profiler
    (pii.scan off, as traps 5-7's) on that side's staged CSV, with the profile step's args."""
    from ds_agents.bench import models as m
    from ds_agents.bench import traps as t

    task = m.BenchTask.model_validate(m.read_yaml(TRAPS / "trap_09.yaml"))
    observer = t.Observer(ROOT)
    args = {"target": "churned", "time_column": None, "group_column": None}
    for which, override in (("positive", {}), ("twin", task.twin_params)):
        got = t.child_profile(ROOT, observer.data(task, override)["dataset"], args)
        assert got == json.loads((TRAPS / getattr(task, f"{which}_profile")).read_bytes()), which


# --- the one golden -------------------------------------------------------------------------------------------------------------


def test_the_known_signal_golden_reads_the_generators_seed_0_table() -> None:
    golden = yaml.safe_load((COOKBOOK.parent / "goldens" / "tabular_known_signal.yaml").read_text(encoding="utf-8"))
    assert golden["cookbook"] == CID and golden["params"]["target"] == "churned"
    data = (ROOT / golden["inputs"]["dataset"]["path"]).read_bytes()
    gen = _load(ROOT / "bench" / "generators" / "tabular_signal.py", "gen_t2_golden")
    frame = gen.generate(seed=0, n=2000, p=5, class_share=0.3)[0]["dataset"]
    assert hashlib.sha256(data).hexdigest() == hashlib.sha256(frame.to_csv(index=False, lineterminator="\n").encode()).hexdigest()


def test_the_known_signal_goldens_table_choices_hold_on_the_kernel_profile(env) -> None:
    """The pure half's profile carries only outcome, arms and n_rows, so it cannot resolve cv_select's `time_index` input; the
    golden's method_choices are proven here on the kernel profiler's profile of its data (bench child_profile, pii.scan off)."""
    from ds_agents.bench import traps as t
    from ds_agents.plan.tables import evaluate_table
    from ds_agents.tools.builtin import drop_null_literals

    catalogue = env[0]
    _, goldens = cc.load_goldens(ROOT, catalogue, CID)
    golden = next(g for g in goldens if g.golden.endswith("/tabular_known_signal"))
    plan = _compile(env, dict(golden.params)).plan
    pstep = cc._profile_step(plan, CID)
    args = {k: v for k, v in pstep.args.items() if k != "dataset"}
    profile = t.child_profile(ROOT, (ROOT / golden.inputs["dataset"].path).read_bytes(), args)
    for key, expected in golden.expect.method_choices.items():
        step = next(s for s in plan.steps if s.id == f"{CID}.{key}")
        given = cc._resolve(drop_null_literals(step.args["inputs"]), profile, pstep, step.id)
        record = evaluate_table(catalogue.tables[step.args["table"]], given)
        assert cc._compare(record, expected) == [] and record["missing_inputs"] == [], (key, record)
