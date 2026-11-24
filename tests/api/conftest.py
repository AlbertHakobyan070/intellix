"""The api tests never reach the live inbox (L-154).

`server.setup_modules` starts the upload sweep (`api.uploads.setup`), which reads `paths().inbox / "uploads"`. A test that sets
no `DS_AGENTS_HOME` resolves that under the live `DEFAULT_HOME`: once a live upload existed there, test_sse, test_studio_api
and test_server logged `the upload sweep failed` (their fake pool refused the sweep's query), and an old enough file could
have been removed by a test. Here the uploads root under the default home becomes the test's own `tmp_path`; a test that sets
its own `DS_AGENTS_HOME` (test_uploads and the other upload tests) keeps it."""
from __future__ import annotations

from pathlib import Path

import pytest

from ds_agents import config
from ds_agents.api import uploads


@pytest.fixture(autouse=True)
def _uploads_root_off_the_live_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    live = Path(config.DEFAULT_HOME).resolve()
    real = uploads._root

    def root() -> Path:
        path = real()
        return tmp_path / "uploads" if path.resolve().is_relative_to(live) else path

    monkeypatch.setattr(uploads, "_root", root)
