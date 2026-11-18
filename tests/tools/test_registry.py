"""The tool registry and the grant check (docs/contracts/M3b.md section 5)."""
from __future__ import annotations

import json
from fnmatch import fnmatchcase
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ConfigDict

from ds_agents.engine import effects
from ds_agents.engine.program import ExternalWrite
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


SECRET = "zq-sentinel-0123456789"                 # synthetic, set in a secret-named variable for the test only


def test_a_secret_written_as_a_top_level_args_key_is_scrubbed_from_the_bad_args_message(impls, monkeypatch):
    """B-89: pydantic's `loc` names an extra key, so a secret written as one reached the `tool.refused` event; the message is
    scrubbed with the environment's secret values and the patterns."""
    monkeypatch.setenv("DSA_TEST_TOKEN", SECRET)
    registry.register(ToolImpl("math.verify", Args, noop))
    s = step(("math.verify", "L0"))
    refusal = check_call(Call(id="c1", tool="math.verify", args={SECRET: 1}), s, CLOUDY, "cloud_ok")
    assert refusal == Refusal("bad_args", "tool math.verify: [redacted:DSA_TEST_TOKEN]: Extra inputs are not permitted")
    refusal = check_call(Call(id="c1", tool="math.verify", args={"sk-" + "A" * 40: 1}), s, CLOUDY, "cloud_ok")
    assert refusal == Refusal("bad_args", "tool math.verify: [redacted:sk]: Extra inputs are not permitted")


def test_the_bad_args_message_is_scrubbed_before_it_is_cut_to_300_characters(impls, monkeypatch):
    monkeypatch.setenv("DSA_TEST_TOKEN", SECRET)
    registry.register(ToolImpl("math.verify", Args, noop))
    key = "k" * 270 + SECRET                        # the secret straddles the raw message's character 300
    refusal = check_call(Call(id="c1", tool="math.verify", args={key: 1}), step(("math.verify", "L0")), CLOUDY, "cloud_ok")
    assert refusal.message == ("tool math.verify: " + "k" * 270 + "[redacted:DSA_TEST_TOKEN]")[:300]
    assert len(refusal.message) == 300 and SECRET[:8] not in refusal.message


# --- M4b: the effects invariant (section 9) and the seam (section 4) ---------------------------------------------------------


@pytest.fixture
def table(monkeypatch):
    """A private effect table, so a test's registrations never leak."""
    private: dict = dict(effects._EFFECTS)
    monkeypatch.setattr(effects, "_EFFECTS", private)
    return private


def test_the_registered_l3_and_l4_implementations_equal_the_effects_kinds(impls, table):
    def l3_l4() -> set[str]:
        return {name for name in registry._IMPLS if registry.declaration(name).level in ("L3", "L4")}

    assert l3_l4() == set(table) == set()                                        # today both are empty
    registry.register(ToolImpl("git.push", Args, noop))
    assert l3_l4() != set(table)                                  # an L3 tool without an effect breaks the invariant
    effects.register_effect("git.push", noop_effect)
    assert l3_l4() == set(table) == {"git.push"}
    impls.pop("report.render", None)          # production_deps registers the real one (M5-5); this test registers its own
    registry.register(ToolImpl("report.render", Args, noop))                     # an L1 tool needs no effect
    assert l3_l4() == set(table)


def test_the_real_registered_l3_and_l4_implementations_equal_the_real_effects_kinds():
    import ds_agents.engine.runtime  # noqa: F401  (imports every tool module, so their registrations count)

    real = {n for n in registry._IMPLS if registry.declaration(n).level in ("L3", "L4")}
    assert real == set(effects._EFFECTS)


async def noop_effect(write):
    return {"done": write.kind}


async def test_effects_register_once_find_and_dispatch(table):
    assert not effects.has("git.push")
    effects.register_effect("git.push", noop_effect)
    assert effects.has("git.push") and not effects.has("git.pull")
    with pytest.raises(ValueError, match="already registered"):
        effects.register_effect("git.push", noop_effect)
    write = ExternalWrite("k" * 64, "git.push", "L3", "gate_x", {})
    assert await effects.dispatch(write) == {"done": "git.push"}


async def test_dispatching_an_unknown_kind_is_refused(table):
    from ds_agents.engine.substrate_reconciler import ExternalWriteRefused

    with pytest.raises(ExternalWriteRefused, match="no effect is registered for sql.write"):
        await effects.dispatch(ExternalWrite("k" * 64, "sql.write", "L3", "gate_x", {}))


def test_v005_admits_the_bare_sandbox_exec_to_the_analyst_and_the_data_engineer_and_still_refuses_an_ungranted_tool():
    """M4b Revision 9: `fnmatchcase("sandbox.exec", "sandbox.exec.*")` is false, so the policy rows name the bare tool too."""
    from tests.plan.test_validator import of, world

    analyst = world().step("demo.analyse", tools=(ToolGrant(name="sandbox.exec", level="L1"),))
    assert of(analyst, "V005") == []
    assert of(analyst.step("demo.analyse", agent="data_engineer"), "V005") == []
    for agent in ("researcher", "reporter", "critic"):                          # no row for them: still refused
        assert [v.step for v in of(analyst.step("demo.analyse", agent=agent), "V005")] == ["demo.analyse"], agent
    ungranted = world().step("demo.analyse", tools=(ToolGrant(name="web.search", level="L2"),), side_effect_max="L2")
    (found,) = of(ungranted, "V005")
    assert found.step == "demo.analyse" and "web.search" in found.message
    agent_tools = load_policy_defaults()["agent_tools"]
    assert "sandbox.exec" in agent_tools["analyst"] and "sandbox.exec" in agent_tools["data_engineer"]


def test_the_seam_fields_default_to_nothing_and_a_tool_attempt_end_carries_its_failure():
    impl = ToolImpl("math.verify", Args, noop)
    assert impl.hooks is None and impl.after is None and impl.prepare is None
    c = registry.ToolCall(ctx=None, args=Args(), call_seq=1)
    assert c.inputs == () and c.hooks is None and c.prepared is None and c.call_key == ""
    c = registry.ToolCall(ctx=None, args=Args(), call_seq=1, inputs=(("data", "a" * 64),), prepared={"kernel": 1},
                          call_key="b" * 64)
    assert c.inputs == (("data", "a" * 64),) and c.prepared == {"kernel": 1} and c.call_key == "b" * 64
    for failure in ("timeout", "oom", "transient", "error"):
        end = registry.ToolAttemptEnd(failure, "why")
        assert isinstance(end, Exception) and (end.failure, end.message, str(end)) == (failure, "why", "why")
