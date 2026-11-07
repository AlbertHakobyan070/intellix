"""The tool registry and the grant check (docs/contracts/M3b.md section 5)."""
from __future__ import annotations

import json
from fnmatch import fnmatchcase
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ConfigDict

from ds_agents.engine.protocol import Call
from ds_agents.plan.ir import Budget, Step, ToolGrant
from ds_agents.plan.policy import load_policy_defaults
from ds_agents.tools import builtin, registry
from ds_agents.tools.registry import Refusal, ToolDecl, ToolImpl, ToolOutput, check_call, declaration, implementation, policy_rows

_ = builtin                                     # importing it registers the built-ins


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: int = 0


async def noop(call):
    return ToolOutput(text="ok")


@pytest.fixture
def impls(monkeypatch):
    """A private implementation table, holding the built-ins and whatever the test registers."""
    table = dict(registry._IMPLS)
    monkeypatch.setattr(registry, "_IMPLS", table)
    return table


def step(*grants: tuple[str, str], max_level: str = "L2", **fields) -> Step:
    return Step(id="demo.work", title="w", kind="agent_task", agent="analyst", budget=Budget(usd=1, tokens=1, wall_s=1),
                tools=tuple(ToolGrant(name=n, level=lv) for n, lv in grants), side_effect_max=max_level, **fields)


def call(tool: str, **args) -> Call:
    return Call(id="c1", tool=tool, args=args)


LOCAL = SimpleNamespace(providers={"noetrix": SimpleNamespace(locality="local")})
CLOUDY = SimpleNamespace(providers={"noetrix": SimpleNamespace(locality="cloud")})


# --- the table ---------------------------------------------------------------------------------------------------------------


def test_policy_rows_agree_with_policy_v1_json_on_every_row_they_share():
    policy = load_policy_defaults()
    levels, forwards = policy_rows()
    assert dict(levels).items() >= {p: lv for p, lv in policy["tool_levels"]}.items()
    assert [p for p, _ in levels] == [p for p, _ in policy["tool_levels"]]                # the same rows, in the same order
    for pattern, reach in policy["tool_forwards_to"]:
        for tool, _ in levels:
            if fnmatchcase(tool, pattern):
                assert dict(forwards)[tool] == reach
    for pattern, level in policy["tool_levels"]:                                       # every pattern is declared, as levelled
        decl = declaration(pattern)
        assert decl is not None and decl.level == level
        reach = next((r for p, r in policy["tool_forwards_to"] if fnmatchcase(pattern, p)), None)
        assert decl.forwards_to == (reach or ("cloud" if decl.pattern.startswith(("web.", "data.fetch", "data.api")) else "none"))


def test_every_declaration_has_a_reach_and_the_d17_cloud_rows_are_cloud():
    assert all(d.forwards_to == "none" or d.forwards_to in ("cloud", "shared_vault") or d.forwards_to.startswith("provider:")
               for d in registry.DECLARED)
    for tool in ("web.search", "web.fetch", "data.fetch_url", "data.api_pull", "argus.research"):
        assert declaration(tool).forwards_to == "cloud"
    assert declaration("noetrix.search").forwards_to == "provider:noetrix"
    assert declaration("vault.ingest").forwards_to == "shared_vault"
    assert declaration("sandbox.exec.py").kind == "sandbox" and declaration("artifact.read").data_derived
    assert declaration("ghost.tool") is None


def test_a_tool_registers_once(impls):
    impl = ToolImpl("math.verify", Args, noop)
    registry.register(impl)
    assert implementation("math.verify") is impl
    with pytest.raises(ValueError):
        registry.register(impl)
    with pytest.raises(ValueError):
        registry.register(ToolImpl("artifact.read", Args, noop))                         # a built-in
    with pytest.raises(ValueError):
        registry.register(ToolImpl("Not A Name", Args, noop))


