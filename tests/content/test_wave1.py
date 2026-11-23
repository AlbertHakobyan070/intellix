"""Wave 1 content rules over the whole shipped tree (docs/contracts/M5b.md section 7, Revisions 3, 9, 11)
and the eda.profile cookbook.

Hermetic: files and the pure half of `dsa cookbook test` only. Failures that belong to other work packages' files are listed in
KNOWN_GAPS (as in tests/test_cookbook_content.py): each is asserted still failing with exactly the recorded problems, so a fix
forces the entry out. Front matter is read from every cookbooks/**/*.md directly, so a cookbook the loader refuses
(ts.forecast_univariate) is covered too.
"""

from __future__ import annotations

import ast
import importlib.util
import json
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
LOADER_GAPS = [
    ("cookbooks/ts/forecast_univariate.md", "L007"),
    ("cookbooks/ts/forecast_univariate.md", "L007"),
    ("cookbooks/ts/forecast_univariate.md", "L007"),
    ("cookbooks/ts/forecast_univariate.md", "L008"),
]
KNOWN_GAPS: dict[str, dict[str, list[str]]] = {
    "c012": {
        "ml.tabular_classification": [
            "split:leak.temporal_split", "split:leak.split_disjoint", "features:leak.preprocessing_in_pipeline",
        ],
    },
    "floor": {
        "ml.tabular_classification": ["split: no schema.scheme_matches_choice"],
        "stats.hypothesis_test": ["no stat.srm"],
    },
    "tools": {
        "ts.forecast_univariate": ["backtest_design:ts.backtest_spec", "select:ts.select_by_backtest"],
    },
    "report": {
        "ml.tabular_classification": ["model_card: report.citations_resolve"],
        "stats.ab_test": ["memo: report.citations_resolve"],
        "ts.forecast_univariate": ["report: report.citations_resolve"],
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
                    want = {"output": "split_spec", "choice": "cv_choice"}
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


def _compile(tier: str, params: dict, data: bytes | None = None):
    cat = load_catalogue(ROOT)
    cookbook = cat.cookbooks["eda.profile"]
    context = cli_cookbook._context()
    snapshot = cli_cookbook._snapshot(context)
    data = data if data is not None else (COOKBOOKS / "eda" / "goldens" / "data" / "known_customers.csv").read_bytes()
    cc = cli_cookbook
    inputs = (cc.RunInput(name="dataset", kind="dataset.tabular", sha256=cc.sha256_hex(data),
                          alias=f"art://{cc.PROJECT}/{cc.RUN_ID}/_run/dataset"),)
    request = CompileRequest(
        run_id=cc.RUN_ID, project=cc.PROJECT, goal="wave1 test", data_policy="local_only",
        selection=cc.PlannerSelection(tier=tier, cookbooks=(cc.CookbookSelection(id=cookbook.spec.id, params=params),),
                                      rationale="wave1-test"),
        answers={}, inputs=inputs, images={"ds-py": cc.IMAGE}, engines=snapshot, allow_draft=True)
    return compile_plan(request, cat, context)


@pytest.mark.parametrize("tier", ["T1", "T2"])
@pytest.mark.parametrize("params", [{"target": "churned"}, {}], ids=["target", "no_target"])
def test_eda_profile_compiles_to_one_digest(tier: str, params: dict) -> None:
    results = [_compile(tier, params) for _ in range(3)]
    assert all(isinstance(r, Compiled) for r in results), results[0]
    assert len({r.digest for r in results}) == 1
    mine = [s.id for s in results[0].plan.steps if s.id.startswith("eda.profile.")]
    assert mine == ["eda.profile.profile", "eda.profile.describe"]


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
    compiled = _compile("T1", t["params"])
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
    compiled = _compile("T1", t["params"])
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
