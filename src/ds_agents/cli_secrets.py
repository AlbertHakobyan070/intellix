"""``dsa secrets split``, ``dsa secrets logins`` and ``dsa secrets tag-key`` (docs/contracts/M2b.md §10.2; M2b-D19;
docs/contracts/M7.md §8.4, §16 item 31).

- ``split [--env PATH] [--out PATH]`` reads ``.env`` (default ``DS_AGENTS_HOME/app/.env``) and writes ``.env.orchestrator``
  (default next to it) atomically, mode 0600 where the OS supports it, with exactly: ``PGHOST=postgres``, ``PGPORT=5432``,
  ``PGDATABASE=dsa``, ``PGUSER=dsa_orchestrator``, ``PGPASSWORD`` from ``DSA_DB_ORCHESTRATOR_PASSWORD``; each ``api_key_env``
  the engines file names, when set in ``.env``; ``RAG_API_TOKEN``, ``ARGUS_LINK_TOKEN``, ``DSA_SANDBOXD_TOKEN`` (docs/
  contracts/M4a.md §9: sandboxd's own copy comes from compose, never from this file) and ``DSA_TAG_KEY`` (M7 §8.4, the
  orchestrator's chat-button key) when set; a missing ``DSA_SANDBOXD_TOKEN`` or ``DSA_TAG_KEY`` is a warning naming it. It
  prints the names it wrote, never a value. The Telegram token never goes there. A missing ``DSA_DB_ORCHESTRATOR_PASSWORD``
  exits 2 with its name; so does a value holding a line break, which an env file cannot carry.
- ``tag-key [--env PATH] [--rotate]`` writes ``DSA_TAG_KEY=<secrets.token_hex(32)>`` into ``.env`` (same default) in place,
  atomically, keeping its mode and every other line byte for byte: on the line that names it when there is one (an empty
  value is filled there), else appended. When the file already holds a well-formed key it changes nothing and says so,
  unless ``--rotate``; a malformed one exits 2 naming it (``--rotate`` replaces it); a missing or unwritable file exits 2,
  leaving no temp file. It prints the
  name, never a value. A rotation then needs ``split`` and the holders recreated (M7 §8.4).
- ``logins`` connects with ``DSA_DB_ADMIN_URL`` and runs ``ALTER ROLE <role> WITH LOGIN PASSWORD <verifier>`` for
  ``dsa_gateway`` and ``dsa_orchestrator``. The SCRAM verifier is computed client-side (``PGconn.encrypt_password``), so no
  statement and no server log line ever holds a password (L-14). Idempotent. It prints ``<role>: login set``, or on failure the
  SQLSTATE and ``describe()``. ``dsa_api`` waits for M7.
"""
from __future__ import annotations

import argparse
import os
import re
import secrets
import stat
import sys
import tempfile
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg import sql

from ds_agents import tag_key
from ds_agents.db.pool import DbConfigError, conninfo_from_env, describe

ROLES = {"dsa_gateway": "DSA_DB_GATEWAY_PASSWORD", "dsa_orchestrator": "DSA_DB_ORCHESTRATOR_PASSWORD"}
FIXED = {"PGHOST": "postgres", "PGPORT": "5432", "PGDATABASE": "dsa", "PGUSER": "dsa_orchestrator"}
# DSA_SANDBOXD_TOKEN also reaches sandboxd, from compose (M4a §9); DSA_TAG_KEY reaches the gateway from compose (M7 §8.4)
TOKENS = ("RAG_API_TOKEN", "ARGUS_LINK_TOKEN", "DSA_SANDBOXD_TOKEN", tag_key.NAME)
WARN_MISSING = ("DSA_SANDBOXD_TOKEN", tag_key.NAME)
NEVER = ("DSA_TELEGRAM_BOT_TOKEN",)
_TAG_LINE = re.compile(rb"[ \t]*(?:export[ \t]+)?" + tag_key.NAME.encode() + rb"[ \t]*=")   # a line python-dotenv reads it from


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
    for name in WARN_MISSING:
        if name not in source:
            print(f"dsa secrets split: warning: {name} is not set in {env_path}", file=sys.stderr)
    for name, value in lines.items():
        if "\n" in value or "\r" in value:
            print(f"dsa secrets split: {name} holds a line break, which an env file cannot carry", file=sys.stderr)
            return 2
    # Windows keeps only the read-only bit of 0o600; the file stays private there
    _write_atomically(out, "".join(f"{k}={v}\n" for k, v in lines.items()).encode("utf-8"), 0o600)
    print(f"wrote {out}: {', '.join(lines)}")
    return 0


