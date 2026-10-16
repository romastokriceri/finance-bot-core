# Фінбот

Telegram-бот особистого і робочого обліку в євро.
Голос або текст → розбір → кнопки «Записати / Змінити / Скасувати» → SQLite.
Google Sheets — необов'язкове дзеркало, не основна база.

Чотири рахунки: особисті/робочі × готівка/картка.
Типи: витрата, дохід, переказ, початковий залишок. Баланс рахується з усіх типів, а місяць — без початкових залишків.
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
python supervisor.py
```

На Windows можна запускати `start_bot.cmd` або `start_bot.ps1`. `supervisor.py` автоматично перезапускає бота після аварійного завершення, збільшує паузу між повторними падіннями й пише журнал рестартів у `logs/supervisor.log`, а traceback бота — у `logs/bot.log`. Помилка конфігурації зупиняє перезапуск, щоб не крутити нескінченний цикл на зламаному `.env`.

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
4. Запусти `python supervisor.py`, `start_bot.cmd` або `start_bot.ps1`. Текстом уже можна: `витрата 70 євро топливо Туарег, особисті готівка` → кнопки → `/balance`. Не вказаний тип бот перепитує.
5. Початкові залишки додай через `/init`: обери рахунок кнопкою, введи суму й підтвердь. Старий короткий формат теж працює: `/init 7000 рабочая наличка`. Вони не потрапляють у `/month`.
6. Голос: постав `ffmpeg` і `pip install -r requirements-voice.txt`. Якщо є `OPENROUTER_API_KEY`, бот використовує `OPENROUTER_AUDIO_MODEL` для розпізнавання аудіо, а при помилці переходить на faster-whisper (`small`). Деталі — у `VOICE.md`.
7. Складні фрази на кшталт «сьогодні заправив Туарег…»: додай `GEMINI_API_KEY` (той самий ключ, що в складі, можна). Модель — `GEMINI_MODEL`. Без ключа лишається локальний розбір коротких фраз.
8. Свої авто без Gemini допиши в `CAR_ALIASES` у `nlp_finance.py`.
9. Таблиця — лише якщо потрібне дзеркало:
   - нова таблиця, не аркуш Tires і не стара «Бухгалтерія»;
   - service account JSON поруч із ботом, файл у git не класти;
   - поділитись таблицею з email сервісного акаунта як Editor;
   - `GOOGLE_SHEETS_ID` і `GOOGLE_CREDENTIALS_FILE` у `.env`;
   - один раз на порожньому рядку 1: `python sheets_mirror.py --init`.
   - Далі бот пише з рядка 3 і рядок 1 не чіпає.

`python bot.py --check` показує, чого ще бракує.

## Не входить у v1

Міст зі складом (продаж лота → дохід тут). Інша валюта, крім євро.
