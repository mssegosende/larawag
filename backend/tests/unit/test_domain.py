import dataclasses
from uuid import uuid4

import pytest

from app.domain.models import Category, Classification, IncomingMessage, Ticket


@pytest.mark.parametrize(
    ("instance", "field"),
    [
        (IncomingMessage(idempotency_key="k1", trace_id=uuid4(), text="hi"), "text"),
        (Classification(category=Category.BUG, urgent=True), "urgent"),
        (
            Ticket(
                id=1,
                idempotency_key="k1",
                trace_id=uuid4(),
                category=Category.BILLING,
                urgent=False,
                needs_review=False,
            ),
            "category",
        ),
    ],
    ids=["IncomingMessage", "Classification", "Ticket"],
)
def test_models_are_frozen(instance, field):
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(instance, field, "changed")


def test_category_accepts_known_values():
    assert Category("billing") is Category.BILLING
    assert Category("bug") is Category.BUG
    assert Category("account") is Category.ACCOUNT
    assert Category("other") is Category.OTHER


@pytest.mark.parametrize("value", ["refund", "", "BILLING"])
def test_category_rejects_unknown_values(value):
    with pytest.raises(ValueError):
        Category(value)


def test_classification_needs_review_defaults_to_false():
    assert Classification(category=Category.OTHER, urgent=False).needs_review is False
