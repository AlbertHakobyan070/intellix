"""`evidence.lookup` (docs/contracts/M6.md §3.7; L-168): one item's JSON from a producer-stamped bundle bound as an input of the
step; a bundle that is not an input, a file a cell collected (no producer) and an unknown item are tool errors."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from ds_agents.knowledge import evidence as ev
from ds_agents.tools.builtin import ToolError
from tests.knowledge.test_evidence import RUN, bundle, item

PROJECT = "c1-demos"


def alias(name: str) -> str:
    return f"art://{PROJECT}/{RUN}/k.one/{name}"


async def _value(v):
    return v


def ctx(*, producer=True, bound=("ev",)):
    b = bundle([item("nx001", kind="noetrix_chunk"), item("nx002", kind="noetrix_chunk")])
    body = b.model_dump_json().encode()
    sha = ev.bundle_sha256(b)
    blobs = NS(get_bytes=lambda s: _value(body if s == sha else b""))
    out = NS(name="ev", alias=alias("ev"), sha256=sha, producer=object() if producer else None)
    attempt = NS(step_id="k.one", status="succeeded", revision=1, attempt=1, outputs=(out,))
    step = NS(id="k.two", inputs=tuple(NS(name=f"in_{n}", source=f"k.one.{n}", optional=False) for n in bound))
    return NS(run=NS(project_id=PROJECT, run_id=RUN, attempts=(attempt,)), plan=NS(inputs=()), step=step, blobs=blobs)


def lookup(c, ref, item_id):
    return asyncio.run(ev._lookup(NS(ctx=c, args=ev.LookupArgs(ref=ref, item=item_id))))


def test_lookup_returns_the_items_json_with_its_quote():
    out = lookup(ctx(), alias("ev"), "nx002")
    assert json.loads(out.text)["id"] == "nx002" and out.data["quote"] == "q" and out.data["quote_verified"] is True


def test_the_input_name_of_the_step_is_a_ref():  # live demo (d) run 7 passed the name # Inputs shows
    assert lookup(ctx(), "in_ev", "nx001").data["id"] == "nx001"


def test_a_bundle_that_is_not_an_input_of_the_step_is_refused():
    with pytest.raises(ToolError, match="not an input of step k.two"):
        lookup(ctx(bound=()), alias("ev"), "nx001")


def test_a_file_without_a_producer_is_not_evidence():
    with pytest.raises(ToolError, match="not an evidence bundle of this run"):
        lookup(ctx(producer=False), alias("ev"), "nx001")


def test_an_unknown_item_names_the_bundles_items():
    with pytest.raises(ToolError, match=r"nx009: no such item .*\(nx001, nx002\)"):
        lookup(ctx(), alias("ev"), "nx009")


def test_register_adds_lookup_once(monkeypatch):
    from ds_agents.tools import registry as tools
    seen = []
    monkeypatch.setattr(tools, "implementation", lambda name: None)
    monkeypatch.setattr(tools, "register", seen.append)
    ev.register()
    assert [i.name for i in seen] == ["evidence.lookup"]
