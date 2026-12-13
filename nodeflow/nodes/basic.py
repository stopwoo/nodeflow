"""연습용 작은 노드: 고정값, 숫자 더하기 (1단계 확인용)."""

from __future__ import annotations

from nodeflow.core.node import PORT_TYPES, Context, Node, Port, Result
from nodeflow.core.registry import register


@register("const")
class ConstNode(Node):
    label = {"ko": "고정값", "en": "Constant"}
    description = {"ko": "설정에 적은 값을 그대로 내보낸다.", "en": "Outputs the value written in its config."}
    category = "기본"
    outputs = {"value": "any"}
    config = {"value": None, "type": "any"}
    config_help = {"value": "내보낼 값", "type": "값의 타입 (string, number, bool, object, list, any)"}
    example = {"config": {"value": 3, "type": "number"}, "outputs": {"value": 3}}
    ui = {"color": "#78716c", "icon": "value"}
    timeout = None

    def output_ports(self) -> dict[str, Port]:
        return {"value": Port(self.config.get("type") or "any")}

    def validate(self) -> list[str]:
        t = self.config.get("type") or "any"
        return [] if t in PORT_TYPES else [f"type '{t}'은 쓸 수 없습니다"]

    def run(self, inputs: dict, ctx: Context) -> Result:
        return Result.ok({"value": self.config.get("value")})


@register("math.add")
class AddNode(Node):
    label = {"ko": "더하기", "en": "Add"}
    description = {"ko": "두 수를 더한다.", "en": "Adds two numbers."}
    category = "기본"
    inputs = {"a": "number", "b": {"type": "number", "default": 0}}
    outputs = {"sum": "number"}
    example = {"inputs": {"a": 1, "b": 2}, "outputs": {"sum": 3}}
    ui = {"color": "#0891b2", "icon": "plus"}
    timeout = 5

    def run(self, inputs: dict, ctx: Context) -> Result:
        return Result.ok({"sum": inputs["a"] + inputs["b"]})
