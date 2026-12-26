"""Рахунки, категорії і розібрана операція."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

ACCOUNTS: dict[str, dict[str, str]] = {
    "personal_cash": {"scope": "personal", "kind": "cash", "title": "Особисті готівка"},
    "personal_bank": {"scope": "personal", "kind": "bank", "title": "Особисті картка"},
    "work_cash": {"scope": "work", "kind": "cash", "title": "Робочі готівка"},
    "work_bank": {"scope": "work", "kind": "bank", "title": "Робочі картка"},
}

# id -> (emoji, підпис)
CATEGORIES: dict[str, tuple[str, str]] = {
    "fuel": ("⛽", "Топливо"),
    "food": ("🍔", "Їжа"),
    "groceries": ("🛒", "Продукти"),
    "transport": ("🚌", "Транспорт"),
    "home": ("🏠", "Дім"),
    "health": ("💊", "Здоров'я"),
    "shopping": ("🛍", "Покупки"),
    "leisure": ("🎟", "Дозвілля"),
    "telecom": ("📱", "Зв'язок"),
    "parts": ("🔧", "Запчастини"),
    "ads": ("📣", "Реклама"),
    "tools": ("🛠", "Інструмент"),
    "rent": ("🔑", "Оренда"),
    "salary": ("💼", "Зарплата"),
    "logistics": ("📦", "Логістика"),
    "other": ("•", "Інше"),
}

TYPE_LABELS = {
    "expense": "Витрата",
    "income": "Дохід",
    "transfer": "Переказ",
    "opening": "Початковий залишок",
}


@dataclass
class ParsedOp:
    type: str
    amount_cents: int
    occurred_on: date | None = None
    category: str | None = None
    car: str | None = None
    account: str | None = None
    from_account: str | None = None
    to_account: str | None = None
    note: str | None = None
    confidence: float = 0.0
    raw_transcript: str = ""
    currency: str = "EUR"
    amount_count: int = 1
    source: str = "telegram"
    parser_version: str = "finance-nlp-v1"
    review_flags: list[str] = field(default_factory=list)

    def to_db(self) -> dict:
        if self.occurred_on is None:
            raise ValueError("немає дати операції")
        return {
            "occurred_on": self.occurred_on.isoformat(),
            "type": self.type,
            "amount_cents": int(self.amount_cents),
            "category": self.category,
            "car": self.car,
            "account": self.account,
            "from_account": self.from_account,
            "to_account": self.to_account,
            "note": self.note,
            "raw_transcript": self.raw_transcript,
            "confidence": float(self.confidence),
            "needs_review": bool(needs_review(self)),
            "review_flags": list(review_flags(self)),
            "source": self.source,
            "parser_version": self.parser_version,
        }


def problems(op: ParsedOp) -> list[str]:
    """Що треба дописати, перш ніж показувати кнопку «Записати»."""
    missing: list[str] = []
    if op.currency != "EUR":
        missing.append("поки приймаю лише євро — напиши суму в EUR")
    if op.amount_cents <= 0:
        missing.append("немає суми")
    elif op.amount_cents > 100_000_000_00:
        missing.append("завелика сума, напиши її цифрами")
    if op.amount_count > 1:
        missing.append("у повідомленні кілька сум: надішли кожну операцію окремо або використай /init")
    if op.type not in TYPE_LABELS:
        missing.append("незрозуміло: витрата, дохід чи переказ")
    if op.type in {"expense", "income", "opening"} and op.account not in ACCOUNTS:
        missing.append("немає рахунку: особисті/робочі і готівка/картка")
    if op.type == "transfer":
        if op.from_account not in ACCOUNTS or op.to_account not in ACCOUNTS:
            missing.append("для переказу напиши обидва рахунки: звідки і куди")
        elif op.from_account == op.to_account:
            missing.append("рахунки переказу збігаються")
    return missing


def review_flags(op: ParsedOp) -> list[str]:
    """Warnings that do not block saving, but should remain visible for audit."""
    flags = list(op.review_flags)
    if op.confidence < 0.7 and "low_confidence" not in flags:
        flags.append("low_confidence")
    if op.category == "other" and op.type in {"expense", "income"} and "other_category" not in flags:
        flags.append("other_category")
    return flags


def needs_review(op: ParsedOp) -> bool:
    return bool(review_flags(op))
