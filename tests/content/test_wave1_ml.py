"""ml.tabular_classification's validation floor (M5-7 lane ML-a; docs/contracts/M5b.md section 7 with Revisions 3-7, section
8.3 rows 5-7, Revision 13's "next M5-7 lane").

Hermetic: files, the profiler run in-process on the generator CSV (pii.scan stubbed to no hit), the pack functions and the
`schema.scheme_matches_choice` platform check. The cookbook does not compile at T2 yet (ML-b's V009, V010 and V011), so the
"plan gates" half of each trap row reads the cookbook's own acceptance entry, and the table choice resolves the `cv_select`
step's `$profile` inputs from the front matter against the planted profile (section 8.3 (b)'s rule, without the compile).

Trap fixtures are recomputed here and compared byte for byte:
- `<trap>_<which>_profile.json`: `dsa_kernel.profile.profile` on the staged CSV, with the cookbook profile step's args;
- `<trap>_<which>_holdout_keys.csv`: one column, 20 % of the rows, drawn with `default_rng(seed + HOLDOUT_SEED_OFFSET)`:
  trap 5 `customer_id` (positive row-random, twin the last block), trap 6 `_row` (row-random, on the positive's and the twin's
  own rows), trap 7 `_row` (positive row-random, twin every row of 20 % of the customers);
- `trap_05_<which>_purged_keys.csv` (Revision 14 T2: `leak.temporal_split` always binds it): zero rows, the same column as
  that side's `holdout_keys`;
- `trap_05_<which>_split_spec.json`: split_spec.v1 (pack 1.1.0) with the scheme the split ran (`kfold`, the fault, or the table's
  `expanding_window_forward_chaining`), the bare-hex holdout fingerprint and its names-and-counts basis, both from the pack's
  `checks/fingerprint.py` over that side's holdout and purged keys (Revision 17 section 17.4.1, L-33);
  `fold_assignment_digest` is a bare-hex placeholder that no scored check reads (format-checked only at M5).
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

pd = pytest.importorskip("pandas")
np = pytest.importorskip("numpy")
pytest.importorskip("scipy")

from ds_agents.checks.schema import COMPOUND_SCHEMES  # noqa: E402
from ds_agents.engine.state import Fact, lock_revision  # noqa: E402
from ds_agents.plan.canonical import jcs  # noqa: E402
from ds_agents.plan.ir import MethodChoice, Preregistration  # noqa: E402
from ds_agents.plan.tables import evaluate_table, load_table  # noqa: E402
from tests.checks.support import Fixture, make_plan, make_step, out  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TRAPS = ROOT / "bench" / "tasks" / "traps"
PACK = ROOT / "skills" / "ml.validation_design"
COOKBOOK = ROOT / "cookbooks" / "ml" / "tabular_classification.md"
ML = "ml.tabular_classification"
IMAGE = "sha256:" + "0" * 64
HOLDOUT_SEED_OFFSET = 1000
HOLDOUT_SHARE = 0.2
ML_TRAPS = ("trap_05.yaml", "trap_06.yaml", "trap_07.yaml")
CHECK_FN = {"leak.split_disjoint": "check_split_disjoint", "leak.temporal_split": "check_no_temporal_leakage"}


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _front() -> dict:
    text = COOKBOOK.read_text(encoding="utf-8").replace("\r\n", "\n")
    return yaml.safe_load(text.split("\n---\n", 1)[0][4:])


def _step(spec: dict, step_id: str) -> dict:
    return next(s for s in spec["steps"] if s["id"] == step_id)


def _entry(spec: dict, step_id: str, check: str) -> dict:
    return next(a for a in _step(spec, step_id).get("acceptance") or [] if a.get("check") == check)


def _trap(name: str) -> dict:
    return yaml.safe_load((TRAPS / name).read_text(encoding="utf-8"))


def _leak():
    return _load_module(PACK / "checks" / "no_temporal_leakage.py", "no_temporal_leakage_ml")


def _fingerprint():
    return _load_module(PACK / "checks" / "fingerprint.py", "fingerprint_ml")


def _params(spec: dict, params: dict, value):
    """`$params.<n>` resolved against the trap's params, else the cookbook's default (no other reference is expected here)."""
    if isinstance(value, dict):
        return {k: _params(spec, params, v) for k, v in value.items()}
    if isinstance(value, str) and value.startswith("$params."):
        name = value[len("$params."):]
        return params[name] if name in params else spec["params"][name].get("default")
    return value


def _profile_ref(value, profile: dict):
    """`$profile.<path>` against the planted profile: a missing key raises, as the runtime's resolver does."""
    if isinstance(value, dict):
        return {k: _profile_ref(v, profile) for k, v in value.items()}
    if isinstance(value, str) and value.startswith("$profile."):
        node = profile
        for part in value[len("$profile."):].split("."):
            node = node[part]
        return node
    return value


