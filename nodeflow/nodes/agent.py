"""ai.agent: LLM이 고른 MCP 도구들 중에서 스스로 골라 여러 번 부르며 목표를 이루는 노드 (설계서 15-3, 고급).

안에서 무슨 일이 일어날지 그림에 보이지 않으므로, 흐름을 미리 정할 수 없을 때만 쓴다.
같은 일을 노드를 이어 그릴 수 있으면 그렇게 한다.

안전장치
- 설정 tools에 고른 도구 밖의 도구는 부를 수 없다 (LLM이 불러도 거절하고 그 사실을 LLM에 알린다)
- confirm_tools에 적은 도구(저장·삭제처럼 되돌릴 수 없는 것)는 부르기 전에 ask처럼 멈추고 사용자 확인을 받는다
- max_steps(기본 5회)나 time_limit(초)을 넘기면 멈추고, 지금까지 부른 도구 기록과 함께 fail
기록: 부른 도구, 넣은 값, 받은 결과를 순서대로 agent_steps로 로그에 남긴다.

LLM은 OpenAI 호환 tools(function calling) 형식으로 부른다. provider=fake면 config.fake 함수가 대신 답한다:
  fake(messages, tools, text, config) -> {"content": "최종 답"} 또는 {"tool_calls": [{"name": .., "arguments": {..}}]}
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from typing import Any

from nodeflow.core import mcpconn
from nodeflow.core.mcpconn import McpError
from nodeflow.core.node import Context, Node, Port, Result
from nodeflow.core.registry import register
from nodeflow.nodes.ask import AskNode
from nodeflow.nodes.code import call_function, load_function

MAX_STEPS = 5
TIME_LIMIT = 120
MAX_STEPS_CAP = 20
SHORT = 500  # 로그에 남길 도구 결과 글자 수


def _short(v: Any) -> Any:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return v if len(s) <= SHORT else s[:SHORT] + "…"


@register("ai.agent")
class AgentNode(Node):
    label = {"ko": "에이전트", "en": "Agent"}  # 노드 목록에는 '고급' 표시가 붙는다 (advanced)
    description = {
        "ko": "LLM이 고른 MCP 도구들 중에서 스스로 골라 여러 번 부르며 목표를 이룬다. 그림에 과정이 보이지 않으니 "
              "흐름을 미리 정할 수 없을 때만 쓴다. 고른 도구만 부를 수 있고, 반복 횟수·시간 상한에서 멈춘다.",
        "en": "The LLM picks among the chosen MCP tools and calls them repeatedly to reach a goal. The steps are not "
              "visible in the drawing, so use it only when the flow cannot be drawn. Only chosen tools; stops at limits.",
    }
    category = "AI"
    advanced = True
    inputs = {"text": "string", "context": "any?"}
    outputs = {"text": "string", "json": "any", "steps": "list"}
    config = {
        "provider": "fake",
        "model": "",
        "goal": "",
        "connection": "demo",
        "tools": [],
        "confirm_tools": [],
        "max_steps": MAX_STEPS,
        "time_limit": TIME_LIMIT,
        "prompt_version": "v1",
        "fake": "",
    }
    config_help = {
        "provider": "LLM 연결 이름 (LLM 연결 관리 화면). 연습용은 fake",
        "model": "모델 이름 (비우면 연결 설정의 model)",
        "goal": "목표 (시스템 프롬프트). 무엇을 이루면 끝인지 적는다",
        "connection": "기본 MCP 연결 이름. tools에 연결 이름 없이 적은 도구는 이 연결에서 찾는다",
        "tools": "LLM이 부를 수 있는 도구 목록 (직접 고른다). 이 밖의 도구는 부를 수 없다. 다른 MCP 연결의 도구는 "
                 "'연결/도구' 로 적는다 (예: crm/get_user)",
        "confirm_tools": "부르기 전에 사용자 확인을 받을 도구 (저장·삭제처럼 되돌릴 수 없는 것)",
        "max_steps": f"LLM을 부르는 최대 횟수 (기본 {MAX_STEPS}, 최대 {MAX_STEPS_CAP})",
        "time_limit": f"전체 시간 제한 초 (기본 {TIME_LIMIT}). 사용자 확인을 기다리는 시간은 세지 않는다",
        "fake": "provider=fake일 때 답할 함수 '모듈:함수' (인자: messages, tools, text, config)",
    }
    example = {
        "config": {"goal": "사용자의 저장 장치를 찾아 사용 중지 신청을 저장한다", "connection": "demo",
                   "tools": ["list_devices", "save_stop_request"], "confirm_tools": ["save_stop_request"],
                   "provider": "fake", "fake": "functions.fake_llm:agent"},
        "inputs": {"text": "u1의 USB 메모리를 사용 중지해 주세요. 노후 장비 교체로 더 이상 쓰지 않습니다"},
        "outputs": {"text": "신청 SR-0001을 저장했습니다", "steps": [{"tool": "list_devices"}, {"tool": "save_stop_request"}]},
    }
    ui = {"color": "#7e22ce", "icon": "robot"}
    timeout = None  # 사용자 확인을 기다릴 수 있다. 시간 상한은 time_limit으로 직접 잰다

    @classmethod
    def describe(cls) -> dict:
        return {**super().describe(), "advanced": True}

    # ---- 설정
    def _names(self, key: str) -> list[str]:
        v = self.config.get(key) or []
        return [str(x) for x in v] if isinstance(v, list) else []

    def _client(self, name: str | None = None) -> mcpconn.Client:
        name = str(name if name is not None else self.config.get("connection") or "")
        return mcpconn.Client(name, self.env.secrets.mcp(name))

    def _refs(self) -> list[tuple[str, str, str]]:
        """tools 항목 → (연결, 도구, 항목). '연결/도구'는 그 연결, 아니면 기본 연결 (15-5: 여러 MCP 연결)."""
        default = str(self.config.get("connection") or "")
        names = set(self.env.secrets.mcp_names()) if self.env is not None else set()
        out = []
        for e in self._names("tools"):
            conn, _, tool = e.partition("/")
            out.append((conn, tool, e) if tool and conn in names else (default, e, e))
        return out

    def _conns(self) -> list[str]:
        seen: list[str] = []
        for conn, _, _ in self._refs():
            if conn not in seen:
                seen.append(conn)
        return seen or [str(self.config.get("connection") or "")]

    def connections(self) -> list[dict]:
        """연결 안 된 노드 표시 (15-5): LLM 연결(fake 아니면) + 고른 도구가 있는 MCP 연결 모두."""
        provider = str(self.config.get("provider") or "")
        out = [] if provider in ("", "fake") else [{"kind": "llm", "name": provider}]
        refs = self._refs()
        for conn in self._conns():
            out.append({"kind": "mcp", "name": conn, "role": "tools", "tools": [e for c, _, e in refs if c == conn]})
        return out

    def validate(self) -> list[str]:
        errs = []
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
        if not str(self.config.get("goal") or "").strip():
            errs.append("goal(목표)을 적어야 합니다")
        for conn in self._conns():
            try:
                self.env.secrets.mcp(conn)
            except Exception as e:
                errs.append(str(e))
        tools = self._names("tools")
        if not tools:
            errs.append("tools(부를 수 있는 도구)를 하나 이상 골라야 합니다")
        extra = [t for t in self._names("confirm_tools") if t not in tools]
        if extra:
            errs.append(f"confirm_tools {extra}가 tools에 없습니다")
        steps = self.config.get("max_steps", MAX_STEPS)
        if not isinstance(steps, int) or isinstance(steps, bool) or not 1 <= steps <= MAX_STEPS_CAP:
            errs.append(f"max_steps는 1~{MAX_STEPS_CAP} 사이의 정수")
        limit = self.config.get("time_limit", TIME_LIMIT)
        if not isinstance(limit, (int, float)) or isinstance(limit, bool) or limit <= 0:
            errs.append("time_limit은 0보다 큰 초")
        return errs

    def warnings(self) -> list[str]:
        warns = ["에이전트 노드는 안에서 무슨 일이 일어날지 그림에 보이지 않습니다. 노드를 이어 그릴 수 있으면 그렇게 하세요"]
        refs = self._refs()
        for conn in self._conns():
            try:
                have = {t.get("name") for t in self._client(conn).list_tools()}
            except Exception:
                continue  # 연결이 안 되는 것은 '비연결 / 일부 비연결'로 따로 알린다 (15-5)
            missing = [e for c, t, e in refs if c == conn and t not in have]
            if missing:
                warns.append(f"도구 {missing}가 MCP 서버 '{conn}'에 없습니다")
        return warns

    def output_ports(self) -> dict[str, Port]:
        return {"text": Port("string"), "json": Port("any"), "steps": Port("list")}

    # ---- 실행
    async def run(self, inputs: dict, ctx: Context) -> Result:
        provider = self.config.get("provider") or "fake"
        cfg = {} if provider == "fake" else ctx.env.secrets.llm(provider)
        model = ("fake:" + str(self.config.get("fake"))) if provider == "fake" else (self.config.get("model") or cfg.get("model") or "")
        meta: dict[str, Any] = {"llm_model": model, "prompt_version": self.config.get("prompt_version"),
                                "mcp_server": ", ".join(self._conns())}
        confirm_entries = set(self._names("confirm_tools"))
        max_steps = int(self.config.get("max_steps") or MAX_STEPS)
        limit = float(self.config.get("time_limit") or TIME_LIMIT)

        state = ctx.node_state if isinstance(ctx.node_state, dict) and ctx.has_answer else None
        if state:  # 사용자 확인을 받고 이어 간다
            messages, steps, used, spent = state["messages"], state["steps"], state["llm_calls"], state["spent"]
            pending = state["pending"]
        else:
            messages = [{"role": "system", "content": self._system()},
                        {"role": "user", "content": self._user(inputs)}]
            steps, used, spent, pending = [], 0, 0.0, []
        started = time.monotonic() - spent

        try:
            tools_spec, route, down = await asyncio.to_thread(self._tools_spec)
        except Exception as e:
            return Result.fail(f"MCP 도구 목록을 받지 못했습니다: {e}", **meta)
        if not tools_spec:
            return Result.fail("부를 수 있는 MCP 도구가 하나도 없습니다"
                               + (f" (연결 안 됨: {', '.join(down)})" if down else ""), **meta)
        if down:  # 일부 비연결: 되는 도구만 주고 돈다 (15-5)
            meta["unavailable_tools"] = down
        allowed = list(route)  # LLM에 보인 도구 이름 -> (연결, 도구, 항목)
        confirm = {n for n, (_, _, e) in route.items() if e in confirm_entries}

        def fail(msg: str) -> Result:
            done = [f"{s['tool']}({s['status']})" for s in steps]
            return Result.fail(f"{msg}. 지금까지 부른 도구: {', '.join(done) or '없음'}",
                               agent_steps=steps, llm_calls=used, no_retry=True, **meta)

        while True:
            # 1) 처리할 도구 호출이 남아 있으면 하나씩
            while pending:
                call = pending[0]
                if call["name"] in confirm and not call.get("confirmed"):
                    if state and ctx.has_answer and call.get("asked"):
                        yes = AskNode._yes_no(ctx.answer)
                        if yes is None:
                            return self._ask(ctx, call, messages, steps, used, time.monotonic() - started, pending, again=True)
                        call["confirmed"] = True
                        if not yes:
                            pending.pop(0)
                            steps.append({"tool": call["name"], "arguments": call["arguments"], "status": "거절됨",
                                          "result": "사용자가 실행을 거절했습니다"})
                            messages.append(self._tool_msg(call, "사용자가 이 도구 실행을 거절했습니다. 다른 방법을 찾거나 끝내세요."))
                            state = None
                            continue
                        state = None
                    else:
                        call["asked"] = True
                        return self._ask(ctx, call, messages, steps, used, time.monotonic() - started, pending)
                pending.pop(0)
                if call["name"] not in allowed:  # 고른 도구 밖: 부르지 않는다 (프롬프트 인젝션 대비)
                    steps.append({"tool": call["name"], "arguments": call["arguments"], "status": "막힘",
                                  "result": "고른 도구 목록에 없거나 연결이 안 되어 부르지 않았습니다"})
                    messages.append(self._tool_msg(call, f"도구 '{call['name']}'는 쓸 수 없습니다. 쓸 수 있는 도구: {', '.join(allowed)}"))
                    continue
                left = limit - (time.monotonic() - started)
                if left <= 0:
                    return fail(f"시간 제한 {limit:g}초를 넘겨 멈췄습니다")
                t0 = time.monotonic()
                conn, tool, entry = route[call["name"]]
                try:
                    res = await asyncio.to_thread(self._client(conn).call_tool, tool, call["arguments"],
                                                  min(left, mcpconn.CALL_TIMEOUT))
                    out = mcpconn.tool_outputs(res)
                    status = "오류" if out["is_error"] else "ok"
                    content = out["text"] or json.dumps(out["result"], ensure_ascii=False)
                except McpError as e:
                    out, status, content = {"result": None, "text": str(e)}, "오류", f"도구 호출 실패: {e}"
                steps.append({"tool": entry, "arguments": call["arguments"], "status": status,
                              "result": _short(out["result"] if status == "ok" else out["text"]),
                              "elapsed_ms": round((time.monotonic() - t0) * 1000)})
                messages.append(self._tool_msg(call, content))

            # 2) LLM에 묻기
            if used >= max_steps:
                return fail(f"최대 반복 횟수 {max_steps}회에 닿아 멈췄습니다")
            left = limit - (time.monotonic() - started)
            if left <= 0:
                return fail(f"시간 제한 {limit:g}초를 넘겨 멈췄습니다")
            used += 1
            try:
                reply = await asyncio.wait_for(self._llm(provider, cfg, model, messages, tools_spec, inputs), left)
            except (asyncio.TimeoutError, TimeoutError):
                return fail(f"시간 제한 {limit:g}초를 넘겨 멈췄습니다")
            calls = reply.get("tool_calls") or []
            messages.append(self._assistant_msg(reply, calls))
            if not calls:
                text = str(reply.get("content") or "")
                try:
                    data = json.loads(text)
                except ValueError:
                    data = None
                return Result.ok({"text": text, "json": data, "steps": steps}, agent_steps=steps, llm_calls=used, **meta)
            pending = [{"id": c.get("id") or f"call_{used}_{i}", "name": str(c.get("name")),
                        "arguments": c.get("arguments") if isinstance(c.get("arguments"), dict) else {}}
                       for i, c in enumerate(calls)]

    # ---- 도움 함수
    def _system(self) -> str:
        return (str(self.config.get("goal") or "") + "\n\n주어진 도구만 쓸 수 있다. 목표를 이루면 도구를 더 부르지 말고 "
                "사용자에게 보여 줄 최종 답을 글로 쓴다.")

    @staticmethod
    def _user(inputs: dict) -> str:
        text = str(inputs.get("text") or "")
        if inputs.get("context") is not None:
            text += "\n\n참고 정보: " + json.dumps(inputs["context"], ensure_ascii=False, default=str)
        return text

    def _tools_spec(self) -> tuple[list[dict], dict[str, tuple[str, str, str]], list[str]]:
        """LLM에 줄 도구 목록, 보인 이름 -> (연결, 도구, 항목), 연결이 안 돼 뺀 항목.
        여러 연결에 같은 이름의 도구가 있으면 뒤의 것에 _2, _3을 붙여 보인다."""
        lists: dict[str, dict | None] = {}
        for conn in self._conns():
            try:
                lists[conn] = {t.get("name"): t for t in self._client(conn).list_tools()}
            except Exception:
                lists[conn] = None
        spec, route, down = [], {}, []
        for conn, tool, entry in self._refs():
            tools = lists.get(conn)
            if tools is None:
                down.append(entry)
                continue
            if tool not in tools:
                continue
            shown, i = tool, 2
            while shown in route:
                shown, i = f"{tool}_{i}", i + 1
            route[shown] = (conn, tool, entry)
            t = tools[tool]
            spec.append({"type": "function", "function": {"name": shown, "description": t.get("description") or "",
                                                         "parameters": t.get("inputSchema") or {"type": "object"}}})
        return spec, route, down

    @staticmethod
    def _tool_msg(call: dict, content: str) -> dict:
        return {"role": "tool", "tool_call_id": call["id"], "name": call["name"], "content": content}

    @staticmethod
    def _assistant_msg(reply: dict, calls: list) -> dict:
        msg: dict[str, Any] = {"role": "assistant", "content": reply.get("content") or ""}
        if calls:
            msg["tool_calls"] = [{"id": c.get("id") or f"call_{i}", "type": "function",
                                  "function": {"name": c.get("name"), "arguments": json.dumps(c.get("arguments") or {}, ensure_ascii=False)}}
                                 for i, c in enumerate(calls)]
        return msg

    def _ask(self, ctx: Context, call: dict, messages, steps, used, spent, pending, again: bool = False) -> Result:
        args = json.dumps(call["arguments"], ensure_ascii=False)
        msg = (("예 또는 아니오로 답해 주세요. " if again else "")
               + f"에이전트가 도구 '{call['name']}'를 부르려고 합니다. 넣을 값: {args}. 실행할까요?")
        q = {"node": ctx.path, "message": msg, "required": True, "answer_type": "yesno",
             "choices": [{"value": True, "label": "예"}, {"value": False, "label": "아니오"}]}
        state = {"messages": messages, "steps": steps, "llm_calls": used, "spent": spent, "pending": pending}
        # 확인 질문은 도구마다 다르고 횟수는 max_steps가 묶으므로, 같은 질문 반복 상한(MAX_ASK)에 세지 않는다
        return Result.ask(msg, state=state, questions={ctx.path: q}, own_ask_limit=True, agent_steps=steps)

    async def _llm(self, provider: str, cfg: dict, model: str, messages: list, tools: list, inputs: dict) -> dict:
        if provider == "fake":
            fn = load_function(self.config["fake"])
            kwargs = {"messages": messages, "tools": tools, "text": inputs.get("text")}
            if inspect.iscoroutinefunction(fn):
                raw = await call_function(fn, kwargs, config=self.config)
            else:
                raw = await asyncio.to_thread(call_function, fn, kwargs, None, self.config)
            return raw if isinstance(raw, dict) else {"content": str(raw)}
        import httpx

        base = str(cfg.get("base_url") or "").rstrip("/")
        body = {"model": model, "messages": messages, "tools": tools, "temperature": 0}
        headers = {"Content-Type": "application/json"}
        if cfg.get("api_key_value"):
            headers["Authorization"] = f"Bearer {cfg['api_key_value']}"
        async with httpx.AsyncClient(timeout=None) as client:
            resp = await client.post(f"{base}/chat/completions", json=body, headers=headers)
        if resp.status_code >= 400:
            raise RuntimeError(f"LLM HTTP {resp.status_code}: {resp.text[:200]}")
        m = resp.json()["choices"][0]["message"]
        calls = []
        for c in m.get("tool_calls") or []:
            fn = c.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                args = {}
            calls.append({"id": c.get("id"), "name": fn.get("name"), "arguments": args})
        return {"content": m.get("content") or "", "tool_calls": calls}
