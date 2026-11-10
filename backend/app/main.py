"""Composition root: wires the adapters into the use case and builds the FastAPI app."""

import logging
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg_pool import ConnectionPool

from app.adapters.inbound.http import router, validation_error_handler
from app.adapters.inbound.security_headers import SecurityHeadersMiddleware
from app.adapters.inbound.signature import SignedRequestMiddleware
from app.adapters.inbound.tracing import TraceIdMiddleware
from app.adapters.outbound.db import pool
from app.adapters.outbound.postgres_events import PostgresEventLog
from app.adapters.outbound.postgres_idempotency import PostgresIdempotencyStore
from app.adapters.outbound.postgres_tickets import PostgresTicketRepository
from app.adapters.outbound.rule_classifier import RuleClassifier
from app.application.intake import IntakeMessage
from app.config import settings

logger = logging.getLogger("larawag")


def _configure_event_logging() -> None:
    """Event lines are already JSON: write them to stdout as-is, one per line."""
    events_logger = logging.getLogger("larawag.events")
    if events_logger.handlers:  # uvicorn --reload re-imports this module
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(message)s"))
    events_logger.addHandler(handler)
    events_logger.setLevel(logging.INFO)
    events_logger.propagate = False


def build_intake(pool: ConnectionPool) -> IntakeMessage:
    return IntakeMessage(
        store=PostgresIdempotencyStore(pool),
        tickets=PostgresTicketRepository(pool),
        classifier=RuleClassifier(),
        events=PostgresEventLog(pool),
    )


@asynccontextmanager
async def lifespan(_: FastAPI):
    # wait=False: the API starts even if the DB is down; /health reports it.
    pool.open(wait=False)
    try:
        yield
    finally:
        pool.close()


_configure_event_logging()

app = FastAPI(title="Larawag", lifespan=lifespan)
# The last one added runs first: security headers wrap everything, the trace id
# is set before the signature check, so 401/413 responses carry both.
app.add_middleware(
    SignedRequestMiddleware,
    secret=settings.hmac_secret.get_secret_value().encode(),
    paths={"/messages", "/events"},
)
app.add_middleware(TraceIdMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_exception_handler(RequestValidationError, validation_error_handler)
app.include_router(router)

# Read by the get_intake / get_event_reader dependencies; nothing connects
# until the lifespan opens the pool.
app.state.intake = build_intake(pool)
app.state.event_reader = PostgresEventLog(pool)


@app.get("/health")
def health() -> JSONResponse:
    try:
        with pool.connection(timeout=3) as conn:
            conn.execute("SELECT 1")
    except Exception as exc:
        # Log only the exception type server-side; never return details.
        logger.warning("health check failed: database unreachable (%s)", type(exc).__name__)
        return JSONResponse(status_code=503, content={"status": "error", "db": "down"})
    return JSONResponse(status_code=200, content={"status": "ok", "db": "ok"})
