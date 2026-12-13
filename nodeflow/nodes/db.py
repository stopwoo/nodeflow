"""db.read / db.write: SQLAlchemy로 DB에 붙는다. 값은 항상 :이름 바인딩으로만 넣는다."""

from __future__ import annotations

import json
import re
import threading
from typing import Any

from nodeflow.core.node import Context, Node, Port, Result
from nodeflow.core.registry import register

_BIND = re.compile(r"(?<![:\w]):([A-Za-z_가-힣][\w가-힣]*)")
_ENGINES: dict[str, Any] = {}
MAX_ROWS = 1000  # db.read 기본 최대 건수 (13-13)
CONN_HELP = "연결 이름. 연결 관리 화면에서 만든 것 중에 고른다 (DB 주소·계정·비밀번호는 노드에 적지 않는다)"
_LOCK = threading.Lock()


def sql_params(sql: str) -> list[str]:
    # 문자열 리터럴 안의 :는 바인딩이 아니다
    no_strings = re.sub(r"'(?:[^']|'')*'", "''", sql)
    seen: list[str] = []
    for m in _BIND.finditer(no_strings):
        if m.group(1) not in seen:
            seen.append(m.group(1))
    return seen


def get_engine(url: str):
    from sqlalchemy import create_engine

    with _LOCK:
        if url not in _ENGINES:
            _ENGINES[url] = create_engine(url, future=True)
        return _ENGINES[url]


def _bind_value(v: Any) -> Any:
    return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v


class _DbNode(Node):
    category = "데이터"
    config = {"connection": "demo", "sql": ""}
    ui = {"color": "#3b82f6", "icon": "db"}
    timeout = 30
    secret_keys = ("connection",)

    def input_ports(self) -> dict[str, Port]:
        return {p: Port("any") for p in sql_params(str(self.config.get("sql") or ""))}

    def validate(self) -> list[str]:
        sql = str(self.config.get("sql") or "").strip()
        errs = []
        if not sql:
            errs.append("sql을 적어야 합니다")
        if re.search(r"\{[^}]*\}|%s|\?", sql.replace("'?'", "")):
            errs.append("SQL에 값을 끼워 넣지 마세요. :이름 바인딩만 씁니다 (예: WHERE id = :user_id)")
        try:
            self.env.secrets.connection(self.config.get("connection") or "")
        except Exception as e:
            errs.append(str(e))
        return errs

    def connections(self) -> list[dict]:  # 연결 안 된 노드 표시 (15-5)
        return [{"kind": "db", "name": str(self.config.get("connection") or "")}]

    def _engine(self):
        return get_engine(self.env.secrets.connection(self.config["connection"]))

    def _params(self, inputs: dict) -> dict:
        return {k: _bind_value(inputs.get(k)) for k in sql_params(self.config["sql"])}


@register("db.read")
class DbReadNode(_DbNode):
    label = {"ko": "DB 읽기", "en": "DB read"}
    description = {
        "ko": "SELECT를 실행해 행 목록을 돌려준다. SQL의 :이름 이 입력 포트가 된다.",
        "en": "Runs a SELECT and returns the rows. Each :name in the SQL becomes an input port.",
    }
    outputs = {"rows": "list", "row": "object?", "count": "number", "truncated": "boolean"}
    config = {**_DbNode.config, "required": False, "max_rows": MAX_ROWS}
    config_help = {
        "connection": CONN_HELP,
        "sql": "SELECT 문. 값은 :이름 으로. DB마다 다른 문법(페이징 등)은 바꿔 주지 않고 그대로 실행한다",
        "required": "결과가 없으면 실패로 볼지",
        "max_rows": f"가져올 최대 건수 (기본 {MAX_ROWS:,}). 넘으면 잘라 내고 truncated가 true",
    }
    example = {
        "config": {"connection": "demo", "sql": "SELECT * FROM users WHERE id = :user_id"},
        "inputs": {"user_id": "u1"},
        "outputs": {"rows": [{"id": "u1", "name": "홍길동"}], "row": {"id": "u1", "name": "홍길동"}, "count": 1,
                    "truncated": False},
    }

    def validate(self) -> list[str]:
        errs = super().validate()
        m = self.config.get("max_rows", MAX_ROWS)
        if not isinstance(m, int) or isinstance(m, bool) or m < 1:
            errs.append("max_rows는 1 이상의 정수여야 합니다")
        return errs

    def output_ports(self) -> dict[str, Port]:
        return {"rows": Port("list"), "row": Port("object", required=False), "count": Port("number"),
                "truncated": Port("boolean")}

    def run(self, inputs: dict, ctx: Context) -> Result:
        from sqlalchemy import text

        limit = int(self.config.get("max_rows") or MAX_ROWS)
        with self._engine().connect() as conn:
            res = conn.execute(text(self.config["sql"]), self._params(inputs))
            got = res.fetchmany(limit + 1)  # 하나 더 읽어 보고 넘쳤는지 안다
            res.close()
        truncated = len(got) > limit
        rows = [dict(r._mapping) for r in got[:limit]]
        if not rows and self.config.get("required"):
            return Result.fail("조회 결과가 없습니다")
        return Result.ok({"rows": rows, "row": rows[0] if rows else None, "count": len(rows), "truncated": truncated})


@register("db.write")
class DbWriteNode(_DbNode):
    label = {"ko": "DB 쓰기", "en": "DB write"}
    description = {
        "ko": "INSERT/UPDATE/DELETE를 노드 하나 = 트랜잭션 하나로 실행한다. RETURNING 결과는 returned로 나간다. "
              "중복 저장 위험이 있어 재시도하지 않는다.",
        "en": "Runs INSERT/UPDATE/DELETE as one transaction per node. RETURNING rows go to 'returned'. "
              "Never retried, to avoid saving twice.",
    }
    outputs = {"affected": "number", "returned": "object?", "last_id": "any"}
    config_help = {"connection": CONN_HELP, "sql": "실행할 SQL. 값은 :이름 으로"}
    example = {
        "config": {"connection": "demo", "sql": "UPDATE devices SET status = :status WHERE device_id = :device_id"},
        "inputs": {"status": "stopped", "device_id": "D-1"},
        "outputs": {"affected": 1, "returned": None, "last_id": None},
    }
    ui = {"color": "#4f46e5", "icon": "db-write"}

    def output_ports(self) -> dict[str, Port]:
        return {"affected": Port("number"), "returned": Port("object", required=False), "last_id": Port("any")}

    def run(self, inputs: dict, ctx: Context) -> Result:
        from sqlalchemy import text

        with self._engine().begin() as conn:
            res = conn.execute(text(self.config["sql"]), self._params(inputs))
            returned = None
            if res.returns_rows:
                rows = [dict(r._mapping) for r in res]
                returned = rows[0] if rows else None
            last_id = getattr(res, "lastrowid", None)
            affected = res.rowcount if res.rowcount is not None and res.rowcount >= 0 else (1 if returned else 0)
        return Result.ok({"affected": affected, "returned": returned, "last_id": last_id})
