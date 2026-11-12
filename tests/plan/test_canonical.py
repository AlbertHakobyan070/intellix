"""RFC 8785 canonical JSON, NFC, digests and round_computed (docs/contracts/M1.md section 2.4), and the pins in a step key (2.5).

The vectors of contracts/golden/jcs_rfc8785.v1.json are copied from the RFC; the rest are written by hand."""
from __future__ import annotations

import hashlib
import json
import math
import struct
from datetime import datetime
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ds_agents.plan.canonical import CanonicalizationError, digest, jcs, nfc, round_computed, step_key
from ds_agents.plan.ir import Pins, PlanRevision

from .golden import load

RFC = load("jcs_rfc8785.v1.json")


# --- the RFC 8785 vectors ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", RFC["numbers"], ids=lambda c: c["ieee754_hex"])
def test_rfc8785_number_vectors(case):
    x = struct.unpack(">d", bytes.fromhex(case["ieee754_hex"]))[0]
    if "error" in case:
        with pytest.raises(CanonicalizationError):
            jcs(x)
    else:
        assert jcs(x) == case["jcs"].encode("ascii")
        assert jcs([x]) == b"[" + case["jcs"].encode("ascii") + b"]"


def test_rfc8785_members_sort_by_utf16_code_units():
    section = RFC["sorting"]
    out = json.loads(jcs(json.loads(section["input_json"])))     # json.loads keeps the order of the canonical text
    assert list(out.values()) == section["expected_value_order"]


def test_rfc8785_sample_bytes():
    sample = RFC["sample"]
    assert jcs(json.loads(sample["input_json"])).hex() == sample["expected_utf8_hex"]


@pytest.mark.parametrize("case", RFC["errors"], ids=lambda c: c["error"])
def test_rfc8785_error_vectors(case):
    with pytest.raises(CanonicalizationError):
        jcs(json.loads(case["input_json"]))


# --- jcs: structure, strings, numbers, errors ---------------------------------------------------------------------

def test_jcs_has_no_whitespace_and_sorts_every_level():
    assert jcs({"b": {"d": 1, "c": 2}, "a": [True, None, "x"]}) == b'{"a":[true,null,"x"],"b":{"c":2,"d":1}}'
    assert jcs([]) == b"[]" and jcs({}) == b"{}"


def test_jcs_tuples_are_arrays_and_bool_is_not_int():
    assert jcs((1, (2, 3))) == b"[1,[2,3]]"
    assert jcs([True, False, 1, 0]) == b"[true,false,1,0]"


def test_jcs_sorts_by_utf16_not_by_code_point():
    # U+1F600 is D83D DE00 in UTF-16 and sorts before U+FF5E (FF5E); by code point it would come after
    assert jcs({"\uff5e": 2, "\U0001f600": 1}) == '{"\U0001f600":1,"\uff5e":2}'.encode()


def test_jcs_string_escapes():
    text = "\x00\x1a\x08\t\n\x0c\r\"\\/\x7f"
    assert jcs(text) == b'"\\u0000\\u001a\\b\\t\\n\\f\\r\\"\\\\/\x7f"'
    assert jcs("\u20ac") == b'"\xe2\x82\xac"' and jcs("\U0001f600") == '"\U0001f600"'.encode()


def test_jcs_never_normalises_unicode():
    assert jcs("e\u0301") == '"e\u0301"'.encode() != jcs("\u00e9")


@pytest.mark.parametrize("x, text", [
    (-0.0, "0"), (0.0, "0"), (1.0, "1"), (-2.5, "-2.5"), (0.1 + 0.2, "0.30000000000000004"),
    (1e20, "100000000000000000000"), (1e21, "1e+21"), (1.5e300, "1.5e+300"), (1e-6, "0.000001"), (1e-7, "1e-7"),
    (123456789012345680000.0, "123456789012345680000"), (5e-324, "5e-324"), (0.01, "0.01"), (400000.0, "400000"),
])
def test_jcs_floats_are_ecmascript_numbers(x, text):
    assert jcs(x) == text.encode()


def test_jcs_integer_range_is_ijson():
    assert jcs(2**53 - 1) == b"9007199254740991" and jcs(-(2**53 - 1)) == b"-9007199254740991"
    for n in (2**53, -(2**53), 10**30):
        with pytest.raises(CanonicalizationError):
            jcs(n)


