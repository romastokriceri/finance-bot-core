"""SQLite-журнал. Баланс завжди рахується з підтверджених рядків."""

from __future__ import annotations

import os
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from typing import Callable

import config
from models import ACCOUNTS

SCHEMA = """
CREATE TABLE IF NOT EXISTS operations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    occurred_on TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('expense', 'income', 'transfer', 'opening')),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    category TEXT,
    car TEXT,
    account TEXT,
    from_account TEXT,
    to_account TEXT,
    note TEXT,
    raw_transcript TEXT,
    status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'void')),
    source TEXT NOT NULL DEFAULT 'telegram',
    parser_version TEXT NOT NULL DEFAULT 'legacy',
    confidence REAL NOT NULL DEFAULT 0,
    needs_review INTEGER NOT NULL DEFAULT 0 CHECK (needs_review IN (0, 1)),
    review_flags TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1,
    CHECK (
        (
            type IN ('expense', 'income', 'opening')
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
CREATE TABLE IF NOT EXISTS bot_users (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    first_name TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    lang TEXT NOT NULL DEFAULT 'ru'
);
CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS processed_messages (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    processed_at TEXT NOT NULL,
    PRIMARY KEY (chat_id, message_id, kind)
);
CREATE TABLE IF NOT EXISTS pending_drafts (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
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
        _migrate_opening_type(conn)
        _migrate_operation_metadata(conn)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(bot_users)")}
        if "lang" not in columns:
            conn.execute("ALTER TABLE bot_users ADD COLUMN lang TEXT NOT NULL DEFAULT 'ru'")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        base = conn.execute("SELECT value FROM app_state WHERE key = 'lang_base'").fetchone()
        if base is None:
            conn.execute("UPDATE bot_users SET lang = 'ru'")
            conn.execute("INSERT INTO app_state (key, value) VALUES ('lang_base', 'ru')")
        conn.commit()
    finally:
        conn.close()


def _migrate_opening_type(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'operations'"
    ).fetchone()
    if row is None or "opening" in (row[0] or "").lower():
        return
    conn.execute("ALTER TABLE operations RENAME TO operations_legacy")
    conn.execute(
        """
        CREATE TABLE operations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            occurred_on TEXT NOT NULL,
            type TEXT NOT NULL CHECK (type IN ('expense', 'income', 'transfer', 'opening')),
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
                    type IN ('expense', 'income', 'opening')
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
        )
        """
    )
    conn.execute(
        """
        INSERT INTO operations
        SELECT id, created_at, occurred_on, type, amount_cents, category, car,
               account, from_account, to_account, note, raw_transcript, status
        FROM operations_legacy
        """
    )
    conn.execute("DROP TABLE operations_legacy")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_operations_occurred ON operations (occurred_on, status)")


def _migrate_operation_metadata(conn: sqlite3.Connection) -> None:
    """Add audit fields to databases created by older bot versions."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(operations)")}
    additions = {
        "source": "TEXT NOT NULL DEFAULT 'telegram'",
        "parser_version": "TEXT NOT NULL DEFAULT 'legacy'",
        "confidence": "REAL NOT NULL DEFAULT 0",
        "needs_review": "INTEGER NOT NULL DEFAULT 0",
        "review_flags": "TEXT NOT NULL DEFAULT '[]'",
        "updated_at": "TEXT NOT NULL DEFAULT ''",
        "revision": "INTEGER NOT NULL DEFAULT 1",
    }
    for name, definition in additions.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE operations ADD COLUMN {name} {definition}")
    conn.execute("UPDATE operations SET updated_at = created_at WHERE updated_at = ''")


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


