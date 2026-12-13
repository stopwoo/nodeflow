# 파이프라인 JSON 작성 안내 (AI에게 주는 한 장)

이 도구는 상자(노드)를 선(연결)으로 이은 JSON 파일 하나를 그대로 실행한다. 요구사항을 받으면 코드 대신 **아래 형식의 파이프라인 JSON 하나**를 돌려준다. 사람은 그 JSON을 도구에서 순서도 그림으로 열어 빠진 단계를 확인하고 그 자리에서 실행해 본다.

## 1. 파일 모양

```json
{
  "name": "storage_stop_request",
  "version": "1.0",
  "label": {
    "ko": "저장 장치 사용 중지 신청",
    "en": "Storage stop request"
  },
  "description": {
    "ko": "한 줄 설명",
    "en": "One-line summary"
  },
  "inputs": {},
  "outputs": {
    "device_id": "string"
  },
  "params": {},
  "start": "who",
  "nodes": [
    {
      "id": "who",
      "type": "common.applicant",
      "label": {
        "ko": "본인·대리 신청"
      },
      "config": {
        "version": "1.0"
      }
    },
    {
      "id": "list_devices",
      "type": "db.read",
      "label": {
        "ko": "장치 목록",
        "en": "List devices"
      },
      "config": {
        "connection": "demo",
        "sql": "SELECT device_id, name FROM devices WHERE user_id = :user_id AND status = 'active'"
      }
    },
    {
      "id": "pick",
      "type": "ask",
      "label": {
        "ko": "장치 고르기",
        "en": "Pick device"
      },
      "config": {
        "question": "{data.name}님, 중지할 장치를 고르세요",
        "answer_type": "choice",
        "inputs": {
          "data": "object"
        },
        "value_key": "device_id",
        "label_key": "name"
      }
    }
  ],
  "edges": [
    {
      "from": "who.대상자",
      "to": "pick.data"
    },
    {
      "from": "who.대상자.id",
      "to": "list_devices.user_id"
    },
    {
      "from": "list_devices.rows",
      "to": "pick.options"
    },
    {
      "from": "pick.answer",
      "to": "$out.device_id"
    }
  ]
}
```

## 2. 지킬 규칙

- `id`(노드)와 `name`(파이프라인)은 **영문**·숫자·`_`·`-`로 짓고 바꾸지 않는다. 사람이 볼 이름은 `label`, 설명은 `description`에 `{"ko": ..., "en": ...}`로 적는다.
- 포트 타입: `string` `number` `bool` `object` `list` `any`. 끝에 `?`를 붙이면 없어도 되는 입력이다.
- 선: `{"from": "노드.출력포트", "to": "노드.입력포트"}`. 파이프라인 입력은 `$in.이름`, 출력은 `$out.이름`.
- 값 안의 칸만 넘길 때: `"from": "save.returned.request_no"` (이 선의 타입은 any).
- 값 없이 순서만 이을 때: `"to": "노드id"` (포트 없이). 갈림길 출구에서 다음 노드로 갈 때 쓴다.
- 갈림길(if, switch)의 출구(true/false 등)는 출력 포트처럼 선을 잇는다. 고르지 않은 쪽 노드는 건너뛴다.
- 한 입력에 선이 여러 개면 건너뛰지 않은 **첫 번째 선**의 값을 쓴다. 두 갈래가 다시 만날 때 쓴다.
- `start`에 첫 노드 id를 적는다. 들어오는 선이 없는 노드는 처음에 바로 돈다. 서로 상관없는 노드는 동시에 돈다.
- 화살표로 되돌아가는 순환은 안 된다. 반복은 `loop` 노드(하위 파이프라인 + `max` 필수)로 감싼다.
- 파이프라인 안의 파이프라인(subflow·공통 노드)은 10단계까지. 사람이 읽기 좋은 건 3~4단계. A 안에 B, B 안에 다시 A는 안 된다.
- 사용자에게 물을 땐 `ask`(멈추고 기다림), 알리기만 할 땐 `notify`, 흐름을 끝낼 땐 `end`. 보여 주는 방법(팝업·채팅)은 부르는 쪽이 정하니 JSON에는 문구만 적는다.
- 사용자 id·이름처럼 모든 노드가 볼 값은 입력으로 끌고 다니지 말고 `context.get` 노드로 Run의 공용 정보에서 꺼낸다. 문구 안에서는 `{context.user_name}`.
- SQL에는 값을 끼워 넣지 않는다. `:이름` 바인딩만 쓴다. 비밀번호·키는 JSON에 적지 않는다(secrets.json의 이름만).
- 갈림길이나 묻는 단계가 있는 덩어리는 서브플로우로, 한 번 부르고 끝나는 일은 `code` 노드(함수 하나)로 만든다. 여러 화면이 같이 쓰는 덩어리는 공통 노드에서 고른다.

