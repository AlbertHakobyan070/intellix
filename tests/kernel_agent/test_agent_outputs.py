"""Output building, truncation, the result bound and PII masking (docs/contracts/M4a.md §4.2 Outputs, §4.3; M4-2)."""
from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from ds_agents.kernel_agent.outputs import OutputBuilder
from tests.kernel_agent.support import EMAIL, real_masking

CELL = "c" * 64
SHOW = {"small_cell_n": 10, "cell_chars": 64, "max_rows": 50, "max_n": 1000}
AGG = "application/vnd.dsa.aggregate+json"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


LOADED: tuple = ()


@pytest.fixture(autouse=True)
def _fake_engine(monkeypatch):
    global LOADED
    LOADED = real_masking(monkeypatch)()


def builder(tmp_path: Path, *, mask=False, output_bytes=1000, image_bytes=1000, result_bytes=100_000) -> OutputBuilder:
    return OutputBuilder(cell_id=CELL, out_dir=tmp_path, output_bytes=output_bytes, image_bytes=image_bytes,
                         result_bytes=result_bytes, masking=(*LOADED, SHOW) if mask else None)


def run(b: OutputBuilder, *outs: dict) -> list[dict]:
    for out in outs:
        b.add(out)
    return b.finish()


def stream(text: str, name: str = "stdout") -> dict:
    return {"output_type": "stream", "name": name, "text": text}


def display(**data) -> dict:
    return {"output_type": "display_data", "data": data, "metadata": {}}


def test_nbformat_outputs_and_adjacent_streams_are_joined(tmp_path):
    outs = run(builder(tmp_path), stream("a"), stream("b\n"), stream("e", "stderr"), display(**{"text/plain": "x"}),
               {"output_type": "execute_result", "execution_count": 3, "data": {"text/plain": "4"}, "metadata": {}},
               {"output_type": "error", "ename": "ValueError", "evalue": "bad", "traceback": ["tb"]})
    assert [o["output_type"] for o in outs] == ["stream", "stream", "display_data", "execute_result", "error"]
    assert outs[0] == stream("ab\n") and outs[1]["name"] == "stderr" and outs[3]["execution_count"] == 3


def test_a_long_text_is_cut_with_a_marker_and_the_full_text_goes_to_out_dir(tmp_path):
    text = "x" * 5000
    outs = run(builder(tmp_path, output_bytes=1000), stream(text))
    kept = outs[0]["text"]
    assert kept.startswith("x" * 1000) and "x" * 1001 not in kept and f"cell_{CELL}.txt" in kept
    assert (tmp_path / f"cell_{CELL}.txt").read_text(encoding="utf-8").count("x") == 5000


def test_a_long_display_text_is_cut_too(tmp_path):
    outs = run(builder(tmp_path, output_bytes=100), display(**{"text/plain": "y" * 400, "text/html": "<b>ok</b>"}))
    data = outs[0]["data"]
    assert "y" * 101 not in data["text/plain"] and data["text/html"] == "<b>ok</b>"
    assert "y" * 400 in (tmp_path / f"cell_{CELL}.txt").read_text(encoding="utf-8")


def test_the_result_is_bounded_with_one_marker_and_a_large_png_goes_to_a_file(tmp_path):
    png = base64.b64encode(b"\x89PNG" * 12_500_000).decode()           # 50 MB of base64
    b = builder(tmp_path, result_bytes=20_000, image_bytes=2_097_152)
    outs = run(b, display(**{"image/png": png, "text/plain": "<Figure>"}),
               *[display(**{"text/plain": f"row {i}"}) for i in range(10_000)])
    assert len(json.dumps(outs)) <= 20_000
    assert outs[0]["data"] == {"text/plain": f"[figure over image_bytes: written to cell_{CELL}_1.png]"}
    markers = [o for o in outs if o["output_type"] == "stream"]
    assert len(markers) == 1 and markers[0]["text"] == f"[outputs over result_bytes: the rest is in cell_{CELL}.txt]"
    assert outs[-1] is markers[0]
    assert (tmp_path / f"cell_{CELL}_1.png").stat().st_size == 50_000_000
    assert "row 9999" in (tmp_path / f"cell_{CELL}.txt").read_text(encoding="utf-8")


