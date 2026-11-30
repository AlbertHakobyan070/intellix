"""M7-7's static checks of compose.yaml (docs/contracts/M7.md §8.1-§8.4, §12.3, §13's M7-7 row): the `api` and `cloudflared`
services, the network `dsa_edge`, the gateway's two additions and who holds which secret.

Nothing here runs docker or docker compose: compose.yaml is parsed as YAML, as tests/infra/test_compose_static.py and
tests/test_core_dockerfile.py parse it, and the contract's own blocks (§8.1, §8.2) and table (§12.3) are read from
docs/contracts/M7.md, so the file and the contract cannot drift apart (LR3). Every value below that looks like a secret is
a fixed stand-in (`example.invalid`, `stand-in-...`), never a credential.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from ds_agents.health.heartbeats import SERVICES as HEARTBEAT_SERVICES

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / "compose.yaml").read_text("utf-8")
COMPOSE = yaml.safe_load(TEXT)
SERVICES = COMPOSE["services"]
CONTRACT = (ROOT / "docs" / "contracts" / "M7.md").read_text("utf-8")
SECRET_NAME = re.compile(r"PASSWORD|SECRET|TOKEN|KEY")              # tests/infra/test_compose_static.py's rule
# a bare hostname under a common public suffix (a console hostname written down without its scheme); image registries apart
HOSTNAME = re.compile(r"\b[a-z0-9-]+\.(?:com|net|org|am|dev|io|app|me|xyz|ai|co|info|cloud|site|online|tech)\b")
REGISTRIES = {"docker.io", "ghcr.io"}
REQUIRED = re.compile(r"\$\{[A-Z_]+:\?\}")
HOME = "${DS_AGENTS_HOME_HOST:-A:/DS_Agents}"
UPLOADS = f"{HOME}/workspace/inbox/uploads:/srv/dsa/workspace/inbox/uploads"
# §8.2's floor, the image the SSE spike ran live (docs/notes/M0-spikes/0005-sse-tunnel.md:115-120)
FLOOR = (2026, 10, 1)
# Fixed strings for this file's static interpolation only, never a pattern for a check script: a real check stack draws
# DSA_TAG_KEY and DSA_INITDATA_KEY fresh per check (`secrets.token_hex(32)`), never fixed and never written down (§8.2,
# C8-5); the api and `tag_key.read_tag_key` would refuse these two values (not 64 hex).
CHECK_ENV = {"DSA_DB_API_PASSWORD": "stand-in-api-password", "DSA_INITDATA_KEY": "stand-in-initdata-key",
             "DSA_TAG_KEY": "stand-in-tag-key", "DSA_CF_TUNNEL_TOKEN": "stand-in-tunnel-token"}


def service(name: str) -> dict:
    assert name in SERVICES, f"compose.yaml has no `{name}` service (docs/contracts/M7.md §8)"
    return SERVICES[name]


def section(start: str, end: str) -> str:
    """The contract's text from the heading `start` up to the heading `end`."""
    head = CONTRACT.index(f"\n{start}")
    return CONTRACT[head:CONTRACT.index(f"\n{end}", head + 1)]


def block(start: str, end: str) -> str:
    """The first ```yaml block of that section, as the contract prints it."""
    found = re.search(r"```yaml\n(.*?)\n```", section(start, end), re.S)
    assert found, f"no yaml block under {start}"
    return found[1]


BLOCK_API = block("### 8.1 ", "### 8.2 ")
BLOCK_TUNNEL = block("### 8.2 ", "### 8.3 ")
FROZEN_API = yaml.safe_load("services:\n" + BLOCK_API)["services"]["api"]
FROZEN_TUNNEL = yaml.safe_load("services:\n" + BLOCK_TUNNEL)


def api_env_names() -> list[str]:
    """§12.3's rows whose "Where" names "api env", read from the table as tests/test_core_dockerfile.py:132-143 reads M4a's."""
    names: list[str] = []
    for line in section("### 12.3 ", "### 12.4 ").splitlines():
        cols = [c.strip() for c in line.split("|")]
        if len(cols) > 3 and cols[1].startswith("`D") and "api env" in cols[2]:
            names += re.findall(r"`(DS[A-Z_]+)`", cols[1])
    return names


