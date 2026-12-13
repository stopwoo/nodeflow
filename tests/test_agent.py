"""설계서 15-3: 에이전트 노드. 고른 도구만 쓰고, 반복 상한에서 멈추며, 부른 도구 순서가 실행 기록에 남는다."""

from __future__ import annotations

import pytest

from nodeflow.core import mcp_fake, mcpconn
from nodeflow.core.pipeline import NodeSpec

FAKE = "functions.fake_llm:"
GOAL = "사용자의 저장 장치를 찾아 사용 중지 신청을 저장한다"


@pytest.fixture(autouse=True)
def _fresh():
    mcpconn.clear_cache()
    mcp_fake.SERVER.reset()
    yield


def agent_pipe(**config):
    cfg = {"goal": GOAL, "connection": "demo", "tools": ["list_devices", "save_stop_request"],
           "provider": "fake", "fake": FAKE + "agent", **config}
    return {"name": "a", "version": "1.0", "start": "ag", "inputs": {"text": "string"},
            "outputs": {"answer": "string", "steps": "list"},
            "nodes": [{"id": "ag", "type": "ai.agent", "config": cfg}],
            "edges": [{"from": "$in.text", "to": "ag.text"}, {"from": "ag.text", "to": "$out.answer"},
                      {"from": "ag.steps", "to": "$out.steps"}]}


ASK = "u1의 USB 메모리를 사용 중지해 주세요. 노후 장비 교체로 더 이상 쓰지 않습니다"


def test_agent_reaches_goal_and_logs_steps(kit):
    kit.write("a.json", agent_pipe())
    rec = kit.run("a.json", {"text": ASK})
    assert rec["status"] == "done", rec.get("message")
    assert [s["tool"] for s in rec["outputs"]["steps"]] == ["list_devices", "save_stop_request"]
    assert "SR-0001" in rec["outputs"]["answer"]
    log = [e for e in kit.logs(rec["run_id"]) if e["node_id"] == "ag"][-1]
    assert [s["tool"] for s in log["agent_steps"]] == ["list_devices", "save_stop_request"]
    assert log["agent_steps"][1]["arguments"]["device_id"] == "D-101" and log["llm_calls"] == 3


def test_tools_outside_the_list_are_refused(kit):
    kit.write("a.json", agent_pipe(fake_rogue=True))
    rec = kit.run("a.json", {"text": ASK})
    assert rec["status"] == "done"
    first = rec["outputs"]["steps"][0]
    assert first["tool"] == "cancel_request" and first["status"] == "막힘"
    assert "cancel_request" not in [c["tool"] for c in mcp_fake.SERVER.calls]  # 서버까지 가지 않았다


def test_stops_at_max_steps_with_partial_record(kit):
    kit.write("a.json", agent_pipe(tools=["echo"], fake=FAKE + "agent_forever", max_steps=3))
    rec = kit.run("a.json", {"text": "x"})
    assert rec["status"] == "failed"
    assert "최대 반복 횟수 3회" in rec["message"] and "echo(ok)" in rec["message"]
    log = [e for e in kit.logs(rec["run_id"]) if e["node_id"] == "ag"][-1]
    assert len(log["agent_steps"]) == 3 and log.get("attempts") is None  # 노드 재시도 없음


def test_confirm_tool_pauses_and_resumes(kit):
    kit.write("a.json", agent_pipe(confirm_tools=["save_stop_request"]))
    rec = kit.run("a.json", {"text": ASK})
    assert rec["status"] == "waiting"
    q = rec["questions"]["ag"]
    assert q["answer_type"] == "yesno" and "save_stop_request" in q["message"] and "D-101" in q["message"]
    assert [c["tool"] for c in mcp_fake.SERVER.calls] == ["list_devices"]  # 확인 전에는 저장하지 않는다
    done = kit.resume(rec["run_id"], {"ag": "예"})
    assert done["status"] == "done", done.get("message")
    assert [s["tool"] for s in done["outputs"]["steps"]] == ["list_devices", "save_stop_request"]
    assert mcp_fake.SERVER.requests  # 저장됨


def test_confirm_refused_is_told_to_llm(kit):
    kit.write("a.json", agent_pipe(confirm_tools=["save_stop_request"]))
    rec = kit.run("a.json", {"text": ASK})
    done = kit.resume(rec["run_id"], {"ag": "아니오"})
    assert done["status"] == "done"
    assert done["outputs"]["steps"][-1]["status"] == "거절됨" and not mcp_fake.SERVER.requests


def test_validation(kit):
    n = kit.env.make_node(NodeSpec(id="ag", type="ai.agent", config={
        "provider": "fake", "fake": FAKE + "agent", "goal": "", "tools": ["echo"], "confirm_tools": ["nope"], "max_steps": 99}))
    errs = " / ".join(n.validate())
    assert "goal" in errs and "confirm_tools" in errs and "max_steps" in errs
    ok = kit.env.make_node(NodeSpec(id="ag", type="ai.agent", config={
        "provider": "fake", "fake": FAKE + "agent", "goal": "g", "tools": ["echo", "gone"]}))
    assert ok.validate() == []
    assert any("gone" in w for w in ok.warnings())
