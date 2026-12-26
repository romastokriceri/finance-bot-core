"""Безпечний імпорт ручних змін із Google Sheets у SQLite."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from typing import Any

import config
import db
import sheets_mirror
from models import ACCOUNTS, CATEGORIES, TYPE_LABELS


@dataclass
class SyncResult:
    scanned: int = 0
    changed: int = 0
    voided: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        text = (
            f"Перевірено: {self.scanned}. Змінено: {self.changed}. "
            f"Скасовано: {self.voided}. Пропущено: {self.skipped}."
        )
        if self.errors:
            text += "\nПомилки:\n" + "\n".join(self.errors[:8])
            if len(self.errors) > 8:
                text += f"\n… іще {len(self.errors) - 8}."
        return text


def sync_once(path: str | None = None) -> SyncResult:
    """Застосовує валідні зміни з аркуша; видалення рядків не є видаленням з БД."""
    result = SyncResult()
    if not config.sheets_enabled():
        result.errors.append("Google Sheets вимкнено: немає ID або credentials.")
        return result

    for row_number, raw in sheets_mirror.data_rows():
        result.scanned += 1
        try:
            op_id = _integer(raw.get("ID"), "ID")
            current = db.get_operation(path or config.DB_PATH, op_id)
            if current is None:
                raise ValueError(f"рядок {row_number}: операція #{op_id} відсутня в БД")
            incoming = operation_from_sheet(raw, current)
            if _same_editable_fields(current, incoming) and _status_same(current, incoming):
                continue
            status = incoming.pop("status")
            updated = db.update_operation(path or config.DB_PATH, op_id, incoming)
            if updated == "missing":
                raise ValueError(f"рядок {row_number}: операцію #{op_id} не знайдено")
            if updated == "void":
                raise ValueError(f"рядок {row_number}: скасовану операцію не можна відновити з таблиці")
            if status == "void":
                voided = db.void_operation(path or config.DB_PATH, op_id)
                if voided not in {"ok", "already"}:
                    raise ValueError(f"рядок {row_number}: не вдалося скасувати #{op_id}")
                result.voided += 1
            result.changed += 1
        except (ValueError, KeyError, InvalidOperation) as exc:
            result.skipped += 1
            result.errors.append(str(exc))
    return result


def operation_from_sheet(raw: dict[str, str], current: dict[str, Any]) -> dict[str, Any]:
    kind = _type(raw.get("Type", ""))
    status = _status(raw.get("Status", ""))
    account = _account(raw.get("Account", ""))
    from_account = _account(raw.get("From_Account", ""), allow_empty=True)
    to_account = _account(raw.get("To_Account", ""), allow_empty=True)

    if kind in {"expense", "income", "opening"} and account is None:
        raise ValueError("немає коректного Account")
    if kind == "transfer" and (from_account is None or to_account is None):
        raise ValueError("для transfer потрібні From_Account і To_Account")
    if kind == "transfer" and from_account == to_account:
        raise ValueError("From_Account і To_Account збігаються")

    return {
        "occurred_on": _date(raw.get("Date", "")),
        "type": kind,
        "amount_cents": _amount(raw.get("Amount_EUR", "")),
        "category": _category(raw.get("Category", "")),
        "car": _text(raw.get("Car")),
        "account": account if kind in {"expense", "income", "opening"} else None,
        "from_account": from_account if kind == "transfer" else None,
        "to_account": to_account if kind == "transfer" else None,
        "note": _text(raw.get("Note")),
        "raw_transcript": _text(raw.get("Transcript")),
        "source": "sheets",
        "status": status,
    }


def _same_editable_fields(left: dict[str, Any], right: dict[str, Any]) -> bool:
    keys = (
        "occurred_on",
        "type",
        "amount_cents",
        "category",
        "car",
        "account",
        "from_account",
        "to_account",
        "note",
        "raw_transcript",
    )
    return all((left.get(key) or None) == (right.get(key) or None) for key in keys)


def _status_same(left: dict[str, Any], right: dict[str, Any]) -> bool:
    return (left.get("status") or "confirmed") == right.get("status")


def _text(value: object) -> str | None:
    text = " ".join(str(value or "").split())
    return text or None


def _norm(value: object) -> str:
    return re.sub(r"[^\w]+", " ", str(value or "").casefold(), flags=re.UNICODE).strip()


def _integer(value: object, label: str) -> int:
    raw = str(value or "").strip()
    if not raw.isdigit():
        raise ValueError(f"некоректний {label}: {raw or 'порожньо'}")
    return int(raw)


def _date(value: object) -> str:
    raw = str(value or "").strip()
    for pattern in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, pattern).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"некоректна Date: {raw or 'порожньо'}")


def _amount(value: object) -> int:
    raw = str(value or "").strip().replace("€", "").replace("EUR", "").replace("eur", "")
    raw = raw.replace(" ", "")
    if "," in raw and "." in raw:
        raw = raw.replace(".", "") if raw.rfind(",") > raw.rfind(".") else raw.replace(",", "")
    raw = raw.replace(",", ".")
    try:
        cents = (Decimal(raw) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError(f"некоректний Amount_EUR: {value or 'порожньо'}") from exc
    if cents <= 0:
        raise ValueError("Amount_EUR має бути більшим за нуль")
    return int(cents)


def _type(value: object) -> str:
    raw = _norm(value)
    aliases = {
        "expense": "expense",
        "витрата": "expense",
        "расход": "expense",
        "income": "income",
        "дохід": "income",
        "доход": "income",
        "приход": "income",
        "transfer": "transfer",
        "переказ": "transfer",
        "перевод": "transfer",
        "opening": "opening",
        "початковий залишок": "opening",
        "начальный остаток": "opening",
    }
    try:
        return aliases[raw]
    except KeyError as exc:
        raise ValueError(f"некоректний Type: {value or 'порожньо'}; очікую {', '.join(TYPE_LABELS)}") from exc


def _status(value: object) -> str:
    raw = _norm(value)
    if not raw or raw in {"confirmed", "підтверджено", "подтверждено"}:
        return "confirmed"
    if raw in {"void", "скасовано", "отменено", "скасована", "отменена"}:
        return "void"
    raise ValueError(f"некоректний Status: {value}")


def _account(value: object, *, allow_empty: bool = False) -> str | None:
    raw = _norm(value)
    if not raw and allow_empty:
        return None
    if raw in ACCOUNTS:
        return raw
    scope = "work" if any(word in raw for word in ("робоч", "рабоч", "work")) else "personal" if any(word in raw for word in ("особист", "личн", "personal")) else ""
    kind = "cash" if any(word in raw for word in ("готів", "налич", "cash", "нал")) else "bank" if any(word in raw for word in ("карт", "безнал", "безгот", "bank", "card")) else ""
    account = f"{scope}_{kind}" if scope and kind else None
    if account in ACCOUNTS:
        return account
    if allow_empty and not raw:
        return None
    raise ValueError(f"некоректний рахунок: {value or 'порожньо'}")


def _category(value: object) -> str | None:
    raw = _norm(value)
    if not raw:
        return None
    if raw in CATEGORIES:
        return raw
    labels = {
        "топливо": "fuel", "паливо": "fuel",
        "їжа": "food", "еда": "food",
        "продукти": "groceries",
        "транспорт": "transport",
        "дім": "home", "дом": "home",
        "здоров я": "health", "здоровье": "health",
        "покупки": "shopping",
        "дозвілля": "leisure", "досуг": "leisure",
        "зв язок": "telecom", "связь": "telecom",
        "запчастини": "parts", "запчасти": "parts",
        "реклама": "ads",
        "інструмент": "tools", "инструмент": "tools",
        "оренда": "rent", "аренда": "rent",
        "зарплата": "salary",
        "логістика": "logistics", "логистика": "logistics",
        "інше": "other", "другое": "other",
    }
    if raw in labels:
        return labels[raw]
    raise ValueError(f"некоректна Category: {value}")
