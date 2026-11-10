"""Core domain types. Pure Python: no framework, database or LLM imports."""

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class Category(StrEnum):
    BILLING = "billing"
    BUG = "bug"
    ACCOUNT = "account"
    OTHER = "other"


@dataclass(frozen=True)
class IncomingMessage:
    idempotency_key: str
    trace_id: UUID
    text: str
    n8n_execution_id: str | None = None


@dataclass(frozen=True)
class Classification:
    category: Category
    urgent: bool
    needs_review: bool = False


@dataclass(frozen=True)
class Ticket:
    id: int
    idempotency_key: str
    trace_id: UUID
    category: Category
    urgent: bool
    needs_review: bool
