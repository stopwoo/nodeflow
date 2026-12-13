"""엔진을 감싼 FastAPI 서버. 화면은 파이프라인 JSON을 읽고 쓰기만 하고, 실행은 항상 엔진이 한다."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from nodeflow.core import connstatus, dbconn, llmconn, mcp_mock, mcpconn, registry
from nodeflow.core.engine import Engine, RunError
from nodeflow.core.env import Env
from nodeflow.core.nesting import check_nesting, reach_of
from nodeflow.core.node import pick_text, texts
from nodeflow.core.pipeline import COMMON_DIR, NodeSpec, Pipeline, PipelineError, build_graph, parse_pipeline

WEB_DIR = Path(__file__).resolve().parents[2] / "web"


def _err(e: Exception, status: int = 400) -> HTTPException:
    errors = getattr(e, "errors", None) or [str(e)]
    return HTTPException(status, {"message": str(e), "errors": errors})


def node_ports(env: Env, spec: NodeSpec, params: dict) -> dict:
    try:
        node = env.make_node(spec, params)
        out = {
            "inputs": {k: v.to_dict() for k, v in node.input_ports().items()},
            "outputs": {k: v.to_dict() for k, v in node.output_ports().items()},
            "exits": node.exit_names(),
        }
        draft = getattr(node, "draft_state", None)
        if draft and draft():  # 빈 서브플로우: 화면은 점선 테두리로 보인다 (13-12)
            out["draft"] = draft()
        return out
    except Exception as e:
        return {"inputs": {}, "outputs": {}, "exits": [], "error": str(e)}


def pipeline_view(env: Env, p: Pipeline, own_ref: str | None = None) -> dict:
    _, report = build_graph(p, env, own_ref=own_ref)
    ports = {n.id: node_ports(env, n, p.params) for n in p.nodes}
    return {"pipeline": p.to_json(), "report": report.to_dict(), "ports": ports}


def call_view(rec: dict, since: int = 0) -> dict:
    """채팅 창 같은 곳에서 쓰기 좋은 모양: 이번 호출에서 새로 나온 메시지와 다음에 할 일."""
    out: dict[str, Any] = {
        "run_id": rec["run_id"],
        "status": rec["status"],
        "messages": (rec.get("messages") or [])[since:],
        "waiting": rec.get("waiting") or [],
        "questions": rec.get("questions") or {},
        "message": rec.get("message"),
    }
    if rec["status"] == "done":
        out["outputs"] = rec.get("outputs") or {}
        out["ended_by"] = rec.get("ended_by")
    if rec["status"] == "failed":
        out["error"] = rec.get("error")
    return out


def create_app(root: Path | str = ".", env: Env | None = None) -> FastAPI:
    env = env or Env(root)
    engine = Engine(env)
    app = FastAPI(title="nodeflow")
    tasks: set[asyncio.Task] = set()

    try:
        from nodeflow.cli import ensure_demo_db

        ensure_demo_db(env)
    except Exception:
        pass

    def spawn(coro) -> None:
        t = asyncio.create_task(coro)
        tasks.add(t)
        t.add_done_callback(tasks.discard)

    @app.get("/api/node-types")
    def node_types() -> list[dict]:
        out = [cls.describe() for cls in registry.all_types().values()]
        sub = registry.get("subflow")
        for alias, file in env.loader.aliases().items():
            d = sub.describe() if sub else {}
            try:
                child = env.loader.load(file)
                label, desc = child.label, child.description
            except PipelineError:
                label, desc = None, ""
            d.update(type=alias, label=texts(label), descriptions=texts(desc),
                     description=f"{pick_text(desc)} (subflow: {file})", category="등록된 subflow",
                     config={"params": {}}, alias_of=file)
            out.append(d)
        # 공통 노드: 노드 목록에서 기본 노드처럼 보이고, 버전을 골라 쓴다 (13-5)
        for c in env.loader.common_list():
            d = sub.describe() if sub else {}
            d.update(type=c["type"], label=c.get("label") or {"ko": c["name"]},
                     descriptions=c.get("description") or {}, description=pick_text(c.get("description")),
                     category="공통 노드", config={"version": c["latest"], "params": {}},
                     common=c["name"], versions=c["versions"], latest=c["latest"])
            d["config_help"] = {"version": "쓸 버전. 고정해 두면 공통 노드가 새 버전을 내도 이 화면은 바뀌지 않는다",
                                "params": "공통 노드의 params 덮어쓰기"}
            d["ui"] = {"color": "#7c2d12", "icon": "star"}
            out.append(d)
        return out

    @app.post("/api/node-ports")
    def ports(body: dict = Body(...)) -> dict:
        spec = NodeSpec(id=body.get("id") or "n", type=body["type"], config=body.get("config") or {})
        return node_ports(env, spec, body.get("params") or {})

    @app.get("/api/pipelines")
    def list_pipelines() -> list[dict]:
        return env.loader.list()

    # ------------------------------------------------------------ DB 연결 관리 (13-13)
    # 비밀번호는 화면으로 내보내지 않는다. 저장할 때 비워 두면 예전 비밀번호를 그대로 쓴다.
    @app.get("/api/connections")
    def list_connections() -> dict:
        conns = []
        for name in env.secrets.connection_names():
            try:
                conns.append(dbconn.public_view(name, env.secrets.raw_connection(name)))
            except dbconn.ConnError as e:
                conns.append({"name": name, "kind": "?", "error": str(e)})
        return {"kinds": dbconn.kinds_view(), "connections": conns}

    def _conn_body(body: dict) -> tuple[str, dict]:
        name = str(body.get("name") or "").strip()
        if not name or not re.fullmatch(r"[\w가-힣.\-]+", name):
            raise HTTPException(400, {"message": "연결 이름은 글자·숫자·_ - . 만 쓸 수 있습니다 (빈칸 없이)"})
        return name, body

    @app.put("/api/connections/{name}")
    def save_connection(name: str, body: dict = Body(...)) -> dict:
        name, body = _conn_body({**body, "name": name})
        old_name = body.get("old_name") or name
        if old_name != name and name in env.secrets.connection_names():
            raise HTTPException(400, {"message": f"'{name}' 이름의 연결이 이미 있습니다"})
        try:
            value = dbconn.merge_saved(body, env.secrets.raw_connection(old_name))
            dbconn.build_url(value, env.secrets.root)  # 모양 검사
        except dbconn.ConnError as e:
            raise HTTPException(400, {"message": str(e)})
        env.secrets.set_connection(name, value, old_name=old_name)
        connstatus.clear("db", old_name), connstatus.clear("db", name)
        return dbconn.public_view(name, value)

    @app.delete("/api/connections/{name}")
    def delete_connection(name: str) -> dict:
        if name not in env.secrets.connection_names():
            raise HTTPException(404, {"message": f"'{name}' 연결이 없습니다"})
        env.secrets.delete_connection(name)
        connstatus.clear("db", name)
        return {"deleted": name}

    @app.post("/api/connections/test")
    def test_connection(body: dict = Body(...)) -> dict:
        """저장 전 칸 값으로 시험한다. 비밀번호를 비워 두면 저장된 연결(old_name 또는 name)의 비밀번호를 쓴다."""
        stored = env.secrets.raw_connection(body.get("old_name") or body.get("name") or "")
        if body.get("kind") is None and stored is not None:
            value = stored  # 이름만 보낸 경우: 저장된 연결 그대로 시험
        else:
            try:
                value = dbconn.merge_saved(body, stored)
            except dbconn.ConnError as e:
                return {"ok": False, "steps": [{"step": "설정", "ok": False, "message": str(e)}],
                        "failed_step": "설정", "elapsed_ms": 0}
        return dbconn.test_connection(value, env.secrets.root)

    # ------------------------------------------------------------ MCP 연결 관리 (15-1)
    # 인증 값(token)은 화면으로 내보내지 않는다. 저장할 때 비워 두면 예전 값을 그대로 쓴다.
    @app.get("/api/mcp")
    def list_mcp() -> dict:
        out = []
        for name in env.secrets.mcp_names():
            try:
                out.append(mcpconn.public_view(name, env.secrets.raw_mcp(name)))
            except mcpconn.McpError as e:
                out.append({"name": name, "kind": "?", "error": str(e)})
        return {"connections": out, "auths": list(mcpconn.AUTHS)}

    @app.put("/api/mcp/{name}")
    def save_mcp(name: str, body: dict = Body(...)) -> dict:
        """저장하고 바로 연결 시험(initialize, tools/list)을 해 결과를 같이 돌려준다."""
        name, body = _conn_body({**body, "name": name})
        old_name = body.get("old_name") or name
        if old_name != name and name in env.secrets.mcp_names():
            raise HTTPException(400, {"message": f"'{name}' 이름의 MCP 연결이 이미 있습니다"})
        mock = body.get("mock")
        try:
            value = mcpconn.merge_saved({k: v for k, v in body.items() if k != "mock"}, env.secrets.raw_mcp(old_name))
            if value["kind"] == "mock":
                if old_name != name:  # 이름을 바꾸면 목업 파일도 따라간다
                    mcp_mock.rename(env.secrets.root, old_name, name)
                if mock is not None:
                    mcp_mock.save(env.secrets.root, name, mock)
                elif not mcp_mock.mock_path(env.secrets.root, name).exists():
                    mcp_mock.save(env.secrets.root, name, {"tools": []})
        except (mcpconn.McpError, mcp_mock.MockError) as e:
            raise HTTPException(400, {"message": str(e)})
        env.secrets.set_mcp(name, value, old_name=old_name)
        for n in {old_name, name}:
            mcpconn.clear_cache(n)
            connstatus.clear("mcp", n)
        test = mcpconn.test_connection(name, value, root=env.secrets.root)
        return {**mcpconn.public_view(name, value), "test": test}

    @app.delete("/api/mcp/{name}")
    def delete_mcp(name: str) -> dict:
        """연결만 지운다. 목업 파일(mcp_mocks/)은 남겨 두어 같은 이름으로 다시 만들면 그대로 쓴다."""
        if name not in env.secrets.mcp_names():
            raise HTTPException(404, {"message": f"'{name}' MCP 연결이 없습니다"})
        env.secrets.delete_mcp(name)
        mcpconn.clear_cache(name)
        connstatus.clear("mcp", name)
        return {"deleted": name}

    @app.get("/api/mcp/{name}/mock")
    def get_mock(name: str) -> dict:
        """목업 서버의 도구·예시 응답 (15-4). 파일이 없으면 빈 목업."""
        try:
            path = mcp_mock.mock_path(env.secrets.root, name)
            data = mcp_mock.load(env.secrets.root, name) if path.exists() else {"tools": []}
        except mcp_mock.MockError as e:
            raise HTTPException(400, {"message": str(e)})
        return {"name": name, "file": f"{mcp_mock.MOCK_DIR}/{name}.json", "exists": path.exists(), "mock": data}

    @app.post("/api/mcp/{name}/to-mock")
    def copy_to_mock(name: str) -> dict:
        """목업으로 복사 (15-4): 연결된 서버의 tools/list를 목업 모양으로 돌려준다. 저장은 화면에서 한다.
        같은 이름의 목업 파일이 이미 있으면 그 도구의 예시 응답·지연 시간은 남긴다."""
        try:
            tools = mcpconn.Client(name, env.secrets.mcp(name)).list_tools(refresh=True)
        except Exception as e:
            raise HTTPException(400, {"message": f"서버에서 도구 목록을 받지 못했습니다: {e}"})
        data = mcp_mock.from_tools(tools, f"'{name}' 서버에서 복사한 목업")
        try:
            old = {t["name"]: t for t in mcp_mock.load(env.secrets.root, name)["tools"]}
        except mcp_mock.MockError:
            old = {}
        for t in data["tools"]:
            prev = old.get(t["name"])
            if prev:
                t.update({k: prev[k] for k in ("responses", "default", "delay_ms") if k in prev})
        return {"name": name, "mock": data}

    @app.post("/api/mcp/test")
    def test_mcp(body: dict = Body(...)) -> dict:
        """저장 전 칸 값으로 시험한다. 인증 값을 비워 두면 저장된 연결의 값을 쓴다."""
        stored = env.secrets.raw_mcp(body.get("old_name") or body.get("name") or "")
        if body.get("kind") is None and stored is not None:
            value = stored
        else:
            try:
                value = mcpconn.merge_saved({k: v for k, v in body.items() if k != "mock"}, stored)
            except mcpconn.McpError as e:
                return {"ok": False, "steps": [{"step": "설정", "ok": False, "message": str(e)}],
                        "failed_step": "설정", "elapsed_ms": 0}
            if value["kind"] == "mock" and body.get("mock") is not None:
                value = {**value, "_mock_data": body["mock"]}  # 저장 전 시험: 화면에서 고친 도구로 본다
        return mcpconn.test_connection(str(body.get("name") or ""), value, root=env.secrets.root)

    @app.get("/api/mcp/{name}/tools")
    def mcp_tools(name: str, refresh: bool = False) -> dict:
        """도구 고르기 (15-1): 도구 이름·설명·inputSchema. 연결별로 10분 기억, refresh=true면 새로 받는다."""
        try:
            tools = mcpconn.Client(name, env.secrets.mcp(name)).list_tools(refresh=refresh)
        except Exception as e:
            raise HTTPException(400, {"message": str(e)})
        return {"connection": name, "tools": [
            {"name": t.get("name"), "title": t.get("title"), "description": t.get("description") or "",
             "inputSchema": t.get("inputSchema") or {}} for t in tools]}

    # ------------------------------------------------------------ LLM 연결 관리 (15-2)
    # API 키 값은 화면으로 내보내지 않는다. 저장할 때 비워 두면 예전 키를 그대로 쓴다.
    def _llm_value(body: dict, old: dict | None) -> tuple[dict, str | None]:
        name = str(body.get("name") or "")
        value = llmconn.check_value({**body, "api_key": (old or {}).get("api_key") or llmconn.key_name_for(name)})
        key_value = str(body.get("key_value") or "").strip() or None
        if key_value == llmconn.MASK:
            key_value = None
        return value, key_value

    @app.get("/api/llm")
    def list_llm() -> dict:
        keys = env.secrets.data.get("keys", {})
        return {"connections": [llmconn.public_view(n, env.secrets.raw_llm(n), keys) for n in env.secrets.llm_names()]}

    @app.put("/api/llm/{name}")
    def save_llm(name: str, body: dict = Body(...)) -> dict:
        name, body = _conn_body({**body, "name": name})
        if name == "fake":
            raise HTTPException(400, {"message": "'fake'는 연습용 가짜 LLM 이름이라 쓸 수 없습니다"})
        old_name = body.get("old_name") or name
        if old_name != name and name in env.secrets.llm_names():
            raise HTTPException(400, {"message": f"'{name}' 이름의 LLM 연결이 이미 있습니다"})
        try:
            value, key_value = _llm_value(body, env.secrets.raw_llm(old_name))
        except llmconn.LlmConnError as e:
            raise HTTPException(400, {"message": str(e)})
        env.secrets.set_llm(name, value, key_value, old_name=old_name)
        connstatus.clear("llm", old_name), connstatus.clear("llm", name)
        return llmconn.public_view(name, value, env.secrets.data.get("keys", {}))

    @app.delete("/api/llm/{name}")
    def delete_llm(name: str) -> dict:
        if name not in env.secrets.llm_names():
            raise HTTPException(404, {"message": f"'{name}' LLM 연결이 없습니다"})
        env.secrets.delete_llm(name)
        connstatus.clear("llm", name)
        return {"deleted": name}

    @app.post("/api/llm/test")
    def test_llm(body: dict = Body(...)) -> dict:
        old = env.secrets.raw_llm(body.get("old_name") or body.get("name") or "")
        try:
            value, key_value = _llm_value(body, old)
        except llmconn.LlmConnError as e:
            return {"ok": False, "steps": [{"step": "설정", "ok": False, "message": str(e)}], "failed_step": "설정",
                    "elapsed_ms": 0}
        if key_value is None and value.get("api_key"):
            key_value = env.secrets.data.get("keys", {}).get(value["api_key"])
        return llmconn.test_connection(value, key_value)

    # 연습용 가짜 MCP 서버를 Streamable HTTP로도 연다 (15-4). 연결 주소: http://127.0.0.1:8000/mock/mcp
    @app.post("/mock/mcp")
    async def mock_mcp(request: Request):
        from nodeflow.core import mcp_fake

        msg = await request.json()
        try:
            resp, sid = mcp_fake.SERVER.handle(msg, request.headers.get("mcp-session-id"), strict_session=True)
        except mcp_fake.SessionUnknown:
            return JSONResponse({"jsonrpc": "2.0", "error": {"code": -32001, "message": "세션이 없습니다"}}, 404)
        headers = {"Mcp-Session-Id": sid} if sid else {}
        if resp is None:
            return Response(status_code=202, headers=headers)
        return JSONResponse(resp, headers=headers)

    @app.get("/api/subflows")
    def list_subflows() -> dict:
        """왼쪽 서브플로우 탭 (13-12): 공통 노드와 내가 만든 파이프라인.

        reach: 그 파일 안에 (몇 층을 거쳐서라도) 들어 있는 파일 전부. 화면은 이것으로
        '지금 연 파일을 넣으면 순환이 생기는지'를 미리 알아 흐리게 보인다.
        """
        return {"common": [
            {**c, "file": env.loader.common_ref(c["name"]), "reach": reach_of(env, env.loader.common_ref(c["name"]))}
            for c in env.loader.common_list()
        ], "mine": [
            {**p, "reach": reach_of(env, p["file"])} for p in env.loader.list() if not p.get("error")
        ]}

    @app.get("/api/pipelines/{file:path}")
    def get_pipeline(file: str) -> dict:
        if ".." in Path(file).parts or Path(file).is_absolute():
            raise _err(PipelineError("pipelines 폴더 밖의 파일은 열 수 없습니다"))
        try:
            ref = env.loader.ref_of(env.loader.resolve(file))
            view = pipeline_view(env, env.loader.load(file), own_ref=ref)
        except PipelineError as e:
            raise _err(e, 404 if "찾을 수 없" in str(e) else 400)
        # 공통 노드의 버전 파일은 읽기만 한다: 고치면 새 버전으로 올린다
        return {"file": ref, "readonly": ref.startswith(COMMON_DIR + "/"), **view}

    def _draft_file(stem: str, taken: set[str]) -> str:
        stem = re.sub(r"[^\w가-힣\-]+", "_", stem).strip("_") or "subflow"
        existing = {p["file"] for p in env.loader.list()} | taken
        name, i = f"{stem}.json", 2
        while name in existing:
            name, i = f"{stem}_{i}.json", i + 1
        return name

    def materialize_drafts(p: Pipeline, own: str) -> list[str]:
        """빈 서브플로우 (13-12): pipeline이 비어 있는 subflow 노드마다 그 이름·설명·포트로 빈 파일을 만들고
        노드가 그 파일을 가리키게 한다. 만든 파일 이름 목록을 돌려준다."""
        created: list[str] = []
        for n in p.nodes:
            if n.type != "subflow" or n.config.get("pipeline"):
                continue
            title = pick_text(n.label) or n.id
            child = Pipeline(name=re.sub(r"\s+", "_", title), label=n.label or title, description=n.description or "",
                             inputs=n.config.get("inputs") or {}, outputs=n.config.get("outputs") or {})
            try:
                child.input_ports(), child.output_ports()
            except ValueError as e:
                raise PipelineError(f"빈 서브플로우 '{title}'의 포트가 잘못되었습니다", [str(e)]) from None
            ref = _draft_file(title, set(created) | {own})
            env.loader.save(ref, child)
            created.append(ref)
            n.config = {k: v for k, v in n.config.items() if k not in ("inputs", "outputs")} | {"pipeline": ref}
        return created

    @app.put("/api/pipelines/{file}")
    def save_pipeline(file: str, body: dict = Body(...)) -> dict:
        try:
            p = parse_pipeline(body, file)
            name = file if file.endswith(".json") else f"{file}.json"
            created = materialize_drafts(p, name)
            errs, _ = check_nesting(p, env, own_ref=name)
            if errs:  # 순환·깊이 초과는 저장부터 막는다 (13-2)
                raise PipelineError("저장하지 않았습니다: 파이프라인 안에 파이프라인이 도는 곳이 있습니다", errs)
            path = env.loader.save(file, p)
        except PipelineError as e:
            raise _err(e)
        return {"file": path.name, "created": created, **pipeline_view(env, p, own_ref=path.name)}

    @app.post("/api/validate")
    def validate(body: dict = Body(...), file: str | None = None) -> dict:
        try:
            p = parse_pipeline(body)
        except PipelineError as e:
            return {"report": {"ok": False, "errors": e.errors, "warnings": []}, "ports": {}}
        return pipeline_view(env, p, own_ref=file)

    # ---------------------------------------------------------------- 공통 노드

    @app.get("/api/common")
    def list_common() -> list[dict]:
        return env.loader.common_list()

    @app.post("/api/common")
    def publish_common(body: dict = Body(...)) -> dict:
        """파이프라인 파일을 공통 노드의 새 버전으로 올린다. body: {file, name, version?}"""
        try:
            p = env.loader.load(body["file"])
            graph, rep = build_graph(p, env, own_ref=body["file"])
            if graph is None:
                raise PipelineError("검사를 통과한 파이프라인만 공통 노드로 올릴 수 있습니다", rep.errors)
            ref = env.loader.publish_common(body.get("name") or p.name, p, body.get("version"))
        except KeyError as e:
            raise _err(PipelineError(f"{e.args[0]}를 적어야 합니다"))
        except PipelineError as e:
            raise _err(e)
        name = body.get("name") or p.name
        return {"file": ref, "type": f"common.{name}", "versions": env.loader.common_versions(name)}

    # ---------------------------------------------------------------- 실행

    @app.post("/api/runs")
    async def start_run(body: dict = Body(...)) -> dict:
        try:
            rec = engine.prepare(body["pipeline"], body.get("inputs") or {}, body.get("context"))
        except (PipelineError, KeyError) as e:
            raise _err(e)
        spawn(engine.execute_run(rec))
        return rec

    @app.post("/api/runs/{run_id}/resume")
    async def resume_run(run_id: str, body: dict = Body(...)) -> dict:
        try:
            rec, answers = engine.prepare_resume(run_id, body.get("answers"), body.get("context"))
        except (PipelineError, RunError) as e:
            raise _err(e)
        spawn(engine.execute_run(rec, answers))
        return rec

    @app.post("/api/call")
    async def call(body: dict = Body(...)) -> dict:
        """서버로 쓸 때의 입구 (13-4). 세션 대신 Run을 쓴다.

        처음: {"pipeline": "...", "inputs": {...}, "context": {"user_id": "u1"}}
              → 멈출 때(ask)까지 돌고 run_id를 돌려준다.
        다음: {"run_id": "...", "answer": "D-102"} (또는 "answers": {경로: 답})
              → 저장된 Run을 꺼내 멈춘 노드부터 이어 간다. 쿠키의 세션 ID와 같은 역할이다.
        """
        try:
            if body.get("run_id"):
                before = env.store.get(body["run_id"])
                since = len((before or {}).get("messages") or [])
                answers = body["answers"] if "answers" in body else body.get("answer")
                rec = await engine.resume(body["run_id"], answers, body.get("context"))
            else:
                if not body.get("pipeline"):
                    raise RunError("처음 부를 때는 pipeline을, 이어 갈 때는 run_id를 적어 주세요")
                since = 0
                rec = await engine.run(body["pipeline"], body.get("inputs") or {}, body.get("context"))
        except (PipelineError, RunError) as e:
            raise _err(e)
        return call_view(rec, since)

    @app.get("/api/runs")
    def runs() -> list[dict]:
        return env.store.list(200)

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        rec = env.store.get(run_id)
        if rec is None:
            raise HTTPException(404, {"message": f"Run '{run_id}'이 없습니다"})
        return {**rec, "logs": engine.logs(run_id)}

    # ---------------------------------------------------------------- AI에게 줄 안내 (13-8)

    @app.get("/api/guide", response_class=PlainTextResponse)
    def guide() -> str:
        from nodeflow.guide import build_guide

        return build_guide(env)

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    # 화면 파일(app.js, style.css)은 매번 새로 확인하게 한다: 고친 뒤 옛 파일이 섞여 보이는 일을 막는다.
    @app.middleware("http")
    async def no_cache_web(request, call_next):
        response = await call_next(request)
        if not request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    if WEB_DIR.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIR), name="web")
    return app
