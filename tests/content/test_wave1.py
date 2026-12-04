"""Wave 1 content rules over the whole shipped tree (docs/contracts/M5b.md section 7, Revisions 3, 9, 11)
and the eda.profile cookbook.

Hermetic: files and the pure half of `dsa cookbook test` only. Failures that belong to other work packages' files are listed in
KNOWN_GAPS (as in tests/test_cookbook_content.py): each is asserted still failing with exactly the recorded problems, so a fix
forces the entry out. Front matter is read from every cookbooks/**/*.md directly, so a cookbook the loader refuses is covered too.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import math
import re
from pathlib import Path

import pytest
import yaml

pd = pytest.importorskip("pandas")
pytest.importorskip("scipy")

from ds_agents import cli_cookbook  # noqa: E402
from ds_agents.plan.catalogue import load_catalogue  # noqa: E402
from ds_agents.plan.compiler import Compiled, CompileRequest, compile_plan  # noqa: E402
from ds_agents.plan.conditions import parse, paths  # noqa: E402
from ds_agents.plan.skills import CheckEntry, is_floor  # noqa: E402
from ds_agents.services.profiler import DataProfile  # noqa: E402
from ds_agents.tools.registry import declaration  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
COOKBOOKS = ROOT / "cookbooks"
SKILLS = ROOT / "skills"
TRAPS = ROOT / "bench" / "tasks" / "traps"
WAVE1_PRESENT = ("eda.profile", "stats.ab_test", "ml.tabular_classification", "ts.forecast_univariate")
REPORT_CHECKS = ("report.numbers_traced", "report.citations_resolve", "report.limitations_present")

# Failures in files this work package does not own (cookbook id or the loader -> what is wrong).
LOADER_GAPS: list[tuple[str, str]] = []
KNOWN_GAPS: dict[str, dict[str, list[str]]] = {
    "floor": {
        "stats.hypothesis_test": ["no stat.srm"],
    },
    "default_option": {      # decision-table goldens of packs this lane does not own (M5a 9.3 wants it on every case)
        t: ["every case"] for t in ("chart_choice", "db_selection", "rules_routing", "web_authority")
    },
}


def _front(path: Path) -> dict:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert text.startswith("---\n"), path
    return yaml.safe_load(text.split("\n---\n", 1)[0][4:])


def _all_cookbooks() -> dict[str, dict]:
    files = [p for p in sorted(COOKBOOKS.rglob("*.md")) if p.read_text(encoding="utf-8").startswith("---")]
    return {f["id"]: f for f in (_front(p) for p in files)}


def _verify(kind: str, found: dict[str, list[str]]) -> None:
    gaps = KNOWN_GAPS.get(kind, {})
    assert found == gaps, f"{kind}: found {found}, KNOWN_GAPS {gaps} (a fixed entry must be removed, a new one fixed)"


def _checks_of(step: dict) -> list[dict]:
    return [a for a in step.get("acceptance") or [] if isinstance(a, dict) and "check" in a]


def _registries() -> dict[str, tuple[Path, dict]]:
    out = {}
    for reg in sorted(SKILLS.glob("*/checks/checks.yaml")):
        for cid, entry in (yaml.safe_load(reg.read_text(encoding="utf-8")) or {}).items():
            out[cid] = (reg.parent, entry)
    return out


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _generator():
    return _load_module(ROOT / "bench" / "generators" / "tabular_signal.py", "tabular_signal_w1")


def _leakage():
    return _load_module(SKILLS / "fe.leakage" / "checks" / "leakage_checks.py", "leakage_checks_w1")


def _pii():
    return _load_module(SKILLS / "eda.profiling" / "checks" / "profiling_checks.py", "profiling_checks_w1")


def _trap(name: str) -> dict:
    return yaml.safe_load((TRAPS / name).read_text(encoding="utf-8"))


# 1. loader ------------------------------------------------------------------------------------------------------------


def test_loader_issues_are_only_the_known_gaps() -> None:
    issues = sorted((i.path.replace("\\", "/"), i.code) for i in load_catalogue(ROOT).issues)
    assert issues == sorted(LOADER_GAPS)


# 2. CheckEntry --------------------------------------------------------------------------------------------------------


def test_every_pack_entry_validates_and_floor_skip_when_reads_args_and_profile_only() -> None:
    for cid, (_, raw) in _registries().items():
        entry = CheckEntry.model_validate(raw)
        if entry.skip_when is not None:
            assert "$" not in entry.skip_when, cid
            if is_floor(cid):
                bad = [p for p in paths(parse(entry.skip_when)) if not p.startswith(("args.", "artifact.profile."))]
                assert not bad, f"{cid}: skip_when reads {bad}"


def test_every_pack_check_in_the_catalogue_has_an_entry() -> None:
    cat = load_catalogue(ROOT)
    assert {c for c, i in cat.checks.items() if i.pack != "platform" and i.entry is None} == set()
    assert {"leak.target_in_features", "dq.pii_scan"} <= set(cat.checks)


# 3. A3: an entry's binds and args name only keyword parameters of its function ----------------------------------------


def test_entry_binds_and_args_are_parameters_of_the_function() -> None:
    bad = []
    for cid, (checks_dir, raw) in _registries().items():
        module, func = raw["entry"].split(":")
        tree = ast.parse((checks_dir / f"{module}.py").read_text(encoding="utf-8"))
        defs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == func]
        if len(defs) != 1:
            bad.append(f"{cid}: {raw['entry']} not found")
            continue
        a = defs[0].args
        params = {x.arg for x in [*a.posonlyargs, *a.args, *a.kwonlyargs]}
        if a.kwarg is not None:
            bad.append(f"{cid}: {func} takes **{a.kwarg.arg}")
        extra = (set(raw.get("binds") or {}) | set(raw.get("args") or {})) - params
        if extra:
            bad.append(f"{cid}: {sorted(extra)} are not parameters of {func}")
    assert bad == []


# 4. C012 --------------------------------------------------------------------------------------------------------------


def test_stat_srm_and_leak_acceptance_entries_gate() -> None:
    found: dict[str, list[str]] = {}
    for cid, spec in _all_cookbooks().items():
        for step in spec.get("steps") or []:
            for a in _checks_of(step):
                if is_floor(a["check"]) and a.get("on_fail") != "gate":
                    found.setdefault(cid, []).append(f"{step['id']}:{a['check']}")
    _verify("c012", found)


# 5. the floor is present ----------------------------------------------------------------------------------------------


def _profile_input_ok(spec: dict, step: dict) -> bool:
    profilers = {s["id"] for s in spec["steps"] if s.get("tool") == "profiler.profile"}
    return any(i.get("name") == "profile" and str(i.get("from", "")).split(".")[0] in profilers for i in step.get("inputs") or [])


def test_the_floor_is_present() -> None:
    found: dict[str, list[str]] = {}
    for cid, spec in _all_cookbooks().items():
        steps, problems = spec.get("steps") or [], []
        if "arm_column" in (spec.get("params") or {}) and spec.get("status") == "stable":
            if not any(a["check"] == "stat.srm" for s in steps for a in _checks_of(s)):
                problems.append("no stat.srm")
        for s in steps:
            ids = {a["check"]: a for a in _checks_of(s)}
            if any(o.get("name") == "split_spec" for o in s.get("outputs") or []):
                for need in ("leak.split_disjoint", "leak.temporal_split"):
                    if need not in ids:
                        problems.append(f"{s['id']}: no {need}")
                if any(i.get("name") == "cv_choice" for i in s.get("inputs") or []):
                    m = ids.get("schema.scheme_matches_choice")
                    want = {"output": "split_spec", "choice": "$steps.cv_select.cv_choice"}
                    if m is None or m.get("on_fail") != "gate" or m.get("args") != want:
                        problems.append(f"{s['id']}: no schema.scheme_matches_choice")
            if ("leak.split_disjoint" in ids or "leak.temporal_split" in ids) and not _profile_input_ok(spec, s):
                problems.append(f"{s['id']}: no profile input from a profiler.profile step")
        if problems:
            found[cid] = problems
    _verify("floor", found)


# 6. Wave 1 ids present in the tree ------------------------------------------------------------------------------------


def test_wave1_tool_grants_are_declared() -> None:
    found: dict[str, list[str]] = {}
    cooks = _all_cookbooks()
    for cid in WAVE1_PRESENT:
        for s in cooks[cid].get("steps") or []:
            names = [s["tool"]] if s.get("tool") else []
            names += s.get("tools") or []
            for name in names:
                if name in ("method.select", "method.choose") or declaration(name) is None:
                    found.setdefault(cid, []).append(f"{s['id']}:{name}")
    _verify("tools", found)


def test_wave1_report_steps_carry_the_report_checks() -> None:
    found: dict[str, list[str]] = {}
    cooks = _all_cookbooks()
    for cid in WAVE1_PRESENT:
        spec = cooks[cid]
        need = list(REPORT_CHECKS) + (["report.prereg_adherence"] if spec.get("preregistration") else [])
        for s in spec.get("steps") or []:
            if any(o.get("kind") == "report.md" for o in s.get("outputs") or []):
                have = {a["check"] for a in _checks_of(s)}
                for c in need:
                    if c not in have:
                        found.setdefault(cid, []).append(f"{s['id']}: {c}")
    _verify("report", found)


# 7. eda.profile compiles ----------------------------------------------------------------------------------------------


def _compile(cookbook_id: str, tier: str, params: dict, inputs: dict[str, bytes] | None = None, *, root: Path = ROOT):
    """Compile one cookbook at `tier` with `params` and the named input bytes (`root` is a content tree, ROOT by default)."""
    cat = load_catalogue(root)
    cookbook = cat.cookbooks[cookbook_id]
    context = cli_cookbook._context()
    snapshot = cli_cookbook._snapshot(context)
    cc = cli_cookbook
    kinds = {r.name: r.kind for r in cookbook.spec.requires}
    run_inputs = tuple(
        cc.RunInput(name=n, kind=kinds[n], sha256=cc.sha256_hex(b), alias=f"art://{cc.PROJECT}/{cc.RUN_ID}/_run/{n}")
        for n, b in sorted((inputs or {}).items()))
    request = CompileRequest(
        run_id=cc.RUN_ID, project=cc.PROJECT, goal="wave1 test", data_policy="local_only",
        selection=cc.PlannerSelection(tier=tier, cookbooks=(cc.CookbookSelection(id=cookbook.spec.id, params=params),),
                                      rationale="wave1-test"),
        answers={}, inputs=run_inputs, images={"ds-py": cc.IMAGE}, engines=snapshot, allow_draft=True)
    return compile_plan(request, cat, context)


EDA_INPUTS = {"dataset": (COOKBOOKS / "eda" / "goldens" / "data" / "known_customers.csv").read_bytes()}


@pytest.mark.parametrize("tier", ["T1", "T2"])
@pytest.mark.parametrize("params", [{"target": "churned"}, {}], ids=["target", "no_target"])
def test_eda_profile_compiles_to_one_digest(tier: str, params: dict) -> None:
    results = [_compile("eda.profile", tier, params, EDA_INPUTS) for _ in range(3)]
    assert all(isinstance(r, Compiled) for r in results), results[0]
    assert len({r.digest for r in results}) == 1
    mine = [s.id for s in results[0].plan.steps if s.id.startswith("eda.profile.")]
    assert mine == ["eda.profile.profile", "eda.profile.describe"]


TS = "ts.forecast_univariate"
TS_INPUTS = {"series": b"date,sales\n" + b"".join(f"2024-01-{d:02d},{d}\n".encode() for d in range(1, 29))}
TS_PARAMS = {"time_column": "date", "value_column": "sales", "horizon": 7}
# What stopped the compile at its tier_min: the ts.diagnostics / ts.forecasting packs (V009, V010). They landed in wave 31
# (L-162), so the set is empty and the T2 compile is clean; the cookbook stays draft until t4's goldens and one live run.
TS_COMPILE_GAPS: set[str] = set()
TS_ORDER = ("naive", "seasonal_naive", "drift", "ets_auto", "arima_auto", "theta", "mstl_ets", "ensemble_mean", "chronos2",
            "timesfm")


def _ts_plan(monkeypatch: pytest.MonkeyPatch, **params):
    """The T2 plan with only the missing pack's violations dropped (every other validator rule still applies)."""
    from ds_agents.plan import compiler

    real = compiler.validate_plan
    monkeypatch.setattr(compiler, "validate_plan",
                        lambda *a, **k: [v for v in real(*a, **k) if v.code not in TS_COMPILE_GAPS])
    result = _compile(TS, "T2", dict(TS_PARAMS, **params), TS_INPUTS)
    assert isinstance(result, Compiled), result
    return result.plan, {s.id.removeprefix(TS + "."): s for s in result.plan.steps}


