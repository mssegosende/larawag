"""HTTP adapter: POST /messages and GET /events."""

import hashlib
import logging
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.application.intake import IntakeMessage
from app.application.ports import EventReader
from app.domain.errors import AlreadyProcessing
from app.domain.models import IncomingMessage

logger = logging.getLogger("larawag.http")

router = APIRouter()

# Only these detail keys are exposed by GET /events; anything else that could
# ever carry free text stays in the database.
_PUBLIC_DETAIL_KEYS = ("category", "ticket_id", "error")


# --- Errors


async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    """422 with field locations and messages only. FastAPI's default also echoes each
    rejected input value (and the parser's ctx), which can be the message text."""
    errors = [{"loc": list(err["loc"]), "msg": err["msg"]} for err in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": errors})


# --- Dependencies: main.py puts the real objects on app.state; tests override these.


def get_intake(request: Request) -> IntakeMessage:
    return request.app.state.intake


def get_event_reader(request: Request) -> EventReader:
    return request.app.state.event_reader


# --- Schemas


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=4000)


class MessageOut(BaseModel):
    ticket_id: int
    category: str
    urgent: bool
    needs_review: bool


class EventOut(BaseModel):
    trace_id: UUID
    idempotency_key: str | None
    n8n_execution_id: str | None
    step: str
    status: str
    detail: dict[str, str | int] | None
    created_at: datetime


# --- Routes


@router.post(
    "/messages",
    response_model=MessageOut,
    responses={409: {"description": "Already processing"}, 500: {"description": "Internal error"}},
)
async def post_message(
    body: MessageIn,
    request: Request,
    intake: Annotated[IntakeMessage, Depends(get_intake)],
    # 255 keeps client keys well inside the Postgres btree index limit.
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", max_length=255)
    ] = None,
    n8n_execution_id: Annotated[
        str | None, Header(alias="X-N8N-Execution-Id", max_length=255)
    ] = None,
):
    trace_id: UUID = request.state.trace_id
    # No key (or an empty one): the same raw body always maps to the same key.
    key = idempotency_key or hashlib.sha256(await request.body()).hexdigest()
    msg = IncomingMessage(
        idempotency_key=key,
        trace_id=trace_id,
        text=body.text,
        n8n_execution_id=n8n_execution_id,
    )

    try:
        # execute() is blocking (psycopg, classifier): keep it off the event loop.
        return await run_in_threadpool(intake.execute, msg)
    except AlreadyProcessing:
        return JSONResponse(status_code=409, content={"detail": "already processing"})
    except Exception as exc:
        # Type name only: exception messages may carry the text or connection details.
        logger.error("POST /messages failed trace_id=%s error=%s", trace_id, type(exc).__name__)
        return JSONResponse(status_code=500, content={"detail": "internal error"})


@router.get("/events", response_model=list[EventOut])
def get_events(
    reader: Annotated[EventReader, Depends(get_event_reader)],
    trace_id: UUID | None = None,
    idempotency_key: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
) -> list[dict]:
    if (trace_id is None) == (idempotency_key is None):
        raise HTTPException(
            status_code=422, detail="provide exactly one of trace_id or idempotency_key"
        )
    rows = reader.list_events(trace_id=trace_id, idempotency_key=idempotency_key)
    return [{**row, "detail": _public_detail(row["detail"])} for row in rows]


def _public_detail(detail: dict | None) -> dict | None:
    if not detail:
        return None
    return {k: detail[k] for k in _PUBLIC_DETAIL_KEYS if k in detail} or None
