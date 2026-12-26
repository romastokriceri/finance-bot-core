"""Тексти підтвердження, балансу і місячного звіту."""

from __future__ import annotations

import json
from datetime import date

from i18n import month_name, problem_text, t
from models import ACCOUNTS, CATEGORIES, ParsedOp, review_flags

TYPE_HEAD = {
    "expense": "🔴 Витрата",
    "income": "🟢 Дохід",
    "transfer": "🔁 Переказ",
    "opening": "📌 Початковий залишок",
}

TYPE_MARK = {
    "expense": "🔴",
    "income": "🟢",
    "transfer": "🔁",
    "opening": "📌",
}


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


def account_inline(account_id: str, lang: str = "uk") -> str:
    meta = ACCOUNTS[account_id]
    scope = t(lang, "scope_personal" if meta["scope"] == "personal" else "scope_work")
    kind = t(lang, "kind_cash" if meta["kind"] == "cash" else "kind_bank")
    return f"{scope} · {kind}"


def category_inline(category_id: str | None, lang: str = "uk") -> str | None:
    if not category_id or category_id not in CATEGORIES:
        return None
    emoji = CATEGORIES[category_id][0]
    return f"{emoji} {t(lang, f'cat_{category_id}')}"


def format_preview(
    op: ParsedOp,
    *,
    today: date | None = None,
    edit_id: int | None = None,
    lang: str = "uk",
) -> str:
    lines = [f"{t(lang, f'type_{op.type}')} — {format_money(op.amount_cents)}"]
    bits: list[str] = []
    category = category_inline(op.category, lang)
    if category and op.type not in {"transfer", "opening"}:
        bits.append(category)
    if op.car:
        bits.append(f"🚙 {op.car}")
    if op.type == "transfer" and op.from_account in ACCOUNTS and op.to_account in ACCOUNTS:
        bits.append(f"{account_inline(op.from_account, lang)} → {account_inline(op.to_account, lang)}")
    elif op.account in ACCOUNTS:
        bits.append(account_inline(op.account, lang))
    if bits:
        lines.append(" · ".join(bits))
    if op.occurred_on and today and op.occurred_on != today:
        lines.append(f"📅 {format_dot_date(op.occurred_on)}")
    if edit_id:
        lines.append(t(lang, "edit_of", edit_id=edit_id))
    if op.note:
        lines.append(op.note)
    if review_flags(op):
        lines.append(t(lang, "check_fields"))
    if op.raw_transcript:
        lines.append(f"🗣 {op.raw_transcript[:300]}")
    return "\n".join(lines)


def format_balances(totals: dict[str, int], lang: str = "uk") -> str:
    lines = [t(lang, "balance")]
    for account_id in ACCOUNTS:
        lines.append(f"{account_inline(account_id, lang)} — {format_money(totals.get(account_id, 0))}")
    personal = totals.get("personal_cash", 0) + totals.get("personal_bank", 0)
    work = totals.get("work_cash", 0) + totals.get("work_bank", 0)
    lines.extend(
        [
            "",
            t(lang, "personal_total", money=format_money(personal)),
            t(lang, "work_total", money=format_money(work)),
            t(lang, "grand_total", money=format_money(personal + work)),
        ]
    )
    return "\n".join(lines)


def format_month(year: int, month: int, summary: dict, lang: str = "uk") -> str:
    title = f"{month_name(lang, month)} {year}"
    if summary["count"] == 0:
        return f"{title}\n{t(lang, 'no_ops')}"
    lines = [
        title,
        t(lang, "spent", money=format_money(summary["expense_cents"])),
        t(lang, "earned", money=format_money(summary["income_cents"])),
        t(lang, "delta", money=format_money(summary["income_cents"] - summary["expense_cents"])),
        t(lang, "transfers", money=format_money(summary["transfer_cents"])),
    ]
    lines.extend(_category_block(t(lang, "spent_by"), summary["expense_by_cat"], lang))
    lines.extend(_category_block(t(lang, "earned_by"), summary["income_by_cat"], lang))
    return "\n".join(lines)


