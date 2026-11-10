"""Signs test requests the way a real client must.

Re-implemented here on purpose, not imported from app.adapters.inbound.signature,
so a bug in the server's HMAC can't make the tests agree with it.
"""

import hashlib
import hmac
import json
import time

import httpx

from app.config import settings


def sign(
    method: str,
    path_with_query: str,
    body: bytes = b"",
    *,
    idempotency_key: str | None = None,
    secret: bytes | None = None,
    timestamp: int | str | None = None,
) -> dict[str, str]:
    """X-Timestamp / X-Signature headers, plus Idempotency-Key when one is given."""
    if secret is None:
        secret = settings.hmac_secret.get_secret_value().encode()
    ts = str(int(time.time()) if timestamp is None else timestamp)
    payload = (
        f"{ts}\n{method}\n{path_with_query}\n{idempotency_key or ''}\n".encode() + body
    )
    headers = {
        "X-Timestamp": ts,
        "X-Signature": hmac.new(secret, payload, hashlib.sha256).hexdigest(),
    }
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def signed_json(
    body: dict, *, path: str = "/messages", idempotency_key: str | None = None
) -> tuple[bytes, dict[str, str]]:
    """The exact bytes to POST and their headers: sign what goes on the wire, not a dict."""
    raw = json.dumps(body).encode()
    headers = sign("POST", path, raw, idempotency_key=idempotency_key)
    return raw, {"Content-Type": "application/json", **headers}


def signed_get(path: str, params: dict | None = None) -> tuple[str, dict[str, str]]:
    """The URL to GET (path plus encoded query, as httpx sends it) and its headers."""
    url = httpx.URL(path, params=params).raw_path.decode()
    return url, sign("GET", url)
