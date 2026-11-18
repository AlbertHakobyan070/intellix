"""M5-5 acceptance for `agents/reporter.py` (docs/contracts/M5a.md 8.2 as Revision 17 amends it: rulings 6, 7, 21, 22 and 25).

Hermetic: the runtime test rig of tests/engine/test_runtime.py (`make`, a scripted model, in-memory blobs), no network, no
database. Every test isolates the tool table (ruling 7) and registers `report.render` through `reporter.register()`.
"""
from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import importlib
import json
import re
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from ds_agents.agents import reporter
from ds_agents.engine import orchestrator
from ds_agents.engine.protocol import Call
from ds_agents.plan.ir import ArtifactContract, Hypothesis, InputBinding, Preregistration, RunInput, ToolGrant
from ds_agents.tools import registry
from ds_agents.tools.builtin import ToolError, WriteArgs
from tests.engine.support import MemoryBlobs
from tests.engine.test_runtime import (  # noqa: F401 - `make` is the rig's fixture
    ENGINES,
    GRANTS,
    PROJECT,
    RESULT,
    RUN,
    SID,
    Fake,
    Passthrough,
    act,
    make,
    mk_step,
    plan_of,
    results,
)

REPORT = ArtifactContract(name="report", kind="report.md")
ALIAS = f"art://{PROJECT}/{RUN}/{SID}/report"
FIG = f"art://{PROJECT}/{RUN}/_run/fig"
OTHER = "other links, images or raw HTML: {} (not allowed: remove them)"
SECRET = "abcdefgh12345678"


@pytest.fixture(autouse=True)
def tool_table(monkeypatch):
    """Ruling 7: a tool table of this test's own, holding `report.render` registered through `register()`."""
    monkeypatch.setattr(registry, "_IMPLS", dict(registry._IMPLS))
    registry._IMPLS.pop("report.render", None)
    reporter.register()


def report_step(*outputs: ArtifactContract, figure: bool = False) -> Any:
    return mk_step(agent="reporter", outputs=outputs or (REPORT, RESULT),
                   tools=(ToolGrant(name="report.render", level="L1"), *GRANTS),
                   inputs=(InputBinding(name="fig", source="run.fig"),) if figure else ())


def rig_of(make, *outputs: ArtifactContract, figure: bool = False, prereg: Preregistration | None = None,  # noqa: F811
           request: dict | None = None, kind: str = "figure.png"):
    step = report_step(*outputs, figure=figure)
    inputs = (RunInput(name="fig", kind=kind, sha256="a" * 64, alias=FIG),) if figure else ()
    rig = make(step, plan=plan_of(step, inputs=inputs, prereg=prereg))
    (rig.tmp / "charters" / "reporter.md").write_text("You are the reporter.", encoding="utf-8")
    if request is not None:
        rig.run = dataclasses.replace(rig.run, request=request)
    return rig


async def render(rig, markdown: str, name: str = "report", **ctx_kw: Any):
    """`report.render` run as the runtime runs it: the arguments validated by the registered model, then `run`."""
    impl = registry.implementation("report.render")
    args = impl.args_model.model_validate({"name": name, "markdown": markdown})
    return await impl.run(registry.ToolCall(ctx=rig.ctx(**ctx_kw), args=args, call_seq=1))


async def lines(rig, markdown: str, **ctx_kw: Any) -> list[str]:
    return (await render(rig, markdown, **ctx_kw)).text.split("\n")


class Scripted(Fake):
    """`Fake` whose turn may be a function of the messages sent, so a reply can use the tool's answer."""

    async def __call__(self, role, messages, **kw):
        if self.turns and callable(self.turns[0]):
            self.turns[0] = self.turns[0](messages)
        return await super().__call__(role, messages, **kw)


# --- ruling 6: the refusal ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["scratch_notes", "result", "nowhere"])
async def test_a_name_that_is_not_a_declared_report_md_output_is_refused_and_nothing_is_written(make, name):  # noqa: F811
    rig = rig_of(make, ArtifactContract(name="report", kind="report.md"), ArtifactContract(name="appendix", kind="report.md"),
                 RESULT)
    before = dict(rig.blobs.blobs)
    with pytest.raises(ToolError) as err:
        await render(rig, "text", name=name)
    assert str(err.value) == f"{name} is not a report.md output of step {SID} (appendix, report)"
    assert rig.blobs.blobs == before