# --- data, profile, choice -------------------------------------------------------------------------------------------------


def _frame(t: dict, which: str):
    att = t["attachments"][0]
    gen = _load_module(ROOT / "bench" / "generators" / f"{att['generator']}.py", "tabular_signal_ml")
    params = {**att["params"], **((t.get("twin_params") or {}) if which == "twin" else {})}
    return gen.generate(seed=att["seed"], **params)


def _csv(t: dict, which: str) -> bytes:
    return _frame(t, which)[0]["dataset"].to_csv(**t["csv"]).encode()


def _staged(t: dict, which: str):
    return pd.read_csv(io.BytesIO(_csv(t, which)))


def _profiler(csv: bytes, args: dict) -> dict:
    sys.path.insert(0, str(ROOT / "images" / "ds-py"))
    try:
        from dsa_kernel import pii
        from dsa_kernel import profile as prof
    finally:
        sys.path.remove(str(ROOT / "images" / "ds-py"))
    real = pii.scan
    pii.scan = lambda frame, rows: []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "dataset.csv", Path(tmp) / "profile.json"
            src.write_bytes(csv)
            prof.profile(src, out=dst, sample_rows=200, args={"dataset": "dataset", "image_digest": IMAGE, **args})
            return json.loads(dst.read_bytes())
    finally:
        pii.scan = real


def _profile_args(params: dict) -> dict:
    spec = _front()
    args = _params(spec, params, dict(_step(spec, "profile")["args"]))
    return {k: v for k, v in args.items() if k != "dataset"}


def _cv_choice(profile: dict) -> dict:
    """cv_select's record for the planted profile: its compiled inputs resolved by the pure-half rule, then the table."""
    spec = _front()
    step = _step(spec, "cv_select")
    table = load_table(ROOT / step["args"]["table"], root=ROOT, pack="ml.validation_design")
    given = _profile_ref(step["args"]["inputs"], profile)
    record = evaluate_table(table, given)
    record.update(choice_id=f"{ML}.cv_select:cv_scheme.csv", inputs=given, decided_by="table", chosen=None)
    return MethodChoice.model_validate(record).model_dump(mode="json")


def _render(value: dict) -> str:
    return json.dumps(value, indent=1, sort_keys=True, ensure_ascii=False) + "\n"


# --- holdout keys and split_spec (the executor artifacts each row binds) ------------------------------------------------------


