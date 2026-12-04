"""The table preview (docs/contracts/M7.md sections 3.3, 4, 7.3 and 32.8; S2-2, S2-9, C3-2; M7-6's acceptance; UX-5).

`pg`: `table_preview` over a clone and a fixture CAS, with the rows `tests/api/test_artifacts.py`'s `World` plants. The api
parses no table: with `duckdb`, `pandas` and `pyarrow` unimportable a `cloud_ok` preview still answers from its fixture
`TablePreviewDoc`, and the module imports none of them nor `csv`. Each bound of the document (head and tail, `n_rows`, the
masked cells) refuses it as `no_preview`. `flags` is `render.data_card.data_card` of the profile served, the filtered one under
`redacted`, and None when no profile is served. `profile_of` is the profile lookup UX-3 reads. Section 32.9 (UX-9): with an
open confirmatory binding of the blob (a non-terminal run, of any project, whose unrejected plan revision has a pre-registration
and the blob among its inputs, and no lock) the rows are withheld `before_lock` for an alias and an identity alike, and served
once the plan is locked; `viewed` is awaited with the run owning the served document before rows are returned."""
from __future__ import annotations

import ast
import hashlib
import json
import logging
import sys
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb

from ds_agents.api.models import TablePreview, TablePreviewDoc
from ds_agents.artifacts import preview, registry
from ds_agents.artifacts.cas import LocalCas
from ds_agents.render.data_card import data_card
from tests.api.test_artifacts import SENTINEL, TABLE, World, preview_doc, profile

pytestmark = pytest.mark.pg

SHA = hashlib.sha256(TABLE).hexdigest()