def interpolate(value: str, env: dict[str, str]) -> str:
    """Compose's `${VAR}`, `${VAR:-default}` and `${VAR:?error}` (tests/infra/test_compose_static.py's reading)."""

    def sub(m: re.Match[str]) -> str:
        name, op, arg = m.groups()
        got = env.get(name, "")
        if op == "?" and not got:
            raise ValueError(f"required variable {name} is missing a value")
        return got or (arg if op == "-" else "")

    return re.sub(r"\$\{(\w+)(?::([-?])([^}]*))?\}", sub, value)


def holders(name: str) -> set[str]:
    """The services whose compose text names that variable anywhere (environment, volumes, command, labels)."""
    return {n for n, spec in SERVICES.items() if name in yaml.safe_dump(spec)}


def writable(volumes: list[str]) -> list[str]:
    return [v for v in volumes if not v.endswith(":ro")]


# --- §8.3's compose test: the tunnel reaches the api and nothing else ---------------------------------------------------------

def test_cloudflared_has_no_port_no_volume_only_the_edge_network_its_profile_and_one_variable():
    tunnel = service("cloudflared")
    assert "ports" not in tunnel and "volumes" not in tunnel
    assert tunnel["networks"] == ["dsa_edge"]                               # never dsa_core: no service name but `api`
    assert tunnel["profiles"] == ["tunnel"]                                 # only the owner's stack runs it (§8.2)
    assert tunnel["environment"] == {"TUNNEL_TOKEN": "${DSA_CF_TUNNEL_TOKEN:?}"}
    assert "env_file" not in tunnel and "extra_hosts" not in tunnel and "container_name" not in tunnel
    assert "network_mode" not in tunnel and "privileged" not in tunnel


def test_the_api_is_the_only_other_service_on_the_edge_network():
    service("cloudflared")
    on_edge = {n for n, spec in SERVICES.items() if "dsa_edge" in spec.get("networks", [])}
    assert on_edge == {"api", "cloudflared"}
    assert service("api")["networks"] == ["dsa_core", "dsa_edge"]
    # both networks are the project's own: a fixed name or an external one would be shared with a check stack
    assert COMPOSE["networks"] == {"dsa_core": None, "dsa_edge": None}
    for name, spec in SERVICES.items():
        assert "network_mode" not in spec, name                             # `host` would sit beside the host's loopback


def test_no_service_but_the_api_and_postgres_publishes_a_port_and_both_on_loopback():
    assert {n for n, spec in SERVICES.items() if spec.get("ports")} == {"api", "postgres"}
    api = service("api")
    assert api["ports"] == ["127.0.0.1:${DSA_API_PORT:-8794}:8790"]
    assert interpolate(api["ports"][0], {}) == "127.0.0.1:8794:8790"        # 8790 on the host is the control panel's
    assert interpolate(api["ports"][0], {"DSA_API_PORT": "8799"}) == "127.0.0.1:8799:8790"    # a check stack's own port
    for name in ("api", "postgres"):
        assert all(p.startswith("127.0.0.1:") for p in SERVICES[name]["ports"]), name


# --- §8.2: the connector as frozen ---------------------------------------------------------------------------------------------

def test_cloudflared_matches_section_8_2_but_for_its_pin():
    tunnel, frozen = dict(service("cloudflared")), dict(FROZEN_TUNNEL["services"]["cloudflared"])
    assert frozen.pop("image") == "cloudflare/cloudflared:<tag>@sha256:<digest>"      # the contract leaves the pin open
    tunnel.pop("image")
    tmpfs = tunnel.pop("tmpfs", None)                   # §8.2: allowed only when cloudflared needs it, with a recorded reason
    assert tunnel == frozen
    assert tunnel["command"] == ["tunnel", "--no-autoupdate", "run"]        # the spike's live command (0005:42)
    assert tunnel["depends_on"] == {"api": {"condition": "service_healthy"}}
    assert tunnel["read_only"] is True and tunnel["cap_drop"] == ["ALL"]
    assert tunnel["security_opt"] == ["no-new-privileges:true"]
    if tmpfs is not None:
        lines = TEXT.splitlines()
        at = next(i for i, ln in enumerate(lines) if ln.startswith("  cloudflared:"))
        end = next(i for i in range(at + 1, len(lines)) if re.match(r"\S|  \S", lines[i]))
        (line,) = [ln for ln in lines[at:end] if ln.strip().startswith("tmpfs:")]
        assert "#" in line, "a tmpfs on cloudflared carries its recorded reason on its line (§8.2)"


