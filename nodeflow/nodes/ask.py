"""ask: 사용자에게 묻고, 답이 올 때까지 실행을 멈춘다 (설계서 13-7).

답 형식은 설정(answer_type)으로 고른다.
- text   : 글로 쓰기 (사유 입력처럼)
- choice : 목록에서 고르기 (options 입력으로 받은 목록, 또는 설정 choices에 적은 보기)
- yesno  : 예 / 아니오 (답은 true / false)
- auto   : 목록이 들어오면 choice, 아니면 text (예전 동작)

보여 주는 방법은 부르는 쪽이 정한다: 편집 화면에서는 팝업, 서버로 쓰면 채팅 창.
"""

from __future__ import annotations

from typing import Any

from nodeflow.core.node import Context, Node, Port, Result, parse_ports
from nodeflow.core.registry import register
from nodeflow.core.template import lookup, render

ANSWER_TYPES = ("auto", "text", "choice", "yesno")
YES = ("예", "네", "y", "yes", "true", "1", "o", "ㅇ")
NO = ("아니오", "아니요", "아니", "n", "no", "false", "2", "x")


@register("ask")
class AskNode(Node):
    label = {"ko": "질문", "en": "Ask"}
    description = {
        "ko": "질문을 보내고 답이 올 때까지 멈춘다. 답이 오면 그 자리부터 이어 간다. "
              "답 형식: 글로 쓰기 / 목록에서 고르기 / 예·아니오.",
        "en": "Sends a question and pauses until the answer arrives, then continues from here. "
              "Answer types: free text / pick from a list / yes-no.",
    }
    category = "사용자"
    outputs = {"answer": "any", "selected": "any"}
    config = {
        "question": "",
        "answer_type": "auto",
        "choices": [],
        "required": True,
        "inputs": {"data": "any?"},
        "value_key": "",
        "label_key": "",
        "min_length": 0,
    }
    config_help = {
        "question": "질문 문구. {data.name}처럼 입력 값을, {context.user_name}처럼 공용 정보를 끼워 넣을 수 있다",
        "answer_type": "답 형식: text(글로 쓰기) / choice(목록에서 고르기) / yesno(예·아니오) / auto(목록이 오면 choice)",
        "choices": "choice일 때 고정 보기. 예: [\"본인\", \"대리\"] 또는 [{\"value\": \"A\", \"label\": \"에이\"}]. options 입력이 오면 그쪽을 쓴다",
        "required": "빈 답을 막을지",
        "inputs": "질문에 쓸 입력 포트 (이름 -> 타입). options(list)는 항상 있음",
        "value_key": "options가 객체 목록일 때 답으로 쓸 칸 (예: device_id)",
        "label_key": "options가 객체 목록일 때 화면에 보일 칸 (예: name)",
        "min_length": "글 답의 최소 글자 수",
    }
    example = {
        "config": {"question": "{data.name}님, 중지할 장치를 고르세요", "answer_type": "choice",
                   "value_key": "device_id", "label_key": "name"},
        "inputs": {"data": {"name": "홍길동"}, "options": [{"device_id": "D-1", "name": "USB 1"}]},
        "outputs": {"answer": "D-1", "selected": {"device_id": "D-1", "name": "USB 1"}},
    }
    ui = {"color": "#ca8a04", "icon": "chat"}
    timeout = None

    def input_ports(self) -> dict[str, Port]:
        ports = parse_ports(self.config.get("inputs") or {})
        ports["options"] = Port("list", required=False)
        return ports

    def validate(self) -> list[str]:
        errs = []
        if not str(self.config.get("question") or "").strip():
            errs.append("question(질문 문구)을 적어야 합니다")
        if self.config.get("answer_type") not in ANSWER_TYPES:
            errs.append(f"answer_type은 {' / '.join(ANSWER_TYPES)} 중 하나")
        if not isinstance(self.config.get("choices") or [], list):
            errs.append("choices는 목록으로 적습니다. 예: [\"본인\", \"대리\"]")
        try:
            parse_ports(self.config.get("inputs") or {})
        except ValueError as e:
            errs.append(f"inputs: {e}")
        return errs

    def _kind(self, options: list | None) -> str:
        kind = self.config.get("answer_type") or "auto"
        if kind == "auto":
            return "choice" if (options or self.config.get("choices")) else "text"
        return kind

    def _choices(self, options: list | None) -> list[dict]:
        out = []
        vk, lk = self.config.get("value_key"), self.config.get("label_key")
        for i, opt in enumerate(options or []):
            if isinstance(opt, dict):
                value = lookup(opt, vk) if vk else opt.get("value", opt)
                label = lookup(opt, lk) if lk else opt.get("label", value)
            else:
                value = label = opt
            out.append({"value": value, "label": str(label), "index": i + 1})
        return out

    def run(self, inputs: dict, ctx: Context) -> Result:
        question = render(str(self.config["question"]), {**inputs, "context": ctx.vars})
        options = inputs.get("options")
        if not options and self.config.get("choices"):
            options = list(self.config["choices"])
        kind = self._kind(options)
        if kind == "yesno":
            options = [{"value": True, "label": "예"}, {"value": False, "label": "아니오"}]
        choices = self._choices(options) if kind in ("choice", "yesno") else []
        if kind == "choice" and not choices:
            return Result.fail("고를 목록이 비어 있습니다 (options 입력이나 설정 choices를 확인하세요)")

        def ask(msg: str) -> Result:
            q = {"node": ctx.path, "message": msg, "required": bool(self.config.get("required")),
                 "answer_type": kind}
            if choices:
                q["choices"] = [{"value": c["value"], "label": c["label"]} for c in choices]
            return Result.ask(msg, questions={ctx.path: q})

        if not ctx.has_answer:
            return ask(question)
        answer: Any = ctx.answer
        if isinstance(answer, str):
            answer = answer.strip()
        if answer in (None, "") and self.config.get("required"):
            return ask(f"답이 비어 있습니다. {question}")
        if kind == "yesno":
            yes = self._yes_no(answer)
            if yes is None:
                return ask(f"예 또는 아니오로 답해 주세요. {question}")
            return Result.ok({"answer": yes, "selected": None})
        if choices:
            picked = self._match(answer, choices)
            if picked is None:
                return ask(f"목록에 없는 값입니다 ({answer}). {question}")
            return Result.ok({"answer": picked["value"], "selected": options[picked["index"] - 1]})
        min_len = int(self.config.get("min_length") or 0)
        if isinstance(answer, str) and len(answer) < min_len:
            return ask(f"{min_len}자 이상 적어 주세요. {question}")
        return Result.ok({"answer": answer, "selected": None})

    @staticmethod
    def _yes_no(answer: Any) -> bool | None:
        if isinstance(answer, bool):
            return answer
        text = str(answer).strip().lower()
        if text in YES:
            return True
        if text in NO:
            return False
        return None

    @staticmethod
    def _match(answer: Any, choices: list[dict]) -> dict | None:
        for c in choices:
            if c["value"] == answer or str(c["value"]) == str(answer):
                return c
        for c in choices:
            if c["label"] == str(answer):
                return c
        if isinstance(answer, (int, str)) and str(answer).isdigit():  # 번호로 고르기 (1부터)
            n = int(answer)
            if 1 <= n <= len(choices):
                return choices[n - 1]
        return None
