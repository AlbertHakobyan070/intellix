"""`api/policy.py` against §4's table (docs/contracts/M7.md §4; W0g's acceptance, §13).

Each function is tested against the row of the table it implements, under each policy. The sentinel `ZQX-M7-SENTINEL` is
planted in every value a policy withholds and must be in no view that policy gives; the argument is never changed (the
stored payload and its sha stay, §4). The `pg` tests run `effective_policy` and `blob_flags` on the migrated clone, the
second with a fixture CAS under `DS_AGENTS_HOME` (the container view, as the api runs)."""
import copy
import hashlib
import itertools
import json
from datetime import UTC, datetime
from typing import get_args

import pytest
from psycopg.types.json import Jsonb

from ds_agents.api import policy
from ds_agents.api.models import EventView
from ds_agents.artifacts.cas import LocalCas
from ds_agents.engine.gates import DeviationBody, GatePayload, PlanBody, PlanStepLine, ReportBody, ReviewBody
from ds_agents.events.listen import EventRow
from ds_agents.events.models import OutputEntry
from ds_agents.plan.ir import ArtifactKind
from ds_agents.policy.data_policy import DataPolicyFilter

SENTINEL = "ZQX-M7-SENTINEL"
POLICIES = ("cloud_ok", "redacted", "local_only")
RUN = "run_01JAAAAAAAAAAAAAAAAAAAAAAA"
STEP = "stats.ab_test.analyze"
FLAG_NOTICE = "withheld: data_policy local_only"


def holds_sentinel(value) -> bool:
    return SENTINEL in json.dumps(value, default=str)


# --- strictest ---------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("a", "b"), list(itertools.product(POLICIES, POLICIES)))
def test_strictest_is_the_later_of_cloud_ok_redacted_local_only(a, b):
    assert policy.strictest(a, b) == POLICIES[max(POLICIES.index(a), POLICIES.index(b))]
    assert policy.strictest(a) == a and policy.strictest(a, b, "local_only") == "local_only"


def test_strictest_refuses_an_unknown_policy_and_no_policy():
    with pytest.raises(ValueError):
        policy.strictest("cloud_ok", "public")
    with pytest.raises(ValueError):
        policy.strictest()


# --- event_view --------------------------------------------------------------------------------------------------------------


def event(kind: str, data: dict, summary: str = f"note {SENTINEL}") -> EventRow:
    return EventRow(id=7, run_id=RUN, seq=3, ts=datetime(2026, 11, 18, tzinfo=UTC), kind=kind, step_id=STEP, attempt=1,
                    call_seq=None, actor="service:orchestrator", level="warn", summary=summary, data=data, cost={"usd": 0.5},
                    trace_id="t", span_id="s", schema_v=1)


BASE = {"revision": 1, "attempt": 1}
ERROR = {**BASE, "resource": "cpu", "duration_ms": 5, "outputs": [],
         "error": {"failure": "internal_error", "message": f"KeyError: {SENTINEL}"}}
REDACTED_EVENTS = [      # kind, data, the data redacted gives, the paths it names
    *((f"check.{status}", {**BASE, "check_id": "srm", "detail": f"ratio {SENTINEL}"},
       {**BASE, "check_id": "srm", "detail": ""}, ("data.detail",)) for status in ("pass", "warn", "fail")),
    *((kind, ERROR, {**ERROR, "error": {"failure": "internal_error", "message": ""}}, ("data.error.message",))
      for kind in ("step.failed", "step.cancelled")),
    ("run.failed", {"reason": f"internal_error:KeyError: {SENTINEL}: more"}, {"reason": "internal_error:KeyError"},
     ("data.reason",)),
    ("gate.cancelled", {"gate_id": "g", "gate_kind": "review", "reason": f"x: {SENTINEL}"},
     {"gate_id": "g", "gate_kind": "review", "reason": ""}, ("data.reason",)),
    ("question.cancelled", {"question_id": "q", "batch_id": "b", "reason": f"x: {SENTINEL}"},
     {"question_id": "q", "batch_id": "b", "reason": ""}, ("data.reason",)),
]


@pytest.mark.parametrize(("kind", "data", "shown", "named"), REDACTED_EVENTS, ids=[c[0] for c in REDACTED_EVENTS])
def test_event_view_under_redacted_blanks_check_and_error_text_and_names_each_path(kind, data, shown, named):
    before = copy.deepcopy(data)
    view = policy.event_view(event(kind, data, summary="step ended"), "redacted")
    assert isinstance(view, EventView)
    dumped = view.model_dump(mode="json")                              # as the route serialises it (a JSON list is a tuple
    assert dumped["data"] == shown and view.withheld == named          # inside the model)
    assert view.summary == "step ended" and not holds_sentinel(dumped) and data == before


