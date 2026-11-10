"""In-memory test doubles for the application ports."""

import itertools
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable
from uuid import UUID

from app.application.ports import ClaimResult
from app.domain.models import Category, Classification, IncomingMessage, Ticket

LEASE = timedelta(minutes=2)


@dataclass
class _KeyRow:
    status: str
    trace_id: UUID
    locked_until: datetime
    result: dict | None = None


class InMemoryIdempotencyStore:
    """Mirrors the claim SQL: new, failed, or expired-processing keys can be claimed."""

    def __init__(self, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._now = now
        self._lock = threading.Lock()
        self.rows: dict[str, _KeyRow] = {}

    def claim(self, key: str, trace_id: UUID) -> tuple[ClaimResult, dict | None]:
        with self._lock:
            now = self._now()
            row = self.rows.get(key)
            claimable = (
                row is None
                or row.status == "failed"
                or (row.status == "processing" and row.locked_until < now)
            )
            if claimable:
                result = row.result if row is not None else None
                self.rows[key] = _KeyRow("processing", trace_id, now + LEASE, result)
                return ClaimResult.CLAIMED, None
            if row.status == "done":
                return ClaimResult.DONE, row.result
            return ClaimResult.IN_PROGRESS, None

    def complete(self, key: str, result: dict) -> None:
        with self._lock:
            row = self.rows[key]
            row.status = "done"
            row.result = dict(result)

    def fail(self, key: str) -> None:
        with self._lock:
            self.rows[key].status = "failed"

    def status(self, key: str) -> str | None:
        with self._lock:
            row = self.rows.get(key)
            return row.status if row is not None else None


class InMemoryTicketRepository:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self.tickets: dict[str, Ticket] = {}
        self.create_calls = 0

    def create(self, msg: IncomingMessage, c: Classification) -> Ticket:
        with self._lock:
            self.create_calls += 1
            existing = self.tickets.get(msg.idempotency_key)
            if existing is not None:
                return existing
            ticket = Ticket(
                id=next(self._ids),
                idempotency_key=msg.idempotency_key,
                trace_id=msg.trace_id,
                category=c.category,
                urgent=c.urgent,
                needs_review=c.needs_review,
            )
            self.tickets[msg.idempotency_key] = ticket
            return ticket


class FakeClassifier:
    """Returns a fixed classification, or raises `error` when set."""

    def __init__(
        self,
        result: Classification = Classification(category=Category.BUG, urgent=True),
        error: Exception | None = None,
    ) -> None:
        self.result = result
        self.error = error
        self.calls: list[str] = []

    def classify(self, text: str) -> Classification:
        self.calls.append(text)
        if self.error is not None:
            raise self.error
        return self.result


@dataclass(frozen=True)
class RecordedEvent:
    idempotency_key: str
    trace_id: UUID
    step: str
    status: str
    detail: dict | None = field(default=None)
    n8n_execution_id: str | None = None


class ListEventLog:
    def __init__(self) -> None:
        self.events: list[RecordedEvent] = []

    def record(
        self,
        msg: IncomingMessage,
        step: str,
        status: str,
        detail: dict | None = None,
    ) -> None:
        self.events.append(
            RecordedEvent(
                msg.idempotency_key, msg.trace_id, step, status, detail, msg.n8n_execution_id
            )
        )

    @property
    def steps(self) -> list[str]:
        return [e.step for e in self.events]
