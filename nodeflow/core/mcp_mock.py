"""MCP 목업 서버 (설계서 15-4): 사용자가 만든 도구와 예시 응답으로 MCP 서버를 흉내 낸다.

실제 MCP 서버가 없는 곳(집, 개발 PC)에서도 실제와 비슷한 도구로 파이프라인을 시험하려고 쓴다.
목업은 프로젝트의 mcp_mocks/<연결 이름>.json 파일 하나다. 파일이라 다른 PC로 복사하거나
Claude Code에게 만들어 달라고 할 수 있다.

{
  "description": "인사 시스템 목업",
  "tools": [
    {
      "name": "get_user",
      "description": "사용자 정보를 돌려준다",
      "inputSchema": {"type": "object", "properties": {"user_id": {"type": "string"}}, "required": ["user_id"]},
      "delay_ms": 500,                                     # 느린 서버 흉내 (선택)
      "responses": [                                       # 위에서부터 맞는 첫 줄을 돌려준다
        {"when": {"user_id": "u1"}, "result": {"name": "홍길동"}},
        {"when": {"user_id": "x"},  "result": "없는 사용자", "is_error": true}
      ],
      "default": {"result": {"name": "아무개"}}            # 맞는 줄이 없을 때
    }
  ]
}

when: 적은 이름의 입력값이 모두 같으면 맞는다 (비워 두면 항상 맞음). 값 "*"는 그 입력이 있기만 하면 맞는다.
result: 객체·목록이면 structuredContent와 JSON 글로, 글이면 글 하나로 돌려준다.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

MOCK_DIR = "mcp_mocks"
MAX_DELAY_MS = 30_000
SERVER_INFO = {"name": "nodeflow-mock-mcp", "version": "1.0"}
TYPES = ("string", "number", "integer", "boolean", "object", "array")
_NAME = re.compile(r"^[A-Za-z0-9_\-.]{1,64}$")  # MCP 도구 이름 규칙


class MockError(Exception):
    pass


def mock_path(root: Path | str, name: str) -> Path:
    if not name or "/" in name or "\\" in name or ".." in name:
        raise MockError(f"목업 이름이 잘못되었습니다: {name!r}")
    return Path(root) / MOCK_DIR / f"{name}.json"


def load(root: Path | str, name: str) -> dict:
    p = mock_path(root, name)
    if not p.exists():
        raise MockError(f"목업 파일 {MOCK_DIR}/{name}.json이 없습니다. MCP 연결 관리에서 도구를 추가하고 저장하세요")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise MockError(f"목업 파일 {MOCK_DIR}/{name}.json을 읽을 수 없습니다: {e}") from e
    return check(data)


def save(root: Path | str, name: str, data: dict) -> Path:
    data = check(data)
    p = mock_path(root, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return p


def delete(root: Path | str, name: str) -> None:
    p = mock_path(root, name)
    if p.exists():
        p.unlink()


def rename(root: Path | str, old: str, new: str) -> None:
    a, b = mock_path(root, old), mock_path(root, new)
    if a.exists() and not b.exists():
        b.parent.mkdir(parents=True, exist_ok=True)
        a.rename(b)


def check(data: Any) -> dict:
    """목업 내용 검사. 고친 모양(빠진 칸 채움)을 돌려준다."""
    if not isinstance(data, dict):
        raise MockError("목업은 {tools: [...]} 모양이어야 합니다")
    tools = data.get("tools") or []
    if not isinstance(tools, list):
        raise MockError("tools는 목록이어야 합니다")
    seen: set[str] = set()
    out_tools = []
    for i, t in enumerate(tools):
        where = f"도구 {i + 1}"
        if not isinstance(t, dict):
            raise MockError(f"{where}: {{name, description, inputSchema, responses}} 모양이어야 합니다")
        name = str(t.get("name") or "").strip()
        if not _NAME.match(name):
            raise MockError(f"{where}: 도구 이름 '{name}'은 영문·숫자·_ - . 만 쓸 수 있습니다 (1~64자)")
        if name in seen:
            raise MockError(f"도구 이름 '{name}'이 두 번 있습니다")
        seen.add(name)
        schema = t.get("inputSchema") or {"type": "object", "properties": {}}
        if not isinstance(schema, dict) or not isinstance(schema.get("properties", {}), dict):
            raise MockError(f"도구 '{name}': inputSchema는 {{type: object, properties: {{...}}}} 모양이어야 합니다")
        for pname, prop in (schema.get("properties") or {}).items():
            if isinstance(prop, dict) and prop.get("type") and prop["type"] not in TYPES:
                raise MockError(f"도구 '{name}' 입력 '{pname}': 형식은 {', '.join(TYPES)} 중 하나")
        delay = t.get("delay_ms") or 0
        if not isinstance(delay, (int, float)) or isinstance(delay, bool) or not 0 <= delay <= MAX_DELAY_MS:
            raise MockError(f"도구 '{name}': 지연 시간(delay_ms)은 0~{MAX_DELAY_MS} 사이의 ms")
        responses = t.get("responses") or []
        if not isinstance(responses, list) or not all(isinstance(r, dict) for r in responses):
            raise MockError(f"도구 '{name}': responses는 [{{when, result, is_error}}] 목록이어야 합니다")
        for j, r in enumerate(responses):
            if not isinstance(r.get("when") or {}, dict):
                raise MockError(f"도구 '{name}' 응답 {j + 1}: when은 {{입력 이름: 값}} 모양이어야 합니다")
        default = t.get("default")
        if default is not None and not isinstance(default, dict):
            raise MockError(f"도구 '{name}': default는 {{result, is_error}} 모양이어야 합니다")
        tool = {"name": name, "description": str(t.get("description") or ""),
                "inputSchema": {"type": "object", **schema}}
        if t.get("title"):
            tool["title"] = str(t["title"])
        if delay:
            tool["delay_ms"] = delay
        tool["responses"] = [{"when": r.get("when") or {}, "result": r.get("result"),
                              **({"is_error": True} if r.get("is_error") else {})} for r in responses]
        tool["default"] = ({"result": default.get("result"), **({"is_error": True} if default.get("is_error") else {})}
                           if default else {"result": {}})
        out_tools.append(tool)
    out = {"tools": out_tools}
    if data.get("description"):
        out["description"] = str(data["description"])
    return out


def from_tools(tools: list[dict], description: str = "") -> dict:
    """실제 서버의 tools/list 결과 → 목업 (15-4 '목업으로 복사'). 예시 응답만 채우면 된다."""
    out = []
    for t in tools:
        if not t.get("name"):
            continue
        tool = {"name": t["name"], "description": t.get("description") or "",
                "inputSchema": t.get("inputSchema") or {"type": "object", "properties": {}},
                "responses": [], "default": {"result": {}}}
        if t.get("title"):
            tool["title"] = t["title"]
        out.append(tool)
    return check({"description": description, "tools": out})


def _same(want: Any, got: Any) -> bool:
    if want == "*":
        return got is not None
    if want == got:
        return True
    # 폼에서 적은 값은 글일 수 있다: "3" 과 3, "true" 와 True를 같게 본다
    if isinstance(want, str) and not isinstance(got, str):
        return want == json.dumps(got, ensure_ascii=False) or (isinstance(got, bool) and want.lower() == str(got).lower())
    if isinstance(got, str) and not isinstance(want, str):
        return got == json.dumps(want, ensure_ascii=False)
    return False


def pick_response(tool: dict, args: dict) -> dict:
    for r in tool.get("responses") or []:
        when = r.get("when") or {}
        if all(_same(v, args.get(k)) for k, v in when.items()):
            return r
    return tool.get("default") or {"result": {}}


def to_call_result(resp: dict) -> dict:
    result = resp.get("result")
    is_error = bool(resp.get("is_error"))
    if isinstance(result, (dict, list)):
        out = {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "isError": is_error}
        if isinstance(result, dict) and not is_error:
            out["structuredContent"] = result
        return out
    text = "" if result is None else (result if isinstance(result, str) else json.dumps(result, ensure_ascii=False))
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


class MockServer:
    """목업 파일 하나를 MCP 서버처럼 답하게 한다. 부를 때마다 파일을 다시 읽어, 고친 내용이 바로 반영된다."""

    _lock = threading.Lock()
    calls: list[dict] = []  # 시험에서 확인용

    def __init__(self, root: Path | str, name: str, sleep=time.sleep, data: dict | None = None):
        self.root, self.name, self.sleep = root, name, sleep
        self.data = check(data) if data is not None else None  # 저장 전 시험: 화면의 칸 값을 그대로 쓴다

    def _load(self) -> dict:
        return self.data if self.data is not None else load(self.root, self.name)

    def handle(self, msg: dict, session: str | None = None) -> tuple[dict | None, str | None]:
        method, mid = msg.get("method"), msg.get("id")
        if method == "initialize":
            self._load()  # 파일이 없거나 잘못됐으면 여기서 알린다
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": (msg.get("params") or {}).get("protocolVersion") or "2025-06-18",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {**SERVER_INFO, "name": f"mock:{self.name}"}}}, uuid.uuid4().hex
        if mid is None:
            return None, session
        data = self._load()
        if method == "tools/list":
            tools = [{k: t[k] for k in ("name", "title", "description", "inputSchema") if k in t} for t in data["tools"]]
            return {"jsonrpc": "2.0", "id": mid, "result": {"tools": tools}}, session
        if method == "tools/call":
            p = msg.get("params") or {}
            name, args = p.get("name"), p.get("arguments") or {}
            tool = next((t for t in data["tools"] if t["name"] == name), None)
            with self._lock:
                MockServer.calls.append({"mock": self.name, "tool": name, "arguments": args})
            if tool is None:
                return {"jsonrpc": "2.0", "id": mid, "result": {
                    "content": [{"type": "text", "text": f"목업 '{self.name}'에 도구 '{name}'가 없습니다"}], "isError": True}}, session
            if tool.get("delay_ms"):
                self.sleep(min(float(tool["delay_ms"]), MAX_DELAY_MS) / 1000)
            return {"jsonrpc": "2.0", "id": mid, "result": to_call_result(pick_response(tool, args))}, session
        if method == "ping":
            return {"jsonrpc": "2.0", "id": mid, "result": {}}, session
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"모르는 메서드: {method}"}}, session