async def test_the_refusal_names_none_when_the_step_declares_no_report(make):  # noqa: F811
    rig = rig_of(make, RESULT)
    with pytest.raises(ToolError, match=rf"^result is not a report\.md output of step {SID} \(none\)$"):
        await render(rig, "text", name="result")


def test_check_call_refuses_a_lone_surrogate_with_bad_args_and_an_extra_key_too():
    step = report_step()
    # `Call` is a Frozen too and refuses the surrogate first (a ProtocolError in the loop): built unvalidated to reach check_call
    lone = Call.model_construct(id="c1", tool="report.render", args={"name": "report", "markdown": f"a {chr(0xD800)} b"})
    refusal = registry.check_call(lone, step, ENGINES, "cloud_ok")
    assert isinstance(refusal, registry.Refusal) and refusal.code == "bad_args" and "surrogate" in refusal.message
    for args in ({"name": "report", "markdown": "x", "media_type": "text/html"}, {"name": "report", "markdown": ""},
                 {"name": "Report", "markdown": "x"}, {"name": "report", "markdown": "x" * 200_001}):
        refusal = registry.check_call(Call(id="c1", tool="report.render", args=args), step, ENGINES, "cloud_ok")
        assert isinstance(refusal, registry.Refusal) and refusal.code == "bad_args"
    decomposed = Call.model_construct(id="c1", tool="report.render", args={"name": "report", "markdown": "e" + chr(0x301)})
    ok = registry.check_call(decomposed, step, ENGINES, "cloud_ok")
    assert ok[2].markdown == chr(0xE9)                                # Frozen: NFC


def test_the_declaration_stays_l1_and_not_data_derived():
    decl = registry.declaration("report.render")
    assert (decl.level, decl.data_derived, decl.forwards_to) == ("L1", False, "none")


# --- ruling 6: the write is artifact.write's ------------------------------------------------------------------------------------


async def test_the_output_is_artifact_writes_for_the_same_bytes_with_the_answer_appended(make):  # noqa: F811
    rig = rig_of(make)
    text = "## Result\n\nThe effect was 0.69[^g].\n"
    out = await render(rig, text)
    write = registry.implementation("artifact.write")
    same = await write.run(registry.ToolCall(ctx=rig.ctx(), args=WriteArgs(name="report", media_type="text/markdown", text=text),
                                             call_seq=1))
    sha = hashlib.sha256(text.encode()).hexdigest()
    assert out.text.split("\n")[0] == same.text == (
        f"wrote report: {ALIAS} (identity art://{PROJECT}/sha256/{sha}, sha256 {sha}, {len(text.encode())} bytes)")
    assert out.data == same.data and out.written == same.written and out.warnings == ()
    assert out.data["media_type"] == "text/markdown" and out.data["size"] == len(text.encode())
    assert rig.blobs.blobs[sha] == text.encode()
    assert out.text.split("\n")[1:] == ["anchors: g", "figures: none", OTHER.format(0), "numbers: 1, without an anchor: 0"]


async def test_a_missing_artifact_write_is_a_runtime_error_never_a_fallback(make):  # noqa: F811
    rig = rig_of(make)
    registry._IMPLS.pop("artifact.write")
    with pytest.raises(RuntimeError, match="artifact.write"):
        await render(rig, "text")
    assert not any(b == b"text" for b in rig.blobs.blobs.values())


