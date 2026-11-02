"""Finding 18: `-m live` with only skips exits non-zero."""

import subprocess
import sys


def test_live_run_with_only_skips_fails(tmp_path):
    (tmp_path / "test_x.py").write_text(
        "import pytest\npytestmark = pytest.mark.live\n@pytest.mark.skip\ndef test_a(): pass\n")
    (tmp_path / "conftest.py").write_text(open(__file__.replace("test_dbos_live_gate", "conftest"), encoding="utf-8").read())
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = live\n")
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-m", "live", "-p", "no:cacheprovider"], cwd=tmp_path,
                       capture_output=True, text=True)
    assert r.returncode == 1, r.stdout
