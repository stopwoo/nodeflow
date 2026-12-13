"""Run(실행 상태) 저장: SQLite 파일 하나 (설계서 6장)."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

_COLUMNS = ("run_id", "pipeline", "ref", "version", "status", "started_at", "updated_at")


def now() -> str:
    return datetime.now().isoformat(timespec="milliseconds")


class RunStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute(
            """CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                pipeline TEXT, ref TEXT, version TEXT, status TEXT,
                started_at TEXT, updated_at TEXT,
                body TEXT
            )"""
        )
        self._db.commit()

    def save(self, run: dict) -> None:
        run["updated_at"] = now()
        body = json.dumps(run, ensure_ascii=False, default=str)
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO runs (run_id, pipeline, ref, version, status, started_at, updated_at, body)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                tuple(run.get(c) for c in _COLUMNS) + (body,),
            )
            self._db.commit()

    def get(self, run_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT body FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {', '.join(_COLUMNS)} FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(zip(_COLUMNS, r)) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._db.close()