def format_report(year: int, month: int, report: dict, lang: str = "uk") -> str:
    title = f"{month_name(lang, month)} {year}"
    if report["count"] == 0 and not any(report.get("closing_balances", {}).values()):
        return f"{title}\n{t(lang, 'no_ops')}"
    lines = [
        title,
        t(lang, "spent", money=format_money(report["expense_cents"])),
        t(lang, "earned", money=format_money(report["income_cents"])),
        t(lang, "delta", money=format_money(report["income_cents"] - report["expense_cents"])),
        t(lang, "transfers", money=format_money(report["transfer_cents"])),
        "",
        t(lang, "report_start"),
    ]
    lines.extend(_account_totals(report.get("opening_balances", {}), lang))
    lines.extend(["", t(lang, "report_end")])
    lines.extend(_account_totals(report.get("closing_balances", {}), lang))
    lines.extend(_category_block(t(lang, "spent_by"), report["expense_by_cat"], lang))
    largest = report.get("largest_expenses") or []
    if largest:
        lines.extend(["", t(lang, "largest_expenses")])
        lines.extend(f"{format_row_short(row, lang)}" for row in largest)
    review_count = int(report.get("review_count") or 0)
    lines.extend(["", t(lang, "review_count", count=review_count)])
    if review_count:
        lines.append(t(lang, "report_review_hint"))
    return "\n".join(lines)


def format_review(rows: list[dict], lang: str = "uk") -> str:
    if not rows:
        return t(lang, "review_empty")
    lines = [t(lang, "review_head")]
    flag_labels = {
        "low_confidence": t(lang, "review_low_confidence"),
        "other_category": t(lang, "review_other_category"),
    }
    for row in rows:
        raw_flags = row.get("review_flags") or "[]"
        try:
            flags = json.loads(raw_flags) if isinstance(raw_flags, str) else raw_flags
        except (TypeError, json.JSONDecodeError):
            flags = []
        labels = [flag_labels.get(str(flag), str(flag)) for flag in flags or []]
        suffix = f" — {', '.join(labels)}" if labels else ""
        lines.append(f"{format_row_short(row, lang)}{suffix}")
    return "\n".join(lines)


def _category_block(title: str, buckets: dict[str, int], lang: str = "uk") -> list[str]:
    if not buckets:
        return []
    lines = ["", title]
    for category_id, cents in sorted(buckets.items(), key=lambda item: (-item[1], item[0])):
        label = category_inline(category_id, lang) or category_id
        lines.append(f"{label} — {format_money(cents)}")
    return lines


def _account_totals(totals: dict[str, int], lang: str) -> list[str]:
    lines = []
    for account_id in ACCOUNTS:
        lines.append(f"{account_inline(account_id, lang)} — {format_money(totals.get(account_id, 0))}")
    return lines


def format_row_short(row: dict, lang: str = "uk") -> str:
    mark = TYPE_MARK.get(row["type"], "•")
    bits = [
        f"#{row['id']}",
        format_sheet_date(row["occurred_on"]),
        mark,
        format_money(int(row["amount_cents"])),
    ]
    category = category_inline(row.get("category"), lang)
    if category and row["type"] not in {"transfer", "opening"}:
        bits.append(category)
    if row.get("car"):
        bits.append(str(row["car"]))
    if row["type"] == "transfer":
        bits.append(f"{row['from_account']} → {row['to_account']}")
    elif row.get("account"):
        bits.append(account_inline(row["account"], lang))
    return " ".join(bits)


def format_recent(rows: list[dict], lang: str = "uk") -> str:
    if not rows:
        return t(lang, "empty")
    return "\n".join(format_row_short(row, lang) for row in rows)


def format_missing(text: str, problems: list[str], lang: str = "uk") -> str:
    hints = "\n".join(f"• {problem_text(lang, item)}" for item in problems)
    return t(lang, "missing", hints=hints, text=text[:300])
