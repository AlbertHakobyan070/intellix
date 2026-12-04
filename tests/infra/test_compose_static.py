"""Static checks of compose.yaml (docs/contracts/M1.md §10.3, §12). Nothing here runs docker or docker compose.

Live checks L3-L5 run the §12 script against this file; these tests read it the way compose will: the services the script
names, its variables resolved, and the fields §10.3 freezes (the TCP healthcheck and ``DSA_PG_PORT`` included).
"""
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "compose.yaml").read_text("utf-8"))
PG = COMPOSE["services"]["postgres"]
MIGRATE = COMPOSE["services"]["migrate"]
PG_IMAGE = "pgvector/pgvector:0.8.7-pg17@sha256:7d0a41464797aeb9862dfdc0bbf1526b82cfd324cdd8036df19e3545f4a9ccb8"
# what the §12 script exports (the password here is a stand-in, not a credential)
CHECK_ENV = {"DSA_VERSION": "m1-check", "DSA_PG_PORT": "55499", "DSA_PG_ADMIN_PASSWORD": "stand-in-for-the-test"}


def interpolate(value: str, env: dict[str, str]) -> str:
    """Compose's ``${VAR}``, ``${VAR:-default}`` and ``${VAR:?error}``: the only forms compose.yaml uses."""

    def sub(m: re.Match[str]) -> str:
        name, op, arg = m.groups()
        got = env.get(name, "")
        if op == "?" and not got:
            raise ValueError(f"required variable {name} is missing a value")
        return got or (arg if op == "-" else "")

    return re.sub(r"\$\{(\w+)(?::([-?])([^}]*))?\}", sub, value)


def test_project_name_and_postgres_service_are_kept():
    assert COMPOSE["name"] == "dsagents"
    assert PG["image"] == PG_IMAGE
    assert PG["restart"] == "unless-stopped"
    assert PG["environment"] == {
        "POSTGRES_DB": "dsa",
        "POSTGRES_USER": "dsa_admin",
        "POSTGRES_PASSWORD": "${DSA_PG_ADMIN_PASSWORD:?}",
    }
    assert PG["volumes"] == ["dsa_pg:/var/lib/postgresql/data"]
    assert PG["networks"] == ["dsa_core"]
    assert "dsa_pg" in COMPOSE["volumes"] and "dsa_core" in COMPOSE["networks"]


def test_postgres_is_published_on_loopback_on_a_port_variable():
    assert PG["ports"] == ["127.0.0.1:${DSA_PG_PORT:-55432}:5432"]
    assert [interpolate(p, {}) for p in PG["ports"]] == ["127.0.0.1:55432:5432"]  # the owner's stack: unchanged
    assert [interpolate(p, CHECK_ENV) for p in PG["ports"]] == ["127.0.0.1:55499:5432"]  # the isolated check project


def test_postgres_healthcheck_checks_tcp():
    # over TCP: the image's temporary first-start server answers only the local socket
    assert PG["healthcheck"]["test"] == ["CMD-SHELL", "pg_isready -h 127.0.0.1 -U dsa_admin -d dsa"]


def test_migrate_service_matches_section_10_3():
    assert MIGRATE == {
        "image": "dsa/core:${DSA_VERSION:-dev}",
        "build": {"context": ".", "dockerfile": "images/core/Dockerfile"},
        "pull_policy": "build",                    # M1-D42: docker.io/dsa/core is someone else's
        "command": ["dsa", "db", "migrate"],
        "restart": "no",
        "mem_limit": "512m",                       # M4a M4-12: every service has one (ADR-0008 §1.3 d)
        "environment": {
            "DS_AGENTS_HOME": "/srv/dsa",
            "DSA_PATHS_VIEW": "container",
            "DSA_LOG_FORMAT": "json",
            "PGHOST": "postgres",
            "PGPORT": "5432",
            "PGUSER": "dsa_admin",
            "PGDATABASE": "dsa",
            "PGPASSWORD": "${DSA_PG_ADMIN_PASSWORD:?}",
            "PGAPPNAME": "dsa-migrate",
        },
        "depends_on": {"postgres": {"condition": "service_healthy"}},
        "networks": ["dsa_core"],
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
    }


