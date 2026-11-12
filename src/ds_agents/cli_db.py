"""``dsa db ...`` (docs/contracts/M1.md §5.2, §10.1): ``dsa db migrate`` applies the SQL migrations.

The connection comes from ``DSA_DB_ADMIN_URL``, else from the libpq environment (PGHOST, PGUSER, PGPASSWORD, ...), which is what
the ``migrate`` container of compose sets (M1-D18). Prints one line per applied migration, or "nothing to apply".
Exit 0 done; 1 a migration or connection error (message on stderr); 2 no database configured or bad arguments.
No conninfo reaches any output: messages carry ``describe()`` (user@host:port/dbname) at most. A URL that libpq cannot parse, or
whose password holds an unescaped '/' or '@' (libpq reads the rest as host, port and database name), is refused with exit 1
before anything connects.
"""
from __future__ import annotations

import argparse
import sys


def register(subparsers: argparse._SubParsersAction) -> None:
    db = subparsers.add_parser("db", help="database commands")
    commands = db.add_subparsers(dest="db_cmd", required=True)
    migrate = commands.add_parser("migrate", help="apply the SQL migrations (DSA_DB_ADMIN_URL, else the libpq environment)")
    migrate.set_defaults(func=_migrate)


def _fail(code: int, message: object) -> int:
    print(f"dsa db migrate: {message}", file=sys.stderr)
    return code


def _migrate(args: argparse.Namespace) -> int:
    import psycopg

    import ds_agents.config  # noqa: F401  (loading it reads the repository's .env, where DSA_DB_ADMIN_URL lives on the host)
    from ds_agents.db.migrate import MigrationError, discover, migrate
    from ds_agents.db.pool import INVALID_CONNINFO, DbConfigError, conninfo_from_env, describe

    try:
        conninfo = conninfo_from_env("DSA_DB_ADMIN_URL")
    except DbConfigError as e:
        return _fail(2, e)
    if describe(conninfo) == INVALID_CONNINFO:      # libpq's connection error would name the pieces it made of a split password
        return _fail(1, "DSA_DB_ADMIN_URL is not a valid PostgreSQL URL (percent-encode / ? # @ in the password)")
    try:
        migrations = discover()
        report = migrate(conninfo, migrations)
    except MigrationError as e:
        return _fail(1, e)
    except psycopg.OperationalError as e:       # libpq's connection errors name host, port and user, never the password
        return _fail(1, f"cannot connect to {describe(conninfo)}: {e}")
    except psycopg.Error as e:      # not a connection failure (e.g. a privilege error): only the class and the server's text
        detail = f" ({e.sqlstate}): {e.diag.message_primary}" if e.sqlstate else ""
        return _fail(1, f"database error on {describe(conninfo)}: {type(e).__name__}{detail}")
    if not report.applied:
        print("nothing to apply")
    names = {m.version: m.name for m in migrations}
    for version in report.applied:
        print(f"applied {version:04d}_{names[version]}" + (" (out of order)" if version in report.out_of_order else ""))
    return 0
