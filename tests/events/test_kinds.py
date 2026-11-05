"""The event kinds (docs/contracts/M1.md §8.1): the data files, the loader, and `kinds.d` against `core.event_kinds`."""
import json
import re
from importlib import resources

import pytest

from ds_agents.events import kinds
from ds_agents.events.kinds import KindRegistryError, load_event_kinds

KIND = r"^[a-z_]+(\.[a-z0-9_]+)+$"


def kinds_file(piece: str, *names: str, file: str | None = None) -> tuple[str, str]:
    doc = {"piece": piece, "migration": f"00xx_{piece.lower()}.sql", "kinds": list(names)}
    return file or f"{piece}.json", json.dumps(doc)


def sql_0005_event_kinds() -> dict[str, str]:
    """The (kind, since) pairs of 0005's INSERT INTO core.event_kinds, read from the migration file itself."""
    sql = (resources.files("ds_agents.db.migrations") / "0005_kinds_v1.sql").read_text(encoding="utf-8")
    block = sql.split("INSERT INTO core.event_kinds", 1)[1].split(";", 1)[0]
    return dict(re.findall(r"\('([a-z_0-9.]+)', '(M[0-9]+[a-z]?)'\)", block))


def test_the_m1_file_holds_exactly_the_kinds_of_0005():
    expected = sql_0005_event_kinds()
    assert len(expected) > 50                                  # the regex found the block
    assert {kind: piece for kind, piece in load_event_kinds().items() if piece == "M1"} == expected   # M2b B-1


def test_a_kind_maps_to_its_piece():
    loaded = load_event_kinds()
    assert loaded["run.fenced"] == loaded["llm.call"] == loaded["step.queued"] == "M1"


def test_v1_holds_the_adr_0001_kinds_and_every_kind_this_wp_models():
    from ds_agents.events.models import EVENT_MODELS

    loaded = load_event_kinds()
    assert {"run.fenced", "call.reissued_uncommitted", "step.queued"} <= set(loaded)
    assert set(EVENT_MODELS) <= set(loaded)


def test_every_kind_of_the_m1_file_matches_the_kind_pattern():
    assert all(re.fullmatch(KIND, kind) for kind in load_event_kinds())


@pytest.mark.parametrize("bad", ["Run.created", "run", "run.Created", "run.", "run..x", "1run.x", "run-x.y", "run.x-y", "", ".x"])
def test_a_kind_that_does_not_match_the_pattern_raises(monkeypatch, bad):
    monkeypatch.setattr(kinds, "_files", lambda: [kinds_file("M1", bad)])
    with pytest.raises(KindRegistryError, match="kind"):
        load_event_kinds()


def test_a_kind_defined_in_two_files_raises(monkeypatch):
    monkeypatch.setattr(kinds, "_files", lambda: [kinds_file("M1", "run.created"), kinds_file("M2", "run.created")])
    with pytest.raises(KindRegistryError, match="run.created"):
        load_event_kinds()


def test_a_kind_listed_twice_in_one_file_raises(monkeypatch):
    monkeypatch.setattr(kinds, "_files", lambda: [kinds_file("M1", "run.created", "run.created")])
    with pytest.raises(KindRegistryError, match="run.created"):
        load_event_kinds()


def test_a_file_whose_piece_differs_from_its_name_raises(monkeypatch):
    monkeypatch.setattr(kinds, "_files", lambda: [kinds_file("M3", "run.created", file="M2.json")])
    with pytest.raises(KindRegistryError, match="M2.json"):
        load_event_kinds()


def test_a_later_piece_adds_kinds_with_a_file_of_its_own_and_edits_no_m1_file(monkeypatch):
    real = kinds._files()
    before = set(load_event_kinds())
    monkeypatch.setattr(kinds, "_files", lambda: [*real, kinds_file("M7", "gpu.slot_granted", "gpu.slot_lost")])
    loaded = load_event_kinds()
    assert set(loaded) == before | {"gpu.slot_granted", "gpu.slot_lost"}   # M2b B-1: the real files, plus M7's
    assert loaded["gpu.slot_granted"] == "M7" and loaded["run.created"] == "M1"


def test_the_files_are_read_through_the_package_resources():
    names = [name for name, _ in kinds._files()]
    assert "M1.json" in names and names == sorted(names)


async def test_kinds_d_equals_core_event_kinds(pg_conn):
    cur = await pg_conn.execute("SELECT kind, since FROM core.event_kinds")
    assert dict(await cur.fetchall()) == dict(load_event_kinds())
