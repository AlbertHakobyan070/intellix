"""Identifiers (docs/contracts/M2a.md §5.5, `ds_agents.ids`): ULIDs and the run id a command derives."""
import hashlib
import re

import pytest

from ds_agents import ids, payloads
from ds_agents.plan.ir import RUN_ID


def reference_ulid(ms: int, entropy: bytes) -> str:
    """The same encoding written another way: divmod by 32 from the least significant digit."""
    value = (ms << 80) | int.from_bytes(entropy, "big")
    digits = []
    for _ in range(26):
        value, digit = divmod(value, 32)
        digits.append(ids.CROCKFORD[digit])
    return "".join(reversed(digits))


def test_the_alphabet_is_crockfords():
    assert len(ids.CROCKFORD) == 32 and len(set(ids.CROCKFORD)) == 32
    assert not set("ILOU") & set(ids.CROCKFORD)
    assert ids.CROCKFORD == "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def test_the_extremes():
    assert ids.ulid(0, bytes(10)) == "0" * 26
    assert ids.ulid(2**48 - 1, b"\xff" * 10) == "7" + "Z" * 25            # 128 bits in 26 digits: the first holds 3


@pytest.mark.parametrize("ms,entropy", [
    (0, b"\x00" * 9 + b"\x01"), (1, bytes(10)), (1_700_000_000_000, bytes(range(10))),
    (1_700_000_000_501, hashlib.sha256(b"x").digest()[:10]), (2**47, b"\x80" + bytes(9)), (2**48 - 1, bytes(range(10, 20)))])
def test_ulid_matches_an_independent_encoding(ms, entropy):
    got = ids.ulid(ms, entropy)
    assert got == reference_ulid(ms, entropy) and len(got) == 26 and set(got) <= set(ids.CROCKFORD)


def test_the_first_ten_digits_are_the_time():
    ms = 1_700_000_123_456
    time_part = ids.ulid(ms, bytes(10))[:10]
    assert sum(ids.CROCKFORD.index(c) << (5 * (9 - i)) for i, c in enumerate(time_part)) == ms


def test_ulids_sort_by_time_first():
    entropy = b"\xff" * 10
    earlier, later = ids.ulid(1_700_000_000_000, entropy), ids.ulid(1_700_000_000_001, bytes(10))
    assert earlier < later


@pytest.mark.parametrize("ms,entropy", [(-1, bytes(10)), (2**48, bytes(10)), (0, bytes(9)), (0, bytes(11)), (0, "x" * 10)])
def test_ulid_refuses_bad_input(ms, entropy):
    with pytest.raises((ValueError, TypeError)):
        ids.ulid(ms, entropy)


def test_ulid_refuses_a_non_integer_time():
    with pytest.raises(ValueError):
        ids.ulid(1.5, bytes(10))                                          # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ids.ulid(True, bytes(10))                                         # type: ignore[arg-type]


def test_new_ulid_takes_the_time_it_is_given_and_random_entropy():
    a, b = ids.new_ulid(1_700_000_000_000), ids.new_ulid(1_700_000_000_000)
    assert a[:10] == b[:10] == ids.ulid(1_700_000_000_000, bytes(10))[:10] and a != b


def test_a_run_id_for_a_command_is_deterministic_and_well_formed():
    first = ids.run_id_for_command(5, 1_700_000_000_000)
    assert first == ids.run_id_for_command(5, 1_700_000_000_000)
    assert re.fullmatch(RUN_ID, first)
    assert first == "run_" + reference_ulid(1_700_000_000_000, hashlib.sha256(b"dsa:run:command:5").digest()[:10])


def test_a_run_id_differs_by_command_and_by_time():
    base = ids.run_id_for_command(5, 1_700_000_000_000)
    assert ids.run_id_for_command(6, 1_700_000_000_000) != base
    assert ids.run_id_for_command(5, 1_700_000_000_001) != base
    assert ids.run_id_for_command(5, 1_700_000_000_000)[:14] == base[:14]       # the time digits are the same


def test_short_ref_is_the_payloads_one():
    assert ids.short_ref is payloads.short_ref