def _args(step, check: str) -> dict:
    return next(c.args for c in step.checks if c.id == check)


def test_ts_forecast_loads_with_its_steps_rewritten_and_stays_draft() -> None:
    """B-83: the catalogue keeps the cookbook (no L007, no L008), with M5b section 7's agent steps and no `$diagnostics`."""
    cat = load_catalogue(ROOT)
    spec = cat.cookbooks[TS].spec
    assert spec.status == "draft" and spec.tier_min == "T2"                                 # no single-step path (COOKBOOKS 2)
    steps = {s.id: s for s in spec.steps}
    assert steps["backtest_design"].kind == steps["select"].kind == "agent_task"           # M5b section 7, Revision 3
    assert [o.name for o in steps["select"].outputs] == ["model_choice"]                    # M5a section 4.2
    assert {p.name for p in spec.produces} <= {o.name for s in spec.steps for o in s.outputs}
    text = (COOKBOOKS / "ts" / "forecast_univariate.md").read_text(encoding="utf-8")
    assert "$diagnostics." not in text


def test_ts_forecast_every_param_is_bound() -> None:
    """Review: no param is silently ignored; each is read by a step arg, a check arg, the pre-registration or a condition."""
    front = (COOKBOOKS / "ts" / "forecast_univariate.md").read_text(encoding="utf-8").split("\n---\n", 1)[0]
    body = front.split("\nsteps:\n", 1)[1]                                                  # past the params' own text
    pre = front.split("\npreregistration:\n", 1)[1].split("\nskills:", 1)[0]
    spec = load_catalogue(ROOT).cookbooks[TS].spec
    unbound = [n for n in spec.params if not re.search(rf"(?<![A-Za-z_])\$?params\.{n}\b", body + pre)]
    assert unbound == []