@pytest.mark.parametrize(("kind", "data"), [(c[0], c[1]) for c in REDACTED_EVENTS], ids=[c[0] for c in REDACTED_EVENTS])
def test_event_view_under_cloud_ok_shows_the_row_and_under_local_only_gives_summary_and_data(kind, data):
    row = event(kind, data)
    shown = policy.event_view(row, "cloud_ok")
    whole = row.model_dump(mode="json", exclude={"run_id", "trace_id", "span_id", "schema_v"})
    assert shown.model_dump(mode="json") == whole | {"withheld": []}
    hidden = policy.event_view(row, "local_only")
    assert (hidden.summary, hidden.data, hidden.withheld) == ("", {}, ("summary", "data"))
    assert not holds_sentinel(hidden.model_dump(mode="json"))
    assert (hidden.id, hidden.seq, hidden.kind, hidden.step_id, hidden.cost) == (7, 3, kind, STEP, {"usd": 0.5})


def test_event_view_under_redacted_keeps_any_other_event_and_a_blob_ref_and_local_only_names_an_empty_one():
    progress = event("step.progress", {**BASE, "note": "fitting"}, summary="fitting")
    assert policy.event_view(progress, "redacted").model_dump() == policy.event_view(progress, "cloud_ok").model_dump()
    blob = policy.event_view(event("check.fail", {"$blob": "art://demo/sha256/" + "a" * 64}, summary=""), "redacted")
    assert blob.data == {"$blob": "art://demo/sha256/" + "a" * 64} and blob.withheld == ("data.detail",)
    empty = policy.event_view(event("run.started", {}, summary=""), "local_only")
    assert empty.withheld == ("summary", "data")                  # the name says what the policy withholds, not what was there


def test_event_view_under_redacted_fails_closed_on_text_of_another_shape():
    assert policy.event_view(event("run.failed", {"reason": [SENTINEL]}), "redacted").data == {"reason": ""}
    assert policy.event_view(event("run.failed", {"reason": "budget"}), "redacted").data == {"reason": "budget"}
    assert policy.event_view(event("check.warn", {"detail": {"x": SENTINEL}}), "redacted").data == {"detail": ""}
    assert policy.event_view(event("step.failed", {"error": SENTINEL}), "redacted").data == {"error": None}
    assert policy.event_view(event("step.failed", {"error": None}), "redacted").data == {"error": None}


# --- gate_payload_view -------------------------------------------------------------------------------------------------------


def payload(body, prompt: str = "Approve?") -> dict:
    return GatePayload(kind=body.kind, title="A gate", prompt=prompt, run_id=RUN, revision=1, step_id=STEP,
                       body=body).model_dump(mode="json")


def deviation(*, flags: bool) -> dict:
    return payload(DeviationBody(locked={"alpha": SENTINEL}, proposed={"alpha": f"new {SENTINEL}"}, reason=f"why {SENTINEL}",
                                 field="locked.alpha", locked_withheld=flags, proposed_withheld=flags),
                   prompt=f"prompt {SENTINEL}")


OUTPUTS = (OutputEntry(name="report", alias=f"art://demo/{RUN}/{STEP}/report", sha256="a" * 64),
           OutputEntry(name="table", alias=f"art://demo/{RUN}/{STEP}/table", sha256="b" * 64))
TIGHTENED = [("redacted", "cloud_ok"), ("local_only", "cloud_ok"), ("local_only", "redacted")]   # policy, run_policy
EQUAL = [(p, p) for p in POLICIES]


def view_of(source: dict, effective: str, run_policy: str) -> tuple[dict, tuple[str, ...]]:
    before = copy.deepcopy(source)
    shown, named = policy.gate_payload_view(source, effective, run_policy=run_policy)
    assert source == before and shown is not source                    # the stored payload and its sha are untouched
    assert len(set(named)) == len(named)
    return shown, named


def test_a_deviation_with_both_flags_under_local_only_holds_neither_value_and_names_both_paths():
    source = deviation(flags=True)
    shown, named = view_of(source, "local_only", "local_only")
    assert shown["body"]["locked"] == FLAG_NOTICE and shown["body"]["proposed"] == FLAG_NOTICE
    assert named == ("body.locked", "body.proposed")
    assert shown["body"]["reason"] == source["body"]["reason"] and shown["prompt"] == source["prompt"]   # M5's fixed texts
    assert not holds_sentinel(shown["body"]["locked"]) and not holds_sentinel(shown["body"]["proposed"])


@pytest.mark.parametrize("flag", ["locked_withheld", "proposed_withheld"])
def test_a_deviation_side_is_replaced_only_where_its_own_flag_is_true(flag):
    source = deviation(flags=False)
    source["body"][flag] = True
    side = flag.removesuffix("_withheld")
    other = "proposed" if side == "locked" else "locked"
    shown, named = view_of(source, "local_only", "local_only")
    assert shown["body"][side] == FLAG_NOTICE and shown["body"][other] == source["body"][other]
    assert named == (f"body.{side}",)


