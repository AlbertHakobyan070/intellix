"""`dsa plan compile` (docs/contracts/M3a.md section 8; M3-2 step C).

Every test is hermetic: the content root is the fixture root tests/fixtures/cookbooks/compile (or a copy of it under
tmp_path), the ledger kinds come from the packaged kinds.d files (no database, so no seam is needed), and nothing touches
the network or an LLM.
Requests are written as JSON, which the YAML subset reads, except request_t2.yaml, the shipped block-style request that must
reproduce the golden's `ab_analyze_t2` digest."""
from __future__ import annotations

import copy
import json
import shutil
import types
from pathlib import Path

import pytest

from ds_agents import cli, cli_plan
from ds_agents.engines.schema import EnginesSnapshot
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.plan.compiler import CompileRequest, compile_plan
from ds_agents.plan.ir import GatePolicy, RunInput
from ds_agents.plan.policy import PolicyContext, load_policy_defaults, load_tier_caps
from ds_agents.plan.selection import PlannerSelection

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "cookbooks" / "compile"
GOLDEN = json.loads((ROOT / "contracts" / "golden" / "compile.v1.json").read_text(encoding="utf-8"))
RUN = "run_" + "0" * 26
IMAGE = "sha256:" + "a" * 64
SHA = "b" * 64
AB = "stats.ab_test"
DB = "db.select_engine"
TS = "ts.forecast_univariate"


def case(name: str) -> dict:
    return next(c for c in GOLDEN["cases"] if c["name"] == name)


def request_dict(selection: dict | None = None, **fields) -> dict:
    base = {"run_id": RUN, "project": "demo-project", "goal": "find out", "data_policy": "cloud_ok",
            "images": {"ds-py": IMAGE}, "engines_snapshot": "engines_snapshot.json", "provider_locality": {"lm": "local"},
            "inputs": [{"name": "events", "kind": "dataset.tabular", "sha256": SHA}]}
    if selection is not None:
        base["selection"] = selection
    base.update(fields)
    return base


def ab_selection(**params) -> dict:
    return {"schema_v": 1, "tier": "T2", "cookbooks": [{"id": AB, "params": {
        "mode": "analyze", "metric": "converted", "control_arm": "control"} | params}]}


def db_selection(tier: str = "T1") -> dict:
    return {"schema_v": 1, "tier": tier, "cookbooks": [{"id": DB, "params": {"rows": 500000}}]}


@pytest.fixture
def work(tmp_path):
    """tmp_path with the engines snapshot beside the requests that are written into it."""
    shutil.copyfile(FIXTURES / "engines_snapshot.json", tmp_path / "engines_snapshot.json")
    return tmp_path


def write_request(work: Path, data: dict, name: str = "request.yaml") -> Path:
    path = work / name
    path.write_bytes(json.dumps(data).encode("utf-8"))
    return path


def run(capsys, request: Path | str, *extra: str, root: Path | None = FIXTURES) -> tuple[int, str, str]:
    argv = ["plan", "compile", str(request), *extra]
    if root is not None:
        argv += ["--root", str(root)]
    code = cli.main(argv)
    out = capsys.readouterr()
    return code, out.out, out.err


def in_process(data: dict, selection: dict | None = None) -> object:
    """`compile_plan` over the same request, built without the CLI."""
    given = selection or data["selection"]
    fields = load_policy_defaults()
    wall = fields.pop("wall_caps")
    from ds_agents.budget.kinds import load_ledger_kinds
    context = PolicyContext(
        **fields, gate_policy=GatePolicy(auto_approve_max_usd=0), caps=load_tier_caps(load_ledger_kinds(), wall),
        provider_locality=data["provider_locality"], no_retention=data.get("no_retention", False))
    request = CompileRequest(
        run_id=data["run_id"], project=data["project"], goal=data["goal"], data_policy=data["data_policy"], images=data["images"],
        engines=EnginesSnapshot.model_validate_json((FIXTURES / "engines_snapshot.json").read_bytes()),
        selection=PlannerSelection.model_validate(given),
        inputs=tuple(RunInput(name=i["name"], kind=i["kind"], sha256=i["sha256"], alias=f"art://{data['project']}/{data['run_id']}/_run/{i['name']}")
                     for i in data["inputs"]))
    return compile_plan(request, load_catalogue(FIXTURES), context)


# --- exit 0 ------------------------------------------------------------------------------------------------------------------


def test_request_t2_reproduces_the_golden_digest(capsys):
    code, out, err = run(capsys, FIXTURES / "request_t2.yaml")
    assert (code, err) == (0, "")
    printed = json.loads(out)
    assert printed["status"] == "compiled" and printed["digest"] == case("ab_analyze_t2")["expect"]["digest"]
    assert [s["id"] for s in printed["plan"]["steps"]] == case("ab_analyze_t2")["expect"]["steps"]