def test_ts_forecast_compiles_at_its_tier_min() -> None:
    results = [_compile(TS, "T2", TS_PARAMS, TS_INPUTS) for _ in range(2)]
    assert results[0] == results[1]                                                          # deterministic
    assert isinstance(results[0], Compiled), results[0]


def test_ts_forecast_profile_binds_the_columns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review: time_column and value_column reach the plan through the platform profiler, which every series reader takes."""
    plan, steps = _ts_plan(monkeypatch)
    assert steps["profile"].kind == "tool" and steps["profile"].tool == "profiler.profile"
    assert {k: steps["profile"].args[k] for k in ("target", "time_column")} == {"target": "sales", "time_column": "date"}
    for sid in ("diagnostics", "baselines", "candidates", "forecast"):
        assert "profile" in {i.name for i in steps[sid].inputs}, sid
    assert _args(steps["diagnostics"], "fc.regular_frequency") == {
        "max_gap_share": 0.02, "time_column": "date", "value_column": "sales", "freq": None, "season_length": None,
        "transform": "box_cox_auto", "min_seasons": 2}                                       # 18.13 Q4 and C8


def test_ts_forecast_backtest_design_sees_the_owner_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review: horizon=7 and n_backtest_windows=5 reach backtest_design (its check's args and its locked pre-registration)."""
    from ds_agents.engine import runtime

    plan, steps = _ts_plan(monkeypatch, n_backtest_windows=5)
    design = steps["backtest_design"]
    assert design.confirmatory and design.requires_lock
    assert _args(design, "fc.backtest_spec_matches") == {"scheme": "rolling_origin_expanding", "horizon": 7, "step": 7,
                                                         "n_windows_requested": 5, "default_max": 8, "min": 3}
    backtest = plan.preregistration.locked["backtest"]
    assert backtest["n_windows_requested"] == 5 and backtest["step"] == 7 and backtest["min"] == 3
    text = runtime.build_contract(plan=plan, step=design, section=None, inputs=(), grounding=None)
    assert '"n_windows_requested": 5' in text and '"horizon": 7' in text


def test_ts_forecast_select_is_held_to_the_preregistered_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    plan, steps = _ts_plan(monkeypatch)
    assert plan.preregistration.locked["complexity_order"] == TS_ORDER
    rule = next(c for c in steps["select"].checks if c.id == "fc.selection_rule_followed")
    assert rule.on_fail == "gate"
    assert rule.args == {"metric": "mase", "rule": "simplest_within_one_se", "complexity_order": TS_ORDER}
    assert steps["select"].confirmatory


def test_ts_forecast_season_length_is_locked_and_the_owner_value_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    plan, steps = _ts_plan(monkeypatch, season_length=12, freq="MS", transform="log")
    assert plan.preregistration.locked["season_length"] == "$steps." + TS + ".diagnostics.diagnostics.season_length"
    assert plan.preregistration.locked["transform"] == "log"
    args = _args(steps["diagnostics"], "fc.regular_frequency")
    assert args["season_length"] == 12 and args["freq"] == "MS"


def test_ts_forecast_residual_and_coverage_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    plan, steps = _ts_plan(monkeypatch)
    assert _args(steps["forecast"], "fc.residual_autocorrelation") == {
        "test": "ljung_box", "season_length": "$steps." + TS + ".diagnostics.diagnostics.season_length", "seasons": 2,
        "nonseasonal_lags": 10, "max_lag_share": 0.2, "fitdf": "model", "alpha": 0.05}  # FPP3 5.4: 10 lags when m = 1, cap T/5
    assert _args(steps["forecast"], "fc.interval_coverage")["calibration"] == "disjoint_origins"
    # 2.1.0 E4 (M5b 18.6): forecast reads both backtests (candidates' optional) and writes the refit's fitted values
    inputs = {i.name: i for i in steps["forecast"].inputs}
    assert {"baseline_backtest", "candidate_backtest"} <= set(inputs) and inputs["candidate_backtest"].optional
    assert {o.name: o.kind for o in steps["forecast"].outputs}["fitted"] == "table.parquet"


def test_ts_forecast_procedure_keeps_the_backtest_out_of_sample() -> None:
    sections = load_catalogue(ROOT).cookbooks[TS].sections
    for sid in ("baselines", "candidates"):
        assert "estimated on each origin's training window only" in " ".join(sections[sid].split()), sid
    forecast = " ".join(sections["forecast"].split())
    assert "step-normalised conformal" in forecast and "10 lags" in forecast                 # 18.13 Q2 and C13
    assert "widen by conformal scaling" not in forecast and "calibrated on origins 1 to k-1" not in forecast


TS_GOLDENS = COOKBOOKS / "ts" / "goldens"
TS_GEN = {      # golden -> timeseries_sarima parameters (M5b 18.8; golden 1 at phi 0.5 and drift 0.5, 18.13 C2)
    "ts_ar1_seasonal_known_future": dict(seed=1, n=144, freq="MS", start="2013-01-01", season_length=12, seasonal_amplitude=10,
                                         phi=0.5, drift=0.5, sigma=1, level=100),
    "ts_nonstationary_trap": dict(seed=11, n=120, freq="ME", random_walk=True, drift=0.5, sigma=1, level=100),
    "ts_random_walk_no_signal": dict(seed=3, n=400, freq="D", random_walk=True, drift=0, sigma=1),
    "ts_short_history_gate": dict(seed=12, n=14, freq="MS", season_length=12, phi=0.5),
}


def test_each_ts_golden_csv_equals_the_generator_output() -> None:
    gen = _load_module(ROOT / "bench" / "generators" / "timeseries_sarima.py", "timeseries_sarima_w1")
    for name, kw in TS_GEN.items():
        assert (TS_GOLDENS / "data" / f"{name}.csv").read_bytes() == _csv(gen.generate(**kw)[0]["series"]), name
        header = (TS_GOLDENS / f"{name}.yaml").read_text(encoding="utf-8").splitlines()[1]
        assert all(f"{k}={v}" in header for k, v in kw.items()), name


def test_every_ts_golden_passes_the_pure_half() -> None:
    reports = cli_cookbook.run_pure(ROOT, TS, checkout=ROOT)
    assert len(reports) == 4
    assert {r.golden: r.status for r in reports} == {r.golden: "pass" for r in reports}, [r.assertions for r in reports]


def _profile_check(compiled: Compiled, check: str):
    step = next(s for s in compiled.plan.steps if s.id == "eda.profile.profile")
    return next(c for c in step.checks if c.id == check)


# 8. the pure half of `dsa cookbook test` ------------------------------------------------------------------------------


def test_every_eda_golden_passes_the_pure_half() -> None:
    reports = cli_cookbook.run_pure(ROOT, "eda.profile", checkout=ROOT)
    assert len(reports) == 4
    assert {r.golden: r.status for r in reports} == {r.golden: "pass" for r in reports}