@pytest.mark.parametrize("same", ["cloud_ok", "redacted"])
def test_a_deviation_with_no_flag_and_equal_policies_shows_both_sides_and_the_reason(same):
    source = deviation(flags=False)
    assert view_of(source, same, same) == (source, ())


@pytest.mark.parametrize(("effective", "run_policy"), TIGHTENED)
@pytest.mark.parametrize("flags", [False, True])
def test_a_tightened_deviation_has_a_null_prompt_reason_locked_and_proposed_each_named(effective, run_policy, flags):
    source = deviation(flags=flags)
    shown, named = view_of(source, effective, run_policy)
    assert shown["prompt"] is None
    assert (shown["body"]["reason"], shown["body"]["locked"], shown["body"]["proposed"]) == (None, None, None)
    assert set(named) == {"prompt", "body.reason", "body.locked", "body.proposed"}
    assert not holds_sentinel(shown)
    assert (shown["kind"], shown["title"], shown["run_id"]) == ("deviation", "A gate", RUN)
    assert shown["body"]["field"] == "locked.alpha"


@pytest.mark.parametrize("effective", POLICIES)
def test_the_flags_are_read_under_every_policy_and_the_view_is_deterministic(effective):
    source = deviation(flags=True)                # the flags are the run's own; no policy argument shows a flagged side
    shown, named = view_of(source, effective, "local_only")
    assert shown["body"]["locked"] == FLAG_NOTICE and shown["body"]["proposed"] == FLAG_NOTICE
    assert named == ("body.locked", "body.proposed")
    assert policy.gate_payload_view(source, effective, run_policy="local_only") == (shown, named)


def review(findings: tuple[str, ...] = (f"srm failed: {SENTINEL}",)) -> dict:
    return payload(ReviewBody(outputs=OUTPUTS, findings=findings))


@pytest.mark.parametrize(("effective", "run_policy"), EQUAL)
def test_a_review_keeps_its_findings_under_equal_policies(effective, run_policy):
    source = review()
    shown, named = view_of(source, effective, run_policy)
    assert shown["body"]["findings"] == source["body"]["findings"] and "body.findings" not in named


@pytest.mark.parametrize(("effective", "run_policy"), TIGHTENED)
def test_a_tightened_review_has_null_findings_named(effective, run_policy):
    shown, named = view_of(review(), effective, run_policy)
    assert shown["body"]["findings"] is None and "body.findings" in named and not holds_sentinel(shown)


@pytest.mark.parametrize("run_policy", POLICIES)
def test_a_review_under_local_only_has_no_output_hash_named_once_and_keeps_names_and_aliases(run_policy):
    source = review(findings=())
    shown, named = view_of(source, "local_only", run_policy)
    assert [o["sha256"] for o in shown["body"]["outputs"]] == [None, None]
    assert named.count("body.outputs[*].sha256") == 1
    assert [(o["name"], o["alias"]) for o in shown["body"]["outputs"]] == [(o.name, o.alias) for o in OUTPUTS]
    assert "a" * 64 not in json.dumps(shown) and "b" * 64 not in json.dumps(shown)


@pytest.mark.parametrize("outputs", [["a" * 64, {"name": "report", "alias": "art://x", "sha256": "a" * 64}],
                                     {"report": "a" * 64}, "a" * 64])
def test_review_outputs_of_another_shape_show_no_hash_under_local_only(outputs):
    """Fail closed: GatePayload writes a list of objects; an entry that is no object, or outputs that are no list, is dropped."""
    shown, named = view_of({"kind": "review", "body": {"outputs": outputs}}, "local_only", "local_only")
    assert "a" * 64 not in json.dumps(shown) and named == ("body.outputs[*].sha256",)
    assert shown["body"]["outputs"] == ([{"name": "report", "alias": "art://x", "sha256": None}] if type(outputs) is list else [])


@pytest.mark.parametrize("same", ["cloud_ok", "redacted"])
def test_a_review_keeps_its_output_hashes_under_cloud_ok_and_redacted(same):
    source = review()
    assert view_of(source, same, same) == (source, ())
    shown, named = view_of(source, "redacted", "cloud_ok")             # tightened to redacted: the hashes stay (C6-1)
    assert [o["sha256"] for o in shown["body"]["outputs"]] == ["a" * 64, "b" * 64] and named == ("body.findings",)


def plan(prereg=None, diff: tuple[str, ...] = ()) -> dict:
    prereg = {"hypotheses": [{"id": "h1", "statement": f"the effect is {SENTINEL}"}]} if prereg is None else prereg
    return payload(PlanBody(steps=(PlanStepLine(id=STEP, title="Analyze", level="L1", usd=0.2),), side_effects=(),
                            budget_usd=1.0, diff=diff, preregistration=prereg, cookbooks=("stats.ab_test",)))


