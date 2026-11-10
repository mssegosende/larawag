"""verify_signature on its own: the replay window edges, what is signed, and malformed input."""

import pytest

from app.adapters.inbound.signature import verify_signature
from tests.signing import sign

SECRET = b"unit-test-secret"
NOW = 1_700_000_000
BODY = b'{"user_id": "u-1", "text": "hi"}'
REQUEST = {"method": "POST", "path_with_query": "/messages", "idempotency_key": "k-1"}


def _signature(timestamp, body=BODY, **request):
    req = {**REQUEST, **request}
    return sign(
        req["method"],
        req["path_with_query"],
        body,
        idempotency_key=req["idempotency_key"],
        secret=SECRET,
        timestamp=timestamp,
    )["X-Signature"]


def _verify(timestamp, signature=None, body=BODY, now=NOW, **request):
    if signature is None:
        signature = _signature(timestamp, body)
    return verify_signature(
        body, str(timestamp), signature, SECRET, now=now, **{**REQUEST, **request}
    )


@pytest.mark.parametrize("offset", [-300, 0, 300])
def test_accepts_timestamps_within_300_seconds(offset):
    assert _verify(NOW + offset)


@pytest.mark.parametrize("offset", [-301, 301])
def test_rejects_timestamps_past_300_seconds(offset):
    assert not _verify(NOW + offset)


def test_empty_body_signature_is_valid_for_an_empty_body():
    assert _verify(NOW, body=b"")


@pytest.mark.parametrize(
    "changed",
    [
        {"method": "PUT"},
        {"path_with_query": "/events"},
        {"path_with_query": "/messages?a=1"},
        {"idempotency_key": "k-2"},
        {"idempotency_key": None},
    ],
)
def test_signature_covers_method_path_query_and_idempotency_key(changed):
    signature = _signature(NOW)

    assert not _verify(NOW, signature=signature, **changed)


def test_absent_and_empty_idempotency_key_sign_the_same():
    signature = _signature(NOW, idempotency_key=None)

    assert _verify(NOW, signature=signature, idempotency_key="")


@pytest.mark.parametrize("signature", ["", "é" * 64, "0" * 64, "zz"])
def test_malformed_signature_is_rejected_without_raising(signature):
    assert not _verify(NOW, signature=signature)


@pytest.mark.parametrize("timestamp", [None, "", "1٧00000000", "1_700_000_000", "-1"])
def test_malformed_timestamp_is_rejected(timestamp):
    assert not verify_signature(BODY, timestamp, "0" * 64, SECRET, now=NOW, **REQUEST)
