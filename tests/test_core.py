import asyncio
from datetime import date, datetime
from types import SimpleNamespace

import pytest

import bot
import backup
import config
import db
import omni_router
import sheets_mirror
import sheets_sync
import voice_pipeline
from doctor import evaluate
from models import ParsedOp, problems
from nlp_finance import FINANCE_LEXICON, extract_json, parse_heuristic, parse_opening, parse_transcript, parsed_from_llm_json
from present import format_balances, format_money, format_month, format_preview, format_report, format_review, format_sheet_date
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
    op = parse_heuristic("витрата 70 євро топливо туарєг готівка особисті", TODAY)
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
    seventy = parse_heuristic("витрата сімдесят євро бензин", TODAY)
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

    machine = parse_heuristic("витрата 70 євро на машину особисті готівка", TODAY)
    assert machine.category == "other"

    tires = parse_heuristic("70 євро шини особисті готівка", TODAY)
    assert tires.category == "parts"


def test_parser_never_guesses_type_or_account():
    vague = parse_heuristic("70 евро топливо личные наличные", TODAY)
    assert vague.type == "unknown"
    assert vague.account == "personal_cash"
    assert any("витрата" in item for item in problems(vague))

    incoming = parse_heuristic("Приход 7000 евро наличными в рабочую кассу", TODAY)
    assert incoming.type == "income"
    assert incoming.account == "work_cash"

    earned = parse_heuristic("заработал 20 евро, положу в личные деньги нал", TODAY)
    assert earned.type == "income"
    assert earned.account == "personal_cash"

    card = parse_heuristic("расход 70 евро безнал рабочий", TODAY)
    assert card.account == "work_bank"

    ambiguous_account = parse_heuristic("расход 7000 рабочие", TODAY)
    assert ambiguous_account.account is None
    assert any("рахунку" in item for item in problems(ambiguous_account))


def test_opening_is_balance_only(tmp_path):
    path = str(tmp_path / "finance.db")
    opening = parse_opening("7000 рабочая касса", TODAY)
    assert opening.type == "opening"
    assert opening.account == "work_cash"
    assert problems(opening) == []
    db.add_operation(path, opening.to_db())
    assert db.balances(path)["work_cash"] == 700000
    assert db.month_summary(path, TODAY.year, TODAY.month)["count"] == 0


def test_opening_keyboard_has_all_accounts():
    keyboard = bot._init_keyboard("uk")
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
    ]
    assert callbacks == [
        "fin:init:personal_cash",
        "fin:init:personal_bank",
        "fin:init:work_cash",
        "fin:init:work_bank",
        "fin:init:cancel",
    ]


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


def test_standard_phrase_uses_local_fast_path(monkeypatch):
    monkeypatch.setattr(config, "OMNIROUTERS_API_KEY", "configured")
    monkeypatch.setattr(config, "OMNIROUTERS_TEXT_MODEL", "gemini-2.5-flash")

    def fail_if_called(*args, **kwargs):
        raise AssertionError("standard phrase must not call OmniRouters")

    monkeypatch.setattr(omni_router, "chat_completion", fail_if_called)
    op = parse_transcript("расход 70 евро топливо личные наличные", TODAY)
    assert op.type == "expense"
    assert op.account == "personal_cash"
    assert op.amount_cents == 7000
    assert "income" in FINANCE_LEXICON


def test_omnirouters_error_cooldown(monkeypatch):
    monkeypatch.setattr(config, "OMNIROUTERS_MODEL_REFRESH_SECONDS", 300)
    monkeypatch.setattr(config, "OMNIROUTERS_ERROR_COOLDOWN_SECONDS", 120)
    monkeypatch.setattr(omni_router, "_models_cache", None)
    monkeypatch.setattr(omni_router, "_models_error_until", 0.0)
    monkeypatch.setattr(omni_router, "_models_error_message", "")
    calls = {"count": 0}

    def fail_catalog(path, **kwargs):
        calls["count"] += 1
        raise omni_router.OmniRouterError("401 invalid")

    monkeypatch.setattr(omni_router, "_request_json", fail_catalog)
    with pytest.raises(omni_router.OmniRouterError):
        omni_router.available_models(force=True)
    with pytest.raises(omni_router.OmniRouterError):
        omni_router.available_models()
    assert calls["count"] == 1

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


def test_audit_metadata_review_queue_and_month_report(tmp_path):
    path = str(tmp_path / "finance.db")
    saved = db.add_operation(
        path,
        _op(
            amount_cents=12_500,
            category="other",
            confidence=0.4,
            needs_review=True,
            review_flags=["low_confidence", "other_category"],
            parser_version="test-parser",
        ),
    )
    assert saved["needs_review"] == 1
    assert saved["parser_version"] == "test-parser"
    assert db.review_queue(path)[0]["id"] == saved["id"]
    report = db.month_report(path, 2026, 9)
    assert report["expense_cents"] == 12_500
    assert report["closing_balances"]["personal_cash"] == -12_500
    assert report["review_count"] == 1
    assert "Потребують перевірки: 1" in format_report(2026, 9, report)
    assert "низька впевненість" in format_review(db.review_queue(path))