@pytest.mark.parametrize("run_policy", POLICIES)
def test_a_plan_under_local_only_has_a_null_preregistration_named_and_keeps_the_rest(run_policy):
    source = plan(diff=("alpha: 0.05 -> 0.01",))
    shown, named = view_of(source, "local_only", run_policy)
    assert shown["body"]["preregistration"] is None and named == ("body.preregistration",)
    assert not holds_sentinel(shown)
    assert {k: v for k, v in shown["body"].items() if k != "preregistration"} == \
        {k: v for k, v in source["body"].items() if k != "preregistration"}      # steps and diff stay (R6-4)
    assert shown["prompt"] == source["prompt"]


@pytest.mark.parametrize(("effective", "run_policy"), [("redacted", "redacted"), ("cloud_ok", "cloud_ok"),
                                                       ("redacted", "cloud_ok")])
def test_a_plan_under_redacted_and_cloud_ok_shows_its_preregistration(effective, run_policy):
    source = plan()
    shown, named = view_of(source, effective, run_policy)              # §16.32: withheld under local_only only
    assert (shown, named) == (source, ()) and holds_sentinel(shown["body"]["preregistration"])


@pytest.mark.parametrize(("effective", "run_policy"), EQUAL + TIGHTENED)
def test_any_other_gate_payload_is_shown_as_its_card_shows_it(effective, run_policy):
    source = payload(ReportBody(preview="A preview", cut_numbers=("12.5",)))
    assert view_of(source, effective, run_policy) == (source, ())


def test_a_body_that_is_no_object_is_not_passed_on():
    source = {"kind": "deviation", "prompt": f"p {SENTINEL}", "body": f"text {SENTINEL}"}   # GatePayload writes none such
    shown, named = view_of(source, "local_only", "cloud_ok")
    assert not holds_sentinel(shown) and {"body", "prompt"} <= set(named)
    assert view_of({"kind": "phase"}, "cloud_ok", "cloud_ok") == ({"kind": "phase"}, ())


# --- plan_ir_view, check_detail, cell_view -----------------------------------------------------------------------------------


def test_plan_ir_view_is_the_ir_under_cloud_ok_and_redacted_and_none_under_local_only():
    ir = {"goal": SENTINEL, "steps": [{"id": STEP}]}
    assert policy.plan_ir_view(ir, "cloud_ok") == ir and policy.plan_ir_view(ir, "redacted") == ir
    assert policy.plan_ir_view(ir, "local_only") is None


def test_plan_ir_view_shows_a_hidden_column_as_its_alias_under_redacted_only():
    # M7 section 32.15 B.3 (UX-9): the alias the gate fields show, wherever the name stands; the stored IR is unchanged
    from ds_agents.policy.data_policy import column_alias
    ir = {"params": {"stats.ab_test": {"arm_column": "email", "cols": ["email", "amount"]}},
          "steps": [{"id": STEP, "args": {"arm": "email"}}], "preregistration": {"locked": {"arm_column": "email"}}}
    stored = copy.deepcopy(ir)
    shown = policy.plan_ir_view(ir, "redacted", hidden=frozenset({"email"}))
    alias = column_alias("email")
    assert shown == {"params": {"stats.ab_test": {"arm_column": alias, "cols": [alias, "amount"]}},
                     "steps": [{"id": STEP, "args": {"arm": alias}}], "preregistration": {"locked": {"arm_column": alias}}}
    assert ir == stored
    assert policy.plan_ir_view(ir, "cloud_ok", hidden=frozenset({"email"})) == ir
    assert policy.plan_ir_view(ir, "local_only", hidden=frozenset({"email"})) is None


def test_check_detail_follows_the_table():
    detail, message = f"ratio {SENTINEL}", "sample ratio mismatch"
    assert policy.check_detail(detail, message, "cloud_ok") == detail
    assert policy.check_detail(detail, None, "cloud_ok") == detail
    assert policy.check_detail(detail, message, "redacted") == message       # CheckOutcome.message only
    assert policy.check_detail(detail, None, "redacted") is None             # no ChecksReport: nothing, never the detail
    assert policy.check_detail(detail, message, "local_only") is None


def test_cell_view_follows_the_table():
    code, output = "df.describe()", f"mean {SENTINEL}"
    assert policy.cell_view(code, output, "cloud_ok") == (code, output)
    assert policy.cell_view(code, output, "redacted") == (code, None)        # cell code only
    assert policy.cell_view(None, output, "redacted") == (None, None)
    assert policy.cell_view(f"x = '{SENTINEL}'", output, "local_only") == (None, None)


@pytest.mark.parametrize("call", [
    lambda p: policy.event_view(event("run.started", {}), p),
    lambda p: policy.gate_payload_view(deviation(flags=False), p, run_policy="cloud_ok"),
    lambda p: policy.gate_payload_view(deviation(flags=False), "cloud_ok", run_policy=p),
    lambda p: policy.plan_ir_view({}, p),
    lambda p: policy.check_detail("d", "m", p),
    lambda p: policy.cell_view("c", "o", p),
], ids=["event_view", "gate_payload_view", "gate_payload_view.run_policy", "plan_ir_view", "check_detail", "cell_view"])
def test_every_view_refuses_an_unknown_policy(call):
    with pytest.raises(ValueError):
        call("public")