def test_build_context_holds_the_dockerfile_and_the_dockerignore():
    build = MIGRATE["build"]
    assert (ROOT / build["context"] / build["dockerfile"]).is_file()
    assert (ROOT / build["context"] / ".dockerignore").is_file()


def test_secrets_are_references_never_values():
    for service, spec in COMPOSE["services"].items():
        for var, value in spec.get("environment", {}).items():
            if re.search(r"PASSWORD|SECRET|TOKEN|KEY", var):
                assert re.fullmatch(r"\$\{[A-Z_]+:\?\}", value), f"{service}.{var} must be a required ${{VAR:?}} reference"


def test_everything_is_scoped_to_the_project_so_a_check_project_cannot_reach_the_owners_stack():
    # `-p dsa-m1-check ... down -v` deletes that project's volumes: a fixed volume, network or container name would be the owner's
    for section in ("volumes", "networks"):
        for name, spec in COMPOSE[section].items():
            spec = spec or {}
            if section == "volumes" and spec.get("external") is True:
                # M4a Revision 14: an external volume (dsa_projects) is never created or removed by compose, so `down -v`
                # cannot delete it; sandboxd refuses a stack whose DSA_STACK is not its own compose project (stack_mismatch)
                continue
            assert not spec.keys() & {"name", "external"}, f"{section}.{name} must be named by its project"
    assert not [s for s, spec in COMPOSE["services"].items() if "container_name" in spec]


def test_the_check_script_of_section_12_resolves_against_this_file():
    # the services the script names, and `build migrate`
    assert {"postgres", "migrate"} <= set(COMPOSE["services"])
    assert "build" in MIGRATE
    # DSA_VERSION=m1-check builds and runs the session's tag; without it the tag is the owner's (M1-D31)
    assert interpolate(MIGRATE["image"], CHECK_ENV) == "dsa/core:m1-check"
    assert interpolate(MIGRATE["image"], {"DSA_PG_ADMIN_PASSWORD": "x"}) == "dsa/core:dev"
    # one password feeds the server and the migrate container, and compose refuses to run without it
    pw = CHECK_ENV["DSA_PG_ADMIN_PASSWORD"]
    assert interpolate(PG["environment"]["POSTGRES_PASSWORD"], CHECK_ENV) == pw
    assert interpolate(MIGRATE["environment"]["PGPASSWORD"], CHECK_ENV) == pw
    with pytest.raises(ValueError, match="DSA_PG_ADMIN_PASSWORD"):
        interpolate(MIGRATE["environment"]["PGPASSWORD"], {})
    # `exec postgres psql -U dsa_admin -d dsa`, and migrate reaches that server by its service name on a shared network
    assert (PG["environment"]["POSTGRES_USER"], PG["environment"]["POSTGRES_DB"]) == ("dsa_admin", "dsa")
    assert (MIGRATE["environment"]["PGUSER"], MIGRATE["environment"]["PGDATABASE"]) == ("dsa_admin", "dsa")
    assert MIGRATE["environment"]["PGHOST"] in COMPOSE["services"]
    assert set(PG["networks"]) & set(MIGRATE["networks"])


# --- M2b (docs/contracts/M2b.md §10.1, M2-7): the gateway and the orchestrator; the cases above are M1's, unchanged -------------

GATEWAY = COMPOSE["services"]["gateway"]
ORCH = COMPOSE["services"]["orchestrator"]
SECRET_NAME = re.compile(r"PASSWORD|SECRET|TOKEN|KEY")


