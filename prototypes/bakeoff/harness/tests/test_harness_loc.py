"""scripts/loc.py: blank, comment-only and tests/ lines are excluded; docstrings count."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

LOC = Path(__file__).resolve().parents[4] / "scripts" / "loc.py"
spec = importlib.util.spec_from_file_location("loc_script", LOC)
loc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loc)


@pytest.fixture
def tree(tmp_path):
    def put(rel, text):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    put("a.py", '"""doc\nstring"""\n\n# comment\nx = 1  # trailing comments still count\n    # indented comment\ny = 2\n')  # 4
    put("pkg/b.py", "def f():\n    return 1\n\n\n")  # 2
    put("pkg/tests/test_b.py", "def test():\n    assert True\n")  # excluded
    put("tests/test_top.py", "x = 1\n")  # excluded
    put("pkg/__pycache__/c.py", "x = 1\n")  # excluded
    put("notes.txt", "not python\n")  # excluded
    put("my_tests/d.py", "x = 1\n")  # 1 (only a `tests` dir is excluded)
    return tmp_path


def test_count_on_a_fixture_tree(tree):
    assert loc.count(tree) == (3, 7)


def test_cli_text_and_json(tree):
    out = subprocess.run([sys.executable, str(LOC), str(tree)], capture_output=True, text=True, check=True).stdout
    assert out.strip() == f"{tree}: 7 lines in 3 files"
    js = subprocess.run([sys.executable, str(LOC), str(tree), "--json"], capture_output=True, text=True, check=True).stdout
    assert json.loads(js) == {"path": str(tree), "files": 3, "loc": 7}


def test_cli_rejects_a_missing_directory(tmp_path):
    p = subprocess.run([sys.executable, str(LOC), str(tmp_path / "nope")], capture_output=True, text=True)
    assert p.returncode == 2


def test_runner_loc_skips_the_dbos_only_criteria_file(tmp_path, monkeypatch):
    from harness import run
    proto = tmp_path / "prototypes" / "bakeoff" / "proto_dbos"
    (proto).mkdir(parents=True)
    (proto / "worker.py").write_text("x = 1" + chr(10) + "y = 2" + chr(10), encoding="utf-8")
    (proto / "criteria.py").write_text(("a = 1" + chr(10)) * 50, encoding="utf-8")
    other = tmp_path / "prototypes" / "bakeoff" / "proto_langgraph"
    other.mkdir()
    (other / "criteria.py").write_text(("a = 1" + chr(10)) * 5, encoding="utf-8")
    monkeypatch.setattr(run, "ROOT", tmp_path)
    monkeypatch.setattr(run, "LOC_SCRIPT", LOC)
    assert run._load_loc("prototypes/bakeoff/proto_dbos").loc == 2
    assert run._load_loc("prototypes/bakeoff/proto_langgraph").loc == 5


def test_runner_worker_ids_are_unique_across_criteria(tmp_path):
    from harness import run

    class Rec:
        def close_drives(self, wid): ...

    class Ad:
        def worker_argv(self):
            return [sys.executable, "-c", "import os;print(os.environ['BAKEOFF_WORKER_ID'])"]

    ids = []
    with (tmp_path / "log").open("w") as log:
        for cid in (2, 3):
            spawn = run.make_spawn(Ad(), {}, Rec(), log, cid)
            for _ in range(2):
                w = spawn("")
                w.wait(30)
                ids.append(w.worker_id)
    assert len(set(ids)) == 4 and ids[0].startswith("c2-") and ids[2].startswith("c3-")


def test_cancel_pending_cancels_leftover_dbos_workflows(monkeypatch):
    import types

    from harness import db

    sql = []

    class Cur:
        rowcount = 2

        def fetchone(self):
            return ("dbos.workflow_status",)

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a): ...

        def execute(self, q, *a):
            sql.append(q)
            return Cur()

    monkeypatch.setitem(sys.modules, "psycopg", types.SimpleNamespace(connect=lambda *a, **k: Conn()))
    assert db.cancel_pending("postgresql://x") == 2
    assert "CANCELLED" in sql[-1] and "PENDING" in sql[-1]


@pytest.mark.parametrize("proto,expected", [("dbos", 2), ("langgraph", 0)])
def test_runner_cancels_pending_after_each_dbos_criterion(tmp_path, monkeypatch, proto, expected):
    import types

    from harness import run
    from harness.results import CriterionResult

    calls = []
    monkeypatch.setattr(run, "ROOT", tmp_path)
    monkeypatch.setattr(run, "RESULTS", tmp_path / "results")
    monkeypatch.setenv("DSA_BAKEOFF_DB_URL", "postgresql://x")
    monkeypatch.setattr(run.db, "reset", lambda url: ("b", "sys-url"))
    monkeypatch.setattr(run.db, "cancel_pending", lambda u: calls.append(u) or 0)
    adapter = types.SimpleNamespace(setup=lambda env: None, extra_criteria=lambda: {})
    monkeypatch.setattr(run.importlib, "import_module", lambda n: types.SimpleNamespace(ADAPTER=adapter))
    monkeypatch.setattr(run, "load_plan", lambda: None)
    monkeypatch.setattr(run, "PgRecorder", lambda *a: None)
    monkeypatch.setattr(run, "Ctx", lambda *a: types.SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(run, "make_spawn", lambda *a: None)
    monkeypatch.setattr(run.importlib.metadata, "version", lambda d: "0")
    monkeypatch.setattr(run, "_load_loc", lambda p: None)
    ok = lambda ctx: CriterionResult(id=1, name="x", status="pass", evidence="e")  # noqa: E731
    monkeypatch.setattr(run, "SHARED", {1: ok, 2: ok})
    monkeypatch.setattr(run, "BakeoffResult", lambda **k: types.SimpleNamespace(model_dump_json=lambda: "{}"))
    run.main(["--proto", proto, "--criteria", "1,2", "--out", str(tmp_path / "o.json")])
    assert calls == ["sys-url"] * expected