async def test_the_finish_registers_the_report_as_markdown_and_a_reporter_that_submits_the_answers_alias_is_bound(make):  # noqa: F811
    rig = rig_of(make, REPORT)
    text = "## Result\n\nThe effect was 0.69[^g] − café.\n"

    def submit(messages):
        answer = results(messages[-1]["content"])[0]["body"]
        alias = re.search(r"^wrote report: (\S+) ", answer, re.M).group(1)     # the first line of the tool's answer
        assert "\nanchors: g\nfigures: none\n" in answer
        return {"type": "submit", "outputs": [{"name": "report", "ref": alias}]}

    fake = Scripted(act(("r1", "report.render", {"name": "report", "markdown": text})), submit)
    result = await rig.go(fake, egress_filter=Passthrough())
    assert result.status == "succeeded", result
    sha = hashlib.sha256(text.encode()).hexdigest()
    assert [(o.name, o.alias, o.sha256) for o in result.outputs] == [("report", ALIAS, sha)]
    await rig.flush(result)
    mine = [r for r in rig.registered if r["alias"] == ALIAS]
    assert [(r["kind"], r["media_type"], r["size_bytes"], r["sha256"]) for r in mine] == [
        ("report.md", "text/markdown", len(text.encode()), sha)]
    system = fake.turn_calls[0].messages[0]["content"]               # the charter, and the # Tools line with RenderArgs's schema
    assert "You are the reporter." in system
    assert "- report.render (granted up to L1): " + json.dumps(reporter.RenderArgs.model_json_schema(), sort_keys=True) in system


# --- ruling 6: the answer -------------------------------------------------------------------------------------------------------


async def test_a_number_with_no_anchor_is_named_by_its_line_and_an_anchored_one_is_not(make):  # noqa: F811
    rig = rig_of(make)
    text = "## Result\n\nThe effect was 0.69[^g].\n\nThe sample held 24,000 users.\nIt ran 14 days[^d] and 3 weeks.\n"
    assert (await lines(rig, text))[1:] == [
        "anchors: g, d", "figures: none", OTHER.format(0), "numbers: 4, without an anchor: 2", "line 5: 24,000", "line 6: 3"]


async def test_a_number_taken_from_the_request_is_named(make):  # noqa: F811
    rig = rig_of(make, request={"text": "Last quarter's lift was 12%; did exp_42 beat it?"})
    assert (await lines(rig, "The lift was 12%."))[4:] == ["numbers: 1, without an anchor: 1", "line 1: 12%"]


async def test_the_golden_interval_sentence_names_no_line_and_an_unanchored_lift_names_one(make):  # noqa: F811
    rig = rig_of(make)
    golden = await lines(rig, "Mean difference 0.35[^md] (95% CI 0.11 to 0.59)[^ci].")
    assert golden[1:] == ["anchors: md, ci", "figures: none", OTHER.format(0), "numbers: 4, without an anchor: 0"]
    assert (await lines(rig, "The lift was 5%."))[1:] == [
        "anchors: none", "figures: none", OTHER.format(0), "numbers: 1, without an anchor: 1", "line 1: 5%"]


async def test_an_anchor_in_the_next_sentence_or_list_item_does_not_cover_a_number(make):  # noqa: F811
    rig = rig_of(make)
    text = "The lift was 5%. The effect was 0.69[^g].\n\n- 7 users\n- 9 users[^n]\n\n| a | b |\n|---|---|\n| 4 | 6[^t] |\n"
    assert (await lines(rig, text))[4:] == ["numbers: 6, without an anchor: 3", "line 1: 5%", "line 3: 7", "line 8: 4"]


async def test_a_line_is_the_reports_own_as_numbers_traced_names_it_where_rule_1_removed_lines(make):  # noqa: F811
    rig = rig_of(make)
    assert (await lines(rig, "<div>\na\n</div>\n\nThe lift was 5%.\n"))[3:] == [
        OTHER.format(1), "numbers: 1, without an anchor: 1", "line 5: 5%"]         # the stripped text holds it on line 3
    rewritten = "Intro.\n\nA [link\nover lines](https://e.invalid/x) had 7 users.\nThe lift was 5%.\n"
    assert (await lines(rig, rewritten))[3:] == [                                 # a rewritten block is one line: its first
        OTHER.format(1), "numbers: 2, without an anchor: 2", "line 3: 7", "line 3: 5%"]


