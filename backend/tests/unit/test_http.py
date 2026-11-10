"""HTTP adapter tests: the real app and middleware, with the use case built on in-memory fakes."""

import hashlib
import json
import time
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
from tests.signing import sign, signed_get, signed_json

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
    raw, signed = signed_json(body, idempotency_key=key)
    return client.post("/messages", content=raw, headers={**signed, **headers})


def _get_events(client, params):
    url, headers = signed_get("/events", params)
    return client.get(url, headers=headers)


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
    resp = _post(client, body={"user_id": "u-1"})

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
    raw, headers = signed_json(BODY)

    first = client.post("/messages", content=raw, headers=headers)
    second = client.post("/messages", content=raw, headers=headers)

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
    assert _get_events(client, params).status_code == 422


# --- Signature


RAW = json.dumps(BODY).encode()
KEY = "key-1"
UNAUTHORIZED = {"detail": "unauthorized"}


def _sign_post(raw, **kwargs):
    """Signed for exactly what _post_raw sends: POST /messages with Idempotency-Key: KEY."""
    return sign("POST", "/messages", raw, idempotency_key=KEY, **kwargs)


def _post_raw(client, raw, headers):
    return client.post(
        "/messages",
        content=raw,
        headers={"Content-Type": "application/json", "Idempotency-Key": KEY, **headers},
    )


def _assert_rejected(resp, status, tickets, classifier, events):
    assert resp.status_code == status
    assert tickets.tickets == {}
    assert classifier.calls == []
    assert events.events == []


def test_valid_signature_returns_200(client):
    assert _post_raw(client, RAW, _sign_post(RAW)).status_code == 200
    assert _get_events(client, {"trace_id": str(uuid4())}).status_code == 200


def _wrong_secret():
    return RAW, _sign_post(RAW, secret=b"not-the-real-secret")


def _one_changed_byte():
    tampered = RAW.replace(b'"u-1"', b'"u-2"')
    assert len(tampered) == len(RAW) and sum(a != b for a, b in zip(tampered, RAW)) == 1
    return tampered, _sign_post(RAW)


def _six_minutes_old():
    return RAW, _sign_post(RAW, timestamp=int(time.time()) - 360)


def _six_minutes_ahead():
    return RAW, _sign_post(RAW, timestamp=int(time.time()) + 360)


def _no_headers():
    return RAW, {}


def _only_timestamp():
    return RAW, {"X-Timestamp": _sign_post(RAW)["X-Timestamp"]}


def _only_signature():
    return RAW, {"X-Signature": _sign_post(RAW)["X-Signature"]}


def _different_idempotency_key():
    return RAW, {**_sign_post(RAW), "Idempotency-Key": "key-2"}


def _signed_without_idempotency_key():
    # Sent with Idempotency-Key: KEY (see _post_raw), signed as if there were none.
    return RAW, sign("POST", "/messages", RAW)


def _different_path():
    return RAW, sign("POST", "/events", RAW, idempotency_key=KEY)


def _different_query():
    return RAW, sign("POST", "/messages?debug=1", RAW, idempotency_key=KEY)


def _different_method():
    return RAW, sign("PUT", "/messages", RAW, idempotency_key=KEY)


@pytest.mark.parametrize(
    "make",
    [
        _wrong_secret,
        _one_changed_byte,
        _six_minutes_old,
        _six_minutes_ahead,
        _no_headers,
        _only_timestamp,
        _only_signature,
        _different_idempotency_key,
        _signed_without_idempotency_key,
        _different_path,
        _different_query,
        _different_method,
    ],
)
def test_bad_signature_returns_401_with_generic_body(client, tickets, classifier, events, make):
    raw, headers = make()

    resp = _post_raw(client, raw, headers)

    _assert_rejected(resp, 401, tickets, classifier, events)
    assert resp.json() == UNAUTHORIZED
    UUID(resp.headers["X-Trace-Id"])


@pytest.mark.parametrize("timestamp", ["abc", "{now}.0", "+{now}", "{now}abc"])
def test_non_integer_timestamp_returns_401(client, tickets, classifier, events, timestamp):
    # Signed with that exact string, so only the integer check can reject it.
    ts = timestamp.format(now=int(time.time()))

    resp = _post_raw(client, RAW, _sign_post(RAW, timestamp=ts))

    _assert_rejected(resp, 401, tickets, classifier, events)
    assert resp.json() == UNAUTHORIZED


def test_get_events_without_signature_returns_401(client):
    resp = client.get("/events", params={"trace_id": str(uuid4())})

    assert resp.status_code == 401
    assert resp.json() == UNAUTHORIZED