def test_cloudflareds_image_is_pinned_by_tag_and_digest_at_or_after_the_floor():
    image = service("cloudflared")["image"]
    pinned = re.fullmatch(r"cloudflare/cloudflared:(\d{4})\.(\d{1,2})\.(\d{1,2})@sha256:[0-9a-f]{64}", image)
    assert pinned, "a released tag with its digest, never `latest` (DECISIONS L-02)"
    assert tuple(int(part) for part in pinned.groups()) >= FLOOR


def test_the_top_level_networks_are_section_8_2s():
    assert COMPOSE["networks"] == FROZEN_TUNNEL["networks"] == {"dsa_core": None, "dsa_edge": None}


# --- §8.1: the api service as frozen --------------------------------------------------------------------------------------------

def test_the_api_service_is_section_8_1s_block():
    assert service("api") == FROZEN_API
    assert list(service("api")["environment"]) == list(FROZEN_API["environment"])     # the block's order too
    assert service("api")["volumes"] == FROZEN_API["volumes"]


@pytest.mark.parametrize("frozen", [BLOCK_API, BLOCK_TUNNEL], ids=["api", "cloudflared"])
def test_the_blocks_comments_are_kept(frozen):
    kept = TEXT.splitlines()
    for line in frozen.splitlines():
        if line.lstrip().startswith("#"):
            assert line.rstrip() in kept, f"compose.yaml lacks the contract's comment line: {line.strip()}"
        elif "#" in line and "<tag>" not in line:
            assert line.rstrip() in kept, f"compose.yaml's line differs from the contract's: {line.strip()}"


def test_the_api_runs_the_core_image_as_the_other_services_and_has_its_healthcheck():
    api, gateway = service("api"), SERVICES["gateway"]
    assert api["image"] == gateway["image"] == "dsa/core:${DSA_VERSION:-dev}"
    assert api["build"] == gateway["build"] and api["pull_policy"] == "build"
    assert api["command"] == ["dsa", "serve", "api"] and api["restart"] == "unless-stopped"
    assert api["depends_on"] == {"postgres": {"condition": "service_healthy"}}
    assert api["healthcheck"] == {"test": ["CMD", "dsa", "healthcheck", "api"], "interval": "30s", "timeout": "10s",
                                  "retries": 3, "start_period": "60s"}
    assert "api" in HEARTBEAT_SERVICES                                      # `dsa healthcheck api` is a service it knows
    assert "container_name" not in api and "profiles" not in api


def test_the_api_never_gets_the_bot_token_and_has_no_env_file():
    api = service("api")
    assert "DSA_TELEGRAM_BOT_TOKEN" not in yaml.safe_dump(api)              # anywhere: environment, command, volumes
    assert "env_file" not in api                                            # an env file would hand it every secret in .env
    assert holders("DSA_TELEGRAM_BOT_TOKEN") == {"gateway"}
    for name in ("DSA_PG_ADMIN_PASSWORD", "DSA_DB_GATEWAY_PASSWORD", "DSA_DB_ORCHESTRATOR_PASSWORD", "DSA_SANDBOXD_TOKEN",
                 "DSA_CF_TUNNEL_TOKEN", "RAG_API_TOKEN", "ARGUS_LINK_TOKEN"):
        assert name not in yaml.safe_dump(api), name


