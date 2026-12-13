"""DB 연결 (설계서 13-13): 지원 DB 종류, 연결 정보 -> SQLAlchemy URL, 연결 시험.

연결 정보는 secrets.json의 connections에 이름을 붙여 둔다. 파이프라인 노드에는 이름만 적는다.

  "connections": {
    "demo": "sqlite:///data/demo.db",                       # 예전 방식: URL 그대로 (계속 쓸 수 있음)
    "Sales_MySQL": {"kind": "mysql", "host": "10.0.0.5", "port": 3306,
                   "database": "sales", "user": "reader", "password": "..."}
  }
"""

from __future__ import annotations

import importlib
import re
import socket
import time
from pathlib import Path
from typing import Any

# 1차 지원 DB. fields: 화면에 보일 칸, required: 꼭 필요한 칸
KINDS: dict[str, dict[str, Any]] = {
    "sqlite": {
        "label": "SQLite", "dialect": "sqlite", "module": "sqlite3", "pip": None, "driver": "파이썬 기본 내장",
        "default_port": None, "fields": ["path"], "required": ["path"],
    },
    "postgresql": {
        "label": "PostgreSQL", "dialect": "postgresql+psycopg", "module": "psycopg", "pip": "psycopg[binary]",
        "driver": "psycopg", "default_port": 5432,
        "fields": ["host", "port", "database", "user", "password"], "required": ["host", "database", "user"],
    },
    "mysql": {
        "label": "MySQL / MariaDB", "dialect": "mysql+pymysql", "module": "pymysql", "pip": "pymysql",
        "driver": "PyMySQL", "default_port": 3306,
        "fields": ["host", "port", "database", "user", "password"], "required": ["host", "database", "user"],
    },
    "oracle": {
        "label": "Oracle", "dialect": "oracle+oracledb", "module": "oracledb", "pip": "oracledb",
        "driver": "oracledb (thin 모드, 클라이언트 설치 없음)", "default_port": 1521,
        "fields": ["host", "port", "database", "user", "password"], "required": ["host", "database", "user"],
        "database_label": "서비스 이름 (service_name)",
    },
    "mssql": {
        "label": "MS SQL Server", "dialect": "mssql+pyodbc", "module": "pyodbc", "pip": "pyodbc",
        "driver": "pyodbc (+ Microsoft ODBC Driver for SQL Server)", "default_port": 1433,
        "fields": ["host", "port", "database", "user", "password"], "required": ["host", "database", "user"],
    },
}

TEST_SQL = {"oracle": "SELECT 1 FROM DUAL"}
MASK = "********"
CONNECT_TIMEOUT = 5


class ConnError(Exception):
    pass


def normalize(value: Any) -> dict:
    """secrets.json의 연결 값 하나를 dict로. 예전 방식(URL 문자열)은 kind 'url'."""
    if isinstance(value, str):
        return {"kind": "url", "url": value}
    if isinstance(value, dict):
        return dict(value)
    raise ConnError("연결 정보는 URL 문자열이나 {kind, host, ...} 모양이어야 합니다")


def _mssql_driver(options: dict) -> str:
    if options.get("driver"):
        return str(options["driver"])
    try:
        import pyodbc

        found = sorted((d for d in pyodbc.drivers() if re.match(r"ODBC Driver \d+ for SQL Server", d)),
                       key=lambda d: int(re.findall(r"\d+", d)[0]))
        if found:
            return found[-1]
    except Exception:
        pass
    return "ODBC Driver 18 for SQL Server"


def build_url(value: Any, root: Path | str = "."):
    """연결 정보 -> SQLAlchemy URL (문자열 또는 URL 객체). 비밀번호는 URL 규칙대로 감싼다."""
    from sqlalchemy.engine import URL

    c = normalize(value)
    kind = c.get("kind")
    if kind == "url":
        return _sqlite_abs(str(c.get("url") or ""), Path(root))
    if kind not in KINDS:
        raise ConnError(f"지원하지 않는 DB 종류입니다: {kind}. 고를 수 있는 것: {', '.join(KINDS)}")
    info = KINDS[kind]
    missing = [f for f in info["required"] if not c.get(f)]
    if missing:
        raise ConnError(f"{info['label']} 연결에 필요한 칸이 비었습니다: {', '.join(missing)}")
    options = {str(k): str(v) for k, v in (c.get("options") or {}).items()}
    if kind == "sqlite":
        return _sqlite_abs("sqlite:///" + str(c["path"]), Path(root))
    port = int(c.get("port") or info["default_port"])
    database = c.get("database")
    if kind == "oracle":
        options.setdefault("service_name", str(database))
        database = None
    if kind == "mssql":
        options["driver"] = _mssql_driver(options)
        options.setdefault("TrustServerCertificate", "yes")
    if kind == "mysql":
        options.setdefault("charset", "utf8mb4")
    return URL.create(info["dialect"], username=c.get("user") or None, password=c.get("password") or None,
                      host=c.get("host"), port=port, database=database, query=options)


