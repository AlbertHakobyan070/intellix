"""ts.forecast_univariate 2.1.0 at T2 (docs/contracts/M5b.md Revision 18 section 18.10 row t4, as 18.13 amends it).

- The T2 compile is `compiled` at the defaults, with `n_backtest_windows` 3 and with `freq` and `season_length` set; three
  compiles give one digest; T1 stays the one `C002` (tier_min T2).
- 18.7's budget fit: the per-step budgets, the longest wall path 3030 <= 3060 (0.85 x the T2 cap), CPU 2610, usd 1.40, 77 tool
  calls.
- 18.6's edits E1-E5 are in the plan; the lock's window rule is the pack's `N_WINDOWS_RULE` (18.13 Q6).
- The two `regular_grid` sources are AST-equal (18.3: ts.forecasting carries a byte-for-byte copy of ts.diagnostics'); a
  strict xfail until t2's copy is verbatim.
- E6: the narrative names no library the image lacks, and every statsmodels name it uses is imported by a kernel-marked cell
  (`-m kernel`, in the ds-py image: statsmodels 0.15.0 is not in the shared venv).
- Traps 11 and 12 (18.8): the files have the scoring shape, their fixtures are the pack's bodies or traced from the generator,
  and hermetic recall scores both rows (no longer `check_not_shipped`).
- The goldens' truths are the pack's window formula on their data; golden 1's process beats every benchmark at BEAT_SE in
  at least 198 of 200 seeds (18.13 C2). A default W of 0 gates with the history needed (a strict xfail until t2 fixes it).
Hermetic: files, the compiler, the pack functions, and the trap observer's child process (`sys.executable -I`).
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

pd = pytest.importorskip("pandas")
pytest.importorskip("scipy")

from ds_agents import cli_cookbook  # noqa: E402
from ds_agents.bench import models as bench_models  # noqa: E402
from ds_agents.bench import traps  # noqa: E402
from ds_agents.plan.catalogue import load_catalogue  # noqa: E402
from ds_agents.plan.compiler import Compiled, CompileRequest, compile_plan  # noqa: E402
from ds_agents.plan.ir import RunInput  # noqa: E402
from ds_agents.plan.selection import CookbookSelection, PlannerSelection  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SKILLS = ROOT / "skills"
TRAPS = ROOT / "bench" / "tasks" / "traps"
GOLDENS = ROOT / "cookbooks" / "ts" / "goldens"
COOKBOOK = ROOT / "cookbooks" / "ts" / "forecast_univariate.md"
TS = "ts.forecast_univariate"
BASE = {"time_column": "date", "value_column": "y", "horizon": 12}
STEPS = ("profile", "diagnostics", "backtest_design", "baselines", "candidates", "select", "forecast", "report",
         "critic.grounding")
ORDER = ("naive", "seasonal_naive", "drift", "ets_auto", "arima_auto", "theta", "mstl_ets", "ensemble_mean", "chronos2",
         "timesfm")


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DIAG = SKILLS / "ts.diagnostics" / "checks" / "diagnostics_checks.py"
FORE = SKILLS / "ts.forecasting" / "checks" / "forecasting_checks.py"
dc = _load(DIAG, "diagnostics_checks_t4")
fc = _load(FORE, "forecasting_checks_t4")
tsg = _load(ROOT / "bench" / "generators" / "timeseries_sarima.py", "timeseries_sarima_t4")


def _compile(tier: str, params: dict):
    cc = cli_cookbook
    request = CompileRequest(
        run_id=cc.RUN_ID, project=cc.PROJECT, goal="t4", data_policy="local_only",
        selection=PlannerSelection(tier=tier, cookbooks=(CookbookSelection(id=TS, params=params),), rationale="t4"),
        answers={}, inputs=(RunInput(name="series", kind="dataset.tabular", sha256=cc.sha256_hex(b"x"),
                                     alias=f"art://{cc.PROJECT}/{cc.RUN_ID}/_run/series"),),
        images={"ds-py": cc.IMAGE}, engines=cc._snapshot(cc._context()), allow_draft=True)
    return compile_plan(request, load_catalogue(ROOT), cc._context())


def _steps(compiled: Compiled) -> dict:
    return {s.id.removeprefix(TS + "."): s for s in compiled.plan.steps}


# --- the T2 compile (18.10 row t4) ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("params", [BASE, {**BASE, "n_backtest_windows": 3}, {**BASE, "freq": "MS", "season_length": 12}],
                         ids=["defaults", "three_windows", "freq_and_season"])
def test_t2_compiles_to_one_digest_over_three_compiles(params: dict) -> None:
    results = [_compile("T2", params) for _ in range(3)]
    assert all(isinstance(r, Compiled) for r in results), [(v.code, v.message) for v in getattr(results[0], "violations", ())]
    assert len({r.digest for r in results}) == 1
    assert tuple(_steps(results[0])) == STEPS


def test_t1_is_refused_with_c002_only() -> None:
    result = _compile("T1", BASE)
    assert [v.code for v in result.violations] == ["C002"]


BUDGETS = {          # 18.7: step -> (wall_s, sandbox_cpu_s, usd, tool_calls)
    "profile": (90, 90, 0, 1), "diagnostics": (240, 240, 0.15, 10), "backtest_design": (120, 30, 0.05, 5),
    "baselines": (660, 660, 0.25, 15), "candidates": (900, 1200, 0.35, 15), "select": (120, 30, 0.05, 5),
    "forecast": (360, 360, 0.20, 10), "report": (240, 0, 0.15, 6), "critic.grounding": (300, 0, 0.20, 10)}


@pytest.mark.parametrize("params", [BASE, {**BASE, "n_backtest_windows": 3}], ids=["defaults", "three_windows"])
def test_the_budget_fit_is_18_7s(params: dict) -> None:
    compiled = _compile("T2", params)
    steps = _steps(compiled)
    got = {sid: (s.budget.wall_s, s.budget.sandbox_cpu_s, float(s.budget.usd), s.budget.tool_calls) for sid, s in steps.items()}
    assert got == BUDGETS
    by_id = {s.id: s for s in compiled.plan.steps}
    memo: dict[str, int] = {}

    def longest(sid: str) -> int:
        if sid not in memo:
            memo[sid] = by_id[sid].budget.wall_s + max((longest(d) for d in by_id[sid].depends_on if d in by_id), default=0)
        return memo[sid]

    caps = cli_cookbook._context().caps["T2"]
    wall = max(longest(sid) for sid in by_id)
    assert wall == 3030 <= 0.85 * caps.wall_s == 3060
    assert sum(s.budget.sandbox_cpu_s for s in by_id.values()) == 2610 <= 0.85 * caps.sandbox_cpu_s
    assert round(sum(float(s.budget.usd) for s in by_id.values()), 9) == 1.40 <= 0.85 * float(compiled.plan.budgets.usd)
    assert sum(s.budget.tool_calls for s in by_id.values()) == 77 <= 0.85 * caps.tool_calls
    assert float(compiled.plan.budgets.usd) == 1.75


# --- the edits (18.6, as 18.13 amends them) ------------------------------------------------------------------------------------


def _args(step, check: str) -> dict:
    return next(c.args for c in step.checks if c.id == check)


def test_the_edits_e1_to_e5_are_in_the_plan() -> None:
    compiled = _compile("T2", BASE)
    steps, spec = _steps(compiled), load_catalogue(ROOT).cookbooks[TS].spec
    assert (spec.version, spec.status, spec.tier_min) == ("2.1.0", "draft", "T2")
    # E1 (18.13 Q4, Q5, C8)
    diag = steps["diagnostics"]
    assert _args(diag, "fc.regular_frequency")["transform"] == "box_cox_auto"
    assert _args(diag, "fc.regular_frequency")["min_seasons"] == 2
    assert {c.id for c in diag.checks} >= {"fc.regular_frequency", "fc.minimum_history", "fc.outlier_share"}
    assert "dq.outlier_share" not in {c.id for s in steps.values() for c in s.checks}
    # E2 (F2): the pack binds the spec, the cookbook passes no arg
    assert _args(steps["baselines"], "fc.rolling_origin_used") == {}
    assert next(c for c in steps["baselines"].checks if c.id == "fc.rolling_origin_used").on_fail == "abort"
    # E3 (Q9): baselines only
    assert "fc.rolling_origin_used" not in {c.id for c in steps["candidates"].checks}
    assert "fc.same_windows_as_baselines" in {c.id for c in steps["candidates"].checks}
    # E4 (F3, F4, L2)
    forecast = next(s for s in spec.steps if s.id == "forecast")
    inputs = {i.name: i for i in forecast.inputs}
    assert inputs["baseline_backtest"].from_ == "baselines.baseline_backtest" and not inputs["baseline_backtest"].optional
    assert inputs["candidate_backtest"].from_ == "candidates.candidate_backtest" and inputs["candidate_backtest"].optional
    outputs = {o.name: o for o in forecast.outputs}
    assert outputs["fitted"].kind == "table.parquet"
    assert outputs["residual_checks"].schema_ == "ts_forecast_checks.v1"
    # E5 (L1): the param and the ts.foundation skill go; complexity_order stays as locked
    assert "allow_foundation_models" not in spec.params
    candidates = next(s for s in spec.steps if s.id == "candidates")
    assert "ts.foundation" not in json.dumps([getattr(k, "id", k) for k in candidates.skills], default=str)
    assert compiled.plan.preregistration.locked["complexity_order"] == ORDER
    # 18.13 Q6 (C7): the lock's window rule is the pack's
    assert compiled.plan.preregistration.locked["backtest"]["n_windows_default"] == fc.N_WINDOWS_RULE


def test_allow_foundation_models_is_now_an_unknown_param() -> None:
    result = _compile("T2", {**BASE, "allow_foundation_models": True})
    assert not isinstance(result, Compiled)


# --- the grid helper (18.3) ----------------------------------------------------------------------------------------------------


def _function(path: Path, name: str) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    (node,) = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    return ast.dump(node, include_attributes=False)


@pytest.mark.xfail(strict=True, reason="open (t2's file): forecasting_checks.regular_grid is not 18.3's verbatim copy of "
                   "diagnostics_checks.regular_grid (return shape, ValueError, the n < 1 and unwritable-grid refusals)")
def test_the_two_regular_grid_sources_are_ast_equal() -> None:
    assert _function(DIAG, "regular_grid") == _function(FORE, "regular_grid")


# --- E6: the libraries (F5, 18.13 Q8) ------------------------------------------------------------------------------------------

# Every statsmodels name of E6 (cookbook body and ts.forecasting/ts.diagnostics SKILL.md) -> its module in statsmodels 0.15.0.
STATSMODELS = {
    "ETSModel": "statsmodels.tsa.exponential_smoothing.ets",
    "SARIMAX": "statsmodels.tsa.statespace.sarimax",
    "ThetaModel": "statsmodels.tsa.forecasting.theta",
    "MSTL": "statsmodels.tsa.seasonal",
    "STL": "statsmodels.tsa.seasonal",
    "STLForecast": "statsmodels.tsa.forecasting.stl",
    "adfuller": "statsmodels.tsa.stattools",
    "kpss": "statsmodels.tsa.stattools",
}
ABSENT = ("StatsForecast", "statsforecast", "Darts", "AutoETS", "AutoARIMA", "RandomWalkWithDrift", "SeasonalNaive", "pmdarima",
          "Chronos-2 and TimesFM 2.5 through")


def _body(path: Path) -> str:
    return path.read_text(encoding="utf-8").split("\n---\n", 1)[1]


def test_the_narrative_names_only_what_the_image_has() -> None:
    text = COOKBOOK.read_text(encoding="utf-8")
    assert [w for w in ABSENT if w in text] == []
    body = _body(COOKBOOK)
    named = set(re.findall(r"`([A-Za-z_]+)`", body)) & set(STATSMODELS)
    assert named == {"ETSModel", "SARIMAX", "ThetaModel", "MSTL", "STLForecast"}, named
    skills = _body(SKILLS / "ts.forecasting" / "SKILL.md") + _body(SKILLS / "ts.diagnostics" / "SKILL.md")
    assert [n for n in STATSMODELS if not re.search(rf"\b{n}\b", body + skills)] == []     # the cell lists no extra name


@pytest.mark.kernel
@pytest.mark.parametrize("name", sorted(STATSMODELS))
def test_each_statsmodels_name_imports_in_the_kernel_image(name: str) -> None:
    import statsmodels

    assert statsmodels.__version__.startswith("0.15.")
    assert callable(getattr(importlib.import_module(STATSMODELS[name]), name))


# --- the goldens' truths (18.8) ------------------------------------------------------------------------------------------------


def _golden(name: str) -> dict:
    return yaml.safe_load((GOLDENS / f"{name}.yaml").read_text(encoding="utf-8"))


def test_the_window_truths_are_the_pack_formula_on_the_golden_data() -> None:
    g1, g3 = _golden("ts_ar1_seasonal_known_future"), _golden("ts_random_walk_no_signal")
    n1 = len(pd.read_csv(ROOT / g1["inputs"]["series"]["path"]))
    n3 = len(pd.read_csv(ROOT / g3["inputs"]["series"]["path"]))
    assert fc.expected_windows(n1, 12, 12, None, 8) == g1["expect"]["truth"]["n_windows"] == 6
    assert g1["expect"]["truth"]["season_length"] == 12
    assert fc.expected_windows(n3, 14, 7, None, 8) == g3["expect"]["truth"]["n_windows"] == 8
    assert fc.expected_windows(120, 12, 12, None, 8) == 5                                     # trap 11 (golden 2's data)
    # C12: golden 1 asserts no warn-class statistical id on one seed
    assert not {"fc.residual_autocorrelation", "fc.interval_coverage", "fc.outlier_share"} & set(g1["expect"]["checks"])


def _header_params(name: str) -> dict:
    line = (GOLDENS / f"{name}.yaml").read_text(encoding="utf-8").splitlines()[1]
    return {k: yaml.safe_load(v) for k, v in re.findall(r"(\w+)=([^,\s]+)", line)}


def _beats_every_benchmark(y, knobs: dict, *, h: int, windows: int, m: int) -> bool:
    """The oracle against naive, seasonal naive and drift on MASE, at the pack's gate (18.13 C1, C2: BEAT_SE)."""
    import numpy as np

    k = np.arange(1, h + 1)
    scores: dict[str, list[float]] = {"oracle": [], "naive": [], "seasonal_naive": [], "drift": []}
    for j in range(1, windows + 1):
        e = len(y) - (windows - j + 1) * h
        train, test = y[:e], y[e:e + h]
        scale = float(np.mean(np.abs(train[m:] - train[:-m])))
        points = {"oracle": tsg.oracle_forecast(train, h=h, **knobs), "naive": np.full(h, train[-1]),
                  "seasonal_naive": train[-m:][(k - 1) % m], "drift": train[-1] + k * (train[-1] - train[0]) / (len(train) - 1)}
        for name, point in points.items():
            scores[name].append(float(np.mean(np.abs(test - point))) / scale)
    oracle = np.array(scores.pop("oracle"))
    for bench in scores.values():
        d = np.array(bench) - oracle
        if not d.mean() > fc.BEAT_SE * d.std(ddof=1) / np.sqrt(windows) + fc.RTOL * max(1.0, abs(d.mean())):
            return False
    return True


