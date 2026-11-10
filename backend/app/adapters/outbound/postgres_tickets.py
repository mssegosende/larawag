"""TicketRepository backed by the tickets table."""

from psycopg.errors import UniqueViolation
from psycopg_pool import ConnectionPool

from app.domain.models import Category, Classification, IncomingMessage, Ticket

# Postgres' default name for the UNIQUE constraint on tickets.idempotency_key.
_IDEMPOTENCY_KEY_CONSTRAINT = "tickets_idempotency_key_key"

_INSERT_SQL = """
INSERT INTO tickets (idempotency_key, trace_id, category, urgent, needs_review, message)
VALUES (%s, %s, %s, %s, %s, %s)
RETURNING id
"""

_SELECT_BY_KEY_SQL = """
SELECT id, idempotency_key, trace_id, category, urgent, needs_review
  FROM tickets
 WHERE idempotency_key = %s
"""


class PostgresTicketRepository:
    def __init__(self, pool: ConnectionPool) -> None:
        self._pool = pool

    def create(self, msg: IncomingMessage, c: Classification) -> Ticket:
        with self._pool.connection() as conn:
            try:
                with conn.transaction():
                    (ticket_id,) = conn.execute(
                        _INSERT_SQL,
                        (
                            msg.idempotency_key,
                            msg.trace_id,
                            c.category.value,
                            c.urgent,
                            c.needs_review,
                            msg.text,
                        ),
                    ).fetchone()
            except UniqueViolation as exc:
                # Second line of defense: the idempotency store should already
                # prevent this, but if a ticket exists for the key, return it.
                if exc.diag.constraint_name != _IDEMPOTENCY_KEY_CONSTRAINT:
                    raise
                with conn.transaction():
                    row = conn.execute(_SELECT_BY_KEY_SQL, (msg.idempotency_key,)).fetchone()
                return Ticket(
                    id=row[0],
                    idempotency_key=row[1],
                    trace_id=row[2],
                    category=Category(row[3]),
                    urgent=row[4],
                    needs_review=row[5],
                )
        return Ticket(
            id=ticket_id,
            idempotency_key=msg.idempotency_key,
            trace_id=msg.trace_id,
            category=c.category,
            urgent=c.urgent,
            needs_review=c.needs_review,
        )
