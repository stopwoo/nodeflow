"""AI에게 줄 "파이프라인 JSON 작성 안내" 한 장 (설계서 13-8).

등록된 노드 종류와 공통 노드를 읽어 만들기 때문에, 노드를 더하면 안내도 저절로 바뀐다.
`nodeflow guide -o docs/pipeline_json_guide.md` 또는 서버의 GET /api/guide.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from nodeflow.core import registry
from nodeflow.core.node import parse_ports, pick_text

if TYPE_CHECKING:
    from nodeflow.core.env import Env

_DYNAMIC = {  # 설정에 따라 포트가 바뀌는 노드: 표에 규칙을 적는다
    "db.read": ("SQL의 :이름 마다 하나", None),
    "db.write": ("SQL의 :이름 마다 하나", None),
    "http": ("URL의 {이름} 마다 하나 + body?, query?", None),
    "code": ("config.inputs 에 적은 것", "config.outputs 에 적은 것"),
    "ask": ("config.inputs 에 적은 것 + options(list?)", None),
    "notify": ("config.inputs 에 적은 것", None),
    "end": ("config.inputs 에 적은 것", None),
    "const": (None, "value (config.type)"),
    "context.get": (None, "value (config.type)"),
    "subflow": ("하위 파이프라인의 inputs", "하위 파이프라인의 outputs"),
    "loop": ("each: items(list) + 하위 inputs 중 item·index 뺀 것 / until: 하위 inputs 중 attempt·previous 뺀 것",
             "results(list), last, count"),
    "switch": (None, None),
}


def _ports(spec: dict) -> str:
    try:
        ports = parse_ports(spec)
    except ValueError:
        return "?"
    return ", ".join(f"{k}({p.type}{'' if p.required else '?'})" for k, p in ports.items()) or "없음"


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def build_guide(env: "Env") -> str:
    lines: list[str] = []
    w = lines.append
    w("# 파이프라인 JSON 작성 안내 (AI에게 주는 한 장)")
    w("")
    w("이 도구는 상자(노드)를 선(연결)으로 이은 JSON 파일 하나를 그대로 실행한다. "
      "요구사항을 받으면 코드 대신 **아래 형식의 파이프라인 JSON 하나**를 돌려준다. "
      "사람은 그 JSON을 도구에서 순서도 그림으로 열어 빠진 단계를 확인하고 그 자리에서 실행해 본다.")
    w("")
    w("## 1. 파일 모양")
    w("")
    w("```json")
    w(json.dumps({
        "name": "storage_stop_request",
        "version": "1.0",
        "label": {"ko": "저장 장치 사용 중지 신청", "en": "Storage stop request"},
        "description": {"ko": "한 줄 설명", "en": "One-line summary"},
        "inputs": {},
        "outputs": {"device_id": "string"},
        "params": {},
        "start": "who",
        "nodes": [
            {"id": "who", "type": "common.applicant", "label": {"ko": "본인·대리 신청"}, "config": {"version": "1.0"}},
            {"id": "list_devices", "type": "db.read", "label": {"ko": "장치 목록", "en": "List devices"},
             "config": {"connection": "demo",
                        "sql": "SELECT device_id, name FROM devices WHERE user_id = :user_id AND status = 'active'"}},
            {"id": "pick", "type": "ask", "label": {"ko": "장치 고르기", "en": "Pick device"},
             "config": {"question": "{data.name}님, 중지할 장치를 고르세요", "answer_type": "choice",
                        "inputs": {"data": "object"}, "value_key": "device_id", "label_key": "name"}},
        ],
        "edges": [
            {"from": "who.대상자", "to": "pick.data"},
            {"from": "who.대상자.id", "to": "list_devices.user_id"},
            {"from": "list_devices.rows", "to": "pick.options"},
            {"from": "pick.answer", "to": "$out.device_id"},
        ],
    }, ensure_ascii=False, indent=2))
    w("```")
    w("")
    w("## 2. 지킬 규칙")
    w("")
    rules = [
        "`id`(노드)와 `name`(파이프라인)은 **영문**·숫자·`_`·`-`로 짓고 바꾸지 않는다. 사람이 볼 이름은 `label`, 설명은 "
        "`description`에 `{\"ko\": ..., \"en\": ...}`로 적는다.",
        "포트 타입: `string` `number` `bool` `object` `list` `any`. 끝에 `?`를 붙이면 없어도 되는 입력이다.",
        "선: `{\"from\": \"노드.출력포트\", \"to\": \"노드.입력포트\"}`. 파이프라인 입력은 `$in.이름`, 출력은 `$out.이름`.",
        "값 안의 칸만 넘길 때: `\"from\": \"save.returned.request_no\"` (이 선의 타입은 any).",
        "값 없이 순서만 이을 때: `\"to\": \"노드id\"` (포트 없이). 갈림길 출구에서 다음 노드로 갈 때 쓴다.",
        "갈림길(if, switch)의 출구(true/false 등)는 출력 포트처럼 선을 잇는다. 고르지 않은 쪽 노드는 건너뛴다.",
        "한 입력에 선이 여러 개면 건너뛰지 않은 **첫 번째 선**의 값을 쓴다. 두 갈래가 다시 만날 때 쓴다.",
        "`start`에 첫 노드 id를 적는다. 들어오는 선이 없는 노드는 처음에 바로 돈다. 서로 상관없는 노드는 동시에 돈다.",
        "화살표로 되돌아가는 순환은 안 된다. 반복은 `loop` 노드(하위 파이프라인 + `max` 필수)로 감싼다.",
        "파이프라인 안의 파이프라인(subflow·공통 노드)은 10단계까지. 사람이 읽기 좋은 건 3~4단계. "
        "A 안에 B, B 안에 다시 A는 안 된다.",
        "사용자에게 물을 땐 `ask`(멈추고 기다림), 알리기만 할 땐 `notify`, 흐름을 끝낼 땐 `end`. 보여 주는 방법(팝업·채팅)은 "
        "부르는 쪽이 정하니 JSON에는 문구만 적는다.",
        "사용자 id·이름처럼 모든 노드가 볼 값은 입력으로 끌고 다니지 말고 `context.get` 노드로 Run의 공용 정보에서 꺼낸다. "
        "문구 안에서는 `{context.user_name}`.",
        "SQL에는 값을 끼워 넣지 않는다. `:이름` 바인딩만 쓴다. 비밀번호·키는 JSON에 적지 않는다(secrets.json의 이름만).",
        "갈림길이나 묻는 단계가 있는 덩어리는 서브플로우로, 한 번 부르고 끝나는 일은 `code` 노드(함수 하나)로 만든다. "
        "여러 화면이 같이 쓰는 덩어리는 공통 노드에서 고른다.",
    ]
    for r in rules:
        w(f"- {r}")
    w("")
    w("## 3. 노드 종류")
    w("")
    w("| type | 이름 | 하는 일 | 입력 | 출력 / 출구 | 주요 설정 |")
    w("|---|---|---|---|---|---|")
    for t, cls in registry.all_types().items():
        dyn_in, dyn_out = _DYNAMIC.get(t, (None, None))
        ins = dyn_in or _ports(cls.inputs)
        outs = dyn_out or _ports(cls.outputs)
        if cls.exits:
            outs += " / 출구: " + ", ".join(cls.exits)
        if t == "switch":
            ins, outs = "value(any)", "출구: cases 표의 출구 이름들 + default"
        cfg = "; ".join(f"`{k}` {v}" for k, v in (cls.config_help or {}).items())
        what = pick_text(cls.description)
        if cls.internal:
            what = f"**직접 쓰지 않는다** ({cls.internal}). " + what
        w(f"| `{t}` | {_cell(pick_text(cls.label))} | {_cell(what)} | {_cell(ins)} "
          f"| {_cell(outs)} | {_cell(cfg)} |")
    w("")
    commons = env.loader.common_list()
    if commons:
        w("## 4. 공통 노드 (여러 화면이 같이 쓰는 서브플로우)")
        w("")
        w("`\"type\": \"common.이름\"`으로 쓰고 `config.version`에 버전을 **꼭 고정**한다. "
          "안쪽 설정은 `config.params`로 바꾼다.")
        w("")
        w("| type | 이름 | 하는 일 | 버전 | 입력 | 출력 | params |")
        w("|---|---|---|---|---|---|---|")
        for c in commons:
            try:
                p = env.loader.load(env.loader.common_ref(c["name"]))
                ins, outs = _ports(p.inputs), _ports(p.outputs)
                params = ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in p.params.items()) or "없음"
            except Exception as e:  # 깨진 공통 노드도 안내에는 남긴다
                ins = outs = params = f"(읽기 오류: {e})"
            w(f"| `{c['type']}` | {_cell(pick_text(c.get('label')) or c['name'])} | {_cell(pick_text(c.get('description')))} "
              f"| {', '.join(c['versions'])} (최신 {c['latest']}) | {_cell(ins)} | {_cell(outs)} | {_cell(params)} |")
        w("")
    w("## 5. 돌려주기 전에 확인")
    w("")
    w("1. 요구사항의 단계가 모두 노드로 있는가 (빠진 선택·확인·결재 단계가 없는가)")
    w("2. 모든 필수 입력에 선이 들어오는가, `$out`의 출력마다 선이 있는가")
    w("3. 갈림길의 출구마다 갈 곳이 정해졌는가 (끝낼 길은 `end`로, 할 일이 없는 출구는 비워 둔다)")
    w("4. 사람이 읽을 `label`이 노드마다 있는가")
    w("")
    w("받은 사람은 `nodeflow validate 파일이름`으로 검사하고, 화면에서 그림으로 확인한 뒤 실행한다.")
    return "\n".join(lines) + "\n"