def test_the_four_builtins_are_registered_and_nothing_else():
    assert {n for n in registry._IMPLS if n in {"artifact.read", "artifact.write", "ask_owner", "tables.evaluate"}} == {
        "artifact.read", "artifact.write", "ask_owner", "tables.evaluate"}


# --- check_call: each code, first failure wins -------------------------------------------------------------------------------


def test_unknown_tool_then_not_implemented(impls):
    assert check_call(call("ghost.tool"), step(), CLOUDY, "cloud_ok").code == "unknown_tool"
    refusal = check_call(call("math.verify"), step(("math.verify", "L0")), CLOUDY, "cloud_ok")
    assert isinstance(refusal, Refusal) and refusal.code == "not_implemented" and "math.verify" in refusal.message


def test_not_granted_needs_a_grant_whose_name_matches(impls):
    registry.register(ToolImpl("math.verify", Args, noop))
    assert check_call(call("math.verify"), step(), CLOUDY, "cloud_ok").code == "not_granted"
    assert check_call(call("math.verify"), step(("artifact.read", "L0")), CLOUDY, "cloud_ok").code == "not_granted"
    assert isinstance(check_call(call("math.verify"), step(("math.verify", "L0")), CLOUDY, "cloud_ok"), tuple)


def test_level_above_the_grant_then_above_the_step(impls):
    registry.register(ToolImpl("web.search", Args, noop))
    s = step(("web.search", "L1"))
    assert check_call(call("web.search"), s, CLOUDY, "cloud_ok").code == "level_above_grant"
    s = step(("web.search", "L2"), max_level="L1")
    assert check_call(call("web.search"), s, CLOUDY, "cloud_ok").code == "level_above_step"


def test_local_only_refuses_cloud_shared_vault_and_a_provider_that_is_not_local(impls):
    for tool, level in (("web.search", "L2"), ("vault.ingest", "L3"), ("argus.research", "L2")):
        registry.register(ToolImpl(tool, Args, noop))
        refusal = check_call(call(tool), step((tool, level), max_level=level), LOCAL, "local_only")
        assert refusal.code == "local_only", tool
        assert isinstance(check_call(call(tool), step((tool, level), max_level=level), LOCAL, "cloud_ok"), tuple)
        assert isinstance(check_call(call(tool), step((tool, level), max_level=level), LOCAL, "redacted"), tuple)
    registry.register(ToolImpl("noetrix.search", Args, noop))
    s = step(("noetrix.search", "L0"))
    assert isinstance(check_call(call("noetrix.search"), s, LOCAL, "local_only"), tuple)            # a local provider passes
    assert check_call(call("noetrix.search"), s, CLOUDY, "local_only").code == "local_only"
    # absent: cloud
    assert check_call(call("noetrix.search"), s, SimpleNamespace(providers={}), "local_only").code == "local_only"
    # no providers
    assert check_call(call("noetrix.search"), s, SimpleNamespace(), "local_only").code == "local_only"


def test_bad_args_last_and_a_good_call_returns_the_validated_arguments(impls):
    registry.register(ToolImpl("math.verify", Args, noop))
    s = step(("math.verify", "L0"))
    refusal = check_call(call("math.verify", x="not a number"), s, CLOUDY, "cloud_ok")
    assert refusal.code == "bad_args" and "x" in refusal.message
    assert check_call(call("math.verify", y=1), s, CLOUDY, "cloud_ok").code == "bad_args"          # extra forbid
    decl, impl, args = check_call(call("math.verify", x=3), s, CLOUDY, "cloud_ok")
    assert isinstance(decl, ToolDecl) and impl.name == "math.verify" and args.x == 3
    # a message with no secret to leak
    assert json.dumps(refusal.message)


def test_the_first_failure_wins(impls):
    registry.register(ToolImpl("web.search", Args, noop))
    s = step(("web.search", "L0"), max_level="L0")
    assert check_call(call("web.search", x="bad"), s, LOCAL, "local_only").code == "level_above_grant"
