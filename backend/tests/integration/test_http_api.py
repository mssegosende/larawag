"""End-to-end HTTP tests: real adapters and real Postgres, wired by main.build_intake."""

from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.adapters.inbound.http import get_event_reader, get_intake
from app.adapters.outbound.postgres_events import PostgresEventLog
from app.main import app, build_intake
from tests.signing import signed_get, signed_json

pytestmark = pytest.mark.integration

TEXT = "urgent: I was charged twice on my invoice"


@pytest.fixture
def client(pool):
    # Same wiring as production, but on the test pool: the app's own pool is
    # opened by the lifespan, which these tests don't run.
    intake = build_intake(pool)
    reader = PostgresEventLog(pool)
    app.dependency_overrides[get_intake] = lambda: intake
    app.dependency_overrides[get_event_reader] = lambda: reader
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def key():
    return f"test-{uuid4()}"


def _post(client, key):
    raw, headers = signed_json({"user_id": "u-1", "text": TEXT}, idempotency_key=key)
    return client.post(
        "/messages", content=raw, headers={**headers, "X-N8N-Execution-Id": "exec-42"}
    )


def _get_events(client, **params):
    url, headers = signed_get("/events", params)
    return client.get(url, headers=headers)


def test_same_key_twice_creates_one_ticket(client, pool, key):
    first = _post(client, key)
    second = _post(client, key)

    assert first.status_code == second.status_code == 200
    assert second.json() == first.json()
    with pool.connection() as conn:
        (count,) = conn.execute(
            "SELECT count(*) FROM tickets WHERE idempotency_key = %s", (key,)
        ).fetchone()
    assert count == 1


def test_events_by_key_show_both_attempts_in_order(client, key):
    first = _post(client, key)
    second = _post(client, key)
    first_trace = first.headers["X-Trace-Id"]
    second_trace = second.headers["X-Trace-Id"]
    assert first_trace != second_trace

    resp = _get_events(client, idempotency_key=key)

    assert resp.status_code == 200
    events = resp.json()
    assert [(e["step"], e["status"], e["trace_id"]) for e in events] == [
        ("claimed", "ok", first_trace),
        ("classified", "ok", first_trace),
        ("ticket_created", "ok", first_trace),
        ("duplicate", "ok", second_trace),
    ]
    assert all(e["n8n_execution_id"] == "exec-42" for e in events)
    assert events[1]["detail"] == {"category": "billing"}
    assert events[2]["detail"] == {"ticket_id": first.json()["ticket_id"]}
    assert TEXT not in resp.text


def test_events_by_trace_id_return_only_that_request(client, key):
    _post(client, key)
    second = _post(client, key)

    resp = _get_events(client, trace_id=second.headers["X-Trace-Id"])

    assert resp.status_code == 200
    assert [e["step"] for e in resp.json()] == ["duplicate"]
    assert UUID(resp.json()[0]["trace_id"]) == UUID(second.headers["X-Trace-Id"])