def test_the_apis_only_writable_mount_is_the_uploads_folder():
    api = service("api")
    assert writable(api["volumes"]) == [UPLOADS]
    assert api["read_only"] is True and api["tmpfs"] == ["/tmp"]
    assert api["cap_drop"] == ["ALL"] and api["security_opt"] == ["no-new-privileges:true"]
    assert not [v for v in api["volumes"] if "docker.sock" in v]            # only sandboxd talks to Docker
    assert "extra_hosts" not in api and "group_add" not in api and "privileged" not in api
    # the rest of the inbox and the workspace stay out: only the staging folder, never its parents
    assert not [v for v in api["volumes"] if "/workspace" in v and v != UPLOADS]


def test_the_api_mounts_the_three_catalogue_roots_the_recipes_and_the_engines_file_read_only():
    volumes = service("api")["volumes"]
    for mount in ("./cookbooks:/srv/dsa/cookbooks:ro", "./skills:/srv/dsa/skills:ro", "./contracts:/srv/dsa/contracts:ro",  # FC-1
                  "./recipes:/srv/dsa/recipes:ro", "./ds_agents_engines.json:/srv/dsa/config/ds_agents_engines.json:ro",
                  "dsa_cas:/srv/dsa/cas:ro", "dsa_projects:/srv/dsa/projects:ro"):
        assert mount in volumes, mount
        source = mount.split(":")[0]
        if source.startswith("./"):
            assert (ROOT / source).exists(), f"{source}: docker would create an empty directory in its place"
        else:
            assert source in COMPOSE["volumes"], source


def test_the_api_reads_the_engines_file_it_mounts_and_container_paths():
    api = service("api")
    env = api["environment"]
    (mount,) = [v for v in api["volumes"] if v.startswith("./ds_agents_engines.json:")]
    assert env["DS_AGENTS_ENGINES_FILE"] == mount.split(":")[1] == "/srv/dsa/config/ds_agents_engines.json"
    assert env["DS_AGENTS_ENGINES_FILE"] == SERVICES["orchestrator"]["environment"]["DS_AGENTS_ENGINES_FILE"]
    assert env["DSA_PATHS_VIEW"] == "container"                             # W0g ruling 15: api/policy.py's blob_flags
    assert env["DS_AGENTS_HOME"] == "/srv/dsa" and env["DSA_LOG_FORMAT"] == "json"


def test_the_apis_owner_id_is_the_soft_form_as_the_gateways_and_the_orchestrators():
    # compose interpolates the whole file: a `:?` would stop every service while the id is unset (§8.1)
    for name in ("api", "gateway", "orchestrator"):
        assert service(name)["environment"]["DSA_TELEGRAM_ALLOWED_USER_ID"] == "${DSA_TELEGRAM_ALLOWED_USER_ID:-}", name
    assert interpolate(service("api")["environment"]["DSA_TELEGRAM_ALLOWED_USER_ID"], {}) == ""


def test_every_section_12_3_api_setting_is_in_the_apis_environment():
    env = service("api")["environment"]
    names = api_env_names()
    assert {"DSA_INITDATA_KEY", "DSA_TAG_KEY", "DSA_TELEGRAM_ALLOWED_USER_ID", "DS_WEBAPP_PUBLIC_URL",
            "DSA_INITDATA_MAX_AGE_S", "DSA_UPLOAD_DISK_FLOOR_GIB"} <= set(names) and len(names) >= 11
    assert [n for n in names if n not in env] == []
    required = {"DSA_INITDATA_KEY", "DSA_TAG_KEY"}
    for name in names:                                  # an empty value means "the §12.3 default", as for sandboxd
        assert env[name] == (f"${{{name}:?}}" if name in required else f"${{{name}:-}}"), name


def test_the_apis_secrets_are_three_required_references():
    env = service("api")["environment"]
    assert {k: v for k, v in env.items() if SECRET_NAME.search(k)} == {
        "PGPASSWORD": "${DSA_DB_API_PASSWORD:?}", "DSA_INITDATA_KEY": "${DSA_INITDATA_KEY:?}", "DSA_TAG_KEY": "${DSA_TAG_KEY:?}"}
    assert (env["PGUSER"], env["PGHOST"], env["PGPORT"], env["PGDATABASE"], env["PGAPPNAME"]) == (
        "dsa_api", "postgres", "5432", "dsa", "dsa-api")
    assert "DSA_DB_URL" not in env                      # Q-auth-6: the api reads the PG* variables compose gives it


