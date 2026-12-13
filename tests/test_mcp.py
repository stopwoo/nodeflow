"""설계서 15-1: MCP 연결 관리, 도구 고르기, 입력 포트 자동 생성, 실행, 도구가 바뀌었을 때."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from nodeflow.core import mcp_fake, mcpconn
from nodeflow.core.pipeline import NodeSpec, parse_pipeline, build_graph
from nodeflow.server.app import create_app


@pytest.fixture(autouse=True)
def _fresh():
    mcpconn.clear_cache()
    mcp_fake.SERVER.reset()
    yield
    mcpconn.clear_cache()


def node(kit, **config):
    return kit.env.make_node(NodeSpec(id="m", type="mcp.call", config={"connection": "demo", **config}))


def pipe(nodes, edges, inputs=None, outputs=None, start=None):
    return {"name": "t", "version": "1.0", "start": start or nodes[0]["id"], "inputs": inputs or {},
            "outputs": outputs or {}, "nodes": nodes, "edges": edges}


# ---------------------------------------------------------------- 클라이언트·가짜 서버


def test_fake_connection_lists_tools():
    cl = mcpconn.Client("demo", {"kind": "fake"})
    names = [t["name"] for t in cl.list_tools()]
    assert {"list_devices", "save_stop_request", "echo", "fail"} <= set(names)


def test_streamable_http_against_mock_endpoint(kit):
    """진짜 Streamable HTTP 경로: 서버의 /mock/mcp 에 initialize → 세션 → tools/list → tools/call."""
    app = create_app(kit.env.root, env=kit.env)
    with TestClient(app) as tc:
        transport = httpx.MockTransport(lambda req: _relay(tc, req))
        cl = mcpconn.Client("mock", {"kind": "http", "url": "http://test/mock/mcp", "auth": "none"}, transport)
        assert "echo" in [t["name"] for t in cl.list_tools()]
        out = mcpconn.tool_outputs(cl.call_tool("echo", {"text": "ab", "times": 2}))
        assert out == {"result": "abab", "text": "abab", "is_error": False}
        # 서버가 세션을 잊으면 한 번 새로 연다
        mcp_fake.SERVER.sessions.clear()
        assert mcpconn.tool_outputs(cl.call_tool("echo", {"text": "x"}))["text"] == "x"


def _relay(tc: TestClient, req: httpx.Request) -> httpx.Response:
    r = tc.post(req.url.path, content=req.content, headers=dict(req.headers))
    return httpx.Response(r.status_code, headers=r.headers, content=r.content)


def test_sse_answer_is_read():
    body = 'event: message\ndata: {"jsonrpc":"2.0","id":7,"result":{"ok":1}}\n\n'
    assert mcpconn._from_sse(body, 7) == {"jsonrpc": "2.0", "id": 7, "result": {"ok": 1}}


def test_connection_test_steps():
    ok = mcpconn.test_connection("demo", {"kind": "fake"})
    assert ok["ok"] and [s["step"] for s in ok["steps"]] == ["설정", "initialize", "tools/list"]
    bad = mcpconn.test_connection("x", {"kind": "http", "url": "ftp://nope"})
    assert not bad["ok"] and bad["failed_step"] == "설정"
    down = mcpconn.test_connection("x", {"kind": "http", "url": "http://127.0.0.1:9/mcp"})
    assert not down["ok"] and down["failed_step"] == "initialize"


def test_token_is_masked_and_kept():
    v = mcpconn.merge_saved({"kind": "http", "url": "https://a/mcp", "auth": "bearer", "token": "tok-123456"}, None)
    assert mcpconn.public_view("a", v) == {"name": "a", "kind": "http", "url": "https://a/mcp", "auth": "bearer",
                                            "has_token": True}
    again = mcpconn.merge_saved({"kind": "http", "url": "https://a/mcp", "auth": "bearer", "token": ""}, v)
    assert again["token"] == "tok-123456"  # 비워 두면 예전 값
    with pytest.raises(mcpconn.McpError, match="header_name"):
        mcpconn.merge_saved({"kind": "http", "url": "https://a", "auth": "header", "token": "k"}, None)


# ---------------------------------------------------------------- 노드


def test_ports_come_from_input_schema(kit):
    n = node(kit, tool="list_devices")
    ports = n.input_ports()
    assert ports["user_id"].type == "string" and ports["user_id"].required
    assert not ports["kind"].required
    assert set(n.output_ports()) == {"result", "text", "is_error"}
    # 화면이 적어 둔 tool_schema가 있으면 그것을 쓴다 (서버가 꺼져 있어도 포트가 보인다)
    saved = node(kit, tool="x", tool_schema={"properties": {"n": {"type": "integer"}}, "required": ["n"]})
    assert saved.input_ports()["n"].type == "number"
    # 고정값(arguments)이 있으면 선이 없어도 된다
    fixed = node(kit, tool="list_devices", arguments={"user_id": "u1"})
    assert not fixed.input_ports()["user_id"].required and fixed.input_ports()["user_id"].default == "u1"


def test_validate_and_missing_required_input(kit):
    assert node(kit, tool="").validate() == ["tool(부를 도구)을 골라야 합니다"]
    assert "없습니다" in node(kit, connection="nope", tool="echo").validate()[0]
    p = parse_pipeline(pipe([{"id": "m", "type": "mcp.call", "config": {"connection": "demo", "tool": "list_devices"}}], []))
    _, rep = build_graph(p, kit.env)
    assert "'m.user_id': 꼭 필요한 입력인데 연결도 기본값도 없습니다" in rep.errors


def test_run_returns_result_text_and_logs(kit):
    kit.write("m.json", pipe(
        [{"id": "m", "type": "mcp.call", "config": {"connection": "demo", "tool": "list_devices"}}],
        [{"from": "$in.uid", "to": "m.user_id"}, {"from": "m.result", "to": "$out.r"}, {"from": "m.is_error", "to": "$out.e"}],
        inputs={"uid": "string"}, outputs={"r": "any", "e": "bool"}))
    rec = kit.run("m.json", {"uid": "u1"})
    assert rec["status"] == "done"
    assert rec["outputs"]["r"]["count"] == 2 and rec["outputs"]["e"] is False
    log = [e for e in kit.logs(rec["run_id"]) if e["node_id"] == "m"][0]
    assert log["mcp_server"] == "demo" and log["mcp_tool"] == "list_devices"


def test_tool_error_fails_with_server_and_tool_name(kit):
    kit.write("f.json", pipe(
        [{"id": "m", "type": "mcp.call", "config": {"connection": "demo", "tool": "fail", "arguments": {"message": "boom"}}}],
        [{"from": "m.text", "to": "$out.t"}], outputs={"t": "string"}))
    rec = kit.run("f.json")
    assert rec["status"] == "failed"
    assert "demo" in rec["message"] and "fail" in rec["message"] and "boom" in rec["message"]
    # fail_on_error를 끄면 is_error=true로 넘어간다
    kit.write("g.json", pipe(
        [{"id": "m", "type": "mcp.call", "config": {"connection": "demo", "tool": "fail", "fail_on_error": False}}],
        [{"from": "m.is_error", "to": "$out.e"}], outputs={"e": "bool"}))
    assert kit.run("g.json")["outputs"] == {"e": True}


def test_warns_when_tool_disappears_or_schema_changes(kit):
    gone = node(kit, tool="old_tool", tool_schema={"properties": {}})
    assert "없습니다" in gone.warnings()[0]
    schema = next(t for t in mcp_fake.TOOLS if t["name"] == "echo")["inputSchema"]
    same = node(kit, tool="echo", tool_schema=schema)
    assert same.warnings() == []
    changed = node(kit, tool="echo", tool_schema={"properties": {"text": {"type": "number"}}})
    assert "바뀌었습니다" in changed.warnings()[0]


def test_tool_list_is_cached(kit, monkeypatch):
    calls = []
    real = mcp_fake.SERVER.handle

    def spy(msg, session=None, strict_session=False):
        calls.append(msg.get("method"))
        return real(msg, session, strict_session)

    monkeypatch.setattr(mcp_fake.SERVER, "handle", spy)
    cl = mcpconn.Client("demo", {"kind": "fake"})
    cl.list_tools()
    cl.list_tools()
    assert calls.count("tools/list") == 1 and calls.count("initialize") == 1  # 목록·세션 다시 쓰기
    cl.list_tools(refresh=True)
    assert calls.count("tools/list") == 2


# ---------------------------------------------------------------- 서버 API


def test_api_save_test_and_tools(kit):
    app = create_app(kit.env.root, env=kit.env)
    with TestClient(app) as tc:
        assert [c["name"] for c in tc.get("/api/mcp").json()["connections"]] == ["demo"]
        r = tc.put("/api/mcp/practice", json={"kind": "fake"})
        assert r.status_code == 200 and r.json()["test"]["ok"]  # 저장하면 바로 연결 시험
        tools = tc.get("/api/mcp/practice/tools").json()["tools"]
        echo = next(t for t in tools if t["name"] == "echo")
        assert echo["description"] and echo["inputSchema"]["required"] == ["text"]
        r = tc.put("/api/mcp/remote", json={"kind": "http", "url": "https://x.example/mcp", "auth": "bearer", "token": "abcdef-123"})
        assert r.status_code == 200 and "token" not in r.json() and r.json()["has_token"]
        assert kit.env.secrets.raw_mcp("remote")["token"] == "abcdef-123"
        assert "abcdef-123" in kit.env.secrets.values()  # 로그에서 가려진다
        ports = tc.post("/api/node-ports", json={"type": "mcp.call", "config": {"connection": "practice", "tool": "echo"}}).json()
        assert set(ports["inputs"]) == {"text", "times"}
        assert tc.delete("/api/mcp/remote").status_code == 200
