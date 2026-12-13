"""연습용 가짜 MCP 서버 (설계서 15-1, 15-4). 가짜 데이터만 쓴다.

- 연결 kind=fake: 같은 프로세스 안에서 SERVER.handle()로 바로 부른다 (외부 호출 없음).
- 서버를 켜면 POST /mock/mcp 로도 열린다: Streamable HTTP 방식 그대로 시험할 때 쓴다.

도구: get_user, list_devices, save_stop_request, cancel_request, echo, fail
"""

from __future__ import annotations

import itertools
import json
import threading
import uuid
from typing import Any

SERVER_INFO = {"name": "nodeflow-fake-mcp", "version": "1.0"}

DEVICES = {
    "u1": [{"device_id": "D-101", "name": "USB 메모리 (32GB)", "kind": "usb"},
           {"device_id": "D-102", "name": "외장 하드 (1TB)", "kind": "hdd"}],
    "u2": [{"device_id": "D-201", "name": "USB 메모리 (64GB)", "kind": "usb"}],
}

USERS = {
    "u1": {"user_id": "u1", "name": "홍길동", "dept": "생산기술팀", "team_leader": "김팀장"},
    "u2": {"user_id": "u2", "name": "이영희", "dept": "품질팀", "team_leader": "박팀장"},
}

TOOLS = [
    {"name": "get_user", "title": "사용자 정보",
     "description": "사용자 이름·부서·팀장을 돌려준다 (가짜 데이터)",
     "inputSchema": {"type": "object", "properties": {"user_id": {"type": "string", "description": "사용자 id (예: u1)"}},
                     "required": ["user_id"]}},
    {"name": "list_devices", "title": "저장 장치 목록",
     "description": "사용자가 쓰는 저장 장치 목록을 돌려준다 (가짜 데이터)",
     "inputSchema": {"type": "object", "properties": {
         "user_id": {"type": "string", "description": "사용자 id (예: u1)"},
         "kind": {"type": "string", "description": "장치 종류로 거르기 (usb / hdd). 비우면 전부"}},
         "required": ["user_id"]}},
    {"name": "save_stop_request", "title": "사용 중지 신청 저장",
     "description": "저장 장치 사용 중지 신청을 저장하고 신청 번호를 돌려준다 (가짜 저장)",
     "inputSchema": {"type": "object", "properties": {
         "user_id": {"type": "string"}, "device_id": {"type": "string"},
         "reason": {"type": "string", "description": "중지 사유"}},
         "required": ["user_id", "device_id", "reason"]}},
    {"name": "cancel_request", "title": "신청 취소",
     "description": "저장된 신청을 취소한다. 되돌릴 수 없다 (가짜)",
     "inputSchema": {"type": "object", "properties": {"request_no": {"type": "string"}}, "required": ["request_no"]}},
    {"name": "echo", "description": "받은 글을 그대로 돌려준다 (시험용)",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}, "times": {"type": "integer"}},
                     "required": ["text"]}},
    {"name": "fail", "description": "항상 도구 오류를 돌려준다 (시험용)",
     "inputSchema": {"type": "object", "properties": {"message": {"type": "string"}}}},
]


def _ok(data: Any) -> dict:
    return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}], "structuredContent": data,
            "isError": False}


def _tool_error(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "isError": True}


class FakeServer:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.sessions: set[str] = set()
        self.requests: dict[str, dict] = {}
        self.seq = itertools.count(1)
        self.calls: list[dict] = []  # 시험에서 확인용: 불린 도구 순서

    def reset(self) -> None:
        with self.lock:
            self.sessions.clear()
            self.requests.clear()
            self.seq = itertools.count(1)
            self.calls.clear()

    def handle(self, msg: dict, session: str | None = None, strict_session: bool = False) -> tuple[dict | None, str | None]:
        """JSON-RPC 메시지 하나 → (답, 세션 id). 알림이면 답은 None.
        strict_session: HTTP로 열 때처럼 모르는 세션이면 SessionUnknown을 낸다."""
        method = msg.get("method")
        mid = msg.get("id")
        if method == "initialize":
            sid = uuid.uuid4().hex
            with self.lock:
                self.sessions.add(sid)
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": (msg.get("params") or {}).get("protocolVersion") or "2025-06-18",
                "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO}}, sid
        if strict_session and session not in self.sessions:
            raise SessionUnknown()
        if mid is None:  # 알림
            return None, session
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}, session
        if method == "tools/call":
            p = msg.get("params") or {}
            return {"jsonrpc": "2.0", "id": mid, "result": self.call(p.get("name"), p.get("arguments") or {})}, session
        if method == "ping":
            return {"jsonrpc": "2.0", "id": mid, "result": {}}, session
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"모르는 메서드: {method}"}}, session

    def call(self, name: str, args: dict) -> dict:
        with self.lock:
            self.calls.append({"tool": name, "arguments": args})
        if name == "get_user":
            user = USERS.get(str(args.get("user_id") or ""))
            return _ok(user) if user else _tool_error(f"사용자 {args.get('user_id')}가 없습니다")
        if name == "list_devices":
            uid = str(args.get("user_id") or "")
            if not uid:
                return _tool_error("user_id가 필요합니다")
            devices = [d for d in DEVICES.get(uid, []) if not args.get("kind") or d["kind"] == args["kind"]]
            return _ok({"user_id": uid, "devices": devices, "count": len(devices)})
        if name == "save_stop_request":
            missing = [k for k in ("user_id", "device_id", "reason") if not args.get(k)]
            if missing:
                return _tool_error(f"빠진 값: {', '.join(missing)}")
            if not any(d["device_id"] == args["device_id"] for d in DEVICES.get(str(args["user_id"]), [])):
                return _tool_error(f"{args['user_id']}의 장치 {args['device_id']}를 찾을 수 없습니다")
            with self.lock:
                no = f"SR-{next(self.seq):04d}"
                self.requests[no] = {**args, "status": "saved"}
            return _ok({"request_no": no, "status": "saved"})
        if name == "cancel_request":
            with self.lock:
                req = self.requests.get(str(args.get("request_no")))
                if not req:
                    return _tool_error(f"신청 {args.get('request_no')}이 없습니다")
                req["status"] = "cancelled"
            return _ok({"request_no": args["request_no"], "status": "cancelled"})
        if name == "echo":
            return {"content": [{"type": "text", "text": str(args.get("text", "")) * int(args.get("times") or 1)}],
                    "isError": False}
        if name == "fail":
            return _tool_error(str(args.get("message") or "가짜 도구 오류"))
        return _tool_error(f"모르는 도구: {name}")


class SessionUnknown(Exception):
    pass


SERVER = FakeServer()
