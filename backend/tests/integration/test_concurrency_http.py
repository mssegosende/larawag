"""Concurrency over real HTTP: many signed requests hit the running api at the same moment.

Runs inside the api container against uvicorn on localhost:8000, so the whole path is
exercised: signature middleware, thread pool, the app's own connection pool and Postgres.
"""

import asyncio
from collections import Counter
from uuid import uuid4

import httpx
import pytest

from tests.signing import signed_json

pytestmark = pytest.mark.concurrency

N = 50
TEXT = "urgent: I was charged twice on my invoice"


def _body(key: str) -> tuple[bytes, dict[str, str]]:
    return signed_json({"user_id": "u-1", "text": TEXT}, idempotency_key=key)


async def _post_at_once(api_url: str, requests: list[tuple[bytes, dict[str, str]]]):
    """POST every (raw body, headers) pair concurrently, released together by one barrier."""
    start = asyncio.Event()
    limits = httpx.Limits(max_connections=len(requests))
    async with httpx.AsyncClient(base_url=api_url, timeout=60, limits=limits) as client:

        async def send(raw: bytes, headers: dict[str, str]) -> httpx.Response:
            await start.wait()
            return await client.post("/messages", content=raw, headers=headers)

        tasks = [asyncio.create_task(send(raw, headers)) for raw, headers in requests]
        await asyncio.sleep(0)  # every task runs up to the barrier
        start.set()
        return await asyncio.gather(*tasks)


def _ticket_count(pool, keys: list[str]) -> int:
    with pool.connection() as conn:
        (count,) = conn.execute(
            "SELECT count(*) FROM tickets WHERE idempotency_key = ANY(%s)", (keys,)
        ).fetchone()
    return count


def test_same_key_at_once_creates_exactly_one_ticket(api_url, pool):
    key = f"test-{uuid4()}"
    # Signed once and sent 50 times: the requests are byte-for-byte identical.
    request = _body(key)

    responses = asyncio.run(_post_at_once(api_url, [request] * N))

    statuses = Counter(r.status_code for r in responses)
    assert set(statuses) <= {200, 409}, f"unexpected statuses: {dict(statuses)}"
    ticket_ids = {r.json()["ticket_id"] for r in responses if r.status_code == 200}
    assert len(ticket_ids) == 1, f"200s disagree on ticket_id: {sorted(ticket_ids)}"
    assert all(
        r.json() == {"detail": "already processing"} for r in responses if r.status_code == 409
    )
    assert _ticket_count(pool, [key]) == 1


def test_different_keys_at_once_create_one_ticket_each(api_url, pool):
    keys = [f"test-{uuid4()}" for _ in range(N)]

    responses = asyncio.run(_post_at_once(api_url, [_body(k) for k in keys]))

    statuses = Counter(r.status_code for r in responses)
    assert statuses == {200: N}, f"unexpected statuses: {dict(statuses)}"
    assert len({r.json()["ticket_id"] for r in responses}) == N
    assert _ticket_count(pool, keys) == N


def test_exact_replay_returns_same_ticket_without_new_row(api, pool):
    key = f"test-{uuid4()}"
    raw, headers = _body(key)

    first = api.post("/messages", content=raw, headers=headers)
    # Same bytes, same timestamp and signature: a captured request sent again.
    replay = api.post("/messages", content=raw, headers=headers)

    assert first.status_code == replay.status_code == 200
    assert replay.json() == first.json()
    assert _ticket_count(pool, [key]) == 1