def test_every_variable_named_like_a_secret_is_a_required_reference_never_a_value():
    # the rule of tests/infra/test_compose_static.py:92-96 and tests/test_core_dockerfile.py:110-113, with M7's services in
    service("api"), service("cloudflared")
    for name, spec in SERVICES.items():
        for var, value in spec.get("environment", {}).items():
            if SECRET_NAME.search(var):
                assert REQUIRED.fullmatch(value), f"{name}.{var} must be a required ${{VAR:?}} reference"
    # and nothing that looks like a key, a tunnel token or the owner's hostname is written down anywhere in the file
    assert not re.search(r"(?<![0-9a-f:])[0-9a-f]{64}(?![0-9a-f])", TEXT)   # an image digest follows `sha256:`
    assert not re.search(r"eyJ[A-Za-z0-9_-]{20,}", TEXT)                    # a tunnel token is base64 JSON
    assert not re.search(r"https://(?!\$)", TEXT)                           # no public URL, the owner's least of all
    assert not re.search(r"(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", TEXT)     # no tunnel id (a UUID)
    assert not re.search(r"(?i)cfargotunnel|trycloudflare", TEXT)           # nor a tunnel's own hostname
    assert set(HOSTNAME.findall(TEXT.lower())) <= REGISTRIES                # nor a bare hostname, in a comment either


# --- who holds which secret (§8.4) ----------------------------------------------------------------------------------------------

def test_each_m7_secret_reaches_its_holders_only():
    assert holders("DSA_INITDATA_KEY") == {"api"}                           # the gateway never holds the derived key
    assert holders("DSA_DB_API_PASSWORD") == {"api"}
    assert holders("DSA_CF_TUNNEL_TOKEN") == {"cloudflared"}
    assert holders("TUNNEL_TOKEN") == {"cloudflared"}
    assert holders("DSA_TAG_KEY") == {"api", "gateway"}                     # the orchestrator's: .env.orchestrator


def test_the_orchestrator_gets_the_tag_key_from_its_env_file_only_as_the_sandboxd_token():
    orch = SERVICES["orchestrator"]
    assert "DSA_TAG_KEY" not in yaml.safe_dump(orch) and orch["env_file"] == [".env.orchestrator"]
    assert not [k for k in orch["environment"] if SECRET_NAME.search(k)]
    from ds_agents import cli_secrets

    assert "DSA_TAG_KEY" in cli_secrets.TOKENS                              # §16.31: `split` copies it, as the sandboxd token


def test_the_gateway_forwards_the_console_url_keeps_the_tag_key_and_mounts_the_recipes_read_only():
    gateway = SERVICES["gateway"]
    env = gateway["environment"]
    assert env["DS_WEBAPP_PUBLIC_URL"] == "${DS_WEBAPP_PUBLIC_URL:-}"       # else console_url is None in the container
    assert env["DSA_TAG_KEY"] == "${DSA_TAG_KEY:?}"                         # §16.31's line, kept
    assert list(env).index("DSA_TAG_KEY") < list(env).index("DS_WEBAPP_PUBLIC_URL")       # §8.1: it comes before them
    assert "./recipes:/srv/dsa/recipes:ro" in gateway["volumes"]
    assert writable(gateway["volumes"]) == [f"{HOME}/workspace/inbox:/srv/dsa/workspace/inbox"]      # as before M7
    assert {k for k in env if SECRET_NAME.search(k)} == {"PGPASSWORD", "DSA_TELEGRAM_BOT_TOKEN", "DSA_TAG_KEY"}
    assert gateway["networks"] == ["dsa_core"] and "ports" not in gateway and "env_file" not in gateway
    assert env["DS_WEBAPP_PUBLIC_URL"] == service("api")["environment"]["DS_WEBAPP_PUBLIC_URL"]      # one URL for both


