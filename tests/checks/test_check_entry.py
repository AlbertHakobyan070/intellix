"""M5-2: `CheckEntry`, the frozen format of a `checks.yaml` entry, and what the loader refuses (docs/contracts/M5a.md 6.2;
Revision 16's M5-2 rulings 2, 6 and 22, and N2).

The loader keeps M3a's id, mapping and two-default checks and validates `CheckEntry` only on an entry that passed them (N2); a
`CheckEntry` error is L014 at the failing key, or at the entry's key when a field is missing (ruling 22); the entry's module is a
file `checks/<module>.py` of the pack; a `skip_when` that holds `$` is L006 before it is parsed (ruling 6), and then its parse,
its roots `artifact` and `args`, and the floor rule (a floor id reads `args` and `artifact.profile.*` only) are L006 too. The
pack under edit is M3a's basic fixture pack (tests/plan/test_loader.py's helpers). The generated schema is byte-compared."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.skills import BIND, CheckEntry, is_floor
from tests.plan.test_loader import CHECKS, edit, expect_pack, make_root, the_pack

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = ROOT / "contracts" / "schemas" / "check_entry.v1.json"
REVISION_3 = "args.time_column is null and artifact.profile.time_index.present == false"


def test_the_check_entry_schema_file_is_the_generated_one():
    expected = (json.dumps(CheckEntry.model_json_schema(), indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")
    if os.environ.get("DSA_WRITE_SCHEMAS") == "1":
        SCHEMA.write_bytes(expected)
    assert SCHEMA.is_file(), f"{SCHEMA} is missing; run with DSA_WRITE_SCHEMAS=1"
    # git on Windows may check text files out with CRLF (core.autocrlf); the committed file has LF line ends
    assert SCHEMA.read_bytes().replace(b"\r\n", b"\n") == expected


def test_the_entry_has_the_frozen_fields_and_defaults():
    entry = CheckEntry(entry="leakage:temporal_split", citation="Bergmeir & Benitez 2012")
    assert entry.model_dump() == {"entry": "leakage:temporal_split", "binds": {}, "optional_binds": (), "args": {},
                                  "on_fail_default": "retry",
                                  "blocking_default": True, "kind": "check", "skip_when": None,
                                  "citation": "Bergmeir & Benitez 2012"}
    assert set(CheckEntry.model_json_schema()["required"]) == {"entry", "citation"}


@pytest.mark.parametrize("binding,ok", [
    ("$artifact.split_spec", True), ("$artifact.split_spec.train_times", True), ("$artifact.profile.arms.counts", True),
    ("$artifact.result.Key_2.0", True), ("$dataset.dataset", True), ("$args.embargo", True), ("$run.seed", True),
    ("$params.n_points", False), ("$args.n.x", False), ("$dataset.a.b", False), ("$run.id", False), ("$steps.a.b", False),
    ("artifact.result", False), ("$artifact.Result", False), ("$artifact.result..x", False), ("$artifact.result.x-y", False),
])
def test_bind_admits_exactly_6_2s_forms(binding, ok):
    import re

    assert (re.fullmatch(BIND, binding) is not None) is ok


def test_the_floor_ids_are_stat_srm_and_every_leak_id():
    assert is_floor("stat.srm") and is_floor("leak.temporal_split") and is_floor("leak.anything")
    assert not is_floor("stat.srm_x") and not is_floor("stat.effect_ci_present") and not is_floor("report.numbers_traced")


# --- the shipped tree (ruling 2's acceptance) ----------------------------------------------------------------------------------


def test_the_real_tree_loads_every_pack_entry_and_holds_no_l014_or_l006_from_a_checks_yaml():
    catalogue = load_catalogue(ROOT)
    assert [i for i in catalogue.issues if i.code in ("L014", "L006") and i.path.endswith("checks/checks.yaml")] == []
    packed = {k: v for k, v in catalogue.checks.items() if v.pack != "platform"}
    assert packed and all(isinstance(v.entry, CheckEntry) for v in packed.values())
    assert all(v.entry is None for v in catalogue.checks.values() if v.pack == "platform")
    assert catalogue.checks["leak.temporal_split"].entry.skip_when == REVISION_3
    assert catalogue.checks["leak.feature_after_label"].entry.skip_when == "args.label_time_column is null"
    seed = catalogue.checks["stat.two_sample_mann_whitney_cliffs"].entry
    assert (seed.kind, seed.binds["seed"], seed.args["n_boot"]) == ("estimator", "$run.seed", 2000)


# --- the module rule and skip_when (6.2, ruling 6) on the basic fixture pack ----------------------------------------------------


def with_entry(check_id: str, *lines: str) -> str:
    """The basic pack's checks.yaml with one more entry: `check_id`, then `lines` (each indented by two)."""
    return CHECKS + f"{check_id}:\n" + "".join(f"  {line}\n" for line in lines)


def floor(skip_when: str, check_id: str = "leak.temporal_split") -> str:
    return with_entry(check_id, "entry: demo:check_one", f"skip_when: {json.dumps(skip_when)}", 'citation: "a fixture citation"')


