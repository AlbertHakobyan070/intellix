"""``dsa doctor``: checks of the local setup (docs/contracts/M2a.md §10.6; M2a-D19). Moved from ``cli.py`` (M0).

Contract:
- ``run_checks(only)`` runs the checks of ``CHECK_NAMES`` in that order (``only`` filters, never reorders; an unknown name
  raises ``ValueError``) and returns one ``DoctorCheck(name, status, detail)`` each; ``status`` is ok, warn, fail or skip.
  ``python``, ``home``, ``engines`` and ``docker`` keep M0's rules; the others follow §10.6's table.
- No detail holds a secret value, a token, a password or a conninfo: a database appears as ``describe()``, a key by its
  variable name, an error by its type and SQLSTATE.
- The database is ``DSA_DB_ADMIN_URL``, else the libpq environment (``PGHOST``); with neither, ``postgres`` only probes M0's
  default port and the checks that need a login are skipped. The Docker CLI, the database and ``.wslconfig`` are reached
  through the module's ``_docker``, ``_login``, ``_recorded``, ``_db_clock`` and ``_wslconfig_path``, which tests replace.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import psycopg

from ds_agents.db.pool import INVALID_CONNINFO, DbConfigError, conninfo_from_env, describe
from ds_agents.health.probes import argus_base_url, probe_argus, probe_noetrix, probe_provider
from ds_agents.redact import _MIN_SECRET_LEN, NOT_SECRET, SECRET_NAME, scrub_text

__all__ = ["CHECK_NAMES", "CheckStatus", "DoctorCheck", "run_checks"]

CheckStatus = Literal["ok", "warn", "fail", "skip"]
CHECK_NAMES = ("python", "home", "engines", "docker", "postgres", "schema", "wsl_memory", "volumes", "clock", "noetrix",
               "argus", "providers", "secrets")
_DEFAULT_DB = "postgresql://127.0.0.1:55432"
PG_VOLUME = "dsagents_dsa_pg"            # compose.yaml: project dsagents, volume dsa_pg
_NO_CONNINFO = "no conninfo configured (set DSA_DB_ADMIN_URL or PGHOST)"
_INVALID = "the conninfo is invalid (see postgres)"


@dataclass(frozen=True)
class DoctorCheck:
    name: str
    status: CheckStatus
    detail: str  # human line; never a secret value (key *names* only)


class _DockerUnreachable(Exception):
    """The Docker CLI is missing or its daemon does not answer; the message is the check's detail."""


# --- what tests replace ------------------------------------------------------------------------------------------------

def _docker(*args: str) -> str:
    """``docker <args>``'s stdout; raises ``_DockerUnreachable``."""
    try:
        p = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        raise _DockerUnreachable(f"docker CLI unavailable ({type(e).__name__})") from None
    if p.returncode != 0:
        raise _DockerUnreachable("docker daemon not reachable")
    return p.stdout


def _connect(conninfo: str) -> psycopg.Connection:
    return psycopg.connect(conninfo, connect_timeout=5, application_name="dsa-doctor")


def _login(conninfo: str) -> tuple[str, str]:
    """(current_user, server version)."""
    with _connect(conninfo) as c:
        user, version = c.execute("SELECT current_user, current_setting('server_version')").fetchone()
    return user, version


def _recorded(conninfo: str) -> dict[int, tuple[str, str]]:
    """version -> (name, sha256) of ``core.schema_migrations``."""
    with _connect(conninfo) as c:
        return {v: (n, s) for v, n, s in c.execute("SELECT version, name, sha256 FROM core.schema_migrations")}


def _db_clock(conninfo: str) -> datetime:
    with _connect(conninfo) as c:
        return c.execute("SELECT clock_timestamp()").fetchone()[0]


def _wslconfig_path() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home()) / ".wslconfig"


def _is_windows() -> bool:
    return sys.platform == "win32"


# --- M0's checks -------------------------------------------------------------------------------------------------------

def _python() -> DoctorCheck:
    v = sys.version_info
    return DoctorCheck("python", "ok" if v[:2] == (3, 12) else "fail", f"Python {v[0]}.{v[1]}.{v[2]}")


