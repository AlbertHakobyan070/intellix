"""M8-3's static checks of compose.obs.yaml and of compose.yaml's orchestrator (docs/contracts/M8.md sections 5.5, 9.5, 10,
R7-9.5 and 9.6, 21.10 items 3 to 5; M8-D26, M8-D28, M8-D43).

Nothing here runs docker or docker compose: both files are parsed as YAML, as tests/test_compose_m7.py parses compose.yaml.
The image pins are read from docs/notes/M8-evidence/versions_2026-11-26.md, so the file and the evidence cannot drift apart."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
OBS_TEXT = (ROOT / "compose.obs.yaml").read_text("utf-8")
OBS = yaml.safe_load(OBS_TEXT)
COMPOSE_TEXT = (ROOT / "compose.yaml").read_text("utf-8")
COMPOSE = yaml.safe_load(COMPOSE_TEXT)
ORCH = COMPOSE["services"]["orchestrator"]
VERSIONS = (ROOT / "docs" / "notes" / "M8-evidence" / "versions_2026-11-26.md").read_text("utf-8")
SECRET_NAME = re.compile(r"PASSWORD|SECRET|TOKEN|KEY")              # tests/infra/test_compose_static.py's rule
HOME = "${DS_AGENTS_HOME_HOST:-A:/DS_Agents}"
FORWARDED = ("DSA_OTEL_TRACES_URL", "DSA_MLFLOW_URL", "DS_WEBAPP_PUBLIC_URL", "DSA_BENCH_JUDGE_PROFILE",
             "DSA_BENCH_JUDGE2_PROFILE", "DSA_GIT_SHA")
BENCH_MOUNTS = ("./bench:/srv/dsa/app-bench:ro", f"{HOME}/bench:/srv/dsa/bench")


def pin(image: str) -> tuple[str, str, str]:
    """(tag, index digest, linux/amd64 digest) of `image` from the versions note's Images table."""
    for line in VERSIONS.splitlines():
        cols = [c.strip() for c in line.split("|")]
        if len(cols) > 6 and cols[1] == image:
            return cols[2], cols[4], cols[5]
    raise AssertionError(f"{image} is not in the versions note")


def image_line(service: str) -> str:
    lines = OBS_TEXT.splitlines()
    at = lines.index(f"  {service}:")
    return next(ln for ln in lines[at + 1:] if ln.strip().startswith("image:"))


# --- compose.obs.yaml: the two services (section 5.5, R7-9.5) -----------------------------------------------------------------

def test_the_file_holds_phoenix_and_mlflow_only_and_their_two_volumes():
    assert set(OBS) == {"services", "volumes"}
    assert set(OBS["services"]) == {"phoenix", "mlflow"}
    assert OBS["volumes"] == {"dsa_phoenix": None, "dsa_mlflow": None}      # declared here, named by the project


def test_each_service_is_hardened_and_only_under_profile_obs():
    for name, spec in OBS["services"].items():
        assert spec["profiles"] == ["obs"], name
        assert spec["restart"] == "unless-stopped", name
        assert spec["networks"] == ["dsa_core"], name                       # dsa_core only: never dsa_edge, never a kernel's
        assert spec["cap_drop"] == ["ALL"] and spec["security_opt"] == ["no-new-privileges:true"], name
        assert spec["mem_limit"] == "1g", name                              # R7-9.5: lowered to the L3/L4 peak later
        for absent in ("env_file", "network_mode", "privileged", "container_name", "extra_hosts", "build", "cap_add",
                       "devices", "pid", "ipc", "group_add"):
            assert absent not in spec, (name, absent)
        assert not [v for v in spec.get("volumes", []) if "docker.sock" in v], name


def test_the_ports_are_published_on_loopback_only():
    assert OBS["services"]["phoenix"]["ports"] == ["127.0.0.1:6006:6006"]
    assert OBS["services"]["mlflow"]["ports"] == ["127.0.0.1:5000:5000"]


def test_each_volume_is_its_own_named_volume():
    assert OBS["services"]["phoenix"]["volumes"] == ["dsa_phoenix:/mnt/data"]
    assert OBS["services"]["mlflow"]["volumes"] == ["dsa_mlflow:/mlflow"]


def test_the_images_are_pinned_by_the_index_digest_of_the_versions_note_with_the_tag_in_a_comment():
    for service, image in (("phoenix", "arizephoenix/phoenix"), ("mlflow", "ghcr.io/mlflow/mlflow")):
        tag, index, _amd64 = pin(image)
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", index)
        assert OBS["services"][service]["image"] == f"{image}@{index}", service
        line = image_line(service)
        assert "#" in line and f"{image}:{tag}" in line.split("#", 1)[1], line      # the tag, in the image line's comment
    assert pin("arizephoenix/phoenix")[0] == "version-21.0.0" and pin("ghcr.io/mlflow/mlflow")[0] == "v3.18.0"


def test_phoenix_listens_on_its_container_address_without_auth_or_outbound_requests():
    env = OBS["services"]["phoenix"]["environment"]
    assert env == {
        "PHOENIX_HOST": "0.0.0.0",                      # the default 127.0.0.1 would not answer on dsa_core
        "PHOENIX_PORT": "6006",                         # the UI and OTLP/HTTP /v1/traces (21.10 item 4: confirmed at L3)
        "PHOENIX_WORKING_DIR": "/mnt/data",             # its SQLite database, in the volume
        "PHOENIX_ENABLE_AUTH": "false",                 # a non-loopback host turns auth on; Phoenix has no credential (§10)
        "PHOENIX_ALLOW_EXTERNAL_RESOURCES": "false",    # no fonts, telemetry, WASM download or price fetch from the internet
        "PHOENIX_TELEMETRY_ENABLED": "false",
        "PHOENIX_ENABLE_MCP_SERVER": "false",           # its /mcp is CORS '*' and unguarded when auth is off
        "PHOENIX_DISABLE_AGENT_ASSISTANT": "true",
        "PHOENIX_ALLOWED_SANDBOX_PROVIDERS": "NONE",
        "PHOENIX_CSRF_TRUSTED_ORIGINS": "http://localhost:6006,http://127.0.0.1:6006",
    }


