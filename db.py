"""SQLite-журнал. Баланс завжди рахується з підтверджених рядків."""

from __future__ import annotations

import os
import sqlite3
from datetime import date, datetime, timezone
from typing import Callable

import config
from models import ACCOUNTS

SCHEMA = """
CREATE TABLE IF NOT EXISTS operations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    occurred_on TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('expense', 'income', 'transfer')),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    category TEXT,
    car TEXT,
    account TEXT,
    from_account TEXT,
    to_account TEXT,
    note TEXT,
    raw_transcript TEXT,
    status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'void')),
    CHECK (
        (
            type IN ('expense', 'income')
            AND account IS NOT NULL
            AND from_account IS NULL
            AND to_account IS NULL
        )
        OR (
            type = 'transfer'
            AND account IS NULL
            AND from_account IS NOT NULL
            AND to_account IS NOT NULL
            AND from_account != to_account
        )
    )
);
CREATE INDEX IF NOT EXISTS idx_operations_occurred ON operations (occurred_on, status);
"""


def connect(path: str) -> sqlite3.Connection:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db(path: str | None = None) -> None:
    target = path or config.DB_PATH
    conn = connect(target)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def _run(path: str, fn: Callable[[sqlite3.Connection], object]) -> object:
    init_db(path)
    conn = connect(path)
    try:
        result = fn(conn)
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _row(conn: sqlite3.Connection, op_id: int) -> dict | None:
    found = conn.execute("SELECT * FROM operations WHERE id = ?", (op_id,)).fetchone()
    return dict(found) if found else None


def _check_accounts(op: dict) -> None:
    kind = op["type"]
    if kind in {"expense", "income"}:
        if op.get("account") not in ACCOUNTS:
            raise ValueError("невідомий рахунок")
    elif kind == "transfer":
        if op.get("from_account") not in ACCOUNTS or op.get("to_account") not in ACCOUNTS:
            raise ValueError("невідомий рахунок переказу")
        if op["from_account"] == op["to_account"]:
            raise ValueError("рахунки переказу збігаються")
    else:
        raise ValueError("невідомий тип операції")
    if int(op["amount_cents"]) <= 0:
        raise ValueError("сума має бути більшою за нуль")


def add_operation(path: str, op: dict, *, created_at: str | None = None) -> dict:
    _check_accounts(op)
    stamp = created_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def write(conn: sqlite3.Connection) -> dict:
        cur = conn.execute(
            """
            INSERT INTO operations (
                created_at, occurred_on, type, amount_cents, category, car,
                account, from_account, to_account, note, raw_transcript, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'confirmed')
            """,
            (
                stamp,
                op["occurred_on"],
                op["type"],
                int(op["amount_cents"]),
                op.get("category"),
                op.get("car"),
                op.get("account"),
                op.get("from_account"),
                op.get("to_account"),
                op.get("note"),
                op.get("raw_transcript"),
            ),
        )
        saved = _row(conn, int(cur.lastrowid))
        if saved is None:
            raise RuntimeError("не вдалося прочитати щойно записану операцію")
        return saved

    return _run(path, write)  # type: ignore[return-value]


def get_operation(path: str, op_id: int) -> dict | None:
    return _run(path, lambda conn: _row(conn, op_id))  # type: ignore[return-value]


def last_confirmed(path: str) -> dict | None:
    def read(conn: sqlite3.Connection) -> dict | None:
        found = conn.execute(
            """
            SELECT * FROM operations
            WHERE status = 'confirmed'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        return dict(found) if found else None

    return _run(path, read)  # type: ignore[return-value]


def recent_confirmed(path: str, limit: int = 8) -> list[dict]:
    def read(conn: sqlite3.Connection) -> list[dict]:
        rows = conn.execute(
            """
            SELECT * FROM operations
            WHERE status = 'confirmed'
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    return _run(path, read)  # type: ignore[return-value]


def update_operation(path: str, op_id: int, op: dict) -> str:
    """Повертає ok | missing | void."""
    _check_accounts(op)

    def write(conn: sqlite3.Connection) -> str:
        current = _row(conn, op_id)
        if current is None:
            return "missing"
        if current["status"] != "confirmed":
            return "void"
        conn.execute(
            """
            UPDATE operations SET
                occurred_on = ?,
                type = ?,
                amount_cents = ?,
                category = ?,
                car = ?,
                account = ?,
                from_account = ?,
                to_account = ?,
                note = ?,
                raw_transcript = ?
            WHERE id = ?
            """,
            (
                op["occurred_on"],
                op["type"],
                int(op["amount_cents"]),
                op.get("category"),
                op.get("car"),
                op.get("account"),
                op.get("from_account"),
                op.get("to_account"),
                op.get("note"),
                op.get("raw_transcript"),
                op_id,
            ),
        )
        return "ok"

    return _run(path, write)  # type: ignore[return-value]


def void_operation(path: str, op_id: int) -> str:
    """Повертає ok | missing | already."""

    def write(conn: sqlite3.Connection) -> str:
        current = _row(conn, op_id)
        if current is None:
            return "missing"
        if current["status"] == "void":
            return "already"
        conn.execute("UPDATE operations SET status = 'void' WHERE id = ?", (op_id,))
        return "ok"

    return _run(path, write)  # type: ignore[return-value]


def _apply(totals: dict[str, int], op: dict) -> None:
    amount = int(op["amount_cents"])
    if op["type"] == "expense":
        totals[op["account"]] -= amount
    elif op["type"] == "income":
        totals[op["account"]] += amount
    elif op["type"] == "transfer":
        totals[op["from_account"]] -= amount
        totals[op["to_account"]] += amount


def balances(path: str) -> dict[str, int]:
    def read(conn: sqlite3.Connection) -> dict[str, int]:
        totals = {key: 0 for key in ACCOUNTS}
        rows = conn.execute(
            "SELECT * FROM operations WHERE status = 'confirmed' ORDER BY id"
        ).fetchall()
        for row in rows:
            _apply(totals, dict(row))
        return totals

    return _run(path, read)  # type: ignore[return-value]


def month_bounds(year: int, month: int) -> tuple[str, str]:
    start = date(year, month, 1)
    if month == 12:
        end = date(year + 1, 1, 1)
    else:
        end = date(year, month + 1, 1)
    return start.isoformat(), end.isoformat()


def month_summary(path: str, year: int, month: int) -> dict:
    start, end = month_bounds(year, month)

    def read(conn: sqlite3.Connection) -> dict:
        rows = conn.execute(
            """
            SELECT * FROM operations
            WHERE status = 'confirmed' AND occurred_on >= ? AND occurred_on < ?
            ORDER BY occurred_on, id
            """,
            (start, end),
        ).fetchall()
        summary = {
            "count": 0,
            "expense_cents": 0,
            "income_cents": 0,
            "transfer_cents": 0,
            "expense_by_cat": {},
            "income_by_cat": {},
        }
        for raw in rows:
            row = dict(raw)
            summary["count"] += 1
            amount = int(row["amount_cents"])
            if row["type"] == "expense":
                summary["expense_cents"] += amount
                cat = row["category"] or "other"
                summary["expense_by_cat"][cat] = summary["expense_by_cat"].get(cat, 0) + amount
            elif row["type"] == "income":
                summary["income_cents"] += amount
                cat = row["category"] or "other"
                summary["income_by_cat"][cat] = summary["income_by_cat"].get(cat, 0) + amount
            elif row["type"] == "transfer":
                summary["transfer_cents"] += amount
        return summary

    return _run(path, read)  # type: ignore[return-value]
