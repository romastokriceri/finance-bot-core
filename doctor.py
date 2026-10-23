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

    if config.OWNER_USER_ID:
        lines.append(f"OK       власник {config.OWNER_USER_ID}, замовник підключається через /start")
    else:
        lines.append("НЕМАЄ    OWNER_USER_ID — без власника нема куди слати дебаг і нікого не пускає")
        ok = False

    lines.append(f"OK       TZ={config.TZ}, база {config.DB_PATH}")

    if config.OMNIROUTERS_API_KEY:
        lines.append(
            f"OK       OMNIROUTERS_API_KEY, base={config.OMNIROUTERS_BASE_URL}, текст={config.OMNIROUTERS_TEXT_MODEL or 'не задано'}, аудіо={config.OMNIROUTERS_AUDIO_MODEL or 'не задано'}"
        )
    elif config.GEMINI_API_KEY:
        lines.append(f"OK       GEMINI_API_KEY, модель {config.GEMINI_MODEL}")
    else:
        lines.append("УВАГА    немає OMNIROUTERS_API_KEY і GEMINI_API_KEY — складні фрази лишаються на локальному розборі")

    if shutil.which("ffmpeg"):
        lines.append("OK       ffmpeg у PATH")
    else:
        lines.append("УВАГА    ffmpeg немає — голос не розпізнається, текст працює")

    if config.WHISPER_ENGINE == "faster":
        if importlib.util.find_spec("faster_whisper"):
            lines.append(
                f"OK       faster-whisper {config.WHISPER_MODEL}, language={config.WHISPER_LANGUAGE}, device={config.WHISPER_DEVICE}, beam={config.WHISPER_BEAM_SIZE}"
            )
        else:
            lines.append("УВАГА    faster-whisper не встановлено — pip install -r requirements-voice.txt")
    elif importlib.util.find_spec("whisper"):
        lines.append(f"УВАГА    openai-whisper {config.WHISPER_MODEL} — на CPU може йти хвилини")
    else:
        lines.append("УВАГА    голосовий рушій не встановлено — див. VOICE.md")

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