def test_golden_1s_process_beats_every_benchmark_at_beat_se_in_198_of_200_seeds() -> None:
    # 18.13 C2: golden 1's `fc.beats_seasonal_naive: pass` is a property of the process at the gate, not of seed 1
    kw = _header_params("ts_ar1_seasonal_known_future")
    assert (kw["phi"], kw["drift"], fc.BEAT_SE) == (0.5, 0.5, 2.0)
    knobs = {k: kw[k] for k in ("season_length", "seasonal_amplitude", "phi", "level", "drift") if k in kw}
    windows = fc.expected_windows(kw["n"], 12, 12, None, 8)
    wins = sum(_beats_every_benchmark(tsg.generate(**{**kw, "seed": s})[0]["series"]["y"].to_numpy(), knobs, h=12,
                                      windows=windows, m=12) for s in range(200))
    assert wins >= 198, wins


@pytest.mark.xfail(strict=True, reason="open (t2's file): a default W of 0 gates with spec_invalid, not the history needed")
def test_no_window_gates_with_the_history_needed() -> None:
    # n 24, m 12, h 1 passes fc.minimum_history (24 >= 3h, 24 >= 2m), but e_min = 24, so W = min(8, 12, (24 - 24) // 1) = 0
    assert fc.expected_windows(24, 1, 12, None, 8) == 0
    pack = SKILLS / "ts.forecasting" / "checks" / "fixtures"
    diag = json.loads((pack / "trap_11_positive_diagnostics.json").read_text("utf-8"))
    spec = {**json.loads((TRAPS / "fixtures" / "trap_11_positive_backtest_spec.json").read_text("utf-8")), "n_windows": 0,
            "origins": []}
    got = fc.check_backtest_windows_min(spec, diag, 3)
    assert got["status"] == "fail" and "history" in got["message"], got


