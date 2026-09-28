from datetime import date

import pytest

import config
import db
import sheets_mirror
from doctor import evaluate
from models import ParsedOp, problems
from nlp_finance import extract_json, parse_heuristic, parse_transcript, parsed_from_llm_json
from present import format_balances, format_money, format_month, format_preview, format_sheet_date
from voice_pipeline import cpu_threads, ffmpeg_cmd, resolve_compute_type, resolve_device


TODAY = date(2026, 9, 28)


def _op(**kwargs) -> dict:
    base = {
        "occurred_on": "2026-09-28",
        "type": "expense",
        "amount_cents": 7000,
        "category": "fuel",
        "car": "Touareg",
        "account": "personal_cash",
        "from_account": None,
        "to_account": None,
        "note": None,
        "raw_transcript": "тест",
    }
    base.update(kwargs)
    return base


def test_preview_matches_spec_layout():
    op = parse_heuristic("70 євро топливо туарєг готівка особисті", TODAY)
    assert problems(op) == []
    assert op.amount_cents == 7000
    assert op.category == "fuel"
    assert op.car == "Touareg"
    assert op.account == "personal_cash"
    lines = format_preview(op, today=TODAY).splitlines()
    assert lines[0] == "🔴 Витрата — 70 €"
    assert lines[1] == "⛽ Топливо · 🚙 Touareg · 👤 Особисті · 💵 Готівка"


def test_money_and_sheet_date():
    assert format_money(7000) == "70 €"
    assert format_money(7050) == "70,50 €"
    assert format_money(150000) == "1 500 €"
    assert format_money(-2000) == "-20 €"
    assert format_money(0) == "0 €"
    assert format_sheet_date("2026-09-28") == "28.09.2026"


def test_word_amounts_and_dates():
    seventy = parse_heuristic("сімдесят євро бензин", TODAY)
    assert seventy.amount_cents == 7000
    assert seventy.category == "fuel"
    assert seventy.account is None
    assert "рахунку" in " ".join(problems(seventy))

    spoken = parse_heuristic("сто двадцять п'ять євро", TODAY)
    assert spoken.amount_cents == 12500

    german = parse_heuristic("einundsiebzig euro", TODAY)
    assert german.amount_cents == 7100

    grouped = parse_heuristic("1.500 євро зарплата робоча картка", TODAY)
    assert grouped.type == "income"
    assert grouped.amount_cents == 150000
    assert grouped.category == "salary"
    assert grouped.account == "work_bank"

    cents = parse_heuristic("70,50 євро кава особисті готівка", TODAY)
    assert cents.amount_cents == 7050
    assert cents.category == "food"
    assert cents.account == "personal_cash"

    dated = parse_heuristic("70 євро 28.09.2026 топливо особисті готівка", TODAY)
    assert dated.amount_cents == 7000
    assert dated.occurred_on == date(2026, 9, 28)

    yesterday = parse_heuristic("вчора 70 євро бензин особисті готівка", TODAY)
    assert yesterday.occurred_on == date(2026, 9, 27)

    day_before = parse_heuristic("позавчора 10 євро кава особисті готівка", TODAY)
    assert day_before.occurred_on == date(2026, 9, 26)


def test_transfer_income_and_foreign_currency():
    transfer = parse_heuristic("переказ 200 з особистих готівки на робочу картку", TODAY)
    assert transfer.type == "transfer"
    assert transfer.amount_cents == 20000
    assert transfer.from_account == "personal_cash"
    assert transfer.to_account == "work_bank"
    assert problems(transfer) == []

    gehalt = parse_heuristic("gehalt 2000 karte arbeit", TODAY)
    assert gehalt.type == "income"
    assert gehalt.amount_cents == 200000
    assert gehalt.account == "work_bank"
    assert gehalt.category == "salary"

    tank = parse_heuristic("70 Euro Tank bar", TODAY)
    assert tank.category == "fuel"
    assert tank.amount_cents == 7000
    assert tank.account is None

    dollars = parse_heuristic("70 доларів кава", TODAY)
    assert dollars.currency == "USD"
    assert any("євро" in item for item in problems(dollars))

    vague = parse_heuristic("50 особисті готівка", TODAY)
    assert vague.confidence < 0.7

    no_amount = parse_heuristic("один раз кава", TODAY)
    assert no_amount.amount_cents == 0

    machine = parse_heuristic("70 євро на машину особисті готівка", TODAY)
    assert machine.category == "other"

    tires = parse_heuristic("70 євро шини особисті готівка", TODAY)
    assert tires.category == "parts"