async def test_a_parameter_named_in_its_sentence_and_a_preregistered_number_take_no_anchor(make):  # noqa: F811
    block = Preregistration(primary_metric="conversion", alpha=0.05, multiplicity="holm",
                            hypotheses=(Hypothesis(id="H1", claim="b > a", family="primary", sided="two"),))
    rig = rig_of(make, prereg=block)
    rig.plan = rig.plan.model_copy(update={"params": {"stats.ab_test": {"power": 0.8}}})
    text = "The design power was 0.8 and the lift 0.8.\n\n## Pre-registration\n\nH1 at α = 0.05, and 0.07.\n"
    assert (await lines(rig, text))[4:] == ["numbers: 4, without an anchor: 1", "line 5: 0.07"]


async def test_the_list_holds_the_first_20_tokens_each_cut_to_64_characters(make):  # noqa: F811
    rig = rig_of(make)
    out = await lines(rig, "".join(f"Row {i + 1} had {i + 100} users.\n" for i in range(25)) + "It was 0." + "1" * 80 + ".\n")
    assert out[4] == "numbers: 51, without an anchor: 51"
    assert out[5:] == [f"line {i // 2 + 1}: {i // 2 + 1 if i % 2 == 0 else i // 2 + 100}" for i in range(20)]
    assert (await lines(rig, "It was 0." + "1" * 80 + "."))[5:] == ["line 1: 0." + "1" * 62]


async def test_the_answer_reads_no_cas_byte_and_quotes_no_url_and_raw_html_counts_per_token(make):  # noqa: F811
    class WriteOnly(MemoryBlobs):
        async def get_bytes(self, sha256: str) -> bytes:
            raise AssertionError("report.render reads no CAS byte")

    rig = rig_of(make, figure=True)
    rig.blobs = WriteOnly()
    out = await render(rig, "![x](https://evil.invalid/?v=7319.8642)\n\nThe effect was 0.69[^g].\n")
    assert out.text.split("\n")[1:] == ["anchors: g", "figures: none", OTHER.format(1), "numbers: 1, without an anchor: 0"]
    assert "evil" not in out.text and "7319" not in out.text
    html = await lines(rig, "The model's R<sup>2</sup> was 0.81[^r2].")
    assert html[3] == OTHER.format(2)                                 # F6: one per raw HTML token


async def test_figures_lists_the_bound_figure_inputs_the_text_names_nested_ones_included(make):  # noqa: F811
    rig = rig_of(make, figure=True)
    assert (await lines(rig, f"![The effect]({FIG})\n"))[2:4] == [f"figures: {FIG}", OTHER.format(0)]
    nested = f"![a ![b]({FIG}) c](art://{PROJECT}/{RUN}/_run/nope)\n"
    assert (await lines(rig, nested))[2:4] == [f"figures: {FIG}", OTHER.format(1)]
    assert (await lines(rig, f"See `![x]({FIG})` and [the figure]({FIG}).\n"))[2] == "figures: none"
    bare = rig_of(make)                                               # the same image with no bound figure.png input is refused
    assert (await lines(bare, f"![The effect]({FIG})\n"))[2:4] == ["figures: none", OTHER.format(1)]
    result = rig_of(make, figure=True, kind="result.json")            # a bound input of another kind is no figure (ruling 16)
    assert (await lines(result, f"![The effect]({FIG})\n"))[2:4] == ["figures: none", OTHER.format(1)]


async def test_a_figure_keeps_its_line_for_the_matcher_and_a_number_in_raw_html_is_counted(make):  # noqa: F811
    rig = rig_of(make, figure=True)                                   # the matcher gets the same figure set as strip_urls
    kept = f"![The lift by arm]({FIG})\nThe lift was 5%.\n\nNext 7 users[^g].\n"
    assert (await lines(rig, kept))[2:] == [f"figures: {FIG}", OTHER.format(0), "numbers: 2, without an anchor: 1", "line 2: 5%"]
    raw = "<div>5 users</div>\n\nThe lift was 7%.\n"                   # number_tokens' count on the body, not the bindings'
    assert (await lines(rig, raw))[3:] == [OTHER.format(1), "numbers: 2, without an anchor: 1", "line 3: 7%"]