def test_three_runs_print_one_digest(capsys):
    digests = {json.loads(run(capsys, FIXTURES / "request_t2.yaml")[1])["digest"] for _ in range(3)}
    assert len(digests) == 1


def test_the_output_is_indented_sorted_json_and_equals_compile_plan(work, capsys):
    data = request_dict(ab_selection())
    code, out, err = run(capsys, write_request(work, data))
    expected = in_process(data)
    assert (code, err) == (0, "")
    assert json.loads(out) == json.loads(expected.model_dump_json())
    assert out == json.dumps(json.loads(out), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def test_the_selection_file_replaces_the_requests_selection(work, capsys):
    data = request_dict(ab_selection(), inputs=[])
    chosen = db_selection("T2")
    selection = work / "selection.json"
    selection.write_bytes(json.dumps(chosen).encode("utf-8"))
    code, out, _ = run(capsys, write_request(work, data), "--selection", str(selection))
    assert code == 0
    assert json.loads(out) == json.loads(in_process(data, chosen).model_dump_json())
    assert [s["id"] for s in json.loads(out)["plan"]["steps"]][0].startswith(DB)


def test_a_t1_classification_goes_through_t1_selection(work, capsys):
    candidates = [{"id": TS, "score": 0.9}, {"id": DB, "score": 0.5}]
    classification = {"tier": "T1", "confidence": 0.9, "cookbook_candidates": candidates,
                      "params": {DB: {"rows": 500000}}}
    data = request_dict(None, inputs=[], classification=classification)
    code, out, err = run(capsys, write_request(work, data))
    assert (code, err) == (0, "")
    assert json.loads(out)["digest"] == case("db_t1")["expect"]["digest"]      # the first stable T1 candidate is db.select_engine


def test_the_default_root_is_the_parent_of_the_cookbooks_directory(work, capsys, monkeypatch):
    monkeypatch.setattr(cli_plan, "paths", lambda: types.SimpleNamespace(cookbooks=FIXTURES / "cookbooks"))
    code, out, _ = run(capsys, FIXTURES / "request_t2.yaml", root=None)
    assert code == 0 and json.loads(out)["digest"] == case("ab_analyze_t2")["expect"]["digest"]


def test_catalogue_issues_go_to_stderr_one_per_line_and_the_compile_goes_on(work, capsys):
    tree = work / "tree"
    shutil.copytree(FIXTURES, tree)
    (tree / "cookbooks" / "db" / "broken.md").write_bytes(b"no front matter here\n")
    code, out, err = run(capsys, work / "tree" / "request_t2.yaml", root=tree)
    assert code == 0 and json.loads(out)["status"] == "compiled"
    lines = err.splitlines()
    assert lines and all(line.startswith("cookbooks/db/broken.md:1: L005 ") for line in lines)


# --- exit 1 ------------------------------------------------------------------------------------------------------------------


def test_needs_answers_exits_1_with_the_questions(work, capsys):
    selection = {"schema_v": 1, "tier": "T2", "cookbooks": [{"id": AB, "params": {"mode": "analyze", "metric": "converted"}}]}
    data = request_dict(selection)
    code, out, err = run(capsys, write_request(work, data))
    printed = json.loads(out)
    assert (code, err, printed["status"]) == (1, "", "needs_answers")
    assert [[q["cookbook"], q["param"]] for q in printed["questions"]] == [[AB, "control_arm"]]
    assert printed == json.loads(in_process(data).model_dump_json())


def test_invalid_exits_1_with_the_violations(work, capsys):
    data = request_dict({"schema_v": 1, "tier": "T1", "cookbooks": [{"id": TS, "params": {}}]}, inputs=[])
    code, out, _ = run(capsys, write_request(work, data))
    printed = json.loads(out)
    assert (code, printed["status"]) == (1, "invalid")
    assert [v["code"] for v in printed["violations"]] == ["C002"] and "plan" not in printed and "digest" not in printed


def test_no_t1_candidate_exits_1_and_prints_only_the_status(work, capsys):
    candidates = [{"id": TS, "score": 0.9}, {"id": "zz.unknown", "score": 0.1}]
    classification = {"tier": "T1", "confidence": 0.9, "cookbook_candidates": candidates}
    code, out, err = run(capsys, write_request(work, request_dict(None, inputs=[], classification=classification)))
    assert (code, err) == (1, "")
    assert out == json.dumps({"status": "no_t1_candidate"}, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


# --- exit 2 ------------------------------------------------------------------------------------------------------------------


def one_line_error(code: int, out: str, err: str, fragment: str) -> None:
    assert code == 2 and out == ""
    assert "Traceback" not in err and fragment in err and len(err.strip().splitlines()) == 1


T2_CLASSIFICATION = {"tier": "T2", "confidence": 0.9, "cookbook_candidates": [{"id": DB, "score": 1}]}


@pytest.mark.parametrize("classification", [None, T2_CLASSIFICATION])
def test_without_a_selection_only_a_t1_classification_is_enough(work, capsys, classification):
    extra = {} if classification is None else {"classification": classification}
    code, out, err = run(capsys, write_request(work, request_dict(None, inputs=[], **extra)))
    one_line_error(code, out, err, "a selection is required: T2/T3 never call the planner here")


def test_a_missing_request_file_is_exit_2(work, capsys):
    code, out, err = run(capsys, work / "nope.yaml")
    one_line_error(code, out, err, "nope.yaml")


def test_no_request_argument_is_a_usage_error(capsys):
    assert cli.main(["plan", "compile"]) == 2
    assert "REQUEST" in capsys.readouterr().err


@pytest.mark.parametrize("text,fragment", [
    (b"a: [unclosed\n", "L002"),                                        # not YAML
    (b"- a\n- b\n", "L004"),                                            # not a mapping
    (b"run_id: x\n", "L004"),                                           # fails CompileRequestFile
])
def test_an_unreadable_or_invalid_request_is_exit_2(work, capsys, text, fragment):
    path = work / "bad.yaml"
    path.write_bytes(text)
    code, out, err = run(capsys, path)
    assert code == 2 and out == "" and "Traceback" not in err and fragment in err and "bad.yaml" in err


@pytest.mark.parametrize("edit", [
    lambda d: d.update(unknown_field=1),
    lambda d: d.update(data_policy="whatever"),
    lambda d: d["inputs"].append(d["inputs"][0]),                       # a duplicate input name
    lambda d: d["inputs"][0].update(kind="not.a.kind"),
])
def test_a_request_the_model_refuses_is_exit_2(work, capsys, edit):
    data = request_dict(ab_selection())
    edit(data)
    code, out, err = run(capsys, write_request(work, data))
    assert code == 2 and out == "" and "Traceback" not in err and err.strip()


def test_a_bad_selection_file_is_exit_2(work, capsys):
    request = write_request(work, request_dict(ab_selection()))
    selection = work / "selection.json"
    selection.write_bytes(b'{"tier": "T2", "cookbooks": []}')
    code, out, err = run(capsys, request, "--selection", str(selection))
    assert code == 2 and out == "" and "selection.json" in err and "Traceback" not in err
    code, out, err = run(capsys, request, "--selection", str(work / "absent.json"))
    assert code == 2 and out == "" and "absent.json" in err


def test_a_missing_or_invalid_engines_snapshot_is_exit_2(work, capsys):
    request = write_request(work, request_dict(ab_selection(), engines_snapshot="absent.json"))
    code, out, err = run(capsys, request)
    assert code == 2 and out == "" and "absent.json" in err and "Traceback" not in err
    (work / "engines_snapshot.json").write_bytes(b'{"profile": 1}')
    request = write_request(work, request_dict(ab_selection()), "again.yaml")
    code, out, err = run(capsys, request)
    assert code == 2 and out == "" and "engines_snapshot.json" in err and "Traceback" not in err


def test_the_snapshot_path_is_relative_to_the_request_file(work, capsys):
    (work / "sub").mkdir()
    shutil.copyfile(FIXTURES / "engines_snapshot.json", work / "sub" / "snap.json")
    data = request_dict(ab_selection(), engines_snapshot="sub/snap.json")
    code, out, _ = run(capsys, write_request(work, data))
    assert code == 0 and json.loads(out) == json.loads(in_process(data).model_dump_json())


def test_a_root_that_load_catalogue_refuses_is_exit_2_with_its_issues_on_stderr(work, capsys):
    empty = work / "empty"
    empty.mkdir()
    code, out, err = run(capsys, FIXTURES / "request_t2.yaml", root=empty)
    assert code == 2 and out == ""
    assert "Traceback" not in err and err.startswith("cookbooks: L005 ") and len(err.splitlines()) == 1


def test_request_t2_is_the_golden_case_field_for_field():
    """request_t2.yaml carries the golden's standing block and ab_analyze_t2 request: editing one alone fails here."""
    from ds_agents.plan.content import normalise_text, parse_yaml
    path = FIXTURES / "request_t2.yaml"
    text = normalise_text(path.read_bytes(), path="request_t2.yaml", require_nfc=False)
    data, _ = parse_yaml(text, path="request_t2.yaml", first_line=1)
    standing = GOLDEN["standing"]
    given = copy.deepcopy(case("ab_analyze_t2")["request"])
    for key in ("run_id", "project", "goal", "data_policy", "images", "gate_policy", "provider_locality"):
        assert data[key] == standing[key], key
    assert data["selection"] == given["selection"] and data["inputs"] == given["inputs"]
    assert (path.parent / data["engines_snapshot"]).read_bytes() == (ROOT / standing["engines_snapshot"]).read_bytes()


# --- mutation pass: what the first suite let through (M3-2) -----------------------------------------------------------------


def test_a_non_ascii_goal_is_printed_unescaped(work, capsys):
    code, out, err = run(capsys, write_request(work, request_dict(ab_selection(), goal="naïve – ünï")))
    assert (code, err) == (0, "") and "naïve – ünï" in out and "\\u" not in out


def test_the_requests_provider_locality_decides_what_is_local(work, capsys):
    local = request_dict(ab_selection(), data_policy="local_only")
    code, out, _ = run(capsys, write_request(work, local))
    assert code == 0 and json.loads(out)["plan"]["data_policy"] == "local_only"
    code, out, _ = run(capsys, write_request(work, request_dict(ab_selection(), data_policy="local_only", provider_locality={}),
                                             "none.yaml"))
    assert code == 1 and {v["code"] for v in json.loads(out)["violations"]} == {"V015"}


def test_no_retention_reaches_the_validator(work, capsys):
    snapshot = json.loads((work / "engines_snapshot.json").read_text(encoding="utf-8"))
    snapshot["roles"]["code.write"]["primary"]["model"] = "claude-fable-1"
    (work / "engines_snapshot.json").write_text(json.dumps(snapshot), encoding="utf-8")
    code, out, _ = run(capsys, write_request(work, request_dict(ab_selection())))
    assert code == 0
    code, out, _ = run(capsys, write_request(work, request_dict(ab_selection(), no_retention=True), "again.yaml"))
    assert code == 1 and {v["code"] for v in json.loads(out)["violations"]} == {"V016"}


def test_the_gate_policy_of_the_request_becomes_the_plans_policy(work, capsys):
    _, out, _ = run(capsys, write_request(work, request_dict(ab_selection())))
    assert json.loads(out)["plan"]["policy"]["auto_approve_max_usd"] == 0
    half = request_dict(ab_selection(), gate_policy={"auto_approve_max_usd": 0.5})
    _, out, _ = run(capsys, write_request(work, half, "again.yaml"))
    assert json.loads(out)["plan"]["policy"]["auto_approve_max_usd"] == 0.5


def test_the_answers_of_the_request_complete_a_compile(work, capsys):
    selection = {"schema_v": 1, "tier": "T2", "cookbooks": [{"id": AB, "params": {"mode": "analyze", "metric": "converted"}}]}
    code, out, _ = run(capsys, write_request(work, request_dict(selection)))
    assert code == 1 and json.loads(out)["status"] == "needs_answers"
    answered = request_dict(selection, answers={AB: {"control_arm": "control"}})
    code, out, _ = run(capsys, write_request(work, answered, "again.yaml"))
    assert code == 0 and json.loads(out)["status"] == "compiled"


def test_allow_draft_reaches_the_compile(work, capsys):
    tree = work / "tree"
    shutil.copytree(FIXTURES, tree)
    book = tree / "cookbooks" / "db" / "select_engine.md"
    book.write_bytes(book.read_bytes().replace(b"status: stable", b"status: draft"))
    data = request_dict(db_selection(), inputs=[], engines_snapshot="engines_snapshot.json")
    code, out, _ = run(capsys, write_request(work, data), root=tree)
    assert code == 1 and [v["code"] for v in json.loads(out)["violations"]] == ["C001"]
    code, out, _ = run(capsys, write_request(work, {**data, "allow_draft": True}, "again.yaml"), root=tree)
    assert code == 0 and json.loads(out)["status"] == "compiled"


def test_a_refused_file_is_named_with_its_field_path_and_a_missing_file_with_the_reason(work, capsys):
    request = write_request(work, request_dict(ab_selection()))
    selection = work / "selection.json"
    selection.write_bytes(b'{"tier": "T2", "cookbooks": []}')
    _, _, err = run(capsys, request, "--selection", str(selection))
    assert err.strip().endswith("selection.json: cookbooks: Tuple should have at least 1 item after validation, not 0")
    _, _, err = run(capsys, work / "nope.yaml")
    assert err.strip().startswith(f"{(work / 'nope.yaml').as_posix()}: cannot be read: ")
