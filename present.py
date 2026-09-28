"""Тексти підтвердження, балансу і місячного звіту."""

from __future__ import annotations

from datetime import date

from models import ACCOUNTS, CATEGORIES, ParsedOp

TYPE_HEAD = {
    "expense": "🔴 Витрата",
    "income": "🟢 Дохід",
    "transfer": "🔁 Переказ",
}

TYPE_MARK = {
    "expense": "🔴",
    "income": "🟢",
    "transfer": "🔁",
}

MONTHS_UK = [
    "січень",
    "лютий",
    "березень",
    "квітень",
    "травень",
    "червень",
    "липень",
    "серпень",
    "вересень",
    "жовтень",
    "листопад",
    "грудень",
]


def format_money(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(int(cents))
    euros, rem = divmod(cents, 100)
    grouped = f"{euros:,}".replace(",", " ")
    if rem:
        return f"{sign}{grouped},{rem:02d} €"
    return f"{sign}{grouped} €"


def format_dot_date(value: date) -> str:
    return f"{value.day:02d}.{value.month:02d}.{value.year}"


def format_sheet_date(iso_date: str) -> str:
    year, month, day = iso_date.split("-")
    return f"{int(day):02d}.{int(month):02d}.{year}"


def account_inline(account_id: str) -> str:
    meta = ACCOUNTS[account_id]
    scope = "👤 Особисті" if meta["scope"] == "personal" else "🧰 Робочі"
    kind = "💵 Готівка" if meta["kind"] == "cash" else "💳 Картка"
    return f"{scope} · {kind}"


def category_inline(category_id: str | None) -> str | None:
    if not category_id or category_id not in CATEGORIES:
        return None
    emoji, label = CATEGORIES[category_id]
    return f"{emoji} {label}"


def format_preview(op: ParsedOp, *, today: date | None = None, edit_id: int | None = None) -> str:
    lines = [f"{TYPE_HEAD[op.type]} — {format_money(op.amount_cents)}"]
    bits: list[str] = []
    category = category_inline(op.category)
    if category and op.type != "transfer":
        bits.append(category)
    if op.car:
        bits.append(f"🚙 {op.car}")
    if op.type == "transfer" and op.from_account in ACCOUNTS and op.to_account in ACCOUNTS:
        bits.append(f"{account_inline(op.from_account)} → {account_inline(op.to_account)}")
    elif op.account in ACCOUNTS:
        bits.append(account_inline(op.account))
    if bits:
        lines.append(" · ".join(bits))
    if op.occurred_on and today and op.occurred_on != today:
        lines.append(f"📅 {format_dot_date(op.occurred_on)}")
    if edit_id:
        lines.append(f"Виправлення #{edit_id}")
    if op.note:
        lines.append(op.note)
    if op.confidence < 0.7:
        lines.append("⚠️ Перевір суму, категорію і рахунок.")
    if op.raw_transcript:
        lines.append(f"🗣 {op.raw_transcript[:300]}")
    return "\n".join(lines)


def format_balances(totals: dict[str, int]) -> str:
    lines = ["Баланс"]
    for account_id in ACCOUNTS:
        lines.append(f"{account_inline(account_id)} — {format_money(totals.get(account_id, 0))}")
    personal = totals.get("personal_cash", 0) + totals.get("personal_bank", 0)
    work = totals.get("work_cash", 0) + totals.get("work_bank", 0)
    lines.extend(
        [
            "",
            f"Особисті разом — {format_money(personal)}",
            f"Робочі разом — {format_money(work)}",
            f"Усього — {format_money(personal + work)}",
        ]
    )
    return "\n".join(lines)


def format_month(year: int, month: int, summary: dict) -> str:
    title = f"{MONTHS_UK[month - 1].capitalize()} {year}"
    if summary["count"] == 0:
        return f"{title}\nОперацій немає."
    lines = [
        title,
        f"Витрати: {format_money(summary['expense_cents'])}",
        f"Доходи: {format_money(summary['income_cents'])}",
        f"Різниця: {format_money(summary['income_cents'] - summary['expense_cents'])}",
        f"Перекази: {format_money(summary['transfer_cents'])}",
    ]
    lines.extend(_category_block("Витрати по категоріях:", summary["expense_by_cat"]))
    lines.extend(_category_block("Доходи по категоріях:", summary["income_by_cat"]))
    return "\n".join(lines)


def _category_block(title: str, buckets: dict[str, int]) -> list[str]:
    if not buckets:
        return []
    lines = ["", title]
    for category_id, cents in sorted(buckets.items(), key=lambda item: (-item[1], item[0])):
        label = category_inline(category_id) or category_id
        lines.append(f"{label} — {format_money(cents)}")
    return lines


def format_row_short(row: dict) -> str:
    mark = TYPE_MARK.get(row["type"], "•")
    bits = [
        f"#{row['id']}",
        format_sheet_date(row["occurred_on"]),
        mark,
        format_money(int(row["amount_cents"])),
    ]
    category = category_inline(row.get("category"))
    if category and row["type"] != "transfer":
        bits.append(category)
    if row.get("car"):
        bits.append(str(row["car"]))
    if row["type"] == "transfer":
        bits.append(f"{row['from_account']} → {row['to_account']}")
    elif row.get("account"):
        bits.append(account_inline(row["account"]))
    return " ".join(bits)


def format_recent(rows: list[dict]) -> str:
    if not rows:
        return "Поки порожньо."
    return "\n".join(format_row_short(row) for row in rows)


def format_missing(text: str, problems: list[str]) -> str:
    hints = "\n".join(f"• {item}" for item in problems)
    return (
        f"Не записую, бо бракує даних:\n{hints}\n\n"
        f"🗣 {text[:300]}\n\n"
        "Приклад: «70 євро топливо Туарег, особисті готівка»."
    )