@pytest.mark.parametrize("bad", [
    float("nan"), float("inf"), -float("inf"), "\ud800", {"\ud800": 1}, {1: "a"}, {None: 1}, {"a": {1, 2}}, b"x", Decimal("1"),
    object(), datetime(2026, 1, 1), {"a": [1, float("nan")]}, ("x", "\udfff"),
], ids=repr)
def test_jcs_refuses(bad):
    with pytest.raises(CanonicalizationError):
        jcs(bad)


def test_canonicalization_error_is_a_value_error():
    assert issubclass(CanonicalizationError, ValueError)


@settings(deadline=None)
@given(st.floats(allow_nan=False, allow_infinity=False))
def test_jcs_float_round_trips(x):
    assert float(jcs(x)) == x


@settings(deadline=None)
@given(st.floats(min_value=1e-4, max_value=1e16, exclude_max=True)
       | st.floats(min_value=-1e16, max_value=-1e-4, exclude_min=True))
def test_jcs_float_matches_python_repr_where_the_notations_agree(x):
    # between 1e-4 and 1e16 Python's repr and ECMAScript both print the shortest digits in plain notation
    expected = repr(x)
    if expected.endswith(".0"):
        expected = expected[:-2]
    assert jcs(x).decode() == expected


# --- nfc and digest --------------------------------------------------------------------------------------------------

def test_nfc_normalises_values_and_keys_and_keeps_container_types():
    out = nfc({"e\u0301": ("a\u030a", ["o\u0308"])})
    assert out == {"\u00e9": ("\u00e5", ["\u00f6"])}
    assert isinstance(out["\u00e9"], tuple) and isinstance(out["\u00e9"][1], list)


def test_nfc_returns_a_copy_and_leaves_other_values_alone():
    original = {"a": [1, 2.5, True, None]}
    out = nfc(original)
    assert out == original and out is not original and out["a"] is not original["a"]
    assert nfc(5) == 5 and nfc(None) is None


def test_nfc_refuses_keys_that_collide():
    with pytest.raises(CanonicalizationError):
        nfc({"\u00e9": 1, "e\u0301": 2})


@pytest.mark.parametrize("bad", [
    {1, 2}, frozenset({"a", "b"}), set(), {"k": {"a"}}, ["x", frozenset({1})], ({"a"},), {"k": [{"k2": ({1},)}]},
], ids=repr)
def test_nfc_and_digest_refuse_a_set_wherever_it_hides(bad):
    # a model turns a set into a tuple in iteration order, which for strings follows PYTHONHASHSEED: one input, many digests
    with pytest.raises(CanonicalizationError, match="set"):
        nfc(bad)
    with pytest.raises(CanonicalizationError):
        digest(bad)


@pytest.mark.parametrize("bad", [
    "\ud800", "\udfff", "ok\udc80ok", {"\ud800": 1}, {"k": {"\udbff": 1}}, ["x", {"k\ud83d": 1}], ("a", ("\udc00",)),
], ids=repr)
def test_nfc_and_digest_refuse_a_lone_surrogate_in_a_key_or_a_value(bad):
    # pydantic dumps a lone surrogate in a dict key as U+FFFD, so two plans differing only in such a key would share a digest
    with pytest.raises(CanonicalizationError, match="surrogate"):
        nfc(bad)
    with pytest.raises(CanonicalizationError):
        digest(bad)


def test_nfc_keeps_a_supplementary_plane_character_which_is_not_a_surrogate_in_python():
    assert nfc({"\U0001f600": ["\U0001f601"]}) == {"\U0001f600": ["\U0001f601"]}
    assert nfc({"e\u0301\U0001f600": 1}) == {"\u00e9\U0001f600": 1}


def test_digest_is_sha256_of_the_canonical_form():
    assert digest({}) == "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"
    assert digest({"a": 1}) == "015abd7f5cc57a2dd94b7590f04ad8084273905ee33ec5cebeae62276a97f862"
    assert digest({"b": 2, "a": [1.0]}) == hashlib.sha256(b'{"a":[1],"b":2}').hexdigest()


def test_digest_normalises_but_jcs_does_not():
    assert digest("e\u0301") == digest("\u00e9")
    assert digest({"e\u0301": 1}) == digest({"\u00e9": 1})


def test_digest_inherits_jcs_errors():
    with pytest.raises(CanonicalizationError):
        digest({"a": float("nan")})


# --- round_computed ----------------------------------------------------------------------------------------------------