def touch_user(
    path: str,
    user_id: int,
    username: str | None,
    first_name: str | None,
    *,
    seen_at: str | None = None,
) -> None:
    stamp = seen_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def write(conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            INSERT INTO bot_users (user_id, username, first_name, first_seen, last_seen, lang)
            VALUES (?, ?, ?, ?, ?, 'ru')
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                first_name = excluded.first_name,
                last_seen = excluded.last_seen
            """,
            (user_id, username, first_name, stamp, stamp),
        )

    _run(path, write)


def list_users(path: str) -> list[dict]:
    def read(conn: sqlite3.Connection) -> list[dict]:
        rows = conn.execute(
            "SELECT * FROM bot_users ORDER BY last_seen DESC, user_id DESC"
        ).fetchall()
        return [dict(row) for row in rows]

    return _run(path, read)  # type: ignore[return-value]


def user_lang(path: str, user_id: int) -> str:
    def read(conn: sqlite3.Connection) -> str:
        found = conn.execute("SELECT lang FROM bot_users WHERE user_id = ?", (user_id,)).fetchone()
        if found is None:
            return "ru"
        lang = found["lang"] or "ru"
        return lang if lang in {"uk", "ru"} else "ru"

    return _run(path, read)  # type: ignore[return-value]


def set_lang(path: str, user_id: int, lang: str) -> None:
    if lang not in {"uk", "ru"}:
        raise ValueError("невідома мова")

    def write(conn: sqlite3.Connection) -> None:
        cur = conn.execute("UPDATE bot_users SET lang = ? WHERE user_id = ?", (lang, user_id))
        if cur.rowcount:
            return
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            """
            INSERT INTO bot_users (user_id, username, first_name, first_seen, last_seen, lang)
            VALUES (?, NULL, NULL, ?, ?, ?)
            """,
            (user_id, stamp, stamp, lang),
        )

    _run(path, write)


def customer(path: str) -> dict | None:
    def read(conn: sqlite3.Connection) -> dict | None:
        rows = conn.execute(
            "SELECT key, value FROM app_state WHERE key LIKE 'customer_%'"
        ).fetchall()
        data = {row["key"]: row["value"] for row in rows}
        raw_id = data.get("customer_user_id")
        raw_chat = data.get("customer_chat_id")
        if not raw_id or not raw_chat:
            return None
        return {
            "user_id": int(raw_id),
            "chat_id": int(raw_chat),
            "username": data.get("customer_username") or "",
            "first_name": data.get("customer_name") or "",
        }

    return _run(path, read)  # type: ignore[return-value]


def bind_customer(
    path: str,
    user_id: int,
    chat_id: int,
    username: str | None,
    first_name: str | None,
) -> str:
    """bound — записали зараз, same — це вже він, taken — слот зайнятий іншим."""

    def write(conn: sqlite3.Connection) -> str:
        current = conn.execute(
            "SELECT value FROM app_state WHERE key = 'customer_user_id'"
        ).fetchone()
        if current is not None and int(current["value"]) != user_id:
            return "taken"
        state = "same" if current is not None else "bound"
        values = {
            "customer_user_id": str(user_id),
            "customer_chat_id": str(chat_id),
            "customer_username": username or "",
            "customer_name": first_name or "",
        }
        for key, value in values.items():
            conn.execute(
                """
                INSERT INTO app_state (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
        return state

    return _run(path, write)  # type: ignore[return-value]


def clear_customer(path: str) -> None:
    def write(conn: sqlite3.Connection) -> None:
        conn.execute("DELETE FROM app_state WHERE key LIKE 'customer_%'")

    _run(path, write)


def _row(conn: sqlite3.Connection, op_id: int) -> dict | None:
    found = conn.execute("SELECT * FROM operations WHERE id = ?", (op_id,)).fetchone()
    return dict(found) if found else None


def _review_flags_from_row(row: dict) -> list[str]:
    raw = row.get("review_flags") or "[]"
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError):
        return []
    return [str(value) for value in parsed] if isinstance(parsed, list) else []


def _check_accounts(op: dict) -> None:
    kind = op["type"]
    if kind in {"expense", "income", "opening"}:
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
                account, from_account, to_account, note, raw_transcript, status,
                source, parser_version, confidence, needs_review, review_flags,
                updated_at, revision
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, ?, ?, ?, 1)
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
                op.get("source") or "telegram",
                op.get("parser_version") or "legacy",
                float(op.get("confidence") or 0),
                1 if op.get("needs_review") else 0,
                json.dumps(op.get("review_flags") or [], ensure_ascii=False),
                stamp,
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


def review_queue(path: str, limit: int = 20) -> list[dict]:
    def read(conn: sqlite3.Connection) -> list[dict]:
        rows = conn.execute(
            """
            SELECT * FROM operations
            WHERE status = 'confirmed' AND needs_review = 1
            ORDER BY occurred_on DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    return _run(path, read)  # type: ignore[return-value]


def claim_message(path: str, chat_id: int, message_id: int, kind: str) -> bool:
    """Atomically accept an incoming Telegram message only once."""
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def write(conn: sqlite3.Connection) -> bool:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO processed_messages (chat_id, message_id, kind, processed_at)
            VALUES (?, ?, ?, ?)
            """,
            (int(chat_id), int(message_id), str(kind), stamp),
        )
        return cur.rowcount == 1

    return bool(_run(path, write))


