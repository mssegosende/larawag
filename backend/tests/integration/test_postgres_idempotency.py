"""Integration tests against the real Postgres from the running compose stack.

Run inside the api container, where DATABASE_URL points at the stack's database.
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest

from app.adapters.outbound.postgres_idempotency import PostgresIdempotencyStore
from app.adapters.outbound.postgres_tickets import PostgresTicketRepository
from app.application.ports import ClaimResult
from app.domain.models import Category, Classification, IncomingMessage

pytestmark = pytest.mark.integration


@pytest.fixture
def store(pool):
    return PostgresIdempotencyStore(pool)


@pytest.fixture
def key():
    return f"test-{uuid4()}"


def test_new_key_is_claimed(store, key):
    assert store.claim(key, uuid4()) == (ClaimResult.CLAIMED, None)


def test_second_claim_is_in_progress(store, key):
    store.claim(key, uuid4())
    assert store.claim(key, uuid4()) == (ClaimResult.IN_PROGRESS, None)


def test_after_complete_is_done_with_result(store, key):
    store.claim(key, uuid4())
    result = {"ticket_id": 42, "category": "bug", "urgent": True, "needs_review": False}
    store.complete(key, result)

    assert store.claim(key, uuid4()) == (ClaimResult.DONE, result)


def test_after_fail_can_be_claimed_again(store, key):
    store.claim(key, uuid4())
    store.fail(key)

    assert store.claim(key, uuid4()) == (ClaimResult.CLAIMED, None)


def test_expired_lease_can_be_claimed_again(pool, store, key):
    store.claim(key, uuid4())
    with pool.connection() as conn:
        conn.execute(
            "UPDATE idempotency_keys SET locked_until = now() - interval '1 second' WHERE key = %s",
            (key,),
        )

    new_trace = uuid4()
    assert store.claim(key, new_trace) == (ClaimResult.CLAIMED, None)
    with pool.connection() as conn:
        row = conn.execute(
            "SELECT trace_id, locked_until > now() FROM idempotency_keys WHERE key = %s",
            (key,),
        ).fetchone()
    assert row == (new_trace, True)


def test_concurrent_claims_have_exactly_one_winner(store, key):
    threads = 50
    barrier = Barrier(threads)

    def claim(_):
        barrier.wait()
        return store.claim(key, uuid4())[0]

    with ThreadPoolExecutor(max_workers=threads) as ex:
        results = list(ex.map(claim, range(threads)))

    assert results.count(ClaimResult.CLAIMED) == 1
    assert results.count(ClaimResult.IN_PROGRESS) == threads - 1


def test_ticket_create_twice_with_same_key_returns_same_id(pool, store, key):
    store.claim(key, uuid4())  # tickets.idempotency_key references idempotency_keys
    repo = PostgresTicketRepository(pool)
    msg = IncomingMessage(idempotency_key=key, trace_id=uuid4(), text="app crashes")
    c = Classification(category=Category.BUG, urgent=True)

    first = repo.create(msg, c)
    second = repo.create(msg, c)

    assert second.id == first.id
    assert second == first
    with pool.connection() as conn:
        (count,) = conn.execute(
            "SELECT count(*) FROM tickets WHERE idempotency_key = %s", (key,)
        ).fetchone()
    assert count == 1
