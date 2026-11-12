"""M4-12's static checks (docs/contracts/M4a.md §11, M4-12 row): the one `images/core/Dockerfile` line that makes the projects
volume writable by the service user (L-62's rule, now for `dsa_projects`) and the stack's compose file as M4a freezes it:
`sandboxd`, `egress`, the `dsa_projects` volume, a `mem_limit` on every service, the orchestrator's and gateway's new mounts and
who holds `DSA_SANDBOXD_TOKEN`. Nothing here runs docker or docker compose: the Dockerfile is read as text and compose.yaml
is parsed as YAML (the owner's live stack was started from it)."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from ds_agents.sandboxd.app import AGENT_ANSWER_SLACK_BYTES, EXECUTE_KEEP_BYTES, SandboxdConfig

CFG = SandboxdConfig.__dataclass_fields__
ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "images" / "core" / "Dockerfile").read_text("utf-8")
COMPOSE = yaml.safe_load((ROOT / "compose.yaml").read_text("utf-8"))
SERVICES = COMPOSE["services"]
SANDBOXD, EGRESS, ORCH, GATEWAY = (SERVICES[n] for n in ("sandboxd", "egress", "orchestrator", "gateway"))
SECRET_NAME = re.compile(r"PASSWORD|SECRET|TOKEN|KEY")
HOME = "${DS_AGENTS_HOME_HOST:-A:/DS_Agents}"
MIB = 2**20
UNITS = {"m": MIB, "g": 2**30}


def mem_bytes(value: str) -> int:
    m = re.fullmatch(r"(\d+)([mg])", str(value))
    assert m, f"mem_limit {value!r} must be <int>m or <int>g"
    return int(m[1]) * UNITS[m[2]]


def run_lines() -> list[str]:
    joined = re.sub(r"\\\s*\n\s*", " ", DOCKERFILE)
    return [ln.strip()[4:].strip() for ln in joined.splitlines() if ln.strip().startswith("RUN ")]


# --- images/core/Dockerfile -------------------------------------------------------------------------------------------------

def test_dockerfile_makes_cas_and_projects_owned_by_the_service_user():
    lines = [ln for ln in run_lines() if "mkdir" in ln and "/srv/dsa/cas" in ln]
    assert lines == ["mkdir -p /srv/dsa/cas /srv/dsa/projects && chown 10001:10001 /srv/dsa/cas /srv/dsa/projects"]


def test_the_projects_directory_is_made_before_the_user_switch():
    text = DOCKERFILE.splitlines()
    run = next(i for i, ln in enumerate(text) if "/srv/dsa/projects" in ln and not ln.lstrip().startswith("#"))
    user = next(i for i, ln in enumerate(text) if ln.startswith("USER "))
    assert run < user


# --- compose.yaml: volumes and services -------------------------------------------------------------------------------------

def test_the_projects_volume_is_named_by_the_stack():
    # Revision 14: external, so compose never creates or removes it (a check project's `down -v` cannot reach the owner's)
    assert COMPOSE["volumes"]["dsa_projects"] == {"name": "${DSA_STACK:?}_projects", "external": True}


def test_sandboxd_matches_the_m4a_row():
    assert SANDBOXD["image"] == ORCH["image"] and SANDBOXD["build"] == ORCH["build"]
    assert SANDBOXD["command"] == ["dsa", "serve", "sandboxd"]
    vols = set(SANDBOXD["volumes"])
    assert {"/var/run/docker.sock:/var/run/docker.sock", "dsa_cas:/srv/dsa/cas", "dsa_projects:/srv/dsa/projects",
            f"{HOME}/runtime/host:/srv/dsa/host:ro", f"{HOME}/runtime/images:/srv/dsa/images:ro",
            "./contracts:/srv/dsa/contracts:ro"} <= vols            # Revision 9: the seccomp golden
    env = SANDBOXD["environment"]
    assert env["DSA_STACK"] == "${DSA_STACK:?}" and env["DSA_PROJECTS_VOLUME"] == "${DSA_STACK:?}_projects"
    assert env["DSA_PATHS_VIEW"] == "container" and env["DS_AGENTS_HOME"] == "/srv/dsa"
    assert "DSA_WSL_VERIFIED" in env and "DSA_SANDBOX_MEM_BUDGET_GB" in env
    assert env["DSA_SANDBOXD_TOKEN"] == "${DSA_SANDBOXD_TOKEN:?}"
    assert SANDBOXD["group_add"] == ["0"]          # Revision 14: measured on Docker Desktop, a literal, never an env default
    assert SANDBOXD["read_only"] is True and SANDBOXD["cap_drop"] == ["ALL"]
    assert SANDBOXD["security_opt"] == ["no-new-privileges:true"]
    assert not SANDBOXD.get("ports") and "profiles" not in SANDBOXD and SANDBOXD["networks"] == ["dsa_core"]


def test_egress_is_behind_its_profile_while_cut():
    assert EGRESS["profiles"] == ["egress"] and not EGRESS.get("ports")
    assert EGRESS["build"]["dockerfile"] == "images/egress/Dockerfile" and EGRESS["cap_drop"] == ["ALL"]
    assert "container_name" not in EGRESS and EGRESS["networks"] == ["dsa_core"]
    assert (ROOT / EGRESS["build"]["dockerfile"]).is_file()


def test_every_service_has_a_memory_limit_and_sandboxd_covers_its_sum():
    for name, spec in SERVICES.items():
        assert mem_bytes(spec["mem_limit"]) > 0, name
    # M4a §3.4 / Revision 6-7: the key set at EXECUTE_KEEP_KEYS (285 MiB as tuples), EXECUTE_KEEP_BYTES (64 MiB), one bounded
    # answer (RESULT_BYTES + 1 MiB slack = 9 MiB) per live kernel (16 counted) and one DSA_SANDBOX_COLLECT_MAX_BYTES (256 MiB)
    # 16 live kernels bound: (MemTotal - 1 GiB) / 4 GiB (the smallest profile) covers a 65 GiB VM; 285 MiB is the measured key set
    answer = (CFG["result_bytes"].default + AGENT_ANSWER_SLACK_BYTES) // MIB
    needed = (285 + EXECUTE_KEEP_BYTES // MIB + 16 * answer + CFG["collect_max_bytes"].default // MIB) * MIB
    assert mem_bytes(SANDBOXD["mem_limit"]) >= needed + 512 * MIB      # the sum plus the interpreter, aiohttp and the walk


def test_the_orchestrator_and_gateway_mounts():
    ov = set(ORCH["volumes"])
    assert f"{HOME}/workspace:/srv/dsa/workspace" in ov                 # rw, inbox included
    assert f"{HOME}/runtime/images:/srv/dsa/images:ro" in ov
    assert not [v for v in ORCH["volumes"] if "dsa_projects" in v or "runtime/host" in v or "/srv/dsa/host" in v]
    assert ORCH["environment"]["DSA_SANDBOXD_URL"] == "http://sandboxd:8791"
    assert ORCH["environment"]["DSA_TELEGRAM_ALLOWED_USER_ID"] == "${DSA_TELEGRAM_ALLOWED_USER_ID:-}"
    assert f"{HOME}/workspace/projects:/srv/dsa/workspace/projects:ro" in GATEWAY["volumes"]
    assert not [v for v in GATEWAY["volumes"] if "dsa_projects" in v]


def test_the_sandboxd_token_reaches_sandboxd_and_the_orchestrator_only():
    holders = {n for n, s in SERVICES.items() if "DSA_SANDBOXD_TOKEN" in yaml.safe_dump(s)}
    assert holders == {"sandboxd"}                                      # the orchestrator's comes from .env.orchestrator
    assert "DSA_SANDBOXD_TOKEN" not in yaml.safe_dump(ORCH) and ORCH["env_file"] == [".env.orchestrator"]
    for name, spec in SERVICES.items():
        for var, value in spec.get("environment", {}).items():
            if SECRET_NAME.search(var):
                assert re.fullmatch(r"\$\{[A-Z_]+:\?\}", value), f"{name}.{var}"


def test_sandboxd_is_the_only_socket_holder_and_has_no_env_file_and_only_its_token_as_secret():
    holders = [n for n, s in SERVICES.items() if any("docker.sock" in v for v in s.get("volumes", []))]
    assert holders == ["sandboxd"]
    assert "env_file" not in SANDBOXD
    assert {k for k in SANDBOXD["environment"] if SECRET_NAME.search(k)} == {"DSA_SANDBOXD_TOKEN"}


def _section9_sandboxd_names() -> list[str]:
    names: list[str] = []
    for line in (ROOT / "docs" / "contracts" / "M4a.md").read_text("utf-8").splitlines():
        cols = [c.strip() for c in line.split("|")]
        if len(cols) > 3 and cols[1].startswith("`DSA_") and "sandboxd" in cols[2] and "orchestrator" not in cols[2]:
            names += re.findall(r"`(DSA_[A-Z_]+)`", cols[1])
    return names


def test_every_section9_sandboxd_setting_is_passed_through_compose_with_its_default():
    env = SANDBOXD["environment"]
    names = _section9_sandboxd_names()
    assert "DSA_SANDBOX_DISK_FLOOR_GIB" in names and "DSA_HOST_SNAPSHOT" in names and len(names) > 20
    assert [n for n in names if n not in env] == []
    defaults = {"DSA_HOST_SNAPSHOT": "required", "DSA_DOCKER_DESKTOP_MIN": "4.98.0", "DSA_WSL_MIN": "3.0.3"}
    for name, default in defaults.items():            # an empty string is rejected or read as unpatched
        assert env[name] == f"${{{name}:-{default}}}"
    skip = ("DSA_SANDBOXD_TOKEN", "DSA_WSL_VERIFIED", "DSA_SANDBOX_MEM_BUDGET_GB", "DSA_STACK", "DSA_PROJECTS_VOLUME")
    for name in names:
        if name not in defaults and name not in skip:
            assert env[name] == f"${{{name}:-}}", name
