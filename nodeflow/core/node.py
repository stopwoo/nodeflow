"""모든 노드가 따르는 공통 틀: Port, Result, Context, Node (설계서 3장)."""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    from nodeflow.core.env import Env

PORT_TYPES = ("string", "number", "bool", "object", "list", "any")

STATUSES = ("ok", "ask", "fail", "skip")

LANGS = ("ko", "en")  # 화면 언어. 다른 언어는 여기에 더하고 이름·설명에 칸만 추가하면 된다


def texts(value: Any) -> dict[str, str]:
    """표시 이름·설명 값을 {언어: 글} 로 맞춘다. 글자 하나만 적으면 한국어로 본다."""
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items() if v not in (None, "")}
    return {"ko": str(value)} if value not in (None, "") else {}


def pick_text(value: Any, lang: str = "ko") -> str:
    """원하는 언어의 글. 없으면 한국어, 그것도 없으면 아무 언어나."""
    t = texts(value)
    return t.get(lang) or t.get("ko") or next(iter(t.values()), "")


class _NoAnswer:
    def __repr__(self) -> str:
        return "NO_ANSWER"

    def __bool__(self) -> bool:
        return False


NO_ANSWER: Any = _NoAnswer()


@dataclass
class Port:
    """포트 하나. "string", "number?"(끝에 ?면 선택 입력)처럼 짧게 적어도 된다."""

    type: str = "any"
    required: bool = True
    default: Any = None
    description: str = ""

    @classmethod
    def parse(cls, spec: Any) -> "Port":
        if isinstance(spec, Port):
            return spec
        if isinstance(spec, str):
            port = cls(type=spec.rstrip("?"), required=not spec.endswith("?"))
        elif isinstance(spec, dict):
            raw = str(spec.get("type", "any"))
            port = cls(
                type=raw.rstrip("?"),
                required=bool(spec.get("required", True)) and not raw.endswith("?") and "default" not in spec,
                default=spec.get("default"),
                description=str(spec.get("description", "")),
            )
        else:
            raise ValueError(f"포트 정의를 읽을 수 없음: {spec!r}")
        if port.type not in PORT_TYPES:
            raise ValueError(f"모르는 포트 타입 '{port.type}' (가능: {', '.join(PORT_TYPES)})")
        return port

    def to_dict(self) -> dict:
        d: dict[str, Any] = {"type": self.type, "required": self.required}
        if self.default is not None:
            d["default"] = self.default
        if self.description:
            d["description"] = self.description
        return d


def parse_ports(specs: dict | None) -> dict[str, Port]:
    return {name: Port.parse(s) for name, s in (specs or {}).items()}


def types_compatible(src: str, dst: str) -> bool:
    return src == "any" or dst == "any" or src == dst


def value_matches(type_: str, value: Any) -> bool:
    if value is None or type_ == "any":
        return True
    if type_ == "string":
        return isinstance(value, str)
    if type_ == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_ == "bool":
        return isinstance(value, bool)
    if type_ == "object":
        return isinstance(value, dict)
    if type_ == "list":
        return isinstance(value, (list, tuple))
    return True


@dataclass
class Result:
    status: str = "ok"  # "ok" | "ask" | "fail" | "skip"
    outputs: dict = field(default_factory=dict)  # 출력 포트 이름 -> 값
    route: str | None = None  # 분기 노드가 고른 출구 이름
    message: str | None = None  # 사용자 안내나 에러 메시지
    # 설계서에 더한 칸: 멈췄다 이어 갈 때 노드가 기억할 내부 상태(subflow, loop)와 로그용 부가 정보
    state: Any = None
    meta: dict = field(default_factory=dict)

    @classmethod
    def ok(cls, outputs: dict | None = None, route: str | None = None, **meta: Any) -> "Result":
        return cls("ok", outputs or {}, route, None, None, meta)

    @classmethod
    def ask(cls, message: str, state: Any = None, **meta: Any) -> "Result":
        return cls("ask", {}, None, message, state, meta)

    @classmethod
    def fail(cls, message: str, **meta: Any) -> "Result":
        return cls("fail", {}, None, message, None, meta)

    @classmethod
    def skip(cls, message: str | None = None) -> "Result":
        return cls("skip", {}, None, message)


