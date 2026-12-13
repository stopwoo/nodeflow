"""실행 엔진 (설계서 5장).

- 입력이 모두 채워진 노드를 실행한다. 서로 상관없는 노드는 동시에 돈다.
- 분기 노드가 고르지 않은 쪽은 skip, 들어오는 길이 모두 skip이면 그 노드도 skip.
- ask로 멈추면 Run 상태를 저장하고, 답이 오면 그 노드부터 이어 간다.
- 이어 갈 때는 파이프라인 파일을 새로 읽는다. 버전이 바뀌었으면 새 버전으로 갈아탄다
  (이미 끝난 노드의 값은 그대로 두고, 없어진 노드·포트의 값만 버린다).
"""

from __future__ import annotations

import asyncio
import secrets as _secrets
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from nodeflow.core.env import MAX_ASK, MAX_DEPTH, Env
from nodeflow.core.logger import RunLogger, read_log, shorten
from nodeflow.core.node import NO_ANSWER, Context, Node, Result, value_matches
from nodeflow.core.pipeline import IN, OUT, Endpoint, Graph, Pipeline, PipelineError, build_graph
from nodeflow.core.store import now
from nodeflow.core.template import lookup


class RunError(Exception):
    pass


@dataclass
class Outcome:
    status: str  # "done" | "waiting" | "failed" | "ended" (end 노드로 끝남)
    outputs: dict = field(default_factory=dict)
    state: dict | None = None
    waiting: list[str] = field(default_factory=list)
    questions: dict = field(default_factory=dict)
    message: str | None = None
    error: dict | None = None
    ended_by: str | None = None


@dataclass
class RunHandle:
    run_id: str
    logger: RunLogger
    persist: Callable[[dict], None] | None = None
    vars: dict = field(default_factory=dict)  # Run의 공용 정보 (Context)
    messages: list | None = None  # notify·end 노드가 보낸 메시지가 쌓이는 곳

    def emit(self, msg: dict) -> None:
        if self.messages is not None:
            self.messages.append({"at": now(), **msg})
        self.logger.event("message", **msg)


def _new_state(p: Pipeline) -> dict:
    return {
        "pipeline": p.name,
        "version": p.version,
        "node_status": {},  # id -> running | done | waiting | failed | skipped
        "values": {},  # "노드id.포트" -> 값 ($in.이름 포함)
        "routes": {},  # 분기 노드 id -> 고른 출구
        "node_state": {},  # ask로 멈춘 subflow/loop의 안쪽 상태
        "ask_count": {},
        "waiting": {},  # id -> 답을 기다리는 경로 목록
        "questions": {},  # id -> {경로: 질문}
        "skip_reason": {},
    }


def _extract(value: Any, path: list[str]) -> Any:
    return lookup(value, ".".join(path)) if path else value


def coerce_input(type_: str, value: Any) -> Any:
    """명령줄에서 온 글자 값을 포트 타입에 맞게 바꾼다."""
    import json

    if not isinstance(value, str) or type_ in ("string", "any"):
        return value
    if type_ == "number":
        try:
            return int(value)
        except ValueError:
            return float(value)
    if type_ == "bool":
        return value.strip().lower() in ("1", "true", "yes", "y", "예", "네")
    if type_ in ("object", "list"):
        return json.loads(value)
    return value


