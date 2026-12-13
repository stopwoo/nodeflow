"""설계서 13-13: 지원 DB, 연결 관리, 연결 시험, db.read 최대 건수."""

from __future__ import annotations

import json
import socket

import pytest
from fastapi.testclient import TestClient

from nodeflow.core import dbconn
from nodeflow.core.secrets import Secrets
from nodeflow.server.app import create_app

from test_nodes import call, ctx, make


def _free_port() -> int:
    """아무도 듣지 않는 포트 (연결 거부를 보려고)."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ---------------------------------------------------------------- URL 만들기


@pytest.mark.parametrize("kind,expect", [
    ("postgresql", "postgresql+psycopg://u:p%40ss@db.local:5432/app"),
    ("mysql", "mysql+pymysql://u:p%40ss@db.local:3306/app?charset=utf8mb4"),
    ("oracle", "oracle+oracledb://u:p%40ss@db.local:1521?service_name=app"),
])
def test_build_url_for_each_kind(kind, expect):
    url = dbconn.build_url({"kind": kind, "host": "db.local", "database": "app", "user": "u", "password": "p@ss"})
    assert url.render_as_string(hide_password=False) == expect  # 비밀번호의 @도 URL 규칙대로 감싼다


def test_build_url_mssql_and_sqlite(tmp_path):
    url = dbconn.build_url({"kind": "mssql", "host": "h", "port": 14330, "database": "d", "user": "u",
                            "options": {"driver": "ODBC Driver 17 for SQL Server"}})
    s = url.render_as_string(hide_password=False)
    assert s.startswith("mssql+pyodbc://u@h:14330/d?") and "TrustServerCertificate=yes" in s
    assert dbconn.build_url({"kind": "sqlite", "path": "x/a.db"}, tmp_path) == "sqlite:///" + (tmp_path / "x/a.db").as_posix()
    with pytest.raises(dbconn.ConnError, match="host"):
        dbconn.build_url({"kind": "postgresql", "database": "d", "user": "u"})
    with pytest.raises(dbconn.ConnError, match="지원하지 않는"):
        dbconn.build_url({"kind": "db2", "host": "h"})


def test_old_url_strings_still_work(kit):
    assert kit.env.secrets.connection("demo").startswith("sqlite:///")


# ---------------------------------------------------------------- 연결 시험


def test_connection_test_sqlite_ok(kit):
    res = dbconn.test_connection(kit.env.secrets.raw_connection("demo"), kit.env.secrets.root)
    assert res["ok"], res
    assert [s["step"] for s in res["steps"]] == ["설정", "드라이버", "주소", "계정", "시험 쿼리"]


def test_connection_test_stops_at_address_step():
    port = _free_port()
    res = dbconn.test_connection({"kind": "postgresql", "host": "127.0.0.1", "port": port,
                                  "database": "d", "user": "u", "password": "secret-pw"}, timeout=2)
    assert not res["ok"] and res["failed_step"] == "주소"
    # 거부인지 시간 초과인지는 OS마다 다르다 (윈도는 거부된 연결을 몇 번 다시 시도한다)
    assert any(w in res["steps"][-1]["message"] for w in ("거부", "답하지 않습니다", "닿지"))
    assert [s["step"] for s in res["steps"]] == ["설정", "드라이버", "주소"]
    assert "secret-pw" not in json.dumps(res)


def test_connection_test_reports_missing_fields_and_driver(monkeypatch):
    res = dbconn.test_connection({"kind": "mysql", "host": "h"})
    assert res["failed_step"] == "설정" and "database" in res["steps"][0]["message"]
    monkeypatch.setitem(dbconn.KINDS["mysql"], "module", "no_such_driver_xyz")
    res = dbconn.test_connection({"kind": "mysql", "host": "h", "database": "d", "user": "u"})
    assert res["failed_step"] == "드라이버" and "uv pip install" in res["steps"][-1]["message"]


# ---------------------------------------------------------------- 연결 관리 API


def test_connection_api_keeps_password_secret(kit):
    with TestClient(create_app(env=kit.env)) as client:
        res = client.put("/api/connections/Sales_MySQL", json={
            "kind": "mysql", "host": "10.0.0.5", "port": "3306", "database": "sales", "user": "reader",
            "password": "top-secret-1"})
        assert res.status_code == 200, res.text
        listed = {c["name"]: c for c in client.get("/api/connections").json()["connections"]}
        mine = listed["Sales_MySQL"]
        assert mine["has_password"] is True and "password" not in mine and mine["port"] == 3306
        assert "top-secret-1" not in json.dumps(listed)

        # 비밀번호를 비워 두고 다시 저장하면 예전 비밀번호를 그대로 쓴다
        client.put("/api/connections/Sales_MySQL", json={"kind": "mysql", "host": "10.0.0.6", "database": "sales",
                                                        "user": "reader", "password": ""})
        saved = json.loads((kit.env.secrets.root / "secrets.json").read_text(encoding="utf-8"))
        assert saved["connections"]["Sales_MySQL"]["password"] == "top-secret-1"
        assert saved["connections"]["Sales_MySQL"]["host"] == "10.0.0.6"

        # 이름 바꾸기, 같은 이름 막기, 지우기
        assert client.put("/api/connections/Sales", json={"old_name": "Sales_MySQL", "kind": "mysql", "host": "h",
                                                         "database": "sales", "user": "r"}).status_code == 200
        names = [c["name"] for c in client.get("/api/connections").json()["connections"]]
        assert "Sales" in names and "Sales_MySQL" not in names
        assert client.put("/api/connections/bad name", json={"kind": "sqlite", "path": "a.db"}).status_code == 400
        assert client.delete("/api/connections/Sales").status_code == 200

        kinds = {k["kind"]: k for k in client.get("/api/connections").json()["kinds"]}
        assert set(kinds) == {"sqlite", "postgresql", "mysql", "oracle", "mssql"}


def test_connection_test_api_uses_saved_password(kit):
    port = _free_port()
    with TestClient(create_app(env=kit.env)) as client:
        client.put("/api/connections/pg", json={"kind": "postgresql", "host": "127.0.0.1", "port": port,
                                                "database": "d", "user": "u", "password": "pw-123456"})
        res = client.post("/api/connections/test", json={"name": "pg"}).json()
        assert res["failed_step"] == "주소"
        res = client.post("/api/connections/test", json={"name": "demo"}).json()
        assert res["ok"], res


def test_logs_hide_db_password_but_not_host():
    s = Secrets({"connections": {"x": {"kind": "mysql", "host": "db-host-name", "database": "d", "user": "u",
                                       "password": "pw-abcdef"},
                                 "y": "postgresql://u:url-pass-1@h/d"}})
    vals = s.values()
    assert "pw-abcdef" in vals and "url-pass-1" in vals and "db-host-name" not in vals


# ---------------------------------------------------------------- db.read 최대 건수


def test_db_read_max_rows(kit):
    node = make(kit, "db.read", {"sql": "SELECT * FROM users", "max_rows": 1})
    res = call(node, {}, ctx(kit))
    assert res.outputs["count"] == 1 and res.outputs["truncated"] is True
    node = make(kit, "db.read", {"sql": "SELECT * FROM users"})
    res = call(node, {}, ctx(kit))
    assert res.outputs["truncated"] is False and node.config["max_rows"] == 1000
    assert any("max_rows" in e for e in make(kit, "db.read", {"sql": "SELECT 1", "max_rows": 0}).validate())