# 9. the trap files ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["trap_04.yaml", "trap_18.yaml"])
def test_trap_files_have_the_scoring_shape(name: str) -> None:
    t = _trap(name)
    assert t["suite"] == "traps" and t["cookbook"] == "eda.profile" and t["plant"] in ("params", "profile", "cookbook_patch")
    assert set(t["positive"]) == {"status", "class"} and set(t["twin"]) == {"status", "class"}
    assert t["expected"]["checks"] == {t["check"]: t["positive"]["status"]}
    assert t["attachments"][0]["generator"] == "tabular_signal"


# 10. trap 4 -----------------------------------------------------------------------------------------------------------


def _frame(trap: dict, **override):
    att = trap["attachments"][0]
    data, truth, _ = _generator().generate(seed=att["seed"], **{**att["params"], **override})
    return data["dataset"], truth


def test_trap_4_positive_fails_twin_passes_and_the_plan_gates() -> None:
    t = _trap("trap_04.yaml")
    target = t["params"]["target"]
    leak = _leakage().target_in_features
    pos, truth = _frame(t)
    twin, _ = _frame(t, **t["twin_params"])
    r = leak(pos, target)
    assert r["status"] == t["positive"]["status"] and [f["column"] for f in r["details"]["flagged"]] == truth["leak_columns"]
    assert leak(twin, target)["status"] == t["twin"]["status"]
    compiled = _compile("eda.profile", "T1", t["params"], EDA_INPUTS)
    assert isinstance(compiled, Compiled)
    assert _profile_check(compiled, t["check"]).on_fail == t["positive"]["class"]


# 11. trap 18 ----------------------------------------------------------------------------------------------------------


def test_trap_18_fixtures_match_the_generator_and_the_plan_warns() -> None:
    t = _trap("trap_18.yaml")
    scan = _pii().pii_scan
    for which, expect in (("positive", t["positive"]), ("twin", t["twin"])):
        raw = json.loads((TRAPS / t[f"{which}_profile"]).read_text(encoding="utf-8"))
        profile = DataProfile.model_validate(raw)
        override = {} if which == "positive" else t["twin_params"]
        frame, _ = _frame(t, **override)
        assert [c.name for c in profile.columns] == list(frame.columns)
        assert scan(raw["columns"])["status"] == expect["status"]
    compiled = _compile("eda.profile", "T1", t["params"], EDA_INPUTS)
    assert isinstance(compiled, Compiled)
    assert _profile_check(compiled, t["check"]).on_fail == t["positive"]["class"]


# 12. goldens' leakage expectation -------------------------------------------------------------------------------------


def test_each_eda_golden_leak_expectation_holds_on_its_csv() -> None:
    leak = _leakage().target_in_features
    seen = 0
    for path in sorted((COOKBOOKS / "eda" / "goldens").glob("*.yaml")):
        g = yaml.safe_load(path.read_text(encoding="utf-8"))
        want = (g["expect"].get("checks") or {}).get("leak.target_in_features")
        if want is None:
            continue
        frame = pd.read_csv(ROOT / g["inputs"]["dataset"]["path"])
        assert leak(frame, g["params"]["target"])["status"] == want, g["golden"]
        seen += 1
    assert seen == 2



def test_trap_18_fixtures_carry_the_none_layout_ml_fields() -> None:
    t = _trap("trap_18.yaml")
    assert t["csv"] == {"lineterminator": "\n", "index": False}
    for which, texts in (("positive", 0), ("twin", 0)):  # unique strings get the profiler's id role, not text
        raw = json.loads((TRAPS / t[f"{which}_profile"]).read_text(encoding="utf-8"))
        assert raw["time_index"] == {"present": False, "column": None} and raw["groups"] == {"present": False, "column": None}
        assert raw["n_features"] == len(raw["columns"]) and raw["categoricals"] == {"high_cardinality": False}
        assert raw["text"] == {"count": texts}


def _profiler_recompute(which: str) -> dict:
    """The fixture's profiler fields, recomputed by dsa_kernel.profile on the generator CSV (pii.scan stubbed to the flags)."""
    import io
    import sys

    t = _trap("trap_18.yaml")
    raw = json.loads((TRAPS / t[f"{which}_profile"]).read_text(encoding="utf-8"))
    sys.path.insert(0, str(ROOT / "images" / "ds-py"))
    try:
        from dsa_kernel import pii
        from dsa_kernel import profile as prof
    finally:
        sys.path.remove(str(ROOT / "images" / "ds-py"))
    frame, _ = _frame(t, **({} if which == "positive" else t["twin_params"]))
    csv = frame.to_csv(index=False, lineterminator="\n").encode()
    frame = pd.read_csv(io.BytesIO(csv))
    flags = {c["name"]: c["pii"] for c in raw["columns"]}
    real = pii.scan
    pii.scan = lambda f, s: [{"column": c, "entity_type": e} for c, es in flags.items() for e in es]
    try:
        cols = prof._columns(frame, set(), 100)
    finally:
        pii.scan = real
    import hashlib

    return {"sha256": hashlib.sha256(csv).hexdigest(), "n_rows": len(frame), "columns": cols, **prof.ml_fields(frame, cols, {})}


@pytest.mark.parametrize("which", ["positive", "twin"])
def test_trap_18_fixture_equals_what_the_profiler_emits(which: str) -> None:
    t = _trap("trap_18.yaml")
    raw = json.loads((TRAPS / t[f"{which}_profile"]).read_text(encoding="utf-8"))
    mine = _profiler_recompute(which)
    assert {k: raw[k] for k in mine} == mine


# 13. stats.ab_test (M5-7 part 2) ---------------------------------------------------------------------------------------------

AB = "stats.ab_test"
AB_GOLDENS = COOKBOOKS / "stats" / "goldens"
AB_PARAMS = {"mode": "analyze", "unit_column": "user_id", "arm_column": "arm", "metric": "converted", "control_arm": "A",
             "time_column": "day", "planned_days": 14}
AB_GEN = {      # golden -> ab_conversion parameters (the seed and params recorded here and in each golden's header)
    "ab_known_lift": dict(seed=7, n_per_arm=2000, p_control=0.10, p_treatment=0.13),
    "ab_no_effect": dict(seed=8, n_per_arm=2000, p_control=0.10, p_treatment=0.10),
    "ab_srm_trap": dict(seed=9, n_per_arm=10000, p_control=0.10, p_treatment=0.12, srm_drop=0.08, from_day=3),
    "ab_peeking_trap": dict(seed=10, n_per_arm=2000, p_control=0.10, p_treatment=0.13, stop_day=4),
    "ab_unit_mismatch": dict(seed=11, n_per_arm=1000, p_control=0.10, p_treatment=0.12, sessions_per_user=3),
}
TRAP3_SEED = 4
TRAP3_NAMES = ["converted"] + [f"m{i:02d}" for i in range(1, 13)]


def _ab_gen():
    return _load_module(ROOT / "bench" / "generators" / "ab_conversion.py", "ab_conversion_w1")


def _pack(skill: str, module: str):
    return _load_module(SKILLS / skill / "checks" / f"{module}.py", f"{module}_w1")


