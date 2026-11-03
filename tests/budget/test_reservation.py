"""The arithmetic of the ledger without a database (docs/contracts/M1.md §7.3): quantities, `CapExceeded`, the cap check and the
80% rule."""
from decimal import Decimal

import pytest

from ds_agents.budget.kinds import UnknownLedgerKind, load_ledger_kinds
from ds_agents.budget.reservation import CapExceeded, Limit, crossed_80, quantities, quantity, refuse_over_cap, text
from ds_agents.engines.ledger import BudgetExceeded

D = Decimal


def test_a_quantity_is_a_decimal_of_eight_places():
    assert quantity(0.1) == D("0.1")
    assert str(quantity(0.1)) == "0.10000000"
    assert str(quantity(1)) == "1.00000000"
    assert str(quantity(D("500000000"))) == "500000000.00000000"
    assert quantity(0.1 + 0.2) == D("0.3")                  # from Decimal(str(x)): the float's own noise is not carried


@pytest.mark.parametrize("raw, expected", [
    ("0.000000005", "0.00000000"),     # a tie rounds to the even neighbour (ROUND_HALF_EVEN)
    ("0.000000015", "0.00000002"),
    ("0.000000025", "0.00000002"),
    ("0.000000035", "0.00000004"),
    ("0.000000006", "0.00000001"),
    ("0.123456789", "0.12345679"),
])
def test_quantities_round_half_even_at_the_eighth_place(raw, expected):
    assert text(quantity(D(raw))) == expected


def test_a_float_goes_through_its_shortest_repr():
    assert text(quantity(1.25e-07)) == "0.00000012"          # Decimal(str(x)) = 1.25E-7, an exact tie: the even neighbour


@pytest.mark.parametrize("zero", [0, 0.0, -0.0, D("0"), D("-0")])
def test_zero_is_a_quantity(zero):
    assert quantity(zero) == 0


@pytest.mark.parametrize("bad", [
    -1, -0.5, -1e-9, D("-1"), D("-0.000000001"),
    float("nan"), float("inf"), float("-inf"), D("NaN"), D("sNaN"), D("Infinity"), D("-Infinity"),
    "abc", "", None, True, 1e30,
], ids=repr)
def test_a_negative_or_non_finite_or_unreadable_quantity_is_a_value_error(bad):
    with pytest.raises(ValueError):
        quantity(bad)


def test_quantities_names_the_unknown_kind_and_the_known_ones():
    kinds = load_ledger_kinds()
    with pytest.raises(UnknownLedgerKind, match="llm_usdd") as err:
        quantities(kinds, {"llm_usd": 1, "llm_usdd": 1})
    assert "llm_calls" in str(err.value)
    assert isinstance(err.value, ValueError)


def test_quantities_keeps_the_order_and_normalises():
    got = quantities(load_ledger_kinds(), {"tool_calls": 2, "llm_usd": 0.5, "llm_calls": D("1")})
    assert list(got) == ["tool_calls", "llm_usd", "llm_calls"]
    assert [str(v) for v in got.values()] == ["2.00000000", "0.50000000", "1.00000000"]


def test_a_bad_quantity_in_quantities_is_a_value_error():
    with pytest.raises(ValueError):
        quantities(load_ledger_kinds(), {"llm_usd": float("nan")})


def test_text_is_fixed_point_with_eight_places():
    assert text(quantity("0.00000001")) == "0.00000001"       # str() would say 1E-8
    assert text(quantity(500000000)) == "500000000.00000000"
    assert text(quantity(0)) == "0.00000000"


def test_cap_exceeded_is_a_budget_exceeded_with_a_scope():
    exc = CapExceeded("llm_usd", D("10"), D("9.5"), D("1"), "day")
    assert isinstance(exc, BudgetExceeded) and isinstance(exc, RuntimeError)
    assert (exc.kind, exc.cap, exc.spent, exc.n, exc.scope) == ("llm_usd", 10.0, 9.5, 1.0, "day")
    assert "llm_usd" in str(exc) and "day" in str(exc)
    with pytest.raises(BudgetExceeded):
        raise exc


def limits(*triples) -> list[Limit]:
    return [Limit(scope, D(cap), D(used)) for scope, cap, used in triples]


def test_the_first_failing_limit_is_the_one_reported_in_order():
    both = limits(("step", 1, "0.5"), ("run", 10, "9.9"))
    with pytest.raises(CapExceeded) as err:
        refuse_over_cap("llm_usd", D("0.6"), both)
    assert err.value.scope == "step"
    with pytest.raises(CapExceeded) as err:
        refuse_over_cap("llm_usd", D("0.5"), both)          # exactly at the step cap is allowed; the run cap is not
    assert (err.value.scope, err.value.cap, err.value.spent, err.value.n) == ("run", 10.0, 9.9, 0.5)
    refuse_over_cap("llm_usd", D("0.1"), both)              # exactly at both caps


def test_a_zero_cap_refuses_every_positive_quantity():
    with pytest.raises(CapExceeded):
        refuse_over_cap("web_searches", D("0.00000001"), limits(("run", 0, 0)))


@pytest.mark.parametrize("before, after, cap, expected", [
    ("0.79", "0.80", "1", True),                  # exactly 80% counts
    ("0.79", "0.799", "1", False),
    ("0.80", "0.90", "1", False),                 # already there: no second warning
    ("0.50", "2.00", "1", True),                  # a jump past the cap crosses once
    ("2.39999999", "2.40000000", "3", True),      # 80% of 3 is exactly 2.4: decimal arithmetic, not floats
    ("2.39999999", "2.39999999", "3", False),
    ("0", "0", "0", False),                       # a zero cap is exhausted from the start, not crossed
    ("0", "5", "0", False),
    ("1", "0.5", "1", False),                     # used going down never crosses
])
def test_the_80_percent_rule(before, after, cap, expected):
    assert crossed_80(D(before), D(after), D(cap)) is expected
