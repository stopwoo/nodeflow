"""흐름 노드: if, switch (갈림길), subflow (상자 안의 상자), loop (정해진 횟수까지 반복)."""

from __future__ import annotations

import json
from typing import Any

from nodeflow.core.engine import outcome_to_result
from nodeflow.core.env import MAX_DEPTH, MAX_LOOP
from nodeflow.core.expr import ExprError, compile_expr, evaluate
from nodeflow.core.node import Context, Node, Port, Result, parse_ports, pick_text
from nodeflow.core.pipeline import PipelineError, build_graph
from nodeflow.core.registry import register


@register("if")
class IfNode(Node):
    label = {"ko": "조건 갈림길", "en": "If"}
    description = {
        "ko": "조건식이 참이면 true 출구, 아니면 false 출구로 보낸다. 출구로는 받은 값이 그대로 나간다.",
        "en": "Goes to the 'true' exit if the condition holds, otherwise 'false'. The input value passes through.",
    }
    category = "흐름"
    inputs = {"value": "any"}
    exits = ["true", "false"]
    config = {"condition": "value"}
    config_help = {"condition": "조건식. value로 받은 값을 쓴다. 예: value.verdict == \"OK\""}
    example = {"config": {"condition": "value > 10"}, "inputs": {"value": 12}, "route": "true"}
    ui = {"color": "#f97316", "icon": "branch"}
    timeout = 5

    def validate(self) -> list[str]:
        try:
            compile_expr(str(self.config.get("condition", "")))
        except ExprError as e:
            return [str(e)]
        return []

    def run(self, inputs: dict, ctx: Context) -> Result:
        value = inputs.get("value")
        try:
            ok = bool(evaluate(self.config["condition"], {"value": value}))
        except ExprError as e:
            return Result.fail(str(e))
        route = "true" if ok else "false"
        return Result.ok({route: value}, route=route)


def _case_key(v: Any) -> str:
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


@register("switch")
class SwitchNode(Node):
    label = {"ko": "여러 갈래", "en": "Switch"}
    description = {
        "ko": "값에 따라 여러 출구 중 하나로 보낸다. 표에 없는 값은 default 출구. else-if 사슬 대신 쓴다.",
        "en": "Routes to one of several exits by value; unknown values go to 'default'. Use instead of else-if chains.",
    }
    category = "흐름"
    inputs = {"value": "any"}
    config = {"expr": "value", "cases": {}}
    config_help = {
        "expr": "출구를 고를 값을 만드는 식 (기본: 받은 값 그대로)",
        "cases": "값 -> 출구 이름 표. 예: {\"A\": \"high\", \"B\": \"high\", \"C\": \"low\"}",
    }
    example = {"config": {"cases": {"red": "stop", "green": "go"}}, "inputs": {"value": "red"}, "route": "stop"}
    ui = {"color": "#d97706", "icon": "switch"}
    timeout = 5

    def exit_names(self) -> list[str]:
        names: list[str] = []
        for ex in (self.config.get("cases") or {}).values():
            if str(ex) not in names and str(ex) != "default":
                names.append(str(ex))
        return names + ["default"]

    def validate(self) -> list[str]:
        errs = []
        if not isinstance(self.config.get("cases"), dict) or not self.config["cases"]:
            errs.append("cases에 '값 -> 출구' 표를 적어야 합니다")
        try:
            compile_expr(str(self.config.get("expr") or "value"))
        except ExprError as e:
            errs.append(str(e))
        return errs

    def run(self, inputs: dict, ctx: Context) -> Result:
        value = inputs.get("value")
        try:
            key = evaluate(self.config.get("expr") or "value", {"value": value})
        except ExprError as e:
            return Result.fail(str(e))
        route = str(self.config["cases"].get(_case_key(key), "default"))
        return Result.ok({route: value}, route=route)


class _ChildMixin:
    """하위 파이프라인을 다루는 노드의 공통 부분."""

    config: dict
    env: Any
    depth: int = 0

    def _child(self):
        ref = self.config.get("pipeline")
        if not ref:
            raise PipelineError("config.pipeline에 하위 파이프라인 파일 이름을 적어야 합니다")
        return self.env.loader.load(ref)

    def _draft_child(self):
        """하위 파이프라인이 아직 비어 있으면(노드 0개, 미완성) 그 파이프라인. 아니면 None."""
        try:
            child = self._child()
        except PipelineError:
            return None
        return child if not child.nodes else None

    def _draft_message(self, child) -> str:
        name = pick_text(child.label) or child.name
        return f"서브플로우 '{name}'에는 아직 내용이 없습니다 (미완성). 안을 노드로 채운 뒤 실행하세요"

    def warnings(self) -> list[str]:
        child = self._draft_child()
        return [self._draft_message(child) + " — 실행하면 여기서 멈춥니다"] if child is not None else []

    def _child_errors(self) -> list[str]:
        if getattr(self, "depth", 0) >= MAX_DEPTH:
            return [f"subflow가 {MAX_DEPTH}단계보다 깊게 들어갔습니다 (자기 자신을 부르고 있지 않은지 확인)"]
        try:
            child = self._child()
        except PipelineError as e:
            return [str(e)] + [f"  {x}" for x in e.errors if x != str(e)]
        if not child.nodes:  # 미완성: 오류가 아니라 경고 (warnings)로 알린다
            return []
        graph, rep = build_graph(child, self.env, self.config.get("params") or {}, getattr(self, "depth", 0) + 1)
        unknown = [k for k in (self.config.get("params") or {}) if k not in child.params]
        errs = [f"하위 '{child.name}': {e}" for e in rep.errors]
        if unknown:
            errs.append(f"params {unknown}는 하위 '{child.name}'의 params에 없습니다 (있는 것: {list(child.params)})")
        return errs


