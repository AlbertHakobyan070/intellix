"""Callback data (docs/contracts/M2a.md §9.5, `ds_agents.gateway.callbacks`): `<ns>:<action>:<arg>`, ASCII, at most 64 bytes."""
import pytest

from ds_agents.gateway.callbacks import format_callback, parse_callback

RUN = "run_01JAAAAAAAAAAAAAAAAAAAAAAA"


def test_a_run_button_round_trips():
    data = format_callback("run", "continue", RUN)
    assert data == f"run:continue:{RUN}" and len(data.encode()) <= 64
    assert parse_callback(data) == ("run", "continue", RUN)


@pytest.mark.parametrize("ns,action,arg", [
    ("a", "b", "c"), ("a" * 8, "b" * 16, "c" * 16), ("gate", "approve_all", "gate_01J-x_Y"), ("q", "skip", "A" * 40)])
def test_the_grammar_accepts_its_boundaries(ns, action, arg):
    assert parse_callback(format_callback(ns, action, arg)) == (ns, action, arg)


def test_the_longest_callback_that_fits_is_accepted():
    data = format_callback("run", "a" * 16, "b" * 40)                         # 3 + 1 + 16 + 1 + 40 = 61 bytes
    assert len(data) == 61 and parse_callback(data) == ("run", "a" * 16, "b" * 40)


@pytest.mark.parametrize("ns,action,arg", [
    ("", "a", "b"), ("a" * 9, "a", "b"), ("Run", "a", "b"), ("r1", "a", "b"), ("r", "", "b"), ("r", "a" * 17, "b"),
    ("r", "Act", "b"), ("r", "a-b", "b"), ("r", "a", ""), ("r", "a", "b" * 41), ("r", "a", "b c"), ("r", "a", "b:c"),
    ("r", "a", "é"), ("r", "a", "b\n")])
def test_format_refuses_what_the_grammar_refuses(ns, action, arg):
    with pytest.raises(ValueError):
        format_callback(ns, action, arg)


def test_format_refuses_more_than_64_bytes():
    with pytest.raises(ValueError, match="64"):
        format_callback("a" * 8, "b" * 16, "c" * 40)                          # 66 characters


@pytest.mark.parametrize("data", [
    "", "run", "run:cancel", "run:cancel:", "run:cancel:x:y", "Run:cancel:x", "run:Cancel:x", "run:cancel:x\n", " run:cancel:x",
    "run:cancel:é", "x" * 65, "run:cancel:" + "a" * 41, "a" * 9 + ":b:c"])
def test_parse_returns_none_for_anything_else(data):
    assert parse_callback(data) is None


def test_parse_returns_none_for_a_non_string():
    assert parse_callback(None) is None                                       # type: ignore[arg-type]
    assert parse_callback(b"run:cancel:x") is None                            # type: ignore[arg-type]
