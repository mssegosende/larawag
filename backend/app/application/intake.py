"""Use case: take an incoming message through idempotent classification and ticket creation."""

from app.application.ports import (
    ClaimResult,
    Classifier,
    EventLog,
    IdempotencyStore,
    TicketRepository,
)
from app.domain.errors import AlreadyProcessing
from app.domain.models import IncomingMessage


class IntakeMessage:
    def __init__(
        self,
        store: IdempotencyStore,
        tickets: TicketRepository,
        classifier: Classifier,
        events: EventLog,
    ) -> None:
        self._store = store
        self._tickets = tickets
        self._classifier = classifier
        self._events = events

    def execute(self, msg: IncomingMessage) -> dict:
        claim, stored = self._store.claim(msg.idempotency_key, msg.trace_id)

        if claim is ClaimResult.DONE:
            self._events.record(msg, "duplicate", "ok")
            return stored
        if claim is ClaimResult.IN_PROGRESS:
            self._events.record(msg, "duplicate_in_progress", "rejected")
            raise AlreadyProcessing(msg.idempotency_key)

        # Events carry only metadata; msg.text never goes into them.
        try:
            self._events.record(msg, "claimed", "ok")
            # No transaction is open here: classification may be slow (an LLM later).
            c = self._classifier.classify(msg.text)
            self._events.record(msg, "classified", "ok", {"category": c.category.value})
            ticket = self._tickets.create(msg, c)
            result = {
                "ticket_id": ticket.id,
                "category": c.category.value,
                "urgent": c.urgent,
                "needs_review": c.needs_review,
            }
            self._store.complete(msg.idempotency_key, result)
        except Exception as exc:
            self._store.fail(msg.idempotency_key)
            self._events.record(msg, "failed", "error", {"error": type(exc).__name__})
            raise

        # Outside the try: once the key is done, a logging error must not flip it to failed.
        self._events.record(msg, "ticket_created", "ok", {"ticket_id": ticket.id})
        return result
