"""Native tool carriage through the real facade and driver (ADR-0014 sections 6, 8 and 9; M3b sections 6.3 and 6.6, Revision 1).

`deps.acomplete` is `llm.acomplete`, the real `AnthropicDriver` sends to `ClaudeFake` (tests/engine/claude_fake.py), which
asserts the Messages API rules on every request. The rig is test_runtime's (`FakeStepContext` on `FakeSubstrate`). No network.
"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from ds_agents import llm
from ds_agents.engine.protocol import NATIVE_PROTOCOL_TEXT, PROTOCOL_TEXT, tool_defs
from ds_agents.engine.runtime import CheckReport, run_step
from ds_agents.engines import registry
from ds_agents.engines.schema import EngineSpec, EnginesSnapshot, ResolvedBinding
from ds_agents.plan.canonical import call_key, jcs
from ds_agents.plan.ir import CheckSpec
from tests.conftest import TEST_CONFIG
from tests.engine.claude_fake import ClaudeFake, text, thinking, tool_use
from tests.engine.test_runtime import KEY, RUN, SECRET, Passthrough, ident, make, mk_step, submit, write  # noqa: F401

MODEL = "claude-sonnet-5-5"


def binding(role: str, carriage: str) -> ResolvedBinding:
    return ResolvedBinding(role=role, tier="strong", primary=EngineSpec(provider="anthropic", model=MODEL), fallbacks=[],
                           on_exhausted="degrade" if role == "util.digest_output" else "raise", retry_on_truncation=True,
                           carriage=carriage)


NATIVE = EnginesSnapshot(profile="test", resolved_at="", roles={
    "specialist.reason": binding("specialist.reason", "native"), "code.write": binding("code.write", "native"),
    "util.digest_output": binding("util.digest_output", "json")})


@pytest.fixture
def claude(tmp_path, monkeypatch):
    """The registry knows an anthropic provider with a price; `ClaudeFake(*replies)` installs a fake behind the real driver."""
    cfg = copy.deepcopy(TEST_CONFIG)
    cfg["providers"]["anthropic"] = {"name": "anthropic", "kind": "anthropic", "native_tools": True,
                                     "base_url": "https://api.anthropic.com", "api_key_env": "ANTHROPIC_API_KEY",
                                     "models_endpoint": False, "known_models": [MODEL], "supports_temperature": False}
    cfg["pricing"]["models"][f"anthropic/{MODEL}"] = {"input_per_mtok": 3.0, "output_per_mtok": 15.0,
                                                      "prices_as_of": "2026-11-11"}
    path = tmp_path / "engines_native.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    registry.load_config_sync([path, tmp_path / "missing.local.json"])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")

    def install(*replies: list[dict]) -> ClaudeFake:
        return ClaudeFake(*replies).install(monkeypatch)
    return install


def wrote(uid: str = "toolu_01", value: str = "hello") -> dict:
    return tool_use(uid, "artifact-write", {"name": "result", "media_type": "text/plain", "text": value})


def submitted(uid: str, value: str = "hello") -> dict:
    return tool_use(uid, "submit", {"outputs": [{"name": "result", "ref": ident(value)}]})


def assert_prefixes(created: list[dict]) -> None:
    """The byte-compare rule over the wire: each request's messages start with the previous request's."""
    for earlier, later in zip(created, created[1:], strict=False):
        n = len(earlier["messages"])
        assert len(later["messages"]) > n and jcs(later["messages"][:n]) == jcs(earlier["messages"])


async def test_native_turns_pair_every_tool_use_with_its_result_and_keep_tools_identical(make, claude):  # noqa: F811
    turns = [[thinking(1), wrote()],
             [thinking(2), text("Reading it back."), tool_use("toolu_02", "artifact-read", {"ref": ident("hello")}),
              tool_use("toolu_03", "ghost-tool", {})],
             [thinking(3), tool_use("toolu_04", "submit", {"outputs": []})],                    # fails: the output is missing
             [thinking(4), submitted("toolu_05")]]
    fake = claude(*copy.deepcopy(turns))
    rig = make(engines=NATIVE)
    result = await rig.go(llm.acomplete, egress_filter=Passthrough())
    assert result.status == "succeeded" and [o.name for o in result.outputs] == ["result"]
    sent = fake.created
    assert len(sent) == 4
    defs = tool_defs(rig.step)
    assert all(kw["tools"] == defs for kw in sent) and [d["name"] for d in defs][-1] == "submit"
    assert NATIVE_PROTOCOL_TEXT.strip() in sent[0]["system"] and PROTOCOL_TEXT.strip() not in sent[0]["system"]
    assert "# Tools" in sent[0]["system"]
    assert_prefixes(sent)
    first = sent[1]["messages"]
    assert first[-2] == {"role": "assistant", "content": turns[0]}                             # thinking and tool_use verbatim
    (r1,) = first[-1]["content"]
    assert r1["type"] == "tool_result" and r1["tool_use_id"] == "toolu_01" and r1["is_error"] is False
    assert r1["content"].startswith('<result id="c1" tool="artifact.write" status="ok"')
    r2, r3 = sent[2]["messages"][-1]["content"]
    assert (r2["tool_use_id"], r2["is_error"], r3["tool_use_id"], r3["is_error"]) == ("toolu_02", False, "toolu_03", True)
    assert 'tool="artifact.read" status="ok"' in r2["content"] and 'tool="ghost.tool" status="refused"' in r3["content"]
    (report,) = sent[3]["messages"][-1]["content"]
    assert report == {"type": "tool_result", "tool_use_id": "toolu_04", "is_error": True,
                      "content": "Submit rejected:\n- output result: missing from the submit"}
    body = json.loads(rig.sub.journal[call_key(run_id=RUN, step_key=KEY, attempt=1, call_seq=1)].request)
    assert body["tools"] == defs                                                               # the request digest covers them
    refused = rig.kinds("tool.refused")
    assert [d["tool"] for d in refused] == ["ghost.tool"]


async def test_a_json_text_act_then_a_native_submit_is_a_valid_mixed_history(make, claude):  # noqa: F811
    fake = claude([thinking(1), text(write())], [thinking(2), submitted("toolu_01")])
    rig = make(engines=NATIVE)
    result = await rig.go(llm.acomplete, egress_filter=Passthrough())
    assert result.status == "succeeded"
    second = fake.created[1]["messages"]
    assert second[-2]["content"] == [thinking(1), text(write())]
    assert isinstance(second[-1]["content"], str) and second[-1]["content"].startswith("<tool_results><result id=\"w1\"")
    assert_prefixes(fake.created)


async def test_a_tool_use_the_scrubber_altered_is_turn_not_replayable_and_leaves_no_dangling_tool_use(make, claude):  # noqa: F811
    fake = claude([thinking(1), wrote(), tool_use("toolu_02", "artifact-read", {"ref": "art://demo/" + SECRET})],
                  [thinking(2), submitted("toolu_03")])
    rig = make(engines=NATIVE)
    result = await rig.go(llm.acomplete, egress_filter=Passthrough())
    assert result.status == "succeeded"                         # the write of the turn that was not appended still counts
    second = fake.created[1]["messages"]
    assert [m["role"] for m in second] == ["user", "user"]       # contract, then the progress digest: no reply, no results
    assert "turn_not_replayable" in second[1]["content"]
    await rig.flush(result)
    assert [d["reason"] for d in rig.kinds("step.continued")] == ["turn_not_replayable"]
    assert [d for d in rig.kinds("service.degraded") if d["reason"] == "turn_not_replayable"]
    assert SECRET not in json.dumps(fake.created)


async def test_a_crash_after_the_last_commit_redrives_from_the_journal_with_no_driver_call_and_no_new_charge(make, claude):  # noqa: F811
    turns = [[thinking(1), wrote()], [thinking(2), tool_use("toolu_02", "submit", {"outputs": []})],
             [thinking(3), submitted("toolu_03")]]
    fake = claude(*turns)
    rig = make(mk_step(checks=(CheckSpec(id="stat.ok"),)), engines=NATIVE)

    class Checks:
        """The worker dies after the final turn is journaled `ok`, while the checks run."""

        def __init__(self, crash: bool) -> None:
            self.crash = crash

        def known(self, check_id: str) -> bool:
            return True

        async def run(self, spec, *, ctx, outputs, **_):
            if self.crash:
                rig.sub.crash()
                raise asyncio.CancelledError
            return CheckReport(spec.id, ok=True)

    ctx = rig.ctx()
    task = asyncio.create_task(run_step(ctx, rig.deps(llm.acomplete, egress_filter=Passthrough(), checks=Checks(True))))
    await asyncio.wait([task])
    assert task.cancelled() and len(fake.created) == 3
    journal = {k: (v.status, v.request_sha256) for k, v in rig.sub.journal.items()}
    assert all(status == "ok" for status, _ in journal.values())
    charges = list(rig.ledger.log)
    again = claude()                                            # no scripted reply: any request fails the test
    result = await run_step(ctx.redrive(), rig.deps(llm.acomplete, egress_filter=Passthrough(), checks=Checks(False)))
    assert result.status == "succeeded", result
    assert again.created == []                                  # zero driver calls
    assert {k: (v.status, v.request_sha256) for k, v in rig.sub.journal.items()} == journal       # the same digests
    assert all(v.issue_count == 1 for v in rig.sub.journal.values())
    assert rig.ledger.log == charges                            # nothing reserved or committed again