@pytest.mark.parametrize("service", ["gateway", "orchestrator"])
def test_each_service_has_the_image_settings_and_its_healthcheck(service):
    spec = COMPOSE["services"][service]
    assert spec["image"] == "dsa/core:${DSA_VERSION:-dev}" and spec["pull_policy"] == "build"
    assert spec["build"] == MIGRATE["build"]
    assert spec["command"] == ["dsa", "serve", service]
    assert spec["restart"] == "unless-stopped"
    assert spec["networks"] == ["dsa_core"] and spec["read_only"] is True
    assert spec["cap_drop"] == ["ALL"] and spec["security_opt"] == ["no-new-privileges:true"]
    assert spec["depends_on"] == {"postgres": {"condition": "service_healthy"}}
    assert spec["healthcheck"] == {"test": ["CMD", "dsa", "healthcheck", service], "interval": "30s", "timeout": "10s",
                                   "retries": 3, "start_period": "60s"}
    assert "container_name" not in spec                                         # -p scopes it to the check project


def test_the_gateway_service_matches_section_10_1():
    assert GATEWAY["environment"] == {
        "DS_AGENTS_HOME": "/srv/dsa", "DSA_PATHS_VIEW": "container", "DSA_LOG_FORMAT": "json", "PGHOST": "postgres",
        "PGPORT": "5432", "PGDATABASE": "dsa", "PGUSER": "dsa_gateway", "PGPASSWORD": "${DSA_DB_GATEWAY_PASSWORD:?}",
        "PGAPPNAME": "dsa-gateway", "DSA_TELEGRAM_BOT_TOKEN": "${DSA_TELEGRAM_BOT_TOKEN:?}",
        "DSA_TELEGRAM_ALLOWED_USER_ID": "${DSA_TELEGRAM_ALLOWED_USER_ID:-}",
        "DSA_TELEGRAM_WIDGETS": "${DSA_TELEGRAM_WIDGETS:-}",                       # GW-W1: forwarded, empty = off
        "DSA_TAG_KEY": "${DSA_TAG_KEY:?}",                                         # M7 §8.4, §16.31: k_chat's key, required
        "DS_WEBAPP_PUBLIC_URL": "${DS_WEBAPP_PUBLIC_URL:-}"}                       # M7 §8.1 (M7-7): the console's URL
    assert GATEWAY["volumes"] == ["${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/workspace/inbox:/srv/dsa/workspace/inbox",   # rw
                                  # M4a M4-12: M4b's documents, read-only
                                  "${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/workspace/projects:/srv/dsa/workspace/projects:ro",
                                  "./recipes:/srv/dsa/recipes:ro"]                 # M7 §8.1 (M7-7): /recipes (§10)
    assert "env_file" not in GATEWAY


