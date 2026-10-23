"""Keep the Telegram bot running and restart it after an unexpected exit."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import signal
import subprocess
import sys
from threading import Event
import time

import backup
import config


ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "logs"
LOG_FILE = LOG_DIR / "supervisor.log"
BOT_LOG_FILE = LOG_DIR / "bot.log"
CONFIG_ERROR_EXIT = 78
INITIAL_DELAY = 5
MAX_DELAY = 60
STABLE_SECONDS = 300


def configure_logging() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("finance.supervisor")
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return logger
    formatter = logging.Formatter("%(asctime)s %(levelname)s: %(message)s")
    file_handler = RotatingFileHandler(
        LOG_FILE,
        maxBytes=2_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    return logger


def _terminate(child: subprocess.Popen[bytes], logger: logging.Logger) -> None:
    if child.poll() is not None:
        return
    logger.info("зупиняю дочірній процес")
    child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        logger.warning("бот не завершився за 10 секунд, примусово зупиняю")
        child.kill()
        child.wait()


def _run_backup(logger: logging.Logger) -> None:
    try:
        result = backup.maintain(db_path=config.DB_PATH, backup_dir=config.BACKUP_DIR)
        if result.created:
            logger.info("створено щоденний бекап %s", result.created)
        if result.removed:
            logger.info("видалено старих бекапів: %s", result.removed)
    except Exception:
        logger.exception("не вдалося створити бекап")


def _wait_for_child(child: subprocess.Popen[bytes], logger: logging.Logger) -> int:
    while True:
        try:
            return child.wait(timeout=60)
        except subprocess.TimeoutExpired:
            _run_backup(logger)


def run() -> int:
    logger = configure_logging()
    _run_backup(logger)
    delay = INITIAL_DELAY
    stop_event = Event()
    child: subprocess.Popen[bytes] | None = None

    def stop_handler(signum, _frame) -> None:
        stop_event.set()
        if child is not None:
            _terminate(child, logger)

    signal.signal(signal.SIGINT, stop_handler)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, stop_handler)

    while not stop_event.is_set():
        started = time.monotonic()
        logger.info("запускаю bot.py")
        with BOT_LOG_FILE.open("a", encoding="utf-8", buffering=1) as bot_log:
            child = subprocess.Popen(
                [sys.executable, "-u", "bot.py"],
                cwd=ROOT,
                stdout=bot_log,
                stderr=subprocess.STDOUT,
            )
            return_code = _wait_for_child(child, logger)
        uptime = time.monotonic() - started
        child = None
        if stop_event.is_set() or return_code == 0:
            logger.info("бот завершився штатно, supervisor зупинено")
            return 0
        if return_code == CONFIG_ERROR_EXIT:
            logger.error("помилка конфігурації, автоматичний рестарт зупинено")
            return return_code
        logger.error("бот завершився з кодом %s; рестарт через %s с", return_code, delay)
        if stop_event.wait(delay):
            logger.info("supervisor зупинено")
            return 0
        delay = INITIAL_DELAY if uptime >= STABLE_SECONDS else min(delay * 2, MAX_DELAY)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