def test_an_entry_whose_module_is_not_a_file_of_the_pack_is_l014_at_its_entry_line(tmp_path):
    text = edit("entry: demo:check_two", "entry: nowhere:check_two", CHECKS)
    expect_pack(tmp_path, {"checks/checks.yaml": text},
                [("L014", "checks/checks.yaml", "entry: nowhere", "names no file checks/nowhere.py of the pack")])


def test_optional_binds_load_and_one_naming_no_artifact_or_dataset_bind_is_l014(tmp_path):    # Revision 18 F8, generalised
    lines = ("entry: demo:check_one", 'binds: {a: "$dataset.a", b: "$args.b"}', "optional_binds: [a]", 'citation: "c"')
    (check,) = [c for c in the_pack(make_root(tmp_path / "ok", {"checks/checks.yaml": with_entry("demo.opt", *lines)})).checks
                if c.id == "demo.opt"]
    assert check.entry.optional_binds == ("a",)
    for bad in ("optional_binds: [b]", "optional_binds: [z]"):
        text = with_entry("demo.opt", *lines[:2], bad, lines[3])
        expect_pack(tmp_path / bad[-2], {"checks/checks.yaml": text},
                    [("L014", "checks/checks.yaml", "demo.opt:", "optional_binds")])


def test_a_module_must_sit_directly_under_checks(tmp_path):
    text = edit("entry: demo:check_two", "entry: sub:check_two", CHECKS)
    changes = {"checks/checks.yaml": text, "checks/x/sub.py": "def check_two(**args):\n    raise NotImplementedError\n"}
    expect_pack(tmp_path, changes, [("L014", "checks/checks.yaml", "entry: sub", "checks/sub.py")])


@pytest.mark.parametrize("skip_when", [
    "$artifact.split_spec.time_column is null",          # ml.validation_design checks.yaml:10 before the pre-step
    "$args.label_time_column is null",                   # :29 before it: parse drops a leading `$`, so it is refused first
    "args.note == 'costs $5'",                           # a `$` inside a string literal is refused too
])
def test_a_skip_when_that_holds_a_dollar_is_l006_at_its_line(tmp_path, skip_when):
    text = floor(skip_when)
    expect_pack(tmp_path, {"checks/checks.yaml": text}, [("L006", "checks/checks.yaml", "skip_when:", "without `$`")])


def test_revision_3s_text_loads_for_a_floor_id(tmp_path):
    (check,) = [c for c in the_pack(make_root(tmp_path, {"checks/checks.yaml": floor(REVISION_3)})).checks
                if c.id == "leak.temporal_split"]
    assert check.entry.skip_when == REVISION_3 and check.entry.entry == "demo:check_one"


@pytest.mark.parametrize("skip_when,fragment", [
    ("artifact.split_spec.time_column is null", "artifact.split_spec.time_column"),     # an agent can write split_spec
    ("args.time_column is null or artifact.result.n < 10", "artifact.result.n"),
    ("artifact.profile is null", "artifact.profile"),                                    # under artifact.profile. only
])
def test_a_floor_skip_when_reading_an_artifact_other_than_the_profile_is_l006(tmp_path, skip_when, fragment):
    for check_id in ("leak.temporal_split", "stat.srm"):
        expect_pack(tmp_path / check_id, {"checks/checks.yaml": floor(skip_when, check_id)},
                    [("L006", "checks/checks.yaml", "skip_when:", fragment)])


def test_a_floor_skip_when_over_the_profile_and_args_is_accepted_and_any_id_may_read_any_artifact(tmp_path):
    accepted = floor("artifact.profile.time_index.column is null and args.x > 2", "stat.srm")
    checks = {c.id: c for c in the_pack(make_root(tmp_path / "a", {"checks/checks.yaml": accepted})).checks}
    assert checks["stat.srm"].entry.skip_when.startswith("artifact.profile.")
    other = floor("artifact.split_spec.time_column is null", "demo.check_four")
    checks = {c.id: c for c in the_pack(make_root(tmp_path / "b", {"checks/checks.yaml": other})).checks}
    assert checks["demo.check_four"].entry.skip_when == "artifact.split_spec.time_column is null"


@pytest.mark.parametrize("skip_when,fragment", [
    ("args.x is", "not a condition"),
    ("params.time_column is null", "params.time_column"),                               # roots artifact and args only
    ("profile.time_index.present == false", "profile.time_index.present"),
])
def test_a_skip_when_that_does_not_parse_or_reads_another_root_is_l006(tmp_path, skip_when, fragment):
    expect_pack(tmp_path, {"checks/checks.yaml": floor(skip_when, "demo.check_four")},
                [("L006", "checks/checks.yaml", "skip_when:", fragment)])


def test_an_entry_that_fails_m3as_checks_gets_no_check_entry_issue(tmp_path):
    """N2: `CheckEntry` is validated on top of M3a's checks, never instead of them (the entry below lacks `citation` and holds
    an unknown key, yet only M3a's issue is reported)."""
    text = CHECKS + "demo.check_four:\n  on_fail_default: never\n  anything: 1\n"
    expect_pack(tmp_path, {"checks/checks.yaml": text},
                [("L014", "checks/checks.yaml", "on_fail_default: never", "on_fail_default")])
