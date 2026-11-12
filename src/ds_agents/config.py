"""Configuration loader. Secrets come from ``.env`` / the environment, never
from code or config files (ARGUS rule: files hold env var *names*).

Filesystem-neutral on purpose: nothing here creates directories, so hermetic
tests and CI (no ``A:`` drive) work. Writers create their folders lazily.

``paths()`` is the one place that knows where things live (docs/contracts/M1.md §4). The layout has two views,
chosen by ``DSA_PATHS_VIEW`` (``host``, the default, or ``container``): the Windows host sees the git checkout
``<home>/app`` and the ``<home>/runtime`` tree; a container sees the flat compose mounts under ``DS_AGENTS_HOME``
(``/srv/dsa``). The CAS and the hot project volume are Docker named volumes (ADR-0003, ADR-0009) that exist only in
the container view; on the host they raise ``PathUnavailable`` instead of a made-up path.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

from dotenv import load_dotenv

# The repo root: three levels above this file (src/ds_agents/config.py).
# override=False: variables already set in the process environment win.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(_PROJECT_ROOT / ".env", override=False)

DEFAULT_HOME = "A:/DS_Agents"

PathsView = Literal["host", "container"]

# PROJECT_ID of docs/contracts/M1.md §2.1, matched with fullmatch (a "$" anchor would accept a trailing newline).
_PROJECT_ID = re.compile(r"[a-z0-9][a-z0-9-]{1,39}")


class PathUnavailable(RuntimeError):
    """A container-only path (the CAS, the hot project volume) was asked for in the host view."""


def _path_env(name: str, default: str | Path) -> Path:
    """A path from the environment with a leading ``~`` expanded (an
    unexpanded ``~/x`` would silently become a literal "~" folder)."""
    raw = os.environ.get(name) or str(default)
    return Path(raw).expanduser()


def _check_view(view: str, name: str) -> None:
    if view not in get_args(PathsView):
        raise ValueError(f"{name} must be one of {', '.join(get_args(PathsView))}, got {view!r}")


@dataclass(frozen=True)
class Paths:
    """The ``DS_AGENTS_HOME`` layout in one view (docs/contracts/M1.md §4; docs/TRD.md §Storage layout).

    host (``home`` = the owner's ``DS_AGENTS_HOME``): ``config``, ``cookbooks`` and ``skills`` sit in the git
    checkout ``home/app``; ``logs`` and ``cache`` under ``home/runtime``.
    container (``home`` = ``/srv/dsa`` in compose): those five are flat under ``home``, which also holds ``cas``
    and ``projects`` (Docker named volumes with no Windows path: the host view raises ``PathUnavailable``).
    ``workspace``, ``inbox`` and ``published(project)`` are the same in both. Databases that SQLite-style engines
    would corrupt in a synced folder are never placed in one.
    """

    home: Path
    view: PathsView = "host"

    def __post_init__(self) -> None:
        _check_view(self.view, "Paths.view")

    def _by_view(self, host: str, container: str) -> Path:
        return self.home / (host if self.view == "host" else container)

    def _container_only(self, name: str) -> Path:
        if self.view != "container":
            raise PathUnavailable(
                f"Paths.{name} exists only in the container view (DSA_PATHS_VIEW=container): it is a Docker named volume "
                "with no host path (ADR-0003, ADR-0009); code outside a container takes the store root as an argument"
            )
        return self.home / name

    @property
    def config(self) -> Path:
        return self._by_view("app/config", "config")

    @property
    def cookbooks(self) -> Path:
        return self._by_view("app/cookbooks", "cookbooks")

    @property
    def skills(self) -> Path:
        return self._by_view("app/skills", "skills")

    @property
    def workspace(self) -> Path:
        return self.home / "workspace"

    @property
    def inbox(self) -> Path:
        return self.workspace / "inbox"

    @property
    def logs(self) -> Path:
        return self._by_view("runtime/logs", "logs")

    @property
    def cache(self) -> Path:
        return self._by_view("runtime/cache", "cache")

    @property
    def host(self) -> Path:
        """The host snapshot folder (ADR-0008 §1.3 f; docs/contracts/M4a.md §8): ``host_snapshot.json`` and ``log/``."""
        return self._by_view("runtime/host", "host")

    @property
    def images(self) -> Path:
        """The image pin folder, holding ``images.v1.json`` (docs/contracts/M4a.md §5): a directory mount, never a file mount."""
        return self._by_view("runtime/images", "images")

    @property
    def cas(self) -> Path:
        return self._container_only("cas")

    @property
    def projects(self) -> Path:
        return self._container_only("projects")

    def published(self, project: str) -> Path:
        """The folder a project's deliverables are published to; ``project`` must be a PROJECT_ID (no traversal)."""
        if not _PROJECT_ID.fullmatch(project):
            raise ValueError(f"invalid project id {project!r}: expected {_PROJECT_ID.pattern}")
        return self.workspace / "projects" / project


def paths() -> Paths:
    view = os.environ.get("DSA_PATHS_VIEW", "host")
    _check_view(view, "DSA_PATHS_VIEW")
    return Paths(home=_path_env("DS_AGENTS_HOME", DEFAULT_HOME), view=view)