@register("subflow")
class SubflowNode(_ChildMixin, Node):
    label = {"ko": "서브플로우", "en": "Subflow"}
    description = {
        "ko": "저장한 다른 파이프라인을 노드 하나로 끼워 넣는다. 입출력은 하위 파이프라인의 inputs/outputs를 따른다. "
              "두 번 누르면 안쪽이 열린다.",
        "en": "Embeds another saved pipeline as a single node. Its ports follow the child's inputs/outputs. "
              "Double-click to open it.",
    }
    category = "흐름"
    config = {"pipeline": "", "params": {}}
    config_help = {
        "pipeline": "하위 파이프라인 파일 이름 (pipelines/ 폴더 기준, 위쪽 콤보와 같은 목록)",
        "params": "하위 파이프라인 params 덮어쓰기. 예: {\"허가부서_필수\": true}",
        "version": "공통 노드일 때 쓸 버전 (예: 1.0). 고정해 두면 공통 노드가 새 버전을 내도 이 화면은 바뀌지 않는다",
        "inputs": "빈 서브플로우(pipeline 비어 있음)일 때만: 미리 정해 둘 입력 포트. 예: {\"user_id\": \"string\"}",
        "outputs": "빈 서브플로우일 때만: 미리 정해 둘 출력 포트. 저장하면 이 포트로 빈 서브플로우 파일이 만들어진다",
    }
    example = {"config": {"pipeline": "approval_line.json", "params": {"허가부서_필수": True}}}
    ui = {"color": "#334155", "icon": "layers"}
    timeout = None

    # 빈 서브플로우 (13-12): 파일을 만들기 전(config.pipeline 비어 있음)에는 config.inputs/outputs로
    # 포트를 미리 정해 앞뒤 노드와 선을 이어 둘 수 있다. 저장하면 서버가 그 이름으로 빈 파일을 만든다.
    def _draft_ports(self, key: str) -> dict[str, Port]:
        try:
            return parse_ports(self.config.get(key) or {})
        except (ValueError, AttributeError):
            return {}

    def input_ports(self) -> dict[str, Port]:
        if not self.config.get("pipeline"):
            return self._draft_ports("inputs")
        try:
            return self._child().input_ports()
        except PipelineError:
            return {}

    def output_ports(self) -> dict[str, Port]:
        if not self.config.get("pipeline"):
            return self._draft_ports("outputs")
        try:
            return self._child().output_ports()
        except PipelineError:
            return {}

    def draft_state(self) -> str | None:
        """'new' = 아직 파일이 없는 빈 서브플로우, 'empty' = 파일은 있지만 노드가 없음, None = 내용 있음."""
        if not self.config.get("pipeline"):
            return "new"
        return "empty" if self._draft_child() is not None else None

    def validate(self) -> list[str]:
        if not self.config.get("pipeline"):
            errs = []
            for key in ("inputs", "outputs"):
                try:
                    parse_ports(self.config.get(key) or {})
                except (ValueError, AttributeError) as e:
                    errs.append(f"{key}: {e}")
            return errs
        return self._child_errors()

    def warnings(self) -> list[str]:
        if not self.config.get("pipeline"):
            return ["아직 저장하지 않은 빈 서브플로우입니다. 저장하면 이름으로 빈 서브플로우 파일이 만들어집니다"]
        return super().warnings()

    async def run(self, inputs: dict, ctx: Context) -> Result:
        if not self.config.get("pipeline"):
            return Result.fail("아직 저장하지 않은 빈 서브플로우입니다. 저장한 뒤 안을 채우세요")
        draft = self._draft_child()
        if draft is not None:
            return Result.fail(self._draft_message(draft))
        out = await ctx.engine.run_child(ctx, self.config["pipeline"], inputs, self.config.get("params") or {},
                                         state=ctx.node_state)
        return outcome_to_result(out)


