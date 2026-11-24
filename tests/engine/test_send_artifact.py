"""The `send_artifact` handler (docs/contracts/M7.md section 11; O1-SEND; Revision 13's B1; M7-6).

`pg`: the real pump over a clone, the rows and the fixture CAS of `tests/api/test_artifacts.py`'s `World` (the container
view, as the orchestrator runs). One test per refusal, each settled `rejected` with `invalid_state` and no outbox row, and
the happy path: exactly one `tg.document` to the owner's chat."""
from __future__ import annotations

import pytest

from ds_agents.engine import commands, console_commands
from ds_agents.payloads import SendArtifact
from tests.api.test_artifacts import TABLE, World
from tests.engine.test_commands import Env as CommandsEnv

pytestmark = pytest.mark.pg

OWNER = 4242


@pytest.fixture
def world(pg_dsn, tmp_path, monkeypatch):
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DSA_PATHS_VIEW", "container")
    monkeypatch.setattr(commands, "_HANDLERS", dict(commands._HANDLERS))
    w = World(pg_dsn, tmp_path / "home" / "cas")
    w.project("demo")
    try:
        yield w
    finally:
        w.admin.close()


@pytest.fixture
async def env(pg_dsn, world):
    e = CommandsEnv(pg_dsn)
    try:
        yield e
    finally:
        for pump in e.pumps:
            await pump.close()


async def send(env, world: World, ref: str, *, actor: str = f"console:{OWNER}") -> dict:
    run = ref.split("/")[1]
    cid = env.add("send_artifact", SendArtifact(ref="art://" + ref).model_dump(mode="json"), actor=actor, run=run,
                  key=f"api:send-{ref[-12:]}-{actor[-4:]}")
    pump = env.pumps[0] if env.pumps else env.pump()                  # one pump holds the lock per test
    assert await pump.run_once() == 1
    status, result, *_ = env.settled(cid)
    return {"status": status, **result, "id": cid}


def test_the_handler_is_registered_with_its_payload_model():
    assert commands.handler_for("send_artifact") is console_commands.handle_send_artifact
    assert commands._HANDLERS["send_artifact"][1] is SendArtifact


async def test_a_published_report_is_one_tg_document_to_the_owners_chat(env, world):
    run = world.run(1, "demo")
    ref = world.bind(run, "report", b"# Sales\n", "report.md", "text/markdown", published="projects/demo/sales/report.md")
    result = await send(env, world, ref)
    assert (result["status"], result["code"], result["run_id"]) == ("done", "applied", run)
    [(dedupe, kind, _side, _consumer, run_id, payload)] = env.notices()
    assert (dedupe, kind, run_id) == (f"send_artifact:{result['id']}", "tg.document", run)
    assert payload == {"chat_id": OWNER, "published_path": "projects/demo/sales/report.md", "caption": "report",
                       "file_name": "report.md", "media_type": "text/markdown", "as_photo": False}


async def test_a_figure_is_sent_as_a_photo(env, world):
    ref = world.bind(world.run(1, "demo"), "figure", b"\x89PNG", "figure.png", "image/png", published="projects/demo/f.png")
    assert (await send(env, world, ref))["status"] == "done"
    assert [n[5]["as_photo"] for n in env.notices()] == [True]


async def refused(env, world: World, ref: str, reason: str, **kw) -> None:
    result = await send(env, world, ref, **kw)
    assert (result["status"], result["code"]) == ("rejected", "invalid_state") and reason in result["message"]
    assert env.notices() == []


async def test_an_unpublished_artifact_is_refused(env, world):
    await refused(env, world, world.bind(world.run(1, "demo"), "report", b"# x", "report.md"), "not published")


async def test_a_kind_that_is_not_a_deliverable_is_refused(env, world):
    ref = world.bind(world.run(1, "demo"), "choice", b"{}", "method_choice.json", published="projects/demo/c.json")
    await refused(env, world, ref, "is not sent to the chat")


async def test_an_artifact_over_50_mb_is_refused(env, world):
    ref = world.bind(world.run(1, "demo"), "report", b"# x", "report.md", published="projects/demo/r.md")
    world.x("UPDATE core.artifacts SET size_bytes = %s WHERE alias = %s", (console_commands.SEND_MAX_BYTES + 1, "art://" + ref))
    await refused(env, world, ref, "larger than")


async def test_a_local_only_artifact_is_refused(env, world):
    world.project("secret", "local_only")
    ref = world.bind(world.run(1, "secret"), "report", b"# x", "report.md", published="projects/secret/r.md")
    await refused(env, world, ref, "local_only")


async def test_a_project_tightened_to_local_only_after_the_run_is_refused(env, world):
    ref = world.bind(world.run(1, "demo"), "report", b"# x", "report.md", published="projects/demo/r.md")
    world.x("UPDATE core.projects SET data_policy = 'local_only' WHERE id = 'demo'")
    await refused(env, world, ref, "local_only")


async def test_a_notebook_under_redacted_is_refused(env, world):
    ref = world.bind(world.run(1, "demo", "redacted"), "notebook", b"{}", "notebook.ipynb", published="projects/demo/n.ipynb")
    await refused(env, world, ref, "notebook")


async def test_a_flagged_blob_is_refused(env, world):
    world.project("other")
    far = world.run(2, "other")
    world.bind(far, "table", TABLE, "dataset.tabular", "text/csv")
    world.profiled(far, TABLE)                                         # another project's profile flags these bytes
    ref = world.bind(world.run(1, "demo"), "result", TABLE, "result.json", published="projects/demo/result.json")
    await refused(env, world, ref, "stays on the PC")


async def test_a_run_input_is_refused(env, world):
    run = world.run(1, "demo")
    world.bind(run, "customers", b'{"a": 1}', "file.blob", "application/json", step="_run")
    ref = world.bind(run, "result", b'{"a": 1}', "result.json", published="projects/demo/result.json")
    await refused(env, world, ref, "stays on the PC")


async def test_an_unknown_alias_and_an_actor_that_is_not_the_console_are_refused(env, world):
    run = world.run(1, "demo")
    await refused(env, world, f"demo/{run}/analyst.plot/nothing", "No such artifact")
    ref = world.bind(run, "report", b"# x", "report.md", published="projects/demo/r.md")
    await refused(env, world, ref, "Only the console", actor="telegram:4242")
