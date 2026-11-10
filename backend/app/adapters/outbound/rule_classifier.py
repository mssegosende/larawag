"""Keyword-based Classifier (English and Spanish).

A Strategy for the Classifier port: deterministic and dependency-free, to be
swapped for an LLM-backed classifier later without touching the application.
"""

import re
import unicodedata

from app.domain.models import Category, Classification

# Patterns run against lowercased text with accents stripped ("facturación" -> "facturacion").
_RULES: dict[Category, re.Pattern[str]] = {
    Category.BILLING: re.compile(
        r"\b("
        r"invoices?|bill|billed|billing|charged?|charges|refunds?|payments?|paid|pay|"
        r"subscriptions?|pricing|price|receipt|"
        r"factura\w*|facturacion|cobr\w+|cargos?|reembols\w+|pagos?|pagar|pague|"
        r"suscripcion\w*|precios?|recibo"
        r")\b"
    ),
    Category.BUG: re.compile(
        r"\b("
        r"bugs?|errors?|crash\w*|broken|fails?|failing|failed|exceptions?|not working|"
        r"doesn'?t work|stopped working|"
        r"fall[oa]\w*|se cae|se colg\w+|roto|rota|no funciona|excepcion\w*|"
        r"dejo de funcionar"
        r")\b"
    ),
    Category.ACCOUNT: re.compile(
        r"\b("
        r"accounts?|log ?in|sign ?in|logins?|passwords?|usernames?|locked out|2fa|"
        r"profile|email address|"
        r"cuentas?|contrasenas?|clave|iniciar sesion|usuarios?|acceso|bloquead[oa]|"
        r"perfil"
        r")\b"
    ),
}

# Fixed tie-break order when several categories score the same.
_PRIORITY = (Category.BILLING, Category.ACCOUNT, Category.BUG)

_URGENT = re.compile(r"\b(urgent|urgently|urgente|urgentemente)\b")


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


class RuleClassifier:
    def classify(self, text: str) -> Classification:
        normalized = _normalize(text)
        urgent = _URGENT.search(normalized) is not None

        scores = {cat: len(_RULES[cat].findall(normalized)) for cat in _PRIORITY}
        best = max(scores.values())
        if best == 0:
            return Classification(category=Category.OTHER, urgent=urgent, needs_review=True)

        winners = [cat for cat in _PRIORITY if scores[cat] == best]
        # A tie between categories means the rules are not confident.
        return Classification(category=winners[0], urgent=urgent, needs_review=len(winners) > 1)
