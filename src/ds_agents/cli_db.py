"""``dsa db ...`` (docs/contracts/M1.md §5.2, §10.1): ``dsa db migrate`` applies the SQL migrations; ``backup-verify`` and
``restore-verify`` are M10-1's (``ds_agents.ops.backup``; docs/runbooks/restore.md).

The connection comes from ``DSA_DB_ADMIN_URL``, else from the libpq environment (PGHOST, PGUSER, PGPASSWORD, ...), which is what
the ``migrate`` container of compose sets (M1-D18). Prints one line per applied migration, or "nothing to apply".
Exit 0 done; 1 a migration or connection error (message on stderr); 2 no database configured or bad arguments.
No conninfo reaches any output: messages carry ``describe()`` (user@host:port/dbname) at most. A URL that libpq cannot parse, or
whose password holds an unescaped '/' or '@' (libpq reads the rest as host, port and database name), is refused with exit 1
before anything connects.

``dsa db backup-verify --keep N`` seals the dump that compose's ``backup-dump`` staged under ``<DS_AGENTS_HOME>/backups``, mirrors
the CAS (``Paths.cas``: the container view only) and keeps the N newest backups. ``dsa db restore-verify [latest|<stamp>]``
compares the database it connects to (as ``migrate`` connects) with that backup's manifest, restores the backup's blobs into
``Paths.cas`` and verifies them. Both print a summary on stdout and every problem on stderr. Exit 0 ok; 1 a backup error, a
connection error or any problem; 2 bad arguments, the host view, or no database configured.
"""
from __future__ import annotations

import argparse
import sys


def _positive(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def register(subparsers: argparse._SubParsersAction) -> None:
    db = subparsers.add_parser("db", help="database commands")
    commands = db.add_subparsers(dest="db_cmd", required=True)
    migrate = commands.add_parser("migrate", help="apply the SQL migrations (DSA_DB_ADMIN_URL, else the libpq environment)")
    migrate.set_defaults(func=_migrate)
    seal = commands.add_parser("backup-verify", help="seal the staged dump, mirror the CAS and prune old backups (M10-1)")
    seal.add_argument("--keep", type=_positive, required=True, help="how many dated backups to keep")
    seal.set_defaults(func=_backup_verify)
    check = commands.add_parser("restore-verify", help="compare a restored database with a backup and restore its blobs (M10-1)")
    check.add_argument("backup", nargs="?", default="latest", help="a backup stamp, or latest (the default)")
    check.set_defaults(func=_restore_verify)


def _fail(code: int, message: object, command: str = "migrate") -> int:
    print(f"dsa db {command}: {message}", file=sys.stderr)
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


def _backup_verify(args: argparse.Namespace) -> int:
    from ds_agents import config
    from ds_agents.ops import backup

    try:
        paths = config.paths()
        cas = paths.cas
    except (config.PathUnavailable, ValueError) as e:
        return _fail(2, e, "backup-verify")
    try:
        sealed = backup.seal(paths.home / "backups", cas, keep=args.keep)
    except (backup.BackupError, OSError) as e:
        return _fail(1, e, "backup-verify")
    print(f"sealed {sealed.stamp}: dump {sealed.dump_bytes} bytes, {sealed.tables} tables, {sealed.migrations} migrations, "
          f"{sealed.blobs} CAS blobs ({sealed.new_blobs} new)")
    for name in sealed.pruned:
        print(f"pruned {name}")
    return 0


def _restore_verify(args: argparse.Namespace) -> int:
    import psycopg

    from ds_agents import config
    from ds_agents.db.pool import INVALID_CONNINFO, DbConfigError, conninfo_from_env, describe
    from ds_agents.ops import backup

    command = "restore-verify"
    try:
        paths = config.paths()
        cas = paths.cas
    except (config.PathUnavailable, ValueError) as e:
        return _fail(2, e, command)
    backups = paths.home / "backups"
    try:
        backup.resolve(backups, args.backup)        # an unknown backup fails before anything connects
    except backup.BackupError as e:
        return _fail(1, e, command)
    try:
        conninfo = conninfo_from_env("DSA_DB_ADMIN_URL")
    except DbConfigError as e:
        return _fail(2, e, command)
    if describe(conninfo) == INVALID_CONNINFO:
        return _fail(1, "DSA_DB_ADMIN_URL is not a valid PostgreSQL URL (percent-encode / ? # @ in the password)", command)
    try:
        with psycopg.connect(conninfo) as conn:
            result = backup.restore_verify(backups, args.backup, cas, conn)
    except (backup.BackupError, OSError) as e:
        return _fail(1, e, command)
    except psycopg.OperationalError as e:
        return _fail(1, f"cannot connect to {describe(conninfo)}: {e}", command)
    except psycopg.Error as e:
        detail = f" ({e.sqlstate}): {e.diag.message_primary}" if e.sqlstate else ""
        return _fail(1, f"database error on {describe(conninfo)}: {type(e).__name__}{detail}", command)
    print(f"backup {result.stamp}: dump sha256 ok")
    if not result.db_problems:
        print(f"database: {result.migrations} migrations and {result.tables} table counts equal the manifest")
    print(f"cas: {result.copied} blobs copied, {result.present} already present, {result.verified} files hash to their names")
    for problem in result.problems:
        print(problem, file=sys.stderr)
    if result.problems:
        print(f"restore-verify failed: {len(result.problems)} problem(s)", file=sys.stderr)
        return 1
    print("restore-verify ok")
    return 0
