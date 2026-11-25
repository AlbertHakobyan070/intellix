"""The gate routes' structured asks (docs/contracts/M7.md §32.3, §32.4; ADR-0018 1.2; UX-3).

`GET /api/gates/<batch>` answers `QuestionView.field`, built only from the stored row (`ask`, `options`, `default_option`)
and, for a type that takes columns, the columns of the run's current plan inputs' profiles under the run's effective policy:
no catalogue is read. `POST /api/gates/<batch>` (`values`) and `POST /api/gates/gate_...` (`edit`'s `changes.params`) map a
flagged column's alias back to its real name under `redacted` only, and refuse an alias that names two columns, or a column and
an unflagged name, with 400 `column_ref_ambiguous: <field path>`.

Hermetic: `test_routes_core.Db` cans every statement (any other one fails the request, so "no lookup" is a statement count)
and `preview.profile_of` is a fake over in-memory profiles. The autouse `watch` fails a test whose log holds a planted value."""
from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from ds_agents.api import policy
from ds_agents.api.models import FieldView, QuestionBatchView
from ds_agents.api.routes import core
from ds_agents.engine import questions
from ds_agents.engine.program import StepFailedAsk
from ds_agents.payloads import AnswerCommand, GateDecisionCommand
from ds_agents.plan.catalogue import load_catalogue
from ds_agents.policy import data_policy
from ds_agents.policy.data_policy import column_alias
from tests.api import support
from tests.api.support import NOW, OWNER_ID, client_for, make_deps
from tests.api.test_routes_core import GATE_DIGEST, IDEM, MS, RUN, SENTINEL, TOKEN, Db, batch_id, gate_id, get, message, post, tag

ROOT = Path(__file__).resolve().parents[2]
HYP = "stats.hypothesis_test"
SHA = "5" * 64
FLAGGED = "zqx_email_sentinel"                       # a pii-flagged column: its name never reaches an answer or a log
HIDDEN_LABEL = "personal-data column (name hidden)"
INPUT = {"name": "sales", "kind": "dataset.tabular", "sha256": SHA, "alias": f"art://demo/{RUN}/_run/sales"}
COLUMNS = ({"name": "arm", "dtype": "string"}, {"name": FLAGGED, "dtype": "string"}, {"name": "revenue", "dtype": "float"})
NOT_SURE = "I don't know: stop the run here"

# a ParamAsk as `intake._item` stores it, written out (the golden's input)
LAYOUT_ASK = {"kind": "param", "cookbook": HYP, "version": "1.9.1", "cookbook_digest": "d" * 64, "param": "layout",
              "type": "enum", "min": None, "max": None, "values": ["long", "wide"],
              "value_labels": {"long": "One row per measurement", "wide": "One column per group"}, "label": "Table shape",
              "explain": {"plain": "How your table is laid out.", "technical": "long: an arm column; wide: value_columns."}}
LAYOUT_OPTIONS = [{"id": "long", "label": "One row per measurement"}, {"id": "wide", "label": "One column per group"},
                  {"id": "not_sure", "label": NOT_SURE}]
LAYOUT_FIELD = {      # the golden: the FieldView of LAYOUT_ASK's row, as the api answers it
    "kind": "param", "label": "Table shape", "plain": "How your table is laid out.",
    "technical": "long: an arm column; wide: value_columns.", "note": None, "param": "stats.hypothesis_test.layout",
    "type": "enum", "min": None, "max": None,
    "values": [{"value": "long", "label": "One row per measurement"}, {"value": "wide", "label": "One column per group"},
               {"value": "not_sure", "label": NOT_SURE}],
    "default": "not_sure", "default_label": NOT_SURE, "columns": [], "columns_state": None}


@pytest.fixture(autouse=True)
def watch(caplog) -> Iterator[list[str]]:
    """test_routes_core's log check: no record holds the token, the sentinel or a value a test adds."""
    caplog.set_level(logging.DEBUG)
    values: list[str] = [TOKEN, SENTINEL, FLAGGED]
    yield values
    assert support.leaks(caplog, values) == []