def test_llm_payload_and_fallback(monkeypatch):
    payload = parsed_from_llm_json(
        {
            "type": "expense",
            "amount": 70,
            "currency": "EUR",
            "category": "fuel",
            "car": "туарег",
            "account": "personal_cash",
            "from_account": None,
            "to_account": None,
            "note": "заправка",
            "date": "2026-09-27",
            "confidence": 0.91,
        },
        "сьогодні заправив",
        TODAY,
    )
    assert payload.car == "Touareg"
    assert payload.amount_cents == 7000
    assert payload.occurred_on == date(2026, 9, 27)
    assert payload.note == "заправка"

    fenced = extract_json('```json\n{"type": "income", "amount": 5}\n```')
    assert fenced["type"] == "income"

    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    via = parse_transcript("70 євро топливо туарєг готівка особисті", TODAY)
    assert via.account == "personal_cash"


def test_de_thousands_string_from_llm():
    op = parsed_from_llm_json(
        {"type": "income", "amount": "1.500,50", "currency": "EUR", "account": "особисті готівка", "category": "salary"},
        "",
        TODAY,
    )
    assert op.amount_cents == 150050
    assert op.account == "personal_cash"


def test_ledger_balance_month_and_void(tmp_path):
    path = str(tmp_path / "finance.db")
    db.add_operation(
        path,
        _op(
            type="income",
            amount_cents=100_000,
            category="salary",
            car=None,
            account="personal_bank",
            occurred_on="2026-09-01",
        ),
    )
    expense = db.add_operation(path, _op(amount_cents=7000, occurred_on="2026-09-30"))
    db.add_operation(
        path,
        _op(
            type="transfer",
            amount_cents=2000,
            category=None,
            car=None,
            account=None,
            from_account="personal_bank",
            to_account="personal_cash",
            occurred_on="2026-09-15",
        ),
    )
    db.add_operation(path, _op(category="food", amount_cents=5000, occurred_on="2026-10-01", car=None))
    totals = db.balances(path)
    assert totals["personal_bank"] == 98_000
    assert totals["personal_cash"] == -10_000
    assert totals["work_cash"] == 0
    personal = totals["personal_cash"] + totals["personal_bank"]
    assert personal == 88_000

    september = db.month_summary(path, 2026, 9)
    assert september["expense_cents"] == 7000
    assert september["income_cents"] == 100_000
    assert september["transfer_cents"] == 2000
    assert september["expense_by_cat"]["fuel"] == 7000
    october = db.month_summary(path, 2026, 10)
    assert october["count"] == 1
    assert "Вересень 2026" in format_month(2026, 9, september)
    assert "Топливо" in format_month(2026, 9, september)
    assert "Особисті" in format_balances(totals)

    assert db.void_operation(path, expense["id"]) == "ok"
    assert db.balances(path)["personal_cash"] == -3_000
    assert db.month_summary(path, 2026, 9)["expense_cents"] == 0
    assert db.void_operation(path, expense["id"]) == "already"
    assert db.void_operation(path, 999) == "missing"

    updated = dict(expense)
    updated["amount_cents"] = 1000
    assert db.update_operation(path, expense["id"], updated) == "void"


def test_update_replaces_amount(tmp_path):
    path = str(tmp_path / "finance.db")
    saved = db.add_operation(path, _op(amount_cents=7000))
    changed = _op(amount_cents=8000, note="виправив")
    assert db.update_operation(path, saved["id"], changed) == "ok"
    assert db.get_operation(path, saved["id"])["amount_cents"] == 8000
    assert db.balances(path)["personal_cash"] == -8000
    assert db.last_confirmed(path)["id"] == saved["id"]


def test_db_rejects_bad_transfer(tmp_path):
    path = str(tmp_path / "finance.db")
    with pytest.raises(ValueError):
        db.add_operation(
            path,
            _op(
                type="transfer",
                account=None,
                from_account="personal_cash",
                to_account="personal_cash",
            ),
        )