def test_round_computed_normalises_to_twelve_significant_digits():
    assert round_computed(0.1 + 0.2) == 0.3
    assert round_computed(1 / 3) == 0.333333333333
    assert round_computed(123456789.123456789) == 123456789.123
    assert round_computed(2.0 / 3.0 * 1e-9) == 6.66666666667e-10


def test_round_computed_keeps_small_values_and_exact_ones():
    assert round_computed(5e-7) == 5e-7
    assert round_computed(1e-300) == 1e-300
    assert round_computed(0.05) == 0.05
    assert round_computed(0.0) == 0.0 and math.copysign(1, round_computed(-0.0)) == -1.0
    assert round_computed(1e22) == 1e22


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_round_computed_refuses_non_finite(bad):
    with pytest.raises(CanonicalizationError):
        round_computed(bad)


@settings(deadline=None)
@given(st.floats(allow_nan=False, allow_infinity=False, min_value=-1e300, max_value=1e300))
def test_round_computed_is_idempotent_and_relative_error_is_small(x):
    r = round_computed(x)
    assert round_computed(r) == r
    assert abs(r - x) <= abs(x) * 5.1e-12


# --- step_key dumps the pins without their defaults (M1-D38) ----------------------------------------------------------------

PLAN = load("digests.v1.json")["plan"]
EMPTY_PINS = {"engines_snapshot": "0" * 64, "cookbooks": [], "skills": [], "tables": [], "images": [], "seed_root": 0}


@pytest.mark.parametrize("pins", [EMPTY_PINS, PLAN["pins"]], ids=["empty_tuples", "filled_tuples"])
def test_a_full_pins_dumps_the_same_with_or_without_defaults(pins):
    """Every Pins field but the defaulted `prompts` (M5a section 2) is required, so `exclude_defaults` drops only that one, while
    it is empty, and no stored step key changes; a plan that pins prompts keeps them in the dump."""
    model = Pins.model_validate(pins)
    full = model.model_dump(mode="json", exclude={"seed_root"})
    assert full.pop("prompts") == []
    assert model.model_dump(mode="json", exclude={"seed_root"}, exclude_defaults=True) == full
    pinned = Pins.model_validate({**pins, "prompts": [["protocol", "1" * 64]]})
    assert pinned.model_dump(mode="json", exclude_defaults=True)["prompts"] == [["protocol", "1" * 64]]


@pytest.mark.parametrize("prompts", [[["protocol", "1" * 64], ["charter:analyst", "2" * 64]],      # not sorted
                                     [["protocol", "1" * 64], ["protocol", "2" * 64]],             # a name twice
                                     [["charter:Analyst", "1" * 64]], [["whatever", "1" * 64]]])   # not a prompt name
def test_pins_prompts_are_sorted_unique_and_named(prompts):
    with pytest.raises(ValueError):
        Pins.model_validate({**EMPTY_PINS, "prompts": prompts})


def test_the_defaulted_m5a_fields_are_out_of_a_plans_dump_and_so_its_digest():
    plan = PlanRevision.model_validate(PLAN)
    dumped = plan.model_dump(mode="json", exclude_defaults=True)
    assert "prompts" not in dumped["pins"]
    assert not {"auto_approve_confirmatory", "report_auto_window_s"} & set(dumped["policy"])


class _FuturePins(Pins):
    """Pins as a later milestone might extend them: a new field with a default."""

    future_pin: str = "none"


def _plan_with(pins: Pins) -> PlanRevision:
    return PlanRevision.model_validate({**PLAN, "pins": pins})


def _keys(plan: PlanRevision) -> list[str]:
    return [step_key(plan=plan, step_id=s.id, inputs={}, image=None) for s in plan.steps]


def test_a_pin_added_later_with_its_default_re_keys_nothing():
    old, new = _plan_with(Pins.model_validate(PLAN["pins"])), _plan_with(_FuturePins.model_validate(PLAN["pins"]))
    assert type(new.pins) is _FuturePins and new.pins.future_pin == "none"       # pydantic keeps the subclass instance
    assert _keys(new) == _keys(old)


def test_a_pin_added_later_re_keys_every_step_once_a_plan_sets_it():
    old = _plan_with(Pins.model_validate(PLAN["pins"]))
    used = _plan_with(_FuturePins.model_validate({**PLAN["pins"], "future_pin": "gpu"}))
    assert type(used.pins) is _FuturePins and used.pins.future_pin == "gpu"
    assert not set(_keys(used)) & set(_keys(old))