# --- the rest of the stack is as it was -----------------------------------------------------------------------------------------

def test_every_service_keeps_a_memory_limit():
    service("api"), service("cloudflared")
    for name, spec in SERVICES.items():
        assert re.fullmatch(r"\d+[mg]", str(spec.get("mem_limit", ""))), name
    assert SERVICES["api"]["mem_limit"] == "1g" and SERVICES["cloudflared"]["mem_limit"] == "256m"


M10_1 = {"backup-dump", "backup", "drill-db", "drill-restore", "drill-verify", "restore-db", "restore-cas"}  # M10-1 profiles


def test_m7_adds_two_services_and_one_network_and_no_volume():
    assert set(SERVICES) - M10_1 == {"postgres", "migrate", "gateway", "orchestrator", "sandboxd", "egress", "api",
                                     "cloudflared"}
    assert set(COMPOSE["volumes"]) - {"dsa_drill_pg", "dsa_drill_cas"} == {"dsa_pg", "dsa_cas", "dsa_projects",
        "dsa_egress_grants", "dsa_egress_log"}
    for name in ("postgres", "migrate", "gateway", "orchestrator", "sandboxd", "egress"):
        assert SERVICES[name]["networks"] == ["dsa_core"], name
    assert [n for n, spec in SERVICES.items() if any("docker.sock" in v for v in spec.get("volumes", []))] == ["sandboxd"]
    assert {n for n, spec in SERVICES.items() if "profiles" in spec} - M10_1 == {"egress", "cloudflared"}
    # no other service gained one of M7's settings: the console URL (the owner's hostname) reaches the api, the gateway and
    # the orchestrator only (M7 §32.5, §32.12 ruling 9: the engine builds the plain cards when the console is configured)
    assert holders("DS_WEBAPP_PUBLIC_URL") == {"api", "gateway", "orchestrator"}
    for name in set(api_env_names()) - {"DSA_TAG_KEY", "DSA_TELEGRAM_ALLOWED_USER_ID", "DS_WEBAPP_PUBLIC_URL"}:
        assert holders(name) == {"api"}, name


# --- a check stack (§8.2): stand-ins resolve every new reference, and compose refuses to run without one ------------------------

def test_a_check_stack_resolves_the_new_references_with_its_stand_ins():
    api, tunnel = service("api")["environment"], service("cloudflared")["environment"]
    assert interpolate(api["PGPASSWORD"], CHECK_ENV) == CHECK_ENV["DSA_DB_API_PASSWORD"]
    assert interpolate(api["DSA_INITDATA_KEY"], CHECK_ENV) == CHECK_ENV["DSA_INITDATA_KEY"]
    assert interpolate(api["DSA_TAG_KEY"], CHECK_ENV) == CHECK_ENV["DSA_TAG_KEY"]
    assert interpolate(SERVICES["gateway"]["environment"]["DSA_TAG_KEY"], CHECK_ENV) == CHECK_ENV["DSA_TAG_KEY"]    # one key
    assert interpolate(tunnel["TUNNEL_TOKEN"], CHECK_ENV) == CHECK_ENV["DSA_CF_TUNNEL_TOKEN"]
    for name in api_env_names():                        # every other setting is empty there: the §12.3 default
        if name not in CHECK_ENV:
            assert interpolate(api[name], CHECK_ENV) == "", name


@pytest.mark.parametrize(("where", "var", "missing"), [
    ("api", "PGPASSWORD", "DSA_DB_API_PASSWORD"), ("api", "DSA_INITDATA_KEY", "DSA_INITDATA_KEY"),
    ("api", "DSA_TAG_KEY", "DSA_TAG_KEY"), ("cloudflared", "TUNNEL_TOKEN", "DSA_CF_TUNNEL_TOKEN")])
def test_compose_refuses_to_run_without_each_required_secret(where, var, missing):
    # F2-6: so the owner's .env holds them before any compose command from a commit with this file
    env = {k: v for k, v in CHECK_ENV.items() if k != missing}
    with pytest.raises(ValueError, match=missing):
        interpolate(service(where)["environment"][var], env)
