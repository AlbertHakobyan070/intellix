"""M4-3's tests: `dsa images build` (docs/contracts/M4a.md section 5, M4a-D5, D6) and the lint of the ds-py image files.

Hermetic: the `docker` call is a fake runner; nothing builds an image. The lints read the real files under images/ds-py/.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ds_agents import cli, cli_images
from ds_agents.sandboxd.contract import ImagePinFile

REPO = Path(__file__).resolve().parents[1]
DS_PY = REPO / "images" / "ds-py"
LOCK_TEXT = "numpy==2.0.0 \\\n    --hash=sha256:" + "a" * 64 + "\n"
DOCKERFILE_TEXT = "FROM scratch\n"


class FakeDocker:
    """Records every call; `docker build` succeeds and `docker image inspect` answers the next id in `ids`."""

    def __init__(self, ids: list[str], *, build_rc: int = 0, inspect_out: str | None = None,
                 tag_rc: int = 0) -> None:
        self.ids = list(ids)
        self.calls: list[tuple[list[str], dict]] = []
        self.build_rc = build_rc
        self.inspect_out = inspect_out
        self.tag_rc = tag_rc

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        if argv[:2] == ["docker", "build"]:
            return subprocess.CompletedProcess(argv, self.build_rc, "", "build failed" if self.build_rc else "")
        if argv[:3] == ["docker", "image", "inspect"]:
            out = self.inspect_out if self.inspect_out is not None else self.ids.pop(0) + "\n"
            return subprocess.CompletedProcess(argv, 0, out, "")
        if argv[:2] == ["docker", "tag"]:
            return subprocess.CompletedProcess(argv, self.tag_rc, "", "")
        raise AssertionError(f"unexpected docker call {argv}")


def sha(c: str) -> str:
    return "sha256:" + c * 64


@pytest.fixture
def ctx(tmp_path):
    root = tmp_path / "repo"
    img = root / "images" / "ds-py"
    img.mkdir(parents=True)
    (img / "Dockerfile").write_bytes(DOCKERFILE_TEXT.encode())
    (img / "requirements.lock").write_bytes(LOCK_TEXT.encode())
    pins = tmp_path / "runtime" / "images"
    return root, pins


def run_build(ctx, docker, name="ds-py", clock=None):
    root, pins = ctx
    now = clock or (lambda: datetime(2026, 11, 9, tzinfo=UTC))
    return cli_images.build_image(name, root=root, pin_dir=pins, run=docker, now=now)


def read_pins(pins: Path) -> dict:
    return json.loads((pins / "images.v1.json").read_text(encoding="utf-8"))


def test_the_build_runs_from_the_repository_root_with_the_dockerfile_flag(ctx):
    root, _ = ctx
    docker = FakeDocker([sha("1")])
    run_build(ctx, docker)
    argv, kw = docker.calls[0]
    lock_sha = hashlib.sha256(LOCK_TEXT.encode()).hexdigest()
    assert argv[:2] == ["docker", "build"]
    assert argv[argv.index("-f") + 1] == "images/ds-py/Dockerfile"
    assert argv[argv.index("-t") + 1] == f"dsa/ds-py:{lock_sha[:12]}"
    assert argv[argv.index("--label") + 1] == "dsa.image=ds-py"
    assert argv[-1] == "."
    assert Path(kw["cwd"]) == root
    assert kw.get("shell", False) is False
    inspect, _ = docker.calls[1]
    assert inspect[:3] == ["docker", "image", "inspect"] and f"dsa/ds-py:{lock_sha[:12]}" in inspect


def test_the_pin_file_matches_its_schema_and_the_documented_fields(ctx):
    _, pins = ctx
    run_build(ctx, FakeDocker([sha("1")]))
    data = read_pins(pins)
    ImagePinFile.model_validate(data)
    entry = data["images"]["ds-py"]
    lock_sha = hashlib.sha256(LOCK_TEXT.encode()).hexdigest()
    assert data["schema_v"] == 1
    assert entry["current"]["id"] == sha("1") and entry["current"]["lock_sha256"] == lock_sha
    assert entry["current"]["tag"] == f"dsa/ds-py:{lock_sha[:12]}"
    assert entry["current"]["dockerfile_sha256"] == hashlib.sha256(DOCKERFILE_TEXT.encode()).hexdigest()
    assert entry["current"]["built_at"] == "2026-11-09T00:00:00Z"
    assert isinstance(entry["current"]["build_s"], float) and entry["current"]["build_s"] >= 0
    assert [a["id"] for a in entry["allowed"]] == [sha("1")]
    assert set(entry["allowed"][0]) == {"id", "tag", "lock_sha256", "built_at", "profiler_version"}


def test_a_second_build_moves_current_and_keeps_the_first_id_allowed(ctx):
    _, pins = ctx
    run_build(ctx, FakeDocker([sha("1")]))
    run_build(ctx, FakeDocker([sha("2")]))
    entry = read_pins(pins)["images"]["ds-py"]
    assert entry["current"]["id"] == sha("2")
    assert [a["id"] for a in entry["allowed"]] == [sha("1"), sha("2")]
    run_build(ctx, FakeDocker([sha("2")]))                       # the same id again: once per id
    assert [a["id"] for a in read_pins(pins)["images"]["ds-py"]["allowed"]] == [sha("1"), sha("2")]


def test_another_image_name_is_kept_untouched(ctx):
    _, pins = ctx
    run_build(ctx, FakeDocker([sha("1")]))
    data = read_pins(pins)
    data["images"]["ds-r"] = data["images"]["ds-py"]
    (pins / "images.v1.json").write_text(json.dumps(data), encoding="utf-8")
    run_build(ctx, FakeDocker([sha("3")]))
    after = read_pins(pins)
    assert after["images"]["ds-r"] == data["images"]["ds-r"] and after["images"]["ds-py"]["current"]["id"] == sha("3")


def test_no_docker_call_removes_an_image(ctx):
    first, second = FakeDocker([sha("1")]), FakeDocker([sha("2")])
    run_build(ctx, first)
    run_build(ctx, second)
    for argv, _ in first.calls + second.calls:
        assert not {"rmi", "rm", "prune", "remove"} & set(argv)
        assert argv[:2] in (["docker", "build"], ["docker", "tag"]) or argv[:3] == ["docker", "image", "inspect"]


def test_each_build_is_also_tagged_with_an_immutable_per_id_tag(ctx):
    docker = FakeDocker([sha("a")])
    run_build(ctx, docker)
    tags = [argv for argv, _ in docker.calls if argv[:2] == ["docker", "tag"]]
    assert tags == [["docker", "tag", sha("a"), "dsa/ds-py:id-" + "a" * 12]]


@pytest.mark.posix
def test_the_pin_file_is_world_readable_for_sandboxd(ctx):
    _, pins = ctx
    run_build(ctx, FakeDocker([sha("1")]))
    assert (pins / "images.v1.json").stat().st_mode & 0o777 == 0o644


def test_a_failed_docker_tag_raises_and_writes_no_pin_file_and_no_lock(ctx):
    _, pins = ctx
    with pytest.raises(cli_images.ImageBuildError, match="docker tag"):
        run_build(ctx, FakeDocker([sha("1")], tag_rc=1))
    assert not list(pins.iterdir())


def test_a_pin_dir_that_cannot_be_made_is_an_image_build_error(ctx):
    _, pins = ctx
    pins.parent.mkdir(parents=True)
    pins.write_text("a file, not a directory", encoding="utf-8")
    with pytest.raises(cli_images.ImageBuildError, match="pin"):
        run_build(ctx, FakeDocker([sha("1")]))


def test_a_pin_file_that_fails_the_schema_on_write_is_an_image_build_error(ctx, monkeypatch):
    def refuse(data):
        ImagePinFile.model_validate_json("{}")

    monkeypatch.setattr(ImagePinFile, "model_validate", staticmethod(refuse))
    with pytest.raises(cli_images.ImageBuildError, match="fails images.v1"):
        run_build(ctx, FakeDocker([sha("1")]))


def test_a_failing_directory_fsync_is_an_image_build_error(ctx, monkeypatch):
    _, pins = ctx
    real_open = os.open

    def deny_dir(path, flags, *a, **kw):
        if Path(path) == pins and flags == os.O_RDONLY:
            raise PermissionError(13, "denied")
        return real_open(path, flags, *a, **kw)

    monkeypatch.setattr(os, "O_DIRECTORY", 0, raising=False)
    monkeypatch.setattr(cli_images.os, "open", deny_dir)
    with pytest.raises(cli_images.ImageBuildError, match="syncing"):
        run_build(ctx, FakeDocker([sha("1")]))
    assert not list(pins.glob("*.lock"))


def test_a_non_ascii_version_digit_reads_as_no_version_not_a_traceback(ctx):
    root, pins = ctx
    kernel = root / "images" / "ds-py" / "dsa_kernel"
    kernel.mkdir()
    (kernel / "profile.py").write_text('__version__ = "\u0661.2.3"\n', encoding="utf-8")
    run_build(ctx, FakeDocker([sha("1")]))
    assert read_pins(pins)["images"]["ds-py"]["current"]["profiler_version"] is None


def test_the_write_is_atomic_a_temporary_file_and_os_replace(ctx, monkeypatch):
    _, pins = ctx
    run_build(ctx, FakeDocker([sha("1")]))
    before = (pins / "images.v1.json").read_bytes()
    seen = []
    real = os.replace

    def spy(src, dst):
        seen.append((Path(src), Path(dst)))
        assert Path(src).exists() and Path(src) != Path(dst) and Path(src).parent == Path(dst).parent
        real(src, dst)

    monkeypatch.setattr(cli_images.os, "replace", spy)
    run_build(ctx, FakeDocker([sha("2")]))
    assert len(seen) == 1 and seen[0][1] == pins / "images.v1.json"
    assert sorted(p.name for p in pins.iterdir()) == ["images.v1.json"]

    def boom(src, dst):
        raise OSError("disk")

    monkeypatch.setattr(cli_images.os, "replace", boom)
    kept = (pins / "images.v1.json").read_bytes()
    with pytest.raises(cli_images.ImageBuildError, match="OSError"):
        run_build(ctx, FakeDocker([sha("3")]))
    assert (pins / "images.v1.json").read_bytes() == kept and kept != before
    assert sorted(p.name for p in pins.iterdir()) == ["images.v1.json"]            # no temporary, no lock left behind


def test_an_overlapping_build_is_refused_and_no_allowed_entry_is_lost(ctx):
    _, pins = ctx
    nested_err = []

    class Nesting(FakeDocker):
        def __call__(self, argv, **kw):
            if argv[:2] == ["docker", "build"] and not nested_err:
                try:
                    run_build(ctx, FakeDocker([sha("a")]))
                except cli_images.ImageBuildError as exc:
                    nested_err.append(str(exc))
            return super().__call__(argv, **kw)

    run_build(ctx, Nesting([sha("b")]))
    assert nested_err and "lock" in nested_err[0]
    assert [a["id"] for a in read_pins(pins)["images"]["ds-py"]["allowed"]] == [sha("b")]
    run_build(ctx, FakeDocker([sha("c")]))                                    # the lock was released
    assert [a["id"] for a in read_pins(pins)["images"]["ds-py"]["allowed"]] == [sha("b"), sha("c")]
    assert sorted(p.name for p in pins.iterdir()) == ["images.v1.json"]


def test_a_failed_build_releases_the_lock(ctx):
    _, pins = ctx
    with pytest.raises(cli_images.ImageBuildError):
        run_build(ctx, FakeDocker([], build_rc=1))
    assert not list(pins.glob("*.lock"))


def test_the_recorded_hashes_and_version_are_those_the_build_started_from(ctx):
    root, pins = ctx
    kernel = root / "images" / "ds-py" / "dsa_kernel"
    kernel.mkdir()
    (kernel / "profile.py").write_text('__version__ = "1.0.0"\n', encoding="utf-8")

    class Editing(FakeDocker):
        def __call__(self, argv, **kw):
            if argv[:2] == ["docker", "build"]:
                (kernel / "profile.py").write_text('__version__ = "2.0.0"\n', encoding="utf-8")
                (root / "images" / "ds-py" / "Dockerfile").write_bytes(b"FROM edited\n")
            return super().__call__(argv, **kw)

    run_build(ctx, Editing([sha("1")]))
    cur = read_pins(pins)["images"]["ds-py"]
    assert cur["current"]["profiler_version"] == "1.0.0" and cur["allowed"][0]["profiler_version"] == "1.0.0"
    assert cur["current"]["dockerfile_sha256"] == hashlib.sha256(DOCKERFILE_TEXT.encode()).hexdigest()


def test_a_missing_docker_binary_is_an_image_build_error_not_a_traceback(ctx, monkeypatch, capsys):
    root, pins = ctx

    def no_docker(argv, **kw):
        raise FileNotFoundError(2, "No such file", "docker")

    with pytest.raises(cli_images.ImageBuildError, match="docker not runnable: FileNotFoundError"):
        run_build(ctx, no_docker)
    assert not list(pins.glob("*.lock"))
    monkeypatch.setattr(cli_images, "REPO_ROOT", root)
    monkeypatch.setattr(cli_images, "_pin_dir", lambda: pins)
    monkeypatch.setattr(cli_images.subprocess, "run", no_docker)
    assert cli.main(["images", "build", "ds-py"]) == 1
    assert "docker not runnable" in capsys.readouterr().err


def test_an_undecodable_profile_py_is_an_image_build_error(ctx):
    root, _ = ctx
    kernel = root / "images" / "ds-py" / "dsa_kernel"
    kernel.mkdir()
    (kernel / "profile.py").write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(cli_images.ImageBuildError, match="profile.py"):
        run_build(ctx, FakeDocker([sha("1")]))


def test_the_pin_file_is_fsynced_before_the_replace(ctx, monkeypatch):
    calls = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(cli_images.os, "fsync", lambda fd: (calls.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(cli_images.os, "replace", lambda a, b: (calls.append("replace"), real_replace(a, b))[1])
    run_build(ctx, FakeDocker([sha("1")]))
    assert "fsync" in calls and calls.index("fsync") < calls.index("replace")


def test_the_real_repo_root_is_the_repository():
    assert cli_images.REPO_ROOT == REPO and (REPO / "images" / "ds-py" / "Dockerfile").is_file()


def test_a_failed_docker_build_raises_and_writes_nothing(ctx):
    _, pins = ctx
    with pytest.raises(cli_images.ImageBuildError, match="docker build"):
        run_build(ctx, FakeDocker([], build_rc=1))
    assert not (pins / "images.v1.json").exists()


def test_an_inspect_answer_that_is_not_an_image_id_is_refused(ctx):
    _, pins = ctx
    with pytest.raises(cli_images.ImageBuildError, match="image id"):
        run_build(ctx, FakeDocker([], inspect_out="not-an-id\n"))
    assert not (pins / "images.v1.json").exists()


def test_an_unreadable_existing_pin_file_is_an_error_not_overwritten(ctx):
    _, pins = ctx
    pins.mkdir(parents=True)
    (pins / "images.v1.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(cli_images.ImageBuildError, match="pin file"):
        run_build(ctx, FakeDocker([sha("1")]))
    assert (pins / "images.v1.json").read_text(encoding="utf-8") == "{not json"


@pytest.mark.parametrize("name", ["../core", "Ds-Py", "ds_py", "", "ds-py/x"])
def test_a_bad_image_name_is_refused(ctx, name):
    with pytest.raises(cli_images.ImageBuildError, match="image name"):
        run_build(ctx, FakeDocker([sha("1")]), name=name)


def test_a_missing_lock_is_refused(ctx):
    root, _ = ctx
    (root / "images" / "ds-py" / "requirements.lock").unlink()
    with pytest.raises(cli_images.ImageBuildError, match="requirements.lock"):
        run_build(ctx, FakeDocker([sha("1")]))


def test_profiler_version_is_read_from_the_fixture_file_without_importing_it(ctx):
    root, pins = ctx
    kernel = root / "images" / "ds-py" / "dsa_kernel"
    kernel.mkdir()
    body = '"""doc"""\nraise SystemExit("imported")\n__version__ = "1.12.3"\nx = 1\n'
    (kernel / "profile.py").write_text(body, encoding="utf-8")
    before = set(sys.modules)
    run_build(ctx, FakeDocker([sha("1")]))
    entry = read_pins(pins)["images"]["ds-py"]
    assert entry["current"]["profiler_version"] == "1.12.3" and entry["allowed"][0]["profiler_version"] == "1.12.3"
    assert "profile" not in set(sys.modules) - before


@pytest.mark.parametrize("body", ['__version__ = "1.2"\n', ' __version__ = "1.2.3"\n', '__version__ = "1.2.3" # x\n', "x = 1\n"])
def test_profiler_version_is_null_for_a_file_without_the_exact_line(ctx, body):
    root, pins = ctx
    kernel = root / "images" / "ds-py" / "dsa_kernel"
    kernel.mkdir()
    (kernel / "profile.py").write_text(body, encoding="utf-8")
    run_build(ctx, FakeDocker([sha("1")]))
    assert read_pins(pins)["images"]["ds-py"]["current"]["profiler_version"] is None


def test_profiler_version_is_null_when_the_file_is_absent(ctx):
    _, pins = ctx
    run_build(ctx, FakeDocker([sha("1")]))
    entry = read_pins(pins)["images"]["ds-py"]
    assert entry["current"]["profiler_version"] is None and entry["allowed"][0]["profiler_version"] is None


def test_the_command_is_registered_and_runs_through_the_cli(ctx, monkeypatch, tmp_path, capsys):
    root, pins = ctx
    docker = FakeDocker([sha("4")])
    monkeypatch.setattr(cli_images, "REPO_ROOT", root)
    monkeypatch.setattr(cli_images, "_pin_dir", lambda: pins)
    monkeypatch.setattr(cli_images.subprocess, "run", docker)
    assert cli.main(["images", "build", "ds-py"]) == 0
    assert read_pins(pins)["images"]["ds-py"]["current"]["id"] == sha("4")
    assert "dsa/ds-py:" in capsys.readouterr().out
    monkeypatch.setattr(cli_images.subprocess, "run", FakeDocker([], build_rc=1))
    assert cli.main(["images", "build", "ds-py"]) == 1
    assert "docker build" in capsys.readouterr().err


# --- lints of the real image files -----------------------------------------------------------------------------------------


def _dockerfile() -> str:
    return (DS_PY / "Dockerfile").read_text(encoding="utf-8")


def _instructions(text: str) -> list[str]:
    """Dockerfile instructions with continuations joined and comments dropped."""
    out, cur = [], ""
    for line in text.splitlines():
        if not cur and (not line.strip() or line.lstrip().startswith("#")):
            continue
        cur += line.rstrip("\\ \t") + " " if line.rstrip().endswith("\\") else line + "\n"
        if not line.rstrip().endswith("\\"):
            out.append(cur.strip())
            cur = ""
    return out


def _final_stage() -> list[str]:
    ins = _instructions(_dockerfile())
    starts = [i for i, s in enumerate(ins) if s.upper().startswith("FROM ")]
    assert len(starts) == 2, "two stages"
    return ins[starts[-1]:]


def test_dockerignore_excludes_secrets_and_repository_state():
    lines = {s.strip() for s in (DS_PY / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines()}
    assert {"**/.env", "**/.env.*", "var", ".git", ".venv", ".claude"} <= lines
    assert not {"src", "!src"} & lines                     # the build needs src/ds_agents/kernel_agent/


def test_the_base_is_the_digest_images_core_pins():
    core = re.search(r"^FROM (python:3\.12-slim-bookworm@sha256:[0-9a-f]{64})", (REPO / "images" / "core" / "Dockerfile")
                     .read_text(encoding="utf-8"), re.M).group(1)
    froms = [s for s in _instructions(_dockerfile()) if s.upper().startswith("FROM ")]
    assert len(froms) == 2 and all(s.split()[1] == core for s in froms)


def test_the_final_stage_has_no_compiler_network_tool_or_package_manager():
    final = "\n".join(_final_stage())
    run_lines = "\n".join(s for s in _final_stage() if s.upper().startswith("RUN "))
    tools = ("gcc", "g++", "cc", "make", "build-essential", "curl", "wget", "git", "ssh", "apt", "apt-get", "pip", "uv", "npm")
    for tool in tools:
        assert not re.search(rf"(?<![\w./-]){re.escape(tool)}(?![\w-])", run_lines.replace("rm -rf", "")), tool
    assert "COPY --from=build" in final and "ghcr.io/astral-sh/uv" not in final
    copies = [s for s in _final_stage() if s.upper().startswith(("COPY", "ADD"))]
    assert copies and all(c.split()[1:] == ["--from=build", "/opt/dsa/venv", "/opt/dsa/venv"] for c in copies)


def test_the_image_env_is_only_the_path():
    envs = [s for s in _final_stage() if s.upper().startswith("ENV ")]
    assert len(envs) == 1 and re.findall(r"(\w+)=", envs[0]) == ["PATH"]


def test_the_user_is_10001_and_the_cmd_equals_the_create_bodys_cmd():
    final = _final_stage()
    users = [s for s in final if s.upper().startswith("USER ")]
    assert users and users[-1].split()[1] == "10001:10001"
    cmds = [s for s in final if s.upper().startswith("CMD ")]
    assert len(cmds) == 1 and json.loads(cmds[0][4:]) == ["python", "-I", "-m", "kernel_agent"]
    assert final.index(users[-1]) < final.index(cmds[0])


def test_the_opt_dsa_directories_are_made_empty_and_owned_by_root():
    final = _final_stage()
    dirs = ["/opt/dsa/ipython", "/opt/dsa/jupyter/config", "/opt/dsa/jupyter/data"]
    mk = [s for s in final if s.upper().startswith("RUN ") and "mkdir" in s]
    assert mk and all(d in mk[0] for d in dirs)
    assert "chown root:root" in mk[0] and all(d in mk[0].split("chown root:root")[1] for d in dirs)
    assert not any(s.upper().startswith(("COPY", "ADD")) and any(d in s for d in dirs) for s in final)
    assert not any(re.search(r"chown\s+10001", s) and any(d in s for d in dirs) for s in final)
    # exactly one instruction of the final stage names them: no later RUN/WORKDIR/ENV may write into them
    assert [s for s in final if "/opt/dsa/ipython" in s or "/opt/dsa/jupyter" in s] == [mk[0]]


def test_the_image_has_the_agent_and_dsa_kernel_and_installs_the_lock_with_hashes():
    text = _dockerfile()
    assert "src/ds_agents/kernel_agent" in text and "images/ds-py/dsa_kernel" in text
    install = [s for s in _instructions(text) if "requirements.lock" in s and s.upper().startswith("RUN ")]
    assert install and "--require-hashes" in install[0] and "--no-build" in install[0]
    assert "COPY images/ds-py/requirements.lock" in text


def test_the_lock_is_hashed_whole_and_names_the_trd_list_and_the_model_wheel():
    lock = (DS_PY / "requirements.lock").read_text(encoding="utf-8")
    pinned = re.findall(r"^([A-Za-z0-9_.\-]+) ?(==|@) ?", lock, re.M)
    names = {re.sub(r"[-_.]+", "-", n).lower() for n, _ in pinned}
    trd = {"numpy", "pandas", "polars", "pyarrow", "duckdb", "scipy", "statsmodels", "scikit-learn", "pingouin", "lifelines",
           "sympy", "matplotlib", "seaborn", "plotly", "altair", "pandera", "presidio-analyzer", "jupyter-client", "ipykernel",
           "nbformat", "en-core-web-lg"}
    assert trd <= names
    blocks = re.split(r"(?m)^(?=[A-Za-z0-9_.\-]+ ?(?:==|@) ?)", lock)[1:]
    assert len(blocks) == len(pinned) and all(re.search(r"--hash=sha256:[0-9a-f]{64}", b) for b in blocks)
    assert re.search(r"^en-core-web-lg @ https://\S+\.whl \\\n\s+--hash=sha256:[0-9a-f]{64}", lock, re.M)