@dataclass
class Context:
    """노드가 실행될 때 받는 주변 정보."""

    env: "Env"
    run_id: str
    path: str  # 파이프라인 안의 위치. 바깥 노드는 "pick_device", 안쪽은 "reason_loop/ask_reason"
    depth: int = 0
    answer: Any = NO_ANSWER  # 이 노드(ask)에 온 사용자 답
    answers: dict = field(default_factory=dict)  # 이어 가기 때 받은 모든 답 (subflow가 안쪽으로 넘김)
    node_state: Any = None  # 지난번 ask로 멈출 때 이 노드가 남긴 상태
    connected: frozenset = frozenset()  # 이 노드에서 선이 이어진 출력 포트·출구 이름
    params: dict = field(default_factory=dict)
    engine: Any = None  # subflow, loop가 하위 파이프라인을 돌릴 때 쓴다
    run: Any = None  # 지금 Run의 로그·저장 손잡이
    vars: dict = field(default_factory=dict)  # Run의 공용 정보 (사용자 이름처럼 모든 노드가 보는 값)

    @property
    def has_answer(self) -> bool:
        return self.answer is not NO_ANSWER

    def emit(self, kind: str, message: str, **extra: Any) -> None:
        """사용자에게 보낼 메시지(알림·종료)를 Run에 남긴다. 보여 주는 방법은 부르는 쪽이 정한다."""
        if self.run is not None and getattr(self.run, "emit", None):
            self.run.emit({"type": kind, "node": self.path, "message": message, **extra})


class Node:
    """노드 공통 틀. 새 노드는 이것을 상속하고 @register("이름")을 붙인다."""

    type: ClassVar[str] = ""
    # 표시 이름과 설명은 언어별로: {"ko": "실행", "en": "Run"}. 글자 하나만 적으면 한국어로 본다.
    label: ClassVar[Any] = {}
    description: ClassVar[Any] = ""
    category: ClassVar[str] = "기타"
    inputs: ClassVar[dict] = {}
    outputs: ClassVar[dict] = {}
    exits: ClassVar[list] = []  # 분기 출구 이름 (if: true/false)
    config: ClassVar[dict] = {}  # 설정 기본값 (인스턴스에서는 합쳐진 실제 설정)
    config_help: ClassVar[dict] = {}  # 설정 항목 설명
    example: ClassVar[dict] = {}  # {"config": .., "inputs": .., "outputs": ..}
    ui: ClassVar[dict] = {}  # {"color": .., "icon": ..} 안 적으면 회색 + 상자 아이콘 (모양은 모두 같다)
    timeout: ClassVar[float | None] = 60.0
    retry: ClassVar[int] = 0
    secret_keys: ClassVar[tuple] = ()  # 비밀값 '이름'이 들어가는 설정 항목 (값은 secrets.json에)
    # 공통 노드 같은 서브플로우 안에서만 쓰는 부품이면 그 설명. 화면의 노드 탭에 보이지 않는다 (13-12)
    internal: ClassVar[str | None] = None

    def __init__(self, id: str, config: dict | None = None, env: "Env | None" = None):
        self.id = id
        self.env = env
        self.config = {**type(self).config, **(config or {})}

    # ---- 포트 (설정에 따라 달라지는 노드는 아래를 고쳐 쓴다) ----
    def input_ports(self) -> dict[str, Port]:
        return parse_ports(type(self).inputs)

    def output_ports(self) -> dict[str, Port]:
        return parse_ports(type(self).outputs)

    def exit_names(self) -> list[str]:
        return list(type(self).exits)

    def validate(self) -> list[str]:
        """설정 검사. 문제가 있으면 사람이 읽을 문장 목록을 돌려준다."""
        return []

    def warnings(self) -> list[str]:
        """저장·검사는 통과하지만 알려 줄 것 (예: 아직 내용이 없는 빈 서브플로우)."""
        return []

    def connections(self) -> list[dict]:
        """이 노드가 쓰는 연결 (15-5 연결 안 된 노드 표시). [{"kind": "mcp"|"llm"|"db", "name": ..,
        "role": "main"|"tools", "tools": [..]}]. main이 안 되면 실행을 막고, tools(에이전트의 도구 연결)는
        일부만 안 되면 경고만 한다."""
        return []

    def run(self, inputs: dict, ctx: Context) -> Result:  # 동기·비동기 둘 다 허용
        raise NotImplementedError

    @property
    def is_async(self) -> bool:
        return inspect.iscoroutinefunction(self.run)

    @classmethod
    def describe(cls) -> dict:
        ui = {"color": "#6b7280", "icon": "box"}
        ui.update(cls.ui or {})
        try:
            ins = {k: v.to_dict() for k, v in parse_ports(cls.inputs).items()}
            outs = {k: v.to_dict() for k, v in parse_ports(cls.outputs).items()}
        except ValueError:
            ins, outs = {}, {}
        return {
            "type": cls.type,
            "label": texts(cls.label),
            "descriptions": texts(cls.description),
            "description": pick_text(cls.description),
            "category": cls.category,
            "inputs": ins,
            "outputs": outs,
            "exits": list(cls.exits),
            "config": dict(cls.config),
            "config_help": dict(cls.config_help),
            "example": dict(cls.example),
            "ui": ui,
            "timeout": cls.timeout,
            "retry": cls.retry,
            "internal": cls.internal,
        }