class Engine:
    def __init__(self, env: Env):
        self.env = env

    # ------------------------------------------------------------ Run 단위

    def new_run_id(self) -> str:
        return f"r-{datetime.now():%Y%m%d-%H%M%S}-{_secrets.token_hex(2)}"

    def prepare(self, ref: str, inputs: dict | None = None, context: dict | None = None) -> dict:
        """파이프라인을 읽고 검사한 뒤 Run 기록을 만든다 (아직 실행 전).

        context: 사용자 이름처럼 모든 노드가 봐야 하는 값. 노드 입력으로 넘기지 않고 Run에 둔다 (13-4).
        """
        if context is not None and not isinstance(context, dict):
            raise PipelineError("context는 {이름: 값} 모양이어야 합니다")
        path = self.env.loader.resolve(ref)
        pipeline = self.env.loader.load(str(path))
        graph, report = build_graph(pipeline, self.env, own_ref=self.env.loader.ref_of(path))
        if graph is None:
            raise PipelineError(f"'{pipeline.name}' 실행 전 검사에서 막혔습니다", report.errors)
        clean: dict[str, Any] = {}
        errors = []
        for name, port in graph.in_ports.items():
            if inputs and name in inputs:
                try:
                    clean[name] = coerce_input(port.type, inputs[name])
                except Exception:
                    errors.append(f"입력 '{name}': {port.type} 값으로 읽을 수 없습니다 ({inputs[name]!r})")
                    continue
                if not value_matches(port.type, clean[name]):
                    errors.append(f"입력 '{name}': {port.type} 이어야 합니다")
            elif port.default is not None:
                clean[name] = port.default
            elif port.required:
                errors.append(f"입력 '{name}'({port.type})이 필요합니다")
        for name in (inputs or {}):
            if name not in graph.in_ports:
                errors.append(f"입력 '{name}'은 이 파이프라인의 inputs에 없습니다")
        if errors:
            raise PipelineError("입력 값이 맞지 않습니다", errors)
        rec = {
            "run_id": self.new_run_id(),
            "pipeline": pipeline.name,
            "ref": self.env.loader.ref_of(path),
            "version": pipeline.version,
            "status": "running",
            "inputs": clean,
            "context": dict(context or {}),
            "messages": [],
            "ended_by": None,
            "outputs": {},
            "waiting": [],
            "current_node": None,
            "questions": {},
            "message": None,
            "error": None,
            "state": None,
            "history": [{"at": now(), "event": "start", "version": pipeline.version}],
            "started_at": now(),
        }
        self.env.store.save(rec)
        return rec

    async def run(self, ref: str, inputs: dict | None = None, context: dict | None = None) -> dict:
        rec = self.prepare(ref, inputs, context)
        return await self.execute_run(rec)

    def prepare_resume(self, run_id: str, answers: Any, context: dict | None = None) -> tuple[dict, dict]:
        rec = self.env.store.get(run_id)
        if rec is None:
            raise RunError(f"Run '{run_id}'이 없습니다")
        if rec["status"] != "waiting":
            raise RunError(f"Run '{run_id}'은 답을 기다리는 상태가 아닙니다 (지금: {rec['status']})")
        if answers is None:
            raise RunError(f"답이 없습니다. 기다리는 곳: {rec['waiting']}")
        if context is not None and not isinstance(context, dict):
            raise RunError("context는 {이름: 값} 모양이어야 합니다")
        if not isinstance(answers, dict):
            if len(rec["waiting"]) != 1:
                raise RunError(f"답을 기다리는 곳이 여러 개입니다. 어디에 줄 답인지 적어 주세요: {rec['waiting']}")
            answers = {rec["waiting"][0]: answers}
        unknown = [k for k in answers if k not in rec["waiting"]]
        if unknown:
            raise RunError(f"답을 기다리지 않는 곳입니다: {unknown} (기다리는 곳: {rec['waiting']})")
        # 새 버전으로 갈아타기: 파일을 새로 읽고 검사부터 한다 (실패하면 Run은 그대로 대기)
        pipeline = self.env.loader.load(rec["ref"])
        graph, report = build_graph(pipeline, self.env, own_ref=rec["ref"])
        if graph is None:
            raise PipelineError(f"'{pipeline.name}' 새 버전이 검사를 통과하지 못해 이어 갈 수 없습니다", report.errors)
        if pipeline.version != rec["version"]:
            rec["history"].append({"at": now(), "event": "version_change", "from": rec["version"], "to": pipeline.version})
            rec["version"] = pipeline.version
        if context:
            rec["context"] = {**(rec.get("context") or {}), **context}
        rec["history"].append({"at": now(), "event": "resume", "answers": list(answers)})
        rec["status"] = "running"
        self.env.store.save(rec)
        return rec, answers

    async def resume(self, run_id: str, answers: Any, context: dict | None = None) -> dict:
        rec, answers = self.prepare_resume(run_id, answers, context)
        return await self.execute_run(rec, answers)

    async def execute_run(self, rec: dict, answers: dict | None = None) -> dict:
        logger = RunLogger(self.env.logs_dir, rec["run_id"], self.env.secrets.values())
        store = self.env.store
        rec.setdefault("context", {})
        rec.setdefault("messages", [])

        def persist(state: dict) -> None:
            rec["state"] = state
            store.save(rec)

        handle = RunHandle(rec["run_id"], logger, persist, vars=rec["context"], messages=rec["messages"])
        logger.event("resume" if answers else "run_start", pipeline=rec["pipeline"], version=rec["version"],
                     inputs=rec["inputs"], answers=answers)
        try:
            pipeline = self.env.loader.load(rec["ref"])
            out = await self.execute(pipeline, rec["inputs"], handle, state=rec.get("state"), answers=answers)
        except Exception as e:  # 엔진 자체 오류도 Run에 남긴다
            out = Outcome("failed", state=rec.get("state"), message=f"엔진 오류: {type(e).__name__}: {e}")
        rec.update(
            status={"done": "done", "waiting": "waiting", "failed": "failed", "ended": "done"}[out.status],
            outputs=out.outputs,
            waiting=out.waiting,
            current_node=out.waiting[0] if out.waiting else None,
            questions=out.questions,
            message=out.message,
            error=out.error,
            state=out.state,
            ended_by=out.ended_by,
        )
        store.save(rec)
        logger.event("run_end", status=rec["status"], outputs=out.outputs, waiting=out.waiting, message=out.message)
        return rec

    def logs(self, run_id: str) -> list[dict]:
        return read_log(self.env.logs_dir, run_id)

    # ------------------------------------------------------------ 파이프라인 한 벌 실행

    async def run_child(self, ctx: Context, ref: str, inputs: dict, params: dict | None = None,
                        state: dict | None = None, answers: dict | None = None) -> Outcome:
        """subflow, loop가 하위 파이프라인을 같은 엔진으로 돌릴 때 쓴다."""
        try:
            pipeline = self.env.loader.load(ref)
        except PipelineError as e:
            return Outcome("failed", message=f"'{ctx.path}': {e}")
        return await self.execute(
            pipeline, inputs, ctx.run, prefix=ctx.path + "/", depth=ctx.depth + 1, params=params,
            state=state, answers=ctx.answers if answers is None else answers,
        )

    async def execute(self, pipeline: Pipeline, inputs: dict, run: RunHandle, *, prefix: str = "", depth: int = 0,
                      params: dict | None = None, state: dict | None = None, answers: dict | None = None) -> Outcome:
        if depth > MAX_DEPTH:
            return Outcome("failed", message=f"subflow가 {MAX_DEPTH}단계보다 깊게 들어갔습니다 ({prefix})")
        graph, report = build_graph(pipeline, self.env, params, depth)
        if graph is None:
            return Outcome("failed", state=state, message=f"'{pipeline.name}' 검사 실패: " + " / ".join(report.errors[:5]))

        top = prefix == ""
        fresh = state is None
        st = state if state is not None else _new_state(pipeline)
        for k, v in _new_state(pipeline).items():
            st.setdefault(k, v)
        if not fresh and st.get("version") != pipeline.version:
            run.logger.event("version_change", path=prefix.rstrip("/") or pipeline.name,
                             from_version=st.get("version"), to_version=pipeline.version)
            st["version"] = pipeline.version
        self._prune(st, graph)

        if fresh:
            for name, port in graph.in_ports.items():
                if name in inputs:
                    st["values"][f"{IN}.{name}"] = inputs[name]
                elif port.default is not None:
                    st["values"][f"{IN}.{name}"] = port.default
                elif port.required:
                    return Outcome("failed", state=st, message=f"'{pipeline.name}' 입력 '{name}'이 없습니다")

        answers = answers or {}
        resumable: set[str] = set()
        for nid, s in list(st["node_status"].items()):
            if s == "running":  # 지난번 실행이 중간에 끊긴 노드는 다시 돌린다
                del st["node_status"][nid]
            elif s == "waiting" and self._has_answer(prefix + nid, answers):
                del st["node_status"][nid]
                st["waiting"].pop(nid, None)
                st["questions"].pop(nid, None)
                resumable.add(nid)

        persist = (lambda: run.persist(st)) if (top and run.persist) else (lambda: None)
        running: dict[asyncio.Task, tuple[str, dict]] = {}
        failure: Outcome | None = None
        try:
            while True:
                if failure is None:
                    launched = False
                    for nid, inp in self._schedule(graph, st, run, prefix):
                        ctx = self._context(graph, st, nid, run, prefix, depth, answers if nid in resumable else None)
                        task = asyncio.create_task(self._run_node(graph, nid, inp, ctx))
                        running[task] = (nid, inp)
                        launched = True
                    if launched:
                        persist()
                if not running:
                    break
                done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    nid, inp = running.pop(task)
                    fail = self._apply(graph, st, nid, inp, task.result(), prefix)
                    if fail and failure is None:
                        failure = fail
                persist()
                if failure is not None and running:
                    ended = failure.status == "ended"
                    for t in running:
                        t.cancel()
                    await asyncio.gather(*running, return_exceptions=True)
                    for t, (nid, _) in running.items():
                        st["node_status"][nid] = "skipped" if ended else "failed"
                        st["skip_reason"][nid] = "end 노드로 흐름이 끝나 중단됨" if ended else "다른 노드가 실패해서 중단됨"
                    running.clear()
                    persist()
        finally:
            for t in running:
                t.cancel()

        if failure is not None:
            failure.state = st
            if failure.status == "ended":  # 끝내기: 기다리던 질문도 거두고, 그때까지 나온 출력만 돌려준다
                st["waiting"].clear()
                st["questions"].clear()
                failure.outputs = self._outputs(graph, st)
            return failure
        if st["waiting"]:
            waiting = [p for paths in st["waiting"].values() for p in paths]
            questions = {k: v for qs in st["questions"].values() for k, v in qs.items()}
            return Outcome("waiting", state=st, waiting=waiting, questions=questions,
                           message=next(iter(questions.values()), {}).get("message"))
        return Outcome("done", outputs=self._outputs(graph, st), state=st)

    def _outputs(self, graph: Graph, st: dict) -> dict:
        outputs: dict[str, Any] = {}
        for src, dst in graph.edges:
            if dst.node == OUT and dst.port not in outputs:
                kind, val = self._edge(graph, st, src)
                if kind == "live":
                    outputs[dst.port] = val
        for name in graph.out_ports:
            outputs.setdefault(name, None)
        return outputs

    # ------------------------------------------------------------ 내부

    @staticmethod
    def _has_answer(path: str, answers: dict) -> bool:
        return path in answers or any(k.startswith(path + "/") for k in answers)

    def _prune(self, st: dict, graph: Graph) -> None:
        """새 버전에 없는 노드·포트의 기록을 지운다."""
        ids = set(graph.specs)
        for key in ("node_status", "routes", "node_state", "ask_count", "waiting", "questions", "skip_reason"):
            for nid in [k for k in st[key] if k not in ids]:
                del st[key][nid]
        keep = {}
        for k, v in st["values"].items():
            nid, _, port = k.partition(".")
            if nid == IN and port in graph.in_ports:
                keep[k] = v
            elif nid in graph.nodes and (port in graph.nodes[nid].output_ports() or port in graph.nodes[nid].exit_names()):
                keep[k] = v
        st["values"] = keep

    def _edge(self, graph: Graph, st: dict, src: Endpoint) -> tuple[str, Any]:
        """선 하나의 상태: ("live", 값) / ("dead", None) / ("pending", None)."""
        if src.node == IN:
            return "live", _extract(st["values"].get(f"{IN}.{src.port}"), src.path)
        status = st["node_status"].get(src.node)
        if status == "done":
            node = graph.nodes[src.node]
            if src.port in node.exit_names() and st["routes"].get(src.node) != src.port:
                return "dead", None
            return "live", _extract(st["values"].get(f"{src.node}.{src.port}"), src.path)
        if status in ("skipped", "failed"):
            return "dead", None
        return "pending", None

    def _schedule(self, graph: Graph, st: dict, run: RunHandle, prefix: str) -> list[tuple[str, dict]]:
        launch: list[tuple[str, dict]] = []
        changed = True
        while changed:
            changed = False
            for nid in graph.specs:
                if nid in st["node_status"]:
                    continue
                decision = self._resolve(graph, st, nid)
                if decision is None:
                    continue
                kind, data = decision
                if kind == "skip":
                    st["node_status"][nid] = "skipped"
                    st["skip_reason"][nid] = data
                    run.logger.write({"node_id": prefix + nid, "node_type": graph.specs[nid].type,
                                      "status": "skip", "message": data})
                    changed = True
                else:
                    st["node_status"][nid] = "running"
                    launch.append((nid, data))
        return launch

    def _resolve(self, graph: Graph, st: dict, nid: str) -> tuple[str, Any] | None:
        incoming = graph.incoming(nid)
        inputs: dict[str, Any] = {}
        live = False
        for src, dst in incoming:
            kind, val = self._edge(graph, st, src)
            if kind == "pending":
                return None
            if kind == "live":
                live = True
                if dst.port and dst.port not in inputs:
                    inputs[dst.port] = val
        if incoming and not live:
            return "skip", "들어오는 길이 모두 건너뛰어졌습니다"
        for pname, port in graph.nodes[nid].input_ports().items():
            if pname not in inputs or inputs[pname] is None:
                if port.default is not None:
                    inputs[pname] = port.default
                elif port.required and pname not in inputs:
                    return "skip", f"필수 입력 '{pname}'에 값이 오지 않았습니다"
        return "run", inputs

    def _context(self, graph: Graph, st: dict, nid: str, run: RunHandle, prefix: str, depth: int,
                 answers: dict | None) -> Context:
        path = prefix + nid
        return Context(
            env=self.env,
            run_id=run.run_id,
            path=path,
            depth=depth,
            answer=answers.get(path, NO_ANSWER) if answers else NO_ANSWER,
            answers=answers or {},
            node_state=st["node_state"].get(nid) if answers is not None else None,
            connected=graph.outgoing_ports(nid),
            params={**graph.pipeline.params},
            engine=self,
            run=run,
            vars=run.vars,
        )

    async def _run_node(self, graph: Graph, nid: str, inputs: dict, ctx: Context) -> Result:
        node: Node = graph.nodes[nid]
        spec = graph.specs[nid]
        timeout = spec.timeout if spec.timeout is not None else node.timeout
        retries = spec.retry if spec.retry is not None else node.retry
        attempt = 0
        t0 = time.perf_counter()
        while True:
            try:
                coro = node.run(dict(inputs), ctx) if node.is_async else asyncio.to_thread(node.run, dict(inputs), ctx)
                res = await (asyncio.wait_for(coro, timeout) if timeout else coro)
                res = _as_result(res)
            except asyncio.CancelledError:
                ctx.run.logger.write({"node_id": ctx.path, "node_type": node.type, "status": "cancelled",
                                      "inputs": inputs, "elapsed_ms": round((time.perf_counter() - t0) * 1000)})
                raise
            except TimeoutError:
                res = Result.fail(f"시간 초과 ({timeout}초)")
            except Exception as e:
                res = Result.fail(f"{type(e).__name__}: {e}")
            if res.status == "fail" and attempt < retries and not res.meta.get("nested") and not res.meta.get("no_retry"):
                attempt += 1
                ctx.run.logger.write({"node_id": ctx.path, "node_type": node.type, "status": "retry",
                                      "attempt": attempt, "error": res.message})
                continue
            break
        entry = {
            "node_id": ctx.path,
            "node_type": node.type,
            "inputs": inputs,
            "outputs": res.outputs,
            "status": res.status,
            "route": res.route,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000),
        }
        if res.status == "fail":
            entry["error"] = res.message
        elif res.message:
            entry["message"] = res.message
        if attempt:
            entry["attempts"] = attempt + 1
        for k, v in res.meta.items():
            if k not in ("questions", "waiting", "nested", "error", "no_retry", "own_ask_limit"):
                entry[k] = v
        ctx.run.logger.write(entry)
        return res

    def _apply(self, graph: Graph, st: dict, nid: str, inputs: dict, res: Result, prefix: str) -> Outcome | None:
        """노드 결과를 상태에 반영한다. 파이프라인을 멈춰야 하면 Outcome(failed)을 돌려준다."""
        node = graph.nodes[nid]
        path = prefix + nid
        if res.status == "ok" and res.meta.get("end"):  # end 노드 (안쪽 파이프라인에서 끝났어도 Run 전체를 끝낸다)
            st["node_status"][nid] = "done"
            st["node_state"].pop(nid, None)
            return Outcome("ended", message=res.message, ended_by=res.meta.get("ended_by") or path)
        if res.status == "ok":
            exits = node.exit_names()
            if exits and res.route not in exits:
                st["node_status"][nid] = "failed"
                return Outcome("failed", message=f"'{path}'가 없는 출구 '{res.route}'를 골랐습니다 (출구: {exits})",
                               error={"node": path, "type": node.type, "message": "잘못된 출구"})
            st["node_status"][nid] = "done"
            for pname in node.output_ports():
                st["values"][f"{nid}.{pname}"] = res.outputs.get(pname)
            if exits:
                st["routes"][nid] = res.route
                st["values"][f"{nid}.{res.route}"] = res.outputs.get(res.route)
            st["node_state"].pop(nid, None)
            return None
        if res.status == "ask":
            # own_ask_limit: 질문마다 내용이 다르고 횟수를 노드가 직접 묶는 경우 (에이전트의 실행 전 확인, 15-3)
            if not res.meta.get("nested") and not res.meta.get("own_ask_limit"):
                count = st["ask_count"].get(nid, 0) + 1
                st["ask_count"][nid] = count
                if count > MAX_ASK:
                    st["node_status"][nid] = "failed"
                    msg = (f"'{path}'에서 같은 질문을 {MAX_ASK}번 넘게 했는데도 답을 받지 못해 멈춥니다. "
                           f"안내를 다시 읽고 처음부터 시작해 주세요.")
                    return Outcome("failed", message=msg, error={"node": path, "type": node.type, "message": msg})
            st["node_status"][nid] = "waiting"
            st["node_state"][nid] = res.state
            st["waiting"][nid] = res.meta.get("waiting") or [path]
            st["questions"][nid] = res.meta.get("questions") or {path: {"node": path, "message": res.message}}
            return None
        if res.status == "skip":
            st["node_status"][nid] = "skipped"
            st["skip_reason"][nid] = res.message or "노드가 건너뜀을 골랐습니다"
            return None
        st["node_status"][nid] = "failed"
        if res.meta.get("nested"):
            return Outcome("failed", message=res.message, error=res.meta.get("error"))
        return Outcome(
            "failed",
            message=f"'{path}'({node.type}) 실패: {res.message}",
            error={"node": path, "type": node.type, "message": res.message, "inputs": shorten(inputs)},
        )


def _as_result(res: Any) -> Result:
    if isinstance(res, Result):
        if res.status not in ("ok", "ask", "fail", "skip"):
            return Result.fail(f"모르는 status '{res.status}'")
        return res
    if isinstance(res, dict):
        return Result.ok(res)
    if res is None:
        return Result.ok({})
    return Result.fail(f"노드가 Result 대신 {type(res).__name__}을 돌려줬습니다")


def outcome_to_result(out: Outcome, **meta: Any) -> Result:
    """하위 파이프라인 결과를 노드 결과로 바꾼다 (subflow, loop에서 사용)."""
    if out.status == "done":
        return Result.ok(out.outputs, **meta)
    if out.status == "ended":
        return Result("ok", out.outputs, None, out.message, None,
                      {"nested": True, "end": True, "ended_by": out.ended_by, **meta})
    if out.status == "waiting":
        return Result("ask", {}, None, out.message, out.state,
                      {"nested": True, "waiting": out.waiting, "questions": out.questions, **meta})
    return Result("fail", {}, None, out.message, None, {"nested": True, "error": out.error, **meta})