# --- download_allowed --------------------------------------------------------------------------------------------------------

KINDS = (*get_args(ArtifactKind), "table_preview.json", "later.kind")
FLAGS = list(itertools.product((False, True), repeat=3))               # profiled, flagged, run_input
REDACTED_ALLOWED = {"report.md", "report.html", "report.pdf", "figure.png", "result.json", "spec.json", "ddl.sql",
                    "evidence.json"}
NEVER = {"profile.json", "table_preview.json"}
TABLES = {"dataset.tabular", "table.parquet"}
MODELS = {"model.sklearn", "model.sklearn_pipeline"}


def expected(kind: str, data_policy: str, profiled: bool, flagged: bool, run_input: bool) -> bool:
    """§4's "Downloads by kind", written from its text."""
    if kind in NEVER or flagged or run_input or data_policy == "local_only":
        return False
    if data_policy == "redacted":
        return kind in REDACTED_ALLOWED
    return profiled if kind in TABLES else kind not in MODELS


def allowed(kind: str, data_policy: str, flags: tuple[bool, bool, bool]) -> bool:
    profiled, flagged, run_input = flags
    return policy.download_allowed(kind, data_policy, profiled=profiled, flagged=flagged, run_input=run_input)


@pytest.mark.parametrize("data_policy", POLICIES)
@pytest.mark.parametrize("kind", KINDS)
def test_download_allowed_follows_downloads_by_kind(kind, data_policy):
    for flags in FLAGS:
        assert allowed(kind, data_policy, flags) is expected(kind, data_policy, *flags), (kind, data_policy, flags)


@pytest.mark.parametrize("kind", KINDS)
def test_download_allowed_refuses_what_no_policy_serves_and_is_monotonic(kind):
    for flags in FLAGS:
        _, flagged, run_input = flags
        assert allowed(kind, "local_only", flags) is False                               # local_only admits nothing
        assert not (allowed(kind, "redacted", flags) and not allowed(kind, "cloud_ok", flags))   # O-1
        if kind in NEVER or flagged or run_input:                                        # C3-1, C3-2, O-1
            assert not any(allowed(kind, p, flags) for p in POLICIES)


def test_download_allowed_named_cases():
    plain = {"profiled": False, "flagged": False, "run_input": False}
    assert policy.download_allowed("file.blob", "cloud_ok", **plain) is True
    assert policy.download_allowed("file.blob", "cloud_ok", **plain | {"run_input": True}) is False
    assert policy.download_allowed("file.blob", "redacted", **plain) is False
    assert policy.download_allowed("result.json", "redacted", **plain) is True
    assert policy.download_allowed("result.json", "redacted", **plain | {"flagged": True}) is False
    assert policy.download_allowed("notebook.ipynb", "redacted", **plain) is False
    assert policy.download_allowed("notebook.ipynb", "cloud_ok", **plain) is True
    assert policy.download_allowed("table.parquet", "cloud_ok", **plain) is False            # an unprofiled table
    assert policy.download_allowed("table.parquet", "cloud_ok", **plain | {"profiled": True}) is True
    assert policy.download_allowed("table.parquet", "redacted", **plain | {"profiled": True}) is False
    assert policy.download_allowed("model.sklearn", "cloud_ok", **plain | {"profiled": True}) is False
    assert policy.download_allowed("later.kind", "cloud_ok", **plain) is True
    assert policy.download_allowed("later.kind", "redacted", **plain) is False               # an allow-list
    assert policy.download_allowed("report.md", "public", **plain) is False                  # an unknown policy serves nothing


# --- the pg fixtures ---------------------------------------------------------------------------------------------------------


def run_id(n: int) -> str:
    return f"run_{n:026d}"


def sha_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def seed_project(conn, project: str, data_policy: str = "cloud_ok") -> None:
    await conn.execute("INSERT INTO core.projects (id, title, data_policy) VALUES (%s, 'Demo', %s)", (project, data_policy))


async def seed_run(conn, n: int, project: str, data_policy: str = "cloud_ok") -> str:
    await conn.execute(
        "INSERT INTO core.runs (id, project_id, tier, status, request, origin, data_policy, engines_profile) "
        "VALUES (%s, %s, 'T2', 'running', '{}', 'cli', %s, 'free-proxy')", (run_id(n), project, data_policy))
    return run_id(n)


