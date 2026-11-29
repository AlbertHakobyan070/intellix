"""M10-1's services in compose.yaml (docs/runbooks/restore.md): parsed as YAML, never run. They sit behind their own profiles,
start nothing of the live stack, and touch no live volume: the backup reads the CAS read-only and the live database over the
network; the drill has its own database and CAS volume and names only its own server; only the real restore writes live data.
No network is added: M7 §8.2 freezes the top-level networks."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from ds_agents.ops import backup

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "compose.yaml").read_text("utf-8"))
SERVICES = COMPOSE["services"]
LIVE = {"postgres", "migrate", "gateway", "orchestrator", "sandboxd", "egress", "api", "cloudflared"}
PROFILES = {"backup-dump": "backup", "backup": "backup", "drill-db": "restore-drill", "drill-restore": "restore-drill",
            "drill-verify": "restore-drill", "restore-db": "restore", "restore-cas": "restore"}
HOME = "${DS_AGENTS_HOME_HOST:-A:/DS_Agents}"
BACKUPS_RW, BACKUPS_RO = f"{HOME}/backups:/srv/dsa/backups", f"{HOME}/backups:/srv/dsa/backups:ro"
LIVE_VOLUMES = {"dsa_pg", "dsa_cas", "dsa_projects", "dsa_egress_grants", "dsa_egress_log"}
CORE_IMAGE = "dsa/core:${DSA_VERSION:-dev}"
SECRET_NAME = re.compile(r"PASSWORD|SECRET|TOKEN|KEY")


def script(name: str) -> str:
    entry = SERVICES[name]["entrypoint"]
    assert entry[:2] == ["sh", "-ec"], name
    return entry[2]


def named_volumes(spec: dict) -> dict[str, str]:
    """{volume: mode} of the named-volume mounts (a bind mount starts with a path or a variable)."""
    out = {}
    for mount in spec.get("volumes", []):
        source = mount.split(":")[0]
        if not source.startswith((".", "/", "$")):
            out[source] = "ro" if mount.endswith(":ro") else "rw"
    return out


def test_the_new_services_each_sit_behind_their_own_profile():
    assert set(SERVICES) - LIVE == set(PROFILES)
    for name, profile in PROFILES.items():
        assert SERVICES[name]["profiles"] == [profile], name


def test_no_new_service_starts_or_waits_for_a_live_service_or_publishes_anything():
    for name in PROFILES:
        spec = SERVICES[name]
        assert set(spec.get("depends_on", {})) <= {"drill-db"}, name     # `run` never touches the live postgres
        for key in ("ports", "container_name", "build", "env_file", "privileged", "extra_hosts"):
            assert key not in spec, (name, key)
        assert "docker.sock" not in yaml.safe_dump(spec), name
        assert spec["restart"] == "no" and re.fullmatch(r"\d+[mg]", spec["mem_limit"]), name


def test_the_backup_and_the_drill_touch_no_live_volume_and_the_restore_is_the_only_cas_writer():
    for name in PROFILES:
        vols = named_volumes(SERVICES[name])
        assert not vols.keys() & (LIVE_VOLUMES - {"dsa_cas"}), name     # never the live database's volume, nor the lake's
    assert named_volumes(SERVICES["backup"]) == {"dsa_cas": "ro"}
    assert named_volumes(SERVICES["backup-dump"]) == {}
    assert named_volumes(SERVICES["drill-db"]) == {"dsa_drill_pg": "rw"}
    assert named_volumes(SERVICES["drill-verify"]) == {"dsa_drill_cas": "rw"}
    assert named_volumes(SERVICES["drill-restore"]) == named_volumes(SERVICES["restore-db"]) == {}
    writers = {n for n in PROFILES if named_volumes(SERVICES[n]).get("dsa_cas") == "rw"}
    assert writers == {"restore-cas"}
    assert {"dsa_drill_pg", "dsa_drill_cas"} <= set(COMPOSE["volumes"])
    assert COMPOSE["volumes"]["dsa_drill_pg"] is None and COMPOSE["volumes"]["dsa_drill_cas"] is None   # the project's own


def test_backups_land_under_the_home_and_only_the_backup_writes_them():
    for name in PROFILES:
        binds = [m for m in SERVICES[name].get("volumes", []) if m.startswith("$")]
        expected = [BACKUPS_RW] if name in ("backup", "backup-dump") else [] if name == "drill-db" else [BACKUPS_RO]
        assert binds == expected, name
        assert "./" not in yaml.safe_dump(SERVICES[name].get("volumes", [])), name     # never the repository


def test_the_drill_names_only_its_own_server_and_no_network_is_added():
    assert COMPOSE["networks"] == {"dsa_core": None, "dsa_edge": None}  # M7 §8.2's networks, frozen
    for name in PROFILES:
        assert SERVICES[name]["networks"] == ["dsa_core"] and "network_mode" not in SERVICES[name], name
    for name in ("drill-db", "drill-restore", "drill-verify"):
        assert "postgres" not in yaml.safe_dump(SERVICES[name]["environment"]).replace("POSTGRES_", ""), name
    for name in ("drill-restore", "drill-verify"):
        assert SERVICES[name]["environment"]["PGHOST"] == "drill-db", name
    for name in ("backup-dump", "restore-db", "restore-cas"):
        assert SERVICES[name]["environment"]["PGHOST"] == "postgres", name
    assert not {k for k in SERVICES["backup"]["environment"] if k.startswith("PG")}     # files only: no database


def test_images_are_the_live_ones_and_the_core_image_is_never_built_or_pulled_here():
    pg_image = SERVICES["postgres"]["image"]
    for name in ("backup-dump", "drill-db", "drill-restore", "restore-db"):
        assert SERVICES[name]["image"] == pg_image, name
    for name in ("backup", "drill-verify", "restore-cas"):
        assert SERVICES[name]["image"] == CORE_IMAGE and SERVICES[name]["pull_policy"] == "never", name


def test_secrets_are_existing_required_references_and_named_only():
    live_text = yaml.safe_dump({n: SERVICES[n] for n in LIVE})
    for name in PROFILES:
        for var, value in SERVICES[name].get("environment", {}).items():
            if SECRET_NAME.search(var):
                assert value == "${DSA_PG_ADMIN_PASSWORD:?}", (name, var)
    assert "DSA_PG_ADMIN_PASSWORD" in live_text
    for name in ("backup", "drill-db"):
        assert "PGPASSWORD" not in SERVICES[name].get("environment", {}), name


def test_the_dump_counts_and_dumps_in_one_snapshot_with_the_shared_sql():
    text = script("backup-dump")
    assert backup.COUNTS_SQL + ";" in text and backup.MIGRATIONS_SQL + ";" in text
    assert "BEGIN ISOLATION LEVEL REPEATABLE READ, READ ONLY;" in text and "pg_export_snapshot()" in text
    assert '--snapshot="$$DSA_SNAPSHOT"' in text and "--format=custom" in text
    assert text.index("pg_export_snapshot()") < text.index(backup.COUNTS_SQL) < text.index("pg_dump") < text.index("COMMIT;")
    assert "now() AT TIME ZONE 'UTC'" in text                           # the stamp is the database clock's
    for name in ("stamp.txt", "counts.tsv", "migrations.tsv", backup.ROLES, backup.DUMP, "dump.ok"):
        assert f"/srv/dsa/backups/pg/{backup.INCOMING}/{name}" in text, name
    env = SERVICES["backup-dump"]["environment"]
    assert (env["PGUSER"], env["PGDATABASE"], env["PGPASSWORD"]) == ("dsa_admin", "dsa", "${DSA_PG_ADMIN_PASSWORD:?}")
    assert SERVICES["backup"]["command"] == ["dsa", "db", "backup-verify", "--keep", "14"]


def test_the_drill_and_the_real_restore_run_the_same_guarded_restore():
    assert SERVICES["drill-restore"]["entrypoint"] == SERVICES["restore-db"]["entrypoint"]
    text = script("restore-db")
    assert "to_regclass('core.schema_migrations') IS NULL" in text      # only into an empty database
    assert "pg_restore --exit-on-error --single-transaction" in text
    assert text.index("roles.sql") < text.index("pg_restore")
    for name in ("drill-restore", "restore-db"):
        assert SERVICES[name]["command"] == ["latest"], name
    for name in ("drill-verify", "restore-cas"):
        assert SERVICES[name]["entrypoint"] == ["dsa", "db", "restore-verify"] and SERVICES[name]["command"] == ["latest"]
    drill = SERVICES["drill-db"]
    assert drill["environment"]["POSTGRES_USER"] == SERVICES["drill-verify"]["environment"]["PGUSER"] == "dsa_drill"
    assert SERVICES["drill-restore"]["environment"]["PGHOST"] == SERVICES["drill-verify"]["environment"]["PGHOST"] == "drill-db"
    assert SERVICES["drill-restore"]["depends_on"] == {"drill-db": {"condition": "service_healthy"}}


def test_the_scripts_leave_nothing_for_compose_to_interpolate():
    for name in ("backup-dump", "restore-db"):
        assert "$" not in script(name).replace("$$", ""), name
