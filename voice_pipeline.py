"""Голос Telegram → ffmpeg → faster-whisper.

Модель одна на процес. Коротка фраза на CPU має лишатися в межах секунд, не хвилин.
`WHISPER_ENGINE=openai` лишає старий PyTorch-шлях, він на процесорі значно повільніший.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
import threading
import time

import config

log = logging.getLogger(__name__)

_model = None
_runtime: dict[str, str] = {}
_lock = threading.Lock()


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


def _faster_text(model, path: str, *, vad: bool) -> str:
    segments, info = model.transcribe(
        path,
        beam_size=config.WHISPER_BEAM_SIZE,
        temperature=0.0,
        vad_filter=vad,
        condition_on_previous_text=False,
        without_timestamps=True,
    )
    text = "".join(segment.text for segment in segments).strip()
    log.info(
        "faster-whisper language=%s p=%.2f vad=%s",
        getattr(info, "language", "?"),
        float(getattr(info, "language_probability", 0.0) or 0.0),
        vad,
    )
    return text


def transcribe_wav(path: str) -> str:
    started = time.perf_counter()
    with _lock:
        model = _model_unlocked()
        if config.WHISPER_ENGINE == "openai":
            result = model.transcribe(path, fp16=False)
            text = (result.get("text") or "").strip()
        else:
            text = _faster_text(model, path, vad=True)
            if not text:
                text = _faster_text(model, path, vad=False)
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


async def transcribe_file_id(bot, file_id: str) -> str:
    with tempfile.TemporaryDirectory(prefix="finvoice-") as tmp:
        ogg = os.path.join(tmp, "audio.ogg")
        wav = os.path.join(tmp, "audio.wav")
        tg_file = await bot.get_file(file_id)
        await tg_file.download_to_drive(ogg)
        await asyncio.to_thread(ffmpeg_to_wav, ogg, wav)
        return await asyncio.to_thread(transcribe_wav, wav)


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
