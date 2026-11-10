"""Shared fixtures for integration tests against the compose stack's Postgres."""

import pytest
from psycopg_pool import ConnectionPool

from app.config import settings


@pytest.fixture(scope="session")
def pool():
    with ConnectionPool(
        settings.database_url.get_secret_value(),
        min_size=1,
        max_size=20,
        kwargs={"connect_timeout": 3},
    ) as p:
        p.wait(timeout=10)
        yield p


@pytest.fixture(autouse=True)
def cleanup(pool):
    """After each test, delete every row created under a "test-" key (children first, for the FK)."""
    yield
    with pool.connection() as conn, conn.transaction():
        conn.execute("DELETE FROM events WHERE idempotency_key LIKE 'test-%'")
        conn.execute("DELETE FROM tickets WHERE idempotency_key LIKE 'test-%'")
        conn.execute("DELETE FROM idempotency_keys WHERE key LIKE 'test-%'")
