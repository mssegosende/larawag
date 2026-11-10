"""Shared fixtures for integration tests against the compose stack's Postgres."""

import httpx
import pytest
from psycopg_pool import ConnectionPool

from app.config import settings

# The api serves on this address inside its own container, where these tests run.
API_URL = "http://localhost:8000"


@pytest.fixture(scope="session")
def api_url() -> str:
    return API_URL


@pytest.fixture
def api(api_url):
    """A plain HTTP client against the running api: real uvicorn, middleware and pool."""
    with httpx.Client(base_url=api_url, timeout=10) as client:
        yield client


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