def _home() -> DoctorCheck:
    from ds_agents.config import paths

    home = paths().home
    return DoctorCheck("home", "ok" if home.exists() else "warn", f"{home}" + ("" if home.exists() else " (missing)"))


def _engines_config():
    from ds_agents.engines.registry import load_config_sync

    return load_config_sync()


def _engines() -> DoctorCheck:
    from ds_agents.engines.registry import EngineConfigError, static_problems

    try:
        problems = static_problems(_engines_config())
    except EngineConfigError as e:
        return DoctorCheck("engines", "fail", str(e))
    if problems:
        return DoctorCheck("engines", "warn", "; ".join(problems))
    return DoctorCheck("engines", "ok", "engines config valid")


def _docker_check() -> DoctorCheck:
    try:
        out = _docker("version", "--format", "json")
    except _DockerUnreachable as e:
        return DoctorCheck("docker", "fail", str(e))
    try:
        ver = json.loads(out)["Server"]["Version"]
        major = int(ver.split(".")[0])
    except (ValueError, KeyError, TypeError, AttributeError):
        return DoctorCheck("docker", "fail", "docker daemon not reachable")
    if major < 26:
        return DoctorCheck("docker", "warn", f"server {ver} < 26: volume-subpath unavailable")
    return DoctorCheck("docker", "ok", f"server {ver}")


# --- the database ------------------------------------------------------------------------------------------------------

def _db_host_port(url: str) -> tuple[str | None, int]:
    """(host, port) of a postgres URL, or (None, 0) if malformed. The password may hold unescaped '/', '?', '#', '@':
    the userinfo ends at the *last* '@' of the authority-ish text, so it can never be mistaken for host or port."""
    _, sep, rest = url.partition("://")
    if not sep:
        return None, 0
    head = rest.rsplit("@", 1)[-1] if "@" in rest else rest
    try:
        u = urlsplit("//" + head)
        return u.hostname or "127.0.0.1", u.port or 5432
    except ValueError:
        return None, 0


def _conninfo() -> str | None:
    """``DSA_DB_ADMIN_URL``, "" for the libpq environment, or None when neither is configured."""
    try:
        return conninfo_from_env("DSA_DB_ADMIN_URL")
    except DbConfigError:
        return None


def _sqlstate(e: psycopg.Error) -> str:
    return f"{type(e).__name__}, SQLSTATE {e.sqlstate or 'none'}"


def _postgres() -> DoctorCheck:
    url, pghost = os.environ.get("DSA_DB_ADMIN_URL"), os.environ.get("PGHOST")
    if url:
        host, port = _db_host_port(url)
        if host is None:  # never echo the URL or any part of it: it holds the password
            return DoctorCheck("postgres", "fail", "DSA_DB_ADMIN_URL is malformed (percent-encode '/?#@' in the password)")
    elif pghost:
        try:
            host, port = pghost, int(os.environ.get("PGPORT") or 5432)
        except ValueError:
            return DoctorCheck("postgres", "fail", "PGPORT is not a port number")
    else:
        host, port = _db_host_port(_DEFAULT_DB)
    try:
        socket.create_connection((host, port), timeout=3).close()
    except OSError as e:
        return DoctorCheck("postgres", "fail", f"{host}:{port} unreachable ({type(e).__name__})")
    conninfo = _conninfo()
    if conninfo is None:
        return DoctorCheck("postgres", "warn", f"{host}:{port} accepts connections; {_NO_CONNINFO}")
    who = describe(conninfo)
    if who == INVALID_CONNINFO:
        return DoctorCheck("postgres", "fail", f"{INVALID_CONNINFO}: percent-encode '/' and '@' in the password")
    try:
        user, version = _login(conninfo)
    except psycopg.Error as e:
        return DoctorCheck("postgres", "fail", f"{who}: login failed ({_sqlstate(e)})")
    return DoctorCheck("postgres", "ok", f"{who}: logged in as {user}, PostgreSQL {version}")


def _with_login(name: str, check: Callable[[str, str], DoctorCheck]) -> DoctorCheck:
    """Skip without a conninfo, fail on an invalid one, else ``check(conninfo, describe(conninfo))``."""
    conninfo = _conninfo()
    if conninfo is None:
        return DoctorCheck(name, "skip", _NO_CONNINFO)
    who = describe(conninfo)
    if who == INVALID_CONNINFO:
        return DoctorCheck(name, "fail", _INVALID)
    return check(conninfo, who)


