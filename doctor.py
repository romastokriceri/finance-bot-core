"""Перевірка, чого бракує перед запуском. Без мережі і без Telegram."""

from __future__ import annotations

import importlib.util
import os
import shutil

import config


def evaluate() -> tuple[list[str], bool]:
    lines: list[str] = []
    ok = True

    for error in config.static_errors():
        lines.append(f"ПОМИЛКА  {error}")
        ok = False

    if config.TELEGRAM_BOT_TOKEN:
        lines.append("OK       TELEGRAM_BOT_TOKEN задано")
    else:
        lines.append("НЕМАЄ    TELEGRAM_BOT_TOKEN — новий бот у @BotFather, не токен складу")
        ok = False

    if config.ALLOWED_USER_IDS:
        lines.append(f"OK       ALLOWED_USER_IDS: {len(config.ALLOWED_USER_IDS)}")
    else:
        lines.append("НЕМАЄ    ALLOWED_USER_IDS — без цього бот нікому не відповідає")
        ok = False

    lines.append(f"OK       TZ={config.TZ}, база {config.DB_PATH}")

    if config.GEMINI_API_KEY:
        lines.append(f"OK       GEMINI_API_KEY, модель {config.GEMINI_MODEL}")
    else:
        lines.append("УВАГА    GEMINI_API_KEY порожній — складні фрази розберуться лише якщо вони прості")

    if shutil.which("ffmpeg"):
        lines.append("OK       ffmpeg у PATH")
    else:
        lines.append("УВАГА    ffmpeg немає — голос не розпізнається, текст працює")

    if importlib.util.find_spec("whisper"):
        lines.append(f"OK       openai-whisper, модель {config.WHISPER_MODEL}")
    else:
        lines.append("УВАГА    openai-whisper не встановлено — див. VOICE.md")

    if config.sheets_enabled():
        if os.path.isfile(config.GOOGLE_CREDENTIALS_FILE):
            lines.append(
                f"OK       Sheets {config.SHEET_NAME}, дані з рядка {config.SHEET_FIRST_DATA_ROW}"
            )
        else:
            lines.append(f"ПОМИЛКА  немає файла ключа {config.GOOGLE_CREDENTIALS_FILE}")
            ok = False
    else:
        lines.append("OK       Google Sheets вимкнено (дзеркало не обов'язкове)")

    return lines, ok
