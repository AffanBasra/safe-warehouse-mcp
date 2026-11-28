"""Shared fixtures.

Integration tests need a Postgres loaded with db/init/*.sql. Point at it with:

    WAREHOUSE_TEST_DSN=postgresql://claude_readonly:readonly_dev_only@localhost:5433/shop

`docker compose up -d db` gives you exactly that. Without the variable the
integration tests are skipped and only the unit tests run.
"""

import asyncio
import os
import sys

import pytest

from warehouse_mcp.config import Settings

TEST_DSN = os.environ.get("WAREHOUSE_TEST_DSN")

if sys.platform == "win32":
    # psycopg's async mode cannot run on Windows' default ProactorEventLoop.
    def pytest_asyncio_loop_factories(config, item):
        return {"selector": asyncio.SelectorEventLoop}


requires_db = pytest.mark.skipif(not TEST_DSN, reason="WAREHOUSE_TEST_DSN not set")


def make_settings(**overrides) -> Settings:
    base = {
        "dsn": TEST_DSN or "",
        "allowed_schemas": frozenset({"public"}),
        "default_page_size": 20,
        "max_page_size": 100,
        "statement_timeout_ms": 2_000,
        "max_cell_chars": 50,
        "max_query_cost": 0,
        "pool_max_size": 2,
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
def settings() -> Settings:
    return make_settings()