## 3. 노드 종류

| type | 이름 | 하는 일 | 입력 | 출력 / 출구 | 주요 설정 |
|---|---|---|---|---|---|
| `ai.agent` | 에이전트 | LLM이 고른 MCP 도구들 중에서 스스로 골라 여러 번 부르며 목표를 이룬다. 그림에 과정이 보이지 않으니 흐름을 미리 정할 수 없을 때만 쓴다. 고른 도구만 부를 수 있고, 반복 횟수·시간 상한에서 멈춘다. | text(string), context(any?) | text(string), json(any), steps(list) | `provider` LLM 연결 이름 (LLM 연결 관리 화면). 연습용은 fake; `model` 모델 이름 (비우면 연결 설정의 model); `goal` 목표 (시스템 프롬프트). 무엇을 이루면 끝인지 적는다; `connection` 기본 MCP 연결 이름. tools에 연결 이름 없이 적은 도구는 이 연결에서 찾는다; `tools` LLM이 부를 수 있는 도구 목록 (직접 고른다). 이 밖의 도구는 부를 수 없다. 다른 MCP 연결의 도구는 '연결/도구' 로 적는다 (예: crm/get_user); `confirm_tools` 부르기 전에 사용자 확인을 받을 도구 (저장·삭제처럼 되돌릴 수 없는 것); `max_steps` LLM을 부르는 최대 횟수 (기본 5, 최대 20); `time_limit` 전체 시간 제한 초 (기본 120). 사용자 확인을 기다리는 시간은 세지 않는다; `fake` provider=fake일 때 답할 함수 '모듈:함수' (인자: messages, tools, text, config) |
| `approval.line` | 결재선 만들기 | **직접 쓰지 않는다** (공통 결재선(common.approval_line) 안에서 쓰는 부품. 결재선이 필요하면 공통 결재선을 쓴다). 신청자 정보로 결재선(결재자 목록)을 만든다. 허가부서_필수면 허가 부서를 끝에 붙인다. (가짜 데이터) | requester(object), 허가부서(string?) | approvers(list) | `허가부서_필수` true면 허가 부서 결재를 추가. 허가부서 입력이 비면 정보보호팀 |
| `ask` | 질문 | 질문을 보내고 답이 올 때까지 멈춘다. 답이 오면 그 자리부터 이어 간다. 답 형식: 글로 쓰기 / 목록에서 고르기 / 예·아니오. | config.inputs 에 적은 것 + options(list?) | answer(any), selected(any) | `question` 질문 문구. {data.name}처럼 입력 값을, {context.user_name}처럼 공용 정보를 끼워 넣을 수 있다; `answer_type` 답 형식: text(글로 쓰기) / choice(목록에서 고르기) / yesno(예·아니오) / auto(목록이 오면 choice); `choices` choice일 때 고정 보기. 예: ["본인", "대리"] 또는 [{"value": "A", "label": "에이"}]. options 입력이 오면 그쪽을 쓴다; `required` 빈 답을 막을지; `inputs` 질문에 쓸 입력 포트 (이름 -> 타입). options(list)는 항상 있음; `value_key` options가 객체 목록일 때 답으로 쓸 칸 (예: device_id); `label_key` options가 객체 목록일 때 화면에 보일 칸 (예: name); `min_length` 글 답의 최소 글자 수 |
| `code` | 함수 실행 | 파이썬 함수를 불러 실행한다. 입력 포트 값이 같은 이름의 인자로 들어가고, 함수가 돌려준 dict가 출력 포트가 된다 (Result를 돌려줘도 된다). | config.inputs 에 적은 것 | config.outputs 에 적은 것 | `function` '모듈:함수' 형식. 예: functions.demo:make_request_no; `inputs` 입력 포트 (이름 -> 타입); `outputs` 출력 포트 (이름 -> 타입). 함수가 dict가 아닌 값을 돌려주면 첫 출력 포트에 넣는다; `args` 함수의 config 인자로 넘길 고정값 |
| `const` | 고정값 | 설정에 적은 값을 그대로 내보낸다. | 없음 | value (config.type) | `value` 내보낼 값; `type` 값의 타입 (string, number, bool, object, list, any) |
| `context.get` | 공용 정보 읽기 | Run의 공용 정보(Context)에서 값 하나를 꺼낸다. 사용자 이름처럼 모든 노드가 봐야 하는 값은 입력으로 넘기지 않고 Context에 둔다. | 없음 | value (config.type) | `key` 꺼낼 이름. 점으로 안쪽 칸도 된다 (예: user_id, user.dept); `type` 값의 타입 (string, number, bool, object, list, any); `required` 값이 없으면 실패로 볼지; `default` 값이 없을 때 쓸 값 |
| `db.read` | DB 읽기 | SELECT를 실행해 행 목록을 돌려준다. SQL의 :이름 이 입력 포트가 된다. | SQL의 :이름 마다 하나 | ? | `connection` 연결 이름. 연결 관리 화면에서 만든 것 중에 고른다 (DB 주소·계정·비밀번호는 노드에 적지 않는다); `sql` SELECT 문. 값은 :이름 으로. DB마다 다른 문법(페이징 등)은 바꿔 주지 않고 그대로 실행한다; `required` 결과가 없으면 실패로 볼지; `max_rows` 가져올 최대 건수 (기본 1,000). 넘으면 잘라 내고 truncated가 true |
| `db.write` | DB 쓰기 | INSERT/UPDATE/DELETE를 노드 하나 = 트랜잭션 하나로 실행한다. RETURNING 결과는 returned로 나간다. 중복 저장 위험이 있어 재시도하지 않는다. | SQL의 :이름 마다 하나 | affected(number), returned(object?), last_id(any) | `connection` 연결 이름. 연결 관리 화면에서 만든 것 중에 고른다 (DB 주소·계정·비밀번호는 노드에 적지 않는다); `sql` 실행할 SQL. 값은 :이름 으로 |
| `end` | 종료 | 흐름을 여기서 끝내고 마지막 메시지를 보낸다. 다른 길에서 돌던 노드도 멈춘다. 예: "대상 장치가 없어 신청을 마칩니다" | config.inputs 에 적은 것 | 없음 | `message` 보낼 문구. {data.name}처럼 입력 값을, {context.user_name}처럼 공용 정보를 끼워 넣을 수 있다; `inputs` 문구에 쓸 입력 포트 (이름 -> 타입) |
| `http` | HTTP 요청 | HTTP 요청을 보내고 응답 본문과 상태 코드를 돌려준다. URL의 {이름}이 입력 포트가 된다. | URL의 {이름} 마다 하나 + body?, query? | body(any), status(number), headers(object) | `url` 요청 주소. {이름} 자리는 같은 이름의 입력 값으로 채워진다; `method` GET, POST, PUT, PATCH, DELETE; `headers` 추가 헤더; `auth_key` secrets.json의 keys 이름 (값이 아니라 이름을 적는다); `auth_header` 키를 넣을 헤더 이름; `auth_scheme` 키 앞에 붙일 말 (Bearer 등, 비우면 키만); `fail_on_status` 400 이상 응답을 실패로 볼지 |
| `if` | 조건 갈림길 | 조건식이 참이면 true 출구, 아니면 false 출구로 보낸다. 출구로는 받은 값이 그대로 나간다. | value(any) | 없음 / 출구: true, false | `condition` 조건식. value로 받은 값을 쓴다. 예: value.verdict == "OK" |
| `llm` | LLM 묻기 | LLM에 묻는다. 틀(판정·분류·값 뽑아내기·요약)을 고르면 프롬프트와 출력 형식이 채워지고, 판정·분류는 답에 따라 출구가 나뉜다. 형식이 틀리면 한 번 다시 묻고 그래도 틀리면 실패. | text(string), context(any?) | text(string), json(any) | `template` 프롬프트 틀: judge(판정 OK/LOOP) / classify(분류) / extract(값 뽑아내기) / summarize(요약) / custom(직접 쓰기); `provider` LLM 연결 이름 (LLM 연결 관리 화면). 연습용은 fake; `model` 모델 이름 (비우면 연결 설정의 model); `system` 시스템 프롬프트. 틀을 고르면 채워지고, 고쳐 써도 된다; `prompt` 사용자 프롬프트 틀. {text}, {context.칸}, 틀의 {condition} {labels} {fields} {max_sentences}를 쓸 수 있다; `output_schema` custom 틀에서 JSON 출력을 검사할 스키마 (type/properties/required/enum); `condition` judge: 지금 단계에서 사용자 답이 채워야 할 조건; `labels` classify: 고를 보기 목록. 보기마다 출구가 생긴다. 예: ["장비 교체", "분실", "기타"]; `fields` extract: 뽑을 항목 {이름: 설명}. 예: {"device_id": "장치 번호", "date": "날짜"}; `max_sentences` summarize: 요약 문장 수 상한; `prompt_version` 로그에 남길 프롬프트 버전; `fake` provider=fake일 때 답할 함수 '모듈:함수' (인자: text, context, messages, config) |
| `loop` | 반복 | 하위 파이프라인을 반복한다. mode=each: 목록 항목마다 한 번씩 (항목은 item, 순번은 index로 들어감). mode=until: 조건식이 참이 될 때까지 (attempt=몇 번째, previous=지난번 출력). 상한(max)은 꼭 적어야 하며, 넘으면 limit 출구로 간다. limit 출구에 선이 없으면 안내 후 멈춘다. | each: items(list) + 하위 inputs 중 item·index 뺀 것 / until: 하위 inputs 중 attempt·previous 뺀 것 | results(list), last, count / 출구: done, limit | `pipeline` 반복할 하위 파이프라인 파일 이름; `mode` each (목록 돌기) 또는 until (조건 맞을 때까지); `max` 최대 반복 횟수 (1~100, 필수); `until` mode=until일 때 끝낼 조건. 하위 파이프라인 출력 이름을 쓴다. 예: verdict == "OK"; `params` 하위 파이프라인 params 덮어쓰기; `limit_message` 상한을 넘었는데 limit 출구가 비었을 때 보여 줄 안내 |
| `math.add` | 더하기 | 두 수를 더한다. | a(number), b(number?) | sum(number) |  |
| `mcp.call` | MCP 도구 | MCP 서버의 도구 하나를 부른다. 연결과 도구를 고르면 도구의 입력값이 입력 포트가 된다. | 없음 | result(any), text(string), is_error(bool) | `connection` MCP 연결 이름. MCP 연결 관리 화면에서 만든 것 중에 고른다 (주소·인증 값은 노드에 적지 않는다); `tool` 부를 도구 이름. 설정 창의 도구 목록에서 고른다; `tool_schema` 도구를 고를 때 화면이 적어 두는 inputSchema. 직접 고치지 않는다; `arguments` 선 대신 고정으로 넣을 값. 예: {"kind": "usb"}. 같은 이름의 선이 오면 선 값이 앞선다; `fail_on_error` 도구가 오류를 돌려주면 실패로 볼지 (끄면 is_error=true로 다음 노드에 넘긴다) |
| `notify` | 알림 | 메시지만 보내고 기다리지 않고 바로 다음 노드로 간다. 예: "신청이 접수되었습니다" | config.inputs 에 적은 것 | message(string) | `message` 보낼 문구. {data.name}처럼 입력 값을, {context.user_name}처럼 공용 정보를 끼워 넣을 수 있다; `inputs` 문구에 쓸 입력 포트 (이름 -> 타입) |
| `subflow` | 서브플로우 | 저장한 다른 파이프라인을 노드 하나로 끼워 넣는다. 입출력은 하위 파이프라인의 inputs/outputs를 따른다. 두 번 누르면 안쪽이 열린다. | 하위 파이프라인의 inputs | 하위 파이프라인의 outputs | `pipeline` 하위 파이프라인 파일 이름 (pipelines/ 폴더 기준, 위쪽 콤보와 같은 목록); `params` 하위 파이프라인 params 덮어쓰기. 예: {"허가부서_필수": true}; `version` 공통 노드일 때 쓸 버전 (예: 1.0). 고정해 두면 공통 노드가 새 버전을 내도 이 화면은 바뀌지 않는다; `inputs` 빈 서브플로우(pipeline 비어 있음)일 때만: 미리 정해 둘 입력 포트. 예: {"user_id": "string"}; `outputs` 빈 서브플로우일 때만: 미리 정해 둘 출력 포트. 저장하면 이 포트로 빈 서브플로우 파일이 만들어진다 |
| `switch` | 여러 갈래 | 값에 따라 여러 출구 중 하나로 보낸다. 표에 없는 값은 default 출구. else-if 사슬 대신 쓴다. | value(any) | 출구: cases 표의 출구 이름들 + default | `expr` 출구를 고를 값을 만드는 식 (기본: 받은 값 그대로); `cases` 값 -> 출구 이름 표. 예: {"A": "high", "B": "high", "C": "low"} |