def row(n: int, text: str, ask: dict | None, *, options: list | None = None, default: str | None = None,
        step: str | None = None) -> tuple:
    """A `core._BATCH_ITEMS` row of batch 1 of RUN, project demo."""
    return (f"q_{n:026d}", RUN, step, text, options or [], default, "", "open", False, None, NOW, "demo", ask)


def column_ask(param: str = "arm_column", type_: str = "column_ref") -> dict:
    return {"kind": "param", "cookbook": HYP, "version": "1.9.1", "cookbook_digest": "d" * 64, "param": param, "type": type_,
            "label": "Group column", "explain": {"plain": "The group column.", "technical": "Long layout: the arm label."}}


def reads(rows: list[tuple], policy_: str = "cloud_ok", inputs: list | None = None) -> dict[str, list]:
    answers = {core._BATCH_ITEMS: rows, policy._PROJECT: [(policy_,)], policy._RUN: [(policy_,)]}
    if inputs is not None:
        answers[core._RUN_INPUTS] = [(inputs,)]
    return answers


@pytest.fixture
def profiles(monkeypatch, tmp_path) -> dict[str, Any]:
    """`preview.profile_of` over `found`: sha256 -> (profile or None, flagged names, intact)."""
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")                            # the api's view: paths().cas exists there
    found: dict[str, Any] = {SHA: ({"sha256": SHA, "columns": list(COLUMNS)}, frozenset({FLAGGED}), True)}
    calls: list[tuple[str, str]] = []

    async def profile_of(conn, cas, *, project_id: str, sha256: str):
        calls.append((project_id, sha256))
        profile, flagged, intact = found.get(sha256, (None, frozenset(), True))
        return (None if profile is None else (json.dumps(profile).encode(), profile)), flagged, intact

    monkeypatch.setattr(core.preview, "profile_of", profile_of)
    found["calls"] = calls
    return found


async def batch_view(db: Db) -> tuple[QuestionBatchView, dict]:
    async with client_for(make_deps(db)) as client:
        status, body = await get(client, f"/api/gates/{batch_id(1)}")
    assert status == 200, body
    return QuestionBatchView.model_validate(body), body


# --- GET: the field (§32.3) -----------------------------------------------------------------------------------------------------


async def test_a_labelled_question_answers_the_golden_field_and_an_ask_null_row_none():
    db = Db(reads([row(1, f"{HYP}.layout: Table shape", LAYOUT_ASK, options=LAYOUT_OPTIONS, default="not_sure"),
                   row(2, "holdout: Holdout column", None)]))
    view, body = await batch_view(db)
    assert body["items"][0]["field"] == LAYOUT_FIELD
    assert view.items[0].field == FieldView.model_validate(LAYOUT_FIELD)
    assert view.items[1].field is None and body["items"][1]["field"] is None                    # shown by its text, as today
    assert core._RUN_INPUTS not in db.queries()                                                  # no column type: no lookup


async def test_the_field_is_unchanged_after_the_catalogue_bumps_the_cookbook(monkeypatch):
    catalogue = load_catalogue(ROOT)
    stored = questions.param_ask(catalogue.cookbooks[HYP], "layout")
    loaded = catalogue.cookbooks[HYP]
    spec = loaded.spec.model_copy(update={"version": "99.0.0", "params": {
        **loaded.spec.params, "layout": loaded.spec.params["layout"].model_copy(update={"label": "Layout of the table"})}})
    bumped = dataclasses.replace(catalogue, cookbooks={**catalogue.cookbooks, HYP: loaded.model_copy(update={"spec": spec})})
    assert questions.param_ask(bumped.cookbooks[HYP], "layout") != stored                 # what a catalogue read would show
    options = [{"id": o["id"], "label": o["label"]} for o in questions._options(
        questions.QuestionItem("q_x", "x", ("long", "wide", "not_sure"), "not_sure", ask=stored))]
    rows_ = [row(1, f"{HYP}.layout: Table shape", stored.model_dump(mode="json"), options=options, default="not_sure")]
    _, before = await batch_view(Db(reads(rows_)))
    monkeypatch.setattr(core, "_load_catalogue", lambda root: bumped)                    # the bumped catalogue is mounted
    _, after = await batch_view(Db(reads(rows_)))
    assert json.dumps(after["items"][0]["field"], sort_keys=True) == json.dumps(before["items"][0]["field"], sort_keys=True)
    assert after["items"][0]["field"]["label"] == stored.label != "Layout of the table"


