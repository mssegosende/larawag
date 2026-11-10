"""Trace id middleware: every request gets a trace_id, echoed in the X-Trace-Id header."""

from uuid import UUID, uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

TRACE_HEADER = "X-Trace-Id"


def _parse_trace_id(value: str | None) -> UUID:
    """Reuse the caller's trace id if it is a valid UUID; otherwise start a new trace."""
    if value:
        try:
            return UUID(value)
        except ValueError:
            pass
    return uuid4()


class TraceIdMiddleware:
    """Pure ASGI middleware: sets request.state.trace_id and adds X-Trace-Id to the response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        trace_id = _parse_trace_id(Headers(scope=scope).get(TRACE_HEADER))
        # request.state is backed by scope["state"].
        scope.setdefault("state", {})["trace_id"] = trace_id

        async def send_with_trace_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[TRACE_HEADER] = str(trace_id)
            await send(message)

        await self.app(scope, receive, send_with_trace_id)
