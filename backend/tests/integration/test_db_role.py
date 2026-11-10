"""The api's database role is the least-privilege APP_DB_USER, not the superuser."""

import os
from uuid import uuid4

import psycopg
import pytest

pytestmark = pytest.mark.integration


def test_api_connects_as_app_db_user(pool):
    # `pool` is built from the api's own DATABASE_URL.
    with pool.connection() as conn:
        user, superuser, createdb, createrole = conn.execute(
            "SELECT current_user, rolsuper, rolcreatedb, rolcreaterole"
            "  FROM pg_roles WHERE rolname = current_user"
        ).fetchone()

    assert user == os.environ["APP_DB_USER"]
    assert (superuser, createdb, createrole) == (False, False, False)


def test_app_role_cannot_create_tables(pool):
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
        with pool.connection() as conn:
            conn.execute(f"CREATE TABLE test_{uuid4().hex} (id int)")
