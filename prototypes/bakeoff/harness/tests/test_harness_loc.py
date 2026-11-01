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
