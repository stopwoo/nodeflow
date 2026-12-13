"""llm: OpenAI 호환 API(딥시크·로컬 모델·클로드 호환 게이트웨이 등)를 부른다.

provider는 secrets.json의 llm 이름(LLM 연결 관리 화면에서 만든 것)이다. 연습용으로 provider="fake"를 쓰면
config.fake에 적은 파이썬 함수가 LLM 대신 답한다 (외부 호출 없음).

프롬프트 틀 (설계서 15-2): template을 고르면 시스템 프롬프트·프롬프트·출력 형식이 정해진다.
- judge    판정: {"result": "OK" | "LOOP", "reason"} → OK / LOOP 출구로 나뉜다
- classify 분류: {"label", "reason"} → labels에 적은 보기마다 출구
- extract  값 뽑아내기: fields에 적은 항목별 값 (JSON)
- summarize 요약: 텍스트
- custom   직접 쓰기 (예전 방식): prompt와 output_schema를 직접 쓴다
출력이 정해진 형식과 다르면 한 번 다시 요청하고, 그래도 다르면 fail.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
from typing import Any

from nodeflow.core.node import Context, Node, Port, Result
from nodeflow.core.registry import register
from nodeflow.core.schema import check
from nodeflow.core.template import render
from nodeflow.nodes.code import call_function, load_function


def parse_json_text(text: str) -> Any:
    """```json ... ``` 같은 껍데기를 벗기고 JSON으로 읽는다."""
    t = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        start, end = t.find("{"), t.rfind("}")
        if start >= 0 and end > start:
            return json.loads(t[start:end + 1])
        raise


JUDGE_EXITS = ["OK", "LOOP"]
RESERVED = ("text", "json")  # 출력 포트 이름이라 분류 보기(출구 이름)로 쓸 수 없다

# 틀마다: 화면 이름, 시스템 프롬프트, 사용자 프롬프트. {condition} {labels} {fields} {max_sentences}는 설정값으로 채운다
TEMPLATES: dict[str, dict] = {
    "judge": {
        "label": {"ko": "판정 (OK/LOOP)", "en": "Judge (OK/LOOP)"},
        "system": "너는 업무 진행을 돕는 판정기다. 사용자 답이 지금 단계의 조건을 채웠는지 판단한다.\n"
                  "반드시 JSON 하나로만 답한다: {\"result\": \"OK\" 또는 \"LOOP\", \"reason\": \"이유\"}\n"
                  "LOOP이면 reason에 사용자에게 다시 물을 때 보여 줄 말을 쓴다.",
        "prompt": "조건: {condition}\n\n사용자 답: {text}",
    },
    "classify": {
        "label": {"ko": "분류", "en": "Classify"},
        "system": "너는 분류기다. 글을 읽고 미리 정한 보기 중 정확히 하나를 고른다.\n"
                  "반드시 JSON 하나로만 답한다: {\"label\": \"보기 중 하나 (글자 그대로)\", \"reason\": \"이유\"}",
        "prompt": "보기: {labels}\n\n글: {text}",
    },
    "extract": {
        "label": {"ko": "값 뽑아내기", "en": "Extract values"},
        "system": "너는 정보 추출기다. 글에서 정해진 항목의 값을 뽑는다. 글에 없는 항목은 null로 둔다.\n"
                  "반드시 JSON 객체 하나로만 답하고, 키는 항목 이름 그대로 쓴다.",
        "prompt": "항목:\n{fields}\n\n글: {text}",
    },
    "summarize": {
        "label": {"ko": "요약", "en": "Summarize"},
        "system": "너는 요약기다. 긴 글을 핵심만 남겨 짧게 줄인다. 요약 글만 답한다.",
        "prompt": "다음 글을 {max_sentences}문장 이내로 요약해 줘.\n\n{text}",
    },
    "custom": {"label": {"ko": "직접 쓰기", "en": "Custom"}, "system": "", "prompt": "{text}"},
}


@register("llm")
class LlmNode(Node):
    label = {"ko": "LLM 묻기", "en": "Ask LLM"}
    description = {
        "ko": "LLM에 묻는다. 틀(판정·분류·값 뽑아내기·요약)을 고르면 프롬프트와 출력 형식이 채워지고, "
              "판정·분류는 답에 따라 출구가 나뉜다. 형식이 틀리면 한 번 다시 묻고 그래도 틀리면 실패.",
        "en": "Asks an LLM. Pick a template (judge, classify, extract, summarize) to fill the prompt and output format; "
              "judge and classify split into exits by the answer. A wrong format is asked again once, then fails.",
    }
    category = "AI"
    inputs = {"text": "string", "context": "any?"}
    outputs = {"text": "string", "json": "any"}
    config = {
        "template": "custom",
        "provider": "fake",
        "model": "",
        "system": "",
        "prompt": "{text}",
        "output_schema": None,
        "condition": "",
        "labels": [],
        "fields": {},
        "max_sentences": 3,
        "temperature": 0,
        "prompt_version": "v1",
        "fake": "",
    }
    config_help = {
        "template": "프롬프트 틀: judge(판정 OK/LOOP) / classify(분류) / extract(값 뽑아내기) / summarize(요약) / custom(직접 쓰기)",
        "provider": "LLM 연결 이름 (LLM 연결 관리 화면). 연습용은 fake",
        "model": "모델 이름 (비우면 연결 설정의 model)",
        "system": "시스템 프롬프트. 틀을 고르면 채워지고, 고쳐 써도 된다",
        "prompt": "사용자 프롬프트 틀. {text}, {context.칸}, 틀의 {condition} {labels} {fields} {max_sentences}를 쓸 수 있다",
        "output_schema": "custom 틀에서 JSON 출력을 검사할 스키마 (type/properties/required/enum)",
        "condition": "judge: 지금 단계에서 사용자 답이 채워야 할 조건",
        "labels": "classify: 고를 보기 목록. 보기마다 출구가 생긴다. 예: [\"장비 교체\", \"분실\", \"기타\"]",
        "fields": "extract: 뽑을 항목 {이름: 설명}. 예: {\"device_id\": \"장치 번호\", \"date\": \"날짜\"}",
        "max_sentences": "summarize: 요약 문장 수 상한",
        "prompt_version": "로그에 남길 프롬프트 버전",
        "fake": "provider=fake일 때 답할 함수 '모듈:함수' (인자: text, context, messages, config)",
    }
    example = {
        "config": {"template": "judge", "condition": "장치를 더 쓰지 않는 이유가 10자 이상 구체적으로 적혀 있다",
                   "provider": "fake", "fake": "functions.fake_llm:judge"},
        "inputs": {"text": "노후 장비 교체로 더 이상 쓰지 않습니다"},
        "outputs": {"json": {"result": "OK", "reason": "사유가 구체적입니다"}},
        "route": "OK",
    }
    ui = {"color": "#a855f7", "icon": "sparkle"}
    timeout = 30
    retry = 1

    @classmethod
    def describe(cls) -> dict:
        d = super().describe()
        # 화면이 틀을 고를 때 시스템 프롬프트·프롬프트를 채워 넣는다 (고른 뒤 고쳐 써도 된다)
        d["templates"] = {k: {"label": v["label"], "system": v["system"], "prompt": v["prompt"]} for k, v in TEMPLATES.items()}
        return d

    # ---- 틀
    def _template(self) -> str:
        t = str(self.config.get("template") or "custom")
        return t if t in TEMPLATES else "custom"

    def _labels(self) -> list[str]:
        labels = self.config.get("labels") or []
        return [str(x) for x in labels] if isinstance(labels, list) else []

    def _schema(self) -> dict | None:
        t = self._template()
        if t == "judge":
            return {"type": "object", "required": ["result", "reason"],
                    "properties": {"result": {"enum": JUDGE_EXITS}, "reason": {"type": "string"}}}
        if t == "classify":
            return {"type": "object", "required": ["label"],
                    "properties": {"label": {"enum": self._labels()}, "reason": {"type": "string"}}}
        if t == "extract":
            fields = self.config.get("fields") or {}
            return {"type": "object", "required": list(fields)}
        if t == "summarize":
            return None
        return self.config.get("output_schema") or None

    def _prompts(self, inputs: dict) -> tuple[str, str]:
        t = TEMPLATES[self._template()]
        fields = self.config.get("fields") or {}
        data = {
            "condition": self.config.get("condition") or "",
            "labels": ", ".join(self._labels()),
            "fields": "\n".join(f"- {k}: {v}" for k, v in fields.items()) if isinstance(fields, dict) else "",
            "max_sentences": self.config.get("max_sentences") or 3,
            **inputs,
        }
        system = str(self.config.get("system") or t["system"])
        prompt = str(self.config.get("prompt") or "")
        if self._template() != "custom" and prompt in ("", "{text}"):  # 손으로 쓴 파이프라인: 틀의 프롬프트
            prompt = t["prompt"]
        return render(system, data), render(prompt or "{text}", data)

    def exit_names(self) -> list[str]:
        t = self._template()
        if t == "judge":
            return list(JUDGE_EXITS)
        if t == "classify":
            return self._labels()
        return []

    def connections(self) -> list[dict]:  # 연결 안 된 노드 표시 (15-5). 연습용 fake는 연결이 없다
        provider = str(self.config.get("provider") or "")
        return [] if provider in ("", "fake") else [{"kind": "llm", "name": provider}]

    def validate(self) -> list[str]:
        errs = []
        if self.config.get("template", "custom") not in TEMPLATES:
            errs.append(f"template은 {' / '.join(TEMPLATES)} 중 하나")
        provider = self.config.get("provider") or ""
        if provider == "fake":
            try:
                load_function(str(self.config.get("fake") or ""))
            except Exception as e:
                errs.append(f"fake: {e}")
        else:
            try:
                self.env.secrets.llm(provider)
            except Exception as e:
                errs.append(str(e))
        t = self._template()
        if t == "judge" and not str(self.config.get("condition") or "").strip():
            errs.append("condition(판정 조건)을 적어야 합니다")
        if t == "classify":
            labels = self.config.get("labels")
            if not isinstance(labels, list) or not labels:
                errs.append("labels(분류 보기)를 목록으로 적어야 합니다. 예: [\"장비 교체\", \"분실\"]")
            else:
                names = self._labels()
                if len(set(names)) != len(names):
                    errs.append("labels에 같은 보기가 두 번 있습니다")
                bad = [n for n in names if n in RESERVED or not n.strip()]
                if bad:
                    errs.append(f"labels에 쓸 수 없는 이름: {bad} (출력 포트 이름 text, json과 빈 이름은 안 됨)")
        if t == "extract":
            fields = self.config.get("fields")
            if not isinstance(fields, dict) or not fields:
                errs.append("fields(뽑을 항목)를 {이름: 설명}으로 적어야 합니다")
        schema = self.config.get("output_schema")
        if schema is not None and not isinstance(schema, dict):
            errs.append("output_schema는 JSON 객체여야 합니다")
        return errs

    def output_ports(self) -> dict[str, Port]:
        return {"text": Port("string"), "json": Port("object" if self._schema() else "any")}

    # ---- 실행
    async def run(self, inputs: dict, ctx: Context) -> Result:
        system, prompt = self._prompts(inputs)
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        provider = self.config.get("provider") or "fake"
        if provider == "fake":
            model = "fake:" + str(self.config.get("fake"))
            cfg: dict = {}
        else:
            cfg = ctx.env.secrets.llm(provider)
            model = self.config.get("model") or cfg.get("model") or ""
        meta: dict[str, Any] = {"llm_model": model, "prompt_version": self.config.get("prompt_version"),
                                "template": self._template()}
        schema = self._schema()
        problems: list[str] = []
        text = ""
        for attempt in range(2):  # 형식이 틀리면 한 번 다시 묻는다 (15-2)
            raw = await (self._fake(inputs, messages) if provider == "fake" else self._call(cfg, model, messages))
            text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
            data, problems = self._check(raw, text, schema)
            if not problems:
                if attempt:
                    meta["format_retry"] = True
                return self._done(text, data, meta, inputs.get("text"))
            messages = messages + [
                {"role": "assistant", "content": text},
                {"role": "user", "content": "답의 형식이 정해진 것과 다릅니다: " + "; ".join(problems[:5])
                                            + ". 정해진 형식으로만 다시 답해 주세요."},
            ]
        # 형식 문제는 다시 물어도 같은 결과일 가능성이 커서, 노드 재시도(retry)는 하지 않는다
        return Result.fail("LLM 답이 정해진 형식과 다릅니다 (한 번 다시 물었음): " + "; ".join(problems[:5])
                           + f" · 답: {text[:200]}", no_retry=True, **meta)

    def _check(self, raw: Any, text: str, schema: dict | None) -> tuple[Any, list[str]]:
        if not schema:
            return (raw if not isinstance(raw, str) else None), []
        data = raw if not isinstance(raw, str) else None
        if data is None:
            try:
                data = parse_json_text(text)
            except (json.JSONDecodeError, ValueError):
                return None, ["JSON이 아닙니다"]
        return data, check(data, schema)

    def _done(self, text: str, data: Any, meta: dict, given: Any = None) -> Result:
        out = {"text": text, "json": data}
        t = self._template()
        if t == "judge":
            route = data["result"]
        elif t == "classify":
            route = str(data["label"])
        else:
            return Result.ok(out, **meta)
        # 출구로는 판정 결과(JSON)에 받은 글(text)을 더해 내보낸다. 예: OK 출구 → 저장 노드의 reason에 'j.OK.text',
        # LOOP 출구 → 안내 노드에 'j.LOOP' ({data.reason}). 출구 선만 이으면 그 길이 아닐 때 뒤 노드가 건너뛰어진다
        out[route] = {**data, "text": given} if isinstance(data, dict) else data
        return Result.ok(out, route=route, **meta)

    async def _fake(self, inputs: dict, messages: list) -> Any:
        fn = load_function(self.config["fake"])
        kwargs = {"text": inputs.get("text"), "context": inputs.get("context"), "messages": messages}
        if inspect.iscoroutinefunction(fn):
            return await call_function(fn, kwargs, config=self.config)
        return await asyncio.to_thread(call_function, fn, kwargs, None, self.config)

    async def _call(self, cfg: dict, model: str, messages: list) -> str:
        import httpx

        base = str(cfg.get("base_url") or "").rstrip("/")
        body: dict = {"model": model, "messages": messages, "temperature": self.config.get("temperature", 0)}
        if self._schema():
            body["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        if cfg.get("api_key_value"):
            headers["Authorization"] = f"Bearer {cfg['api_key_value']}"
        async with httpx.AsyncClient(timeout=None) as client:
            resp = await client.post(f"{base}/chat/completions", json=body, headers=headers)
        if resp.status_code >= 400:
            raise RuntimeError(f"LLM HTTP {resp.status_code}: {resp.text[:200]}")
        return resp.json()["choices"][0]["message"]["content"] or ""
