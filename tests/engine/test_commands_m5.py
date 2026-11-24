"""M5-11: `start_run` copies `StartRun.files` and refuses another project's file; `ingest` forces the tier of a `/plan ` caption
(docs/contracts/M5b.md §4, Revisions 5 to 7; the M5-11 row). The pump runs on the throwaway PostgreSQL (`pg`, test_commands.py's
`Env`); the ingest handler over test_ingest.py's recorded `create_run`."""
from __future__ import annotations

import json

from ds_agents.agents.intake import IntakeProgram
from ds_agents.payloads import RunFile, RunRequest, StartRun
from tests.agents.test_intake import StubCtx, snap
from tests.agents.test_intake_t1 import HYP, Fake, Recorder, catalogue, classify_reply, support, tree  # noqa: F401
from tests.engine.support import MemoryBlobs
from tests.engine.test_commands import REPLY, env  # noqa: F401  (env is a fixture)
from tests.engine.test_ingest import SHA, FakeCas, apply, created, home, payload, put_drop, registry, roomy_disk  # noqa: F401
from tests.plan.test_compiler import SNAPSHOT

FILE = {"ref": f"art://chat/sha256/{'d' * 64}", "file_name": "events.csv", "media_type": "text/csv", "size_bytes": 12}


def request_of(e, run):
    return e.sql("SELECT request FROM core.runs WHERE id = %s", (run,))[0][0]


async def test_a_start_run_with_one_file_gives_a_request_with_it_and_intake_one_run_input(env, catalogue, monkeypatch):  # noqa: F811
    cid = env.add("start_run", {"text": "compare the groups", "files": [FILE], "reply_to": REPLY}, key="tg:42:1")
    assert await env.pump().run_once() == 1
    (status, result, *_), = [env.settled(cid)]
    assert status == "done" and result["ok"], result
    stored = request_of(env, result["run_id"])
    assert stored["files"] == [FILE]

    async def resolve(cfg, profile):
        return SNAPSHOT
    from ds_agents.agents import intake
    monkeypatch.setattr(intake.registry, "resolve_snapshot", resolve)
    monkeypatch.setattr(intake.registry, "current_config", lambda: None)
    program = IntakeProgram(acomplete=Fake(classify=[classify_reply(HYP, params={HYP: {"rows": 5, "paired": True}})]),
                            t1=support(catalogue))
    blobs = MemoryBlobs()
    first = snap(request=stored, tier="T0", project_id="chat", run_id=result["run_id"])
    boot = await program.bootstrap(first, blobs)
    from dataclasses import replace
    ctx = StubCtx(replace(first, engines_snapshot=boot.engines_snapshot, revision=boot.revision), blobs)
    outcome = await program.run_step(ctx)
    recorder = await Recorder(monkeypatch).run(outcome)
    assert len(recorder.plan.inputs) == 1 and recorder.plan.inputs[0].sha256 == "d" * 64
    assert [c[1] for c in recorder.of("register") if "/_run/" in c[1]] == [f"art://chat/{result['run_id']}/_run/events"]


async def test_a_start_run_without_files_gives_the_request_as_before_and_its_payload_dumps_as_before(env):  # noqa: F811
    cid = env.add("start_run", {"text": "what is a p-value?", "reply_to": REPLY}, key="tg:42:2")
    assert await env.pump().run_once() == 1
    result = env.settled(cid)[1]
    before = RunRequest(text="what is a p-value?", reply_to=REPLY, actor="telegram:42", command_id=cid)
    stored = request_of(env, result["run_id"])
    assert json.dumps(stored, sort_keys=True) == json.dumps(before.model_dump(mode="json", exclude_none=True), sort_keys=True)
    assert "files" not in StartRun.model_validate({"text": "x"}).model_dump(mode="json")   # the payload hashes as before


async def test_a_start_run_naming_another_projects_file_creates_no_run_and_answers_invalid_payload(env):  # noqa: F811
    # the contract's literal case: one-letter ids do not even validate, so the pump's validation names the path
    cid = env.add("start_run", {"text": "use it", "project_id": "b", "files": [{**FILE, "ref": f"art://a/sha256/{'e' * 64}"}]},
                  key="tg:42:3")
    # a valid project that names another project's file: the handler's own refusal
    env.sql("INSERT INTO core.projects (id, title) VALUES ('bb', 'B') ON CONFLICT (id) DO NOTHING")
    own, other = {**FILE, "ref": f"art://bb/sha256/{'f' * 64}"}, {**FILE, "ref": f"art://aa/sha256/{'e' * 64}"}
    cid2 = env.add("start_run", {"text": "use it", "project_id": "bb", "files": [own, other]}, key="tg:42:4")
    assert await env.pump().run_once() == 2
    for command, path, value in ((cid, "files.0.ref", "art://a"), (cid2, "files.1.ref", "art://aa")):
        status, result, *_ = env.settled(command)
        assert status == "rejected" and result["code"] == "invalid_payload", result
        assert path in result["message"] and value not in result["message"]
    assert env.sql("SELECT count(*) FROM core.runs")[0][0] == 0


async def test_an_ingest_with_tier_t2_starts_a_forced_t2_run(registry, home, tmp_path, created):  # noqa: F811
    put_drop(home)
    applied = await apply(payload(home, tier="T2"), FakeCas(tmp_path, result=(SHA, 12)))
    assert applied.result.ok
    (kw,) = created
    assert kw["tier"] == "T2" and kw["request"].tier_forced == "T2"


async def test_an_ingest_without_tier_is_unchanged(registry, home, tmp_path, created):  # noqa: F811
    put_drop(home)
    applied = await apply(payload(home), FakeCas(tmp_path, result=(SHA, 12)))
    assert applied.result.ok
    (kw,) = created
    assert kw["tier"] == "T0" and kw["request"].tier_forced is None
    assert kw["request"].files == (RunFile(ref=f"art://chat/sha256/{SHA}", file_name="sales.csv", media_type="text/csv",
                                           size_bytes=12),)