@pytest.fixture
def world(pg_dsn, tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    w = World(pg_dsn, tmp_path / "home" / "cas")
    w.project("demo")
    w.project("red", "redacted")
    try:
        yield w
    finally:
        w.admin.close()


async def answer(pg_conn, world: World, ref: str, effective: str = "cloud_ok", views: list | None = None) -> TablePreview:
    row = await registry.resolve(pg_conn, "art://" + ref)

    async def viewed(run_id: str, project_id: str, sha256: str, n: int) -> None:
        (views if views is not None else []).append((run_id, project_id, sha256, n))
    fields = await preview.table_preview(pg_conn, LocalCas(world.cas_root), ref=ref, row=row, effective=effective, viewed=viewed)
    return TablePreview.model_validate(fields)


def table(world: World, run: str, data: bytes = TABLE, *, doc: bytes | None = None, prof: bytes | None = None,
          media_type: str = "text/csv", kind: str = "dataset.tabular") -> str:
    digest = hashlib.sha256(data).hexdigest()
    ref = world.bind(run, "table", data, kind, media_type)
    if prof is not False:
        world.bind(run, "profile", prof or profile(digest), "profile.json", "application/json", step="profiler.profile",
                   inputs=[["data", digest]])
    if doc is not None:
        world.bind(run, "preview", doc, "table_preview.json", "application/json", step="profiler.preview",
                   inputs=[["data", digest]])
    return ref


def test_the_preview_doc_copy_equals_the_api_model():
    assert preview.PreviewDoc.model_json_schema() == TablePreviewDoc.model_json_schema()


def test_the_module_imports_no_table_parser():
    tree = ast.parse(Path(preview.__file__).read_text(encoding="utf-8"))
    names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    names += [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert not [n for n in names if n.split(".")[0] in ("duckdb", "pandas", "pyarrow", "csv")]


async def test_preview_parses_nothing(pg_conn, world, monkeypatch):
    for name in ("duckdb", "pandas", "pyarrow"):
        monkeypatch.setitem(sys.modules, name, None)                  # an import of any of them raises
    ref = table(world, world.run(1, "demo"), doc=preview_doc(SHA))
    shown = await answer(pg_conn, world, ref)
    assert shown.withheld is None and shown.n_rows == 50 and shown.tail == ()
    assert [(r.n, r.cells) for r in shown.head] == [(1, ("***", "0")), (2, ("***", "1")), (3, ("***", "2"))]
    assert [(c.name, c.pii, c.masked) for c in shown.columns] == [("email", True, True), ("amount", False, False)]
    assert shown.flags == data_card(json.loads(profile(SHA))) and shown.flags.counts["personal_data"] == 1
    assert shown.columns[1].numeric == {"q25": 1.0, "q50": 2.0, "q75": 3.0, "mean": 2.0, "std": 1.0, "min": 0.0, "max": 9.0}


@pytest.mark.parametrize("doc", [
    preview_doc("f" * 64),                                                # another blob's document
    preview_doc(SHA, masked=()),                                          # masked lacks the flagged column
    preview_doc(SHA, rows=[[f"{SENTINEL}@example.com", "1"]]),            # a masked cell that is not ***
    preview_doc(SHA, rows=[["***", "1"]] * 25 + [[f"{SENTINEL}@example.com", "1"]]),   # a tail cell that is not ***
    preview_doc(SHA, rows=[["***", "1"]] * 51),                           # 51 rows: a tail of 26
    preview_doc(SHA, rows=[["***", "1" * 65]]),                           # a 65-character cell
    preview_doc(SHA, rows=[["***"]]),                                     # a row of another width
    preview_doc(SHA, n_rows=49),                                          # n_rows is not the profile's
    b'{"sha256": "' + SHA.encode() + b'", "columns": ["email"]}',         # not a TablePreviewDoc
], ids=["other-sha", "unmasked", "not-stars", "tail-not-stars", "51-rows", "65-chars", "width", "n-rows", "invalid"])
async def test_a_document_outside_its_bounds_is_no_preview_with_the_columns_kept(pg_conn, world, doc):
    ref = table(world, world.run(1, "demo"), doc=doc)
    shown = await answer(pg_conn, world, ref)
    assert (shown.withheld, shown.head, shown.tail) == ("no_preview", (), ())
    assert [c.name for c in shown.columns] == ["email", "amount"]
    assert shown.flags is not None and SENTINEL not in shown.model_dump_json()


async def test_25_and_25_rows_of_64_character_cells_are_served(pg_conn, world):
    rows = [["***", "1" * 64]] * 50
    shown = await answer(pg_conn, world, table(world, world.run(1, "demo"), doc=preview_doc(SHA, rows=rows)))
    assert shown.withheld is None and len(shown.head) == len(shown.tail) == 25 and shown.head[0].cells == ("***", "1" * 64)
    assert (shown.head[-1].n, shown.tail[0].n, shown.tail[-1].n) == (25, 26, 50)


def test_outcome_columns_are_the_wide_layouts_unsummarised_value_columns():
    def col(name, n_unique, numeric):
        return {"name": name, "role": "numeric", "n_unique": n_unique, "numeric": numeric}
    wide = {"arms": {"column": "layout_wide"}, "columns": [col("A", None, None), col("B", None, None), col("id", 9, None),
                                                               col("x", 5, {"mean": 1})]}
    assert preview.outcome_columns(wide) == ("A", "B")
    assert preview.outcome_columns({**wide, "arms": {"column": "y"}}) == preview.outcome_columns({**wide, "arms": None}) == ()


def wide_profile() -> bytes:
    """`profile(SHA)` as the wide layout writes it: both columns are value columns with no unique count or summary."""
    doc = json.loads(profile(SHA, arms={"column": "layout_wide", "k": 2, "counts": {"email": 50, "amount": 50}, "n_min": 50}))
    for c in doc["columns"]:
        c.update(role="numeric", n_unique=None, numeric=None)
    return json.dumps(doc).encode()


async def test_a_wide_profile_names_its_outcome_columns_in_the_preview(pg_conn, world):
    ref = table(world, world.run(1, "demo"), doc=preview_doc(SHA), prof=wide_profile())
    shown = await answer(pg_conn, world, ref)
    assert shown.outcome_columns == ("email", "amount") and shown.withheld is None
    assert (await answer(pg_conn, world, table(world, world.run(2, "demo"), doc=preview_doc(SHA)))).outcome_columns == ()


async def test_a_wide_profile_names_its_outcome_columns_under_redacted_and_no_preview(pg_conn, world):
    shown = await answer(pg_conn, world, table(world, world.run(1, "red", "redacted"), prof=wide_profile()), "redacted")
    assert shown.withheld == "redacted" and shown.outcome_columns == (shown.columns[0].name, "amount")
    assert shown.columns[0].name.startswith("col_")
    kept = await answer(pg_conn, world, table(world, world.run(2, "demo"), prof=wide_profile()))
    assert kept.withheld == "no_preview" and kept.outcome_columns == ("email", "amount")


async def test_no_document_is_no_preview(pg_conn, world):
    shown = await answer(pg_conn, world, table(world, world.run(1, "demo")))
    assert shown.withheld == "no_preview" and shown.head == shown.tail == () and shown.columns[0].masked
    assert shown.flags is not None and shown.flags.n_rows == 50


async def test_redacted_local_only_and_no_profile_withhold_the_rows(pg_conn, world):
    ref = table(world, world.run(1, "red", "redacted"), doc=preview_doc(SHA))
    shown = await answer(pg_conn, world, ref, "redacted")
    assert shown.withheld == "redacted" and shown.head == shown.tail == () and shown.n_rows == 50
    flagged, amount = shown.columns
    assert flagged.name.startswith("col_") and flagged.pii and flagged.masked               # the filtered profile's name
    assert amount.numeric["min"] is None and amount.numeric["max"] is None and amount.numeric["q50"] == 2.0
    assert [c.name for c in shown.flags.columns] == [flagged.name, "amount"]              # the card of the filtered profile
    assert shown.flags.columns[0].flags["personal_data"] == "true" and "email" not in shown.flags.model_dump_json()
    shown = await answer(pg_conn, world, ref, "local_only")
    assert (shown.withheld, shown.columns, shown.head, shown.tail) == ("local_only", (), (), ())
    assert (shown.n_rows, shown.flags) == (None, None)
    bare = table(world, world.run(2, "demo"), prof=False)
    answered = await answer(pg_conn, world, bare)
    assert (answered.withheld, answered.flags) == ("not_profiled", None)


async def test_a_profile_of_another_sha256_is_not_profiled(pg_conn, world):
    ref = table(world, world.run(1, "demo"), prof=profile("f" * 64), doc=preview_doc(SHA))
    assert (await answer(pg_conn, world, ref)).withheld == "not_profiled"


@pytest.mark.parametrize("kind, media_type", [("dataset.tabular", "application/json"), ("file.blob", "text/csv")])
async def test_another_kind_or_media_type_is_unsupported(pg_conn, world, kind, media_type):
    ref = table(world, world.run(1, "demo"), kind=kind, media_type=media_type)
    shown = await answer(pg_conn, world, ref)
    assert (shown.withheld, shown.flags) == (f"unsupported:{media_type}", None)


async def test_profile_of_finds_the_projects_profile_and_every_projects_flags(pg_conn, world):
    world.project("far")
    table(world, world.run(1, "demo"), prof=profile(SHA, pii=()))
    table(world, world.run(2, "far"), prof=profile(SHA, pii=("EMAIL_ADDRESS",)))
    cas = LocalCas(world.cas_root)
    found, flagged, intact = await preview.profile_of(pg_conn, cas, project_id="demo", sha256=SHA)
    assert found is not None and found[1]["sha256"] == SHA and found[1]["columns"][0]["pii"] == []
    assert (flagged, intact) == (frozenset({"email"}), True)
    assert (await preview.profile_of(pg_conn, cas, project_id="demo", sha256="f" * 64)) == (None, frozenset(), True)


async def test_a_9_mib_document_is_no_preview_and_no_log_record_holds_its_bytes(pg_conn, world, caplog):
    caplog.set_level(logging.DEBUG)
    big = json.dumps({"sha256": SHA, "columns": ["email", "amount"], "masked": ["email"],
                      "rows": [["***", SENTINEL]] + [["***", "1"]] * 10}).encode() + b" " * (9 * 1024 * 1024)
    shown = await answer(pg_conn, world, table(world, world.run(1, "demo"), doc=big))
    assert shown.withheld == "no_preview" and SENTINEL not in caplog.text and SHA not in caplog.text


# --- section 32.9: blind before the lock (UX-9) ------------------------------------------------------------------------------


def plan(world: World, run: str, sha256: str, *, prereg: bool = True, status: str = "gated", locked: bool = False) -> None:
    """A plan revision 2 of `run` binding `sha256` as its input `data`; a pre-registration object or a JSON null."""
    ir = {"preregistration": {"primary_metric": "m"} if prereg else None,
          "inputs": [{"name": "data", "kind": "dataset.tabular", "sha256": sha256, "alias": f"art://demo/{run}/_run/data"}]}
    world.x("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status, locked_at) "
            "VALUES (%s, 2, %s, %s, 't1', %s, CASE WHEN %s THEN now() END)", (run, "d" * 64, Jsonb(ir), status, locked))


async def test_rows_are_withheld_before_the_lock_for_an_alias_and_an_identity_and_served_after(pg_conn, world):
    owner = world.run(1, "demo")
    ref = table(world, owner, doc=preview_doc(SHA))
    other = world.run(2, "demo")                                   # another run binds the blob, its plan at the gate
    plan(world, other, SHA)
    views: list = []
    for shown_ref in (ref, f"demo/sha256/{SHA}"):
        shown = await answer(pg_conn, world, shown_ref, views=views)
        assert (shown.withheld, shown.head, shown.tail) == ("before_lock", (), ())
        assert [c.name for c in shown.columns] == ["email", "amount"] and shown.n_rows == 50 and shown.flags is not None
    assert views == []
    world.x("UPDATE core.plan_revisions SET status = 'approved', locked_at = now() WHERE run_id = %s", (other,))
    shown = await answer(pg_conn, world, ref, views=views)
    assert shown.withheld is None and len(shown.head) == 3 and views == [(owner, "demo", SHA, 3)]


@pytest.mark.parametrize("prereg, status, run_status", [(False, "gated", "running"), (True, "rejected", "running"),
                                                        (True, "approved", "completed"), (True, "superseded", "running")],
                         ids=["exploratory", "rejected", "terminal", "superseded"])
async def test_no_open_confirmatory_binding_serves_the_rows(pg_conn, world, prereg, status, run_status):
    ref = table(world, world.run(1, "demo"), doc=preview_doc(SHA))
    other = world.run(2, "demo")
    plan(world, other, SHA, prereg=prereg, status=status)
    world.x("UPDATE core.runs SET status = %s WHERE id = %s", (run_status, other))
    assert (await answer(pg_conn, world, ref)).withheld is None


async def test_a_binding_in_another_project_withholds_the_rows_too(pg_conn, world):
    world.project("far")
    ref = table(world, world.run(1, "demo"), doc=preview_doc(SHA))
    plan(world, world.run(2, "far"), SHA, status="approved")
    assert (await answer(pg_conn, world, ref)).withheld == "before_lock"


@pytest.mark.parametrize("later, withheld", [(None, "before_lock"), ("exploratory", None), ("gated", "before_lock"),
                                             ("terminal", None)])
async def test_a_run_that_has_not_planned_yet_binds_the_blob_its_request_names(pg_conn, world, later, withheld):
    # wave 25b review: the window between the planner's compile (the fact read) and open_plan_gate (the first gated revision)
    ref = table(world, world.run(1, "demo"), doc=preview_doc(SHA))
    world.project("far2")
    other = world.run(2, "far2")                                   # another project: any project binds
    files = [{"ref": f"art://far2/sha256/{SHA}", "file_name": "t.csv", "media_type": "text/csv", "size_bytes": 10}]
    world.x("UPDATE core.runs SET request = %s WHERE id = %s", (Jsonb({"text": "t", "actor": "owner:1", "files": files}), other))
    world.x("INSERT INTO core.plan_revisions (run_id, revision, digest, ir, reason, status, approved_by) "
            "VALUES (%s, 1, %s, '{}', 'intake', 'approved', 'auto:intake')", (other, "e" * 64))
    if later in ("exploratory", "gated"):
        plan(world, other, SHA, prereg=later == "gated")
    if later == "terminal":
        world.x("UPDATE core.runs SET status = 'failed' WHERE id = %s", (other,))
    assert (await answer(pg_conn, world, ref)).withheld == withheld
