"""The ledger kinds (docs/contracts/M1.md §7.1): the data files, the loader, and `kinds.d` against `core.ledger_kinds`."""
import json
from decimal import Decimal

import pytest

from ds_agents.budget import kinds
from ds_agents.budget.kinds import LedgerKindError, load_ledger_kinds

D = Decimal
TIERS = ("T0", "T1", "T2", "T3")
# docs/TRD.md "Budgets", transcribed here on its own (not read from the JSON), with egress_bytes in decimal bytes (§7.1)
TRD_TABLE = {
    "llm_usd": ("usd", ["0.03", "0.25", "3.00", "10.00"]),
    "llm_calls": ("count", [3, 30, 300, 1000]),
    "sandbox_seconds": ("cpu_s", [0, 600, 3600, 14400]),
    "web_searches": ("count", [0, 5, 40, 120]),
    "web_fetches": ("count", [0, 5, 40, 120]),
    "noetrix_queries": ("count", [6, 20, 120, 300]),
    "argus_runs": ("count", [0, 0, 1, 2]),
    "plan_repairs": ("count", [0, 1, 3, 5]),
    "tool_calls": ("count", [0, 30, 300, 1000]),
    "egress_bytes": ("bytes", [0, 0, 500_000_000, 5_000_000_000]),
}


def kinds_file(piece: str, **kind_specs) -> tuple[str, str]:
    doc = {"piece": piece, "migration": f"00xx_{piece.lower()}.sql", "kinds": kind_specs}
    return f"{piece}.json", json.dumps(doc)


def spec(unit: str = "count", **caps) -> dict:
    return {"unit": unit, "caps": {t: caps.get(t, 0) for t in TIERS}}


def test_the_m1_file_holds_exactly_the_trd_table():
    loaded = load_ledger_kinds()
    assert {k for k, v in loaded.items() if v.piece == "M1"} == set(TRD_TABLE)
    for kind, (unit, caps) in TRD_TABLE.items():
        assert loaded[kind].unit == unit, kind
        assert [loaded[kind].caps[t] for t in TIERS] == [D(str(c)) for c in caps], kind
        assert loaded[kind].piece == "M1", kind


def test_caps_are_exact_decimals_not_floats():
    caps = load_ledger_kinds()["llm_usd"].caps
    assert all(isinstance(c, Decimal) for c in caps.values())
    assert caps["T0"] == D("0.03")
    assert str(caps["T0"]) == "0.03"                       # parsed from the file's text, so 0.03 and not 0.0299999...


def test_every_kind_has_a_cap_for_every_tier():
    assert all(set(kind.caps) == set(TIERS) for kind in load_ledger_kinds().values())


def test_a_kind_defined_in_two_files_raises(monkeypatch):
    monkeypatch.setattr(kinds, "_files", lambda: [kinds_file("M1", web_searches=spec()), kinds_file("M2", web_searches=spec())])
    with pytest.raises(LedgerKindError, match="web_searches"):
        load_ledger_kinds()


def test_a_later_piece_adds_kinds_with_a_file_of_its_own_and_edits_no_m1_file(monkeypatch):
    real = kinds._files()
    monkeypatch.setattr(kinds, "_files", lambda: [*real, kinds_file("M7", gpu_seconds=spec("cpu_s", T3=99))])
    loaded = load_ledger_kinds()
    assert set(loaded) == set(TRD_TABLE) | {"argus_usd", "judge_usd", "gpu_seconds"}
    assert loaded["gpu_seconds"].piece == "M7"
    assert loaded["gpu_seconds"].caps["T3"] == D(99)


async def test_kinds_d_equals_core_ledger_kinds(pg_conn):
    cur = await pg_conn.execute("SELECT kind, unit, since FROM core.ledger_kinds")
    table = set(await cur.fetchall())
    assert table == {(name, kind.unit, kind.piece) for name, kind in load_ledger_kinds().items()}