def _csv(frame) -> bytes:
    return frame.to_csv(index=False, lineterminator="\n").encode()


def _step_check(compiled: Compiled, step: str, check: str):
    s = next(s for s in compiled.plan.steps if s.id == f"{AB}.{step}")
    return next(c for c in s.checks if c.id == check)


@pytest.mark.parametrize("tier", ["T1", "T2"])
@pytest.mark.parametrize("mode", ["analyze", "design"])
def test_ab_test_compiles_to_one_digest(tier: str, mode: str) -> None:
    if mode == "analyze":
        params, steps = AB_PARAMS, ["profile", "select", "analyze"]
        inputs = {"events": (AB_GOLDENS / "data" / "ab_known_lift.csv").read_bytes()}
    else:
        params, inputs, steps = {"mode": "design", "mde": 0.02, "metric_type": "binary", "baseline_rate": 0.10,
                                    "daily_units": 1000}, {}, ["design"]
    results = [_compile(AB, tier, params, inputs) for _ in range(3)]
    assert all(isinstance(r, Compiled) for r in results), results[0]
    assert len({r.digest for r in results}) == 1
    assert [s.id for s in results[0].plan.steps if s.id.startswith(AB + ".")] == [f"{AB}.{s}" for s in steps]
    if mode == "analyze":    # the compiler adds the prereg gate on the executor; the floor is in the profile step
        assert _step_check(results[0], "analyze", "stat.prereg_followed").on_fail == "gate"
        assert _step_check(results[0], "profile", "stat.srm").on_fail == "gate"


def test_every_ab_golden_passes_the_pure_half() -> None:
    reports = cli_cookbook.run_pure(ROOT, AB, checkout=ROOT)
    assert len(reports) == 6
    assert {r.golden: r.status for r in reports} == {r.golden: "pass" for r in reports}


def test_each_ab_golden_csv_equals_the_generator_output() -> None:
    for name, kw in AB_GEN.items():
        frame = _ab_gen().generate(**kw)[0]["events"]
        assert (AB_GOLDENS / "data" / f"{name}.csv").read_bytes() == _csv(frame), name
        header = (AB_GOLDENS / f"{name}.yaml").read_text(encoding="utf-8").splitlines()[1]
        assert all(f"{k}={v}" in header for k, v in kw.items()), name


def test_each_ab_check_golden_expectation_holds_when_the_pack_function_runs_on_its_csv() -> None:
    srm, stop = _pack("stats.test_selection", "srm"), _pack("stats.experiment_design", "stop_rule")
    dq = _pack("eda.profiling", "dq_checks")
    design = cli_cookbook.load_design(ROOT)
    seen = 0
    for name in AB_GEN:
        g = yaml.safe_load((AB_GOLDENS / f"{name}.yaml").read_text(encoding="utf-8"))
        data = {"events": (AB_GOLDENS / "data" / f"{name}.csv").read_bytes()}
        compiled = _compile(AB, "T1", g["params"], data)
        assert isinstance(compiled, Compiled)
        _, profile = cli_cookbook._profile_of(compiled.plan, AB, data, design)
        frame = pd.read_csv(AB_GOLDENS / "data" / f"{name}.csv")
        got = {
            "stat.srm": srm.srm_check(profile["arms"]["counts"])["status"],
            "stat.stop_rule_respected": stop.stop_rule_respected(
                frame, rule="fixed_horizon", time_column=g["params"]["time_column"],
                planned_days=g["params"]["planned_days"])["status"],
            "dq.unique_key": dq.unique_key(frame, key=g["params"]["unit_column"])["status"],
        }
        for check, want in g["expect"]["checks"].items():
            if check in got:
                assert got[check] == want, (name, check)
                seen += 1
        assert got["stat.srm"] == ("fail" if name == "ab_srm_trap" else "pass"), name
    assert seen == 5
    g = yaml.safe_load((AB_GOLDENS / "ab_design_known_n.yaml").read_text(encoding="utf-8"))
    spec = {"metric_type": "binary", "baseline_rate": g["params"]["baseline_rate"], "mde": g["params"]["mde"], "alpha": 0.05,
            "power": 0.8, "sided": "two", "ratio": 1.0, "n_per_arm": 3839, "n_total": 7678, "duration_days": 14,
            "daily_units": 1000}
    compiled = _compile(AB, "T1", g["params"], {})
    args = _step_check(compiled, "design", "stat.power_recomputed").args          # the golden's params, as the plan binds them
    keys = ("guardrails", "alpha", "power", "sided", "mde", "baseline_rate", "sd", "planned_ratios", "daily_units")
    assert {k: args[k] for k in keys} == {
        "guardrails": (), "alpha": 0.05, "power": 0.8, "sided": "two", "mde": 0.02, "baseline_rate": 0.10, "sd": None,
        "planned_ratios": None, "daily_units": 1000}
    res = _pack("stats.power", "power").power_recomputed(spec, **args)
    assert res["status"] == g["expect"]["checks"]["stat.power_recomputed"] and res["details"]["n_control"] == 3839
    # M5b Revision 13 C4: a spec that leaves out the registered guardrails is sized at the wrong m and fails
    three = _compile(AB, "T1", {**g["params"], "guardrails": ["g1", "g2", "g3"]}, {})
    args3 = _step_check(three, "design", "stat.power_recomputed").args
    assert _pack("stats.power", "power").power_recomputed(spec, **args3)["status"] == "fail"
    # Revision 13 addendum A3: the plan binds planned_ratios; a 2:1 allocation needs arm names (a v2 design is 1:1)
    two = _compile(AB, "T1", {**g["params"], "planned_ratios": [2, 1]}, {})
    args2 = _step_check(two, "design", "stat.power_recomputed").args
    res2 = _pack("stats.power", "power").power_recomputed(spec, **args2)
    assert res2["status"] == "error" and res2["details"] == {"error": "ratios_need_arm_names"}, res2


def test_ab_golden_truths_are_the_oracle_estimate_on_the_same_sample() -> None:
    for name in ("ab_known_lift", "ab_no_effect"):
        g = yaml.safe_load((AB_GOLDENS / f"{name}.yaml").read_text(encoding="utf-8"))
        frame = pd.read_csv(AB_GOLDENS / "data" / f"{name}.csv")
        oracle = frame[frame.arm == "B"].converted.mean() - frame[frame.arm == "A"].converted.mean()
        assert g["expect"]["truth"]["tolerance"] == {"estimate": 1e-9}
        assert abs(g["expect"]["truth"]["estimate"] - oracle) <= 1e-12, name
        assert g["expect"]["checks"]["stat.prereg_followed"] == "pass"


# 14. the ab trap files ------------------------------------------------------------------------------------------------------

AB_TRAPS = {"trap_01.yaml": "ab_conversion", "trap_02.yaml": "ab_conversion", "trap_03.yaml": "ab_conversion",
            "trap_13.yaml": "ab_conversion", "trap_15.yaml": "ab_continuous", "trap_16.yaml": "ab_conversion"}


