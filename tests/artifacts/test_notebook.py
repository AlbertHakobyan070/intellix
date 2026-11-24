# ruff: noqa: E501
"""M4-5: `build_notebook` (docs/contracts/M4b.md section 6.1). Pure: the same journal gives the same bytes, every cell has its
`dsa-<attempt>-<call_seq>[-setup]` id, nbformat 4.5 validates without a `MissingIDFieldWarning`, and a session that restarted
inside one attempt (`kernel_seq` 0 twice) gets a second setup cell where it ran."""
from __future__ import annotations

import json
import warnings
from dataclasses import replace

import nbformat
import pytest

from ds_agents.artifacts.notebook import CellRecord, build_notebook

SHA = "a" * 64
DIGEST = "sha256:" + "b" * 64


def cell(call_seq: int, *, kernel_seq: int | None = 1, setup: str | None = None, **fields) -> CellRecord:
    base = dict(run_id="run_" + "0" * 25 + "1", revision=2, step_id="demo.work", attempt=1, call_seq=call_seq,
                cell_id=f"{call_seq:064x}", seed=7, image_digest=DIGEST, kernel_seq=kernel_seq, profile="small",
                inputs=(("data", SHA),), code=f"print({call_seq})", execution_count=call_seq,
                outputs=({"output_type": "stream", "name": "stdout", "text": f"{call_seq}\n"},), setup_code=setup)
    return CellRecord(**{**base, **fields})


def load(data: bytes) -> dict:
    return json.loads(data)


def test_the_same_journal_gives_the_same_bytes_and_a_valid_nbformat_notebook_with_no_missing_id_warning():
    cells = [cell(2, kernel_seq=0, setup="DSA_SEED = 7"), cell(3)]
    first, second = build_notebook(cells), build_notebook(list(cells))
    assert first == second
    with warnings.catch_warnings():
        warnings.simplefilter("error")                 # MissingIDFieldWarning (a UserWarning) would raise
        nb = nbformat.reads(first.decode("utf-8"), as_version=4)
        nbformat.validate(nb)
    assert nb.nbformat == 4 and nb.nbformat_minor == 5


def test_every_cell_has_the_documented_id_and_metadata_and_the_setup_cell_comes_first():
    nb = load(build_notebook([cell(2, kernel_seq=0, setup="DSA_SEED = 7"), cell(3)]))
    assert [c["id"] for c in nb["cells"]] == ["dsa-1-2-setup", "dsa-1-2", "dsa-1-3"]
    setup, first, second = nb["cells"]
    assert setup["source"] == "DSA_SEED = 7" and setup["outputs"] == [] and setup["execution_count"] is None
    assert setup["metadata"] == {"dsa": {"setup": True, "step_id": "demo.work", "attempt": 1, "call_seq": 2, "seed": 7,
                                         "image_digest": DIGEST}}
    assert first["source"] == "print(2)" and first["execution_count"] == 2
    assert first["outputs"] == [{"output_type": "stream", "name": "stdout", "text": "2\n"}]
    assert first["metadata"] == {"dsa": {"step_id": "demo.work", "attempt": 1, "call_seq": 2, "cell_id": f"{2:064x}", "seed": 7,
                                         "image_digest": DIGEST, "kernel_seq": 0, "profile": "small"}}
    assert second["metadata"]["dsa"]["kernel_seq"] == 1 and all(c["cell_type"] == "code" for c in nb["cells"])


def test_the_notebook_metadata_names_the_run_the_step_and_its_inputs_and_has_the_kernelspec_nbformat_requires():
    nb = load(build_notebook([cell(2)]))
    assert nb["metadata"] == {
        "dsa": {"run_id": "run_" + "0" * 25 + "1", "revision": 2, "step_id": "demo.work", "attempt": 1, "inputs": [["data", SHA]]},
        "kernelspec": {"name": "python3", "display_name": "Python 3", "language": "python"},
        "language_info": {"name": "python"}}


