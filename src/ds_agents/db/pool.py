"""Database connections (docs/contracts/M1.md §5.1, M1-D18): where the conninfo comes from, how to name it in a message, and the
async connection and pool every service opens.

No module logs or prints a conninfo; an error raised at an edge carries ``describe()`` at most. ``conninfo_from_env`` never builds
a URL from a password: when only the libpq environment is set it returns "" and libpq reads PGHOST, PGPORT, PGUSER, PGPASSWORD and
PGDATABASE itself. Async psycopg cannot run on the Windows Proactor event loop: an entry point that uses ``connect`` or
``make_pool`` runs ``asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None)`` (§3.2).
"""
from __future__ import annotations

import os
from collections.abc import Mapping

import psycopg
import psycopg_pool
from psycopg.conninfo import conninfo_to_dict, make_conninfo

# added to every connection `connect` and `make_pool` open; the keepalives notice a dead peer (a restarted container) in ~60 s
_CONNECTION_DEFAULTS = {
    "connect_timeout": 10, "keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3}

INVALID_CONNINFO = "<invalid conninfo>"       # what describe() says of a conninfo it will not echo


class DbConfigError(RuntimeError):
    """No database is configured: neither the URL variable nor the libpq environment."""


def conninfo_from_env(var: str = "DSA_DB_ADMIN_URL", env: Mapping[str, str] | None = None) -> str:
    """The variable's value if set and non-empty; else "" when PGHOST is set (libpq reads the rest of PG* itself); else
    ``DbConfigError`` naming both options. ``env`` defaults to ``os.environ``. Services (M2) call it with "DSA_DB_URL"."""
    env = os.environ if env is None else env
    if env.get(var):
        return env[var]
    if env.get("PGHOST"):
        return ""
    raise DbConfigError(f"no database configured: set {var} to a PostgreSQL URL, "
                        "or set PGHOST (with PGPORT, PGUSER, PGPASSWORD and PGDATABASE) for libpq")


def _splits_a_password(conninfo: str) -> bool:
    """A ``postgres(ql)://`` URL whose userinfo, the text before the last '@' (the doctor's rule), holds a '/' or an '@'. libpq
    ends the userinfo at the first of them and reads the rest of the password as host, port and database name."""
    scheme, separator, rest = conninfo.partition("://")
    userinfo = rest.rpartition("@")[0]
    return bool(separator) and scheme in ("postgres", "postgresql") and ("/" in userinfo or "@" in userinfo)


def describe(conninfo: str) -> str:
    """``user@host:port/dbname`` for messages and logs, never the password; what the conninfo leaves out comes from PG* as it does
    for libpq ("?" when nowhere). A conninfo libpq cannot parse is not echoed (its error message would repeat the string), nor is
    a URL whose password holds an unescaped '/' or '@' (libpq would read the rest of it as host, port and database name): both
    give ``INVALID_CONNINFO``, and a caller that gets it must not connect (the password has to be percent-encoded)."""
    if _splits_a_password(conninfo):
        return INVALID_CONNINFO
    try:
        given = conninfo_to_dict(conninfo)
    except psycopg.ProgrammingError:
        return INVALID_CONNINFO

    def part(key: str, variable: str) -> str:
        return str(given.get(key) or os.environ.get(variable) or "?")

    return f"{part('user', 'PGUSER')}@{part('host', 'PGHOST')}:{part('port', 'PGPORT')}/{part('dbname', 'PGDATABASE')}"


def _with_defaults(conninfo: str, application_name: str) -> str:
    return make_conninfo(conninfo, application_name=application_name, **_CONNECTION_DEFAULTS)


async def connect(conninfo: str, *, autocommit: bool = False, application_name: str = "dsa") -> psycopg.AsyncConnection:
    """One async connection with the defaults above and ``application_name`` (default "dsa")."""
    return await psycopg.AsyncConnection.connect(_with_defaults(conninfo, application_name), autocommit=autocommit)


def make_pool(conninfo: str, *, name: str, min_size: int = 1, max_size: int = 10) -> psycopg_pool.AsyncConnectionPool:
    """A pool with the same defaults, ``application_name`` = ``name``. Not opened: the caller awaits ``pool.open()``."""
    return psycopg_pool.AsyncConnectionPool(
        _with_defaults(conninfo, name), name=name, min_size=min_size, max_size=max_size, open=False)