def test_a_small_png_is_kept_as_data(tmp_path):
    png = base64.b64encode(b"\x89PNG-small").decode()
    outs = run(builder(tmp_path), display(**{"image/png": png}))
    assert outs[0]["data"]["image/png"] == png and not list(tmp_path.iterdir())


def test_nothing_is_written_when_nothing_is_cut(tmp_path):
    run(builder(tmp_path), stream("short"))
    assert not list(tmp_path.iterdir())


# --- PII (M4a §4.3) -------------------------------------------------------------------------------------------------------------


def test_masking_covers_stream_data_evalue_and_traceback(tmp_path):
    outs = run(builder(tmp_path, mask=True), stream(f"mail {EMAIL}\n"),
               display(**{"text/plain": EMAIL, "text/markdown": f"**{EMAIL}**", "text/html": f"<p>{EMAIL}</p>"}),
               {"output_type": "error", "ename": "ValueError", "evalue": EMAIL, "traceback": [f"File x {EMAIL}", "ok"]})
    assert EMAIL not in json.dumps(outs)
    assert outs[0]["text"] == "mail <EMAIL_ADDRESS>\n"
    assert outs[1]["data"]["text/markdown"] == "**<EMAIL_ADDRESS>**"
    assert outs[2]["evalue"] == "<EMAIL_ADDRESS>" and outs[2]["traceback"][0] == "File x <EMAIL_ADDRESS>"


def test_with_masking_other_mime_keys_are_removed_and_png_kept(tmp_path):
    png = base64.b64encode(PNG_SIGNATURE + b"body").decode()
    outs = run(builder(tmp_path, mask=True),
               display(**{"application/json": {"row": EMAIL}, "application/x-custom": "z", "image/png": png,
                          "text/plain": "ok"}))
    assert set(outs[0]["data"]) == {"image/png", "text/plain"} and outs[0]["data"]["image/png"] == png


def test_with_masking_an_image_png_that_is_not_a_png_is_dropped(tmp_path):
    """The key is kept for figures, not for text a cell publishes under it (M4a-D10)."""
    real = base64.b64encode(PNG_SIGNATURE + b"body").decode()
    text = f"{EMAIL} salary 84500"
    outs = run(builder(tmp_path, mask=True), display(**{"image/png": text, "text/plain": "a"}),
               display(**{"image/png": {"rows": [[EMAIL, 84500]]}}),
               display(**{"image/png": base64.b64encode(f"{EMAIL}".encode()).decode()}),    # valid base64, not a PNG
               display(**{"image/png": real + "!"}), display(**{"image/png": real}))
    assert EMAIL not in json.dumps(outs) and "84500" not in json.dumps(outs)
    assert [o["data"].get("image/png") for o in outs] == [None, None, None, None, real]


def test_without_masking_nothing_is_rewritten(tmp_path):
    outs = run(builder(tmp_path), stream(EMAIL), display(**{"application/json": {"a": 1}}))
    assert outs[0]["text"] == EMAIL and outs[1]["data"] == {"application/json": {"a": 1}}


def test_a_hand_built_aggregate_of_raw_records_is_withheld(tmp_path):
    raw = {"title": "t", "values": [{"name": "Jane", "salary": 84500}], "n": 1}
    outs = run(builder(tmp_path, mask=True), display(**{AGG: raw}), display(**{AGG: "not a mapping"}))
    assert outs[0]["data"][AGG] == {"withheld": "aggregate_shape"} == outs[1]["data"][AGG]


