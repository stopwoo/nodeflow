"""설계서 15-5: 연결 안 된 노드 표시 (비연결 / 일부 비연결), 1분 기억, 실행 전 검사에서 막기."""

from __future__ import annotations

import pytest

from nodeflow.core import connstatus, mcp_fake, mcp_mock, mcpconn
from nodeflow.core.pipeline import NodeSpec, build_graph, parse_pipeline

DOWN = {"kind": "http", "url": "http://127.0.0.1:9/mcp", "auth": "none"}  # 아무도 듣지 않는 포트


@pytest.fixture(autouse=True)
def _fresh():
    mcpconn.clear_cache()
    connstatus.clear()
    mcp_fake.SERVER.reset()
    yield
    mcpconn.clear_cache()
    connstatus.clear()


def one(node_type, config):
    """노드 하나짜리 파이프라인. 필수 입력 text는 $in.q에서 받는다."""
    return parse_pipeline({"name": "t", "version": "1.0", "start": "n", "inputs": {"q": "string"}, "outputs": {},
                           "nodes": [{"id": "n", "type": node_type, "config": config}],
                           "edges": [{"from": "$in.q", "to": "n.text"}] if node_type in ("ai.agent", "llm") else []})


def test_mcp_node_offline_blocks_run(kit):
    kit.env.secrets.data["mcp"]["down"] = DOWN
    graph, rep = build_graph(one("mcp.call", {"connection": "down", "tool": "echo"}), kit.env)
    assert graph is None
    st = rep.conn["n"]
    assert st["state"] == "off" and st["reason"] == connstatus.REASON_DOWN
    assert any("비연결" in e for e in rep.errors)
    assert rep.to_dict()["conn"]["n"]["items"][0]["name"] == "down"


def test_reasons_name_missing_auth_mock_file(kit, monkeypatch):
    graph, rep = build_graph(one("mcp.call", {"connection": "nothere", "tool": "echo"}), kit.env)
    assert rep.conn["n"]["reason"] == connstatus.REASON_NO_NAME
    assert sum("nothere" in e for e in rep.errors) == 1  # 같은 말을 두 번 하지 않는다

    kit.env.secrets.data["mcp"]["nofile"] = {"kind": "mock"}
    assert connstatus.check(kit.env, "mcp", "nofile")["reason"] == connstatus.REASON_MOCK

    kit.env.secrets.data["mcp"]["locked"] = {"kind": "http", "url": "https://x/mcp", "auth": "bearer", "token": "t"}

    def deny(self, refresh=False, timeout=5):
        raise mcpconn.McpError(f"MCP 서버 '{self.name}'가 인증을 거부했습니다 (HTTP 401)")

    monkeypatch.setattr(mcpconn.Client, "list_tools", deny)
    assert connstatus.check(kit.env, "mcp", "locked")["reason"] == connstatus.REASON_AUTH


def test_connected_nodes_have_no_mark(kit):
    graph, rep = build_graph(one("mcp.call", {"connection": "demo", "tool": "echo", "arguments": {"text": "hi"}}), kit.env)
    assert graph is not None and rep.conn == {}
    graph, rep = build_graph(one("db.read", {"connection": "demo", "sql": "SELECT 1 AS one"}), kit.env)
    assert graph is not None and rep.conn == {}


def test_llm_and_db_offline(kit):
    kit.env.secrets.data["llm"]["local"] = {"base_url": "http://127.0.0.1:9/v1", "model": "m"}
    graph, rep = build_graph(one("llm", {"provider": "local", "prompt": "{text}"}), kit.env)
    assert graph is None and rep.conn["n"]["state"] == "off" and rep.conn["n"]["items"][0]["kind"] == "llm"
    kit.env.secrets.data["connections"]["pg"] = {"kind": "postgresql", "host": "127.0.0.1", "port": 9,
                                                 "database": "x", "user": "u", "password": "p"}
    graph, rep = build_graph(one("db.read", {"connection": "pg", "sql": "SELECT 1"}), kit.env)
    assert graph is None and rep.conn["n"]["state"] == "off"


def test_agent_partly_offline_warns_but_runs(kit):
    kit.env.secrets.data["mcp"]["down"] = DOWN
    cfg = {"provider": "fake", "fake": "functions.fake_llm:agent", "goal": "g", "connection": "demo",
           "tools": ["list_devices", "down/echo"]}
    graph, rep = build_graph(one("ai.agent", cfg), kit.env)
    st = rep.conn["n"]
    assert graph is not None  # 일부 비연결은 경고만
    assert st["state"] == "partial" and st["tools"] == ["down/echo"]
    assert any("일부 비연결" in w and "down/echo" in w for w in rep.warnings)
    node = kit.env.make_node(NodeSpec(id="a", type="ai.agent", config=cfg))
    spec, route, down = node._tools_spec()
    assert [s["function"]["name"] for s in spec] == ["list_devices"] and down == ["down/echo"]
    # 고른 MCP 연결이 모두 안 되면 비연결
    graph, rep = build_graph(one("ai.agent", {**cfg, "tools": ["down/echo"]}), kit.env)
    assert graph is None and rep.conn["n"]["state"] == "off"


def test_agent_tools_from_two_connections(kit):
    """에이전트는 여러 MCP 연결의 도구를 쓸 수 있다: '연결/도구'. 이름이 겹치면 뒤의 것에 _2."""
    mcp_mock.save(kit.env.secrets.root, "hr", {"tools": [
        {"name": "echo", "responses": [], "default": {"result": "hr-echo"}},
        {"name": "get_user", "default": {"result": {"name": "목업"}}}]})
    kit.env.secrets.data["mcp"]["hr"] = {"kind": "mock"}
    node = kit.env.make_node(NodeSpec(id="a", type="ai.agent", config={
        "provider": "fake", "fake": "functions.fake_llm:agent", "goal": "g", "connection": "demo",
        "tools": ["echo", "hr/echo", "hr/get_user"]}))
    spec, route, down = node._tools_spec()
    assert list(route) == ["echo", "echo_2", "get_user"]
    assert route["echo_2"] == ("hr", "echo", "hr/echo") and down == []
    assert [c["name"] for c in node.connections()] == ["demo", "hr"]


def test_status_is_remembered_for_a_minute(kit, monkeypatch):
    calls = []
    real = mcpconn.Client.list_tools

    def counting(self, refresh=False, timeout=5):
        if refresh:  # 연결 상태 검사는 새로 받는다 (노드 warnings는 기억한 도구 목록을 씀)
            calls.append(self.name)
        return real(self, refresh, timeout)

    monkeypatch.setattr(mcpconn.Client, "list_tools", counting)
    p = parse_pipeline({"name": "t", "version": "1.0", "start": "a", "inputs": {}, "outputs": {}, "edges": [],
                        "nodes": [{"id": x, "type": "mcp.call", "config": {"connection": "demo", "tool": "echo", "arguments": {"text": "hi"}}}
                                  for x in ("a", "b", "c")]})
    build_graph(p, kit.env)
    status_calls = len(calls)
    build_graph(p, kit.env)
    assert status_calls == 1  # 노드 3개, 연결 하나 → 서버는 한 번만
    assert len(calls) == status_calls  # 두 번째 검사는 기억한 결과를 쓴다
    connstatus.clear("mcp", "demo")  # 연결 설정을 저장하면 지운다
    build_graph(p, kit.env)
    assert len(calls) > status_calls
