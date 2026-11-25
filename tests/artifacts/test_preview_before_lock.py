"""Blind before the lock in `artifacts.preview.table_preview` (docs/contracts/M7.md section 32.9; UX-9).

Hermetic: `profile_of` and the CAS read are replaced and a stub connection answers the module's queries by their text. With an
open confirmatory binding of the blob the answer keeps columns, `n_rows` and `flags` and is `withheld: "before_lock"`, and the
`viewed` callback is never called; without one the rows are served and `viewed(run, project, sha256, n)` is awaited first, with
the run owning the served `table_preview.json`. A failing `viewed` lets no row out. The `pg` twins are in test_preview.py."""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

import pytest

from ds_agents.api.models import TablePreview
from ds_agents.artifacts import preview
from ds_agents.artifacts.cas import LocalCas
from ds_agents.artifacts.registry import ArtifactRow
from tests.api.test_artifacts import preview_doc, profile

SHA = hashlib.sha256(b"the table").hexdigest()
RUN = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BK"
OWNER = "run_01JCX8Z4M6Q9R2T5V7W0Y3A1BM"
DOC = preview_doc(SHA)
DOC_SHA = hashlib.sha256(DOC).hexdigest()
ROW = ArtifactRow(alias=f"art://demo/{RUN}/_run/data", sha256=SHA, project_id="demo", run_id=RUN, revision=0, attempt=0,
                  kind="dataset.tabular", media_type="text/csv", size_bytes=10, storage="cas", location="x", contract=None,
                  meta={}, lineage={}, checks_passed=(), published_path=None,
                  created_at=datetime(2026, 1, 1, tzinfo=UTC), bound_at=datetime(2026, 1, 1, tzinfo=UTC))


class Conn:
    def __init__(self, bound: bool) -> None:
        self.bound, self.asked = bound, []

    async def execute(self, sql, params=()):
        self.asked.append(sql)
        rows = {preview._BOUND: [(self.bound,)], preview._FOUND: [(DOC_SHA,)], preview._OWNER: [(OWNER,)]}[sql]

        class Cur:
            async def fetchone(self_inner):
                return rows[0] if rows else None

            async def fetchall(self_inner):
                return rows
        return Cur()


@pytest.fixture(autouse=True)
def blobs(monkeypatch):
    raw = profile(SHA)

    async def profile_of(conn, cas, *, project_id, sha256):
        return (raw, json.loads(raw)), frozenset({"email"}), True
    monkeypatch.setattr(preview, "profile_of", profile_of)
    monkeypatch.setattr(preview, "_read", lambda path, sha256: DOC if sha256 == DOC_SHA else None)


async def answer(conn: Conn, views: list, effective: str = "cloud_ok") -> TablePreview:
    async def viewed(run_id: str, project_id: str, sha256: str, n: int) -> None:
        views.append((run_id, project_id, sha256, n))
    fields = await preview.table_preview(conn, LocalCas("unused"), ref="r", row=ROW, effective=effective, viewed=viewed)
    return TablePreview.model_validate(fields)


async def test_an_open_confirmatory_binding_withholds_the_rows_and_keeps_the_rest():
    views: list = []
    shown = await answer(Conn(bound=True), views)
    assert (shown.withheld, shown.head, shown.tail, views) == ("before_lock", (), (), [])
    assert [c.name for c in shown.columns] == ["email", "amount"] and shown.columns[0].masked
    assert shown.n_rows == 50 and shown.flags is not None and shown.flags.n_rows == 50


async def test_without_one_the_view_is_recorded_on_the_owning_run_before_the_rows_are_returned():
    views: list = []
    conn = Conn(bound=False)
    shown = await answer(conn, views)
    assert shown.withheld is None and [r.n for r in shown.head] == [1, 2, 3]
    assert views == [(OWNER, "demo", SHA, 3)]
    assert conn.asked == [preview._BOUND, preview._FOUND, preview._OWNER]


async def test_a_failing_record_lets_no_row_out():
    async def viewed(*args) -> None:
        raise RuntimeError("the write failed")
    with pytest.raises(RuntimeError):
        await preview.table_preview(Conn(bound=False), LocalCas("unused"), ref="r", row=ROW, effective="cloud_ok",
                                    viewed=viewed)


async def test_redacted_asks_no_binding_and_records_nothing():
    views: list = []
    conn = Conn(bound=True)
    shown = await answer(conn, views, "redacted")
    assert (shown.withheld, views) == ("redacted", []) and preview._BOUND not in conn.asked


def test_the_binding_query_reads_a_non_terminal_run_its_unrejected_revisions_and_no_lock():
    sql = " ".join(preview._BOUND.split())
    assert "r.status NOT IN ('completed', 'failed', 'cancelled')" in sql
    assert "p.status IN ('draft', 'gated', 'approved')" in sql          # a gated plan is not current yet (§32.15 B.7)
    assert "jsonb_typeof(p.ir -> 'preregistration') = 'object'" in sql   # a JSON null is not a pre-registration
    assert "locked_at IS NOT NULL" in sql and "project_id" not in sql    # any project


async def test_redacted_masks_a_column_any_profile_of_the_blob_flags_even_when_its_own_profile_does_not(monkeypatch):
    # an older profile of the blob (before the phone flag) flags nothing; a newer one flags `amount`: fail closed on the union
    from ds_agents.policy.data_policy import column_alias
    raw = profile(SHA, pii=())

    async def profile_of(conn, cas, *, project_id, sha256):
        return (raw, json.loads(raw)), frozenset({"amount"}), True
    monkeypatch.setattr(preview, "profile_of", profile_of)
    shown = await answer(Conn(bound=False), [], "redacted")
    by_name = {c.name: c for c in shown.columns}
    assert set(by_name) == {"email", column_alias("amount")} and shown.withheld == "redacted"
    hidden = by_name[column_alias("amount")]
    assert hidden.pii and hidden.masked and hidden.numeric is None
    assert "amount" not in shown.model_dump_json().replace(column_alias("amount"), "")


def test_the_binding_query_also_reads_a_run_that_has_not_planned_yet():
    # wave 25b review: from a run's start to its first plan revision past intake (the planner's compile, the T2 plan review)
    # no revision binds the blob yet; a run whose request files name the blob, with only its intake revision, binds it too
    sql = " ".join(preview._BOUND.split())
    assert "jsonb_array_elements(coalesce(r.request -> 'files', '[]'::jsonb))" in sql and "right(f ->> 'ref', 64) = %s" in sql
    assert "approved_by IS DISTINCT FROM 'auto:intake'" in sql
    assert sql.count("r.status NOT IN ('completed', 'failed', 'cancelled')") == 2
