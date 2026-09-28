# Голос (Whisper)

Пайплайн: Telegram ogg → `ffmpeg` (16 kHz, моно, wav) → один процес `openai-whisper`.
Модель вантажиться один раз і розпізнає під lock, у фоновому потоці, щоб не стопорити polling.

Текст у боті працює без цього файла. Голос — ні.

## Що поставити

1. `ffmpeg` у PATH.
   - Windows: `winget install Gyan.FFmpeg`
   - macOS: `brew install ffmpeg`
2. Окреме оточення і:

```bash
pip install --no-build-isolation -r requirements-voice.txt
```

## macOS 12 + Python 3.9

Так само, як у складі `car-wheel-bot`:

- пакет `openai-whisper==20240930`, не `faster-whisper`
- `numpy<2`
- `torch` у вузькому діапазоні, який уже зібраний у тебе локально
- `pip install --no-build-isolation`

Якщо піни з `requirements-voice.txt` не стають, скопіюй рядки `whisper` / `torch` / `numpy` / `setuptools` зі свого `car-wheel-bot/requirements.txt` і нотатки з `VOICE.md` того репозиторію. Цей каркас зібраний за описом, без копії тих файлів.

`WHISPER_MODEL` за замовчуванням `base`. Перший голос скачає модель у кеш Whisper (`~/.cache/whisper`).
