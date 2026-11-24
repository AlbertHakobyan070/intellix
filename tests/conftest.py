import json
from pathlib import Path

import pytest

from ds_agents import llm
from ds_agents.engines import registry

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ROOT / "ds_agents_engines.json"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """No quota latch, no real sleeps, and no keys from the developer's shell
    leak into a test (each test sets exactly the env it needs)."""
    llm._quota_out.clear()
    sleeps: list[float] = []
    monkeypatch.setattr(llm, "_sleep", sleeps.append)
    for name in ("ANTHROPIC_API_KEY", "FREELLMAPI_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY",
                 "OPENROUTER_API_KEY", "GROQ_API_KEY", "RAG_API_TOKEN", "NOETRIX_BASE_URL",
                 "ANTHROPIC_BASE_URL", "FREELLMAPI_BASE_URL", "DS_WEBAPP_PUBLIC_URL"):
        monkeypatch.delenv(name, raising=False)
    yield sleeps
    llm._quota_out.clear()


@pytest.fixture
def sleeps(_isolated):
    return _isolated


TEST_CONFIG = {
    "version": 1,
    "active_profile": "test",
    "providers": {
        "p1": {"name": "p1", "base_url": "http://p1.invalid/v1", "api_key_env": "P1_KEY",
               "models_endpoint": False, "known_models": ["m1", "m1b"], "supports_json_mode": True},
        "p2": {"name": "p2", "base_url": "http://p2.invalid/v1", "models_endpoint": False,
               "known_models": ["m2"]},
        "nx": {"name": "nx", "kind": "noetrix", "base_url": "http://noetrix.invalid", "api_key_env": "RAG_API_TOKEN",
               "api_key_optional": True, "models_endpoint": False, "known_models": ["default"]},
    },
    "profiles": {
        "test": {
            "name": "test",
            "tiers": {
                "cheap": {"provider": "p1", "model": "m1"},
                "strong": {"provider": "p1", "model": "m1"},
                "frontier": {"provider": "p1", "model": "m1b"},
                "judge": {"provider": "p2", "model": "m2"},
            },
            "roles": {
                "chat.answer": {"primary": {"provider": "p1", "model": "m1"},
                                "fallbacks": [{"provider": "p2", "model": "m2"}]},
                "util.extract": {"primary": {"provider": "p1", "model": "m1"},
                                 "fallbacks": [{"provider": "p2", "model": "m2"}], "on_exhausted": "skip_item"},
                "knowledge.synthesize": {"primary": {"provider": "p1", "model": "m1"},
                                         "grounding": {"provider": "nx", "top_k": 3}},
            },
        },
    },
    "pricing": {"models": {"p1/m1": {"input_per_mtok": 2.0, "output_per_mtok": 10.0, "prices_as_of": "2026-10-06"}}},
}


@pytest.fixture
def test_config(tmp_path, monkeypatch):
    monkeypatch.setenv("P1_KEY", "sk-test-p1-secret")
    path = tmp_path / "engines.json"
    path.write_text(json.dumps(TEST_CONFIG), encoding="utf-8")
    cfg = registry.load_config_sync([path, tmp_path / "missing.local.json"])
    return cfg


@pytest.fixture
async def snapshot(test_config):
    return await registry.resolve_snapshot(test_config, "test")


# --- M1-1 (docs/contracts/M1.md §3.2, §3.3): async on Windows, the PostgreSQL fixtures, the `pg` marker -------------------
# Appended below the M0 fixtures, which stay as they were. The code behind the fixtures is tests/db/pg_support.py (imported
# lazily, so a test that does not ask for PostgreSQL never imports it).
import asyncio  # noqa: E402
import os  # noqa: E402
import sys  # noqa: E402
from collections.abc import AsyncIterator, Iterator  # noqa: E402

import psycopg  # noqa: E402

if sys.platform == "win32":
    def pytest_asyncio_loop_factories(config, item):
        """psycopg's async mode cannot run on the Windows Proactor event loop (§3.2). Defined only on win32: a hook that
        returns None raises UsageError in pytest-asyncio 1.4."""
        return {"selector": asyncio.SelectorEventLoop}