def _schema() -> DoctorCheck:
    from ds_agents.db.migrate import discover

    def check(conninfo: str, who: str) -> DoctorCheck:
        try:
            recorded = _recorded(conninfo)
        except psycopg.errors.UndefinedTable:
            return DoctorCheck("schema", "fail", f"{who}: core.schema_migrations is missing (run dsa db migrate)")
        except psycopg.Error as e:
            return DoctorCheck("schema", "fail", f"{who}: cannot read core.schema_migrations ({_sqlstate(e)})")
        files = {m.version: m for m in discover()}
        problems = []
        if missing := sorted(set(files) - set(recorded)):
            problems.append("not applied: " + ", ".join(f"{v:04d}_{files[v].name}" for v in missing))
        if gone := sorted(set(recorded) - set(files)):
            problems.append("recorded without a file: " + ", ".join(f"{v:04d}_{recorded[v][0]}" for v in gone))
        if changed := sorted(v for v in set(files) & set(recorded) if (files[v].name, files[v].sha256) != recorded[v]):
            problems.append("checksum or name differs: " + ", ".join(f"{v:04d}_{files[v].name}" for v in changed))
        if problems:
            return DoctorCheck("schema", "fail", f"{who}: " + "; ".join(problems))
        return DoctorCheck("schema", "ok", f"{who}: all {len(files)} migrations applied, the latest {max(files):04d}")

    return _with_login("schema", check)


def _clock() -> DoctorCheck:
    def check(conninfo: str, who: str) -> DoctorCheck:
        before = time.time()
        try:
            db = _db_clock(conninfo)
        except psycopg.Error as e:
            return DoctorCheck("clock", "fail", f"{who}: cannot read the database clock ({_sqlstate(e)})")
        apart = abs(db.timestamp() - (before + time.time()) / 2)
        status = "ok" if apart <= 2 else "warn" if apart <= 60 else "fail"
        return DoctorCheck("clock", status, f"the database clock is {apart:.1f} s from the host clock")

    return _with_login("clock", check)


# --- Docker on the PC --------------------------------------------------------------------------------------------------

def _wslconfig_memory(path: Path) -> str | None:
    """The ``memory=`` value under ``[wsl2]`` of a ``.wslconfig``, or None."""
    if not path.is_file():
        return None
    section = None
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower()
        elif section == "wsl2" and "=" in line:
            key, value = (part.strip() for part in line.split("=", 1))
            if key.lower() == "memory" and value:
                return value
    return None


def _wsl_memory() -> DoctorCheck:
    try:
        info = json.loads(_docker("info", "--format", "json"))
        mem = int(info["MemTotal"])
    except _DockerUnreachable as e:
        return DoctorCheck("wsl_memory", "fail", str(e))
    except (ValueError, KeyError, TypeError):
        return DoctorCheck("wsl_memory", "fail", "docker daemon not reachable")
    if mem <= 0 or info.get("ServerErrors"):
        return DoctorCheck("wsl_memory", "fail", "docker daemon not reachable")
    gib = f"{mem / 2**30:.1f} GiB"
    if _is_windows():
        configured = _wslconfig_memory(_wslconfig_path())
        if configured is None:
            return DoctorCheck("wsl_memory", "warn",
                               f"{gib}; %USERPROFILE%\\.wslconfig sets no memory= under [wsl2] (ADR-0006 is open)")
        return DoctorCheck("wsl_memory", "ok", f"{gib} (.wslconfig memory={configured})")
    return DoctorCheck("wsl_memory", "ok", gib)


def _volumes() -> DoctorCheck:
    try:
        out = _docker("volume", "ls", "--format", "{{.Name}}")
    except _DockerUnreachable as e:
        return DoctorCheck("volumes", "skip", str(e))
    project = sorted(n.strip() for n in out.splitlines() if n.strip().startswith("dsagents_"))
    if PG_VOLUME in project:
        return DoctorCheck("volumes", "ok", ", ".join(project))
    return DoctorCheck("volumes", "fail", f"{PG_VOLUME} is missing (the project's volumes: {', '.join(project) or 'none'})")


