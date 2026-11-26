"""The data card run end to end (docs/contracts/M4b.md Revision 30 item 1: "UX-6's hermetic test runs it to `completed` with
no gate and no question, on the real gate rules"; M7 section 32.11 UX-6).

`pg`: the real `serve()` stack of tests/engine/test_t1_flow.py over the shipped content tree plus `cookbooks/eda`. A CSV sent
from Telegram with no caption is pinned to `eda.data_card` by the ingest, and the run reaches `completed` with no gate row, no
question row and no model call. The profile and the table preview the real `dsa_kernel.profile` writes on the host are what the
fake sandboxd collects for the one `profiler.profile` step.
"""
from __future__ import annotations

import json
import shutil

from ds_agents.engine.gates import AUTO_APPROVER
from ds_agents.services import profiler as pf
from tests.engine.test_t1_flow import ROOT, Llm, engines_file, kprofile, stack  # noqa: F401  (engines_file, stack: fixtures)
from tests.tools.test_sandbox_tools import IMAGE_DIGEST

CSV = "id,region,amount\n1,north,10.5\n2,south,7.25\n3,north,3.0\n4,south,8.5\n"


def with_eda(home) -> None:
    shutil.copytree(ROOT / "cookbooks" / "eda", home / "cookbooks" / "eda")


async def serve_profile(s, csv: str) -> None:
    """The profile cell's two files, as the real kernel module writes them for this table, in the CAS as sandboxd puts them."""
    src, out, prev = s.home / "profile_in.csv", s.home / "profile_out.json", s.home / "preview_out.json"
    src.write_bytes(csv.encode())
    args = pf.ProfileArgs(dataset="data").model_dump(mode="json")
    kprofile.profile(src, out=out, preview_out=prev, sample_rows=200, args={**args, "image_digest": IMAGE_DIGEST})
    for path, body in (("profile.json", out.read_bytes()), ("table_preview.json", prev.read_bytes())):
        await s.cas.put_bytes(body)
        s.sd.files[path] = body


async def test_a_bare_csv_runs_the_data_card_to_completed_with_no_gate_no_question_and_no_model_call(stack):  # noqa: F811
    s = await stack("real", llm_=Llm([]), edit=with_eda)
    await serve_profile(s, CSV)
    result = await s.ingest("data.csv", CSV, "")
    assert result["status"] == "done", result
    run = result["run_id"]
    assert (await s.until_status(run, "completed"))[1] == "T1"
    assert s.llm.calls == []                                                     # no classification, no model call
    assert await s.sql("SELECT kind, decided_by FROM core.gates WHERE run_id = %s",           # the real rules: auto, no card
                       (run,)) == [("plan", AUTO_APPROVER)]
    assert await s.sql("SELECT id FROM core.questions WHERE run_id = %s", (run,)) == []
    assert json.loads(await s.artifact(run, "eda.data_card.profile", "profile"))["n_rows"] == 4


async def test_under_local_only_with_only_cloud_engines_the_data_card_still_completes_with_no_model_call(stack):  # noqa: F811
    # F6 (the owner's session of 2026-11-26): run ...8V1TD0 failed at intake.t0 with "V015: no local engine for role
    # data.profile_summary"; the test engines are all cloud ones, and the card needs none of them
    s = await stack("real", llm_=Llm([]), edit=with_eda, policy="local_only")
    await serve_profile(s, CSV)
    result = await s.ingest("data.csv", CSV, "")
    assert result["status"] == "done", result
    run = result["run_id"]
    assert (await s.until_status(run, "completed"))[1] == "T1"
    assert s.llm.calls == []
    assert await s.sql("SELECT id FROM core.questions WHERE run_id = %s", (run,)) == []