async def test_anchors_are_listed_once_in_first_appearance_order(make):  # noqa: F811
    rig = rig_of(make)
    assert (await lines(rig, "b 2[^b], a 1[^a], b again 2[^b], not one [^1] [^B].\n"))[1] == "anchors: b, a"


# --- ruling 25: the body's scrub ------------------------------------------------------------------------------------------------


async def test_a_secret_value_is_stored_redacted_and_the_answer_counts_the_stored_body(make, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DSA_TEST_TOKEN", SECRET)
    rig = rig_of(make)
    out = await render(rig, f"The token {SECRET} gave 0.69[^g].\n")
    body = b"The token [redacted:DSA_TEST_TOKEN] gave 0.69[^g].\n"
    sha = hashlib.sha256(body).hexdigest()
    assert rig.blobs.blobs[sha] == body and not any(SECRET.encode() in b for b in rig.blobs.blobs.values())
    assert out.data["sha256"] == sha and out.data["size"] == len(body) and out.written[0].sha256 == sha
    assert out.text.split("\n")[0].endswith(f"sha256 {sha}, {len(body)} bytes)") and SECRET not in out.text
    assert out.text.split("\n")[4] == "numbers: 1, without an anchor: 0"
    numeric = "9431778155206634"                                      # a value that is itself a number token
    monkeypatch.setenv("DSA_TEST_TOKEN", numeric)
    out = await render(rig, f"The token {numeric} was used.\n")
    assert out.text.split("\n")[4:] == ["numbers: 0, without an anchor: 0"] and numeric not in out.text   # counted on the body


# --- ruling 7: register() -------------------------------------------------------------------------------------------------------


def test_register_twice_registers_once_and_importing_the_module_registers_nothing():
    first = registry.implementation("report.render")
    assert first is not None and first.name == "report.render" and first.args_model is reporter.RenderArgs
    assert (first.hooks, first.after, first.prepare) == (None, None, None)
    reporter.register()                                               # registry.register raises on a repeat: this must not
    assert registry.implementation("report.render") is first
    registry._IMPLS.pop("report.render")
    importlib.reload(reporter)
    assert registry.implementation("report.render") is None


def test_the_module_keeps_no_parser_instance():
    from markdown_it import MarkdownIt

    assert not any(isinstance(v, MarkdownIt) for v in vars(reporter).values())


# --- ruling 21: the answer is computed off the event loop -----------------------------------------------------------------------


async def test_while_the_answer_is_computed_in_its_thread_a_concurrent_task_still_runs(make, monkeypatch):  # noqa: F811
    rig = rig_of(make)
    loop_thread, seen, ticks = threading.get_ident(), [], []

    def slow(body: str, **kw: Any) -> list[str]:
        seen.append((threading.get_ident(), len(ticks)))
        time.sleep(0.3)
        seen.append((threading.get_ident(), len(ticks)))
        return ["slow"]

    async def ticker() -> None:
        while True:
            ticks.append(1)
            await asyncio.sleep(0.01)

    monkeypatch.setattr(reporter, "answer_lines", slow)
    task = asyncio.create_task(ticker())
    try:
        out = await render(rig, "The effect was 0.69[^g].")
    finally:
        task.cancel()
    assert out.text.split("\n")[1:] == ["slow"]
    assert seen[0][0] == seen[1][0] != loop_thread and seen[1][1] - seen[0][1] >= 3    # the loop ticked during the sleep


# --- ruling 22: production wiring -----------------------------------------------------------------------------------------------


def test_production_deps_leaves_report_render_registered_and_a_second_call_registers_nothing_twice():
    for name in ("sandbox.exec", "profiler.profile", "report.render"):   # as tests/engine/test_t1_flow.py's fresh_tools
        registry._IMPLS.pop(name, None)
    cat = SimpleNamespace(cookbooks={})
    orchestrator.production_deps(catalogue=cat)
    first = registry.implementation("report.render")
    assert first is not None and first.args_model is reporter.RenderArgs
    orchestrator.production_deps(catalogue=cat)
    assert registry.implementation("report.render") is first
