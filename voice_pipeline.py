"""Голос Telegram → ffmpeg → Whisper. Модель одна на процес, інференс під lock."""

from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
import threading

import config

log = logging.getLogger(__name__)

_model = None
_lock = threading.Lock()


class VoiceError(RuntimeError):
    pass


def ffmpeg_cmd(src: str, dst: str) -> list[str]:
    return ["ffmpeg", "-y", "-i", src, "-ar", "16000", "-ac", "1", dst]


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


def _model_unlocked():
    global _model
    if _model is None:
        try:
            import whisper
        except ImportError as exc:
            raise VoiceError(
                "Пакет openai-whisper не встановлено. Див. VOICE.md. Поки можна писати текстом."
            ) from exc
        log.info("завантажую whisper model=%s", config.WHISPER_MODEL)
        _model = whisper.load_model(config.WHISPER_MODEL)
    return _model


def transcribe_wav(path: str) -> str:
    with _lock:
        model = _model_unlocked()
        result = model.transcribe(path, fp16=False)
    return (result.get("text") or "").strip()


async def transcribe_file_id(bot, file_id: str) -> str:
    with tempfile.TemporaryDirectory(prefix="finvoice-") as tmp:
        ogg = os_path(tmp, "audio.ogg")
        wav = os_path(tmp, "audio.wav")
        tg_file = await bot.get_file(file_id)
        await tg_file.download_to_drive(ogg)
        await asyncio.to_thread(ffmpeg_to_wav, ogg, wav)
        return await asyncio.to_thread(transcribe_wav, wav)


def os_path(directory: str, name: str) -> str:
    import os

    return os.path.join(directory, name)
