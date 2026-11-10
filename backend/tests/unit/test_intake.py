from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.application.intake import IntakeMessage
from app.application.ports import ClaimResult
from app.domain.errors import AlreadyProcessing
from app.domain.models import Category, Classification, IncomingMessage
from tests.fakes import (
    FakeClassifier,
    InMemoryIdempotencyStore,
    InMemoryTicketRepository,
    ListEventLog,
)

SECRET_TEXT = "my card 4111-1111-1111-1111 was charged twice"


def _msg(key: str = "key-1", text: str = SECRET_TEXT) -> IncomingMessage:
    return IncomingMessage(idempotency_key=key, trace_id=uuid4(), text=text)


@pytest.fixture
def store():
    return InMemoryIdempotencyStore()


@pytest.fixture
def tickets():
    return InMemoryTicketRepository()


@pytest.fixture
def classifier():
    return FakeClassifier(Classification(category=Category.BILLING, urgent=True))


@pytest.fixture
def events():
    return ListEventLog()


@pytest.fixture
def intake(store, tickets, classifier, events):
    return IntakeMessage(store, tickets, classifier, events)


def test_first_call_creates_one_ticket(intake, store, tickets, events):
    result = intake.execute(_msg())

    assert result == {
        "ticket_id": 1,
        "category": "billing",
        "urgent": True,
        "needs_review": False,
    }
    assert len(tickets.tickets) == 1
    assert store.status("key-1") == "done"
    assert events.steps == ["claimed", "classified", "ticket_created"]
    assert events.events[1].detail == {"category": "billing"}


def test_second_call_after_done_returns_same_result_and_creates_nothing(
    intake, tickets, classifier, events
):
    first = intake.execute(_msg())
    second = intake.execute(_msg())

    assert second == first
    assert tickets.create_calls == 1
    assert len(classifier.calls) == 1
    assert events.events[-1].step == "duplicate"
    assert events.events[-1].status == "ok"


def test_in_progress_raises_already_processing(intake, store, tickets, classifier, events):
    store.claim("key-1", uuid4())  # another worker holds the lease

    with pytest.raises(AlreadyProcessing) as exc_info:
        intake.execute(_msg())

    assert exc_info.value.idempotency_key == "key-1"
    assert tickets.create_calls == 0
    assert classifier.calls == []
    assert [(e.step, e.status) for e in events.events] == [("duplicate_in_progress", "rejected")]


def test_classifier_error_marks_key_failed_records_and_reraises(
    intake, store, tickets, classifier, events
):
    classifier.error = RuntimeError("model unavailable")

    with pytest.raises(RuntimeError, match="model unavailable"):
        intake.execute(_msg())

    assert store.status("key-1") == "failed"
    assert tickets.create_calls == 0
    failed = events.events[-1]
    assert (failed.step, failed.status) == ("failed", "error")
    assert failed.detail == {"error": "RuntimeError"}


def test_failed_key_can_be_retried(intake, store, tickets, classifier):
    classifier.error = RuntimeError("transient")
    with pytest.raises(RuntimeError):
        intake.execute(_msg())

    classifier.error = None
    result = intake.execute(_msg())

    assert result["ticket_id"] == 1
    assert store.status("key-1") == "done"
    assert len(tickets.tickets) == 1


def test_expired_lease_can_be_reclaimed():
    clock = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    store = InMemoryIdempotencyStore(now=lambda: clock[0])
    assert store.claim("k", uuid4())[0] is ClaimResult.CLAIMED
    assert store.claim("k", uuid4())[0] is ClaimResult.IN_PROGRESS

    clock[0] += timedelta(minutes=2, seconds=1)

    assert store.claim("k", uuid4())[0] is ClaimResult.CLAIMED


def test_events_never_contain_the_text(intake, classifier, events):
    intake.execute(_msg("ok-key"))
    intake.execute(_msg("ok-key"))  # duplicate replay

    # The exception message carries the text; only its type name may be recorded.
    classifier.error = ValueError(SECRET_TEXT)
    with pytest.raises(ValueError):
        intake.execute(_msg("bad-key"))

    assert events.events, "expected events to be recorded"
    for event in events.events:
        assert SECRET_TEXT not in repr(event)
        assert "4111" not in repr(event)
