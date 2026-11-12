"""A Claude-shaped fake behind the real `AnthropicDriver` (ADR-0014 section 9): scripted SDK `Message` replies through the
`FakeAPI` / `_client` seam of tests/test_anthropic_driver.py, so a turn goes through the real facade, its validate hook and
`parse_action`.

On every request it asserts the documented rules of the Messages API that native tool carriage relies on:
- every tool name matches `^[a-zA-Z0-9_-]{1,128}$`, and no `strict`, `tool_choice` or `thinking` is sent;
- `tools` is identical on every request (the API's thinking prefix check covers it);
- every assistant `tool_use` is followed immediately by a user message whose content starts with `tool_result` blocks carrying
  the same ids, in order;
- every thinking block sent back equals, byte for byte, one this fake issued.
"""
from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any

from anthropic.types import Message

from ds_agents import llm
from ds_agents.plan.canonical import jcs
from tests.test_anthropic_driver import FakeAPI, sdk

TOOL_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
USAGE = {"input_tokens": 4, "output_tokens": 157, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 2000,
         "output_tokens_details": {"thinking_tokens": 42}}


def thinking(n: int) -> dict:
    return {"type": "thinking", "thinking": f"step {n}: what to do next", "signature": f"SIG-{n}=="}


def tool_use(uid: str, name: str, input: dict) -> dict:
    return {"type": "tool_use", "id": uid, "name": name, "input": input, "caller": {"type": "direct"}}


def text(value: str | dict) -> dict:
    return {"type": "text", "text": value if isinstance(value, str) else json.dumps(value)}


class ClaudeFake(FakeAPI):
    """`replies` are lists of content blocks, served in order; `stop_reason` is `tool_use` when a reply has a tool_use block."""

    def __init__(self, *replies: list[dict]) -> None:
        super().__init__(None)
        self.script = list(replies)
        self.issued: set[bytes] = set()
        self.tools: list[dict] | None = None
        raw = self.with_raw_response

        def create(**kw: Any) -> Any:
            self.check(kw)
            assert self.script, "the fake has no scripted reply left: the request would reach a provider"
            blocks = self.script.pop(0)
            self.issued.update(jcs(b) for b in blocks if b["type"] in ("thinking", "redacted_thinking"))
            stop = "tool_use" if any(b["type"] == "tool_use" for b in blocks) else "end_turn"
            self.msg = sdk(Message, blocks, stop, usage=USAGE)
            return raw.create(**kw)
        self.with_raw_response = SimpleNamespace(create=create)

    def install(self, monkeypatch: Any) -> ClaudeFake:
        drv = llm._DRIVERS["anthropic"]
        client = SimpleNamespace(messages=self, beta=SimpleNamespace(messages=self))
        monkeypatch.setattr(drv, "_client", lambda provider: client)
        return self

    def check(self, kw: dict) -> None:
        assert "tool_choice" not in kw and "thinking" not in kw
        tools = kw.get("tools")
        if tools is not None:
            for t in tools:
                assert TOOL_NAME.fullmatch(t["name"]) and "strict" not in t, t["name"]
            if self.tools is None:
                self.tools = tools
            assert jcs(tools) == jcs(self.tools), "tools changed between turns"
        messages = kw["messages"]
        for i, m in enumerate(messages):
            content = m["content"]
            if isinstance(content, str):
                continue
            for b in content:
                if b.get("type") in ("thinking", "redacted_thinking"):
                    assert jcs(b) in self.issued, "a thinking block was not sent back verbatim"
            ids = [b["id"] for b in content if b.get("type") == "tool_use"]
            if m["role"] == "assistant" and ids:
                answer = messages[i + 1]
                assert answer["role"] == "user" and isinstance(answer["content"], list), "a tool_use is left without its result"
                head = answer["content"][:len(ids)]
                assert [b.get("type") for b in head] == ["tool_result"] * len(ids)
                assert [b["tool_use_id"] for b in head] == ids, "tool_result ids are not the tool_use ids, in order"
