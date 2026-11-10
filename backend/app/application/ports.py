"""Ports: what the application needs from the outside world.

Adapters implement these structurally; nothing here knows about SQL, HTTP or LLMs.
"""

from enum import StrEnum
from typing import Protocol
from uuid import UUID

from app.domain.models import Classification, IncomingMessage, Ticket


class ClaimResult(StrEnum):
    CLAIMED = "claimed"
    IN_PROGRESS = "in_progress"
    DONE = "done"


class IdempotencyStore(Protocol):
    """Guarantees at most one caller works on a given key at a time, and remembers finished results."""

    def claim(self, key: str, trace_id: UUID) -> tuple[ClaimResult, dict | None]:
        """Try to take ownership of `key`.

        Returns CLAIMED if the caller now owns it, IN_PROGRESS if someone else does,
        or DONE together with the stored result if it already completed.
        The result dict is None unless the status is DONE.
        """
        ...

    def complete(self, key: str, result: dict) -> None:
        """Mark `key` as done and store `result` for later replays."""
        ...

    def fail(self, key: str) -> None:
        """Release the claim on `key` so a later attempt can claim it again."""
        ...


class TicketRepository(Protocol):
    """Persists tickets."""

    def create(self, msg: IncomingMessage, c: Classification) -> Ticket:
        """Store a ticket for `msg` with classification `c` and return it with its assigned id."""
        ...


class Classifier(Protocol):
    """Assigns a category and urgency to free text."""

    def classify(self, text: str) -> Classification:
        """Return a classification for `text`; flags needs_review when it is not confident."""
        ...


class EventLog(Protocol):
    """Keeps an audit trail of processing steps per message."""

    def record(
        self,
        msg: IncomingMessage,
        step: str,
        status: str,
        detail: dict | None = None,
    ) -> None:
        """Record that `step` reached `status` for `msg`, with optional structured detail."""
        ...


class EventReader(Protocol):
    """Read side of the audit trail, used by the HTTP adapter to expose events."""

    def list_events(
        self,
        *,
        trace_id: UUID | None = None,
        idempotency_key: str | None = None,
    ) -> list[dict]:
        """Return the events for exactly one of `trace_id` or `idempotency_key`, oldest first.

        Each dict has trace_id, idempotency_key, n8n_execution_id, step, status,
        detail and created_at.
        """
        ...
