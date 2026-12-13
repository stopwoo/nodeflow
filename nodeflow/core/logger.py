"""노드 단위 실행 로그: run 하나당 JSON Lines 파일 하나 (data/logs/<run_id>.jsonl)."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from nodeflow.core.store import now

MAX_STR = 500
MAX_ITEMS = 30
MAX_DEPTH = 6


def shorten(v: Any, depth: int = 0) -> Any:
    """긴 값은 앞부분만 남긴다."""
    if depth > MAX_DEPTH:
        return "…"
    if isinstance(v, str):
        return v if len(v) <= MAX_STR else v[:MAX_STR] + f"…(+{len(v) - MAX_STR}자)"
    if isinstance(v, dict):
        items = list(v.items())
        out = {str(k): shorten(x, depth + 1) for k, x in items[:MAX_ITEMS]}
        if len(items) > MAX_ITEMS:
            out["…"] = f"+{len(items) - MAX_ITEMS}개"
        return out
    if isinstance(v, (list, tuple)):
        out_l = [shorten(x, depth + 1) for x in list(v)[:MAX_ITEMS]]
        if len(v) > MAX_ITEMS:
            out_l.append(f"…(+{len(v) - MAX_ITEMS}개)")
        return out_l
    if v is None or isinstance(v, (int, float, bool)):
        return v
    return repr(v)[:MAX_STR]


class RunLogger:
    def __init__(self, logs_dir: Path, run_id: str, secret_values: list[str] | None = None):
        self.path = Path(logs_dir) / f"{run_id}.jsonl"
        self.run_id = run_id
        self._secrets = sorted(set(secret_values or []), key=len, reverse=True)
        self._lock = threading.Lock()

    def _redact(self, text: str) -> str:
        for s in self._secrets:
            if s in text:
                text = text.replace(s, "***")
        return text

    def write(self, entry: dict) -> None:
        record = {"ts": now(), "run_id": self.run_id, **shorten(entry)}
        line = self._redact(json.dumps(record, ensure_ascii=False, default=str))
        with self._lock:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")

    def event(self, event: str, **fields: Any) -> None:
        self.write({"event": event, **fields})


def read_log(logs_dir: Path, run_id: str) -> list[dict]:
    path = Path(logs_dir) / f"{run_id}.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out