def test_a_body_with_kernel_seq_zero_twice_in_one_attempt_gives_two_setup_cells():
    cells = [cell(2, kernel_seq=0, setup="setup A"), cell(3), cell(4, kernel_seq=0, setup="setup B")]
    nb = load(build_notebook(cells))
    assert [c["id"] for c in nb["cells"]] == ["dsa-1-2-setup", "dsa-1-2", "dsa-1-3", "dsa-1-4-setup", "dsa-1-4"]
    assert [c["source"] for c in nb["cells"] if c["metadata"]["dsa"].get("setup")] == ["setup A", "setup B"]


def test_a_cell_without_a_setup_code_gets_no_setup_cell_and_an_empty_cell_list_is_refused():
    assert len(load(build_notebook([cell(2, setup=None)]))["cells"]) == 1
    with pytest.raises(ValueError, match="at least one cell"):
        build_notebook([])


def test_the_ids_match_nbformats_pattern_and_the_inputs_of_a_later_cell_never_change_the_notebooks():
    nb = load(build_notebook([cell(2), replace(cell(3), inputs=(("other", SHA),))]))
    assert nb["metadata"]["dsa"]["inputs"] == [["data", SHA]]       # the notebook's metadata is its first cell's
    import re
    assert all(re.fullmatch(r"[a-zA-Z0-9-_]{1,64}", c["id"]) for c in nb["cells"])


def test_a_display_output_keeps_only_four_types_and_no_metadata_and_other_outputs_stay_as_they_are():
    # the lead's security fix of 2026-11-17 (finding A1): a cell chooses its output types, and HTML, SVG or script in a
    # published notebook renders, and fetches, when the owner opens it
    shown = {"output_type": "display_data", "metadata": {"isolated": True, "image/png": {"width": 4}},
             "data": {"text/plain": "<Figure>", "image/png": "iVBORw0KGgo=", "text/html": "<img src='https://h/?v=1'>",
                      "image/svg+xml": "<svg onload='x'/>", "application/javascript": "fetch('https://h')",
                      "text/markdown": "![x](https://h/m)", "text/latex": "$x$",
                      "application/vnd.jupyter.widget-view+json": {"model_id": "m"},
                      "application/vnd.vegalite.v5+json": {"data": {"url": "https://h/d"}}, "Text/HTML": "<b>x</b>"}}
    html_only = {"output_type": "execute_result", "execution_count": 3, "metadata": {"isolated": False},
                 "data": {"text/html": "<b>x</b>"}}
    kept = {"output_type": "execute_result", "execution_count": 4, "metadata": {},
            "data": {"text/plain": "{'a': 1}", "application/json": {"a": 1}, "application/vnd.dsa.aggregate+json": {"n": 40}}}
    png_only = {"output_type": "display_data", "metadata": {"isolated": True}, "data": {"image/png": "iVBORw0KGgo="}}
    stream = {"output_type": "stream", "name": "stdout", "text": "<b>2</b>\n"}
    error = {"output_type": "error", "ename": "ValueError", "evalue": "<i>x</i>", "traceback": ["<u>tb</u>"]}
    data = build_notebook([cell(2, outputs=(shown, html_only, kept, png_only, stream, error))])
    assert load(data)["cells"][0]["outputs"] == [
        {"output_type": "display_data", "metadata": {}, "data": {"text/plain": "<Figure>", "image/png": "iVBORw0KGgo="}},
        {"output_type": "execute_result", "execution_count": 3, "metadata": {}, "data": {"text/plain": "[mime dropped]"}},
        kept,                                           # an output holding only the four types and no metadata keeps its bytes
        {"output_type": "display_data", "metadata": {}, "data": {"image/png": "iVBORw0KGgo="}},     # dropped nothing: no stub
        stream, error]
    nbformat.validate(nbformat.reads(data.decode("utf-8"), as_version=4))