def test_no_web_page_can_reach_phoenix_through_the_browser():
    """Red team (C4 security), from the Phoenix 21.0.0 sources: with auth off, /mcp is mounted without a bearer guard
    (server/app.py:1288-1291) and answered with `Access-Control-Allow-Origin: *` (middleware/anonymous_cors.py:57-110); every
    /v1 route, DELETE included, is one of its tools (server/mcp_server.py:526-531). Any web page in the owner's browser could
    read or delete every span, local_only runs' included. So the MCP server, the agent assistant and its sandboxes are off,
    and a foreign Origin or Referer is refused (app.py:385-415, :1044-1052; the orchestrator sends neither)."""
    env = OBS["services"]["phoenix"]["environment"]
    assert env.get("PHOENIX_ENABLE_MCP_SERVER") == "false"                  # config.py:3771-3772 defaults it to True
    assert env.get("PHOENIX_DISABLE_AGENT_ASSISTANT") == "true"             # config.py:3767-3768: on unless disabled
    assert env.get("PHOENIX_ALLOWED_SANDBOX_PROVIDERS") == "NONE"           # config.py:1340-1352: unset allows every kind
    origins = env.get("PHOENIX_CSRF_TRUSTED_ORIGINS", "").split(",")
    assert origins == ["http://localhost:6006", "http://127.0.0.1:6006"]    # compared by hostname: loopback only


def test_mlflow_runs_mlflow_server_on_sqlite_in_its_volume_with_the_verified_host_check():
    spec = OBS["services"]["mlflow"]
    assert spec["command"] == [
        "mlflow", "server", "--host", "0.0.0.0", "--port", "5000",
        "--backend-store-uri", "sqlite:////mlflow/mlflow.db", "--artifacts-destination", "/mlflow/artifacts",
        "--allowed-hosts", "mlflow:5000,localhost:5000,127.0.0.1:5000"]        # 21.10 item 5: the values carry the port
    assert spec["environment"] == {"MLFLOW_DISABLE_TELEMETRY": "true"}


def test_no_secret_no_variable_and_no_otel_setting_in_the_file():
    for name, spec in OBS["services"].items():
        for var in spec.get("environment", {}):
            assert not SECRET_NAME.search(var), (name, var)
            assert not var.startswith("OTEL_"), (name, var)
    assert "${" not in OBS_TEXT                                              # nothing interpolated: no secret can enter
    assert not re.search(r"https://", OBS_TEXT)


def test_no_kernel_network_is_dsa_core():
    from ds_agents.sandboxd.docker_ops import PROFILES, kernel_create_body

    profile = next(p for p, spec in PROFILES.items() if spec.mem_bytes is not None and spec.cpus is not None)
    body = kernel_create_body("dsagents", "dsagents_projects", "demo", "python", "sha256:" + "0" * 64, profile, "stand-in")
    assert body["HostConfig"]["NetworkMode"] == "dsagents_sbx_demo"
    assert "dsa_core" not in body["HostConfig"]["NetworkMode"] and "NetworkingConfig" not in body
    assert "dsa_core" in COMPOSE["networks"]                                  # the network both obs services join


# --- compose.yaml: the orchestrator's six variables and two bench mounts (section 5.5, R7-9.6, M8-D43) -------------------------

def test_the_orchestrator_forwards_the_six_variables_each_empty_by_default():
    env = ORCH["environment"]
    for name in FORWARDED:
        assert env[name] == f"${{{name}:-}}", name
    assert not [k for k in env if k.startswith("OTEL_")]                      # R7-9.3: the stack sets no OTEL_* variable
    for text in (COMPOSE_TEXT, OBS_TEXT):                                     # an SDK's OTEL_* name, not DSA_OTEL_TRACES_URL
        assert not re.search(r"(?<![A-Za-z0-9_])OTEL_", text)


def test_the_orchestrator_mounts_the_checkouts_bench_read_only_and_the_homes_bench_read_write():
    volumes = ORCH["volumes"]
    for mount in BENCH_MOUNTS:
        assert mount in volumes, mount
    assert (ROOT / "bench").is_dir()                                          # else docker would create an empty folder
    assert ORCH["read_only"] is True                                          # both are bind mounts, so it stays read-only
    assert [v for v in volumes if "/srv/dsa/app-bench" in v] == [BENCH_MOUNTS[0]]
    assert [v for v in volumes if v.endswith(":/srv/dsa/bench")] == [BENCH_MOUNTS[1]]


def test_the_judge_profiles_and_the_sha_reach_the_orchestrator_only():
    for name in ("DSA_OTEL_TRACES_URL", "DSA_MLFLOW_URL", "DSA_BENCH_JUDGE_PROFILE", "DSA_BENCH_JUDGE2_PROFILE", "DSA_GIT_SHA"):
        holders = {n for n, spec in COMPOSE["services"].items() if name in yaml.safe_dump(spec)}
        assert holders == {"orchestrator"}, name
