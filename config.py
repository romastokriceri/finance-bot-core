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
WHISPER_WARMUP = os.getenv("WHISPER_WARMUP", "auto").strip().lower() or "auto"
TZ = os.getenv("TZ", "Europe/Berlin").strip() or "Europe/Berlin"
DB_PATH = os.getenv("DB_PATH", "data/finance.db").strip() or "data/finance.db"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
OMNIROUTERS_API_KEY = os.getenv("OMNIROUTERS_API_KEY", "").strip()
OMNIROUTERS_BASE_URL = os.getenv("OMNIROUTERS_BASE_URL", "https://omnirouters.com/v1").strip() or "https://omnirouters.com/v1"
OMNIROUTERS_TEXT_MODEL = os.getenv("OMNIROUTERS_TEXT_MODEL", "").strip()
OMNIROUTERS_AUDIO_MODEL = os.getenv("OMNIROUTERS_AUDIO_MODEL", "").strip()
OMNIROUTERS_AUDIO_PROTOCOL = os.getenv("OMNIROUTERS_AUDIO_PROTOCOL", "transcriptions").strip().lower() or "transcriptions"
OMNIROUTERS_MODEL_REFRESH_SECONDS = max(30, _int("OMNIROUTERS_MODEL_REFRESH_SECONDS", 300))
OMNIROUTERS_TEXT_TIMEOUT_SECONDS = max(5, _int("OMNIROUTERS_TEXT_TIMEOUT_SECONDS", 15))
OMNIROUTERS_AUDIO_TIMEOUT_SECONDS = max(10, _int("OMNIROUTERS_AUDIO_TIMEOUT_SECONDS", 45))
OMNIROUTERS_RETRIES = max(0, min(2, _int("OMNIROUTERS_RETRIES", 1)))
OMNIROUTERS_ERROR_COOLDOWN_SECONDS = max(30, _int("OMNIROUTERS_ERROR_COOLDOWN_SECONDS", 120))

GOOGLE_SHEETS_ID = os.getenv("GOOGLE_SHEETS_ID", "").strip()
GOOGLE_SHEETS_URL = os.getenv("GOOGLE_SHEETS_URL", "").strip()
GOOGLE_CREDENTIALS_FILE = os.getenv("GOOGLE_CREDENTIALS_FILE", "google-credentials.json").strip()
SHEET_NAME = os.getenv("SHEET_NAME", "Операції").strip() or "Операції"
SHEET_HEADER_ROW = _int("SHEET_HEADER_ROW", 1)
SHEET_FIRST_DATA_ROW = _int("SHEET_FIRST_DATA_ROW", 3)
SHEETS_SYNC_INTERVAL_SECONDS = max(60, _int("SHEETS_SYNC_INTERVAL_SECONDS", 300))

BACKUP_DIR = os.getenv("BACKUP_DIR", "backups").strip() or "backups"
BACKUP_ENABLED = _bool("BACKUP_ENABLED") if os.getenv("BACKUP_ENABLED", "").strip() else True


def sheets_enabled() -> bool:
    return bool(GOOGLE_SHEETS_ID and GOOGLE_CREDENTIALS_FILE)


def sheets_url() -> str:
    """Посилання для кнопки: явне з env або стандартний URL за ID таблиці."""
    if GOOGLE_SHEETS_URL:
        return GOOGLE_SHEETS_URL
    if GOOGLE_SHEETS_ID:
        return f"https://docs.google.com/spreadsheets/d/{GOOGLE_SHEETS_ID}/edit"
    return ""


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
    if WHISPER_WARMUP not in {"auto", "1", "0", "true", "false", "yes", "no", "on", "off"}:
        errors.append("WHISPER_WARMUP має бути auto або boolean.")
    if OMNIROUTERS_AUDIO_PROTOCOL not in {"transcriptions", "chat"}:
        errors.append("OMNIROUTERS_AUDIO_PROTOCOL має бути transcriptions або chat.")
    if OMNIROUTERS_TEXT_TIMEOUT_SECONDS >= 60:
        errors.append("OMNIROUTERS_TEXT_TIMEOUT_SECONDS має бути менше 60 секунд для швидкого fallback.")
    try:
        zone()
    except Exception:
        errors.append(f"Невідомий TZ={TZ}. Приклад: Europe/Berlin.")
    return errors
