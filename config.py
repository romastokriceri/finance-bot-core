"""Налаштування з `.env`. Секрети тут не зашиті."""

from __future__ import annotations

import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()


def _csv(name: str) -> list[str]:
    return [part.strip() for part in os.getenv(name, "").split(",") if part.strip()]


def _csv_ints(name: str) -> list[int]:
    values: list[int] = []
    for part in _csv(name):
        values.append(int(part))
    return values


def _int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    return int(raw)


def _bool(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
ALLOWED_USER_IDS = _csv_ints("ALLOWED_USER_IDS") if os.getenv("ALLOWED_USER_IDS", "").strip() else []
OPEN_ACCESS = _bool("OPEN_ACCESS")
OWNER_USER_ID = _int("OWNER_USER_ID", 0)
VOICE_CHAT_IDS = _csv_ints("VOICE_CHAT_IDS") if os.getenv("VOICE_CHAT_IDS", "").strip() else []

# faster = CTranslate2, секунди на коротку фразу. openai = старий PyTorch, на CPU може йти хвилини.
WHISPER_ENGINE = os.getenv("WHISPER_ENGINE", "faster").strip().lower() or "faster"
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small").strip() or "small"
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "auto").strip().lower() or "auto"
WHISPER_COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "auto").strip().lower() or "auto"
WHISPER_BEAM_SIZE = max(1, _int("WHISPER_BEAM_SIZE", 5))
WHISPER_LANGUAGE = os.getenv("WHISPER_LANGUAGE", "auto").strip().lower() or "auto"
WHISPER_CPU_THREADS = _int("WHISPER_CPU_THREADS", 0)
TZ = os.getenv("TZ", "Europe/Berlin").strip() or "Europe/Berlin"
DB_PATH = os.getenv("DB_PATH", "data/finance.db").strip() or "data/finance.db"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "google/gemini-2.5-flash").strip() or "google/gemini-2.5-flash"
OPENROUTER_AUDIO_MODEL = os.getenv("OPENROUTER_AUDIO_MODEL", "openai/gpt-4o-transcribe").strip() or "openai/gpt-4o-transcribe"

GOOGLE_SHEETS_ID = os.getenv("GOOGLE_SHEETS_ID", "").strip()
GOOGLE_CREDENTIALS_FILE = os.getenv("GOOGLE_CREDENTIALS_FILE", "google-credentials.json").strip()
SHEET_NAME = os.getenv("SHEET_NAME", "Операції").strip() or "Операції"
SHEET_HEADER_ROW = _int("SHEET_HEADER_ROW", 1)
SHEET_FIRST_DATA_ROW = _int("SHEET_FIRST_DATA_ROW", 3)


def sheets_enabled() -> bool:
    return bool(GOOGLE_SHEETS_ID and GOOGLE_CREDENTIALS_FILE)


def user_allowed(user_id: int) -> bool:
    """Власник завжди. Замовника пускає база, не цей список."""
    return bool(OWNER_USER_ID and user_id == OWNER_USER_ID)


def access_configured() -> bool:
    return bool(OWNER_USER_ID)


def zone() -> ZoneInfo:
    return ZoneInfo(TZ)


def today() -> date:
    return datetime.now(zone()).date()


def static_errors() -> list[str]:
    """Помилки конфіга, з якими бот не стартує."""
    errors: list[str] = []
    if SHEET_HEADER_ROW != 1:
        errors.append("SHEET_HEADER_ROW має лишатися 1.")
    if SHEET_FIRST_DATA_ROW < 3:
        errors.append("SHEET_FIRST_DATA_ROW має бути >= 3: рядок 1 не чіпаємо, рядок 2 — буфер.")
    if WHISPER_LANGUAGE not in {"auto", "uk", "ru", "de", "en", "pl"}:
        errors.append("WHISPER_LANGUAGE має бути auto, uk, ru, de, en або pl.")
    try:
        zone()
    except Exception:
        errors.append(f"Невідомий TZ={TZ}. Приклад: Europe/Berlin.")
    return errors
