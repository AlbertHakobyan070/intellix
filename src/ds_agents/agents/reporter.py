"""`report.render`, the reporter's writer (docs/contracts/M5a.md 8.2 as Revision 17 amends it: M5-5 rulings 6, 7, 21, 22 and 25).

Contract:
- `RenderArgs {name, markdown}` is a `Frozen`: extra keys are refused, the text is NFC, and a lone surrogate fails validation, so
  `check_call` answers `bad_args` before the tool runs (ruling 6). `markdown` holds 1 to 200,000 characters.
- The run, in order. (1) A `name` that is not a declared `report.md` output of the step is refused with a `ToolError`, a scratch
  name and any other declared output included. (2) The body is `scrub_text(markdown)` (ruling 25; the environment's secret
  values are read at call time). (3) The body is written by the registered `artifact.write` implementation, run on the same
  call with `WriteArgs(name, "text/markdown", text=body)`: `data`, `written` and the first line of the answer are
  `artifact.write`'s, from one copy of that code (M5-1 ruling 7 (a)). A missing `artifact.write` is a `RuntimeError`, never a
  fallback. (4) `answer_lines` runs in a thread (ruling 21: it parses and matches the whole report). (5) Its lines are appended
  to `artifact.write`'s text.
- `answer_lines` is pure, and every count is taken on the stored body:
  `anchors: <ids>` (the anchor pattern over the body, in first-appearance order, each once, or `none`);
  `figures: <aliases>` (those of `figures`, in its order, that are the `src` of an image in the body's parse, an image inside
  an image's alt text included, or `none`);
  `other links, images or raw HTML: <n> (not allowed: remove them)`, `n` being `strip_urls`' count;
  `numbers: <count of number_tokens>, without an anchor: <k>`; then the first 20 of those `k` tokens as `line <L>: <text>`,
  the text cut to 64 characters.
  A token is without an anchor when `match_numbers` leaves it unbound and untraced and no anchor starts after it in its
  sentence (6.5 rule 3). The matcher gets one placeholder `fact` claim per anchor id, no sources, the plan's params and the
  pre-registration's numbers as `report.numbers_traced` passes them, and no request numbers, so a number taken from the
  request is named. `<L>` is the report's own line, as `report.numbers_traced` names it (`strip_urls_with_lines`' map; a
  number in a block that rule 1 rewrote into one line is named by the block's first line).
- It is a hint, not the check: a token before an anchor that binds only the last one is not named (R1-2), and an anchor inside
  a code span, which the matcher ignores, still counts as following a number here (the matcher's code spans are its own).
- `report.render` reads no CAS byte and quotes no sentence, URL, ref pointer or source value: a line holds only ids, aliases of
  the step's own inputs, counts and the model's own number tokens.
- `register()` registers the tool only when no `report.render` is registered, and nothing calls it at import (ruling 7);
  `orchestrator.production_deps` calls it (ruling 22). No module-level `MarkdownIt` (ruling 21).
"""
from __future__ import annotations

import asyncio
import dataclasses
import re
from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from typing import Annotated

from pydantic import Field

from ds_agents.artifacts.numbers import number_tokens
from ds_agents.checks.claims import (
    SENTENCE_BLANK,
    SENTENCE_ITEM,
    SENTENCE_STOP,
    match_numbers,
    report_parser,
    strip_urls_with_lines,
)
from ds_agents.checks.models import prereg_projection
from ds_agents.checks.report import input_kind, numeric_leaves
from ds_agents.engine.runtime import resolve_inputs
from ds_agents.plan.ir import Claim, Frozen, Json, NameStr
from ds_agents.redact import scrub_text
from ds_agents.render.verify import ANCHOR
from ds_agents.tools import registry as tools
from ds_agents.tools.builtin import ToolError, WriteArgs

__all__ = ["RenderArgs", "answer_lines", "register"]

LISTED = 20                                          # ruling 6: at most this many `line <L>: <text>` lines
TEXT_MAX = 64                                        # ruling 6: each token text is cut to this many characters
_NEWLINE = re.compile(r"\r\n?|\n")                   # the line breaks `strip_urls_with_lines` maps (CRLF, CR or LF)