async def test_a_step_failed_field_names_the_step_and_says_why_in_words():
    ask = StepFailedAsk(step_id="t.fit", step_title="Fit the model", failure="budget", short_of=("llm_usd", "tool_calls"))
    options = [{"id": "retry", "label": "Try the step again"}, {"id": "skip", "label": "Skip this step and go on without it"},
               {"id": "abort", "label": "Stop the run here"}]
    view, _ = await batch_view(Db(reads([row(1, "Step t.fit cannot start.", ask.model_dump(mode="json"), options=options,
                                             default="abort", step="t.fit")])))
    field = view.items[0].field
    assert (field.kind, field.label, field.type, field.param, field.note) == (
        "step_failed", "Fit the model", "choice", None, None)
    assert field.plain == "It needs more model spend and tool calls than the run has left."
    assert field.technical == "budget short of llm_usd and tool_calls"
    assert [(v.value, v.label) for v in field.values] == [(o["id"], o["label"]) for o in options]
    assert (field.default, field.default_label, field.columns, field.columns_state) == ("abort", "Stop the run here", (), None)


async def test_a_draft_param_without_label_or_explain_is_named_by_its_param_and_the_note():
    draft = {"kind": "param", "cookbook": "db.draft_one", "version": "0.1.0", "cookbook_digest": "d" * 64, "param": "rows",
             "type": "int", "min": 1, "max": 9}
    view, _ = await batch_view(Db(reads([row(1, "db.draft_one.rows: how many?", draft, default="5")])))
    field = view.items[0].field
    assert (field.label, field.plain, field.technical, field.note) == ("rows", None, None, "no_plain_explanation")
    assert (field.type, field.min, field.max, field.values, field.default, field.default_label) == ("int", 1, 9, (), "5", "5")
    assert field.param == "db.draft_one.rows" and field.columns_state is None


async def test_a_required_typed_param_names_its_not_sure_default_by_the_fixed_sentence():
    """§32.16 C.9 (UX-8): a free-typed item with no default of its own (no options, `not_sure` its default, intake._item)
    answers the stored sentence as `default_label`, never the raw sentinel."""
    alpha = {"kind": "param", "cookbook": HYP, "version": "1.9.1", "cookbook_digest": "d" * 64, "param": "alpha", "type": "float",
             "min": 0.0, "max": 0.5, "label": "Significance level"}
    view, _ = await batch_view(Db(reads([row(1, f"{HYP}.alpha: Significance level", alpha, default="not_sure")])))
    field = view.items[0].field
    assert (field.values, field.default, field.default_label) == ((), "not_sure", NOT_SURE)


async def test_columns_under_cloud_ok_are_listed_as_written_in_profile_order(profiles):
    db = Db(reads([row(1, "arm_column: Group column", column_ask())], "cloud_ok", [INPUT]))
    view, _ = await batch_view(db)
    field = view.items[0].field
    assert field.columns_state == "listed"
    assert [(c.input, c.value, c.label, c.dtype) for c in field.columns] == [
        ("sales", "arm", "arm", "string"), ("sales", FLAGGED, FLAGGED, "string"), ("sales", "revenue", "revenue", "float")]
    assert profiles["calls"] == [("demo", SHA)]


async def test_columns_under_redacted_show_a_flagged_column_as_its_alias_with_the_fixed_label(profiles):
    db = Db(reads([row(1, "arm_column: Group column", column_ask())], "redacted", [INPUT]))
    view, body = await batch_view(db)
    assert [(c.value, c.label) for c in view.items[0].field.columns] == [
        ("arm", "arm"), (column_alias(FLAGGED), HIDDEN_LABEL), ("revenue", "revenue")]
    assert column_alias(FLAGGED) == "col_" + data_policy._hash8(FLAGGED) and FLAGGED not in json.dumps(body)


