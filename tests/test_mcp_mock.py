"""설계서 15-4: MCP 목업 서버 (mcp_mocks/<이름>.json), 목업으로 복사, 바꿔 끼우기."""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from nodeflow.core import connstatus, mcp_fake, mcp_mock, mcpconn
from nodeflow.server.app import create_app

MOCK = {
    "description": "인사 시스템 목업",
    "tools": [
        {"name": "get_user", "description": "사용자 정보",
         "inputSchema": {"type": "object", "properties": {"user_id": {"type": "string"}}, "required": ["user_id"]},
         "responses": [
             {"when": {"user_id": "u1"}, "result": {"name": "홍길동", "dept": "생산기술팀"}},
             {"when": {"user_id": "x"}, "result": "없는 사용자입니다", "is_error": True},
             {"when": {"user_id": "*"}, "result": {"name": "아무개"}},
         ],
         "default": {"result": {"name": "(입력 없음)"}}},
        {"name": "slow", "description": "느린 도구", "delay_ms": 120,
         "inputSchema": {"type": "object", "properties": {"n": {"type": "integer"}}},
         "responses": [{"when": {"n": "3"}, "result": {"three": True}}], "default": {"result": "기본"}},
    ],
}


@pytest.fixture(autouse=True)
def _fresh():
    mcpconn.clear_cache()
    connstatus.clear()
    mcp_fake.SERVER.reset()
    yield
    mcpconn.clear_cache()
    connstatus.clear()


def mock_conn(kit, name="crm", data=MOCK):
    mcp_mock.save(kit.env.secrets.root, name, data)
    kit.env.secrets.data["mcp"][name] = {"kind": "mock"}
    return name


def test_mock_file_and_check(kit):
    p = mcp_mock.save(kit.env.secrets.root, "crm", MOCK)
    assert p == kit.env.secrets.root / "mcp_mocks" / "crm.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    assert [t["name"] for t in data["tools"]] == ["get_user", "slow"]
    with pytest.raises(mcp_mock.MockError, match="영문"):
        mcp_mock.check({"tools": [{"name": "한글 이름"}]})
    with pytest.raises(mcp_mock.MockError, match="두 번"):
        mcp_mock.check({"tools": [{"name": "a"}, {"name": "a"}]})
    with pytest.raises(mcp_mock.MockError, match="형식"):
        mcp_mock.check({"tools": [{"name": "a", "inputSchema": {"properties": {"x": {"type": "date"}}}}]})


def test_mock_server_answers_like_mcp(kit):
    mock_conn(kit)
    cl = mcpconn.Client("crm", kit.env.secrets.mcp("crm"))
    tools = cl.list_tools()
    assert [t["name"] for t in tools] == ["get_user", "slow"]
    assert "responses" not in tools[0]  # 예시 응답은 서버 밖으로 보이지 않는다
    out = lambda name, args: mcpconn.tool_outputs(cl.call_tool(name, args))  # noqa: E731
    assert out("get_user", {"user_id": "u1"})["result"] == {"name": "홍길동", "dept": "생산기술팀"}
    bad = out("get_user", {"user_id": "x"})
    assert bad["is_error"] and bad["text"] == "없는 사용자입니다"
    assert out("get_user", {"user_id": "u9"})["result"] == {"name": "아무개"}  # '*' 줄
    assert out("get_user", {})["result"] == {"name": "(입력 없음)"}  # 기본 응답
    assert out("slow", {"n": 3})["result"] == {"three": True}  # 폼의 "3"과 숫자 3은 같다
    t0 = time.monotonic()
    assert out("slow", {"n": 1})["result"] == "기본"
    assert time.monotonic() - t0 >= 0.1  # 지연 시간
    assert out("nope", {})["is_error"]


def test_mcp_node_runs_on_mock_and_swaps_to_real(kit):
    """같은 연결 이름을 목업 ↔ 실제(여기서는 가짜) 서버로 바꿔도 파이프라인은 그대로 돈다."""
    mock_conn(kit, "hr")
    p = {"name": "t", "version": "1.0", "start": "u", "inputs": {"uid": "string"}, "outputs": {"name": "any"},
         "nodes": [{"id": "u", "type": "mcp.call", "config": {"connection": "hr", "tool": "get_user"}}],
         "edges": [{"from": "$in.uid", "to": "u.user_id"}, {"from": "u.result.name", "to": "$out.name"}]}
    kit.write("t.json", p)
    rec = kit.run("t.json", {"uid": "u1"})
    assert rec["status"] == "done" and rec["outputs"]["name"] == "홍길동"
    kit.env.secrets.data["mcp"]["hr"] = {"kind": "fake"}  # 실제 서버로 바꿔 끼우기 (여기서는 내장 가짜 서버)
    mcpconn.clear_cache(), connstatus.clear()
    rec = kit.run("t.json", {"uid": "u1"})
    assert rec["status"] == "done" and rec["outputs"]["name"] == "홍길동"
    assert mcp_fake.SERVER.calls[-1]["tool"] == "get_user"


def test_mock_api_save_test_copy(kit):
    app = create_app(kit.env.root, env=kit.env)
    with TestClient(app) as tc:
        # 가짜 서버·목업 서버를 저장하고 연결 시험: 오류 없이 도구 목록이 나온다 (15-6 첫 줄)
        r = tc.put("/api/mcp/demo2", json={"kind": "fake"}).json()
        assert r["test"]["ok"] and "echo" in r["test"]["tools"]
        r = tc.put("/api/mcp/crm", json={"kind": "mock", "mock": MOCK}).json()
        assert r["kind"] == "mock" and r["test"]["ok"] and r["test"]["tools"] == ["get_user", "slow"]
        assert (kit.env.secrets.root / "mcp_mocks" / "crm.json").exists()
        got = tc.get("/api/mcp/crm/mock").json()
        assert got["exists"] and got["mock"]["tools"][0]["responses"][0]["when"] == {"user_id": "u1"}
        # 저장 전 시험은 화면에서 고친 도구로 본다
        t = tc.post("/api/mcp/test", json={"name": "crm", "kind": "mock", "mock": {"tools": [{"name": "only"}]}}).json()
        assert t["ok"] and t["tools"] == ["only"]
        bad = tc.put("/api/mcp/crm", json={"kind": "mock", "mock": {"tools": [{"name": "나쁜 이름"}]}})
        assert bad.status_code == 400
        # 목업으로 복사: 실제 서버(여기서는 demo)의 도구 목록을 그대로 가져온다
        cp = tc.post("/api/mcp/demo/to-mock").json()
        names = [x["name"] for x in cp["mock"]["tools"]]
        assert "save_stop_request" in names
        src = next(x for x in cp["mock"]["tools"] if x["name"] == "list_devices")
        assert src["inputSchema"]["required"] == ["user_id"] and src["responses"] == []
        # 복사한 것을 같은 이름으로 목업 저장 → 실제 서버 설정(url)은 남는다
        tc.put("/api/mcp/real", json={"kind": "http", "url": "http://127.0.0.1:9/mcp", "auth": "none"})
        r = tc.put("/api/mcp/real", json={"kind": "mock", "url": "http://127.0.0.1:9/mcp", "mock": cp["mock"]}).json()
        assert r["kind"] == "mock" and r["url"] == "http://127.0.0.1:9/mcp" and r["test"]["ok"]
        listed = {c["name"]: c["kind"] for c in tc.get("/api/mcp").json()["connections"]}
        assert listed["real"] == "mock" and listed["crm"] == "mock"