@register("loop")
class LoopNode(_ChildMixin, Node):
    label = {"ko": "반복", "en": "Loop"}
    description = {
        "ko": "하위 파이프라인을 반복한다. mode=each: 목록 항목마다 한 번씩 (항목은 item, 순번은 index로 들어감). "
              "mode=until: 조건식이 참이 될 때까지 (attempt=몇 번째, previous=지난번 출력). "
              "상한(max)은 꼭 적어야 하며, 넘으면 limit 출구로 간다. limit 출구에 선이 없으면 안내 후 멈춘다.",
        "en": "Repeats a child pipeline. mode=each: once per list item (item, index). "
              "mode=until: until the condition holds (attempt, previous). "
              "max is required; past it the 'limit' exit is taken, or the run stops if that exit is unconnected.",
    }
    category = "흐름"
    exits = ["done", "limit"]
    config = {"pipeline": "", "mode": "each", "max": None, "until": "", "params": {}, "limit_message": ""}
    config_help = {
        "pipeline": "반복할 하위 파이프라인 파일 이름",
        "mode": "each (목록 돌기) 또는 until (조건 맞을 때까지)",
        "max": f"최대 반복 횟수 (1~{MAX_LOOP}, 필수)",
        "until": "mode=until일 때 끝낼 조건. 하위 파이프라인 출력 이름을 쓴다. 예: verdict == \"OK\"",
        "params": "하위 파이프라인 params 덮어쓰기",
        "limit_message": "상한을 넘었는데 limit 출구가 비었을 때 보여 줄 안내",
    }
    example = {"config": {"pipeline": "reason_check.json", "mode": "until", "max": 3, "until": "verdict == \"OK\""}}
    ui = {"color": "#0d9488", "icon": "loop"}
    timeout = None

    _INJECT = {"each": ("item", "index"), "until": ("attempt", "previous")}

    def _mode(self) -> str:
        return self.config.get("mode") or "each"

    def input_ports(self) -> dict[str, Port]:
        try:
            child = self._child().input_ports()
        except PipelineError:
            child = {}
        skip = self._INJECT.get(self._mode(), ())
        ports = {k: v for k, v in child.items() if k not in skip}
        if self._mode() == "each":
            ports = {"items": Port("list"), **ports}
        return ports

    def output_ports(self) -> dict[str, Port]:
        return {"results": Port("list"), "last": Port("any"), "count": Port("number")}

    def validate(self) -> list[str]:
        errs = []
        mode = self._mode()
        if mode not in ("each", "until"):
            errs.append("mode는 each 또는 until")
        m = self.config.get("max")
        if not isinstance(m, int) or isinstance(m, bool) or not 1 <= m <= MAX_LOOP:
            errs.append(f"max(최대 반복 횟수)는 1~{MAX_LOOP} 사이 정수로 꼭 적어야 합니다 (무한 반복 방지)")
        if mode == "until":
            try:
                compile_expr(str(self.config.get("until") or ""))
            except ExprError as e:
                errs.append(f"until: {e}")
        return errs + self._child_errors()

    async def run(self, inputs: dict, ctx: Context) -> Result:
        draft = self._draft_child()
        if draft is not None:
            return Result.fail(self._draft_message(draft))
        mode, limit = self._mode(), int(self.config["max"])
        params = self.config.get("params") or {}
        child_in_ports = self._child().input_ports()
        saved = ctx.node_state or {}
        i = saved.get("i", 0)
        results: list = saved.get("results", [])
        child_state = saved.get("child")
        answers = ctx.answers if child_state is not None else {}
        items = list(inputs.get("items") or []) if mode == "each" else []
        shared = {k: v for k, v in inputs.items() if k != "items"}

        while True:
            if mode == "each" and i >= len(items):
                return self._finish("done", results)
            if i >= limit:
                return self._limit(results, ctx, limit)
            if mode == "each":
                extra = {"item": items[i], "index": i}
            else:
                extra = {"attempt": i + 1, "previous": results[-1] if results else None}
            child_inputs = {**shared, **{k: v for k, v in extra.items() if k in child_in_ports}}
            out = await ctx.engine.run_child(ctx, self.config["pipeline"], child_inputs, params,
                                             state=child_state, answers=answers)
            child_state, answers = None, {}
            if out.status != "done":
                res = outcome_to_result(out, iteration=i + 1)
                if out.status == "waiting":
                    res.state = {"i": i, "results": results, "child": out.state}
                return res
            results.append(out.outputs)
            i += 1
            if mode == "until":
                try:
                    if evaluate(self.config["until"], {**out.outputs, "attempt": i}):
                        return self._finish("done", results)
                except ExprError as e:
                    return Result.fail(f"until: {e}")

    def _finish(self, route: str, results: list) -> Result:
        last = results[-1] if results else None
        return Result.ok({"results": results, "last": last, "count": len(results), route: last}, route=route,
                         iterations=len(results))

    def _limit(self, results: list, ctx: Context, limit: int) -> Result:
        if "limit" in ctx.connected:
            return self._finish("limit", results)
        msg = self.config.get("limit_message") or f"최대 {limit}회까지 반복했지만 끝나지 않아 멈춥니다."
        return Result.fail(msg, iterations=len(results))