def _sqlite_abs(url: str, root: Path) -> str:
    prefix = "sqlite:///"
    if url.startswith(prefix) and not url.startswith(prefix + "/") and url != "sqlite:///:memory:":
        rel = url[len(prefix):]
        if not Path(rel).is_absolute():
            full = (root / rel).resolve()
            full.parent.mkdir(parents=True, exist_ok=True)
            url = prefix + full.as_posix()
    return url


def secret_values(value: Any) -> list[str]:
    """로그에서 지워야 할 값: 비밀번호, 그리고 비밀번호가 들어 있을 수 있는 URL."""
    c = normalize(value)
    out = []
    if c.get("password"):
        out.append(str(c["password"]))
    if c.get("url"):
        out.append(str(c["url"]))
        m = re.match(r"^[^:]+://[^:/@]*:([^@]+)@", str(c["url"]))
        if m:
            out.append(m.group(1))
    return out


def public_view(name: str, value: Any) -> dict:
    """화면에 보낼 모양. 비밀번호는 보내지 않고 있다는 것만 알린다."""
    c = normalize(value)
    out = {"name": name, **{k: v for k, v in c.items() if k != "password"}}
    out["has_password"] = bool(c.get("password"))
    if c.get("kind") == "url":
        out["url"] = mask_url(str(c.get("url") or ""))
    return out


def mask_url(url: str) -> str:
    return re.sub(r"^([^:]+://[^:/@]*:)[^@]+@", r"\1" + MASK + "@", url)


def merge_saved(new: dict, old: Any | None) -> dict:
    """저장할 때: 비밀번호 칸을 비워 두면(또는 가린 값 그대로면) 예전 비밀번호를 그대로 쓴다."""
    new = {k: v for k, v in new.items() if k not in ("name", "has_password", "old_name")}
    oldc = normalize(old) if old is not None else {}
    if new.get("kind") == "url":
        if MASK in str(new.get("url") or "") and oldc.get("kind") == "url":
            new["url"] = oldc.get("url")
        return {"kind": "url", "url": new.get("url") or ""}
    if not new.get("password") or new.get("password") == MASK:
        new.pop("password", None)
        if oldc.get("password") and oldc.get("kind") != "url":
            new["password"] = oldc["password"]
    if new.get("port") in ("", None):
        new.pop("port", None)
    else:
        try:
            new["port"] = int(new["port"])
        except (TypeError, ValueError) as e:
            raise ConnError("포트는 숫자여야 합니다") from e
    if not new.get("options"):
        new.pop("options", None)
    kind = new.get("kind")
    if kind not in KINDS:
        raise ConnError(f"지원하지 않는 DB 종류입니다: {kind}")
    keep = set(KINDS[kind]["fields"]) | {"kind", "options"}
    return {k: v for k, v in new.items() if k in keep and v not in ("", None)}


def kinds_view() -> list[dict]:
    out = []
    for kind, info in KINDS.items():
        try:
            importlib.import_module(info["module"])
            installed = True
        except ImportError:
            installed = False
        out.append({"kind": kind, "label": info["label"], "driver": info["driver"], "pip": info["pip"],
                    "default_port": info["default_port"], "fields": info["fields"], "required": info["required"],
                    "database_label": info.get("database_label"), "installed": installed})
    return out


# ---------------------------------------------------------------- 연결 시험

_AUTH = ("password authentication failed", "access denied", "login failed", "ora-01017", "28p01", "(1045",
         "authentication failed", "invalid username/password", "18456")
_DBNAME = ("does not exist", "unknown database", "ora-12514", "cannot open database", "(1049", "4060")