def test_get_events_signature_covers_an_empty_body(client):
    url, _ = signed_get("/events", {"trace_id": str(uuid4())})
    headers = sign("GET", url, b"{}")  # signed over a body GET doesn't send

    assert client.get(url, headers=headers).status_code == 401


def test_get_events_signature_does_not_cover_another_query(client):
    _, headers = signed_get("/events", {"trace_id": str(uuid4())})
    other_url, _ = signed_get("/events", {"trace_id": str(uuid4())})

    resp = client.get(other_url, headers=headers)

    assert resp.status_code == 401
    assert resp.json() == UNAUTHORIZED


def test_get_signature_does_not_cover_post_to_same_path(client, tickets):
    # A signed GET /messages (empty body) must not authorize an empty POST /messages.
    resp = _post_raw(client, b"", sign("GET", "/messages", idempotency_key=KEY))

    assert resp.status_code == 401
    assert tickets.tickets == {}


# --- Body size limit


def _body_of_size(size: int) -> bytes:
    raw = json.dumps({"user_id": "u-1", "text": ""}).encode()
    return json.dumps({"user_id": "u-1", "text": "x" * (size - len(raw))}).encode()


@pytest.mark.parametrize("signed", [True, False])
def test_65kb_body_returns_413_before_the_signature_check(
    client, tickets, classifier, events, signed
):
    raw = _body_of_size(65 * 1024)

    resp = _post_raw(client, raw, _sign_post(raw) if signed else {})

    _assert_rejected(resp, 413, tickets, classifier, events)
    assert resp.json() == {"detail": "request body too large"}


def test_64kb_body_passes_the_size_check(client):
    raw = _body_of_size(64 * 1024)
    assert len(raw) == 64 * 1024

    resp = _post_raw(client, raw, _sign_post(raw))

    assert resp.status_code == 422  # text is over max_length: rejected by validation, not size


def test_max_length_text_fits_even_when_fully_escaped(client):
    # 4,000 emoji: valid for Pydantic, 12 bytes each as \uXXXX\uXXXX in ASCII-only JSON.
    raw = json.dumps({"user_id": "u-1", "text": "\U0001F600" * 4000}).encode()
    assert len(raw) > 16 * 1024

    assert _post_raw(client, raw, _sign_post(raw)).status_code == 200


# --- Validation errors


@pytest.mark.parametrize(
    "body",
    [
        {"user_id": "u-1", "text": SECRET_TEXT * 100},  # over max_length
        {"user_id": SECRET_TEXT * 2, "text": "hi"},  # user_id over max_length
        {"user_id": [SECRET_TEXT], "text": "hi"},  # wrong type
        {"user_id": "u-1", "text": "hi", "note": SECRET_TEXT},  # extra field
    ],
)
def test_422_does_not_echo_the_submitted_values(client, body):
    resp = _post(client, body=body)

    assert resp.status_code == 422
    assert SECRET_TEXT not in resp.text
    assert "4111" not in resp.text
    for error in resp.json()["detail"]:
        assert set(error) == {"loc", "msg"}


def test_422_on_malformed_json_does_not_echo_it(client):
    raw = ('{"user_id": "u-1", "text": "' + SECRET_TEXT).encode()  # unterminated

    resp = _post_raw(client, raw, _sign_post(raw))

    assert resp.status_code == 422
    assert "4111" not in resp.text


# --- Security headers

EXPECTED_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


@pytest.mark.parametrize(
    "send, status",
    [
        (lambda c: _post(c), 200),
        (lambda c: _get_events(c, {"trace_id": str(uuid4())}), 200),
        (lambda c: _post_raw(c, RAW, {}), 401),
        (lambda c: _post_raw(c, _body_of_size(65 * 1024), {}), 413),
        (lambda c: _post(c, body={"user_id": "u-1"}), 422),
        (lambda c: c.get("/no-such-path"), 404),
    ],
)
def test_security_headers_present(client, send, status):
    resp = send(client)

    assert resp.status_code == status
    for name, value in EXPECTED_SECURITY_HEADERS.items():
        assert resp.headers[name] == value


def test_security_headers_present_on_unhandled_500(client):
    class BrokenReader:
        def list_events(self, **_):
            raise RuntimeError("connection refused")

    app.dependency_overrides[get_event_reader] = BrokenReader
    raw_client = TestClient(app, raise_server_exceptions=False)

    url, headers = signed_get("/events", {"trace_id": str(uuid4())})
    resp = raw_client.get(url, headers=headers)

    assert resp.status_code == 500
    assert resp.json() == {"detail": "internal error"}
    for name, value in EXPECTED_SECURITY_HEADERS.items():
        assert resp.headers[name] == value