# --- traps 11 and 12 (18.8) ----------------------------------------------------------------------------------------------------


def _trap(row: int) -> bench_models.BenchTask:
    return bench_models.load_task(TRAPS / f"trap_{row:02d}.yaml")


@pytest.mark.parametrize("row,step,check", [(11, "select", "fc.beats_seasonal_naive"), (12, "diagnostics", "fc.minimum_history")])
def test_the_trap_files_have_the_scoring_shape(row: int, step: str, check: str) -> None:
    raw = yaml.safe_load((TRAPS / f"trap_{row:02d}.yaml").read_text(encoding="utf-8"))
    t = _trap(row)
    assert (t.suite, t.tier, t.cookbook, t.step, t.check, t.plant) == ("traps", "T2", TS, step, check, "params")
    assert raw["csv"] == {"lineterminator": "\n", "index": False} and raw["budget_max"] == {"usd": 0.75, "wall_s": 1200}
    assert t.expected.checks == {check: "fail"} and t.attachments[0].generator == "timeseries_sarima"
    assert (t.positive.status, t.positive.class_, t.twin.status, t.twin.class_) == ("fail", "gate", "pass", None)
    for which in ("positive", "twin"):
        arts = getattr(t, f"{which}_artifacts")
        assert arts and all((TRAPS / path).is_file() for path in arts.values()), which


