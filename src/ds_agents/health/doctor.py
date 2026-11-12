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
- M4a §8 adds ``docker_desktop``, ``wsl`` and ``host_snapshot`` (the host gate for kernels); they also reach ``wsl`` and
  ``schtasks`` through ``_wsl_output`` and ``_schtasks_exists``, which tests replace.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import psycopg

from ds_agents.db.pool import INVALID_CONNINFO, DbConfigError, conninfo_from_env, describe
from ds_agents.health.probes import argus_base_url, probe_argus, probe_noetrix, probe_provider
from ds_agents.redact import _MIN_SECRET_LEN, NOT_SECRET, SECRET_NAME, scrub_text

__all__ = ["CHECK_NAMES", "CheckStatus", "DoctorCheck", "run_checks"]

CheckStatus = Literal["ok", "warn", "fail", "skip"]
CHECK_NAMES = ("python", "home", "engines", "docker", "postgres", "schema", "wsl_memory", "volumes", "docker_desktop", "wsl",
               "host_snapshot", "clock", "noetrix", "argus", "providers", "secrets")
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

def _docker(*args: str, timeout: float = 15) -> str:
    """``docker <args>``'s stdout; raises ``_DockerUnreachable``."""
    try:
        p = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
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
        info = json.loads(_docker("info", "--format", "json", timeout=60))     # 18-57 s on a loaded PC (B-54)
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


# --- the host gate for kernels (docs/contracts/M4a.md §8; M4a-D14) -------------------------------------------------------
# ``docker_desktop`` and ``wsl`` compare the host's versions with DSA_DOCKER_DESKTOP_MIN (4.98.0) and DSA_WSL_MIN (3.0.3): Docker
# Desktop 4.98.0's release notes fix the AF_VSOCK bug and require WSL 3.0.3 or later. ``wsl`` also fails when DSA_WSL_VERIFIED
# (the process environment, never .env by path) differs from the installed version, or when the numeric prefix of the VM's kernel
# differs from ``wsl --version``'s Kernel line (the VM has not restarted onto the installed kernel). An unparseable answer is
# ``unknown``, a failure. sandboxd refuses on the same conditions; the doctor only explains. ``host_snapshot``: the task exists,
# ``taken_at`` is within 2 min of the host clock and the writer's sha256 is the repository's ``host_snapshot.py``.

SNAPSHOT_TASK = "dsa-host-snapshot"
SNAPSHOT_MAX_AGE_S = 120
_NUMERIC_PREFIX = re.compile(r"\d+(?:\.\d+)*")
_DESKTOP = re.compile(r"Docker Desktop (\d+(?:\.\d+)+)(?: .*)?")


def _wsl_output() -> bytes:
    return subprocess.run(["wsl", "--version"], capture_output=True, timeout=15, check=True).stdout


def _schtasks_exists() -> bool:
    return subprocess.run(["schtasks", "/query", "/tn", SNAPSHOT_TASK], capture_output=True, timeout=15).returncode == 0