async def bind(conn, run: str, project: str, name: str, sha256: str, kind: str, *, step: str = STEP,
               inputs: list | None = None) -> None:
    revision = 0 if step == "_run" else 1
    await conn.execute(
        "INSERT INTO core.artifacts (alias, sha256, project_id, run_id, revision, attempt, kind, media_type, size_bytes, "
        "storage, location, lineage) VALUES (%s, %s, %s, %s, %s, %s, %s, 'application/octet-stream', 1, 'cas', %s, %s)",
        (f"art://{project}/{run}/{step}/{name}", sha256, project, run, revision, revision, kind, f"sha256/{sha256}",
         Jsonb({} if inputs is None else {"inputs": inputs})))


# --- effective_policy (pg) ---------------------------------------------------------------------------------------------------


@pytest.mark.pg
async def test_effective_policy_is_the_strictest_of_the_project_and_the_run(pg_conn):
    await seed_project(pg_conn, "demo")
    runs = {p: await seed_run(pg_conn, i, "demo", p) for i, p in enumerate(POLICIES, start=1)}
    for project_policy in POLICIES:                                    # read at request time: the row is changed in place
        await pg_conn.execute("UPDATE core.projects SET data_policy = %s WHERE id = 'demo'", (project_policy,))
        assert await policy.effective_policy(pg_conn, project_id="demo") == project_policy
        for run_policy, run in runs.items():
            assert await policy.effective_policy(pg_conn, project_id="demo", run_id=run) == \
                policy.strictest(project_policy, run_policy), (project_policy, run_policy)


@pytest.mark.pg
async def test_effective_policy_of_an_identity_is_the_strictest_of_every_run_that_binds_it(pg_conn):
    await seed_project(pg_conn, "demo")
    await seed_project(pg_conn, "other")
    open_run, closed_run = await seed_run(pg_conn, 1, "demo", "cloud_ok"), await seed_run(pg_conn, 2, "demo", "local_only")
    mid_run, far_run = await seed_run(pg_conn, 3, "demo", "redacted"), await seed_run(pg_conn, 4, "other", "local_only")
    both, one, mid, elsewhere = "a" * 64, "b" * 64, "c" * 64, "d" * 64
    await bind(pg_conn, open_run, "demo", "report", both, "report.md")
    await bind(pg_conn, closed_run, "demo", "report", both, "report.md")
    await bind(pg_conn, open_run, "demo", "result", one, "result.json")
    await bind(pg_conn, mid_run, "demo", "result", mid, "result.json")
    await bind(pg_conn, far_run, "other", "result", elsewhere, "result.json")
    await bind(pg_conn, far_run, "other", "copy", one, "result.json")        # the same bytes in a local_only project
    assert await policy.effective_policy(pg_conn, project_id="demo", sha256=both) == "local_only"
    assert await policy.effective_policy(pg_conn, project_id="demo", sha256=one) == "cloud_ok"   # another project's run: no
    assert await policy.effective_policy(pg_conn, project_id="demo", sha256=mid) == "redacted"
    assert await policy.effective_policy(pg_conn, project_id="demo", sha256=one, run_id=mid_run) == "redacted"
    await pg_conn.execute("UPDATE core.projects SET data_policy = 'redacted' WHERE id = 'demo'")
    assert await policy.effective_policy(pg_conn, project_id="demo", sha256=one) == "redacted"
    for unbound in ("e" * 64, elsewhere):                              # bound nowhere; bound only in another project
        with pytest.raises(policy.NotBound) as refused:
            await policy.effective_policy(pg_conn, project_id="demo", sha256=unbound)
        assert unbound not in str(refused.value)                       # a hash is not put into a message (C6-1)


@pytest.mark.pg
async def test_effective_policy_raises_not_bound_for_an_unknown_project_and_a_run_of_another_project(pg_conn):
    await seed_project(pg_conn, "demo")
    await seed_project(pg_conn, "other", "local_only")
    far_run = await seed_run(pg_conn, 1, "other")
    with pytest.raises(policy.NotBound):
        await policy.effective_policy(pg_conn, project_id="nowhere")
    with pytest.raises(policy.NotBound):
        await policy.effective_policy(pg_conn, project_id="demo", run_id=run_id(9))
    with pytest.raises(policy.NotBound):                               # never the weaker policy of the named project
        await policy.effective_policy(pg_conn, project_id="demo", run_id=far_run)


# --- blob_flags (pg, a fixture CAS) ------------------------------------------------------------------------------------------


def profile(sha256: str, *, pii: tuple[str, ...] = (), pad: int = 0) -> bytes:
    column = {"name": "email", "dtype": "string", "role": "text", "n_non_null": 50, "n_null": 0, "n_unique": 50,
              "numeric": None, "pii": list(pii)}
    doc = {"schema_v": 1, "input": "data", "sha256": sha256, "media_type": "text/csv", "n_rows": 50, "columns": [column],
           "outcome_blind": True, "profiler": "dsa_kernel.profile 1.0.0", "image_digest": "sha256:" + "1" * 64}
    return json.dumps(doc).encode() + b" " * pad