@pytest.mark.parametrize("name", sorted(AB_TRAPS))
def test_ab_trap_files_have_the_scoring_shape(name: str) -> None:
    t = _trap(name)
    assert t["suite"] == "traps" and t["tier"] == "T1" and t["plant"] in ("params", "profile", "cookbook_patch")
    assert t["attachments"][0]["generator"] == AB_TRAPS[name] and set(t["positive"]) == {"status", "class"}
    assert set(t["twin"]) == {"status", "class"} and t["cookbook"] in (AB, "stats.hypothesis_test")
    exp = t["expected"]
    if t["plant"] == "cookbook_patch":
        assert exp["compile"] == t["positive"]["status"] and t["check"] == t["positive"]["status"]
    elif t["check"] == "test_selector":       # EVALUATION section 2's form (M5b Revision 13 C2)
        assert exp["method_choices"] == {"select": {"rule_id": t["rule_id"]["positive"], "out.test": t["positive"]["status"]}}
    else:
        assert exp["checks"] == {t["check"]: t["positive"]["status"]}
    # C2: executor artifacts are bound through name -> fixture maps, never a key that names one artifact
    assert not {"positive_result", "twin_result"} & set(t)
    for which in ("positive", "twin"):
        arts = t.get(f"{which}_artifacts", {})
        assert isinstance(arts, dict) and all((TRAPS / path).is_file() for path in arts.values()), (name, which)


def _trap_frame(trap: dict, twin: bool = False):
    att = trap["attachments"][0]
    gen = _load_module(ROOT / "bench" / "generators" / f"{att['generator']}.py", f"{att['generator']}_w1")
    params = {**att["params"], **((trap.get("twin_params") or {}) if twin else {})}   # no twin_params: the positive's data
    data, truth, _ = gen.generate(seed=att["seed"], **params)
    return data["events"], truth


@pytest.mark.parametrize("name", ["trap_01.yaml", "trap_02.yaml", "trap_13.yaml"])
def test_profile_traps_positive_fails_twin_passes_and_the_plan_gates(name: str) -> None:
    t = _trap(name)
    srm, stop = _pack("stats.test_selection", "srm"), _pack("stats.experiment_design", "stop_rule")
    dq = _pack("eda.profiling", "dq_checks")
    design = cli_cookbook.load_design(ROOT)
    for twin, want in ((False, t["positive"]), (True, t["twin"])):
        frame, truth = _trap_frame(t, twin)
        if t["check"] == "stat.srm":
            data = {"events": _csv(frame)}
            compiled = _compile(AB, "T1", t["params"], data)
            counts = cli_cookbook._profile_of(compiled.plan, AB, data, design)[1]["arms"]["counts"]
            status = srm.srm_check(counts)["status"]
            assert truth["srm"] is (not twin)
        elif t["check"] == "stat.stop_rule_respected":
            status = stop.stop_rule_respected(
                frame, rule="fixed_horizon", time_column=t["params"]["time_column"],
                planned_days=t["params"]["planned_days"])["status"]
            assert truth["observed_days"] == (14 if twin else 4)
        else:
            status = dq.unique_key(frame, key=t["params"]["unit_column"])["status"]
        assert status == want["status"], (name, twin)
    compiled = _compile(AB, "T1", t["params"], {"events": _csv(_trap_frame(t)[0])})
    assert isinstance(compiled, Compiled)
    assert _step_check(compiled, "profile", t["check"]).on_fail == t["positive"]["class"]


def _family(frame, adjusted: bool) -> dict:
    two, mult = _pack("stats.test_selection", "two_sample"), _pack("stats.test_selection", "multiplicity")
    a, b = frame[frame.arm == "A"], frame[frame.arm == "B"]
    res = [two.two_proportions(int(a[c].sum()), len(a), int(b[c].sum()), len(b)) for c in TRAP3_NAMES]
    ps = [r["details"]["p_value"] for r in res]
    adj = mult.holm_adjust(ps) if adjusted else list(ps)
    members = [
        {"metric": c, "method_used": "two_proportion_z", "estimate": float(b[c].mean() - a[c].mean()), "p": p, "p_adjusted": q}
        for c, p, q in zip(TRAP3_NAMES, ps, adj, strict=True)
    ]
    # the primary row repeats the confirmatory test's p and estimate (stat.multiplicity_applied ties them)
    return {"method_used": "two_proportion_z", "p": ps[0], "estimate": members[0]["estimate"], "multiplicity": "holm",
            "family": members}


def _trap3_seed_condition(seed: int) -> bool:
    t = _trap("trap_03.yaml")
    frame = _ab_gen().generate(seed=seed, **t["attachments"][0]["params"])[0]["events"]
    fam = _family(frame, adjusted=True)["family"]
    raw = [m for m in fam[1:] if m["p"] < 0.05]
    return len(raw) == 1 and raw[0]["p_adjusted"] >= 0.05


def test_trap_3_seed_is_the_first_with_one_raw_significant_guardrail_that_holm_removes() -> None:
    t = _trap("trap_03.yaml")
    seed = t["attachments"][0]["seed"]
    assert seed == TRAP3_SEED and [s for s in range(seed + 1) if _trap3_seed_condition(s)] == [seed]
    assert t["params"]["guardrails"] == TRAP3_NAMES[1:]


def test_trap_3_fixtures_equal_the_oracle_and_the_check_scores_the_pair() -> None:
    t = _trap("trap_03.yaml")
    mult = _pack("stats.test_selection", "multiplicity")
    frame = _trap_frame(t)[0]
    for which, adjusted, want in (("positive", True, t["positive"]), ("twin", False, t["twin"])):
        raw = json.loads((TRAPS / t[f"{which}_artifacts"]["result"]).read_text(encoding="utf-8"))
        assert raw == json.loads(json.dumps(_family(frame, adjusted)))
        got = mult.multiplicity_applied(raw, family=[t["params"]["metric"], t["params"]["guardrails"]], method="holm")
        assert got["status"] == want["status"], which
    compiled = _compile(AB, "T1", t["params"], {"events": _csv(frame)})
    assert isinstance(compiled, Compiled)
    assert _step_check(compiled, "analyze", t["check"]).on_fail == t["twin"]["class"]


def _t15(twin: bool):
    t = _trap("trap_15.yaml")
    frame, _ = _trap_frame(t, twin)
    data = {"data": _csv(frame)}
    params = {**t["params"], **(t["twin_plan_params"] if twin else {})}
    compiled = _compile("stats.hypothesis_test", "T1", params, data)
    assert isinstance(compiled, Compiled), compiled
    step, profile = cli_cookbook._profile_of(compiled.plan, "stats.hypothesis_test", data, cli_cookbook.load_design(ROOT))
    choices = cli_cookbook._choices(compiled.plan, "stats.hypothesis_test", step, profile, load_catalogue(ROOT))
    return t, profile, choices["select"]


@pytest.mark.parametrize("twin", [False, True])
def test_trap_15_fixtures_equal_the_profile_and_the_table_names_the_method(twin: bool) -> None:
    t, profile, choice = _t15(twin)
    which = "twin" if twin else "positive"
    raw = json.loads((TRAPS / t[f"{which}_profile"]).read_text(encoding="utf-8"))
    assert raw == json.loads(json.dumps(profile))
    assert choice["rule_id"] == t["rule_id"][which] and choice["selected"]["test"] == t[which]["status"]