def save_draft(
    path: str,
    token: str,
    user_id: int,
    chat_id: int,
    payload: dict,
    *,
    ttl_seconds: int = 1800,
) -> None:
    now = datetime.now(timezone.utc)
    created = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    expires = (now + timedelta(seconds=max(60, ttl_seconds))).strftime("%Y-%m-%dT%H:%M:%SZ")

    def write(conn: sqlite3.Connection) -> None:
        conn.execute(
            "DELETE FROM pending_drafts WHERE user_id = ? AND chat_id = ?",
            (int(user_id), int(chat_id)),
        )
        conn.execute(
            """
            INSERT INTO pending_drafts
                (token, user_id, chat_id, payload_json, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                token,
                int(user_id),
                int(chat_id),
                json.dumps(payload, ensure_ascii=False),
                created,
                expires,
            ),
        )

    _run(path, write)


def get_draft(path: str, token: str, user_id: int, chat_id: int) -> dict | None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def read(conn: sqlite3.Connection) -> dict | None:
        conn.execute("DELETE FROM pending_drafts WHERE expires_at <= ?", (now,))
        row = conn.execute(
            """
            SELECT payload_json FROM pending_drafts
            WHERE token = ? AND user_id = ? AND chat_id = ? AND expires_at > ?
            """,
            (token, int(user_id), int(chat_id), now),
        ).fetchone()
        if row is None:
            return None
        return json.loads(row["payload_json"])

    return _run(path, read)  # type: ignore[return-value]


def delete_draft(path: str, token: str, user_id: int, chat_id: int) -> None:
    _run(
        path,
        lambda conn: conn.execute(
            "DELETE FROM pending_drafts WHERE token = ? AND user_id = ? AND chat_id = ?",
            (token, int(user_id), int(chat_id)),
        ),
    )


def clear_drafts(path: str, user_id: int, chat_id: int) -> None:
    _run(
        path,
        lambda conn: conn.execute(
            "DELETE FROM pending_drafts WHERE user_id = ? AND chat_id = ?",
            (int(user_id), int(chat_id)),
        ),
    )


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
                raw_transcript = ?,
                source = ?,
                parser_version = ?,
                confidence = ?,
                needs_review = ?,
                review_flags = ?,
                updated_at = ?,
                revision = revision + 1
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
                op.get("source") if op.get("source") is not None else current.get("source") or "sheets",
                op.get("parser_version") if op.get("parser_version") is not None else current.get("parser_version") or "legacy",
                float(op.get("confidence") if op.get("confidence") is not None else current.get("confidence") or 0),
                1 if (op["needs_review"] if "needs_review" in op else current.get("needs_review")) else 0,
                json.dumps(
                    op["review_flags"] if "review_flags" in op else _review_flags_from_row(current),
                    ensure_ascii=False,
                ),
                datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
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
        conn.execute(
            """
            UPDATE operations
            SET status = 'void', updated_at = ?, revision = revision + 1
            WHERE id = ?
            """,
            (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), op_id),
        )
        return "ok"

    return _run(path, write)  # type: ignore[return-value]


def _apply(totals: dict[str, int], op: dict) -> None:
    amount = int(op["amount_cents"])
    if op["type"] == "expense":
        totals[op["account"]] -= amount
    elif op["type"] in {"income", "opening"}:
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
            if row["type"] == "opening":
                continue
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


def month_report(path: str, year: int, month: int) -> dict:
    """Return the compact monthly view used by Telegram and future dashboards."""
    start, end = month_bounds(year, month)

    def read(conn: sqlite3.Connection) -> dict:
        rows = [
            dict(row)
            for row in conn.execute(
                """
                SELECT * FROM operations
                WHERE status = 'confirmed' AND occurred_on >= ? AND occurred_on < ?
                ORDER BY occurred_on, id
                """,
                (start, end),
            ).fetchall()
        ]
        summary = {
            "count": 0,
            "expense_cents": 0,
            "income_cents": 0,
            "transfer_cents": 0,
            "expense_by_cat": {},
            "income_by_cat": {},
        }
        largest: list[dict] = []
        review_count = 0
        for row in rows:
            if row["type"] == "opening":
                continue
            summary["count"] += 1
            if int(row.get("needs_review") or 0):
                review_count += 1
            amount = int(row["amount_cents"])
            if row["type"] == "expense":
                summary["expense_cents"] += amount
                cat = row["category"] or "other"
                summary["expense_by_cat"][cat] = summary["expense_by_cat"].get(cat, 0) + amount
                largest.append(row)
            elif row["type"] == "income":
                summary["income_cents"] += amount
                cat = row["category"] or "other"
                summary["income_by_cat"][cat] = summary["income_by_cat"].get(cat, 0) + amount
            elif row["type"] == "transfer":
                summary["transfer_cents"] += amount
        largest.sort(key=lambda row: int(row["amount_cents"]), reverse=True)
        return {
            **summary,
            "opening_balances": _balances_before(conn, start),
            "closing_balances": _balances_before(conn, end),
            "largest_expenses": largest[:5],
            "review_count": review_count,
        }

    return _run(path, read)  # type: ignore[return-value]


def _balances_before(conn: sqlite3.Connection, boundary: str) -> dict[str, int]:
    totals = {key: 0 for key in ACCOUNTS}
    rows = conn.execute(
        """
        SELECT * FROM operations
        WHERE status = 'confirmed' AND occurred_on < ?
        ORDER BY occurred_on, id
        """,
        (boundary,),
    ).fetchall()
    for row in rows:
        _apply(totals, dict(row))
    return totals