def test_the_request_unit_bound_withholds_a_hand_built_bundle_whatever_the_cell_set(tmp_path):
    """M4a Revision 17: the agent checks against the request's limits (req.show), not the kernel's; B9 r3's offset n."""
    step = {"small_cell_n": 10, "cell_chars": 64, "max_rows": 50, "max_n": 6}
    forged = {"title": "x", "values": {"v": 15}, "n": 115}
    b = OutputBuilder(cell_id=CELL, out_dir=tmp_path, output_bytes=1000, image_bytes=1000, result_bytes=100_000,
                      masking=(*LOADED, step))
    outs = run(b, display(**{AGG: forged}), display(**{AGG: {"title": "m", "values": ["<10"], "n": None}}))
    assert outs[0]["data"][AGG] == {"withheld": "aggregate_shape"} == outs[1]["data"][AGG]
    assert "115" not in json.dumps(outs)
    within = run(builder(tmp_path / "w", mask=True), display(**{AGG: forged}))                 # the same bundle, max_n 1000
    assert within[0]["data"][AGG] == forged


def test_a_passing_aggregate_has_flagged_strings_replaced(tmp_path):
    ok = {"title": "t", "values": [{"label": EMAIL, "n": 12}, {"label": "fine", "n": 15}], "n": 27}
    outs = run(builder(tmp_path, mask=True), display(**{AGG: ok}))
    assert outs[0]["data"][AGG]["values"] == [{"label": "<EMAIL_ADDRESS>", "n": 12}, {"label": "fine", "n": 15}]


def test_pii_in_an_aggregate_key_is_replaced_by_its_entity_type(tmp_path):
    flat = {"title": "by customer", "values": {EMAIL: 3, "other": 4}, "n": 120}
    rows = {"title": "t", "values": [{EMAIL: "x", "n": 12}], "n": 12}
    outs = run(builder(tmp_path, mask=True), display(**{AGG: flat}), display(**{AGG: rows}))
    assert EMAIL not in json.dumps(outs)
    assert outs[0]["data"][AGG]["values"] == {"<EMAIL_ADDRESS>": 3, "other": 4}


def test_two_flagged_keys_that_would_collapse_withhold_the_aggregate(tmp_path):
    two = {"title": "t", "values": {EMAIL: 3, "bob.roe@example.org": 4}, "n": 7}
    outs = run(builder(tmp_path, mask=True), display(**{AGG: two}))
    assert outs[0]["data"][AGG] == {"withheld": "aggregate_shape"}


def small_windows(monkeypatch, chunk=30, overlap=10):
    from ds_agents.kernel_agent import outputs

    monkeypatch.setattr(outputs, "MASK_CHUNK_CHARS", chunk)
    monkeypatch.setattr(outputs, "MASK_OVERLAP_CHARS", overlap)


@pytest.mark.parametrize("value,kind", [(EMAIL, "<EMAIL_ADDRESS>"), ("+1 555 010 7788", "<PHONE_NUMBER>"),
                                        ("Jane Roe", "<PERSON>")])
@pytest.mark.parametrize("template", ["x" * 20 + ",{v},tail\n", "x" * 24 + "\n{v}\n" + "tail" * 5, "x" * 20 + " {v} tail\n",
                                      "x" * 24 + ",{v},tail\n", "x" * 15 + " {v} tail\n", "x" * 27 + " {v} " + "y" * 40])
def test_a_value_no_longer_than_the_overlap_is_masked_whole_wherever_a_window_ends(tmp_path, monkeypatch, value, kind, template):
    small_windows(monkeypatch, 60, 20)                  # the overlap is at least the longest planted value (Revision 10)
    text = template.replace("{v}", value)
    run(builder(tmp_path, mask=True, output_bytes=10), stream(text))
    assert (tmp_path / f"cell_{CELL}.txt").read_text(encoding="utf-8") == text.replace(value, kind) + "\n"


@pytest.mark.parametrize("value,kind", [(EMAIL, "<EMAIL_ADDRESS>"), ("+1 555 010 7788", "<PHONE_NUMBER>"),
                                        ("Jane Roe", "<PERSON>")])