class RenderArgs(Frozen):
    name: NameStr                                    # a declared report.md output of the step
    markdown: Annotated[str, Field(min_length=1, max_length=200_000)]


def _image_sources(body: str) -> set[str]:
    """The `src` of every image token of the body's parse, an image's children included (a new parser per call, ruling 21)."""
    found: set[str] = set()
    stack = list(report_parser().parse(body))
    while stack:
        token = stack.pop()
        if token.type == "image":
            found.add(str(token.attrGet("src")))
        stack.extend(token.children or ())
    return found


def answer_lines(body: str, *, figures: Sequence[str], params: Mapping[str, Json], prereg_numbers: Sequence[float]) -> list[str]:
    """The lines `report.render` appends to `artifact.write`'s (see the module docstring). Pure; it parses the whole report,
    so its caller runs it in a thread (ruling 21)."""
    ids = list(dict.fromkeys(m.group(1) for m in ANCHOR.finditer(body)))
    sources = _image_sources(body)
    named = [alias for alias in dict.fromkeys(figures) if alias in sources]
    text, removed, rows = strip_urls_with_lines(body, figures=figures)
    match = match_numbers(body, [Claim(id=i, text=i, kind="fact") for i in ids], {}, params=params, request_numbers=(),
                          prereg_numbers=prereg_numbers, figures=figures)
    # rule 3's sentences over the text rule 1 leaves, where the bindings' offsets are (as match_numbers cuts them)
    cuts = sorted({0, len(text), *(m.end() for m in SENTENCE_BLANK.finditer(text)),
                   *(m.end() for m in SENTENCE_STOP.finditer(text)), *(m.start() for m in SENTENCE_ITEM.finditer(text))})
    anchors = [m.start() for m in ANCHOR.finditer(text)]
    line_starts = [0, *(m.end() for m in _NEWLINE.finditer(text))]

    def followed(start: int, end: int) -> bool:      # an anchor starts after the token, before its sentence ends
        k = bisect_left(anchors, end)
        return k < len(anchors) and anchors[k] < cuts[bisect_right(cuts, start)]

    bare = [b for b in match.bindings if b.claim_id is None and b.status == "untraced" and not followed(b.start, b.end)]
    return [f"anchors: {', '.join(ids) or 'none'}",
            f"figures: {', '.join(named) or 'none'}",
            f"other links, images or raw HTML: {removed} (not allowed: remove them)",
            f"numbers: {len(number_tokens(body))}, without an anchor: {len(bare)}",
            *(f"line {rows[bisect_right(line_starts, b.start) - 1]}: {b.text[:TEXT_MAX]}" for b in bare[:LISTED])]


async def _render(call: tools.ToolCall) -> tools.ToolOutput:
    ctx, args = call.ctx, call.args
    reports = sorted(o.name for o in ctx.step.outputs if o.kind == "report.md")
    if args.name not in reports:                     # ruling 6: a scratch name and every other declared output are refused
        raise ToolError(f"{args.name} is not a report.md output of step {ctx.step.id} ({', '.join(reports) or 'none'})")
    body = scrub_text(args.markdown)                 # ruling 25: the bytes stored hold no secret value
    write = tools.implementation("artifact.write")
    if write is None:
        raise RuntimeError("report.render needs the artifact.write implementation, which is not registered")
    out = await write.run(dataclasses.replace(call, args=WriteArgs(name=args.name, media_type="text/markdown", text=body)))
    bound = resolve_inputs(ctx)
    figures = tuple(dict.fromkeys(bound[b.source].alias for b in ctx.step.inputs
                                  if b.source in bound and input_kind(ctx.plan, b) == "figure.png"))
    block = ctx.plan.preregistration                 # a reporter step holds no prereg.deviate: the overlay is the block itself
    lines = await asyncio.to_thread(                 # ruling 21: off the event loop
        answer_lines, body, figures=figures, params=ctx.plan.params,
        prereg_numbers=tuple(numeric_leaves(prereg_projection(block))) if block is not None else ())
    return dataclasses.replace(out, text=out.text + "\n" + "\n".join(lines))


def register() -> None:
    """Register `report.render` once (ruling 7): a second call, or a table that already holds one, registers nothing."""
    if tools.implementation("report.render") is None:
        tools.register(tools.ToolImpl("report.render", RenderArgs, _render))
