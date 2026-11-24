"""M5-2 ruling 15 (docs/contracts/M5a.md, Revision 16): `repro.seeded` reads the attempt's tool results through the
`tool_results` keyword; None means not wired, a tool step has none, and the check never quotes tool text."""
from __future__ import annotations

from tests.checks.support import Fixture, leaks, make_plan, make_step, plain

NOTE = "<note>unseeded generator: use DSA_RNG</note>"            # tools/sandbox_tools.py's note (M4b 5.2)
NOT_WIRED = "repro.seeded: the attempt's tool results are not available"
TOOL_STEP = "repro.seeded: a tool step has no attempt tool results"


def fixture(kind: str = "agent_task") -> Fixture:
    step = make_step("ab.analyze", kind=kind, tool="profiler.profile" if kind == "tool" else None)
    return Fixture(make_plan([step]), "ab.analyze")


async def test_tool_results_not_wired_is_error_with_the_fixed_message():
    result = await fixture().run("repro.seeded", tool_results=None)
    assert (result.check_id, result.status, result.message) == ("repro.seeded", "error", NOT_WIRED)
    assert result.details["reason"] == "tool_results_unavailable"


async def test_no_ok_tool_call_passes():
    result = await fixture().run("repro.seeded", tool_results=())
    assert result.status == "pass" and plain(result.details) == {}


async def test_a_tool_step_is_error_whatever_tool_results_holds():
    fx = fixture("tool")
    noted = fx.blobs.put(NOTE)
    for tool_results in (None, (), (("sandbox.exec", noted),)):
        result = await fx.run("repro.seeded", tool_results=tool_results)
        assert (result.status, result.message, result.details["reason"]) == ("error", TOOL_STEP, "tool_step"), tool_results


async def test_a_sandbox_exec_text_with_the_note_warns_with_a_count_and_no_tool_text():
    fx = fixture()
    clean = fx.blobs.put("ran ZQX-SENTINEL-41 alice@example.com 7319.8642")
    noted = fx.blobs.put(f"x = ZQX-SENTINEL-41 alice@example.com 7319.8642\n{NOTE}")
    read = fx.blobs.put(NOTE)                                    # a note in another tool's text is not a sandbox.exec result
    calls = (("sandbox.exec", clean), ("artifact.read", read), ("sandbox.exec", noted), ("sandbox.exec", noted))
    result = await fx.run("repro.seeded", tool_results=calls)
    assert result.status == "warn"
    assert result.message == "2 sandbox.exec results hold the unseeded-generator note: seed every generator with DSA_RNG"
    assert plain(result.details) == {"sha256": [noted, noted]}          # call order, each result once
    assert NOTE not in result.message and leaks(result) == []


def test_the_note_is_the_tools_own():
    from ds_agents.checks.repro import NOTE as CHECKED
    from ds_agents.tools.sandbox_tools import _RNG_NOTE

    assert CHECKED == NOTE.encode("utf-8") == f"<note>{_RNG_NOTE}</note>".encode()   # a copy: it must not drift


async def test_the_same_inputs_give_the_same_bytes():
    fx = fixture()
    noted = fx.blobs.put(NOTE)
    first = await fx.run("repro.seeded", tool_results=(("sandbox.exec", noted),))
    assert first == await fx.run("repro.seeded", tool_results=(("sandbox.exec", noted),))
