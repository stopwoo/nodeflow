"""문구 틀 채우기와 설정값 안의 {{params.x}} 바꾸기."""

from __future__ import annotations

import json
import re
from typing import Any

_VAR = re.compile(r"\{([A-Za-z_가-힣][\w가-힣]*(?:\.[\w가-힣]+)*)\}")
_PARAM = re.compile(r"\{\{\s*params\.([\w가-힣]+)\s*\}\}")


def lookup(data: Any, dotted: str) -> Any:
    cur = data
    for part in dotted.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, (list, tuple)) and part.lstrip("-").isdigit():
            i = int(part)
            cur = cur[i] if -len(cur) <= i < len(cur) else None
        else:
            return None
    return cur


def _text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def render(template: str, data: dict) -> str:
    """"{device.name} 장치" 같은 틀에 값을 채운다. 없는 값은 빈칸."""
    return _VAR.sub(lambda m: _text(lookup(data, m.group(1))), template)


def template_vars(template: str) -> list[str]:
    return [m.group(1).split(".")[0] for m in _VAR.finditer(template)]


class ParamError(Exception):
    pass


def resolve_params(value: Any, params: dict) -> Any:
    """설정값 안의 {{params.이름}}을 실제 값으로 바꾼다. 통째로 하나면 원래 타입 그대로."""
    if isinstance(value, str):
        whole = _PARAM.fullmatch(value.strip())
        if whole:
            name = whole.group(1)
            if name not in params:
                raise ParamError(f"파라미터 '{name}'가 파이프라인 params에 없습니다")
            return params[name]

        def sub(m: re.Match) -> str:
            if m.group(1) not in params:
                raise ParamError(f"파라미터 '{m.group(1)}'가 파이프라인 params에 없습니다")
            return _text(params[m.group(1)])

        return _PARAM.sub(sub, value)
    if isinstance(value, dict):
        return {k: resolve_params(v, params) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_params(v, params) for v in value]
    return value