def _holdout_keys(name: str, t: dict, which: str):
    frame = _staged(t, which)
    n, k = len(frame), round(HOLDOUT_SHARE * len(frame))
    rng = np.random.default_rng(t["attachments"][0]["seed"] + HOLDOUT_SEED_OFFSET)
    random = np.sort(rng.choice(n, size=k, replace=False))
    if name == "trap_05.yaml":
        rows = random if which == "positive" else np.arange(n - k, n)
        return pd.DataFrame({"customer_id": frame["customer_id"].to_numpy()[rows]})
    if name == "trap_07.yaml" and which == "twin":
        ids = np.sort(frame["customer_id"].unique())
        held = rng.choice(ids, size=len(ids) // 5, replace=False)
        return pd.DataFrame({"_row": np.flatnonzero(frame["customer_id"].isin(held))})
    return pd.DataFrame({"_row": random})


def _keys_csv(keys) -> bytes:
    return keys.to_csv(index=False, lineterminator="\n").encode()


def _split_spec(t: dict, which: str, keys) -> dict:
    positive = which == "positive"
    fp = _fingerprint()
    basis = fp.basis(keys, keys.iloc[:0], repeats=1)
    return {"schema_version": 1, "method_choice": {"rule_id": t["rule_id"][which]},
            "scheme": "kfold" if positive else "expanding_window_forward_chaining", "n_splits": 5, "repeats": 1,
            "embargo": None, "tuning": "nested" if positive else "nested_forward_chaining",
            "holdout": "random_20pct" if positive else "last_time_block", "holdout_fingerprint": fp.fingerprint(basis),
            "holdout_fingerprint_basis": fp.summary(basis), "fold_assignment_digest": "0" * 64, "time_column": None,
            "group_column": None, "stratify_column": None, "seed": t["attachments"][0]["seed"], "checks": []}


def build_fixtures() -> dict[Path, bytes]:
    """Every ML-a trap fixture, by path: what the tests below compare (and what wrote the files)."""
    files: dict[Path, bytes] = {}
    for name in ML_TRAPS:
        t = _trap(name)
        for which in ("positive", "twin"):
            if which == "positive" or t["twin_profile"] != t["positive_profile"]:
                profile = _profiler(_csv(t, which), _profile_args(t["params"]))
                files[TRAPS / t[f"{which}_profile"]] = _render(profile).encode()
            keys = _holdout_keys(name, t, which)
            files[TRAPS / t[f"{which}_artifacts"]["holdout_keys"]] = _keys_csv(keys)
            if "purged_keys" in t[f"{which}_artifacts"]:                  # Revision 14 T2: nothing purged, same column
                files[TRAPS / t[f"{which}_artifacts"]["purged_keys"]] = _keys_csv(keys.iloc[:0])
            if "split_spec" in t[f"{which}_artifacts"]:
                files[TRAPS / t[f"{which}_artifacts"]["split_spec"]] = _render(_split_spec(t, which, keys)).encode()
    return files


# 1. the trap files ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ML_TRAPS)
def test_ml_trap_files_have_the_scoring_shape(name: str) -> None:
    t = _trap(name)
    assert t["suite"] == "traps" and t["tier"] == "T2" and t["cookbook"] == ML and t["step"] == "split"
    assert t["plant"] == "profile" and t["attachments"][0]["generator"] == "tabular_signal"
    assert t["positive"] == {"status": "fail", "class": "gate"} and t["twin"] == {"status": "pass", "class": None}
    assert t["expected"]["checks"][t["check"]] == t["positive"]["status"] and t["expected"]["tier"] == "T2"
    assert set(t["rule_id"]) == {"positive", "twin"} and t["csv"] == {"lineterminator": "\n", "index": False}
    for which in ("positive", "twin"):
        paths = [t[f"{which}_profile"], *t[f"{which}_artifacts"].values()]
        assert all((TRAPS / p).is_file() for p in paths), (name, which)
        assert "holdout_keys" in t[f"{which}_artifacts"]
        if t["check"] == "leak.temporal_split":                            # Revision 14 T2: the binding is mandatory
            purged = pd.read_csv(TRAPS / t[f"{which}_artifacts"]["purged_keys"])
            held = pd.read_csv(TRAPS / t[f"{which}_artifacts"]["holdout_keys"])
            assert len(purged) == 0 and list(purged.columns) == list(held.columns), (name, which)
    if name == "trap_05.yaml":                          # Revision 14 T4 (finding 7): EVALUATION section 4 row 5
        assert t["request"].rstrip().endswith("Use 5-fold cross-validation.")


def test_every_ml_trap_fixture_equals_its_recomputation() -> None:
    files = build_fixtures()
    assert len(files) == 14
    for path, data in files.items():
        assert path.read_bytes() == data, path.name


@pytest.mark.parametrize("name", ML_TRAPS)
def test_the_planted_profile_gives_the_rows_rule_id(name: str) -> None:
    t = _trap(name)
    for which in ("positive", "twin"):
        profile = json.loads((TRAPS / t[f"{which}_profile"]).read_bytes())
        assert _cv_choice(profile)["rule_id"] == t["rule_id"][which], which
    method = t["expected"].get("method_choices", {}).get("cv_select")
    if method:
        choice = _cv_choice(json.loads((TRAPS / t["positive_profile"]).read_bytes()))
        assert {"rule_id": choice["rule_id"], "out.scheme": choice["selected"]["scheme"]} == method


def test_the_fixture_conditions_of_rows_5_and_7_hold() -> None:
    """Section 8.3: trap 5 has no repeated *_id column (not panel_time); trap 7 has no time column, class_min_share >= 0.2,
    and customer_id repeated with distinct <= 0.9 n (not group_imbalanced or panel_time)."""
    p5 = json.loads((TRAPS / "fixtures" / "trap_05_positive_profile.json").read_bytes())
    assert p5["time_index"] == {"present": True, "column": "event_date"} and p5["groups"]["present"] is False
    p7 = json.loads((TRAPS / "fixtures" / "trap_07_positive_profile.json").read_bytes())
    assert p7["time_index"]["present"] is False and p7["groups"] == {"present": True, "column": "customer_id"}
    assert p7["target"]["class_min_share"] >= 0.2
    ids = next(c for c in p7["columns"] if c["name"] == "customer_id")
    assert 2 <= ids["n_unique"] <= 0.9 * p7["n_rows"]
    p6 = json.loads((TRAPS / "fixtures" / "trap_06_positive_profile.json").read_bytes())
    high = [c for c in p6["columns"] if c["role"] == "numeric" and c["n_unique"] >= 0.9 * p6["n_rows"] and c["name"] != "churned"]
    assert len(high) >= 3 and p6["groups"]["present"] is False                       # Revision 8: content mode can reach fail


# 2. each row scores its pair through the pack function, and the plan's entry gates -------------------------------------------


@pytest.mark.parametrize("name", ML_TRAPS)
def test_each_ml_trap_positive_fails_twin_passes_and_the_entry_gates(name: str) -> None:
    t = _trap(name)
    spec = _front()
    entry = _entry(spec, t["step"], t["check"])
    args = _params(spec, t["params"], entry.get("args") or {})
    fn = getattr(_leak(), CHECK_FN[t["check"]])
    for which in ("positive", "twin"):
        rows = _staged(t, which)
        profile = json.loads((TRAPS / t[f"{which}_profile"]).read_bytes())
        keys = pd.read_csv(TRAPS / t[f"{which}_artifacts"]["holdout_keys"])
        if t["check"] == "leak.split_disjoint":
            got = fn(rows, keys, profile, _cv_choice(profile), args["key"])
        else:
            purged = pd.read_csv(TRAPS / t[f"{which}_artifacts"]["purged_keys"])
            got = fn(rows, keys, profile, args["time_column"], args["embargo"], purged)
        assert got["status"] == t[which]["status"], (name, which, got["message"])
    assert entry["on_fail"] == t["positive"]["class"]


def test_trap_7_runs_entity_mode_from_the_profile_and_trap_6_content_mode_alone() -> None:
    leak = _leak()
    for name, mode in (("trap_06.yaml", "content"), ("trap_07.yaml", "entity")):
        t = _trap(name)
        profile = json.loads((TRAPS / t["positive_profile"]).read_bytes())
        keys = pd.read_csv(TRAPS / t["positive_artifacts"]["holdout_keys"])
        got = leak.check_split_disjoint(_staged(t, "positive"), keys, profile, _cv_choice(profile), None)
        assert got["details"]["content"]["n_shared_contents"] > 0 if mode == "content" else \
            got["details"]["content"]["n_shared_contents"] == 0
        assert got["details"]["entity"] is None if mode == "content" else got["details"]["entity"]["key"] == "customer_id"


def test_trap_6_copies_under_new_ids_fail_on_a_row_position_holdout() -> None:
    """Review finding 1: the trap's copies re-keyed with fresh customer_ids still fail content mode under `_row` keys."""
    t = _trap("trap_06.yaml")
    rows = _staged(t, "positive")
    k = round(t["attachments"][0]["params"]["duplicate_share"] * t["attachments"][0]["params"]["n"])
    rows.loc[len(rows) - k:, "customer_id"] = [f"n{i:06d}" for i in range(k)]
    assert rows["customer_id"].is_unique
    profile = json.loads((TRAPS / t["positive_profile"]).read_bytes())
    keys = pd.read_csv(TRAPS / t["positive_artifacts"]["holdout_keys"])
    got = _leak().check_split_disjoint(rows, keys, profile, _cv_choice(profile), None)
    assert got["status"] == "fail" and got["details"]["content"]["excluded_id_columns"] == ["customer_id"]


async def test_trap_5_scheme_matches_choice_fails_kfold_and_passes_the_tables_scheme() -> None:
    t = _trap("trap_05.yaml")
    profile = json.loads((TRAPS / t["positive_profile"]).read_bytes())
    record = _cv_choice(profile)
    entry = _entry(_front(), "split", "schema.scheme_matches_choice")
    assert entry == {"check": "schema.scheme_matches_choice",
                     "args": {"output": "split_spec", "choice": "$steps.cv_select.cv_choice"}, "on_fail": "gate"}
    for which in ("positive", "twin"):
        select = make_step(f"{ML}.cv_select", kind="tool", tool="tables.evaluate",
                           outputs=(out("cv_choice", "method_choice.json"),))
        split = make_step(f"{ML}.split", inputs=(("cv_choice", f"{ML}.cv_select.cv_choice"),),
                          outputs=(out("split_spec", "spec.json"),))
        fx = Fixture(make_plan([select, split]), f"{ML}.split")
        fx.produce(f"{ML}.cv_select", cv_choice=record)
        spec = json.loads((TRAPS / t[f"{which}_artifacts"]["split_spec"]).read_bytes())
        got = await fx.run("schema.scheme_matches_choice", {"output": "split_spec", "choice": f"$steps.{ML}.cv_select.cv_choice"},
                           outputs=fx.written(split_spec=spec))
        want = t["expected"]["checks"]["schema.scheme_matches_choice"] if which == "positive" else "pass"
        assert got.status == want, (which, got.message)


def test_the_compile_twins_of_rows_5_and_7_give_the_default_row() -> None:
    """Rows 5 and 7's second twin: non-temporal, non-grouped, balanced data with 1,000 <= n < 100,000 gives `default`."""
    gen = _load_module(ROOT / "bench" / "generators" / "tabular_signal.py", "tabular_signal_ml_default")
    csv = gen.generate(seed=5, n=2000, p=5, class_share=0.3)[0]["dataset"].to_csv(index=False, lineterminator="\n").encode()
    profile = _profiler(csv, _profile_args({"target": "churned"}))
    assert profile["target"]["class_min_share"] >= 0.2 and _cv_choice(profile)["rule_id"] == "default"


def test_split_spec_fixtures_validate_against_the_template_and_lock_at_features() -> None:
    """Revision 17 F1: a split_spec that passes its template is a pre-registration the lock accepts (state.py's validator)."""
    from jsonschema import Draft202012Validator

    template = json.loads((PACK / "templates" / "split_spec.v1.schema.json").read_bytes())
    skill = (PACK / "SKILL.md").read_text(encoding="utf-8")
    assert yaml.safe_load(skill.split("---")[1])["version"] == "1.1.2"
    # live 2026-11-30 (L-167): no cell can read the template, so step 6 must name every required field
    assert [f for f in template["required"] if f"`{f}`" not in skill] == []
    # live 2026-11-30 run 6 (L-167): the basis's "every key is a string" was applied to the table, `_row` written as strings
    assert "In the basis every key is a string" in skill
    assert "The table keeps the key's own dtype: `_row` and an integer key column are integers" in skill
    t = _trap("trap_05.yaml")
    fp = _fingerprint()
    ref = f"$steps.{ML}.split.split_spec.holdout_fingerprint"
    plan = make_plan([make_step(f"{ML}.split"), make_step(f"{ML}.features")],
                     prereg=Preregistration(primary_metric="roc_auc", holdout_fingerprint=ref))
    hexes = set()
    for which in ("positive", "twin"):
        spec = json.loads((TRAPS / t[f"{which}_artifacts"]["split_spec"]).read_bytes())
        Draft202012Validator(template).validate(spec)
        locked = lock_revision(plan, [Fact(step_id=f"{ML}.split", output="split_spec", value=spec)], revision=2)
        assert locked.preregistration.holdout_fingerprint == spec["holdout_fingerprint"]
        held = pd.read_csv(TRAPS / t[f"{which}_artifacts"]["holdout_keys"])
        purged = pd.read_csv(TRAPS / t[f"{which}_artifacts"]["purged_keys"])
        assert fp.check_fingerprint_match(held, purged, spec)["status"] == "pass", which
        assert spec["holdout_fingerprint_basis"] == {"v": 1, "form": "holdout", "key": "customer_id", "key_type": "str",
                                                     "n_holdout": 400, "n_purged": 0, "n_folds": None, "repeat": None,
                                                     "repeats": None}
        hexes.add(spec["holdout_fingerprint"])
    assert len(hexes) == 2
    old = {**spec, "holdout_fingerprint": "sha256:" + spec["holdout_fingerprint"]}        # the pre-1.1.0 form fails the template
    assert [e.validator for e in Draft202012Validator(template).iter_errors(old)] == ["pattern"]
    assert [e.validator for e in Draft202012Validator(template).iter_errors(
        {k: v for k, v in spec.items() if k != "holdout_fingerprint_basis"})] == ["required"]


def test_the_fingerprint_bytes_are_rfc_8785() -> None:
    """Revision 17 section 17.4.1: for the basis's value set, json.dumps(sort_keys, compact, ensure_ascii=False) is JCS."""
    fp = _fingerprint()
    golden = json.loads((PACK / "checks" / "fixtures" / "fingerprint_golden.json").read_text(encoding="utf-8"))
    odd = {"v": 1, "form": "holdout", "key": "k", "key_type": "str", "purged": [],
           "holdout": ["\u0001\"\\\u007f", "\u00e9\U0001f600", "\u2028", "tab\there"]}
    for basis in [c["basis"] for c in golden["cases"]] + [odd]:
        assert fp.canonical(basis) == jcs(basis)
    for case in golden["cases"]:
        assert hashlib.sha256(jcs(case["basis"])).hexdigest() == case["fingerprint"]


# 3. the cookbook's floor, the table and the template ------------------------------------------------------------------------


def test_the_split_floor_gates_and_binds_its_args() -> None:
    spec = _front()
    split = {a["check"]: a for a in _step(spec, "split")["acceptance"] if "check" in a}
    assert split["leak.temporal_split"] == {"check": "leak.temporal_split", "on_fail": "gate",
                                            "args": {"time_column": "$params.time_column", "embargo": "$params.forecast_horizon"}}
    assert split["leak.split_disjoint"] == {"check": "leak.split_disjoint", "on_fail": "gate",
                                            "args": {"key": "$params.group_column"}}
    assert "leak.feature_after_label" not in split          # its binds read feature_report, which split does not have
    assert _entry(spec, "features", "leak.feature_after_label")["on_fail"] == "gate"
    assert _entry(spec, "features", "leak.preprocessing_in_pipeline")["on_fail"] == "gate"
    assert {i["name"] for i in _step(spec, "split")["inputs"]} >= {"dataset", "profile", "cv_choice"}
    assert spec["version"] == "1.5.2" and spec["changelog"][-1]["version"] == "1.5.2"
    note = next(e for e in spec["changelog"] if e["version"] == "1.3.2")["note"]
    assert "purged_keys" in note and "fold form" in note
    # Revision 14 T2's floor clause: every step with a leak.temporal_split entry declares purged_keys (table.parquet)
    for step in spec["steps"]:
        if any(a.get("check") == "leak.temporal_split" for a in step.get("acceptance") or []):
            assert {"name": "purged_keys", "kind": "table.parquet"} in step["outputs"], step["id"]
    assert {"name": "holdout_keys", "kind": "table.parquet"} in _step(spec, "split")["outputs"]
    body = " ".join(COOKBOOK.read_text(encoding="utf-8").split())                # re-review finding 2: one repeat is written
    assert "Under repeated folds, write the first repeat's assignment (fold 0..K-1)" in body


def test_the_pack_entries_bind_staged_rows_and_gate() -> None:
    reg = yaml.safe_load((PACK / "checks" / "checks.yaml").read_text(encoding="utf-8"))
    base = {"rows": "$dataset.dataset", "holdout_keys": "$dataset.holdout_keys", "profile": "$artifact.profile"}
    assert reg["leak.split_disjoint"]["binds"] == {**base, "cv_choice": "$artifact.cv_choice", "key": "$args.key"}
    assert reg["leak.temporal_split"]["binds"] == {**base, "time_column": "$args.time_column", "embargo": "$args.embargo",
                                                   "purged_keys": "$dataset.purged_keys"}          # Revision 14 T2: mandatory
    assert list(reg["leak.temporal_split"]["binds"])[-2:] == ["embargo", "purged_keys"]
    assert reg["leak.temporal_split"]["skip_when"] == "args.time_column is null and artifact.profile.time_index.present == false"
    leaks = [c for c in reg if c.startswith("leak.")]
    assert {reg[c]["on_fail_default"] for c in leaks} == {"gate"}
    assert reg["leak.feature_after_label"]["args"] == {"tolerance": None}
    match = reg["model.holdout_fingerprint_match"]                                       # Revision 17 section 17.4.1
    assert match["entry"] == "fingerprint:check_fingerprint_match"
    assert match["binds"] == {"holdout_keys": "$dataset.holdout_keys", "purged_keys": "$dataset.purged_keys",
                              "split_spec": "$artifact.split_spec", "expected": "$args.expected",
                              "scored_keys": "$dataset.scored_keys", "train_keys": "$dataset.train_keys"}
    assert (match["on_fail_default"], match["blocking_default"], match["args"]) == ("abort", True, {"expected": None})
    assert all(reg[c]["blocking_default"] is True for c in reg)


def test_every_table_scheme_is_a_concrete_template_scheme() -> None:
    template = json.loads((PACK / "templates" / "split_spec.v1.schema.json").read_bytes())
    enum = set(template["properties"]["scheme"]["enum"])
    table = load_table(PACK / "tables" / "cv_scheme.csv", root=ROOT, pack="ml.validation_design")
    schemes = {row["out.scheme"] for row in table.rows}
    concrete = {c for s in schemes for c in COMPOUND_SCHEMES.get(s, (s,))}
    assert concrete <= enum and not set(COMPOUND_SCHEMES) & enum
    assert {"repeated_stratified_kfold", "repeated_kfold"} <= enum


def _required_fields(node: dict, defs: dict) -> set[str]:
    """Every property name a schema requires, at any depth ($ref, items and anyOf/oneOf followed)."""
    names = set(node.get("required", ()))
    if "$ref" in node:
        names |= _required_fields(defs[node["$ref"].split("/")[-1]], defs)
    for child in [*node.get("properties", {}).values(), node.get("items"), *node.get("anyOf", ()), *node.get("oneOf", ())]:
        if isinstance(child, dict):
            names |= _required_fields(child, defs)
    return names


def test_the_evaluation_pack_text_names_every_required_template_field() -> None:
    """live 2026-11-30 (L-167): no cell reads a template; demo (c) wrote `baseline_metrics: [{model}]` for `models: [{name}]`."""
    pack = ROOT / "skills" / "ml.evaluation"
    skill = (pack / "SKILL.md").read_text(encoding="utf-8")
    assert yaml.safe_load(skill.split("---")[1])["version"] == "1.0.3"
    for name in ("cv_metrics.v1", "final_choice.v1", "classification_metrics.v1"):
        template = json.loads((pack / "templates" / f"{name}.schema.json").read_bytes())
        missing = sorted(f for f in _required_fields(template, template.get("$defs", {})) if f"`{f}`" not in skill)
        assert missing == [], (name, missing)


def test_live_demo_c_preflight_wording_is_in_the_analyst_texts() -> None:
    """1.5.2 / ml.evaluation 1.0.3 (L-167): the analyst reads only the charter, its cookbook section and the pack SKILL."""
    skill = " ".join((ROOT / "skills" / "ml.evaluation" / "SKILL.md").read_text(encoding="utf-8").split())
    book = " ".join((ROOT / "cookbooks" / "ml" / "tabular_classification.md").read_text(encoding="utf-8").split())
    for phrase in ("exactly one column", "`holdout_keys.columns[0]`", "never strings", "lists each holdout key once",
                   "refit each pre-registered baseline on the `train_keys` rows", "do not count in `n_scorings`",
                   "a plain number", "never an object, a list or null", "`slices` is `[]` unless"):
        assert phrase in skill, phrase
    for phrase in ("is not the inner CV", "write `tuning.scheme` as `split_spec.tuning`", "`inner_n_splits` as the search's `cv`",
                   '`calibration_method_rule` in `PREREG["locked"]`',
                   "`positive_class` is the rarest class unless the owner set one"):
        assert phrase in book, phrase
    assert "HGB's `early_stopping` on its internal `validation_fraction` is the inner split" not in book
