"""Дзеркало в Google Sheets. У робочому режимі рядок 1 не чіпається.

Дані починаються з рядка SHEET_FIRST_DATA_ROW (типово 3).
Рядок 2 лишається буфером. Заголовки в рядок 1 пише лише `python sheets_mirror.py --init`,
і тільки якщо рядок 1 порожній.
"""

from __future__ import annotations

import logging
import re
import sys

import config
from present import TYPE_HEAD, category_inline, format_sheet_date

log = logging.getLogger(__name__)

HEADERS = [
    "Date",
    "ID",
    "Type",
    "Amount_EUR",
    "Category",
    "Car",
    "Account",
    "From_Account",
    "To_Account",
    "Note",
    "Status",
    "Transcript",
    "Recorded_At",
]

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
_STATUS_COL = "K"


def next_data_row(col_a_len: int, first_data_row: int) -> int:
    if first_data_row < 3:
        raise ValueError("first data row must be >= 3")
    row = max(first_data_row, col_a_len + 1)
    assert_data_row(row, first_data_row)
    return row


def assert_data_row(row: int, first_data_row: int = 3) -> None:
    if first_data_row < 3:
        raise ValueError("first data row must be >= 3")
    if row <= 1 or row < first_data_row:
        raise RuntimeError(f"відмова писати в рядок {row}")


def start_row(a1: str) -> int:
    match = re.search(r"(\d+)$", a1.split(":")[0])
    if not match:
        raise ValueError(a1)
    return int(match.group(1))


def safe_cell(value: object) -> str:
    if value is None:
        return ""
    text = " ".join(str(value).split())
    if text.startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def row_from_db(op: dict) -> list[str]:
    category = category_inline(op.get("category"))
    if category:
        category = category.split(" ", 1)[-1]
    type_label = TYPE_HEAD.get(op["type"], op["type"]).split(" ", 1)[-1]
    return [
        safe_cell(format_sheet_date(op["occurred_on"])),
        safe_cell(op["id"]),
        safe_cell(type_label),
        safe_cell(f"{int(op['amount_cents']) / 100:.2f}"),
        safe_cell(category or ""),
        safe_cell(op.get("car") or ""),
        safe_cell(op.get("account") or ""),
        safe_cell(op.get("from_account") or ""),
        safe_cell(op.get("to_account") or ""),
        safe_cell(op.get("note") or ""),
        safe_cell(op.get("status") or ""),
        safe_cell((op.get("raw_transcript") or "")[:500]),
        safe_cell(op.get("created_at") or ""),
    ]


def append_row_no_autodetect(ws, values: list[str], first_data_row: int) -> int:
    """Пише явно в наступний вільний рядок >= first_data_row. Не викликає append_row."""
    row = next_data_row(len(ws.col_values(1)), first_data_row)
    update_raw(ws, f"A{row}", [values], first_data_row)
    return row


def update_raw(ws, a1: str, values: list[list[str]], first_data_row: int) -> None:
    assert_data_row(start_row(a1), first_data_row)
    ws.update(values=values, range_name=a1, value_input_option="RAW")


def mirror_upsert(op: dict) -> None:
    if not config.sheets_enabled():
        return
    ws = _worksheet()
    first = config.SHEET_FIRST_DATA_ROW
    values = row_from_db(op)
    found = _find_id_row(ws, op["id"], first)
    if found is None:
        append_row_no_autodetect(ws, values, first)
        return
    update_raw(ws, f"A{found}", [values], first)


def mirror_status(op_id: int, status: str) -> None:
    if not config.sheets_enabled():
        return
    ws = _worksheet()
    first = config.SHEET_FIRST_DATA_ROW
    found = _find_id_row(ws, op_id, first)
    if found is None:
        return
    update_raw(ws, f"{_STATUS_COL}{found}", [[safe_cell(status)]], first)


def data_rows() -> list[tuple[int, dict[str, str]]]:
    """Повертає непорожні рядки таблиці разом із їхнім номером."""
    if not config.sheets_enabled():
        return []
    ws = _worksheet()
    rows = ws.get_all_values()
    first = config.SHEET_FIRST_DATA_ROW
    result: list[tuple[int, dict[str, str]]] = []
    for row_number, values in enumerate(rows[first - 1 :], start=first):
        padded = list(values[: len(HEADERS)]) + [""] * max(0, len(HEADERS) - len(values))
        if not any(str(value).strip() for value in padded):
            continue
        result.append((row_number, dict(zip(HEADERS, padded))))
    return result


def init_headers() -> None:
    if not config.sheets_enabled():
        raise RuntimeError("Спочатку заповни GOOGLE_SHEETS_ID і GOOGLE_CREDENTIALS_FILE.")
    errors = config.static_errors()
    if errors:
        raise RuntimeError(" ".join(errors))
    ws = _worksheet()
    current = ws.row_values(1)
    if any(str(cell).strip() for cell in current):
        raise RuntimeError("Рядок 1 вже заповнений, не чіпаю його.")
    ws.update(values=[HEADERS], range_name="A1", value_input_option="RAW")


def _find_id_row(ws, op_id: int, first_data_row: int) -> int | None:
    for index, value in enumerate(ws.col_values(2), start=1):
        if index < first_data_row:
            continue
        if str(value).strip() == str(op_id):
            return index
    return None


def _worksheet():
    import gspread
    from google.oauth2.service_account import Credentials

    creds = Credentials.from_service_account_file(config.GOOGLE_CREDENTIALS_FILE, scopes=SCOPES)
    client = gspread.authorize(creds)
    book = client.open_by_key(config.GOOGLE_SHEETS_ID)
    try:
        return book.worksheet(config.SHEET_NAME)
    except gspread.WorksheetNotFound:
        return book.add_worksheet(title=config.SHEET_NAME, rows=1000, cols=len(HEADERS))


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if "--init" not in argv:
        print("Використання: python sheets_mirror.py --init")
        return 2
    try:
        init_headers()
    except Exception as exc:
        print(exc)
        return 1
    print("Заголовки записані в рядок 1. Дані підуть з рядка 3. Рядок 1 більше не чіпаю.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
