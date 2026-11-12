"""``dsa healthcheck <service>`` (docs/contracts/M2b.md §10.3; M2b-D20): the compose healthcheck of a service container.

It connects with libpq's ``PG*`` variables (or ``DSA_DB_URL``) and reads the freshest heartbeat of this container's own instance
(``instance LIKE <hostname> || ':%'``). Exit 0 when that beat is at most ``STALE_AFTER_S`` old; 1 when it is older, missing, or
on any error. It prints one line, without secrets (the database is named by ``describe``, never by its conninfo).
"""
from __future__ import annotations

import argparse
import socket

import psycopg

from ds_agents.db.pool import DbConfigError, conninfo_from_env, describe
from ds_agents.health.heartbeats import SERVICES
from ds_agents.payloads import STALE_AFTER_S

AGE = ("SELECT extract(epoch FROM now() - beat_at) FROM core.heartbeats WHERE service = %s AND instance LIKE %s || ':%%' "
       "ORDER BY beat_at DESC LIMIT 1")


def _healthcheck(args: argparse.Namespace) -> int:
    host = socket.gethostname()
    try:
        conninfo = conninfo_from_env("DSA_DB_URL")
        with psycopg.connect(conninfo, connect_timeout=5, application_name="dsa-healthcheck") as conn:
            row = conn.execute(AGE, (args.service, host)).fetchone()
    except (DbConfigError, psycopg.Error) as err:
        where = "" if isinstance(err, DbConfigError) else f" ({describe(conninfo)})"
        print(f"{args.service}@{host}: unhealthy: {type(err).__name__}{where}")
        return 1
    if row is None:
        print(f"{args.service}@{host}: unhealthy: no heartbeat yet")
        return 1
    age = float(row[0])
    healthy = age <= STALE_AFTER_S
    print(f"{args.service}@{host}: {'healthy' if healthy else 'unhealthy'}: last beat {age:.0f} s ago (limit {STALE_AFTER_S} s)")
    return 0 if healthy else 1


def register(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("healthcheck", help="exit 0 when this container's service beat within STALE_AFTER_S")
    p.add_argument("service", choices=list(SERVICES))
    p.set_defaults(func=_healthcheck)