## 4. 공통 노드 (여러 화면이 같이 쓰는 서브플로우)

`"type": "common.이름"`으로 쓰고 `config.version`에 버전을 **꼭 고정**한다. 안쪽 설정은 `config.params`로 바꾼다.

| type | 이름 | 하는 일 | 버전 | 입력 | 출력 | params |
|---|---|---|---|---|---|---|
| `common.applicant` | 본인·대리 신청 | 본인 신청인지 대리 신청인지 묻고, 대리면 실제 대상자를 찾는다. 신청 화면 맨 앞에 둔다. 로그인한 사용자 id는 공용 정보(context)의 user_id에서 읽는다. | 1.0 (최신 1.0) | 없음 | 신청자(object), 대상자(object) | 없음 |
| `common.approval_line` | 결재선 | 결재선을 세운다. 허가부서_필수가 true인데 허가 부서가 비어 있으면 목록에서 고르게 묻는다. 신청 화면 맨 뒤에 둔다. | 1.0 (최신 1.0) | requester(object), 허가부서(string?) | approvers(list) | 허가부서_필수=false |

## 5. 돌려주기 전에 확인

1. 요구사항의 단계가 모두 노드로 있는가 (빠진 선택·확인·결재 단계가 없는가)
2. 모든 필수 입력에 선이 들어오는가, `$out`의 출력마다 선이 있는가
3. 갈림길의 출구마다 갈 곳이 정해졌는가 (끝낼 길은 `end`로, 할 일이 없는 출구는 비워 둔다)
4. 사람이 읽을 `label`이 노드마다 있는가

받은 사람은 `nodeflow validate 파일이름`으로 검사하고, 화면에서 그림으로 확인한 뒤 실행한다.