def test_processed_messages_and_persistent_drafts(tmp_path):
    path = str(tmp_path / "finance.db")
    assert db.claim_message(path, 7, 42, "voice") is True
    assert db.claim_message(path, 7, 42, "voice") is False
    assert db.claim_message(path, 7, 42, "text") is True

    payload = {"op": {"type": "expense"}, "edit_target_id": None}
    db.save_draft(path, "abc", 7, 77, payload)
    assert db.get_draft(path, "abc", 7, 77) == payload
    db.save_draft(path, "def", 7, 77, {"new": True})
    assert db.get_draft(path, "abc", 7, 77) is None
    assert db.get_draft(path, "def", 7, 77) == {"new": True}
    db.delete_draft(path, "def", 7, 77)
    assert db.get_draft(path, "def", 7, 77) is None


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


def test_russian_language(tmp_path):
    op = parse_heuristic("расход 70 евро топливо личные наличные", TODAY)
    assert problems(op) == []
    assert op.account == "personal_cash"
    text = format_preview(op, today=TODAY, lang="ru")
    assert text.splitlines()[0] == "🔴 Расход — 70 €"
    assert "👤 Личные · 💵 Наличные" in text
    assert "Сентябрь" in format_month(2026, 9, {"count": 0}, "ru")

    path = str(tmp_path / "finance.db")
    db.touch_user(path, 7, "roma", "Роман", seen_at="2026-09-29T08:00:00Z")
    assert db.user_lang(path, 7) == "ru"
    db.set_lang(path, 7, "uk")
    db.touch_user(path, 7, "roma", "Роман", seen_at="2026-09-29T09:00:00Z")
    assert db.user_lang(path, 7) == "uk"
    assert db.bind_customer(path, 5, 5, "client", "Клієнт") == "bound"
    assert db.bind_customer(path, 9, 9, "other", "Інший") == "taken"
    assert db.customer(path)["user_id"] == 5
    assert db.customer(path)["chat_id"] == 5
    db.clear_customer(path)
    assert db.customer(path) is None


def test_access_and_active_users(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "OWNER_USER_ID", 1)
    monkeypatch.setattr(config, "ALLOWED_USER_IDS", [99])
    assert config.user_allowed(1)
    assert not config.user_allowed(99)
    assert config.access_configured()

    monkeypatch.setattr(config, "OWNER_USER_ID", 0)
    assert not config.access_configured()

    path = str(tmp_path / "finance.db")
    db.touch_user(path, 7, "roma", "Роман", seen_at="2026-09-29T08:00:00Z")
    db.touch_user(path, 7, "roma", "Роман", seen_at="2026-09-29T09:00:00Z")
    db.touch_user(path, 8, None, "Ann", seen_at="2026-09-29T08:30:00Z")
    rows = db.list_users(path)
    assert [row["user_id"] for row in rows] == [7, 8]
    assert rows[0]["last_seen"] == "2026-09-29T09:00:00Z"
    assert rows[0]["first_seen"] == "2026-09-29T08:00:00Z"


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


def test_sheet_url(monkeypatch):
    monkeypatch.setattr(config, "GOOGLE_SHEETS_ID", "sheet-123")
    monkeypatch.setattr(config, "GOOGLE_SHEETS_URL", "")
    assert config.sheets_url() == "https://docs.google.com/spreadsheets/d/sheet-123/edit"

    monkeypatch.setattr(config, "GOOGLE_SHEETS_URL", "https://docs.google.com/custom-link")
    assert config.sheets_url() == "https://docs.google.com/custom-link"


def test_sheet_button(monkeypatch):
    monkeypatch.setattr(config, "GOOGLE_SHEETS_URL", "https://docs.google.com/spreadsheets/d/sheet-123/edit")
    keyboard = bot._sheet_keyboard("uk")
    assert keyboard is not None
    button = keyboard.inline_keyboard[0][0]
    assert button.url == "https://docs.google.com/spreadsheets/d/sheet-123/edit"
    assert button.callback_data is None


def test_sheet_sync_parses_and_updates_operation(monkeypatch, tmp_path):
    path = str(tmp_path / "finance.db")
    saved = db.add_operation(path, _op(note="до зміни"))
    monkeypatch.setattr(config, "GOOGLE_SHEETS_ID", "sheet-123")
    monkeypatch.setattr(config, "GOOGLE_CREDENTIALS_FILE", "credentials.json")
    monkeypatch.setattr(
        sheets_mirror,
        "data_rows",
        lambda: [(3, {
            "Date": "28.09.2026",
            "ID": str(saved["id"]),
            "Type": "Расход",
            "Amount_EUR": "75,50",
            "Category": "Топливо",
            "Car": "Touareg",
            "Account": "personal_cash",
            "From_Account": "",
            "To_Account": "",
            "Note": "змінено в таблиці",
            "Status": "confirmed",
            "Transcript": "ручна правка",
            "Recorded_At": saved["created_at"],
        })],
    )
    result = sheets_sync.sync_once(path)
    assert result.changed == 1
    updated = db.get_operation(path, saved["id"])
    assert updated["amount_cents"] == 7550
    assert updated["note"] == "змінено в таблиці"


