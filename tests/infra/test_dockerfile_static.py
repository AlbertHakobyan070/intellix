"""Static checks of images/core/Dockerfile and the root .dockerignore (docs/contracts/M1.md §10.2).

The image is never built here: building it is live check L3 (§12). These tests parse the two files and check what the
contract fixes: both stages on one digest-pinned base, uv copied from a pinned image, the locked non-editable install,
the non-root runtime user, and that no secret can enter the build context.
"""
import json
import re
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEXT = (ROOT / "images" / "core" / "Dockerfile").read_text("utf-8")
IGNORE = [
    line.strip()
    for line in (ROOT / ".dockerignore").read_text("utf-8").splitlines()
    if line.strip() and not line.lstrip().startswith("#")
]
PINNED = re.compile(r"^[a-z0-9./_-]+:[\w.-]+@sha256:[0-9a-f]{64}$")
REQUIRED_IGNORES = [
    "**/.env", "**/.env.*", ".git", ".venv", ".claude", "var", "docs", "tests", "prototypes", "cookbooks", "skills",
    "**/__pycache__",
]


def parse(text: str) -> list[tuple[str, str]]:
    """Dockerfile text -> [(INSTRUCTION, arguments)]: comments dropped, backslash continuations joined."""
    out: list[tuple[str, str]] = []
    pending = ""
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#") or (not line and not pending):
            continue
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        cmd, _, args = (pending + line).partition(" ")
        out.append((cmd.upper(), args.strip()))
        pending = ""
    return out


def split_stages(instructions: list[tuple[str, str]]) -> tuple[list, list[dict]]:
    """(instructions before the first FROM, [{ref, name, steps}] per stage)."""
    preamble: list[tuple[str, str]] = []
    stages: list[dict] = []
    for cmd, args in instructions:
        if cmd == "FROM":
            words = [w for w in shlex.split(args) if not w.startswith("--")]
            stages.append({"ref": words[0], "name": words[2] if len(words) == 3 else None, "steps": []})
        elif stages:
            stages[-1]["steps"].append((cmd, args))
        else:
            preamble.append((cmd, args))
    return preamble, stages


INSTRUCTIONS = parse(TEXT)
PREAMBLE, STAGES = split_stages(INSTRUCTIONS)
BUILD, RUNTIME = STAGES[0], STAGES[-1]


def env_of(steps: list[tuple[str, str]]) -> dict[str, str]:
    return dict(w.split("=", 1) for cmd, args in steps if cmd == "ENV" for w in shlex.split(args))


def index_of(steps: list[tuple[str, str]], cmd: str, pattern: str) -> int:
    for i, (c, a) in enumerate(steps):
        if c == cmd and re.search(pattern, a):
            return i
    raise AssertionError(f"no {cmd} matching {pattern!r}")


def flag(words: list[str], name: str) -> str | None:
    for i, w in enumerate(words):
        if w == name and i + 1 < len(words):
            return words[i + 1]
        if w.startswith(name + "="):
            return w.split("=", 1)[1]
    return None


def shell_command(steps: list[tuple[str, str]], name: str) -> list[str]:
    for cmd, args in steps:
        for part in args.split("&&") if cmd == "RUN" else []:
            words = shlex.split(part)
            if words and words[0] == name:
                return words
    raise AssertionError(f"no RUN runs {name}")


def ignored(path: str) -> bool:
    """.dockerignore for the patterns this file uses: ``**/`` spans directories (or none), ``*``/``?`` stay in a name, and
    a pattern that matches a parent directory excludes everything below it."""
    parts = path.split("/")
    for pattern in IGNORE:
        rx = re.escape(pattern).replace(r"\*\*/", "(?:.*/)?").replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
        if any(re.fullmatch(rx, "/".join(parts[:i])) for i in range(1, len(parts) + 1)):
            return True
    return False


def test_two_stages_on_one_base_pinned_by_digest():
    assert PREAMBLE == []  # no ARG: the references below are literal
    assert len(STAGES) == 2 and BUILD["name"]
    assert PINNED.match(BUILD["ref"]) and BUILD["ref"].startswith("python:3.12-slim-bookworm@sha256:")
    assert RUNTIME["ref"] == BUILD["ref"]


def test_uv_is_copied_from_a_pinned_image():
    copies = [shlex.split(a) for c, a in BUILD["steps"] if c == "COPY" and "--from=" in a]
    assert len(copies) == 1
    ref = copies[0][0].removeprefix("--from=")
    assert re.fullmatch(r"ghcr\.io/astral-sh/uv:\d+\.\d+\.\d+@sha256:[0-9a-f]{64}", ref)
    assert copies[0][1:] == ["/uv", "/uvx", "/bin/"]


def test_every_image_reference_is_pinned_by_digest():
    names = {s["name"] for s in STAGES}
    refs = [s["ref"] for s in STAGES]
    for stage in STAGES:
        for cmd, args in stage["steps"]:
            for word in shlex.split(args) if cmd in ("COPY", "ADD") else []:
                if word.startswith("--from=") and word.removeprefix("--from=") not in names:
                    refs.append(word.removeprefix("--from="))
    assert len(refs) == 3 and all(PINNED.match(r) for r in refs), refs
    # a `# syntax=` directive pulls a frontend image by tag
    assert not re.search(r"^#\s*syntax\s*=", TEXT, re.IGNORECASE | re.MULTILINE)


