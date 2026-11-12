"""M1-6 acceptance for ``ds_agents.config`` (docs/contracts/M1.md §4): the ``Paths`` table in both views,
``PathUnavailable``, ``DSA_PATHS_VIEW``, ``published`` validation, and the lint that keeps drive-letter
literals out of ``src``. Hermetic: nothing here touches the real ``DS_AGENTS_HOME``."""
from __future__ import annotations

import re
from dataclasses import FrozenInstanceError, fields, is_dataclass
from pathlib import Path
from typing import get_args

import pytest

from ds_agents.config import DEFAULT_HOME, Paths, PathsView, PathUnavailable, paths

HOME = Path("/srv/dsa")  # members are joined to it, never resolved, so any base works on any OS

# The §4 table: member -> path below ``home``, per view.
HOST = {
    "config": "app/config", "cookbooks": "app/cookbooks", "skills": "app/skills",
    "workspace": "workspace", "inbox": "workspace/inbox",
    "logs": "runtime/logs", "cache": "runtime/cache",
}
CONTAINER = {
    "config": "config", "cookbooks": "cookbooks", "skills": "skills",
    "workspace": "workspace", "inbox": "workspace/inbox",
    "logs": "logs", "cache": "cache",
    "cas": "cas", "projects": "projects",
}
CONTAINER_ONLY = ("cas", "projects")


def test_the_declared_shape():
    assert get_args(PathsView) == ("host", "container")
    assert is_dataclass(Paths) and [f.name for f in fields(Paths)] == ["home", "view"]
    assert Paths(home=HOME).view == "host"
    assert issubclass(PathUnavailable, RuntimeError)
    with pytest.raises(FrozenInstanceError):
        Paths(home=HOME).home = Path("/elsewhere")  # type: ignore[misc]


@pytest.mark.parametrize("member", sorted(HOST))
def test_host_view_table(member):
    assert getattr(Paths(home=HOME, view="host"), member) == HOME / HOST[member]
    assert getattr(Paths(home=HOME), member) == HOME / HOST[member]  # host is the default view


@pytest.mark.parametrize("member", sorted(CONTAINER))
def test_container_view_table(member):
    assert getattr(Paths(home=HOME, view="container"), member) == HOME / CONTAINER[member]


@pytest.mark.parametrize("member", CONTAINER_ONLY)
@pytest.mark.parametrize("view", ["host", None])  # None: the default view, which is host
def test_container_only_members_raise_in_the_host_view(member, view):
    p = Paths(home=HOME) if view is None else Paths(home=HOME, view=view)
    with pytest.raises(PathUnavailable, match=member):
        getattr(p, member)


def test_the_old_properties_are_gone():
    for name in ("runs", "datasets", "artifacts", "reports", "sandboxes", "state"):
        assert not hasattr(Paths, name), name


def test_nothing_is_created_on_disk(tmp_path):
    p = Paths(home=tmp_path, view="container")
    for member in CONTAINER:
        getattr(p, member)
    p.published("demo")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("view", ["host", "container"])
@pytest.mark.parametrize("project", ["ab", "a1", "my-project", "0abc", "ab-", "a" + "b" * 39])
def test_published_in_both_views(view, project):
    assert Paths(home=HOME, view=view).published(project) == HOME / "workspace" / "projects" / project


@pytest.mark.parametrize("view", ["host", "container"])
@pytest.mark.parametrize("project", [
    "", "a", "a" * 41, "-ab", "Abc", "a_b", "a.b", "..", "../x", "a/b", "a\\b", "ab\n", "ab ", "ab\x00", "é1", "٣٣",
])
def test_published_rejects_anything_but_a_project_id(view, project):
    with pytest.raises(ValueError, match="project id"):
        Paths(home=HOME, view=view).published(project)


def test_an_unknown_view_is_refused_at_construction():
    with pytest.raises(ValueError, match="view"):
        Paths(home=HOME, view="bogus")  # type: ignore[arg-type]


@pytest.fixture
def env(monkeypatch, tmp_path):
    """A home under ``tmp_path`` and no view set, whatever the developer's shell or ``.env`` holds."""
    monkeypatch.delenv("DSA_PATHS_VIEW", raising=False)
    monkeypatch.setenv("DS_AGENTS_HOME", str(tmp_path))
    return monkeypatch


def test_paths_defaults_to_the_host_view(env, tmp_path):
    assert paths() == Paths(home=tmp_path, view="host")


@pytest.mark.parametrize("view", ["host", "container"])
def test_paths_reads_dsa_paths_view(env, tmp_path, view):
    env.setenv("DSA_PATHS_VIEW", view)
    assert paths() == Paths(home=tmp_path, view=view)


@pytest.mark.parametrize("bad", ["Container", "HOST", "docker", " host", ""])
def test_a_bad_dsa_paths_view_raises_naming_the_variable(env, bad):
    env.setenv("DSA_PATHS_VIEW", bad)
    with pytest.raises(ValueError, match=r"DSA_PATHS_VIEW.*host.*container"):
        paths()


def test_home_default_and_tilde_expansion_are_unchanged(env, tmp_path):
    env.delenv("DS_AGENTS_HOME")
    assert paths().home == Path(DEFAULT_HOME)
    env.setenv("DS_AGENTS_HOME", "")
    assert paths().home == Path(DEFAULT_HOME)  # an empty value is "unset", as before
    env.setenv("USERPROFILE", str(tmp_path))  # Windows
    env.setenv("HOME", str(tmp_path))  # POSIX
    env.setenv("DS_AGENTS_HOME", "~/dsa")
    assert paths().home == tmp_path / "dsa"


# --- the lint test: no drive-letter literal in src, except config.py's DEFAULT_HOME line -----------------------------

SRC = Path(__file__).resolve().parents[1] / "src"
CONFIG_PY = SRC / "ds_agents" / "config.py"
DRIVE_LITERAL = re.compile(r"""["'][A-Za-z]:[\\/]""")  # the contract's pattern, verbatim


def _is_default_home_line(file: Path, line: str) -> bool:
    return file == CONFIG_PY and line.startswith("DEFAULT_HOME")


def _scan() -> tuple[list[str], int]:
    """(offending ``file:line: text`` entries, how many exempt DEFAULT_HOME lines were seen)."""
    hits: list[str] = []
    exempt = 0
    for file in sorted(SRC.rglob("*.py")):
        for n, line in enumerate(file.read_text(encoding="utf-8").splitlines(), 1):
            if not DRIVE_LITERAL.search(line):
                continue
            if _is_default_home_line(file, line):
                exempt += 1
            else:
                hits.append(f"{file.relative_to(SRC)}:{n}: {line.strip()}")
    return hits, exempt


def test_no_drive_letter_literal_in_src():
    hits, exempt = _scan()
    assert hits == [], "a hard-coded drive path in src (derive it from paths() instead):\n" + "\n".join(hits)
    assert exempt == 1, "the scan must reach config.py's DEFAULT_HOME line, or it checks nothing"


@pytest.mark.parametrize(
    "line", ['p = "C:/work"', "p = 'c:\\\\work'", 'p = f"D:/{name}"', "p = r'E:\\x'", 'DEFAULT_HOME = "A:/DS_Agents"'],
)
def test_the_lint_pattern_catches_drive_literals(line):
    assert DRIVE_LITERAL.search(line)


@pytest.mark.parametrize("line", ['u = "http://host"', 'p = "/srv/dsa"', 'k = "a:b"', "# C:/ in a comment", 'p = "~/dsa"'])
def test_the_lint_pattern_ignores_other_text(line):
    assert not DRIVE_LITERAL.search(line)
