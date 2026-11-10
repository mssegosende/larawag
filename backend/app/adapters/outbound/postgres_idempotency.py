"""IdempotencyStore backed by the idempotency_keys table."""

from uuid import UUID

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.application.ports import ClaimResult

# Inserts a new key, or takes over one that failed or whose lease expired.
# Returns a row only when this caller now owns the key.
_CLAIM_SQL = """
INSERT INTO idempotency_keys (key, status, trace_id, locked_until)
VALUES (%s, 'processing', %s, now() + interval '2 minutes')
ON CONFLICT (key) DO UPDATE
   SET status = 'processing', trace_id = EXCLUDED.trace_id,
       locked_until = EXCLUDED.locked_until, updated_at = now()
 WHERE idempotency_keys.status = 'failed'
    OR (idempotency_keys.status = 'processing' AND idempotency_keys.locked_until < now())
RETURNING key
"""

_STATUS_SQL = "SELECT status, result FROM idempotency_keys WHERE key = %s"

_COMPLETE_SQL = """
UPDATE idempotency_keys
   SET status = 'done', result = %s, updated_at = now()
 WHERE key = %s
"""

_FAIL_SQL = """
UPDATE idempotency_keys
   SET status = 'failed', updated_at = now()
 WHERE key = %s
"""


class PostgresIdempotencyStore:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def claim(self, key: str, trace_id: UUID) -> tuple[ClaimResult, dict | None]:
        with self._pool.connection() as conn, conn.transaction():
            if conn.execute(_CLAIM_SQL, (key, trace_id)).fetchone() is not None:
                return ClaimResult.CLAIMED, None
            row = conn.execute(_STATUS_SQL, (key,)).fetchone()
        if row is not None and row[0] == "done":
            return ClaimResult.DONE, row[1]
        return ClaimResult.IN_PROGRESS, None

    def complete(self, key: str, result: dict) -> None:
        with self._pool.connection() as conn, conn.transaction():
            conn.execute(_COMPLETE_SQL, (Jsonb(result), key))

    def fail(self, key: str) -> None:
        with self._pool.connection() as conn, conn.transaction():
            conn.execute(_FAIL_SQL, (key,))
