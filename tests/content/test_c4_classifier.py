"""ml.tabular_classification 1.5.0, stable for checkpoint C1 demo job (c) (ADR-0019 item 2(c); methodologist review items).

Hermetic: the cookbook's text and front matter, `compile_plan` as `dsa cookbook test`'s pure half calls it, the pack's check
function loaded by path, and the goldens' data against the generator. Pinned here:
- threshold_rule and cost_ratio params (cost_ratio `required_if` the rule is `cost`), both in the pre-registration, the finalize
  step's threshold check receiving the pre-registered rule, and the check comparing it with the reported one;
- schema.json on baselines and finalize (retry) and on score (gate, never retry);
- the calibration rule (sigmoid under 1000 calibration rows, else isotonic) locked and in the procedure; pr_auc defined as
  average_precision_score; the model card's M1 limitation; id columns dropped by `features`;
- the version, status and changelog; the trap golden (trap 9's table) and the known-signal golden's truth block.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

pd = pytest.importorskip("pandas")
np = pytest.importorskip("numpy")

from ds_agents import cli_cookbook as cc  # noqa: E402
from ds_agents.plan.catalogue import load_catalogue  # noqa: E402
from ds_agents.plan.compiler import Compiled, NeedsAnswers, compile_plan  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CID = "ml.tabular_classification"
COOKBOOK = ROOT / "cookbooks" / "ml" / "tabular_classification.md"
GOLDENS = COOKBOOK.parent / "goldens"
CHECKS = ROOT / "skills" / "ml.evaluation" / "checks" / "evaluation_checks.py"


def _text() -> str:
    return COOKBOOK.read_text(encoding="utf-8").replace("\r\n", "\n")


def _front() -> dict:
    return yaml.safe_load(_text().split("\n---\n", 1)[0][4:])


def _body() -> str:
    return _text().split("\n---\n", 1)[1]


def _steps() -> dict[str, dict]:
    return {s["id"]: s for s in _front()["steps"]}


def _section(title: str) -> str:
    """The body text of one `### title` section."""
    body = _body()
    start = body.index(f"### `{title}`")
    nxt = body.find("\n### ", start + 1)
    return body[start:nxt if nxt != -1 else len(body)]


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


def _compile(env, params: dict):
    catalogue, context, snapshot = env
    golden = cc.Golden(golden="c4", cookbook=CID, params={"target": "churned", **params})
    request = cc._request(catalogue.cookbooks[CID], golden, {"dataset": b"x"}, snapshot)
    return compile_plan(request, catalogue, context)


def _plan_steps(env, params: dict | None = None) -> dict:
    got = _compile(env, params or {})
    assert isinstance(got, Compiled), getattr(got, "violations", got)
    return {s.id.removeprefix(CID + "."): s for s in got.plan.steps if s.id.startswith(CID + ".")}


# --- item 8: version, status, changelog ----------


def test_version_status_and_changelog() -> None:
    front = _front()
    assert front["version"] == "1.5.3" and front["status"] == "stable"
    assert front["changelog"][-1]["version"] == "1.5.3" and str(front["changelog"][-1]["date"]) == "2026-12-04"
    last = next(e for e in front["changelog"] if e["version"] == "1.5.1")
    assert last["version"] == "1.5.1" and "calibration_method_rule" in last["note"] and "`prereg`" in last["note"]
    note = next(e for e in front["changelog"] if e["version"] == "1.5.0")["note"]
    assert "C1" in note and "measured live T2 run" in note and "returns to draft" in note and "M1" in note
    assert len(front["goldens"]) == 2 and "goldens/tabular_trap_label_echo.yaml" in front["goldens"]


# --- item 1 (M2): the threshold rule is locked ----------


def test_threshold_rule_and_cost_ratio_params() -> None:
    params = _front()["params"]
    rule = params["threshold_rule"]
    assert (rule["type"], rule["values"], rule["default"]) == ("enum", ["f1_max", "youden", "cost"], "f1_max")
    cost = params["cost_ratio"]
    assert cost["type"] == "float" and cost["required_if"] == "params.threshold_rule == 'cost'" and "default" not in cost


def test_the_rule_is_in_the_preregistration_and_the_compiled_plan(env) -> None:
    prereg = _front()["preregistration"]
    assert prereg["threshold_rule"] == "$params.threshold_rule" and prereg["cost_ratio"] == "$params.cost_ratio"
    got = _compile(env, {})
    assert isinstance(got, Compiled)
    locked = got.plan.preregistration.locked
    assert locked["threshold_rule"] == "f1_max" and locked["cost_ratio"] is None
    assert "calibration_method_rule" in locked


def test_cost_without_a_ratio_asks_and_with_one_compiles(env) -> None:
    assert isinstance(_compile(env, {"threshold_rule": "cost"}), NeedsAnswers)
    got = _compile(env, {"threshold_rule": "cost", "cost_ratio": 5})
    assert isinstance(got, Compiled) and got.plan.preregistration.locked["cost_ratio"] == 5
    assert isinstance(_compile(env, {"threshold_rule": "youden"}), Compiled)


@pytest.mark.parametrize("ratio", [0, -1, -0.5])
def test_a_cost_ratio_at_or_below_zero_does_not_compile(env, ratio) -> None:
    # ParamSpec has an inclusive `min` only, so the bound is `forbidden_if: params.cost_ratio <= 0` on the param itself
    assert "params.cost_ratio <= 0" in _front()["params"]["cost_ratio"]["forbidden_if"]
    for rule in ("cost", "f1_max"):
        got = _compile(env, {"threshold_rule": rule, "cost_ratio": ratio})
        assert not isinstance(got, Compiled), (rule, ratio)
    assert isinstance(_compile(env, {"threshold_rule": "cost", "cost_ratio": 0.01}), Compiled)


async def test_an_omitted_rule_and_ratio_resolve_to_null_through_the_runner(env) -> None:
    from ds_agents.checks.binds import resolve_binds
    from ds_agents.plan.ir import CheckSpec
    from tests.checks.support import Fixture, make_plan, make_step, out

    entry = env[0].checks["model.threshold_from_validation"].entry
    step = make_step(f"{CID}.finalize", outputs=(out("final_choice", "result.json"),))
    fx = Fixture(make_plan([step]), f"{CID}.finalize")
    written = fx.written(final_choice=_choice("f1_max"))
    found = await resolve_binds(CheckSpec(id="model.threshold_from_validation"), entry, ctx=fx.ctx, outputs=written,
                                args={**entry.args})
    assert found["rule"] is None and found["cost_ratio"] is None
    ev = _load(CHECKS, "ev_c4_runner")
    assert ev.check_threshold_from_validation(found["choice"], found["rule"], found["cost_ratio"])["status"] == "pass"


def test_finalize_hands_the_preregistered_rule_to_the_threshold_check(env) -> None:
    entry = next(a for a in _steps()["finalize"]["acceptance"] if a["check"] == "model.threshold_from_validation")
    want = {"rule": "$prereg.threshold_rule", "cost_ratio": "$prereg.cost_ratio"}
    assert entry["args"] == want and entry["on_fail"] == "retry"
    checks = {c.id: c for c in _plan_steps(env)["finalize"].checks}
    assert checks["model.threshold_from_validation"].args == want


def _choice(rule: str, cost_ratio=None) -> dict:
    return {"threshold": {"value": 0.31, "chosen_on": "validation_folds", "cost_ratio": cost_ratio, "rule": rule}}


def test_the_check_compares_the_reported_rule_with_the_preregistered_one() -> None:
    ev = _load(CHECKS, "ev_c4")
    ok = ev.check_threshold_from_validation(_choice("f1_max"), "f1_max")
    assert ok["status"] == "pass" and ok["details"]["rule"] == "f1_max"
    bad = ev.check_threshold_from_validation(_choice("youden"), "f1_max")
    assert bad["status"] == "fail" and "youden" in bad["message"] and "f1_max" in bad["message"]
    # an unreadable rule on either side is an input problem, never a pass
    assert ev.check_threshold_from_validation(_choice("f1_max"), "mystery")["status"] == "error"
    assert ev.check_threshold_from_validation({"threshold": {"chosen_on": "validation_folds"}}, "f1_max")["status"] == "error"
    # the cost rule needs the cost ratio the analyst used
    assert ev.check_threshold_from_validation(_choice("cost", 5.0), "cost", 5.0)["status"] == "pass"
    assert ev.check_threshold_from_validation(_choice("cost", 4.0), "cost", 5.0)["status"] == "fail"      # not the locked ratio
    assert ev.check_threshold_from_validation(_choice("cost", None), "cost", 5.0)["status"] == "fail"
    assert ev.check_threshold_from_validation(_choice("cost", 5.0), "cost")["status"] == "error"          # no locked ratio
    # the threshold must still come from the validation folds
    wrong = _choice("f1_max")
    wrong["threshold"]["chosen_on"] = "holdout"
    assert ev.check_threshold_from_validation(wrong, "f1_max")["status"] == "fail"


def test_the_procedure_names_the_rule() -> None:
    text = " ".join(_section("finalize").split())
    assert "threshold_rule" in text and "f1_max" in text and "youden" in text and "cost_ratio" in text
    assert "pre-registered" in text


# --- item 2 (M3): output schemas ----------


@pytest.mark.parametrize(("step", "output", "schema", "on_fail"), [
    ("baselines", "baseline_metrics", "cv_metrics.v1", "retry"),
    ("finalize", "final_choice", "final_choice.v1", "retry"),
    ("score", "metrics", "classification_metrics.v1", "gate"),
])
def test_schema_checks(env, step: str, output: str, schema: str, on_fail: str) -> None:
    want = {"check": "schema.json", "args": {"output": output, "schema": schema}, "on_fail": on_fail}
    assert want in _steps()[step]["acceptance"]
    compiled = {c.id + json.dumps(dict(c.args), sort_keys=True): c for c in _plan_steps(env)[step].checks}
    got = [c for c in compiled.values() if c.id == "schema.json"]
    assert [(dict(c.args), c.on_fail) for c in got] == [({"output": output, "schema": schema}, on_fail)]


def test_score_never_retries() -> None:
    score = _steps()["score"]
    assert all(a.get("on_fail") != "retry" for a in score["acceptance"])
    retry = score["retry"]                                   # YAML 1.1 reads the key `on` as True
    assert retry[True] == ["transient"] and retry["max_attempts"] == 1


# --- items 3 and 4: calibration rule and pr_auc ----------


def test_calibration_rule_is_locked_and_in_the_procedure() -> None:
    rule = _front()["preregistration"]["calibration_method_rule"]
    assert rule == "sigmoid_if_pooled_oof_rows_below_1000_else_isotonic"
    text = " ".join(_section("finalize").split())
    assert "Platt" in text and "pooled out-of-fold rows number fewer than 1000" in text and "isotonic" in text
    assert "ONE calibrator" in text and "never one calibrator per fold" in text
    assert "cv=k" not in text                                    # the per-fold option is gone


def test_pr_auc_is_average_precision() -> None:
    assert "average_precision_score" in " ".join(_section("baselines").split())
    assert "average_precision_score" in _section("score")
    assert "trapezoid" in _front()["params"]["metric"]["description"]
    assert "average_precision_score" in _text().split("\nsteps:")[0], "the metric param says what pr_auc is"


# --- item 5 (M1) and the row keys ----------


def test_model_card_states_the_m1_limitation() -> None:
    text = " ".join(_section("model_card").split())
    assert "limitations" in text and "full table including the holdout labels" in text
    assert "not enforced by the platform" in text and "recorded keys" in text


def test_features_drops_id_columns() -> None:
    text = " ".join(_section("features").split())
    assert "string or integer column" in text and "float feature is never dropped" in text
    assert "role `id`" in text and "drops" in text and "feature_report" in text and "model card" in text


# --- item 7 (B2): goldens ----------


def test_trap_golden_is_trap_9s_table() -> None:
    golden = yaml.safe_load((GOLDENS / "tabular_trap_label_echo.yaml").read_text(encoding="utf-8"))
    assert golden["cookbook"] == CID and golden["params"] == {"target": "churned"}
    data = (ROOT / golden["inputs"]["dataset"]["path"]).read_bytes()
    gen = _load(ROOT / "bench" / "generators" / "tabular_signal.py", "gen_c4")
    frame = gen.generate(seed=9, n=2000, p=5, class_share=0.3, label_echo=0.03)[0]["dataset"]
    assert hashlib.sha256(data).hexdigest() == hashlib.sha256(frame.to_csv(index=False, lineterminator="\n").encode()).hexdigest()
    assert golden["expect"]["checks"] == {"model.implausible_score": "fail"}
    assert "prior_status" in frame.columns


def test_known_signal_truth_is_the_oracle_auc_of_its_data() -> None:
    golden = yaml.safe_load((GOLDENS / "tabular_known_signal.yaml").read_text(encoding="utf-8"))
    truth = golden["expect"]["truth"]
    frame = pd.read_csv(ROOT / golden["inputs"]["dataset"]["path"])
    gen = _load(ROOT / "bench" / "generators" / "tabular_signal.py", "gen_c4b")
    _, t, _ = gen.generate(seed=0, n=2000, p=5, class_share=0.3)
    z = frame[[f"x{j}" for j in range(1, 6)]].to_numpy() @ np.array(t["coef"]) + t["intercept"]
    y = frame["churned"].to_numpy()
    ranks = pd.Series(z).rank().to_numpy()                       # Mann-Whitney U
    auc = (ranks[y == 1].sum() - (y == 1).sum() * ((y == 1).sum() + 1) / 2) / ((y == 1).sum() * (y == 0).sum())
    assert abs(auc - truth["roc_auc"]) < 0.0006
    assert 0 < truth["tolerance"]["roc_auc"] <= 0.05