_PG_FIXTURES = frozenset({"pg_server", "pg_template", "pg_empty_dsn", "pg_dsn", "pg_conn"})


@pytest.hookimpl(tryfirst=True)      # before the `mark` plugin deselects, so that -m "not live and not pg" skips them
def pytest_collection_modifyitems(config, items):
    """Mark every test that requests (directly or through another fixture) one of the PostgreSQL fixtures with `pg`."""
    for item in items:
        if _PG_FIXTURES.intersection(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.pg)


@pytest.fixture(autouse=True)
def _no_live_db_env(monkeypatch):
    """No test reaches a live database through the environment: config.py loads the repository's .env at import (the main
    checkout's holds DSA_DB_ADMIN_URL), and the shell may export PG*. A test that needs a URL sets it from pg_dsn itself."""
    for name in [n for n in os.environ if n.startswith(("DSA_DB_", "DSA_PG_", "PG"))]:
        monkeypatch.delenv(name)


@pytest.fixture(scope="session")
def pg_server(request, tmp_path_factory) -> str:
    """Admin conninfo of the throwaway server: DSA_TEST_PG_URL, else the container dsa-test-pg. No password in it (passfile=)."""
    from tests.db import pg_support

    return pg_support.open_server(tmp_path_factory.mktemp("pgpass"), lambda message: pg_support.announce(request.config, message))


@pytest.fixture(scope="session")
def pg_template(pg_server) -> Iterator[str]:
    """Name of this session's template database, migrated by ds_agents.db.migrate under the server-wide lock."""
    from tests.db import pg_support

    with pg_support.clean_env():
        name = pg_support.build_template(pg_server)
    try:
        yield name
    finally:
        with pg_support.clean_env():
            pg_support.drop_database(pg_server, name)


@pytest.fixture
def pg_empty_dsn(pg_server) -> Iterator[str]:
    """A new empty database (runner tests); dropped WITH (FORCE) at teardown."""
    from tests.db import pg_support

    name = pg_support.new_name()
    dsn = pg_support.create_database(pg_server, name)
    try:
        yield dsn
    finally:
        pg_support.drop_database(pg_server, name)


@pytest.fixture
def pg_dsn(pg_server, pg_template) -> Iterator[str]:
    """A new database cloned from the migrated template (CREATE DATABASE ... TEMPLATE); dropped WITH (FORCE) at teardown."""
    from tests.db import pg_support

    name = pg_support.new_name()
    dsn = pg_support.create_database(pg_server, name, template=pg_template)
    try:
        yield dsn
    finally:
        pg_support.drop_database(pg_server, name)


@pytest.fixture
async def pg_conn(pg_dsn) -> AsyncIterator[psycopg.AsyncConnection]:
    """An async connection to pg_dsn as production code gets one (pool.connect, autocommit off); closed at teardown."""
    from ds_agents.db.pool import connect

    conn = await connect(pg_dsn)
    try:
        yield conn
    finally:
        await conn.close()


# --- M7 §16 item 31 (C10-1, R10-1): the test session's DSA_TAG_KEY ------------------------------------------------------------
# k_chat is read from the process environment on first use, so every Worker a test builds in process, and every child a test
# starts with `subprocess.Popen` and no `env=` (which inherits this environment), reads this session's key; no file of the frozen
# reconciler's tests is edited or handed one. A test that needs its own key sets the name with `monkeypatch.setenv` (and calls
# `gates.reset_chat_key()` before and after); a test that needs it unset removes it with `monkeypatch.delenv`.
import secrets  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _session_tag_key() -> Iterator[None]:
    """Set DSA_TAG_KEY to a fresh random key for the whole session, whatever the shell held, and restore the earlier state at
    the end. The value is never printed, fixed or written down."""
    name = "DSA_TAG_KEY"
    earlier = os.environ.get(name)
    os.environ[name] = secrets.token_hex(32)
    try:
        yield
    finally:
        if earlier is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = earlier
