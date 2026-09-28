# Голос

Пайплайн: Telegram ogg → `ffmpeg` (16 kHz, моно) → **faster-whisper**.
Модель вантажиться один раз під час старту бота і далі сидить у пам'яті.

`openai-whisper` зі складу на процесорі для кількох секунд аудіо легко йде в хвилини: PyTorch, велика модель (`medium` / `large`) і перебір варіантів тексту. Тут за замовчуванням інший рушій, модель `base`, один прохід (`beam=1`) і int8 на CPU. Після першого завантаження коротка фраза має бути близько секунди, не чотирьох хвилин.

Текст у боті працює і без цього пакета.

## Що поставити

1. `ffmpeg` у PATH.
   - Windows: `winget install Gyan.FFmpeg`
   - macOS: `brew install ffmpeg`
2. У оточенні бота:

```bash
pip install -r requirements-voice.txt
```

3. У `.env`:

```
WHISPER_ENGINE=faster
WHISPER_MODEL=base
WHISPER_DEVICE=auto
WHISPER_COMPUTE_TYPE=auto
WHISPER_BEAM_SIZE=1
```

`auto` бере відеокарту NVIDIA, якщо вона є, інакше процесор. Перший запуск скачає модель `base` (близько 150 МБ) у кеш Hugging Face.

Якщо `base` плутає українську, російську і німецьку, постав `WHISPER_MODEL=small`. `medium` і `large` на CPU знову стають повільними.

Перевірка на готовому файлі:

```bash
python voice_pipeline.py sample.wav
```

У логах буде рядок `розпізнано за … с`.

## Старий рушій

`WHISPER_ENGINE=openai` і `pip install --no-build-isolation -r requirements-voice-openai.txt` — це шлях як у `car-wheel-bot` (macOS 12, Python 3.9, без faster-whisper). На звичайному ноутбуці він і дає ті кілька хвилин на коротку фразу.
