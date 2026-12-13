"""연결 안 된 노드 표시 (설계서 15-5): 노드가 쓰는 연결(MCP·LLM·DB)이 지금 되는지 본다.

- 연결별로 결과를 CHECK_TTL초 기억해, 노드가 많아도 서버를 여러 번 부르지 않는다.
- 연결 설정을 저장·삭제하면 clear()로 그 연결의 기억을 지운다.
- 파이프라인을 열 때, 검사를 누를 때, 실행 전 검사(build_graph)에서 부른다.

노드는 connections()로 쓰는 연결을 알려 준다: [{"kind": "mcp"|"llm"|"db", "name": .., "role": "main"|"tools",
"tools": [..]}]. role main이 안 되면 '비연결'(실행 막음), 에이전트의 도구 연결(tools) 중 일부만 안 되면
'일부 비연결'(경고만).
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any

CHECK_TTL = 60

REASON_NO_NAME = "연결 이름 없음"
REASON_DOWN = "서버 응답 없음"
REASON_AUTH = "인증 실패"
REASON_CONFIG = "설정 오류"
REASON_MODEL = "모델 없음"
REASON_DRIVER = "드라이버 없음"
REASON_MOCK = "목업 파일 없음"

KIND_LABEL = {"mcp": "MCP 연결", "llm": "LLM 연결", "db": "DB 연결"}

_LOCK = threading.Lock()
_CACHE: dict[tuple, tuple[float, dict]] = {}


def clear(kind: str | None = None, name: str | None = None) -> None:
    with _LOCK:
        for k in [k for k in _CACHE if (kind is None or k[0] == kind) and (name is None or k[1] == name)]:
            _CACHE.pop(k, None)


def _fingerprint(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def check(env, kind: str, name: str, refresh: bool = False) -> dict:
    """{"ok", "reason", "detail", "tools"(mcp만)}. 같은 연결은 CHECK_TTL초 동안 기억한 결과를 쓴다."""
    raw = _raw(env, kind, name)
    if raw is None:
        return {"ok": False, "reason": REASON_NO_NAME,
                "detail": f"{KIND_LABEL.get(kind, kind)} '{name}'이 없습니다" if name else f"{KIND_LABEL.get(kind, kind)}을 고르지 않았습니다"}
    key = (kind, name, _fingerprint(raw))
    now = time.monotonic()
    with _LOCK:
        hit = _CACHE.get(key)
    if hit and not refresh and now - hit[0] < CHECK_TTL:
        return hit[1]
    try:
        res = {"mcp": _check_mcp, "llm": _check_llm, "db": _check_db}[kind](env, name)
    except Exception as e:  # 검사 자체가 넘어지면 연결 안 됨으로 본다
        res = {"ok": False, "reason": REASON_DOWN, "detail": str(e)[:300]}
    with _LOCK:
        _CACHE[key] = (now, res)
    return res


def _raw(env, kind: str, name: str):
    if not name:
        return None
    if kind == "mcp":
        return env.secrets.raw_mcp(name)
    if kind == "llm":
        return env.secrets.raw_llm(name)
    if kind == "db":
        return env.secrets.raw_connection(name)
    return None


def _check_mcp(env, name: str) -> dict:
    from nodeflow.core import mcpconn

    try:
        value = env.secrets.mcp(name)
    except Exception as e:
        return {"ok": False, "reason": REASON_CONFIG, "detail": str(e)}
    try:
        tools = mcpconn.Client(name, value).list_tools(refresh=True)
    except mcpconn.McpError as e:
        msg = str(e)
        reason = (REASON_AUTH if "인증" in msg else REASON_MOCK if "목업 파일" in msg and "없습니다" in msg
                  else REASON_CONFIG if "목업 파일" in msg else REASON_DOWN)
        return {"ok": False, "reason": reason, "detail": msg}
    return {"ok": True, "reason": "", "detail": f"도구 {len(tools)}개", "tools": [t.get("name") for t in tools]}


def _check_llm(env, name: str) -> dict:
    from nodeflow.core import llmconn

    value = env.secrets.raw_llm(name) or {}
    key_value = env.secrets.data.get("keys", {}).get(value.get("api_key")) if value.get("api_key") else None
    res = llmconn.test_connection(value, key_value)
    if res["ok"]:
        return {"ok": True, "reason": "", "detail": ""}
    step = next(s for s in res["steps"] if not s["ok"])
    msg = step["message"]
    if step["step"] == "설정":
        reason = REASON_CONFIG
    elif step["step"] == "모델":
        reason = REASON_MODEL
    elif "인증" in msg or "HTTP 401" in msg or "HTTP 403" in msg:
        reason = REASON_AUTH
    else:
        reason = REASON_DOWN
    return {"ok": False, "reason": reason, "detail": msg}


def _check_db(env, name: str) -> dict:
    from nodeflow.core import dbconn

    res = dbconn.test_connection(env.secrets.raw_connection(name), env.secrets.root)
    if res["ok"]:
        return {"ok": True, "reason": "", "detail": ""}
    step = next(s for s in res["steps"] if not s["ok"])
    msg = step["message"]
    reason = {"설정": REASON_CONFIG, "드라이버": REASON_DRIVER}.get(step["step"])
    if reason is None:
        reason = REASON_AUTH if step["step"] == "계정" and "아이디·비밀번호" in msg else REASON_DOWN
    return {"ok": False, "reason": reason, "detail": msg}


def node_status(env, node) -> dict | None:
    """노드 하나의 연결 상태. 문제없으면 None.

    {"state": "off" | "partial", "reason": "서버 응답 없음", "message": 한 줄 설명,
     "items": [{kind, name, ok, reason, detail, tools}], "tools": [안 되는 도구]}
    """
    try:
        needs = node.connections()
    except Exception:
        return None
    if not needs:
        return None
    items = []
    for need in needs:
        r = check(env, need["kind"], need.get("name") or "")
        items.append({"kind": need["kind"], "name": need.get("name") or "", "role": need.get("role", "main"),
                      "ok": r["ok"], "reason": r.get("reason", ""), "detail": r.get("detail", ""),
                      "tools": list(need.get("tools") or [])})
    bad_main = [i for i in items if i["role"] == "main" and not i["ok"]]
    tool_items = [i for i in items if i["role"] == "tools"]
    bad_tools = [i for i in tool_items if not i["ok"]]

    def line(i: dict) -> str:
        return f"{KIND_LABEL.get(i['kind'], i['kind'])} '{i['name']}': {i['reason']}"

    if bad_main or (tool_items and len(bad_tools) == len(tool_items)):
        bad = bad_main or bad_tools
        return {"state": "off", "reason": bad[0]["reason"], "items": items,
                "tools": [t for i in bad_tools for t in i["tools"]],
                "message": "비연결 — " + "; ".join(line(i) for i in bad)}
    if bad_tools:
        tools = [t for i in bad_tools for t in i["tools"]]
        return {"state": "partial", "reason": bad_tools[0]["reason"], "items": items, "tools": tools,
                "message": f"일부 비연결 — 도구 {', '.join(tools)} ("
                           + "; ".join(line(i) for i in bad_tools) + ")"}
    return None
