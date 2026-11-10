"""EventLog backed by the events table, plus the read side used by GET /events."""

import json
import logging
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.domain.models import IncomingMessage

logger = logging.getLogger("larawag.events")

MAX_EVENTS = 200

_INSERT_SQL = """
INSERT INTO events (trace_id, idempotency_key, n8n_execution_id, step, status, detail)
VALUES (%s, %s, %s, %s, %s, %s)
"""

# The WHERE column is chosen from a fixed pair below, never from user input.
_SELECT_SQL = """
SELECT trace_id, idempotency_key, n8n_execution_id, step, status, detail, created_at
  FROM events
 WHERE {column} = %s
 ORDER BY created_at, id
 LIMIT %s
"""
_SELECT_BY_TRACE_SQL = _SELECT_SQL.format(column="trace_id")
_SELECT_BY_KEY_SQL = _SELECT_SQL.format(column="idempotency_key")


class PostgresEventLog:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def record(
        self,
        msg: IncomingMessage,
        step: str,
        status: str,
        detail: dict | None = None,
    ) -> None:
        # Metadata only: never msg.text, never secrets. Logged before the insert
        # so the step is still visible when the database is the thing failing.
        logger.info(json.dumps({"trace_id": str(msg.trace_id), "step": step, "status": status}))
        with self._pool.connection() as conn, conn.transaction():
            conn.execute(
                _INSERT_SQL,
                (
                    msg.trace_id,
                    msg.idempotency_key,
                    msg.n8n_execution_id,
                    step,
                    status,
                    Jsonb(detail) if detail is not None else None,
                ),
            )

    def list_events(
        self,
        *,
        trace_id: UUID | None = None,
        idempotency_key: str | None = None,
    ) -> list[dict]:
        if (trace_id is None) == (idempotency_key is None):
            raise ValueError("pass exactly one of trace_id or idempotency_key")
        if trace_id is not None:
            sql, value = _SELECT_BY_TRACE_SQL, trace_id
        else:
            sql, value = _SELECT_BY_KEY_SQL, idempotency_key
        with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            return cur.execute(sql, (value, MAX_EVENTS)).fetchall()
