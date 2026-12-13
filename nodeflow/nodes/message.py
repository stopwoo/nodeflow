"""사용자와 주고받는 노드 중 기다리지 않는 것 (설계서 13-7), 그리고 공용 정보 읽기 (13-4).

- notify : 메시지만 보내고 바로 다음 노드로 간다. 예: "신청이 접수되었습니다"
- end    : 흐름을 여기서 끝내고 마지막 메시지를 보낸다. 안쪽 파이프라인에서 불러도 Run 전체가 끝난다
- context.get : Run의 공용 정보(Context)에서 값 하나를 꺼낸다. 예: 로그인한 사용자 id

notify·end는 "이 메시지를 보낸다"까지만 한다. 편집 화면은 팝업으로, 서버 호출은 응답의 messages로 보여 준다.
"""

from __future__ import annotations

from nodeflow.core.node import Context, Node, Port, Result, parse_ports
from nodeflow.core.registry import register
from nodeflow.core.template import lookup, render


class _MessageNode(Node):
    category = "사용자"
    config = {"message": "", "inputs": {"data": "any?"}}
    config_help = {
        "message": "보낼 문구. {data.name}처럼 입력 값을, {context.user_name}처럼 공용 정보를 끼워 넣을 수 있다",
        "inputs": "문구에 쓸 입력 포트 (이름 -> 타입)",
    }
    timeout = 5

    def input_ports(self) -> dict[str, Port]:
        return parse_ports(self.config.get("inputs") or {})

    def validate(self) -> list[str]:
        errs = []
        if not str(self.config.get("message") or "").strip():
            errs.append("message(보낼 문구)를 적어야 합니다")
        try:
            parse_ports(self.config.get("inputs") or {})
        except ValueError as e:
            errs.append(f"inputs: {e}")
        return errs

    def _text(self, inputs: dict, ctx: Context) -> str:
        return render(str(self.config["message"]), {**inputs, "context": ctx.vars})


@register("notify")
class NotifyNode(_MessageNode):
    label = {"ko": "알림", "en": "Notify"}
    description = {
        "ko": "메시지만 보내고 기다리지 않고 바로 다음 노드로 간다. 예: \"신청이 접수되었습니다\"",
        "en": "Sends a message and moves on without waiting. E.g. \"Your request was received\"",
    }
    outputs = {"message": "string"}
    example = {"config": {"message": "{data.name}님, 신청이 접수되었습니다"},
               "inputs": {"data": {"name": "홍길동"}}, "outputs": {"message": "홍길동님, 신청이 접수되었습니다"}}
    ui = {"color": "#0284c7", "icon": "bell"}

    def run(self, inputs: dict, ctx: Context) -> Result:
        text = self._text(inputs, ctx)
        ctx.emit("notify", text)
        return Result.ok({"message": text}, message=text)


@register("end")
class EndNode(_MessageNode):
    label = {"ko": "종료", "en": "End"}
    description = {
        "ko": "흐름을 여기서 끝내고 마지막 메시지를 보낸다. 다른 길에서 돌던 노드도 멈춘다. "
              "예: \"대상 장치가 없어 신청을 마칩니다\"",
        "en": "Ends the whole flow here and sends a final message; other running branches stop. "
              "E.g. \"No device to stop, so the request ends here\"",
    }
    example = {"config": {"message": "대상 장치가 없어 신청을 마칩니다"}}
    ui = {"color": "#475569", "icon": "stop"}

    def run(self, inputs: dict, ctx: Context) -> Result:
        text = self._text(inputs, ctx)
        ctx.emit("end", text)
        return Result("ok", {}, None, text, None, {"end": True, "ended_by": ctx.path})


@register("context.get")
class ContextGetNode(Node):
    label = {"ko": "공용 정보 읽기", "en": "Read context"}
    description = {
        "ko": "Run의 공용 정보(Context)에서 값 하나를 꺼낸다. 사용자 이름처럼 모든 노드가 봐야 하는 값은 "
              "입력으로 넘기지 않고 Context에 둔다.",
        "en": "Reads one value from the run's shared context. Values every node needs (like the user name) "
              "live in the context instead of being passed as inputs.",
    }
    category = "기본"
    outputs = {"value": "any"}
    config = {"key": "", "type": "any", "required": True, "default": None}
    config_help = {
        "key": "꺼낼 이름. 점으로 안쪽 칸도 된다 (예: user_id, user.dept)",
        "type": "값의 타입 (string, number, bool, object, list, any)",
        "required": "값이 없으면 실패로 볼지",
        "default": "값이 없을 때 쓸 값",
    }
    example = {"config": {"key": "user_id", "type": "string"}, "outputs": {"value": "u1"}}
    ui = {"color": "#0f766e", "icon": "key"}
    timeout = 5

    def output_ports(self) -> dict[str, Port]:
        return {"value": Port(self.config.get("type") or "any")}

    def validate(self) -> list[str]:
        return [] if str(self.config.get("key") or "").strip() else ["key(꺼낼 이름)를 적어야 합니다"]

    def run(self, inputs: dict, ctx: Context) -> Result:
        value = lookup(ctx.vars or {}, str(self.config["key"]))
        if value is None:
            value = self.config.get("default")
        if value is None and self.config.get("required"):
            have = ", ".join(ctx.vars or {}) or "없음"
            return Result.fail(f"공용 정보(context)에 '{self.config['key']}'이 없습니다 (있는 것: {have})")
        return Result.ok({"value": value})
