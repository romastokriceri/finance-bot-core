# Голос

Пайплайн: Telegram ogg → `ffmpeg` (16 kHz, моно) → **OmniRouters audio model** або локальний **faster-whisper**.
OmniRouters є основним шляхом, якщо задані ключ і доступна модель; локальна модель вантажиться один раз і є резервом.

`openai-whisper` зі складу на процесорі для кількох секунд аудіо легко йде в хвилини: PyTorch, велика модель (`medium` / `large`) і перебір варіантів тексту. Локальний fallback — faster-whisper, модель `small`, `beam=5` і int8 на CPU. Це трохи повільніше за `base`, але помітно краще тримає українську та російську.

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
WHISPER_MODEL=small
WHISPER_DEVICE=auto
WHISPER_COMPUTE_TYPE=auto
WHISPER_BEAM_SIZE=5
WHISPER_LANGUAGE=auto
```

`auto` бере відеокарту NVIDIA, якщо вона є, інакше процесор. Модель `small` (приблизно 460 МБ) скачається лише під час першого переходу на локальний fallback.

`WHISPER_LANGUAGE=auto` визначає мову кожного голосового повідомлення незалежно від мови інтерфейсу. Якщо користувач говорить лише однією мовою, можна поставити `uk`, `ru` або `de` для стабільнішого розпізнавання. `medium` і `large` на CPU знову стають повільними.

Якщо задані `OMNIROUTERS_API_KEY` і `OMNIROUTERS_AUDIO_MODEL`, голос спочатку проходить через OmniRouters. `OMNIROUTERS_AUDIO_PROTOCOL=transcriptions` використовує STT endpoint, а `chat` — audio-native модель через `/chat/completions`. При недоступності API бот автоматично повертається до локального faster-whisper.

Перевірка на готовому файлі:

```bash
python voice_pipeline.py sample.wav
```

У логах буде рядок `розпізнано за … с`.

## Старий рушій

`WHISPER_ENGINE=openai` і `pip install --no-build-isolation -r requirements-voice-openai.txt` — це шлях як у `car-wheel-bot` (macOS 12, Python 3.9, без faster-whisper). На звичайному ноутбуці він і дає ті кілька хвилин на коротку фразу.
