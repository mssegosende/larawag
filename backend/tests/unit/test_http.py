"""HTTP adapter tests: the real app and middleware, with the use case built on in-memory fakes."""

import hashlib
import json
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.adapters.inbound.http import get_event_reader, get_intake
from app.application.intake import IntakeMessage
from app.domain.models import Category, Classification
from app.main import app
from tests.fakes import (
    FakeClassifier,
    InMemoryIdempotencyStore,
    InMemoryTicketRepository,
    ListEventLog,
)

SECRET_TEXT = "my card 4111-1111-1111-1111 was charged twice"
BODY = {"user_id": "u-1", "text": SECRET_TEXT}


class EmptyEventReader:
    def list_events(self, **_) -> list[dict]:
        return []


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
def client(store, tickets, classifier, events):
    intake = IntakeMessage(store, tickets, classifier, events)
    app.dependency_overrides[get_intake] = lambda: intake
    app.dependency_overrides[get_event_reader] = EmptyEventReader
    # No `with`: the lifespan (which opens the real pool) never runs.
    yield TestClient(app)
    app.dependency_overrides.clear()


def _post(client, key="key-1", body=BODY, **headers):
    if key is not None:
        headers["Idempotency-Key"] = key
    return client.post("/messages", json=body, headers=headers)


# --- Trace id


def test_trace_id_is_returned(client):
    resp = _post(client)

    assert resp.status_code == 200
    UUID(resp.headers["X-Trace-Id"])  # raises if not a UUID


def test_valid_incoming_trace_id_is_reused_and_recorded(client, events):
    incoming = str(uuid4())

    resp = _post(client, **{"X-Trace-Id": incoming})

    assert resp.headers["X-Trace-Id"] == incoming
    assert {str(e.trace_id) for e in events.events} == {incoming}


@pytest.mark.parametrize("bad", ["not-a-uuid", "1234", "' OR 1=1 --"])
def test_invalid_incoming_trace_id_is_replaced(client, bad):
    resp = _post(client, **{"X-Trace-Id": bad})

    returned = resp.headers["X-Trace-Id"]
    assert returned != bad
    UUID(returned)


def test_trace_id_is_returned_on_errors_too(client):
    resp = client.post("/messages", json={"user_id": "u-1"})

    assert resp.status_code == 422
    UUID(resp.headers["X-Trace-Id"])


# --- POST /messages


def test_post_creates_a_ticket(client, tickets):
    resp = _post(client)

    assert resp.status_code == 200
    assert resp.json() == {
        "ticket_id": 1,
        "category": "billing",
        "urgent": True,
        "needs_review": False,
    }
    assert len(tickets.tickets) == 1
    assert tickets.tickets["key-1"].trace_id == UUID(resp.headers["X-Trace-Id"])


def test_same_idempotency_key_twice_returns_same_ticket(client, tickets, classifier):
    first = _post(client)
    second = _post(client)

    assert first.status_code == second.status_code == 200
    assert second.json()["ticket_id"] == first.json()["ticket_id"]
    assert len(tickets.tickets) == 1
    assert len(classifier.calls) == 1


def test_missing_idempotency_key_uses_sha256_of_raw_body(client, tickets):
    raw = json.dumps(BODY).encode()

    first = client.post("/messages", content=raw, headers={"Content-Type": "application/json"})
    second = client.post("/messages", content=raw, headers={"Content-Type": "application/json"})

    assert second.json() == first.json()
    assert list(tickets.tickets) == [hashlib.sha256(raw).hexdigest()]


def test_n8n_execution_id_is_recorded_on_events(client, events):
    _post(client, **{"X-N8N-Execution-Id": "exec-42"})

    assert events.events, "expected events to be recorded"
    assert {e.n8n_execution_id for e in events.events} == {"exec-42"}


def test_in_progress_key_returns_409(client, store, tickets):
    store.claim("key-1", uuid4())  # another request holds the lease

    resp = _post(client)

    assert resp.status_code == 409
    assert resp.json() == {"detail": "already processing"}
    assert tickets.tickets == {}


def test_extra_field_returns_422(client, tickets):
    resp = _post(client, body={**BODY, "is_admin": True})

    assert resp.status_code == 422
    assert tickets.tickets == {}


@pytest.mark.parametrize(
    "body",
    [
        {"user_id": "", "text": "hi"},
        {"user_id": "u" * 65, "text": "hi"},
        {"user_id": "u-1", "text": ""},
        {"user_id": "u-1", "text": "x" * 4001},
        {"user_id": 123, "text": "hi"},
        {"text": "hi"},
    ],
)
def test_invalid_body_returns_422(client, tickets, body):
    assert _post(client, body=body).status_code == 422
    assert tickets.tickets == {}


def test_unexpected_error_returns_500_without_details(client, classifier):
    classifier.error = RuntimeError(f"db password=hunter2 while handling {SECRET_TEXT}")

    resp = _post(client)

    assert resp.status_code == 500
    assert resp.json() == {"detail": "internal error"}
    UUID(resp.headers["X-Trace-Id"])


def test_no_recorded_event_contains_the_text(client, classifier, events):
    _post(client, key="ok")
    _post(client, key="ok")  # duplicate replay
    classifier.error = ValueError(SECRET_TEXT)  # the exception message carries the text
    _post(client, key="bad")

    assert {e.step for e in events.events} >= {"claimed", "ticket_created", "duplicate", "failed"}
    for event in events.events:
        assert SECRET_TEXT not in repr(event)
        assert "4111" not in repr(event)


# --- GET /events


@pytest.mark.parametrize(
    "params",
    [{}, {"trace_id": str(uuid4()), "idempotency_key": "k"}, {"trace_id": "nope"}],
)
def test_events_requires_exactly_one_valid_filter(client, params):
    assert client.get("/events", params=params).status_code == 422
