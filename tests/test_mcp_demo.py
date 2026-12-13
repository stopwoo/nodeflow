"""설계서 15-4: "질문 → MCP 조회 → 질문 → AI 판정 → MCP 저장 → 결재선" 예시가 가짜 MCP 서버로 끝까지 돈다."""

from __future__ import annotations

import pytest

from nodeflow.core import mcp_fake, mcpconn
from nodeflow.core.pipeline import build_graph


@pytest.fixture(autouse=True)
def _fresh():
    mcpconn.clear_cache()
    mcp_fake.SERVER.reset()
    yield


def test_example_passes_validation(kit):
    graph, rep = build_graph(kit.env.loader.load("mcp_demo.json"), kit.env, own_ref="mcp_demo.json")
    assert graph is not None, rep.errors
    assert rep.warnings == []


def test_example_runs_end_to_end(kit):
    rec = kit.run("mcp_demo.json", {"user_id": "u1"})
    assert rec["status"] == "waiting" and "홍길동" in rec["questions"]["ask_kind"]["message"]
    rec = kit.resume(rec["run_id"], {"ask_kind": "usb"})
    choices = rec["questions"]["pick"]["choices"]
    assert [c["value"] for c in choices] == ["D-101"]  # MCP 조회가 USB만 걸렀다
    rec = kit.resume(rec["run_id"], {"pick": "D-101"})
    assert "USB 메모리" in rec["questions"]["ask_reason"]["message"]
    rec = kit.resume(rec["run_id"], {"ask_reason": "노후 장비 교체로 더 이상 쓰지 않습니다"})
    assert rec["status"] == "done", rec.get("message")
    assert rec["outputs"]["request_no"] == "SR-0001"
    assert [a["role"] for a in rec["outputs"]["approvers"]] == ["팀장", "허가부서"]
    saved = mcp_fake.SERVER.requests["SR-0001"]
    assert saved["device_id"] == "D-101" and saved["reason"].startswith("노후")
    tools = [c["tool"] for c in mcp_fake.SERVER.calls]
    assert tools == ["get_user", "list_devices", "save_stop_request"]
    judge = [e for e in kit.logs(rec["run_id"]) if e["node_id"] == "judge"][-1]
    assert judge["route"] == "OK" and judge["template"] == "judge"


def test_example_stops_when_reason_is_too_vague(kit):
    rec = kit.run("mcp_demo.json", {"user_id": "u1"})
    rec = kit.resume(rec["run_id"], {"ask_kind": "hdd"})
    rec = kit.resume(rec["run_id"], {"pick": "D-102"})
    rec = kit.resume(rec["run_id"], {"ask_reason": "그냥"})
    assert rec["status"] == "done" and rec["ended_by"] == "not_enough"
    assert "사유가 충분하지 않아" in rec["message"]
    assert not mcp_fake.SERVER.requests  # 저장하지 않았다
