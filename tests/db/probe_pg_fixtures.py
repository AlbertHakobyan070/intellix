"""Probe tests for tests/db/test_pg_fixtures.py. Not collected by a normal run (the file name has no test_ prefix): the
parent test runs this file in a nested pytest session whose environment holds live-looking DSA_DB_*, DSA_PG_* and PG*
variables, to see what the conftest fixtures make of them."""
import os

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

held: list[psycopg.AsyncConnection] = []


def test_the_live_database_variables_are_gone_and_the_others_stay():
    assert [n for n in os.environ if n.startswith(("DSA_DB_", "DSA_PG_", "PG"))] == []
    assert os.environ["DSA_TEST_KEEP"] == "1"


def test_pg_dsn_connects_through_its_passfile_although_pgpassword_was_exported(pg_dsn):
    assert "password" not in conninfo_to_dict(pg_dsn)
    with psycopg.connect(pg_dsn) as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)


async def test_pg_conn_is_an_open_async_connection(pg_conn):
    held.append(pg_conn)
    assert not pg_conn.closed
    assert (await (await pg_conn.execute("SELECT 1")).fetchone()) == (1,)


@pytest.mark.pg          # it needs the connection the previous test left behind but asks for no fixture: marker is explicit
def test_pg_conn_was_closed_at_teardown():
    assert held and held[0].closed
