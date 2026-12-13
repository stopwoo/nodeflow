"""연습용 가짜 DB 만들기 (실제 회사 데이터는 쓰지 않는다)."""

from __future__ import annotations

from sqlalchemy import text

from nodeflow.nodes.db import get_engine

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY, name TEXT, dept TEXT, position TEXT, team_leader TEXT)""",
    """CREATE TABLE IF NOT EXISTS devices (
        device_id TEXT PRIMARY KEY, user_id TEXT, name TEXT, kind TEXT, status TEXT)""",
    """CREATE TABLE IF NOT EXISTS requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, device_id TEXT, reason TEXT,
        approvers TEXT, status TEXT, created_at TEXT)""",
]

USERS = [
    ("u1", "홍길동", "생산기술팀", "선임", "김팀장"),
    ("u2", "이영희", "품질팀", "책임", "박팀장"),
    ("u3", "박철수", "설비팀", "사원", "최팀장"),
]

DEVICES = [
    ("D-101", "u1", "USB 메모리 64GB", "usb", "active"),
    ("D-102", "u1", "외장 SSD 1TB", "ssd", "active"),
    ("D-103", "u1", "구형 외장 HDD", "hdd", "stopped"),
    ("D-201", "u2", "USB 메모리 32GB", "usb", "active"),
]


def seed_demo(url: str) -> None:
    eng = get_engine(url)
    with eng.begin() as conn:
        for sql in SCHEMA:
            conn.execute(text(sql))
        for u in USERS:
            conn.execute(
                text("INSERT OR IGNORE INTO users VALUES (:id, :name, :dept, :position, :leader)"),
                dict(zip(("id", "name", "dept", "position", "leader"), u)),
            )
        for d in DEVICES:
            conn.execute(
                text("INSERT OR IGNORE INTO devices VALUES (:device_id, :user_id, :name, :kind, :status)"),
                dict(zip(("device_id", "user_id", "name", "kind", "status"), d)),
            )
