"""``dsa secrets split`` and ``dsa secrets logins`` (docs/contracts/M2b.md §10.2; M2b-D19).

- ``split [--env PATH] [--out PATH]`` reads ``.env`` (default ``DS_AGENTS_HOME/app/.env``) and writes ``.env.orchestrator``
  (default next to it) atomically, mode 0600 where the OS supports it, with exactly: ``PGHOST=postgres``, ``PGPORT=5432``,
  ``PGDATABASE=dsa``, ``PGUSER=dsa_orchestrator``, ``PGPASSWORD`` from ``DSA_DB_ORCHESTRATOR_PASSWORD``; each ``api_key_env``
  the engines file names, when set in ``.env``; ``RAG_API_TOKEN``, ``ARGUS_LINK_TOKEN`` and ``DSA_SANDBOXD_TOKEN`` (docs/
  contracts/M4a.md §9: sandboxd's own copy comes from compose, never from this file) when set. It prints the names it
  wrote, never a value. The Telegram token never goes there. A missing ``DSA_DB_ORCHESTRATOR_PASSWORD`` exits 2 with its name;
  so does a value holding a line break, which an env file cannot carry.
- ``logins`` connects with ``DSA_DB_ADMIN_URL`` and runs ``ALTER ROLE <role> WITH LOGIN PASSWORD <verifier>`` for
  ``dsa_gateway`` and ``dsa_orchestrator``. The SCRAM verifier is computed client-side (``PGconn.encrypt_password``), so no
  statement and no server log line ever holds a password (L-14). Idempotent. It prints ``<role>: login set``, or on failure the
  SQLSTATE and ``describe()``. ``dsa_api`` waits for M7.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg import sql

from ds_agents.db.pool import DbConfigError, conninfo_from_env, describe

ROLES = {"dsa_gateway": "DSA_DB_GATEWAY_PASSWORD", "dsa_orchestrator": "DSA_DB_ORCHESTRATOR_PASSWORD"}
FIXED = {"PGHOST": "postgres", "PGPORT": "5432", "PGDATABASE": "dsa", "PGUSER": "dsa_orchestrator"}
TOKENS = ("RAG_API_TOKEN", "ARGUS_LINK_TOKEN", "DSA_SANDBOXD_TOKEN")      # the last also reaches sandboxd, from compose (M4a §9)
NEVER = ("DSA_TELEGRAM_BOT_TOKEN",)


def _engine_key_names() -> list[str]:
    from ds_agents.engines import registry

    cfg = registry.load_config_sync()
    return sorted({p.api_key_env for p in cfg.providers.values() if p.api_key_env})


def _split(args: argparse.Namespace) -> int:
    from ds_agents.config import paths

    env_path = Path(args.env) if args.env else paths().home / "app" / ".env"
    out = Path(args.out) if args.out else env_path.with_name(".env.orchestrator")
    source = {k: v for k, v in dotenv_values(env_path).items() if v}
    if "DSA_DB_ORCHESTRATOR_PASSWORD" not in source:
        print(f"dsa secrets split: DSA_DB_ORCHESTRATOR_PASSWORD is not set in {env_path}", file=sys.stderr)
        return 2
    lines = {**FIXED, "PGPASSWORD": source["DSA_DB_ORCHESTRATOR_PASSWORD"]}
    for name in [*_engine_key_names(), *TOKENS]:
        if name in source and name not in NEVER:
            lines[name] = source[name]
    if "DSA_SANDBOXD_TOKEN" not in source:
        print(f"dsa secrets split: warning: DSA_SANDBOXD_TOKEN is not set in {env_path}", file=sys.stderr)
    for name, value in lines.items():
        if "\n" in value or "\r" in value:
            print(f"dsa secrets split: {name} holds a line break, which an env file cannot carry", file=sys.stderr)
            return 2
    fd, tmp = tempfile.mkstemp(prefix=".env.orchestrator.", dir=out.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(f"{k}={v}\n" for k, v in lines.items()))
        os.chmod(tmp, 0o600)                            # Windows keeps only the read-only bit; the file stays private there
        os.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    print(f"wrote {out}: {', '.join(lines)}")
    return 0


def _logins(args: argparse.Namespace) -> int:
    try:
        conninfo = conninfo_from_env("DSA_DB_ADMIN_URL")
    except DbConfigError as err:
        print(f"dsa secrets logins: {err}", file=sys.stderr)
        return 2
    missing = [var for var in ROLES.values() if not os.environ.get(var)]
    if missing:
        print(f"dsa secrets logins: {', '.join(missing)} not set", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(conninfo, autocommit=True, connect_timeout=10, application_name="dsa-secrets") as conn:
            for role, var in ROLES.items():
                verifier = conn.pgconn.encrypt_password(os.environ[var].encode(), role.encode(), b"scram-sha-256").decode()
                conn.execute(sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(verifier)))
                print(f"{role}: login set")
    except psycopg.Error as err:
        print(f"dsa secrets logins: {err.sqlstate or type(err).__name__} on {describe(conninfo)}", file=sys.stderr)
        return 1
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("secrets", help="split the service env file; set the service logins")
    sub = p.add_subparsers(dest="secrets_command", required=True)
    split = sub.add_parser("split", help="write .env.orchestrator from .env (names printed, never values)")
    split.add_argument("--env", default=None)
    split.add_argument("--out", default=None)
    split.set_defaults(func=_split)
    logins = sub.add_parser("logins", help="ALTER ROLE ... LOGIN PASSWORD <client-side SCRAM verifier> for each service role")
    logins.set_defaults(func=_logins)
