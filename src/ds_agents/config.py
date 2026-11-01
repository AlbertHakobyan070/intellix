"""Configuration loader. Secrets come from ``.env`` / the environment, never
from code or config files (ARGUS rule: files hold env var *names*).

Filesystem-neutral on purpose: nothing here creates directories, so hermetic
tests and CI (no ``A:`` drive) work. Writers create their folders lazily.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

# The repo root: three levels above this file (src/ds_agents/config.py).
# override=False: variables already set in the process environment win.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(_PROJECT_ROOT / ".env", override=False)

DEFAULT_HOME = "A:/DS_Agents"


def _path_env(name: str, default: str | Path) -> Path:
    """A path from the environment with a leading ``~`` expanded (an
    unexpanded ``~/x`` would silently become a literal "~" folder)."""
    raw = os.environ.get(name) or str(default)
    return Path(raw).expanduser()


@dataclass(frozen=True)
class Paths:
    """The ``DS_AGENTS_HOME`` layout (docs/TRD.md §Storage layout). Every
    file the system writes lives under ``home``; databases that SQLite-style
    engines would corrupt in a synced folder are never placed in one."""

    home: Path

    @property
    def config(self) -> Path:
        return self.home / "config"

    @property
    def projects(self) -> Path:
        return self.home / "projects"

    @property
    def runs(self) -> Path:
        return self.home / "runs"

    @property
    def datasets(self) -> Path:
        return self.home / "datasets"

    @property
    def artifacts(self) -> Path:
        return self.home / "artifacts"

    @property
    def reports(self) -> Path:
        return self.home / "reports"

    @property
    def cookbooks(self) -> Path:
        return self.home / "cookbooks"

    @property
    def sandboxes(self) -> Path:
        return self.home / "sandboxes"

    @property
    def logs(self) -> Path:
        return self.home / "logs"

    @property
    def state(self) -> Path:
        return self.home / "state"

    @property
    def cache(self) -> Path:
        return self.home / "cache"


def paths() -> Paths:
    return Paths(home=_path_env("DS_AGENTS_HOME", DEFAULT_HOME))