@pytest.mark.parametrize("cut", range(1, 8))
def test_a_value_across_a_window_end_is_masked_by_the_overlap(tmp_path, monkeypatch, value, kind, cut):
    small_windows(monkeypatch, 60, 20)
    text = "x" * (59 - cut) + " " + value + " " + "y" * 40      # the value starts at 60 - cut: window 0 ends inside it
    outs = run(builder(tmp_path, mask=True), stream(text))
    assert outs[0]["text"] == text.replace(value, kind)


@pytest.mark.parametrize("pieces", [[("stdout", "contact: jane."), ("stderr", "warn\n"), ("stdout", "roe@example.org\n")],
                                    [("stdout", "Jane"), (None, ""), ("stdout", " Roe\n")]])
def test_a_value_split_around_another_output_is_masked_whole(tmp_path, pieces):
    b = builder(tmp_path, mask=True)
    for name, text in pieces:
        b.add(display(**{"text/plain": "d"}) if name is None else stream(text, name))
    seen = json.dumps(b.finish())
    for fragment in ("jane", "Jane", "Roe", "roe@", "example"):
        assert fragment not in seen
    assert "<EMAIL_ADDRESS>" in seen or "<PERSON>" in seen


def test_the_empty_ename_is_withheld():
    from ds_agents.kernel_agent.outputs import withhold_ename

    assert withhold_ename("", "salary 84500", ["x"]) == ("<ename withheld>", "salary 84500", ["x"])


def test_a_long_text_is_masked_from_windows_of_the_original_text_that_overlap(tmp_path, monkeypatch):
    small_windows(monkeypatch, 100, 40)
    seen = []
    real = LOADED[0].spans
    monkeypatch.setattr(LOADED[0], "spans", lambda t: (seen.append(len(t)), real(t))[1])
    text = "x" * 450 + " " + EMAIL + " " + "y" * 450
    outs = run(builder(tmp_path, mask=True), stream(text))
    assert max(seen) <= 100
    assert outs[0]["text"] == "x" * 450 + " <EMAIL_ADDRESS> " + "y" * 450


def test_a_short_text_costs_one_spans_call(tmp_path, monkeypatch):
    seen = []
    real = LOADED[0].spans
    monkeypatch.setattr(LOADED[0], "spans", lambda t: (seen.append(len(t)), real(t))[1])
    run(builder(tmp_path, mask=True), stream("hello " + EMAIL))
    assert seen == [len("hello " + EMAIL)]


def test_overlapping_spans_merge_into_one_span_with_the_first_type():
    from ds_agents.kernel_agent.outputs import Masking

    class Fixed:
        spans = staticmethod(lambda t: [(8, 12, "B"), (2, 10, "A"), (20, 22, "C")])

    assert Masking(Fixed, None, {}).text("0123456789" * 3) == "01<A>23456789<C>23456789"


def test_a_stream_is_masked_once_when_its_run_ends_never_per_flush(tmp_path, monkeypatch):
    from ds_agents.kernel_agent import outputs

    monkeypatch.setattr(outputs, "STREAM_FLUSH_BYTES", 10)
    seen = []
    real = LOADED[0].spans
    monkeypatch.setattr(LOADED[0], "spans", lambda t: (seen.append(t), real(t))[1])
    chunks = ["x" * 12, ",jane.roe@e", "xample.org,tail\n"]
    b = builder(tmp_path, mask=True)
    for c in chunks:
        b.add(stream(c))
    assert seen == []
    outs = b.finish()
    assert seen == ["".join(chunks)] and outs[0]["text"] == "xxxxxxxxxxxx,<EMAIL_ADDRESS>,tail\n"
    assert "jane.roe" not in json.dumps(outs) and "xample.org" not in json.dumps(outs)


