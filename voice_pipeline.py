"""Голос Telegram → ffmpeg → faster-whisper.

Модель одна на процес. Коротка фраза на CPU має лишатися в межах секунд, не хвилин.
`WHISPER_ENGINE=openai` лишає старий PyTorch-шлях, він на процесорі значно повільніший.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import shutil
import tempfile
import threading
import time
import urllib.error
import urllib.request

import config

log = logging.getLogger(__name__)

_model = None
_runtime: dict[str, str] = {}
_lock = threading.Lock()

_INITIAL_PROMPT = (
    "Фінансова операція. Витрата, расход, дохід, доход, приход, заработал, "
    "переказ, перевод, євро, евро, особисті, личные, робочі, рабочие, "
    "готівка, наличные, каса, касса, картка, карта, безнал."
)
_VAD_PARAMETERS = {
    "min_speech_duration_ms": 100,
    "min_silence_duration_ms": 500,
    "speech_pad_ms": 300,
}


class VoiceError(RuntimeError):
    pass


def ffmpeg_cmd(src: str, dst: str) -> list[str]:
    return ["ffmpeg", "-y", "-i", src, "-ar", "16000", "-ac", "1", dst]


def resolve_device(requested: str, cuda_count: int) -> str:
    if requested in {"cpu", "cuda"}:
        return requested
    return "cuda" if cuda_count > 0 else "cpu"


def resolve_compute_type(requested: str, device: str) -> str:
    if requested and requested != "auto":
        return requested
    return "float16" if device == "cuda" else "int8"


def cpu_threads(requested: int) -> int:
    if requested > 0:
        return requested
    count = os.cpu_count() or 4
    return max(1, min(8, count))


def ffmpeg_to_wav(src: str, dst: str) -> None:
    if not shutil.which("ffmpeg"):
        raise VoiceError("Немає ffmpeg у PATH. Поки можна писати текстом.")
    import subprocess

    completed = subprocess.run(
        ffmpeg_cmd(src, dst),
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        log.warning("ffmpeg: %s", (completed.stderr or "")[-400:])
        raise VoiceError("ffmpeg не зміг конвертувати голос.")


def _cuda_count() -> int:
    try:
        import ctranslate2
    except ImportError:
        return 0
    try:
        return int(ctranslate2.get_cuda_device_count())
    except Exception:
        return 0


def _load_faster():
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise VoiceError(
            "Пакет faster-whisper не встановлено. Постав: pip install -r requirements-voice.txt"
        ) from exc
    device = resolve_device(config.WHISPER_DEVICE, _cuda_count())
    compute_type = resolve_compute_type(config.WHISPER_COMPUTE_TYPE, device)
    threads = cpu_threads(config.WHISPER_CPU_THREADS)
    log.info(
        "вантажу faster-whisper model=%s device=%s compute=%s threads=%s",
        config.WHISPER_MODEL,
        device,
        compute_type,
        threads,
    )
    try:
        model = WhisperModel(
            config.WHISPER_MODEL,
            device=device,
            compute_type=compute_type,
            cpu_threads=threads,
        )
    except ValueError as exc:
        if device != "cuda" or compute_type != "float16" or "float16" not in str(exc):
            raise
        compute_type = "int8"
        log.warning("float16 на цій CUDA недоступний, вантажу int8")
        model = WhisperModel(
            config.WHISPER_MODEL,
            device=device,
            compute_type=compute_type,
            cpu_threads=threads,
        )
    _runtime.update(engine="faster", device=device, compute_type=compute_type)
    return model


def _load_openai():
    try:
        import whisper
    except ImportError as exc:
        raise VoiceError(
            "Пакет openai-whisper не встановлено. На CPU він повільний; лиши WHISPER_ENGINE=faster."
        ) from exc
    log.info("вантажу openai-whisper model=%s (на CPU це може тривати довго)", config.WHISPER_MODEL)
    _runtime.update(engine="openai", device="cpu", compute_type="fp32")
    return whisper.load_model(config.WHISPER_MODEL)


def _model_unlocked():
    global _model
    if _model is None:
        engine = config.WHISPER_ENGINE
        if engine == "faster":
            _model = _load_faster()
        elif engine == "openai":
            _model = _load_openai()
        else:
            raise VoiceError("WHISPER_ENGINE має бути faster або openai.")
    return _model


def _language_arg(language: str | None) -> str | None:
    if not language or language == "auto":
        return None
    return language


def _openrouter_transcribe(path: str, language: str | None) -> str:
    """Use OpenRouter's audio model when configured, without loading local Whisper."""
    with open(path, "rb") as audio_file:
        encoded = base64.b64encode(audio_file.read()).decode("ascii")
    payload = {
        "model": config.OPENROUTER_AUDIO_MODEL,
        "input_audio": {"data": encoded, "format": "wav"},
        "prompt": _INITIAL_PROMPT,
    }
    detected_language = _language_arg(language)
    if detected_language:
        payload["language"] = detected_language
    request = urllib.request.Request(
        "https://openrouter.ai/api/v1/audio/transcriptions",
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {config.OPENROUTER_API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            result = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        raise VoiceError(f"OpenRouter audio {exc.code}: {detail}") from exc
    text = (result.get("text") or "").strip()
    if not text:
        raise VoiceError("OpenRouter audio не повернув текст.")
    log.info("OpenRouter audio model=%s, символів %s", config.OPENROUTER_AUDIO_MODEL, len(text))
    return text


def _faster_text(model, path: str, *, vad: bool, language: str | None) -> str:
    segments, info = model.transcribe(
        path,
        language=_language_arg(language),
        beam_size=config.WHISPER_BEAM_SIZE,
        temperature=(0.0, 0.2, 0.4),
        vad_filter=vad,
        vad_parameters=_VAD_PARAMETERS,
        condition_on_previous_text=False,
        without_timestamps=True,
        initial_prompt=_INITIAL_PROMPT,
    )
    text = " ".join(segment.text.strip() for segment in segments if segment.text.strip()).strip()
    log.info(
        "faster-whisper language=%s p=%.2f vad=%s",
        getattr(info, "language", "?"),
        float(getattr(info, "language_probability", 0.0) or 0.0),
        vad,
    )
    return text


def transcribe_wav(path: str, language: str | None = None) -> str:
    started = time.perf_counter()
    if config.OPENROUTER_API_KEY:
        try:
            return _openrouter_transcribe(path, language)
        except Exception:
            log.warning("OpenRouter audio не спрацював, переходжу на локальний Whisper", exc_info=True)
    with _lock:
        model = _model_unlocked()
        if config.WHISPER_ENGINE == "openai":
            result = model.transcribe(
                path,
                fp16=False,
                language=_language_arg(language),
                initial_prompt=_INITIAL_PROMPT,
                temperature=(0.0, 0.2, 0.4),
            )
            text = (result.get("text") or "").strip()
        else:
            text = _faster_text(model, path, vad=True, language=language)
            if not text:
                text = _faster_text(model, path, vad=False, language=language)
    log.info("розпізнано за %.1f с, символів %s", time.perf_counter() - started, len(text))
    return text


def warmup() -> None:
    started = time.perf_counter()
    with _lock:
        _model_unlocked()
    log.info(
        "голос готовий: engine=%s model=%s device=%s compute=%s за %.1f с",
        _runtime.get("engine", config.WHISPER_ENGINE),
        config.WHISPER_MODEL,
        _runtime.get("device", "?"),
        _runtime.get("compute_type", "?"),
        time.perf_counter() - started,
    )


async def transcribe_file_id(bot, file_id: str, language: str | None = None) -> str:
    with tempfile.TemporaryDirectory(prefix="finvoice-") as tmp:
        ogg = os.path.join(tmp, "audio.ogg")
        wav = os.path.join(tmp, "audio.wav")
        tg_file = await bot.get_file(file_id)
        await tg_file.download_to_drive(ogg)
        await asyncio.to_thread(ffmpeg_to_wav, ogg, wav)
        return await asyncio.to_thread(transcribe_wav, wav, language)


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if len(argv) < 2:
        print("Використання: python voice_pipeline.py audio.wav")
        return 2
    try:
        warmup()
        started = time.perf_counter()
        text = transcribe_wav(argv[1])
    except VoiceError as exc:
        print(exc)
        return 1
    print(text)
    print(f"розпізнавання {time.perf_counter() - started:.1f} с")
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main(sys.argv))