def test_pins_record_how_and_when_they_were_verified():
    lines = TEXT.splitlines()
    code = [(i, line) for i, line in enumerate(lines) if not line.startswith("#")]
    pins = [i for i, line in code if line.startswith("FROM ") or "--from=ghcr.io/" in line]
    assert len(pins) == 3
    for pin in pins:
        i, above = pin, []
        while i > 0 and lines[i - 1].startswith("#"):
            i -= 1
            above.append(lines[i])
        assert re.search(r"verified \d{4}-\d{2}-\d{2} with \S", "\n".join(above)), lines[pin]


def test_build_stage_is_a_locked_non_editable_install():
    assert env_of(BUILD["steps"]) == {
        "UV_PROJECT_ENVIRONMENT": "/opt/dsa/venv",
        "UV_COMPILE_BYTECODE": "1",
        "UV_LINK_MODE": "copy",
        "UV_PYTHON_DOWNLOADS": "never",
    }
    steps = BUILD["steps"]
    manifests = index_of(steps, "COPY", r"^pyproject\.toml uv\.lock README\.md ")
    dependencies = index_of(steps, "RUN", r"^uv sync .*--no-install-project")
    sources = index_of(steps, "COPY", r"^src/? ")
    project = index_of(steps, "RUN", r"^uv sync (?!.*--no-install-project)")
    assert manifests < dependencies < sources < project  # the dependency layer is cached until the lock changes
    assert set(shlex.split(steps[dependencies][1])) == {"uv", "sync", "--frozen", "--no-editable", "--no-install-project"}
    assert set(shlex.split(steps[project][1])) == {"uv", "sync", "--frozen", "--no-editable"}


def test_runtime_stage_runs_as_the_dsa_user_from_the_copied_venv():
    steps = RUNTIME["steps"]
    assert [a for c, a in steps if c == "COPY"] == [f"--from={BUILD['name']} /opt/dsa/venv /opt/dsa/venv"]
    group = shell_command(steps, "groupadd")
    user = shell_command(steps, "useradd")
    assert group[-1] == user[-1] == "dsa" and flag(group, "--gid") == "10001"
    assert flag(user, "--uid") == "10001" and flag(user, "--gid") == "10001"
    assert "--no-create-home" in user and flag(user, "--shell") in {"/usr/sbin/nologin", "/sbin/nologin", "/bin/false"}
    env = env_of(steps)
    assert env["PATH"] in {"/opt/dsa/venv/bin:$PATH", "/opt/dsa/venv/bin:${PATH}"}
    assert env["PYTHONUNBUFFERED"] == "1" and env["PYTHONDONTWRITEBYTECODE"] == "1"
    # the CAS volume's mount point belongs to the service user: found live, every T0 run failed on its first blob (L-62)
    # M4a M4-12: and the projects volume's mount point, on the same line
    assert shell_command(steps, "chown")[-3:] == ["10001:10001", "/srv/dsa/cas", "/srv/dsa/projects"]
    # USER comes after everything that needs root, and nothing returns to root
    assert [a for c, a in steps if c == "USER"] == ["10001:10001"]
    assert index_of(steps, "USER", "") > max(i for i, (c, _) in enumerate(steps) if c in ("RUN", "COPY"))
    # CMD, no ENTRYPOINT: compose's `command: [dsa, db, migrate]` and L3's `run migrate dsa --version` replace the CMD
    assert [json.loads(a) for c, a in steps if c == "CMD"] == [["dsa", "--version"]]
    assert not [1 for c, _ in steps if c == "ENTRYPOINT"]


def test_no_secret_enters_the_image():
    for cmd, args in INSTRUCTIONS:
        if cmd in ("ENV", "ARG"):
            assert not re.search(r"PASSWORD|SECRET|TOKEN|API_?KEY|PGPASS", args, re.IGNORECASE), args
        if cmd in ("COPY", "ADD"):
            assert not re.search(r"\.env", args), args


def test_dockerignore_lists_the_contracts_entries_and_re_includes_nothing():
    assert set(REQUIRED_IGNORES) <= set(IGNORE)
    assert not [p for p in IGNORE if p.startswith("!")]


def test_dockerignore_keeps_secrets_and_repository_state_out_of_the_context():
    for path in [
        ".env", "src/ds_agents/.env", ".env.local", "deep/er/.env.production", ".env.example",
        ".git/HEAD", ".venv/pyvenv.cfg", ".claude/settings.json", "var/bakeoff-results/x.json", "docs/contracts/M1.md",
        "tests/conftest.py", "prototypes/bakeoff/plan.yaml", "cookbooks/a.md", "skills/a/SKILL.md",
        "src/ds_agents/__pycache__/cli.cpython-312.pyc", "__pycache__",
    ]:
        assert ignored(path), path


def test_dockerignore_does_not_hide_what_the_dockerfile_copies():
    for cmd, args in BUILD["steps"]:
        if cmd == "COPY" and "--from=" not in args:
            *sources, _destination = shlex.split(args)
            for source in sources:
                assert (ROOT / source).exists() and not ignored(source.rstrip("/")), source
    # everything below src/ (migrations and kinds.d data files included) reaches the build, except bytecode
    files = [f for f in (ROOT / "src").rglob("*") if f.is_file() and "__pycache__" not in f.parts]
    assert files and not [f for f in files if ignored(f.relative_to(ROOT).as_posix())]