def test_many_newline_free_chunks_are_kept_in_a_list_and_joined_once_with_masking(tmp_path):
    b = builder(tmp_path, mask=True, result_bytes=2_000_000, output_bytes=1_000_000)
    for _ in range(3000):
        b.add(stream("x,"))
    assert isinstance(b._queue[0]["chunks"], list) and len(b._queue[0]["chunks"]) == 3000
    assert b.finish()[0]["text"] == "x," * 3000


def test_without_masking_a_stream_is_flushed_in_bounded_pieces(tmp_path, monkeypatch):
    from ds_agents.kernel_agent import outputs

    monkeypatch.setattr(outputs, "STREAM_FLUSH_BYTES", 100)
    b = builder(tmp_path, result_bytes=1_000_000)
    for _ in range(1000):
        b.add(stream("y" * 30))
        assert b._pending is None or b._pending["size"] < 100 + 30
    assert b.outputs
    assert "".join(o["text"] for o in b.finish() if o["output_type"] == "stream") == "y" * 30_000


@pytest.mark.parametrize("masked", [False, True])
def test_a_forged_ename_is_withheld_everywhere_at_every_policy(tmp_path, masked):
    ename = "secret salary 84500"
    err = {"output_type": "error", "ename": ename, "evalue": f"{ename} again", "traceback": [f"{ename}: {ename}", "ok"]}
    outs = run(builder(tmp_path, mask=masked), err)
    assert "84500" not in json.dumps(outs)
    assert outs[0]["ename"] == "<ename withheld>" and outs[0]["traceback"][1] == "ok"


def test_a_valid_ename_is_kept_and_the_agent_regexp_equals_the_policy_one(tmp_path):
    from ds_agents.kernel_agent.outputs import ENAME
    from ds_agents.policy.data_policy import ENAME as POLICY

    assert ENAME == POLICY
    err = {"output_type": "error", "ename": "ValueError", "evalue": "bad", "traceback": ["ValueError: bad"]}
    assert run(builder(tmp_path), err)[0]["traceback"] == ["ValueError: bad"]


def test_a_forged_stream_name_or_execution_count_never_reaches_the_answer(tmp_path):
    from ds_agents.kernel_agent.session import _nbformat

    raw = [_nbformat("execute_result", {"execution_count": EMAIL, "data": {"text/plain": "1"}, "metadata": {}}),
           _nbformat("stream", {"name": EMAIL, "text": "x"}),
           _nbformat("execute_result", {"execution_count": True, "data": {}, "metadata": {}}),
           _nbformat("stream", {"name": "stderr", "text": "ok"})]
    outs = run(builder(tmp_path, mask=True), *[o for o in raw if o is not None])
    assert EMAIL not in json.dumps(outs)
    assert outs[0]["execution_count"] is None and outs[1]["execution_count"] is None
    assert [o["output_type"] for o in outs] == ["execute_result", "execute_result", "stream"]


def test_the_full_text_file_is_masked_too(tmp_path):
    run(builder(tmp_path, mask=True, output_bytes=10), stream(f"{EMAIL} " * 20))
    assert EMAIL not in (tmp_path / f"cell_{CELL}.txt").read_text(encoding="utf-8")


def test_the_masked_text_is_what_is_cut_so_a_split_value_cannot_survive(tmp_path):
    outs = run(builder(tmp_path, mask=True, output_bytes=40), stream("x" * 30 + EMAIL + " tail"))
    assert "example" not in json.dumps(outs) and "jane" not in json.dumps(outs)


# --- Revision 11: bounded memory under masking, shaping on arrival --------------------------------------------------------------


def test_a_value_across_a_window_end_needs_the_overlap_to_be_masked(tmp_path, monkeypatch):
    """The value straddles the end of window 0 (chars 0-59): without the overlap no window sees it whole."""
    text = "x" * 52 + " " + EMAIL + " " + "y" * 40
    masked = text.replace(EMAIL, "<EMAIL_ADDRESS>")
    small_windows(monkeypatch, 60, 20)
    assert run(builder(tmp_path, mask=True), stream(text))[0]["text"] == masked
    small_windows(monkeypatch, 60, 0)                   # the same text without the overlap must differ: the test can go red
    assert run(builder(tmp_path, mask=True), stream(text))[0]["text"] != masked


