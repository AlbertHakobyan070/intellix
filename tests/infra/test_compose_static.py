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
            assert not (spec or {}).keys() & {"name", "external"}, f"{section}.{name} must be named by its project"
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
