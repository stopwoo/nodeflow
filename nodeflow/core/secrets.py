"""비밀값 보관: 프로젝트의 secrets.json 파일 하나에 둔다 (깃에는 올리지 않음).

파이프라인과 로그에는 비밀값의 '이름'만 남고, 실제 값은 이 파일에서만 읽는다.

{
  "connections": { "demo": "sqlite:///data/demo.db",     # DB 연결 이름 -> SQLAlchemy URL, 또는
                   "Sales_MySQL": {"kind": "mysql", "host": "...", "database": "...", "user": "...", "password": "..."} },
                   # 연결 관리 화면(13-13)이 이 모양으로 저장한다. 종류: nodeflow/core/dbconn.py의 KINDS
  "keys":        { "WEATHER_API_KEY": "..." },          # http 노드 auth_key 이름 -> 값
  "llm": { "deepseek": { "base_url": "...", "api_key": "DEEPSEEK_API_KEY", "model": "deepseek-chat" } },
  "mcp": { "company": {"kind": "http", "url": "https://.../mcp", "auth": "bearer", "token": "..."},
           "crm":   {"kind": "mock"} }                  # MCP 연결 (15-1). demo(가짜 서버)는 기본으로 있다
                                                        # kind mock: 도구는 mcp_mocks/<이름>.json (15-4)
}
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


DEMO_URL = "sqlite:///data/demo.db"


class SecretError(Exception):
    pass


class Secrets:
    def __init__(self, data: dict | None = None, root: Path | None = None, path: Path | None = None):
        self.data = data or {}
        # MCP 연결 (15-1). 연습용 가짜 서버 demo는 파일이 없어도 쓸 수 있게 기본으로 둔다
        self.data.setdefault("mcp", {})
        self.data["mcp"].setdefault("demo", {"kind": "fake"})
        self.root = Path(root or ".")
        self.path = path

    @classmethod
    def load(cls, root: Path, path: Path | None = None) -> "Secrets":
        root = Path(root)
        path = Path(path or os.environ.get("NODEFLOW_SECRETS") or root / "secrets.json")
        data: dict = {}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                raise SecretError(f"{path.name}을 읽을 수 없습니다: {e}") from e
        data.setdefault("connections", {})
        # 연습용 가짜 DB는 파일이 없어도 쓸 수 있게 기본으로 둔다
        data["connections"].setdefault("demo", DEMO_URL)
        data.setdefault("keys", {})
        data.setdefault("llm", {})
        return cls(data, root, path)

    # ------------------------------------------------------------ MCP 연결 (15-1)
    def mcp(self, name: str) -> dict:
        from nodeflow.core.mcpconn import McpError, normalize

        conns = self.data.get("mcp", {})
        if not name:
            raise SecretError("MCP 연결 이름(connection)을 골라야 합니다")
        if name not in conns:
            raise SecretError(f"MCP 연결 '{name}'이 없습니다. MCP 연결 관리 화면에서 만들거나 secrets.json의 mcp에 넣으세요")
        try:
            c = normalize(conns[name])
            if c["kind"] == "mock":  # 목업 파일(mcp_mocks/<이름>.json)을 찾을 프로젝트 폴더 (15-4)
                c["_root"] = str(self.root)
            return c
        except McpError as e:
            raise SecretError(f"MCP 연결 '{name}': {e}") from e

    def mcp_names(self) -> list[str]:
        return list(self.data.get("mcp", {}))

    def raw_mcp(self, name: str):
        return self.data.get("mcp", {}).get(name)

    def set_mcp(self, name: str, value, old_name: str | None = None) -> None:
        conns = self.data.setdefault("mcp", {})
        if old_name and old_name != name:
            conns.pop(old_name, None)
        conns[name] = value
        self.save()

    def delete_mcp(self, name: str) -> None:
        self.data.get("mcp", {}).pop(name, None)
        self.save()

    def key(self, name: str) -> str:
        keys = self.data.get("keys", {})
        if name not in keys:
            raise SecretError(f"비밀값 '{name}'이 secrets.json의 keys에 없습니다")
        return str(keys[name])

    def connection(self, name: str) -> str:
        """연결 이름 -> SQLAlchemy URL 문자열. 연결 정보는 URL 문자열이나 {kind, host, ...} (13-13)."""
        from nodeflow.core.dbconn import ConnError, build_url

        conns = self.data.get("connections", {})
        if not name:
            raise SecretError("DB 연결 이름(connection)을 골라야 합니다")
        if name not in conns:
            raise SecretError(f"DB 연결 '{name}'이 없습니다. 연결 관리 화면에서 만들거나 secrets.json의 connections에 넣으세요")
        try:
            url = build_url(conns[name], self.root)
        except ConnError as e:
            raise SecretError(f"DB 연결 '{name}': {e}") from e
        return url if isinstance(url, str) else url.render_as_string(hide_password=False)

    # ------------------------------------------------------------ 연결 관리 (13-13)
    def connection_names(self) -> list[str]:
        return list(self.data.get("connections", {}))

    def raw_connection(self, name: str):
        return self.data.get("connections", {}).get(name)

    def set_connection(self, name: str, value, old_name: str | None = None) -> None:
        conns = self.data.setdefault("connections", {})
        if old_name and old_name != name:
            conns.pop(old_name, None)
        conns[name] = value
        self.save()

    def delete_connection(self, name: str) -> None:
        self.data.get("connections", {}).pop(name, None)
        self.save()

    def save(self) -> None:
        """secrets.json에 다시 쓴다. 기본으로 넣어 둔 demo 연결은 파일에 없었다면 쓰지 않는다."""
        path = Path(self.path or self.root / "secrets.json")
        on_disk: dict = {}
        if path.exists():
            try:
                on_disk = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                on_disk = {}
        data = {**self.data, "connections": dict(self.data.get("connections", {})), "mcp": dict(self.data.get("mcp", {}))}
        if "demo" not in (on_disk.get("connections") or {}) and data["connections"].get("demo") == DEMO_URL:
            data["connections"].pop("demo")
        if "demo" not in (on_disk.get("mcp") or {}) and data["mcp"].get("demo") == {"kind": "fake"}:
            data["mcp"].pop("demo")
        out = {**on_disk, **{k: v for k, v in data.items() if v or k in on_disk}}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.path = path

    # ------------------------------------------------------------ LLM 연결 관리 (15-2)
    def llm_names(self) -> list[str]:
        return list(self.data.get("llm", {}))

    def raw_llm(self, name: str):
        return self.data.get("llm", {}).get(name)

    def set_llm(self, name: str, value: dict, key_value: str | None = None, old_name: str | None = None) -> None:
        """value: {base_url, model, api_key(키 이름)}. key_value를 주면 keys[키 이름]에 넣는다."""
        llm = self.data.setdefault("llm", {})
        if old_name and old_name != name:
            llm.pop(old_name, None)
        if key_value:
            self.data.setdefault("keys", {})[value["api_key"]] = key_value
        llm[name] = value
        self.save()

    def delete_llm(self, name: str) -> None:
        self.data.get("llm", {}).pop(name, None)  # 키 값은 다른 곳에서 쓸 수도 있어 남겨 둔다
        self.save()

    def llm(self, name: str) -> dict:
        providers = self.data.get("llm", {})
        if name not in providers:
            raise SecretError(f"LLM 제공자 '{name}'이 secrets.json의 llm에 없습니다")
        cfg = dict(providers[name])
        key_name = cfg.get("api_key")
        cfg["api_key_value"] = self.key(key_name) if key_name else None
        return cfg

    def values(self) -> list[str]:
        """로그에서 지울 실제 비밀값 목록 (짧은 값은 오탐 방지로 뺀다)."""
        out: list[str] = []

        from nodeflow.core.dbconn import secret_values

        def walk(v: Any, secret: bool) -> None:
            if isinstance(v, dict):
                for k, x in v.items():
                    walk(x, secret or k == "keys")
            elif isinstance(v, str) and secret and len(v) >= 6:
                out.append(v)

        walk({k: v for k, v in self.data.items() if k not in ("connections", "mcp")}, False)
        # MCP 연결: 인증 값(token)만 지운다 (15-1)
        for value in self.data.get("mcp", {}).values():
            if isinstance(value, dict) and isinstance(value.get("token"), str) and len(value["token"]) >= 6:
                out.append(value["token"])
        # DB 연결: 비밀번호와 URL만 지운다 (호스트 이름 같은 것까지 지우면 로그를 읽을 수 없다)
        for value in self.data.get("connections", {}).values():
            try:
                out.extend(s for s in secret_values(value) if len(s) >= 6)
            except Exception:
                pass
        return out