async def test_columns_under_redacted_are_all_aliased_when_a_profile_of_the_blob_did_not_read_back(profiles):
    profiles[SHA] = ({"sha256": SHA, "columns": list(COLUMNS)}, frozenset(), False)        # an unreadable candidate: fail closed
    view, body = await batch_view(Db(reads([row(1, "arm_column: Group column", column_ask())], "redacted", [INPUT])))
    assert [c.label for c in view.items[0].field.columns] == [HIDDEN_LABEL] * 3 and FLAGGED not in json.dumps(body)


async def test_columns_under_local_only_are_withheld_and_nothing_is_read(profiles):
    db = Db(reads([row(1, "arm_column: Group column", column_ask())], "local_only"))
    view, _ = await batch_view(db)
    assert (view.items[0].field.columns, view.items[0].field.columns_state) == ((), "withheld:local_only")
    assert core._RUN_INPUTS not in db.queries() and profiles["calls"] == []


async def test_columns_of_inputs_with_no_profile_are_not_profiled(profiles):
    other = INPUT | {"name": "visits", "sha256": "6" * 64}
    unprofiled = INPUT | {"name": "notes", "kind": "file.blob", "sha256": "7" * 64}                  # not a profiled kind
    view, _ = await batch_view(Db(reads([row(1, "value_columns: Group columns", column_ask("value_columns", "column_list"))],
                                        "cloud_ok", [unprofiled, other])))
    assert (view.items[0].field.columns, view.items[0].field.columns_state) == ((), "not_profiled")
    assert profiles["calls"] == [("demo", "6" * 64)]
    no_plan = await batch_view(Db(reads([row(1, "arm_column: Group column", column_ask())], "cloud_ok", None) | {
        core._RUN_INPUTS: [], core._RUN_FILES: [(None,)]}))                  # no current revision yet, a request with no file
    assert no_plan[0].items[0].field.columns_state == "not_profiled"


# --- B.6: before the plan binds inputs, the request's files (§32.3 amended) ---------------------------------------------------

FILE = {"ref": f"art://demo/sha256/{SHA}", "file_name": "sales.csv", "media_type": "text/csv", "size_bytes": 120}
PDF = {"ref": f"art://demo/sha256/{'8' * 64}", "file_name": "notes.pdf", "media_type": "application/pdf", "size_bytes": 9}


@pytest.mark.parametrize("revision", [[([],)], []])                         # revision 1 binds no inputs; or no row at all
async def test_a_question_asked_before_the_plan_binds_inputs_lists_the_columns_of_the_requests_files(profiles, revision):
    answers = reads([row(1, "arm_column: Group column", column_ask())], "redacted") | {
        core._RUN_INPUTS: revision, core._RUN_FILES: [([PDF, FILE],)]}
    view, body = await batch_view(Db(answers))
    field = view.items[0].field
    assert field.columns_state == "listed"
    assert [(c.input, c.value, c.label) for c in field.columns] == [
        ("sales", "arm", "arm"), ("sales", column_alias(FLAGGED), HIDDEN_LABEL), ("sales", "revenue", "revenue")]
    assert profiles["calls"] == [("demo", SHA)] and FLAGGED not in json.dumps(body)        # the PDF is no profiled kind


async def test_an_alias_posted_before_the_plan_binds_inputs_maps_over_the_requests_files(profiles):
    db = answer_db("redacted", [])
    db.answers[core._RUN_FILES] = [([FILE],)]
    assert (await answered(db, {"arm_column": column_alias(FLAGGED)}))[0] == 202
    assert db.calls[-1][1][2].obj["values"] == {"arm_column": FLAGGED}


async def test_inputs_of_the_current_revision_win_over_the_requests_files(profiles):
    db = Db(reads([row(1, "arm_column: Group column", column_ask())], "cloud_ok", [INPUT]))
    await batch_view(db)
    assert core._RUN_FILES not in db.queries()


def answered_row(value, ask: dict | None = None) -> tuple:
    """`row(1, ...)` answered with `value`, as the engine stores it after an alias was mapped back (questions.handle_answer)."""
    return (f"q_{1:026d}", RUN, None, "arm_column: Group column", [], None, "", "answered", False,
            {"option": None, "value": value}, NOW, "demo", column_ask() if ask is None else ask)


