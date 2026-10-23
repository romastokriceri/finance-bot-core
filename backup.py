"""Щоденний SQLite-бекап і тижневе прибирання старих локальних копій."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import os
import sqlite3
import tempfile

import config
import db


@dataclass
class MaintenanceResult:
    created: Path | None = None
    removed: int = 0


def maintain(*, now: datetime | None = None, db_path: str | None = None, backup_dir: str | None = None) -> MaintenanceResult:
    if not config.BACKUP_ENABLED:
        return MaintenanceResult()
    current = now or datetime.now(config.zone())
    source = db_path or config.DB_PATH
    folder = Path(backup_dir or config.BACKUP_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{Path(source).stem}-{current.date().isoformat()}.sqlite3"
    result = MaintenanceResult()
    if not target.exists():
        result.created = create_backup(source, target)
    if current.weekday() == 6:
        result.removed = prune_to_latest(folder)
    return result


def create_backup(source: str, target: Path) -> Path:
    """Копіює узгоджений стан SQLite, включно з WAL, через backup API."""
    db.init_db(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    os.close(fd)
    try:
        source_conn = sqlite3.connect(source)
        target_conn = sqlite3.connect(temporary)
        try:
            source_conn.backup(target_conn)
            target_conn.commit()
        finally:
            target_conn.close()
            source_conn.close()
        os.replace(temporary, target)
        return target
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def prune_to_latest(folder: Path) -> int:
    copies = sorted(folder.glob("*.sqlite3"), key=lambda item: item.stat().st_mtime, reverse=True)
    if len(copies) <= 1:
        return 0
    removed = 0
    for old in copies[1:]:
        old.unlink()
        removed += 1
    return removed


def main() -> int:
    result = maintain()
    if result.created:
        print(f"Створено: {result.created}")
    if result.removed:
        print(f"Видалено старих копій: {result.removed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