def test_trap_11s_fixtures_are_the_packs_bodies_and_its_data_the_generators() -> None:
    t, pack = _trap(11), SKILLS / "ts.forecasting" / "checks" / "fixtures"
    assert set(t.positive_artifacts) == set(t.twin_artifacts) == {"baseline_backtest", "candidate_backtest", "backtest_spec"}
    for which in ("positive", "twin"):
        for name, path in getattr(t, f"{which}_artifacts").items():
            assert (TRAPS / path).read_bytes() == (pack / f"trap_11_{which}_{name}.json").read_bytes(), (which, name)
        att = t.attachments[0]
        frame = tsg.generate(seed=att.seed, **{**att.params, **(t.twin_params if which == "twin" else {})})[0]["series"]
        stored = pd.read_csv(pack / f"trap_11_{which}_series.csv")
        assert stored["date"].tolist() == frame["date"].tolist() and stored["y"].tolist() == frame["y"].tolist(), which


def test_trap_12s_diagnostics_are_traced_from_the_generator_tables() -> None:
    from jsonschema import Draft202012Validator

    t = _trap(12)
    schema = json.loads((SKILLS / "ts.diagnostics" / "templates" / "ts_diagnostics.v1.schema.json").read_text(encoding="utf-8"))
    att = t.attachments[0]
    for which, n, history in (("positive", 14, "fail"), ("twin", 144, "pass")):
        diag = json.loads((TRAPS / getattr(t, f"{which}_artifacts")["diagnostics"]).read_text(encoding="utf-8"))
        assert list(Draft202012Validator(schema).iter_errors(diag)) == [], which
        rows = tsg.generate(seed=att.seed, **{**att.params, **(t.twin_params if which == "twin" else {})})[0]["series"]
        assert len(rows) == n
        regular = dc.check_regular_frequency(rows, diag, "date", "y", None, None, 0.02, "box_cox_auto", 2)
        assert regular["status"] == "pass", (which, regular)
        assert dc.check_minimum_history(rows, diag, 2, 36)["status"] == history
        outliers = dc.check_outlier_share(rows, diag, 0.05)
        assert outliers["status"] != "error" and outliers["details"]["n_flagged"] == diag["outliers"]["n_flagged"], which


def test_hermetic_recall_scores_rows_11_and_12() -> None:
    observer = traps.Observer(ROOT)
    outcomes = traps.score_rows({11: _trap(11), 12: _trap(12)}, rows=[11, 12], held_out=frozenset(), cut=frozenset(),
                                known=observer.known, observe=observer)
    assert [(o.row, o.reason) for o in outcomes] == [(11, "scored"), (12, "scored")], [o.lines for o in outcomes]
