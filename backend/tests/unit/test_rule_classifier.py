import pytest

from app.adapters.outbound.rule_classifier import RuleClassifier
from app.domain.models import Category


@pytest.fixture(scope="module")
def classifier():
    return RuleClassifier()


@pytest.mark.parametrize(
    "text",
    [
        "I was charged twice this month",
        "Please send me the invoice for October",
        "Quiero un reembolso de mi suscripción",
        "La factura tiene un monto incorrecto",
    ],
)
def test_billing(classifier, text):
    c = classifier.classify(text)
    assert c.category is Category.BILLING
    assert c.needs_review is False


@pytest.mark.parametrize(
    "text",
    [
        "The app crashes when I open settings",
        "Export is broken since yesterday",
        "La aplicación no funciona en Android",
        "Hay una falla al guardar el formulario",
    ],
)
def test_bug(classifier, text):
    c = classifier.classify(text)
    assert c.category is Category.BUG
    assert c.needs_review is False


@pytest.mark.parametrize(
    "text",
    [
        "I forgot my password",
        "I'm locked out and can't sign in",
        "No puedo iniciar sesión",
        "Olvidé mi contraseña",
    ],
)
def test_account(classifier, text):
    c = classifier.classify(text)
    assert c.category is Category.ACCOUNT
    assert c.needs_review is False


@pytest.mark.parametrize(
    ("text", "urgent"),
    [
        ("URGENT: the app crashes on start", True),
        ("Es urgente, no funciona el checkout", True),
        ("Necesito esto urgentemente, la factura está mal", True),
        ("The app crashes on start", False),
    ],
)
def test_urgency(classifier, text, urgent):
    assert classifier.classify(text).urgent is urgent


@pytest.mark.parametrize("text", ["Hello, nice product!", "¿Tienen oficinas en Rosario?", ""])
def test_no_match_is_other_and_needs_review(classifier, text):
    c = classifier.classify(text)
    assert c.category is Category.OTHER
    assert c.needs_review is True
    assert c.urgent is False


def test_tie_between_categories_needs_review(classifier):
    c = classifier.classify("refund my payment, and the app crashes with an error")
    assert c.category is Category.BILLING  # 2 billing vs 2 bug: billing wins the tie-break
    assert c.needs_review is True