@pytest.mark.parametrize("value", [FLAGGED, ["arm", FLAGGED]])
async def test_an_answered_column_question_under_redacted_shows_the_flagged_name_as_its_alias(profiles, value):
    _, body = await batch_view(Db(reads([answered_row(value)], "redacted", [INPUT])))
    shown = column_alias(FLAGGED)
    assert body["items"][0]["answer"] == {"option": None, "value": shown if value == FLAGGED else ["arm", shown]}
    assert FLAGGED not in json.dumps(body)


async def test_an_answer_is_shown_as_stored_under_cloud_ok_and_for_a_question_that_takes_no_columns(profiles):
    _, body = await batch_view(Db(reads([answered_row(["arm", FLAGGED])], "cloud_ok", [INPUT])))
    assert body["items"][0]["answer"] == {"option": None, "value": ["arm", FLAGGED]}
    note = column_ask("note", "str")
    _, body = await batch_view(Db(reads([answered_row("arm", note)], "redacted")))
    assert body["items"][0]["answer"] == {"option": None, "value": "arm"} and profiles["calls"] == [("demo", SHA)]   # cloud_ok's


# --- POST: mapping an alias back (§32.4) ----------------------------------------------------------------------------------------

BATCH_ASKS = [(f"q_{1:026d}", "arm_column: Group column", column_ask(), "demo"),
              (f"q_{2:026d}", "value_columns: Group columns", column_ask("value_columns", "column_list"), "demo"),
              (f"q_{3:026d}", "note: Anything else?", None, "demo")]


def answer_db(policy_: str, inputs: list | None = None) -> Db:
    answers = {core.SQL_BATCH_STATE: [(RUN, True, True)], core._BATCH_ASKS: BATCH_ASKS, policy._PROJECT: [(policy_,)],
               policy._RUN: [(policy_,)], core.SQL_DEDUPE: [], core.SQL_INSERT: [(11, MS)]}
    if inputs is not None:
        answers[core._RUN_INPUTS] = [(inputs,)]
    return Db(answers)


async def answered(db: Db, values: dict) -> tuple[int, Any]:
    async with client_for(make_deps(db)) as client:
        return await post(client, f"/api/gates/{batch_id(1)}", {"action": "answer", "values": values}, idem=IDEM)


async def test_the_listed_alias_posted_back_stores_the_real_name_in_the_answer_command(profiles):
    view, _ = await batch_view(Db(reads([row(1, "arm_column: Group column", column_ask())], "redacted", [INPUT])))
    alias = view.items[0].field.columns[1].value
    db = answer_db("redacted", [INPUT])
    values = {"arm_column": alias, "value_columns": ["arm", alias], "note": alias}
    assert await answered(db, values) == (202, {"command_id": 11, "kind": "answer", "run_id": RUN})
    kind, run, written, actor, _ = db.calls[-1][1]
    expected = AnswerCommand(batch_id=batch_id(1), values={"arm_column": FLAGGED, "value_columns": ["arm", FLAGGED],
                                                           "note": alias}).model_dump(mode="json")   # a free-text item: as typed
    assert (kind, run, written.obj, actor) == ("answer", RUN, expected, f"console:{OWNER_ID}")


@pytest.mark.parametrize("policy_", ["cloud_ok", "local_only"])
async def test_nothing_is_mapped_unless_the_run_is_redacted(profiles, policy_):
    alias = column_alias(FLAGGED)
    db = answer_db(policy_)
    assert (await answered(db, {"arm_column": alias}))[0] == 202
    assert db.calls[-1][1][2].obj["values"] == {"arm_column": alias} and profiles["calls"] == []
    assert core._RUN_INPUTS not in db.queries()


async def test_values_that_are_no_alias_need_no_lookup(profiles):
    db = Db({core.SQL_BATCH_STATE: [(RUN, True, True)], core.SQL_DEDUPE: [], core.SQL_INSERT: [(11, MS)]})
    assert (await answered(db, {"arm_column": "arm", "alpha": 0.05, "value_columns": ["arm", "revenue"]}))[0] == 202
    assert db.queries() == [core.SQL_BATCH_STATE, core.SQL_DEDUPE, core.SQL_INSERT]


