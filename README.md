# Фінбот

Telegram-бот особистого і робочого обліку в євро.
Голос або текст → розбір → кнопки «Записати / Змінити / Скасувати» → SQLite.
Google Sheets — необов'язкове дзеркало, не основна база.

Чотири рахунки: особисті/робочі × готівка/картка.
Типи: витрата, дохід, переказ. Баланс і місяць рахуються з журналу.
Скасування ставить статус `void`, рядок лишається.

Повне ТЗ: [PROMPT_TZ.md](PROMPT_TZ.md). Голос: [VOICE.md](VOICE.md).

## Запуск

Python 3.11+.

```bash
python -m venv .venv
```

Windows: `.venv\Scripts\activate`  
macOS / Linux: `source .venv/bin/activate`

```bash
pip install -r requirements.txt
copy .env.example .env   # macOS/Linux: cp .env.example .env
python bot.py --check
python bot.py
```

База за замовчуванням: `data/finance.db`.

Перевірка логіки без Telegram:

```bash
pip install -r requirements-dev.txt
python -m pytest
```

## Що зробити тобі

1. У [@BotFather](https://t.me/BotFather) створи **нового** бота. Токен складу не підходить. Впиши його в `.env` як `TELEGRAM_BOT_TOKEN`.
2. Дізнайся свій Telegram user id (наприклад через [@userinfobot](https://t.me/userinfobot)) і впиши `ALLOWED_USER_IDS`. Поки список порожній, бот мовчить навмисно.
3. За потреби зміни `TZ` (зараз `Europe/Berlin`). Від неї залежить «сьогодні» і «вчора».
4. Запусти `python bot.py`. Текстом уже можна: `70 євро топливо Туарег, особисті готівка` → кнопки → `/balance`.
5. Голос: постав `ffmpeg` і `pip install --no-build-isolation -r requirements-voice.txt`. Деталі і macOS 12 — у `VOICE.md`. Якщо піни не стануть, візьми точні рядки whisper/torch/numpy зі свого `car-wheel-bot`.
6. Складні фрази на кшталт «сьогодні заправив Туарег…»: додай `GEMINI_API_KEY` (той самий ключ, що в складі, можна). Модель — `GEMINI_MODEL`. Без ключа лишається локальний розбір коротких фраз.
7. Свої авто без Gemini допиши в `CAR_ALIASES` у `nlp_finance.py`.
8. Таблиця — лише якщо потрібне дзеркало:
   - нова таблиця, не аркуш Tires і не стара «Бухгалтерія»;
   - service account JSON поруч із ботом, файл у git не класти;
   - поділитись таблицею з email сервісного акаунта як Editor;
   - `GOOGLE_SHEETS_ID` і `GOOGLE_CREDENTIALS_FILE` у `.env`;
   - один раз на порожньому рядку 1: `python sheets_mirror.py --init`.
   - Далі бот пише з рядка 3 і рядок 1 не чіпає.

`python bot.py --check` показує, чого ще бракує.

## Не входить у v1

Міст зі складом (продаж лота → дохід тут). Інша валюта, крім євро.
