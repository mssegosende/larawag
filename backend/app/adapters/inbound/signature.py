"""HMAC request signing: body size limit and signature check on the raw bytes, before any parsing.

A client signs every request to a protected path:

    X-Timestamp: <unix seconds>
    X-Signature: hex(HMAC-SHA256(secret, signed_payload))

    signed_payload = f"{timestamp}\\n{METHOD}\\n{path_with_query}\\n{idempotency_key}\\n".encode()
                     + raw_body

path_with_query is the path and query exactly as sent on the wire (percent-encoded,
"?query" only when there is one). idempotency_key is the Idempotency-Key header, or ""
when it is absent. GET requests sign an empty body.
"""

import hashlib
import hmac
import re
import time
from collections.abc import Collection

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY_BYTES = 64 * 1024
MAX_SKEW_SECONDS = 300

TIMESTAMP_HEADER = "X-Timestamp"
SIGNATURE_HEADER = "X-Signature"
IDEMPOTENCY_KEY_HEADER = "Idempotency-Key"

# ASCII digits only: int() alone would also accept "+1", " 1", "1_0" and non-ASCII digits.
_TIMESTAMP_RE = re.compile(r"[0-9]{1,15}")


def verify_signature(
    raw_body: bytes,
    timestamp: str | None,
    signature: str | None,
    secret: bytes,
    *,
    method: str,
    path_with_query: str,
    idempotency_key: str | None,
    now: float | None = None,
) -> bool:
    """True only for an integer timestamp within MAX_SKEW_SECONDS of now and a matching HMAC
    over the timestamp, method, path with query, Idempotency-Key and raw body."""
    if not timestamp or not signature or not _TIMESTAMP_RE.fullmatch(timestamp):
        return False
    current = time.time() if now is None else now
    if abs(current - int(timestamp)) > MAX_SKEW_SECONDS:
        return False
    payload = (
        f"{timestamp}\n{method.upper()}\n{path_with_query}\n{idempotency_key or ''}\n".encode()
        + raw_body
    )
    expected = hmac.new(secret, payload, hashlib.sha256).hexdigest()
    # Compare bytes: compare_digest raises TypeError on non-ASCII str.
    return hmac.compare_digest(expected.encode(), signature.encode())


class SignedRequestMiddleware:
    """Pure ASGI middleware for the protected paths: 413 if the body is too big, then 401 if the
    signature is wrong, and only then hands the buffered body on to be parsed."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        secret: bytes,
        paths: Collection[str],
        max_body_bytes: int = MAX_BODY_BYTES,
    ) -> None:
        self.app = app
        self._secret = secret
        self._paths = frozenset(paths)
        self._max = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] not in self._paths:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        if self._declared_too_large(headers.get("content-length")):
            await _too_large(scope, receive, send)
            return

        # Content-Length can be absent (chunked) or wrong: count what actually arrives.
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self._max:
                await _too_large(scope, receive, send)
                return
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)

        if not verify_signature(
            body,
            headers.get(TIMESTAMP_HEADER),
            headers.get(SIGNATURE_HEADER),
            self._secret,
            method=scope["method"],
            path_with_query=_path_with_query(scope),
            idempotency_key=headers.get(IDEMPOTENCY_KEY_HEADER),
        ):
            # One generic body for every failure: never say which check failed.
            await JSONResponse({"detail": "unauthorized"}, status_code=401)(scope, receive, send)
            return

        replayed = False

        async def replay_body() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay_body, send)

    def _declared_too_large(self, content_length: str | None) -> bool:
        try:
            return content_length is not None and int(content_length) > self._max
        except ValueError:
            return False  # the byte count below still applies


def _path_with_query(scope: Scope) -> str:
    """Path and query as the client sent them: raw_path is still percent-encoded, unlike
    scope["path"]. latin-1 maps every byte to one character, so nothing is lost."""
    raw_path = scope.get("raw_path") or scope["path"].encode()
    path = raw_path.decode("latin-1")
    query = scope.get("query_string", b"").decode("latin-1")
    return f"{path}?{query}" if query else path


async def _too_large(scope: Scope, receive: Receive, send: Send) -> None:
    await JSONResponse({"detail": "request body too large"}, status_code=413)(scope, receive, send)