def _write_atomically(path: Path, data: bytes, mode: int) -> None:
    """Write ``data`` to a temporary file next to ``path`` (mkstemp's 0600), replace ``path``, then give it ``mode``; no temp
    file is left. The mode comes after the replace, so a read-only one never makes the temp file undeletable on Windows."""
    fd, tmp = tempfile.mkstemp(prefix=f"{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    os.chmod(path, mode)


def _tag_key(args: argparse.Namespace) -> int:
    """M7 §8.4: write DSA_TAG_KEY once (or again with --rotate); prints the name and the path, never a value."""
    from ds_agents.config import paths

    name = tag_key.NAME
    env_path = Path(args.env) if args.env else paths().home / "app" / ".env"
    if not env_path.is_file():
        print(f"dsa secrets tag-key: {env_path} does not exist", file=sys.stderr)
        return 2
    current = dotenv_values(env_path).get(name)
    if current and not args.rotate:
        try:
            tag_key.read_tag_key({name: current})
        except tag_key.TagKeyError as err:                  # its message names the variable, never the value
            print(f"dsa secrets tag-key: {err}, in {env_path}; --rotate replaces it", file=sys.stderr)
            return 2
        print(f"{env_path} already holds {name}; unchanged (--rotate replaces it)")
        return 0
    lines = env_path.read_bytes().splitlines(keepends=True)
    new = f"{name}={secrets.token_hex(32)}".encode("ascii")
    at = [i for i, line in enumerate(lines) if _TAG_LINE.match(line)]
    if at:                                                  # the last such line is the one python-dotenv and compose read
        old = lines[at[-1]]
        lines[at[-1]] = new + old[len(old.rstrip(b"\r\n")):]
    else:
        if lines and not lines[-1].endswith((b"\n", b"\r")):
            lines[-1] += b"\n"
        lines.append(new + b"\n")
    try:
        _write_atomically(env_path, b"".join(lines), stat.S_IMODE(env_path.stat().st_mode))
    except PermissionError:                                 # e.g. a read-only .env on Windows; the file is unchanged
        print(f"dsa secrets tag-key: {env_path} is not writable; unchanged", file=sys.stderr)
        return 2
    print(f"wrote {name} to {env_path}; next: dsa secrets split, then recreate the services that hold it (M7 §8.4)")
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
    p = subparsers.add_parser("secrets", help="split the service env file; set the service logins; write the tag key")
    sub = p.add_subparsers(dest="secrets_command", required=True)
    split = sub.add_parser("split", help="write .env.orchestrator from .env (names printed, never values)")
    split.add_argument("--env", default=None)
    split.add_argument("--out", default=None)
    split.set_defaults(func=_split)
    logins = sub.add_parser("logins", help="ALTER ROLE ... LOGIN PASSWORD <client-side SCRAM verifier> for each service role")
    logins.set_defaults(func=_logins)
    tag = sub.add_parser("tag-key", help="write DSA_TAG_KEY (64 random hex) into .env once (the name printed, never a value)")
    tag.add_argument("--env", default=None)
    tag.add_argument("--rotate", action="store_true", help="replace the key the file already holds (M7 §8.4's rotation)")
    tag.set_defaults(func=_tag_key)