def test_sheet_sync_voids_operation(monkeypatch, tmp_path):
    path = str(tmp_path / "finance.db")
    saved = db.add_operation(path, _op())
    monkeypatch.setattr(config, "GOOGLE_SHEETS_ID", "sheet-123")
    monkeypatch.setattr(config, "GOOGLE_CREDENTIALS_FILE", "credentials.json")
    row = {
        "Date": "28.09.2026", "ID": str(saved["id"]), "Type": "expense", "Amount_EUR": "70",
        "Category": "fuel", "Car": "", "Account": "personal_cash", "From_Account": "",
        "To_Account": "", "Note": "", "Status": "void", "Transcript": "", "Recorded_At": "",
    }
    monkeypatch.setattr(sheets_mirror, "data_rows", lambda: [(3, row)])
    result = sheets_sync.sync_once(path)
    assert result.voided == 1
    assert db.get_operation(path, saved["id"])["status"] == "void"


def test_backup_daily_and_weekly_retention(monkeypatch, tmp_path):
    path = str(tmp_path / "finance.db")
    db.add_operation(path, _op())
    folder = tmp_path / "backups"
    monkeypatch.setattr(config, "BACKUP_ENABLED", True)

    backup.maintain(now=datetime(2026, 9, 28, 9), db_path=path, backup_dir=str(folder))
    backup.maintain(now=datetime(2026, 9, 29, 9), db_path=path, backup_dir=str(folder))
    assert len(list(folder.glob("*.sqlite3"))) == 2

    backup.maintain(now=datetime(2026, 10, 4, 9), db_path=path, backup_dir=str(folder))
    copies = list(folder.glob("*.sqlite3"))
    assert len(copies) == 1
    assert copies[0].name.endswith("2026-10-04.sqlite3")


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


def test_voice_quality_decode_uses_auto_language_and_keeps_word_boundaries(monkeypatch):
    calls = {}

    class FakeModel:
        def transcribe(self, path, **kwargs):
            calls.update(kwargs)
            return iter(
                [
                    SimpleNamespace(text=" витрата"),
                    SimpleNamespace(text=" 70 євро "),
                ]
            ), SimpleNamespace(language="uk", language_probability=0.94)

    monkeypatch.setattr(voice_pipeline, "_model", FakeModel())
    monkeypatch.setattr(config, "WHISPER_ENGINE", "faster")
    monkeypatch.setattr(config, "OMNIROUTERS_API_KEY", "")
    monkeypatch.setattr(config, "WHISPER_LANGUAGE", "auto")
    monkeypatch.setattr(config, "WHISPER_BEAM_SIZE", 5)

    assert voice_pipeline.transcribe_wav("fake.wav") == "витрата 70 євро"
    assert calls["language"] is None
    assert calls["beam_size"] == 5
    assert calls["initial_prompt"]
    assert calls["vad_parameters"]["min_silence_duration_ms"] == 500


def test_voice_prefers_omnirouters_audio_model(monkeypatch):
    calls = {}

    def fake_transcribe(path, language):
        calls.update(path=path, language=language)
        return "витрата 70 євро"

    monkeypatch.setattr(config, "OMNIROUTERS_API_KEY", "test-key")
    monkeypatch.setattr(config, "OMNIROUTERS_BASE_URL", "https://omnirouters.example/v1")
    monkeypatch.setattr(config, "OMNIROUTERS_AUDIO_MODEL", "audio-model")
    monkeypatch.setattr(voice_pipeline, "_omnirouters_transcribe", fake_transcribe)
    assert voice_pipeline.transcribe_wav("fake.wav", "auto") == "витрата 70 євро"
    assert calls == {"path": "fake.wav", "language": "auto"}


def test_omnirouters_model_catalog_rejects_unavailable_model(monkeypatch):
    monkeypatch.setattr(config, "OMNIROUTERS_MODEL_REFRESH_SECONDS", 300)
    monkeypatch.setattr(omni_router, "_models_cache", None)
    monkeypatch.setattr(omni_router, "_request_json", lambda path, **kwargs: {"data": [{"id": "available-model"}]})
    assert omni_router.available_models(force=True) == {"available-model"}
    omni_router.require_model("available-model")
    with pytest.raises(omni_router.OmniRouterError):
        omni_router.require_model("not-enabled")


def test_customer_result_is_mirrored_to_owner(monkeypatch):
    sent = []

    class FakeBot:
        async def send_message(self, **kwargs):
            sent.append(kwargs)

    monkeypatch.setattr(config, "OWNER_USER_ID", 1)
    context = SimpleNamespace(bot=FakeBot())
    user = SimpleNamespace(id=7, first_name="Клієнт", username="client")
    chat = SimpleNamespace(id=77)

    asyncio.run(bot._notify_owner(context, "🟢 Дохід — 700 €", user=user, chat=chat))

    assert sent[0]["chat_id"] == 1
    assert "user_id=7" in sent[0]["text"]
    assert "🟢 Дохід — 700 €" in sent[0]["text"]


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