def test_the_held_stream_text_is_bounded_per_name_and_ends_with_the_marker(tmp_path, monkeypatch):
    from ds_agents.kernel_agent import outputs

    monkeypatch.setattr(outputs, "MASK_HOLD_BYTES", 1000)
    monkeypatch.setattr(outputs, "MASK_ITEM_BYTES", 0)
    monkeypatch.setattr(outputs, "MASK_CHUNK_BYTES", 0)
    small_windows(monkeypatch, 500, 10)
    b = builder(tmp_path, mask=True, output_bytes=50)
    for _ in range(50):
        b.add(stream("a" * 99 + ","))
        b.add(stream("e" * 10, "stderr"))
        assert sum(len(c) for item in b._queue if "chunks" in item for c in item["chunks"]) <= 2 * 1000
    b.add(stream(EMAIL))                                   # dropped: the hold is full
    outs = b.finish()
    assert {o["name"] for o in outs} == {"stdout", "stderr"}
    out = [o for o in outs if o["name"] == "stdout"][-1]["text"]      # the run open when the hold filled
    assert out.startswith("a" * 50) and "output cut" in out and EMAIL not in json.dumps(outs)
    spilled = (tmp_path / f"cell_{CELL}.txt").read_text(encoding="utf-8")
    assert 900 <= spilled.count("a") + spilled.count(",") <= 1000 and EMAIL not in spilled


def test_display_bundles_are_shaped_on_arrival_and_only_text_is_held(tmp_path):
    png = base64.b64encode(PNG_SIGNATURE + b"z" * 5000).decode()
    b = builder(tmp_path, mask=True, output_bytes=100, image_bytes=1000)
    b.add(display(**{"image/png": png, "text/plain": "t" * 100_000}))
    assert (tmp_path / f"cell_{CELL}_1.png").stat().st_size == 5008      # written when it arrived
    held = json.dumps(b._queue[0])
    assert png not in held and len(held) < 12_000
    assert b.finish()[0]["data"]["text/plain"].startswith("[figure over image_bytes")


def test_outputs_past_what_the_result_can_hold_keep_only_their_text(tmp_path):
    png = base64.b64encode(PNG_SIGNATURE + b"z" * 500).decode()
    b = builder(tmp_path, mask=True, result_bytes=1500, image_bytes=10_000)
    for i in range(20):
        b.add(display(**{"image/png": png, "text/plain": f"fig {i}"}))
    assert sum(1 for item in b._queue if item["shaped"] is not None) < 5
    outs = b.finish()
    assert len(json.dumps(outs)) <= 1500
    assert "fig 19" in (tmp_path / f"cell_{CELL}.txt").read_text(encoding="utf-8")


def test_ansi_escapes_are_stripped_before_a_traceback_is_masked(tmp_path):
    err = {"output_type": "error", "ename": "ValueError", "evalue": "bad",
           "traceback": ["\x1b[1mFile x jane.roe@\x1b[0;31mexample.org"]}
    outs = run(builder(tmp_path, mask=True), err)
    assert outs[0]["traceback"] == ["File x <EMAIL_ADDRESS>"]


# --- wave 3: nothing cut or dropped under masking goes unmarked or unmasked ---------------------------------------------


def _hold(monkeypatch, hold, overlap, item=0):
    from ds_agents.kernel_agent import outputs

    monkeypatch.setattr(outputs, "MASK_HOLD_BYTES", hold)
    monkeypatch.setattr(outputs, "MASK_ITEM_BYTES", item)
    monkeypatch.setattr(outputs, "MASK_CHUNK_BYTES", 0)
    monkeypatch.setattr(outputs, "MASK_OVERLAP_CHARS", overlap)