def test_sheet_row_guard():
    assert sheets_mirror.next_data_row(0, 3) == 3
    assert sheets_mirror.next_data_row(1, 3) == 3
    assert sheets_mirror.next_data_row(2, 3) == 3
    assert sheets_mirror.next_data_row(3, 3) == 4
    assert sheets_mirror.next_data_row(10, 3) == 11
    with pytest.raises(ValueError):
        sheets_mirror.next_data_row(0, 1)
    with pytest.raises(RuntimeError):
        sheets_mirror.assert_data_row(1, 3)
    with pytest.raises(RuntimeError):
        sheets_mirror.assert_data_row(2, 3)
    assert sheets_mirror.start_row("K12") == 12

    class FakeWs:
        def __init__(self):
            self.cols = {1: ["Date"]}
            self.updates = []

        def col_values(self, index):
            return list(self.cols.get(index, []))

        def update(self, **kwargs):
            self.updates.append(kwargs)

    ws = FakeWs()
    assert sheets_mirror.append_row_no_autodetect(ws, ["28.09.2026", "1"], 3) == 3
    assert ws.updates[0]["range_name"] == "A3"
    assert ws.updates[0]["value_input_option"] == "RAW"
    with pytest.raises(RuntimeError):
        sheets_mirror.update_raw(ws, "A1", [["x"]], 3)
    assert len(ws.updates) == 1

    assert sheets_mirror.safe_cell("=cmd") == "'=cmd"
    assert sheets_mirror.safe_cell("70.00") == "70.00"
    assert sheets_mirror.safe_cell("рядок\nдругий") == "рядок другий"
    row = sheets_mirror.row_from_db(
        {
            "id": 4,
            "occurred_on": "2026-09-28",
            "type": "expense",
            "amount_cents": 7000,
            "category": "fuel",
            "car": "Touareg",
            "account": "personal_cash",
            "from_account": None,
            "to_account": None,
            "note": None,
            "status": "confirmed",
            "raw_transcript": "70 євро",
            "created_at": "2026-09-28T12:00:00Z",
        }
    )
    assert row[0] == "28.09.2026"
    assert row[1] == "4"
    assert row[2] == "Витрата"
    assert row[3] == "70.00"
    assert row[4] == "Топливо"


def test_mirror_off_and_doctor(monkeypatch):
    monkeypatch.setattr(config, "GOOGLE_SHEETS_ID", "")
    sheets_mirror.mirror_upsert({"id": 1})
    sheets_mirror.mirror_status(1, "void")

    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(config, "ALLOWED_USER_IDS", [])
    lines, ok = evaluate()
    assert ok is False
    assert any(line.startswith("НЕМАЄ") and "TELEGRAM_BOT_TOKEN" in line for line in lines)

    monkeypatch.setattr(config, "SHEET_FIRST_DATA_ROW", 1)
    assert config.static_errors()


def test_ffmpeg_command():
    assert ffmpeg_cmd("a.ogg", "a.wav") == ["ffmpeg", "-y", "-i", "a.ogg", "-ar", "16000", "-ac", "1", "a.wav"]


def test_whisper_speed_defaults():
    assert resolve_device("auto", 0) == "cpu"
    assert resolve_device("auto", 1) == "cuda"
    assert resolve_device("cpu", 2) == "cpu"
    assert resolve_compute_type("auto", "cpu") == "int8"
    assert resolve_compute_type("auto", "cuda") == "float16"
    assert resolve_compute_type("int8_float32", "cpu") == "int8_float32"
    assert cpu_threads(4) == 4
    assert 1 <= cpu_threads(0) <= 8


def test_backdated_preview_shows_date():
    op = ParsedOp(
        type="expense",
        amount_cents=7000,
        occurred_on=date(2026, 9, 27),
        category="fuel",
        car="Touareg",
        account="personal_cash",
        confidence=0.4,
        raw_transcript="вчора",
    )
    text = format_preview(op, today=TODAY, edit_id=3)
    assert "📅 27.09.2026" in text
    assert "Виправлення #3" in text
    assert "Перевір суму" in text
