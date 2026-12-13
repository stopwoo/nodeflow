"""code: 기존 파이썬 함수를 감싸 노드로 쓴다. 노드 안의 세부 로직은 여기에 둔다."""

from __future__ import annotations

import importlib
import inspect
from typing import Any, Callable

from nodeflow.core.node import Context, Node, Port, Result, parse_ports
from nodeflow.core.registry import register


def load_function(path: str) -> Callable:
    """"functions.demo:make_request_no" 형식의 경로로 함수를 찾는다."""
    if ":" not in path:
        raise ValueError(f"함수 경로는 '모듈:함수' 형식이어야 합니다 ({path!r})")
    mod_name, _, attr = path.partition(":")
    module = importlib.import_module(mod_name)
    fn = getattr(module, attr, None)
    if not callable(fn):
        raise ValueError(f"'{path}'에 함수가 없습니다")
    return fn


def call_function(fn: Callable, kwargs: dict, ctx: Context | None = None, config: dict | None = None) -> Any:
    sig = inspect.signature(fn)
    accepts_any = any(p.kind is p.VAR_KEYWORD for p in sig.parameters.values())
    args = {k: v for k, v in kwargs.items() if accepts_any or k in sig.parameters}
    if "ctx" in sig.parameters:
        args["ctx"] = ctx
    if "config" in sig.parameters:
        args["config"] = config or {}
    return fn(**args)


@register("code")
class CodeNode(Node):
    label = {"ko": "함수 실행", "en": "Run function"}
    description = {
        "ko": "파이썬 함수를 불러 실행한다. 입력 포트 값이 같은 이름의 인자로 들어가고, "
              "함수가 돌려준 dict가 출력 포트가 된다 (Result를 돌려줘도 된다).",
        "en": "Calls a Python function. Input ports become keyword arguments of the same name, "
              "and the returned dict becomes the output ports (returning a Result also works).",
    }
    category = "코드"
    config = {"function": "", "inputs": {}, "outputs": {"result": "any"}, "args": {}}
    config_help = {
        "function": "'모듈:함수' 형식. 예: functions.demo:make_request_no",
        "inputs": "입력 포트 (이름 -> 타입)",
        "outputs": "출력 포트 (이름 -> 타입). 함수가 dict가 아닌 값을 돌려주면 첫 출력 포트에 넣는다",
        "args": "함수의 config 인자로 넘길 고정값",
    }
    example = {
        "config": {"function": "functions.demo:shout", "inputs": {"text": "string"}, "outputs": {"text": "string"}},
        "inputs": {"text": "hi"},
        "outputs": {"text": "HI!"},
    }
    ui = {"color": "#6b7280", "icon": "code"}

    def input_ports(self) -> dict[str, Port]:
        return parse_ports(self.config.get("inputs") or {})

    def output_ports(self) -> dict[str, Port]:
        return parse_ports(self.config.get("outputs") or {})

    def validate(self) -> list[str]:
        try:
            load_function(str(self.config.get("function") or ""))
            self.input_ports(), self.output_ports()
        except Exception as e:
            return [str(e)]
        return []

    async def run(self, inputs: dict, ctx: Context) -> Result:
        import asyncio

        fn = load_function(self.config["function"])
        if inspect.iscoroutinefunction(fn):
            value = await call_function(fn, inputs, ctx, self.config.get("args"))
        else:
            value = await asyncio.to_thread(call_function, fn, inputs, ctx, self.config.get("args"))
        if isinstance(value, Result):
            return value
        outs = list(self.output_ports())
        if isinstance(value, dict) and (not outs or set(value) & set(outs)):
            return Result.ok(value)
        return Result.ok({outs[0]: value} if outs else {})