async def test_an_alias_of_two_flagged_columns_is_ambiguous_and_writes_nothing(profiles, monkeypatch):
    monkeypatch.setattr(data_policy, "_hash8", lambda s: "deadbeef")                           # two names, one alias
    profiles[SHA] = ({"sha256": SHA, "columns": list(COLUMNS)}, frozenset({FLAGGED, "arm"}), True)
    db = answer_db("redacted", [INPUT])
    assert message(await answered(db, {"value_columns": ["revenue", "col_deadbeef"]})) == (
        400, "bad_request", "column_ref_ambiguous: values.value_columns.1")
    assert core.SQL_INSERT not in db.queries() and core.SQL_DEDUPE not in db.queries()


async def test_an_alias_that_is_also_an_unflagged_name_is_ambiguous(profiles):
    alias = column_alias(FLAGGED)
    profiles[SHA] = ({"sha256": SHA, "columns": [*COLUMNS, {"name": alias, "dtype": "int"}]}, frozenset({FLAGGED}), True)
    db = answer_db("redacted", [INPUT])
    assert message(await answered(db, {"arm_column": alias})) == (400, "bad_request", "column_ref_ambiguous: values.arm_column")
    assert core.SQL_INSERT not in db.queries()


async def test_a_plan_edit_maps_an_alias_of_a_column_param_through_the_gates_revision(profiles, monkeypatch):
    monkeypatch.setattr(core, "_load_catalogue", lambda root: load_catalogue(ROOT))
    alias = column_alias(FLAGGED)
    db = Db({core.SQL_GATE_STATE: [(RUN, GATE_DIGEST, False, False)], core._GATE_INPUTS: [([INPUT], "demo")],
             policy._PROJECT: [("redacted",)], policy._RUN: [("redacted",)], core.SQL_DEDUPE: [], core.SQL_INSERT: [(9, MS)]})
    changes = {"params": {HYP: {"arm_column": alias, "outcome_name": alias}}}            # outcome_name is a string param
    body = {"action": "edit", "payload_sha256": tag(GATE_DIGEST), "changes": changes}
    async with client_for(make_deps(db)) as client:
        assert (await post(client, f"/api/gates/{gate_id(1)}", body, idem=IDEM))[0] == 202
    expected = GateDecisionCommand(gate_id=gate_id(1), action="edit", payload_sha256=GATE_DIGEST, changes={
        "params": {HYP: {"arm_column": FLAGGED, "outcome_name": alias}}}).model_dump(mode="json")
    assert db.calls[-1][1][2].obj == expected


async def test_a_plan_edit_with_an_ambiguous_alias_is_400_after_the_tag_check(profiles, monkeypatch):
    monkeypatch.setattr(core, "_load_catalogue", lambda root: load_catalogue(ROOT))
    monkeypatch.setattr(data_policy, "_hash8", lambda s: "deadbeef")
    profiles[SHA] = ({"sha256": SHA, "columns": list(COLUMNS)}, frozenset({FLAGGED, "revenue"}), True)
    db = Db({core.SQL_GATE_STATE: [(RUN, GATE_DIGEST, False, False)], core._GATE_INPUTS: [([INPUT], "demo")],
             policy._PROJECT: [("redacted",)], policy._RUN: [("redacted",)]})
    body = {"action": "edit", "payload_sha256": tag(GATE_DIGEST), "changes": {"params": {HYP: {"unit_column": "col_deadbeef"}}}}
    async with client_for(make_deps(db)) as client:
        assert message(await post(client, f"/api/gates/{gate_id(1)}", body, idem=IDEM)) == (
            400, "bad_request", f"column_ref_ambiguous: changes.params.{HYP}.unit_column")
        stale = body | {"payload_sha256": "0" * 64}
        assert message(await post(client, f"/api/gates/{gate_id(1)}", stale, idem=IDEM))[:2] == (409, "conflict")
    assert core.SQL_INSERT not in db.queries()