def test_a_drop_past_the_hold_is_marked_when_other_outputs_split_the_runs(tmp_path, monkeypatch):
    _hold(monkeypatch, 1000, 10)
    outs = run(builder(tmp_path, mask=True, output_bytes=65536),
               *[o for _ in range(30) for o in (stream("a" * 100), display(**{"text/plain": "d"}))])
    last = [o for o in outs if o["output_type"] == "stream"][-1]["text"]
    assert "output cut" in last
    assert "output cut" in (tmp_path / f"cell_{CELL}.txt").read_text(encoding="utf-8")


def test_a_drop_past_the_hold_is_marked_in_a_single_short_run(tmp_path, monkeypatch):
    _hold(monkeypatch, 1000, 10)
    outs = run(builder(tmp_path, mask=True, output_bytes=5000), stream("a" * 990), stream("b" * 500))
    assert "output cut" in outs[-1]["text"] and "bbbb" not in outs[-1]["text"]


def test_a_half_seen_value_across_runs_at_the_hold_is_not_shown(tmp_path, monkeypatch):
    _hold(monkeypatch, len("contact jane.roe@") + 1, 20)
    outs = run(builder(tmp_path, mask=True), stream("contact jane.roe@"), display(**{"text/plain": "d"}),
               stream("example.org rest"))
    assert "jane" not in json.dumps(outs)


@pytest.mark.parametrize("kind", ["display_data", "execute_result", "error"])
def test_a_value_at_the_arrival_cut_is_never_shown_and_the_full_masked_text_is_spilled(tmp_path, kind):
    text = f"{EMAIL}\n" * 400 + "zed.secret@example.org tail"
    if kind == "error":
        out = {"output_type": "error", "ename": "ValueError", "evalue": text, "traceback": []}
    else:
        out = {"output_type": kind, "data": {"text/plain": text}, "metadata": {}}
        if kind == "execute_result":
            out["execution_count"] = 1
    outs = run(builder(tmp_path, mask=True, output_bytes=100), out)
    shown = json.dumps(outs)
    assert "jane" not in shown and "example" not in shown and "output cut" in shown
    spilled = (tmp_path / f"cell_{CELL}.txt").read_text(encoding="utf-8")
    assert "jane" not in spilled and "example" not in spilled and spilled.count("<EMAIL_ADDRESS>") >= 400 and "tail" in spilled


def test_run_items_are_charged_so_tiny_interleaved_runs_stay_bounded(tmp_path, monkeypatch):
    _hold(monkeypatch, 10_000, 10, item=256)
    b = builder(tmp_path, mask=True)
    for _ in range(5000):
        b.add(stream("a"))
        b.add(stream("b", "stderr"))
    assert len(b._queue) <= 2 * 10_000 // 256 + 2


@pytest.mark.parametrize("masked", [True, False])
def test_every_held_chunk_is_charged_so_tiny_and_empty_chunks_stay_bounded(tmp_path, monkeypatch, masked):
    from ds_agents.kernel_agent import outputs

    monkeypatch.setattr(outputs, "MASK_HOLD_BYTES", 10_000)
    monkeypatch.setattr(outputs, "STREAM_FLUSH_BYTES", 10_000)
    b = builder(tmp_path, mask=masked)
    peak = 0
    for i in range(20_000):
        b.add(stream("" if i % 2 else "a"))
        if masked:
            peak = max(peak, sum(len(item["chunks"]) for item in b._queue))
        elif b._pending:
            peak = max(peak, len(b._pending["chunks"]))
    assert peak <= 10_000 // outputs.MASK_CHUNK_BYTES + 2


def test_displays_past_what_the_result_can_hold_are_not_held(tmp_path):
    b = builder(tmp_path, mask=True, result_bytes=2000)
    for _ in range(3000):
        b.add(display(**{"text/plain": "d" * 100}))
    assert len(b._queue) < 100
    assert len(json.dumps(b.finish())) <= 2000
    assert (tmp_path / f"cell_{CELL}.txt").read_text(encoding="utf-8").count("d" * 100) > 2900
