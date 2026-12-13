"""MCP 연결 (설계서 15-1): Streamable HTTP로 MCP 서버의 initialize / tools/list / tools/call을 부른다.

연결 정보는 secrets.json의 mcp에 이름을 붙여 둔다. 파이프라인 노드에는 이름만 적는다.

  "mcp": {
    "demo":    {"kind": "fake"},                                  # 연습용 가짜 서버 (같은 프로세스 안, 외부 호출 없음)
    "crm":     {"kind": "mock"},                                  # 목업 서버 (15-4): mcp_mocks/crm.json의 도구·예시 응답
    "company":   {"kind": "http", "url": "https://mcp.example/mcp",
                "auth": "bearer", "token": "..."},                # auth: none / bearer / header
    "legacy":  {"kind": "http", "url": "...", "auth": "header", "header_name": "X-API-Key", "token": "..."}
  }

세션은 연결별로 다시 쓰고(Mcp-Session-Id), 도구 목록은 연결별로 TOOLS_TTL초 동안 기억한다.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import threading
import time
from typing import Any

PROTOCOL_VERSION = "2025-06-18"
TOOLS_TTL = 600  # 도구 목록 기억 시간 (초). 설정 창의 "도구 목록 새로고침"으로 바로 지울 수 있다
FAIL_TTL = 30  # 연결 실패도 잠깐 기억해, 실시간 검사가 매번 기다리지 않게 한다
CONNECT_TIMEOUT = 5
CALL_TIMEOUT = 30
MASK = "********"
AUTHS = ("none", "bearer", "header")
KINDS = ("http", "fake", "mock")  # 실제 서버 / 내장 가짜 서버(demo) / 목업 서버 (15-4)
_HTTP_KEEP = ("url", "auth", "token", "header_name")  # 목업으로 바꿔도 실제 서버 설정을 남겨 두어 되돌리기 쉽게 한다
CLIENT_INFO = {"name": "nodeflow", "version": "1.0"}


class McpError(Exception):
    pass


# ---------------------------------------------------------------- 연결 정보

def normalize(value: Any) -> dict:
    if isinstance(value, str):
        return {"kind": "fake"} if value == "fake" else {"kind": "http", "url": value, "auth": "none"}
    if isinstance(value, dict):
        c = dict(value)
        c.setdefault("kind", "http")
        if c["kind"] == "http":
            c.setdefault("auth", "none")
        return c
    raise McpError("MCP 연결 정보는 {kind, url, auth, token} 모양이어야 합니다")


def check_value(value: Any) -> dict:
    c = normalize(value)
    if c["kind"] == "fake":
        return {"kind": "fake"}
    if c["kind"] == "mock":
        # 목업 (15-4): 도구는 mcp_mocks/<이름>.json에. 실제 서버 칸이 있으면 남겨 두어 되돌리기 쉽게 한다
        return {"kind": "mock", **{k: c[k] for k in _HTTP_KEEP if c.get(k)}}
    if c["kind"] != "http":
        raise McpError(f"모르는 MCP 연결 종류입니다: {c['kind']} (http / fake / mock)")
    url = str(c.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise McpError("서버 주소(url)는 http:// 또는 https:// 로 시작해야 합니다")
    if c.get("auth") not in AUTHS:
        raise McpError(f"인증 방식은 {' / '.join(AUTHS)} 중 하나입니다")
    if c["auth"] != "none" and not c.get("token"):
        raise McpError("인증 값(token)을 적어야 합니다")
    if c["auth"] == "header" and not c.get("header_name"):
        raise McpError("인증 헤더 이름(header_name)을 적어야 합니다. 예: X-API-Key")
    out = {"kind": "http", "url": url, "auth": c["auth"]}
    if c["auth"] != "none":
        out["token"] = str(c["token"])
    if c["auth"] == "header":
        out["header_name"] = str(c["header_name"])
    return out


def public_view(name: str, value: Any) -> dict:
    c = normalize(value)
    out = {"name": name, **{k: v for k, v in c.items() if k not in ("token", "_root")}}
    out["has_token"] = bool(c.get("token"))
    return out


def merge_saved(new: dict, old: Any | None) -> dict:
    """저장할 때: 인증 값 칸을 비워 두면 예전 값을 그대로 쓴다."""
    new = {k: v for k, v in new.items() if k not in ("name", "has_token", "old_name")}
    oldc = normalize(old) if old is not None else {}
    if new.get("kind", "http") in ("http", "mock") and (not new.get("token") or new.get("token") == MASK):
        new.pop("token", None)
        if oldc.get("token"):
            new["token"] = oldc["token"]
    return check_value(new)


def secret_values(value: Any) -> list[str]:
    c = normalize(value)
    return [str(c["token"])] if c.get("token") else []


def _key(name: str, value: Any) -> str:
    """기억해 둔 세션·도구 목록의 열쇠. 연결 정보가 바뀌면 열쇠도 바뀐다."""
    raw = json.dumps({k: v for k, v in normalize(value).items() if k != "_root"}, sort_keys=True, ensure_ascii=False,
                     default=str)
    return name + ":" + hashlib.sha1(raw.encode()).hexdigest()[:12]


# ---------------------------------------------------------------- 클라이언트

_LOCK = threading.Lock()
_SESSIONS: dict[str, str | None] = {}  # 열쇠 -> Mcp-Session-Id (없는 서버도 있다)
_TOOLS: dict[str, tuple[float, Any]] = {}  # 열쇠 -> (받은 시각, 도구 목록 또는 McpError)
_IDS = itertools.count(1)


def clear_cache(name: str | None = None) -> None:
    with _LOCK:
        for d in (_SESSIONS, _TOOLS):
            for k in [k for k in d if name is None or k.startswith(name + ":")]:
                d.pop(k, None)


class Client:
    """연결 하나. kind=fake면 같은 프로세스 안의 가짜 서버에, kind=mock이면 목업 파일(15-4)에 바로 넘긴다."""

    def __init__(self, name: str, value: Any, transport: Any = None, root: Any = None):
        self.name = name
        self.c = normalize(value)
        self.key = _key(name, value)
        self.transport = transport  # 시험용 (httpx 전송 바꿔 끼우기)
        self.root = root or self.c.get("_root") or "."  # 목업 파일을 찾을 프로젝트 폴더 (Secrets.mcp가 넣어 준다)

    # -- 한 번 주고받기
    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.c.get("auth") == "bearer":
            h["Authorization"] = f"Bearer {self.c['token']}"
        elif self.c.get("auth") == "header":
            h[str(self.c["header_name"])] = str(self.c["token"])
        return h

    def _send(self, msg: dict, session: str | None, timeout: float) -> tuple[dict | None, str | None]:
        """JSON-RPC 메시지 하나를 보내고 (답, 세션 id)를 돌려준다. 알림(id 없음)이면 답은 None."""
        if self.c["kind"] == "fake":
            from nodeflow.core import mcp_fake

            resp, sid = mcp_fake.SERVER.handle(msg, session)
            return resp, sid
        if self.c["kind"] == "mock":
            from nodeflow.core import mcp_mock

            try:
                return mcp_mock.MockServer(self.root, self.name, data=self.c.get("_mock_data")).handle(msg, session)
            except mcp_mock.MockError as e:
                raise McpError(str(e)) from e
        import httpx

        headers = self._headers()
        if session:
            headers["Mcp-Session-Id"] = session
        if msg.get("method") != "initialize":
            headers["MCP-Protocol-Version"] = PROTOCOL_VERSION
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout, connect=CONNECT_TIMEOUT), transport=self.transport) as cl:
                r = cl.post(self.c["url"], json=msg, headers=headers)
        except httpx.ConnectError as e:
            raise McpError(f"MCP 서버 '{self.name}'({self.c['url']})에 닿지 못했습니다: {e}") from e
        except httpx.TimeoutException as e:
            raise McpError(f"MCP 서버 '{self.name}'가 {timeout:g}초 안에 답하지 않았습니다") from e
        except httpx.HTTPError as e:
            raise McpError(f"MCP 서버 '{self.name}' 요청 실패: {e}") from e
        sid = r.headers.get("mcp-session-id") or session
        if r.status_code == 404 and session:
            raise _SessionGone()
        if r.status_code in (401, 403):
            raise McpError(f"MCP 서버 '{self.name}'가 인증을 거부했습니다 (HTTP {r.status_code}). 인증 값을 확인하세요")
        if r.status_code >= 400:
            raise McpError(f"MCP 서버 '{self.name}' HTTP {r.status_code}: {r.text[:200]}")
        if "id" not in msg:
            return None, sid
        ctype = r.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            return _from_sse(r.text, msg["id"]), sid
        try:
            data = r.json()
        except ValueError as e:
            raise McpError(f"MCP 서버 '{self.name}'의 답을 읽을 수 없습니다: {r.text[:200]}") from e
        if isinstance(data, list):  # 묶음 답
            data = next((d for d in data if d.get("id") == msg["id"]), None)
        return data, sid

    def _request(self, method: str, params: dict | None, timeout: float) -> Any:
        for attempt in range(2):
            session = self._session(timeout)
            msg = {"jsonrpc": "2.0", "id": next(_IDS), "method": method, "params": params or {}}
            try:
                resp, _ = self._send(msg, session, timeout)
            except _SessionGone:
                with _LOCK:
                    _SESSIONS.pop(self.key, None)
                if attempt == 0:
                    continue  # 서버가 세션을 잊었다: 한 번만 새로 연다
                raise McpError(f"MCP 서버 '{self.name}'의 세션이 끊겼습니다")
            return _result(resp, self.name, method)
        raise McpError("도달할 수 없음")

    def _session(self, timeout: float) -> str | None:
        with _LOCK:
            if self.key in _SESSIONS:
                return _SESSIONS[self.key]
        _info, sid = self.initialize(timeout)
        return sid

    # -- MCP 메서드
    def initialize(self, timeout: float = CONNECT_TIMEOUT) -> tuple[dict, str | None]:
        msg = {"jsonrpc": "2.0", "id": next(_IDS), "method": "initialize",
               "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO}}
        resp, sid = self._send(msg, None, timeout)
        info = _result(resp, self.name, "initialize")
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid, timeout)
        with _LOCK:
            _SESSIONS[self.key] = sid
        return info, sid

    def list_tools(self, refresh: bool = False, timeout: float = CONNECT_TIMEOUT) -> list[dict]:
        now = time.monotonic()
        with _LOCK:
            hit = _TOOLS.get(self.key)
        if hit and not refresh:
            at, val = hit
            if isinstance(val, McpError) and now - at < FAIL_TTL:
                raise val
            if not isinstance(val, McpError) and now - at < TOOLS_TTL:
                return val
        try:
            tools: list[dict] = []
            cursor = None
            for _ in range(20):  # 쪽 나눔
                res = self._request("tools/list", {"cursor": cursor} if cursor else {}, timeout)
                tools.extend(res.get("tools") or [])
                cursor = res.get("nextCursor")
                if not cursor:
                    break
        except McpError as e:
            with _LOCK:
                _TOOLS[self.key] = (now, e)
            raise
        with _LOCK:
            _TOOLS[self.key] = (now, tools)
        return tools

    def call_tool(self, tool: str, arguments: dict, timeout: float = CALL_TIMEOUT) -> dict:
        return self._request("tools/call", {"name": tool, "arguments": arguments}, timeout)


class _SessionGone(Exception):
    pass


def _from_sse(text: str, want_id: Any) -> dict | None:
    """text/event-stream 답에서 우리 요청 id의 메시지를 찾는다."""
    data_lines: list[str] = []
    found = None
    for line in text.splitlines() + [""]:
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif not line.strip() and data_lines:
            try:
                msg = json.loads("\n".join(data_lines))
            except ValueError:
                msg = None
            data_lines = []
            if isinstance(msg, dict) and msg.get("id") == want_id:
                found = msg
    return found


def _result(resp: dict | None, name: str, method: str) -> Any:
    if not isinstance(resp, dict):
        raise McpError(f"MCP 서버 '{name}'가 {method}에 답하지 않았습니다")
    if resp.get("error"):
        err = resp["error"]
        raise McpError(f"MCP 서버 '{name}' {method} 오류 {err.get('code', '')}: {err.get('message', err)}")
    return resp.get("result") or {}


# ---------------------------------------------------------------- 도구 결과 → 출력 포트

def tool_outputs(res: dict) -> dict:
    """tools/call 결과 → {result, text, is_error}. 구조화된 결과나 JSON 글이면 result에 객체로 넣는다."""
    texts = [c.get("text", "") for c in (res.get("content") or []) if c.get("type") == "text"]
    text = "\n".join(texts)
    if res.get("structuredContent") is not None:
        result: Any = res["structuredContent"]
    elif len(texts) == 1:
        try:
            result = json.loads(texts[0])
        except ValueError:
            result = text
    else:
        result = res.get("content") if not texts else text
    return {"result": result, "text": text, "is_error": bool(res.get("isError"))}


JSON_TO_PORT = {"string": "string", "integer": "number", "number": "number", "boolean": "bool",
                "object": "object", "array": "list"}


def schema_ports(schema: dict | None) -> dict[str, dict]:
    """도구 inputSchema → 입력 포트 정의 {이름: {type, required, description}}."""
    schema = schema or {}
    req = set(schema.get("required") or [])
    out = {}
    for pname, prop in (schema.get("properties") or {}).items():
        t = prop.get("type") if isinstance(prop, dict) else None
        if isinstance(t, list):  # ["string", "null"] 같은 모양
            t = next((x for x in t if x != "null"), None)
        out[pname] = {"type": JSON_TO_PORT.get(t, "any"), "required": pname in req,
                      "description": str((prop or {}).get("description") or "")}
    return out


def schema_fingerprint(schema: dict | None) -> str:
    raw = json.dumps(schema or {}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


# ---------------------------------------------------------------- 연결 시험

def test_connection(name: str, value: Any, transport: Any = None, root: Any = None) -> dict:
    """설정 → initialize → tools/list 순서로 붙여 본다. 막힌 단계에서 멈추고 이유를 알려 준다."""
    started = time.monotonic()
    steps: list[dict] = []
    secrets: list[str] = []

    def add(step: str, ok: bool, message: str) -> None:
        for s in secrets:
            message = message.replace(s, MASK)
        steps.append({"step": step, "ok": ok, "message": message})

    def done(tools: list | None = None) -> dict:
        ok = bool(steps) and all(s["ok"] for s in steps)
        out = {"ok": ok, "steps": steps, "elapsed_ms": int((time.monotonic() - started) * 1000),
               "failed_step": next((s["step"] for s in steps if not s["ok"]), None)}
        if tools is not None:
            out["tools"] = [t.get("name") for t in tools]
        return out

    try:
        c = check_value(value)
        if c["kind"] == "mock" and isinstance(value, dict) and value.get("_mock_data") is not None:
            c["_mock_data"] = value["_mock_data"]  # 저장 전 시험: 화면에서 고친 도구로 본다
        secrets = secret_values(c)
    except McpError as e:
        add("설정", False, str(e))
        return done()
    add("설정", True, "가짜 서버 (연습용, 외부 호출 없음)" if c["kind"] == "fake"
        else f"목업 서버 (mcp_mocks/{name}.json)" if c["kind"] == "mock"
        else f"{c['url']} · 인증 {c['auth']}")
    cl = Client(name or "test", c, transport, root=root)
    clear_cache(cl.name)
    try:
        info, sid = cl.initialize()
    except McpError as e:
        add("initialize", False, str(e))
        return done()
    srv = info.get("serverInfo") or {}
    add("initialize", True, f"{srv.get('name', '?')} {srv.get('version', '')} · 프로토콜 {info.get('protocolVersion', '?')}"
        + (" · 세션 있음" if sid else ""))
    try:
        tools = cl.list_tools(refresh=True)
    except McpError as e:
        add("tools/list", False, str(e))
        return done()
    add("tools/list", True, f"도구 {len(tools)}개" + (": " + ", ".join(t.get("name", "?") for t in tools[:8]) if tools else ""))
    return done(tools)
