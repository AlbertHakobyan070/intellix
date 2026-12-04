"""`dsa bench hermetic` (ADR-0019 C1 item 3; docs/contracts/M8.md 21.2 and 22.4): the hermetic gates of bench/gates.yaml in one
command. Hermetic: the child rounds, pytest and the trap observer are replaced; only the verdict logic and the exit are tested."""
from __future__ import annotations

from pathlib import Path

import pytest

from ds_agents import cli
from ds_agents.bench import gates as g
from ds_agents.bench import hermetic as h
from ds_agents.bench.models import BenchSetupError

ROOT = Path(__file__).resolve().parents[2]
PASS = {"a.one": {"g1": ("pass", "d1")}, "b.two": {"g1": ("pass", "d2")}}


@pytest.fixture
def stubs(monkeypatch: pytest.MonkeyPatch) -> dict:
    state = {"child": lambda seed: ({k: dict(v) for k, v in PASS.items()}, {}), "security": 0,
             "traps": lambda: (16, 16)}
    monkeypatch.setattr(h, "_child", lambda root, seed: state["child"](seed))
    monkeypatch.setattr(h, "_pytest", lambda root, files, *, pg: state["security"])
    monkeypatch.setattr(h, "_trap_counts", lambda root: state["traps"]())
    monkeypatch.delenv("DSA_TEST_PG_URL", raising=False)
    return state


def _by(report: g.GateReport) -> dict[str, g.GateResult]:
    return {r.gate: r for r in report.results}


def test_without_pg_names_replay_not_run_and_exits_zero(stubs: dict) -> None:
    rep = h.run(ROOT, without_pg=True)
    got = _by(rep)
    assert set(got) == {"cookbook_goldens", "plan_determinism", "replay_goldens", "security_injection", "trap_recall"}
    assert (got["replay_goldens"].status, got["replay_goldens"].reason) == ("not_run", "pg_unavailable")
    assert all(got[x].status == "pass" for x in got if x != "replay_goldens")
    assert rep.layer == "hermetic" and h.exit_of(rep, without_pg=True) == 0


def test_without_the_flag_a_not_run_gate_exits_one(stubs: dict) -> None:
    rep = h.run(ROOT, without_pg=False)
    assert _by(rep)["replay_goldens"].status == "not_run" and h.exit_of(rep, without_pg=False) == 1


def test_with_a_database_the_replay_gate_is_never_a_pass(stubs: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DSA_TEST_PG_URL", "postgresql://x@localhost/x")
    rep = h.run(ROOT, without_pg=False)
    assert _by(rep)["replay_goldens"].status == "fail" and h.exit_of(rep, without_pg=False) == 1


def test_a_failing_golden_fails_cookbook_goldens(stubs: dict) -> None:
    stubs["child"] = lambda seed: ({**PASS, "b.two": {"g1": ("fail", "d2")}}, {})
    rep = h.run(ROOT, without_pg=True)
    assert _by(rep)["cookbook_goldens"].status == "fail" and h.exit_of(rep, without_pg=True) == 1


def test_a_cookbook_that_could_not_be_tested_fails_cookbook_goldens(stubs: dict) -> None:
    stubs["child"] = lambda seed: (dict(PASS), {"c.three": "no_goldens: lists no goldens"})
    r = _by(h.run(ROOT, without_pg=True))["cookbook_goldens"]
    assert r.status == "fail" and r.reason == "c.three: no_goldens"


def test_digests_that_differ_between_hash_seeds_fail_plan_determinism(stubs: dict) -> None:
    stubs["child"] = lambda seed: ({"a.one": {"g1": ("pass", f"d{seed}")}}, {})
    rep = h.run(ROOT, without_pg=True)
    assert _by(rep)["plan_determinism"].status == "fail" and h.exit_of(rep, without_pg=True) == 1


def test_a_failing_security_file_fails(stubs: dict) -> None:
    stubs["security"] = 1
    assert _by(h.run(ROOT, without_pg=True))["security_injection"].status == "fail"


def test_trap_recall_below_the_bar_or_unreadable_fails(stubs: dict) -> None:
    stubs["traps"] = lambda: (8, 17)
    assert _by(h.run(ROOT, without_pg=True))["trap_recall"].status == "fail"

    def refused():
        raise BenchSetupError("held_out_missing", "no held_out.txt")

    stubs["traps"] = refused
    r = _by(h.run(ROOT, without_pg=True))["trap_recall"]
    assert (r.status, r.reason) == ("fail", "missing_input")


def test_the_command_prints_each_gate_and_exits_the_verdict(stubs: dict, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["bench", "hermetic", "--without-pg"]) == 0
    out = capsys.readouterr().out
    assert "replay_goldens: not_run(pg_unavailable)" in out and "cookbook_goldens: pass" in out
    assert cli.main(["bench", "hermetic"]) == 1


def test_the_child_reports_failing_goldens_and_refusals(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """The real `_child_main` output shape: a failing GoldenReport is ['fail', digest]; a CookbookTestError lands in errors."""
    import json
    import types

    from ds_agents import cli_cookbook as cc
    from ds_agents.plan import catalogue as cat

    def cb(status):
        return types.SimpleNamespace(spec=types.SimpleNamespace(status=status))

    # owner 2026-12-01 (L-167): the gate tests stable cookbooks only; a draft is never run
    cookbooks = {"a.one": cb("stable"), "b.two": cb("stable"), "c.draft": cb("draft")}
    monkeypatch.setattr(cat, "load_catalogue", lambda root: types.SimpleNamespace(cookbooks=cookbooks, issues=[]))

    def fake_run_pure(root, cookbook_id, *, checkout):
        assert cookbook_id != "c.draft"
        if cookbook_id == "b.two":
            raise cc.CookbookTestError("golden_invalid", "bad golden")
        rep = cc.GoldenReport(golden="g1", digest="d1")
        rep.add("compile", "fail", "x")
        return [rep]

    monkeypatch.setattr(cc, "run_pure", fake_run_pure)
    assert h._child_main(ROOT) == 0
    got = json.loads(capsys.readouterr().out)
    assert got == {"goldens": {"a.one": {"g1": ["fail", "d1"]}}, "errors": {"b.two": "golden_invalid: bad golden"}}