@pytest.fixture()
async def cas(tmp_path, monkeypatch) -> LocalCas:
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    return LocalCas(tmp_path / "cas")


@pytest.fixture()
async def two_projects(pg_conn) -> tuple[str, str]:
    await seed_project(pg_conn, "demo")
    await seed_project(pg_conn, "other")
    return await seed_run(pg_conn, 1, "demo"), await seed_run(pg_conn, 2, "other")


async def flags_of(conn, sha256: str, project: str = "demo") -> tuple[bool, bool, bool]:
    found = await policy.blob_flags(conn, project_id=project, sha256=sha256)
    assert isinstance(found, policy.BlobFlags)
    return found.profiled, found.flagged, found.run_input


@pytest.mark.pg
async def test_blob_flags_profiled_and_flagged_come_from_the_profiles_that_name_the_blob(pg_conn, cas, two_projects):
    run, far_run = two_projects
    table, pii_table, far_flagged, unknown = sha_of(b"table"), sha_of(b"pii table"), sha_of(b"far"), sha_of(b"unknown")
    for blob in (table, pii_table, far_flagged):
        await bind(pg_conn, run, "demo", f"t{blob[:6]}", blob, "table.parquet", step="_run")
    # the lineage a sandbox call writes: [name, sha256] pairs (tools/sandbox_tools.py); a flat list of hashes is read too
    await bind(pg_conn, run, "demo", "p1", await cas.put_bytes(profile(table)), "profile.json", inputs=[["data", table]])
    await bind(pg_conn, run, "demo", "p2", await cas.put_bytes(profile(pii_table, pii=("EMAIL",))), "profile.json",
               inputs=[pii_table])
    await bind(pg_conn, far_run, "other", "p3", await cas.put_bytes(profile(far_flagged, pii=("EMAIL",))), "profile.json",
               inputs=[["data", far_flagged]])
    assert await flags_of(pg_conn, table) == (True, False, False)              # a profile in its project
    assert await flags_of(pg_conn, pii_table) == (True, True, False)           # its own profile lists a PII column
    assert await flags_of(pg_conn, far_flagged) == (False, True, False)        # another project's profile flags it (S3-1)
    assert await flags_of(pg_conn, table, project="other") == (False, False, False)   # demo's profile is not other's
    assert await flags_of(pg_conn, unknown) == (False, False, False)


@pytest.mark.pg
async def test_blob_flags_ignores_a_profile_of_another_blob_and_an_artifact_of_another_kind(pg_conn, cas, two_projects):
    run, _ = two_projects
    table, sibling = sha_of(b"table"), sha_of(b"sibling")
    # one profiler call staged both tables: the lineage names both, the profile's own sha256 field names one (§7.3)
    await bind(pg_conn, run, "demo", "p1", await cas.put_bytes(profile(sibling, pii=("EMAIL",))), "profile.json",
               inputs=[["a", table], ["b", sibling]])
    await bind(pg_conn, run, "demo", "r1", await cas.put_bytes(profile(table, pii=("EMAIL",))), "result.json",
               inputs=[["a", table]])                                          # profile-shaped, but no profile.json
    assert await flags_of(pg_conn, table) == (False, False, False)
    assert await flags_of(pg_conn, sibling) == (True, True, False)


@pytest.mark.pg
async def test_blob_flags_fails_closed_on_a_candidate_it_cannot_take_as_a_profile(pg_conn, cas, two_projects):
    run, _ = two_projects
    big, invalid, not_json, missing, corrupt = (sha_of(n) for n in (b"big", b"invalid", b"not json", b"missing", b"corrupt"))
    oversized = profile(big, pad=9 * 1024 * 1024)                              # a valid profile: only its size refuses it
    assert len(oversized) > 9 * 1024 * 1024
    await bind(pg_conn, run, "demo", "p1", await cas.put_bytes(oversized), "profile.json", inputs=[["data", big]])
    await bind(pg_conn, run, "demo", "p2", await cas.put_bytes(json.dumps({"sha256": invalid}).encode()), "profile.json",
               inputs=[["data", invalid]])
    await bind(pg_conn, run, "demo", "p3", await cas.put_bytes(b"{not json"), "profile.json", inputs=[["data", not_json]])
    await bind(pg_conn, run, "demo", "p4", "f" * 64, "profile.json", inputs=[["data", missing]])   # no such blob in the CAS
    stored = await cas.put_bytes(profile(corrupt))
    await bind(pg_conn, run, "demo", "p5", stored, "profile.json", inputs=[["data", corrupt]])
    path = cas.path(stored)
    path.chmod(0o644)
    path.write_bytes(profile(corrupt) + b" ")                                 # the bytes no longer hash to their name
    for blob in (big, invalid, not_json, missing, corrupt):
        assert await flags_of(pg_conn, blob) == (False, True, False), blob     # flagged, and not its profile
    await bind(pg_conn, run, "demo", "p6", await cas.put_bytes(profile(big)), "profile.json", inputs=[["data", big]])
    assert await flags_of(pg_conn, big) == (True, True, False)                 # a good profile beside it: still flagged


