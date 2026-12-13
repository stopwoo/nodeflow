"""예제·테스트용 함수."""

import random
import time


def shout(text: str) -> dict:
    return {"text": text.upper() + "!"}


def slow_double(x: float, seconds: float = 1.0) -> dict:
    """동시 실행 확인용: 일부러 느리게 두 배를 만든다."""
    time.sleep(seconds)
    return {"y": x * 2}


def sleep_forever(x=None) -> dict:
    time.sleep(3)
    return {"y": x}


_calls = {"n": 0}


def flaky(x=None) -> dict:
    """처음 한 번은 실패, 그다음은 성공 (재시도 확인용)."""
    _calls["n"] += 1
    if _calls["n"] % 2 == 1:
        raise RuntimeError("일부러 낸 첫 번째 실패")
    return {"y": x}


def pick_excluding(n, config=None, **_):
    """입력 숫자 n을 그대로 내보내고, n을 뺀 min~max 중 하나를 무작위로 고른다."""
    cfg = config or {}
    lo = int(cfg.get("min", 1))
    hi = int(cfg.get("max", 60))
    n = int(n)
    candidates = [x for x in range(lo, hi + 1) if x != n]
    if not candidates:
        raise ValueError(f"{lo}~{hi} 범위에서 {n}을 빼면 고를 숫자가 없습니다")
    return {"input": n, "pick": random.choice(candidates)}