def test_connection(value: Any, root: Path | str = ".", timeout: float = CONNECT_TIMEOUT) -> dict:
    """설정 → 드라이버 → 주소 → 계정 → 시험 쿼리 순서로 붙여 본다. 막힌 단계에서 멈추고 이유를 알려 준다."""
    started = time.monotonic()
    steps: list[dict] = []
    secrets = []

    def add(step: str, ok: bool, message: str) -> None:
        for s in secrets:
            if s:
                message = message.replace(s, MASK)
        steps.append({"step": step, "ok": ok, "message": message})

    def done() -> dict:
        ok = bool(steps) and all(s["ok"] for s in steps)
        return {"ok": ok, "steps": steps, "elapsed_ms": int((time.monotonic() - started) * 1000),
                "failed_step": next((s["step"] for s in steps if not s["ok"]), None)}

    try:
        c = normalize(value)
        secrets = secret_values(c)
        url = build_url(c, root)
    except ConnError as e:
        add("설정", False, str(e))
        return done()
    except Exception as e:  # 잘못된 URL 등
        add("설정", False, f"연결 정보를 읽을 수 없습니다: {e}")
        return done()
    from sqlalchemy.engine import make_url

    try:
        u = make_url(url) if isinstance(url, str) else url
    except Exception as e:
        add("설정", False, f"연결 주소(URL) 모양이 잘못됐습니다: {e}")
        return done()
    kind = c.get("kind")
    if kind == "url":
        backend = u.get_backend_name()
        kind = {"postgresql": "postgresql", "mysql": "mysql", "mariadb": "mysql", "oracle": "oracle",
                "mssql": "mssql", "sqlite": "sqlite"}.get(backend, "url")
    add("설정", True, "필요한 칸이 다 있습니다")

    # 드라이버
    info = KINDS.get(kind)
    if info:
        try:
            importlib.import_module(info["module"])
        except ImportError:
            add("드라이버", False, f"파이썬 드라이버 {info['driver']}가 설치되어 있지 않습니다. "
                                 f"설치: uv pip install \"{info['pip']}\"")
            return done()
        if kind == "mssql":
            import pyodbc

            want = u.query.get("driver") or ""
            if want and want not in pyodbc.drivers():
                add("드라이버", False, f"ODBC 드라이버 '{want}'가 이 컴퓨터에 없습니다. 있는 것: "
                                     f"{', '.join(pyodbc.drivers()) or '없음'}. Microsoft ODBC Driver for SQL Server를 설치하세요")
                return done()
        add("드라이버", True, f"{info['driver']} 사용 가능")

    # 주소
    if kind == "sqlite":
        path = u.database or ":memory:"
        if path != ":memory:" and not Path(path).exists():
            add("주소", True, f"파일이 아직 없습니다: {path}. 처음 쓸 때 새로 만들어집니다 (그래서 로그인 시험은 건너뜀)")
            return done()
        add("주소", True, f"파일 확인: {path}")
    elif u.host:
        port = u.port or (info or {}).get("default_port")
        try:
            with socket.create_connection((u.host, port), timeout=timeout):
                pass
            add("주소", True, f"{u.host}:{port} 에 닿았습니다")
        except socket.gaierror:
            add("주소", False, f"주소 '{u.host}'를 찾을 수 없습니다. 호스트 이름이나 IP를 확인하세요")
            return done()
        except (socket.timeout, TimeoutError):
            add("주소", False, f"{u.host}:{port} 가 {timeout:g}초 안에 답하지 않습니다. 방화벽이나 포트를 확인하세요")
            return done()
        except ConnectionRefusedError:
            add("주소", False, f"{u.host}:{port} 가 연결을 거부했습니다. 포트가 맞는지, DB 서버가 켜져 있는지 확인하세요")
            return done()
        except OSError as e:
            add("주소", False, f"{u.host}:{port} 에 닿지 못했습니다: {e}")
            return done()

    # 계정 (로그인) + 시험 쿼리
    from sqlalchemy import create_engine, text
    from sqlalchemy.pool import NullPool

    connect_args = {"sqlite": {"timeout": timeout}, "postgresql": {"connect_timeout": int(timeout)},
                    "mysql": {"connect_timeout": int(timeout)}, "oracle": {"tcp_connect_timeout": timeout},
                    "mssql": {"timeout": int(timeout)}}.get(kind, {})
    engine = create_engine(u, poolclass=NullPool, connect_args=connect_args)
    try:
        conn = engine.connect()
    except Exception as e:
        raw = str(getattr(e, "orig", None) or e).strip().splitlines()[0][:300]
        low = raw.lower()
        if any(k in low for k in _AUTH):
            add("계정", False, f"계정(아이디·비밀번호)이 맞지 않습니다: {raw}")
        elif any(k in low for k in _DBNAME):
            add("계정", False, f"로그인은 됐지만 DB 이름(또는 서비스 이름)을 찾을 수 없습니다: {raw}")
        else:
            add("계정", False, f"로그인하지 못했습니다: {raw}")
        engine.dispose()
        return done()
    add("계정", True, "로그인 성공")
    try:
        t0 = time.monotonic()
        conn.execute(text(TEST_SQL.get(kind, "SELECT 1"))).fetchall()
        add("시험 쿼리", True, f"{TEST_SQL.get(kind, 'SELECT 1')} 성공 ({int((time.monotonic() - t0) * 1000)} ms)")
    except Exception as e:
        add("시험 쿼리", False, f"시험 쿼리가 실패했습니다: {str(getattr(e, 'orig', None) or e)[:300]}")
    finally:
        conn.close()
        engine.dispose()
    return done()