@pytest.mark.pg
async def test_blob_flags_run_input_is_a_run_file_blob_row_binding_the_blobs_project_and_sha(pg_conn, cas, two_projects):
    run, far_run = two_projects
    attached, table, far, written = sha_of(b"attached"), sha_of(b"table"), sha_of(b"far"), sha_of(b"written")
    await bind(pg_conn, run, "demo", "notes", attached, "file.blob", step="_run")
    await bind(pg_conn, run, "demo", "copy", attached, "result.json")          # a cell collected the same bytes (C3-1)
    await bind(pg_conn, run, "demo", "data", table, "table.parquet", step="_run")
    await bind(pg_conn, far_run, "other", "notes", far, "file.blob", step="_run")
    await bind(pg_conn, run, "demo", "blob", written, "file.blob")             # a step's file.blob output is no input
    assert await flags_of(pg_conn, attached) == (False, False, True)
    assert await flags_of(pg_conn, table) == (False, False, False)             # a table input is judged by its profile
    assert await flags_of(pg_conn, far) == (False, False, False)               # an input of another project
    assert await flags_of(pg_conn, far, project="other") == (False, False, True)
    assert await flags_of(pg_conn, written) == (False, False, False)


# --- §16.13 ------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("data_policy", ["cloud_ok", "redacted"])
def test_artifact_read_stays_withheld(data_policy):
    """docs/contracts/M7.md §16.13 (C4-1): until M10's identity check in `artifact.read` lands, the egress filter's
    `artifact.read` rule must stay a fixed text under `cloud_ok` and `redacted`. The console shows every hash of a
    `cloud_ok` or `redacted` object, a hash seen before its project was tightened stays known, and `artifact.read`'s
    identity branch checks only the project label over a global CAS; so a ref typed into a request can make a model step
    read bytes bound only in a `local_only` project. The fixed text is what keeps those bytes out of the prompt. A package
    that relaxes this rule before `test_artifact_read_identity_unbound` (M10) passes fails here: do not relax it first."""
    text = f"patient,diagnosis\n17,{SENTINEL}\n"
    shown = DataPolicyFilter().filter_text(text, data_policy=data_policy, source="artifact.read")
    assert SENTINEL not in shown
    assert shown == DataPolicyFilter().filter_text("other bytes", data_policy=data_policy, source="artifact.read")   # fixed


def test_plan_ir_view_aliases_a_hidden_name_inside_an_interpolated_claim():
    # the compiler writes params into text: ab_test's H1 "treatment minus $params.control_arm on $params.metric is not 0"
    from ds_agents.policy.data_policy import column_alias
    ir = {"preregistration": {"primary_metric": "email", "hypotheses": [{"id": "H1", "claim": "treatment minus control on email "
                                                                         "is not 0"}]}, "goal": "emails per email_domain"}
    shown = policy.plan_ir_view(ir, "redacted", hidden=frozenset({"email"}))
    assert shown["preregistration"]["hypotheses"][0]["claim"] == f"treatment minus control on {column_alias('email')} is not 0"
    assert shown["preregistration"]["primary_metric"] == column_alias("email")
    assert shown["goal"] == "emails per email_domain"                    # whole words only


def test_a_plan_gate_under_redacted_shows_a_hidden_name_as_its_alias_in_the_preregistration_and_the_diff():
    # M7 section 32.15 B.3: the plan gate payload is an api view of plan params too (GET /api/runs/{run}/plan, /api/gates/{id})
    from ds_agents.policy.data_policy import column_alias
    alias = column_alias("email")
    prereg = {"primary_metric": "email", "hypotheses": [{"id": "H1", "claim": "treatment minus control on email is not 0"}]}
    source = plan(prereg=prereg, diff=('param stats.ab_test.metric: "converted" -> "email"', "step s.x changed"))
    stored = copy.deepcopy(source)
    shown, named = policy.gate_payload_view(source, "redacted", run_policy="redacted", hidden=frozenset({"email"}))
    claim = f"treatment minus control on {alias} is not 0"
    assert shown["body"]["preregistration"] == {"primary_metric": alias, "hypotheses": [{"id": "H1", "claim": claim}]}
    assert shown["body"]["diff"] == [f'param stats.ab_test.metric: "converted" -> "{alias}"', "step s.x changed"]
    assert "email" not in json.dumps(shown) and named == () and source == stored
    assert policy.gate_payload_view(source, "cloud_ok", run_policy="cloud_ok", hidden=frozenset({"email"})) == (source, ())
    local, named = policy.gate_payload_view(source, "local_only", run_policy="redacted", hidden=frozenset({"email"}))
    assert local["body"]["preregistration"] is None and named == ("body.preregistration",)