# --- the services DS Agents depends on ---------------------------------------------------------------------------------

def _profile_providers():
    """(config, the active profile's bindings) or None when the engines config does not load (``engines`` reports it)."""
    from ds_agents.engines.registry import EngineConfigError, bindings

    try:
        cfg = _engines_config()
        return cfg, [b for _tier, b in bindings(cfg, cfg.active_profile).values()]
    except EngineConfigError:
        return None


_NOT_LOADABLE = "the engines config does not load (see engines)"


def _noetrix() -> DoctorCheck:
    loaded = _profile_providers()
    if loaded is None:
        return DoctorCheck("noetrix", "skip", _NOT_LOADABLE)
    cfg, bound = loaded
    names = sorted({b.grounding.provider for b in bound if b.grounding is not None
                    and b.grounding.provider in cfg.providers and cfg.providers[b.grounding.provider].kind == "noetrix"})
    if not names:
        return DoctorCheck("noetrix", "skip", f"no Noetrix provider in profile {cfg.active_profile}")
    results = {n: probe_noetrix(cfg.providers[n]) for n in names}
    if bad := [n for n in names if not results[n].ok]:
        return DoctorCheck("noetrix", "warn", "; ".join(f"{n}: {results[n].detail}" for n in bad)
                           + " (grounding degrades with a banner)")
    return DoctorCheck("noetrix", "ok", "; ".join(f"{n}: {results[n].ms} ms" for n in names))


def _argus() -> DoctorCheck:
    base = argus_base_url()
    r = probe_argus(base)
    if r.ok:
        return DoctorCheck("argus", "ok", f"{scrub_text(base)}: {r.ms} ms")
    return DoctorCheck("argus", "warn", f"{scrub_text(base)}: {r.detail} (ARGUS degrades, D15)")


def _providers() -> DoctorCheck:
    from ds_agents.engines.registry import _keyless, _lists_models

    loaded = _profile_providers()
    if loaded is None:
        return DoctorCheck("providers", "skip", _NOT_LOADABLE)
    cfg, bound = loaded
    used = sorted({spec.provider for b in bound for spec in (b.primary, *b.fallbacks)})
    probed = [n for n in used if _lists_models(cfg.providers[n]) and not _keyless(cfg.providers[n])]
    if not probed:
        return DoctorCheck("providers", "skip", f"none to probe in profile {cfg.active_profile}")
    results = {n: probe_provider(cfg.providers[n]) for n in probed}
    bad = [n for n in probed if not results[n].ok]
    detail = "; ".join(f"{n}: {results[n].detail}" if n in bad else f"{n}: {results[n].ms} ms" for n in probed)
    return DoctorCheck("providers", "fail" if len(bad) == len(probed) else "warn" if bad else "ok", detail)


def _secrets() -> DoctorCheck:
    short = sorted(n for n, v in os.environ.items()
                   if SECRET_NAME.search(n) and n.upper() not in NOT_SECRET and 0 < len(v) < _MIN_SECRET_LEN)
    if short:
        return DoctorCheck("secrets", "fail", f"shorter than {_MIN_SECRET_LEN} characters, so the scrubber cannot redact them: "
                           + ", ".join(short))
    return DoctorCheck("secrets", "ok", f"no secret shorter than {_MIN_SECRET_LEN} characters")


_CHECKS: dict[str, Callable[[], DoctorCheck]] = {
    "python": _python, "home": _home, "engines": _engines, "docker": _docker_check, "postgres": _postgres, "schema": _schema,
    "wsl_memory": _wsl_memory, "volumes": _volumes, "clock": _clock, "noetrix": _noetrix, "argus": _argus,
    "providers": _providers, "secrets": _secrets}


def run_checks(only: Sequence[str] | None = None) -> list[DoctorCheck]:
    unknown = set(only or ()) - set(CHECK_NAMES)
    if unknown:
        raise ValueError(f"unknown check(s): {', '.join(sorted(unknown))}")
    return [_CHECKS[n]() for n in CHECK_NAMES if not only or n in only]
