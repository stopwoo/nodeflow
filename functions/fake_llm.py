"""연습용 가짜 LLM. 실제 모델 대신 정해진 규칙으로 답한다."""

import re

VAGUE = ("그냥", "몰라", "없음", "모름", "ㅇㅇ", "test", "테스트")


def judge_reason(text: str | None = None) -> dict:
    """사용 중지 사유가 충분한지 OK / LOOP로 판정한다."""
    t = (text or "").strip()
    if len(t) < 10:
        return {"verdict": "LOOP", "feedback": "사유가 너무 짧습니다. 왜 더 이상 쓰지 않는지 10자 이상 적어 주세요."}
    if any(w in t for w in VAGUE):
        return {"verdict": "LOOP", "feedback": "사유가 구체적이지 않습니다. 장치를 멈추려는 이유를 적어 주세요."}
    return {"verdict": "OK", "feedback": ""}


# ---------------------------------------------------------------- 프롬프트 틀용 (15-2)

def _sloppy(messages: list | None, config: dict | None) -> bool:
    """config.fake_sloppy가 켜져 있으면 첫 답은 일부러 형식을 틀린다 (다시 묻기 시험용)."""
    return bool((config or {}).get("fake_sloppy")) and len(messages or []) <= 2


def judge(text: str | None = None, messages: list | None = None, config: dict | None = None):
    """판정 틀: 사유가 충분하면 OK, 아니면 LOOP와 다시 물을 말."""
    if _sloppy(messages, config):
        return "음… OK인 것 같아요"
    v = judge_reason(text)
    return {"result": v["verdict"], "reason": v["feedback"] or "사유가 구체적입니다"}


def classify(text: str | None = None, messages: list | None = None, config: dict | None = None):
    """분류 틀: 보기 이름(또는 그 첫 낱말)이 글에 있으면 그 보기, 없으면 마지막 보기."""
    labels = [str(x) for x in (config or {}).get("labels") or []]
    if _sloppy(messages, config):
        return {"label": "보기에 없는 것"}
    t = text or ""
    for label in labels:
        if label in t or label.split()[0] in t:
            return {"label": label, "reason": f"글에 '{label.split()[0]}'가 있습니다"}
    return {"label": labels[-1] if labels else "", "reason": "맞는 보기가 없어 마지막 보기"}


def extract(text: str | None = None, config: dict | None = None):
    """값 뽑아내기 틀: 장치 번호(D-123), 날짜(2026-12-13), 사용자 id(u1)를 찾는다. 모르는 항목은 null."""
    t = text or ""
    found = {
        "device_id": re.search(r"D-\d+", t),
        "date": re.search(r"\d{4}-\d{2}-\d{2}", t),
        "user_id": re.search(r"\bu\d+\b", t),
    }
    return {k: (found[k].group(0) if found.get(k) else None) for k in ((config or {}).get("fields") or {})}


def agent(messages: list | None = None, tools: list | None = None, text: str | None = None, config: dict | None = None):
    """에이전트 노드용 가짜 LLM (15-3): 장치 목록 조회 → (도구가 있으면) 사용 중지 신청 저장 → 최종 답.

    config.fake_rogue가 켜져 있으면 처음에 고르지 않은 도구(cancel_request)를 부르려 한다 (막히는지 시험)."""
    import json

    msgs = messages or []
    names = {t["function"]["name"] for t in tools or []}
    done = {m.get("name"): m for m in msgs if m.get("role") == "tool"}
    m = re.search(r"\bu\d+\b", text or "")
    uid = m.group(0) if m else "u1"
    if (config or {}).get("fake_rogue") and "cancel_request" not in done:
        return {"tool_calls": [{"name": "cancel_request", "arguments": {"request_no": "SR-0001"}}]}
    if "list_devices" not in done:
        return {"content": "", "tool_calls": [{"name": "list_devices", "arguments": {"user_id": uid}}]}
    if "save_stop_request" in names and "save_stop_request" not in done:
        try:
            devices = json.loads(done["list_devices"]["content"]).get("devices") or []
        except ValueError:
            devices = []
        if not devices:
            return {"content": f"{uid}의 저장 장치가 없어 신청하지 않았습니다"}
        want = "hdd" if any(w in (text or "") for w in ("하드", "HDD", "hdd")) else "usb"
        dev = next((d for d in devices if d.get("kind") == want), devices[0])
        return {"tool_calls": [{"name": "save_stop_request",
                                "arguments": {"user_id": uid, "device_id": dev["device_id"], "reason": text or ""}}]}
    last = list(done.values())[-1]["content"]
    return {"content": f"처리했습니다. 마지막 결과: {last}"}


def agent_forever(**_):
    """끝내지 않고 계속 도구를 부르는 가짜 LLM (반복 상한 시험용)."""
    return {"tool_calls": [{"name": "echo", "arguments": {"text": "또"}}]}


def summarize(text: str | None = None, config: dict | None = None) -> str:
    """요약 틀: 앞에서부터 max_sentences 문장."""
    n = int((config or {}).get("max_sentences") or 3)
    parts = [p.strip() for p in re.split(r"(?<=[.!?。])\s+|\n+", text or "") if p.strip()]
    return " ".join(parts[:n])
