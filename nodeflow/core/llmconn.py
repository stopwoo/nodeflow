"""LLM 연결 (설계서 15-2): OpenAI 호환 API(딥시크, 로컬 모델, Claude 호환 게이트웨이 등)를 이름으로 관리한다.

secrets.json 모양은 예전 그대로다. 키 값은 keys에 따로 두고 llm에는 키의 '이름'만 적는다.

  "llm":  { "deepseek": {"base_url": "https://.../v1", "model": "deepseek-chat", "api_key": "DEEPSEEK_API_KEY"} },
  "keys": { "DEEPSEEK_API_KEY": "sk-..." }
"""

from __future__ import annotations

import re
import time
from typing import Any

MASK = "********"
TIMEOUT = 8


class LlmConnError(Exception):
    pass


def key_name_for(name: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_") + "_API_KEY"


def check_value(value: Any) -> dict:
    if not isinstance(value, dict):
        raise LlmConnError("LLM 연결 정보는 {base_url, model, api_key} 모양이어야 합니다")
    base = str(value.get("base_url") or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise LlmConnError("주소(base_url)는 http:// 또는 https:// 로 시작해야 합니다. 예: https://api.deepseek.com/v1")
    out = {"base_url": base, "model": str(value.get("model") or "").strip()}
    if value.get("api_key"):
        out["api_key"] = str(value["api_key"])
    return out


def public_view(name: str, value: dict, keys: dict) -> dict:
    v = dict(value or {})
    return {"name": name, "base_url": v.get("base_url", ""), "model": v.get("model", ""),
            "api_key": v.get("api_key") or "", "has_key": bool(v.get("api_key") and keys.get(v["api_key"]))}


def test_connection(value: dict, key_value: str | None, transport: Any = None) -> dict:
    """설정 → 주소·인증(GET /models) → 모델 순서로 확인한다. /models가 없는 서버는 짧은 대화 한 번으로 본다."""
    import httpx

    started = time.monotonic()
    steps: list[dict] = []

    def add(step: str, ok: bool, message: str) -> None:
        if key_value:
            message = message.replace(key_value, MASK)
        steps.append({"step": step, "ok": ok, "message": message})

    def done() -> dict:
        ok = bool(steps) and all(s["ok"] for s in steps)
        return {"ok": ok, "steps": steps, "elapsed_ms": int((time.monotonic() - started) * 1000),
                "failed_step": next((s["step"] for s in steps if not s["ok"]), None)}

    try:
        v = check_value(value)
    except LlmConnError as e:
        add("설정", False, str(e))
        return done()
    add("설정", True, f"{v['base_url']} · 모델 {v['model'] or '(노드에서 정함)'}" + (" · 키 있음" if key_value else " · 키 없음"))
    headers = {"Authorization": f"Bearer {key_value}"} if key_value else {}
    try:
        with httpx.Client(timeout=TIMEOUT, transport=transport) as cl:
            r = cl.get(v["base_url"] + "/models", headers=headers)
            if r.status_code == 404 and v["model"]:  # /models가 없는 서버: 아주 짧은 대화로 확인
                r2 = cl.post(v["base_url"] + "/chat/completions", headers=headers,
                             json={"model": v["model"], "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1})
                if r2.status_code >= 400:
                    add("주소·인증", False, f"HTTP {r2.status_code}: {r2.text[:200]}")
                else:
                    add("주소·인증", True, "대화 한 번 성공 (/models는 없는 서버)")
                    add("모델", True, f"{v['model']} 응답함")
                return done()
    except httpx.HTTPError as e:
        add("주소·인증", False, f"{v['base_url']}에 닿지 못했습니다: {e}")
        return done()
    if r.status_code in (401, 403):
        add("주소·인증", False, f"인증이 거부되었습니다 (HTTP {r.status_code}). API 키를 확인하세요")
        return done()
    if r.status_code >= 400:
        add("주소·인증", False, f"HTTP {r.status_code}: {r.text[:200]}")
        return done()
    try:
        models = [m.get("id") for m in (r.json().get("data") or []) if isinstance(m, dict)]
    except ValueError:
        models = []
    add("주소·인증", True, f"모델 목록 받음 ({len(models)}개)")
    if v["model"]:
        if not models or v["model"] in models:
            add("모델", True, f"{v['model']}" + (" 있음" if models else " (목록이 비어 확인 생략)"))
        else:
            add("모델", False, f"'{v['model']}'가 서버 모델 목록에 없습니다. 있는 것: {', '.join(models[:10])}")
    return done()