def _numbers(text: str) -> tuple[int, ...] | None:
    """The leading dotted number of ``text`` without trailing zeros (so 3.0.3 equals 3.0.3.0), or None."""
    found = _NUMERIC_PREFIX.match(text.strip())
    if found is None:
        return None
    parts = [int(p) for p in found.group().split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _older(version: tuple[int, ...], minimum: tuple[int, ...]) -> bool:
    width = max(len(version), len(minimum))
    return version + (0,) * (width - len(version)) < minimum + (0,) * (width - len(minimum))


def _docker_desktop() -> DoctorCheck:
    minimum = os.environ.get("DSA_DOCKER_DESKTOP_MIN") or "4.98.0"
    try:
        name = _docker("version", "--format", "{{.Server.Platform.Name}}").strip()
    except _DockerUnreachable as e:
        return DoctorCheck("docker_desktop", "fail", str(e))
    found = _DESKTOP.fullmatch(name)
    if found is None:
        return DoctorCheck("docker_desktop", "fail",
                           f"unknown: the engine's platform name is not Docker Desktop's ({scrub_text(name)[:60]!r})")
    version, wanted = _numbers(found.group(1)), _numbers(minimum)
    if wanted is None:
        return DoctorCheck("docker_desktop", "fail", "DSA_DOCKER_DESKTOP_MIN is not a version")
    if _older(version, wanted):
        return DoctorCheck("docker_desktop", "fail",
                           f"Docker Desktop {found.group(1)} is older than {minimum}: the {minimum} release notes fix the "
                           "AF_VSOCK bug and require WSL 3.0.3 or later; update Docker Desktop")
    return DoctorCheck("docker_desktop", "ok", f"Docker Desktop {found.group(1)} (minimum {minimum})")


def _wsl() -> DoctorCheck:
    from ds_agents.host_snapshot import parse_wsl_version

    minimum, verified = os.environ.get("DSA_WSL_MIN") or "3.0.3", os.environ.get("DSA_WSL_VERIFIED", "").strip()
    try:
        version, kernel = parse_wsl_version(_wsl_output())
    except (OSError, subprocess.SubprocessError) as e:
        return DoctorCheck("wsl", "fail", f"wsl --version failed ({type(e).__name__})")
    except ValueError:
        return DoctorCheck("wsl", "fail", "unknown: wsl --version did not give a WSL version and a Kernel version line")
    installed, wanted = _numbers(version), _numbers(minimum)
    if installed is None or wanted is None:
        return DoctorCheck("wsl", "fail", f"unknown: {version!r} or the minimum {minimum!r} is not a version")
    problems = []
    if _older(installed, wanted):
        problems.append(f"WSL {version} is older than {minimum} (Docker Desktop 4.98.0 requires WSL 3.0.3 or later)")
    if not verified:
        problems.append("DSA_WSL_VERIFIED is not set (set it to the WSL version the owner checked)")
    elif _numbers(verified) != installed:
        problems.append(f"DSA_WSL_VERIFIED={verified} differs from the installed WSL {version}")
    try:
        vm_kernel = _docker("info", "--format", "{{.KernelVersion}}", timeout=60).strip()   # B-54: a loaded PC takes 18-57 s
    except _DockerUnreachable as e:
        problems.append(f"the VM's kernel is unchecked: {e}")
    else:
        vm, installed_kernel = _NUMERIC_PREFIX.match(vm_kernel), _NUMERIC_PREFIX.match(kernel)
        if vm is None or installed_kernel is None:
            problems.append(f"unknown: the VM's kernel {scrub_text(vm_kernel)[:40]!r} or WSL's {kernel!r} has no numeric prefix")
        elif vm.group() != installed_kernel.group():
            problems.append(f"the VM runs kernel {vm.group()} but WSL {version} ships {installed_kernel.group()}: "
                            "run wsl --shutdown and start Docker Desktop again")
    if problems:
        return DoctorCheck("wsl", "fail", "; ".join(problems))
    return DoctorCheck("wsl", "ok", f"WSL {version}, kernel {kernel}, verified {verified}")


def _host_snapshot() -> DoctorCheck:
    import hashlib

    from ds_agents import host_snapshot
    from ds_agents.config import paths
    from ds_agents.sandboxd.contract import HostSnapshot

    if not _is_windows():
        return DoctorCheck("host_snapshot", "skip", "the snapshot task runs on the Windows host")
    try:
        registered = _schtasks_exists()
    except (OSError, subprocess.SubprocessError) as e:
        return DoctorCheck("host_snapshot", "fail", f"schtasks failed ({type(e).__name__})")
    if not registered:
        return DoctorCheck("host_snapshot", "fail", f"the task {SNAPSHOT_TASK} is not registered "
                           "(dsa host snapshot --install prints the schtasks line)")
    path = paths().host / "host_snapshot.json"
    try:
        snap = HostSnapshot.model_validate_json(path.read_bytes())
        age = (datetime.now(UTC) - datetime.fromisoformat(snap.taken_at)).total_seconds()
    except OSError as e:
        return DoctorCheck("host_snapshot", "fail", f"{path.name} cannot be read ({type(e).__name__})")
    except ValueError:                                      # pydantic's ValidationError, a bad taken_at
        return DoctorCheck("host_snapshot", "fail", f"{path.name} does not validate as host_snapshot.v1")
    except TypeError:
        return DoctorCheck("host_snapshot", "fail", f"{path.name}: taken_at has no time zone")
    if abs(age) > SNAPSHOT_MAX_AGE_S:
        return DoctorCheck("host_snapshot", "fail", f"taken_at is {age:.0f} s from the host clock (the task writes every minute)")
    if snap.writer_sha256 != hashlib.sha256(Path(host_snapshot.__file__).read_bytes()).hexdigest():
        return DoctorCheck("host_snapshot", "fail", "the writer that wrote it differs from the repository's host_snapshot.py: "
                           "run dsa host snapshot --install, then wait a minute")
    return DoctorCheck("host_snapshot", "ok", f"taken {age:.0f} s ago by the current writer")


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
    "wsl_memory": _wsl_memory, "volumes": _volumes, "docker_desktop": _docker_desktop, "wsl": _wsl,
    "host_snapshot": _host_snapshot, "clock": _clock, "noetrix": _noetrix, "argus": _argus,
    "providers": _providers, "secrets": _secrets}


def run_checks(only: Sequence[str] | None = None) -> list[DoctorCheck]:
    unknown = set(only or ()) - set(CHECK_NAMES)
    if unknown:
        raise ValueError(f"unknown check(s): {', '.join(sorted(unknown))}")
    return [_CHECKS[n]() for n in CHECK_NAMES if not only or n in only]