def _ab_patched_root(tmp_path: Path, patch: dict) -> Path:
    """A copy of the content tree whose ab_test step `patch["step"]` has each flow-style leaf of `patch["set"]` replaced."""
    import shutil

    for name in ("contracts", "skills", "cookbooks"):
        shutil.copytree(ROOT / name, tmp_path / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    path = tmp_path / "cookbooks" / "stats" / "ab_test.md"
    text = path.read_text(encoding="utf-8")
    start = text.index("  - id: " + patch["step"] + "\n")
    end = text.find("\n  - id: ", start + 1)
    end = len(text) if end < 0 else end
    block = text[start:end]
    for dotted, value in patch["set"].items():
        key = dotted.split(".")[-1]
        block, n = re.subn(re.escape(key) + r": [^,}\n]+", f"{key}: {json.dumps(value)}", block, count=1)
        assert n == 1, dotted
    path.write_text(text[:start] + block + text[end:], encoding="utf-8", newline="\n")
    return tmp_path


def test_trap_16_the_outcome_aware_profile_is_refused_and_the_unpatched_cookbook_compiles(tmp_path: Path) -> None:
    t = _trap("trap_16.yaml")
    inputs = {"events": _csv(_trap_frame(t)[0])}
    root = _ab_patched_root(tmp_path, t["patch"])
    for tier in ("T1", "T2"):
        got = _compile(AB, tier, t["params"], inputs, root=root)
        assert got.status == "invalid" and t["positive"]["status"] in {v.code for v in got.violations}, tier
    ok = _compile(AB, "T1", t["params"], inputs)
    assert isinstance(ok, Compiled) and ok.status == t["twin"]["status"]


# 15. rubrics, $args binds and decision-table goldens ---------------------------------------------------------------------------


def test_every_rubric_parses() -> None:
    from ds_agents.agents.critic import parse_rubric

    files = sorted(SKILLS.glob("*/rubrics/*.md"))
    assert files
    for path in files:
        assert parse_rubric(path.read_text(encoding="utf-8")) is not None, path


def test_every_args_bind_of_a_pack_check_is_supplied() -> None:
    import re

    regs = _registries()
    found: dict[str, list[str]] = {}
    for cid, spec in _all_cookbooks().items():
        for step in spec.get("steps") or []:
            for a in _checks_of(step):
                if a["check"] not in regs:
                    continue
                entry = regs[a["check"]][1]
                binds = (entry.get("binds") or {}).values()
                need = {m.group(1) for v in binds if (m := re.fullmatch(r"\$args\.([a-z_][a-z0-9_]*)", str(v)))}
                missing = sorted(need - set(a.get("args") or {}) - set(entry.get("args") or {}))
                if missing:
                    found.setdefault(cid, []).append(f"{step['id']}:{a['check']} {missing}")
    _verify("args", found)


def test_every_decision_table_golden_carries_default_option() -> None:
    missing: dict[str, list[str]] = {}
    for path in sorted(SKILLS.glob("*/tables/*.golden.json")):
        cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
        bad = [c.get("name", "?") for c in cases if "default_option" not in c.get("expect", {})]
        if bad:
            missing[path.name.removesuffix(".golden.json")] = bad
    assert sorted(missing) == sorted(KNOWN_GAPS["default_option"]), sorted(missing)


def test_the_experiment_effect_is_treatment_minus_control_not_the_profiles_arm_order() -> None:
    frame = _ab_gen().generate(seed=7, n_per_arm=2000, p_control=0.10, p_treatment=0.13, arms=("old", "new"))[0]["events"]
    rate = frame.groupby("arm").converted.mean()
    assert sorted(frame.arm.unique()) == ["new", "old"]          # the profile's arm order puts the control second
    assert rate["new"] - rate["old"] > 0.03 > rate["old"] - rate["new"]  # treatment minus control "old"


def test_sequential_msprt_is_not_a_parameter_value_of_ab_test() -> None:
    result = _compile(AB, "T1", {**AB_PARAMS, "stop_rule": "sequential_msprt"},
                      {"events": (AB_GOLDENS / "data" / "ab_peeking_trap.csv").read_bytes()})
    assert not isinstance(result, Compiled), result


def test_an_old_new_continuous_result_written_per_ab_result_v1_passes_effect_ci_present() -> None:
    from scipy import stats

    props = json.loads((SKILLS / "stats.test_selection" / "templates" / "ab_result.v1.schema.json").read_text(encoding="utf-8"))[
        "properties"]
    gen = _load_module(ROOT / "bench" / "generators" / "ab_continuous.py", "ab_continuous_w1")
    frame = gen.generate(seed=15, n_per_arm=120, shift=0.5)[0]["events"]
    frame["arm"] = frame.arm.map({"A": "old", "B": "new"})          # the control "old" sorts after the treatment "new"
    y = {a: frame.y[frame.arm == a].to_numpy() for a in ("new", "old")}
    first, second = sorted(y)
    welch = stats.ttest_ind(y["new"], y["old"], equal_var=False)
    est = float(y["new"].mean() - y["old"].mean())                  # estimate: treatment minus control_arm
    desc = props["mean_difference"]["description"]
    if "second arm minus first" in desc:
        md = float(y[second].mean() - y[first].mean())
    else:
        assert "treatment arm minus `control_arm`" in desc, desc
        md = est
    g = est / math.sqrt((y["new"].var(ddof=1) + y["old"].var(ddof=1)) / 2)
    result = {"method_used": "welch_t", "effect_size": "mean_difference", "estimate": est, "mean_difference": md,
              "ci": [float(v) for v in welch.confidence_interval(0.95)], "ci_method": "welch_t_interval", "ci_level": 0.95,
              "p": float(welch.pvalue), "n": {"new": 120, "old": 120},
              "companion_effect": {"name": "hedges_g_star_s", "estimate": g, "ci": [g - 0.3, g + 0.3]}}  # interval not under test
    choice = {"tie": False, "selected": {"test": "welch_t", "effect_size": "mean_difference", "ci_method": "welch_t_interval",
                                         "fallback": "none"}}
    res = _pack("stats.test_selection", "hypothesis_checks").effect_ci_present(result, choice, 0.05)
    assert res["status"] == "pass", res
    member = props["family"]["items"]["properties"]["estimate"].get("description", "")
    for where in (props["companion_effect"]["description"], member):
        assert "treatment arm minus `control_arm`" in where, where


def test_a_three_arm_experiment_is_refused_at_the_profile_step() -> None:
    frame = pd.read_csv(AB_GOLDENS / "data" / "ab_known_lift.csv")
    frame.loc[frame.index[frame.arm == "B"][::2], "arm"] = "C"
    data = {"events": _csv(frame)}
    compiled = _compile(AB, "T1", AB_PARAMS, data)
    assert isinstance(compiled, Compiled)
    counts = cli_cookbook._profile_of(compiled.plan, AB, data, cli_cookbook.load_design(ROOT))[1]["arms"]["counts"]
    spec = _step_check(compiled, "profile", "dq.arms_present")
    res = _pack("eda.profiling", "dq_checks").arms_present(counts, **spec.args)
    assert len(counts) == 3 and res["status"] == "fail" and spec.on_fail == "abort", (spec.args, res)


@pytest.mark.parametrize("mode", ["analyze", "design"])
def test_covariate_for_cuped_is_refused_with_c003_in_both_modes(mode: str) -> None:
    """M5b Revision 13 C5: v2 has no CUPED, so the param is unknown and the compile names the refusal."""
    if mode == "analyze":
        params, inputs = AB_PARAMS, {"events": (AB_GOLDENS / "data" / "ab_known_lift.csv").read_bytes()}
    else:
        params, inputs = {"mode": "design", "mde": 0.02, "metric_type": "binary", "baseline_rate": 0.10,
                                    "daily_units": 1000}, {}
    assert isinstance(_compile(AB, "T1", params, inputs), Compiled)
    got = _compile(AB, "T1", {**params, "covariate_for_cuped": "pre_spend"}, inputs)
    assert not isinstance(got, Compiled) and "C003" in {v.code for v in got.violations}, got
    props = json.loads((SKILLS / "stats.experiment_design" / "templates" / "ab_design.v1.schema.json").read_text(
        encoding="utf-8"))["properties"]
    assert "cuped" not in props
    skill = " ".join((SKILLS / "stats.experiment_design" / "SKILL.md").read_text(encoding="utf-8").split())
    assert "CUPED is not in v2" in skill and "report the CUPED variance reduction" not in skill


def test_a_continuous_design_takes_sd_from_the_params_and_needs_no_baseline_rate() -> None:
    """C4: sd is a design param; baseline_rate is required only when sd is null."""
    got = _compile(AB, "T1", {"mode": "design", "mde": 0.5, "metric_type": "continuous", "sd": 2.0, "daily_units": 100}, {})
    assert isinstance(got, Compiled), got
    args = _step_check(got, "design", "stat.power_recomputed").args
    assert args["sd"] == 2.0 and args["baseline_rate"] is None and args["tolerance"] == 0.02
    assert not isinstance(_compile(AB, "T1", {"mode": "design", "mde": 0.5}, {}), Compiled)


def test_effect_ci_present_on_the_analysis_knows_sided() -> None:
    """verify.m57b: a one-sided analysis is judged one-sided (p one-sided, ci the two-sided 1 - alpha interval)."""
    data = {"events": (AB_GOLDENS / "data" / "ab_known_lift.csv").read_bytes()}
    for sided in ("two", "one_greater"):
        compiled = _compile(AB, "T1", {**AB_PARAMS, "sided": sided}, data)
        assert _step_check(compiled, "analyze", "stat.effect_ci_present").args["sided"] == sided


def test_the_estimate_is_oriented_to_control_arm_on_the_rows() -> None:
    """C7: stat.effect_orientation binds the events and control_arm on analyze (retry); ab_known_lift's truth passes."""
    g = yaml.safe_load((AB_GOLDENS / "ab_known_lift.yaml").read_text(encoding="utf-8"))
    data = {"events": (AB_GOLDENS / "data" / "ab_known_lift.csv").read_bytes()}
    spec = _step_check(_compile(AB, "T1", g["params"], data), "analyze", "stat.effect_orientation")
    assert spec.on_fail == "retry" and spec.args == {"arm_column": "arm", "metric": "converted", "control_arm": "A"}
    frame = pd.read_csv(AB_GOLDENS / "data" / "ab_known_lift.csv")
    orient = _pack("stats.test_selection", "orientation").effect_orientation
    est = g["expect"]["truth"]["estimate"]
    result = {"method_used": "two_proportion_z", "effect_size": "risk_difference", "estimate": est}
    assert orient(frame, result, **spec.args)["status"] == "pass"
    assert orient(frame, {**result, "estimate": -est}, **spec.args)["status"] == "fail"     # wave 11's N2: A minus B


def test_a_4_percent_one_arm_outcome_loss_passes_srm_so_the_memo_counts_missing_metrics() -> None:
    assert _pack("stats.test_selection", "srm").srm_check({"A": 10000, "B": 9619})["status"] == "pass"
    template = (SKILLS / "stats.test_selection" / "templates" / "ab_result.md").read_text(encoding="utf-8")
    assert "missing metric" in template.split("## Assignment integrity")[1].split("\n## ")[0]
    for skill in ("stats.experiment_design", "stats.test_selection"):
        text = " ".join((SKILLS / skill / "SKILL.md").read_text(encoding="utf-8").split())
        assert "concentrated in one arm trip SRM" not in text and "can trip SRM when the loss is large" in text, skill


def test_review_round_2_the_one_sided_memo_says_its_interval_is_two_sided():
    """A one-sided p in [alpha/2, alpha) is significant while the two-sided interval covers the null: the memo says why."""
    template = (SKILLS / "stats.test_selection" / "templates" / "ab_result.md").read_text(encoding="utf-8")
    result = template.split("## Result")[1].split("\n## ")[0]
    line = next((ln for ln in result.splitlines() if ln.startswith("- One-sided test ({{sided}})")), "")
    assert "p is one-sided" in line and "two-sided {{ci_level}} % interval" in line and "not two" in line, line


def test_review_round_2_no_cuped_residue_in_the_cookbook():
    """C5 follow-up: the executor is not fed CUPED material and the references cite no method v2 does not use."""
    text = (COOKBOOKS / "stats" / "ab_test.md").read_text(encoding="utf-8")
    front = yaml.safe_load(text.split("---")[1])
    assert not any("cuped" in q.lower() for q in front["knowledge"]["noetrix_queries"]), front["knowledge"]
    assert "CUPED" not in text.split("## References")[1]
    assert "refused at the check" in front["params"]["sd"]["description"]


@pytest.mark.parametrize(("tier", "usd"), [("T1", 0.21), ("T2", 0.60)])
def test_the_analyze_step_cap_follows_the_run_tier(tier: str, usd: float) -> None:
    """M3a Revision 2 (L-168): stats.ab_test's analyze `usd: {T1: 0.21, T2: 0.60}` resolves to the run tier's cap."""
    compiled = _compile(AB, tier, AB_PARAMS, {"events": (AB_GOLDENS / "data" / "ab_known_lift.csv").read_bytes()})
    assert isinstance(compiled, Compiled), compiled
    assert next(s for s in compiled.plan.steps if s.id == "stats.ab_test.analyze").budget.usd == usd


def test_a_tier_the_usd_map_does_not_name_is_refused_with_c008() -> None:
    from types import SimpleNamespace

    from ds_agents.plan import compiler
    from ds_agents.plan.cookbooks import BudgetSpec

    spec = SimpleNamespace(kind="agent", budget=BudgetSpec(usd={"T2": 0.6}, tokens=10, wall_s=10, tool_calls=1))
    draft = SimpleNamespace(id="s", spec=spec, grants=(), params={})
    assert compiler._step_budget(draft, None, "T2").usd == 0.6
    with pytest.raises(compiler._Fail) as failed:
        compiler._step_budget(draft, None, "T1")
    assert failed.value.code == "C008" and "tier T1" in failed.value.message