def test_the_orchestrator_service_matches_section_10_1():
    assert ORCH["stop_grace_period"] == "120s"
    assert ORCH["env_file"] == [".env.orchestrator"]
    assert ORCH["environment"] == {
        "DS_AGENTS_HOME": "/srv/dsa", "DSA_PATHS_VIEW": "container", "DSA_LOG_FORMAT": "json",
        "DS_AGENTS_ENGINES_FILE": "/srv/dsa/config/ds_agents_engines.json", "ARGUS_API_URL": "http://host.docker.internal:8787",
        "FREELLMAPI_BASE_URL": "http://host.docker.internal:3001/v1", "NOETRIX_BASE_URL": "http://host.docker.internal:8051",
        # M4a M4-12 (§8, §9): sandboxd's address and the owner's chat id for the host-state notice
        "DSA_SANDBOXD_URL": "http://sandboxd:8791", "DSA_TELEGRAM_ALLOWED_USER_ID": "${DSA_TELEGRAM_ALLOWED_USER_ID:-}",
        # M7 §32.5 (UX-2): the engine builds plain cards when the console is configured
        "DS_WEBAPP_PUBLIC_URL": "${DS_WEBAPP_PUBLIC_URL:-}",
        # M8 §5.5, R7-9.6: the exporter, the mirror, the bench's two judge profiles and the deployed sha; empty = off
        "DSA_OTEL_TRACES_URL": "${DSA_OTEL_TRACES_URL:-}", "DSA_MLFLOW_URL": "${DSA_MLFLOW_URL:-}",
        "DSA_BENCH_JUDGE_PROFILE": "${DSA_BENCH_JUDGE_PROFILE:-}", "DSA_BENCH_JUDGE2_PROFILE": "${DSA_BENCH_JUDGE2_PROFILE:-}",
        "DSA_GIT_SHA": "${DSA_GIT_SHA:-}"}
    assert ORCH["volumes"] == ["./ds_agents_engines.json:/srv/dsa/config/ds_agents_engines.json:ro",
                               "./cookbooks:/srv/dsa/cookbooks:ro", "./skills:/srv/dsa/skills:ro",
                               "./contracts:/srv/dsa/contracts:ro", "dsa_cas:/srv/dsa/cas",
                               # M4a M4-12: the workspace rw and the image pin folder ro
                               "${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/workspace:/srv/dsa/workspace",
                               "${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/runtime/images:/srv/dsa/images:ro",
                               # M8 §5.5, M8-D43: the checkout's bench ro, the home's bench rw
                               "./bench:/srv/dsa/app-bench:ro",
                               "${DS_AGENTS_HOME_HOST:-A:/DS_Agents}/bench:/srv/dsa/bench"]
    assert ORCH["extra_hosts"] == ["host.docker.internal:host-gateway"]                    # ADR-0004
    assert "dsa_cas" in COMPOSE["volumes"]
    for mount in ORCH["volumes"][:4]:                                           # the image copies none of them (§16)
        assert (ROOT / mount.split(":")[0]).exists(), mount


def test_each_service_holds_only_its_own_secrets_and_the_orchestrator_never_the_telegram_token():
    gateway_secrets = {v for k, v in GATEWAY["environment"].items() if SECRET_NAME.search(k)}
    assert gateway_secrets == {"${DSA_DB_GATEWAY_PASSWORD:?}", "${DSA_TELEGRAM_BOT_TOKEN:?}", "${DSA_TAG_KEY:?}"}
    assert not [k for k in ORCH["environment"] if SECRET_NAME.search(k)]       # its secrets come from .env.orchestrator only
    orch_text = yaml.safe_dump(ORCH)
    for name in ("DSA_TELEGRAM_BOT_TOKEN", "DSA_DB_GATEWAY_PASSWORD", "DSA_PG_ADMIN_PASSWORD"):
        assert name not in orch_text, name
    gateway_text = yaml.safe_dump(GATEWAY)
    for name in ("DSA_DB_ORCHESTRATOR_PASSWORD", "DSA_PG_ADMIN_PASSWORD", "RAG_API_TOKEN", "ARGUS_LINK_TOKEN"):
        assert name not in gateway_text, name


def test_the_orchestrators_env_file_is_never_committed():
    lines = (ROOT / ".gitignore").read_text("utf-8").splitlines()
    assert ".env.*" in lines and "!.env.orchestrator" not in lines


def test_the_orchestrators_grace_outlasts_the_workers_stop():
    from ds_agents.engine.substrate_reconciler import STOP_GRACE_S

    assert int(ORCH["stop_grace_period"].removesuffix("s")) > STOP_GRACE_S      # leases released inside compose's grace


def test_a_check_project_resolves_the_two_services_with_its_own_tag():
    env = {**CHECK_ENV, "DSA_VERSION": "m2b-check", "DSA_DB_GATEWAY_PASSWORD": "stand-in", "DSA_TELEGRAM_BOT_TOKEN": "stand-in"}
    for spec in (GATEWAY, ORCH):
        assert interpolate(spec["image"], env) == "dsa/core:m2b-check"
    with pytest.raises(ValueError, match="DSA_DB_GATEWAY_PASSWORD"):            # compose refuses to start without it
        interpolate(GATEWAY["environment"]["PGPASSWORD"], CHECK_ENV)
