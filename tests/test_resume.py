"""멈추고 이어 가기, 새 버전으로 갈아타기, 예시 파이프라인, 로그."""

import json

import pytest

from nodeflow.core.engine import RunError
from nodeflow.core.pipeline import PipelineError


def test_example_pipeline_end_to_end(kit):
    rec = kit.run("storage_stop_request", {"user_id": "u1"})
    assert rec["status"] == "waiting" and rec["current_node"] == "pick_device"
    assert [c["value"] for c in rec["questions"]["pick_device"]["choices"]] == ["D-101", "D-102"]

    rec = kit.resume(rec["run_id"], {"pick_device": "D-102"})
    assert rec["waiting"] == ["reason_loop/ask_reason"]
    assert "외장 SSD 1TB" in rec["message"]

    rec = kit.resume(rec["run_id"], "몰라")  # 부족한 사유 → 다시 묻는다
    assert rec["status"] == "waiting" and "2/3" in rec["message"] and "10자" in rec["message"]

    rec = kit.resume(rec["run_id"], "노후 장비 교체로 더 이상 사용하지 않아 반납합니다")
    assert rec["status"] == "done"
    assert rec["outputs"]["request_no"].startswith("REQ-")
    assert [a["role"] for a in rec["outputs"]["approvers"]] == ["팀장", "허가부서"]

    # 로그에 모든 노드가 남는다
    seen = {e["node_id"] for e in kit.logs(rec["run_id"])}
    for nid in ("get_user", "list_devices", "pick_device", "reason_loop", "reason_loop/ask_reason",
                "reason_loop/check_reason", "approval", "approval/line", "save_request"):
        assert nid in seen, nid
    llm = [e for e in kit.logs(rec["run_id"]) if e["node_type"] == "llm"]
    assert llm and llm[0]["llm_model"].startswith("fake:") and llm[0]["prompt_version"] == "reason-v1"

    # DB에 실제로 저장됐다
    from sqlalchemy import text

    from nodeflow.nodes.db import get_engine

    with get_engine(kit.env.secrets.connection("demo")).connect() as c:
        row = c.execute(text("SELECT device_id, reason, approvers FROM requests")).one()
    assert row[0] == "D-102" and "반납" in row[1] and len(json.loads(row[2])) == 2


def test_reason_loop_gives_up_after_three(kit):
    rec = kit.run("storage_stop_request", {"user_id": "u1"})
    rec = kit.resume(rec["run_id"], "D-101")
    for _ in range(3):
        rec = kit.resume(rec["run_id"], "그냥")
    assert rec["status"] == "failed" and "3번" in rec["message"]


def test_state_is_saved_while_waiting(kit):
    rec = kit.run("storage_stop_request", {"user_id": "u1"})
    stored = kit.env.store.get(rec["run_id"])
    assert stored["status"] == "waiting"
    assert stored["state"]["values"]["get_user.row"]["name"] == "홍길동"
    assert stored["state"]["ask_count"] == {"pick_device": 1}


def test_wrong_answer_target_is_refused(kit):
    rec = kit.run("storage_stop_request", {"user_id": "u1"})
    with pytest.raises(RunError):
        kit.resume(rec["run_id"], {"save_request": "x"})
    done = kit.run("add_three", {"a": 1, "b": 1, "c": 1, "d": 1})
    with pytest.raises(RunError):
        kit.resume(done["run_id"], "x")


def test_resume_switches_to_new_version(kit):
    rec = kit.run("storage_stop_request", {"user_id": "u1"})
    rec = kit.resume(rec["run_id"], "D-101")
    assert rec["status"] == "waiting"

    # 기다리는 동안 파이프라인이 1.1로 바뀜: 저장 전에 상태를 'submitted' 대신 'draft'로 저장하는 노드로 교체
    path = kit.pipelines / "storage_stop_request.json"
    p = json.loads(path.read_text(encoding="utf-8"))
    p["version"] = "1.1"
    for n in p["nodes"]:
        if n["id"] == "save_request":
            n["config"]["sql"] = n["config"]["sql"].replace("'submitted'", "'draft'")
    p["nodes"].append({"id": "stamp", "type": "const", "config": {"value": "v1.1", "type": "string"}})
    p["outputs"]["stamp"] = "string"
    p["edges"].append({"from": "stamp.value", "to": "$out.stamp"})
    path.write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")

    rec = kit.resume(rec["run_id"], "프로젝트 종료로 더 이상 사용하지 않습니다")
    assert rec["status"] == "done" and rec["version"] == "1.1"
    assert rec["outputs"]["stamp"] == "v1.1"
    assert any(h["event"] == "version_change" and h["to"] == "1.1" for h in rec["history"])
    from sqlalchemy import text

    from nodeflow.nodes.db import get_engine

    with get_engine(kit.env.secrets.connection("demo")).connect() as c:
        assert c.execute(text("SELECT status FROM requests")).scalar() == "draft"


def test_broken_new_version_keeps_run_waiting(kit):
    rec = kit.run("storage_stop_request", {"user_id": "u1"})
    path = kit.pipelines / "storage_stop_request.json"
    p = json.loads(path.read_text(encoding="utf-8"))
    p["version"] = "2.0"
    p["edges"].append({"from": "ghost.x", "to": "save_request.reason"})
    path.write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(PipelineError):
        kit.resume(rec["run_id"], "D-101")
    assert kit.env.store.get(rec["run_id"])["status"] == "waiting"


def test_secrets_are_not_logged(kit):
    name = kit.write("leak.json", {
        "name": "leak", "inputs": {"x": "string"}, "outputs": {"y": "any"}, "start": "c",
        "nodes": [{"id": "c", "type": "code", "config": {"function": "functions.demo:shout",
                                                        "inputs": {"text": "string"}, "outputs": {"text": "string"}}}],
        "edges": [{"from": "$in.x", "to": "c.text"}, {"from": "c.text", "to": "$out.y"}],
    })
    rec = kit.run(name, {"x": "key=super-secret-value-123"})
    raw = (kit.env.logs_dir / f"{rec['run_id']}.jsonl").read_text(encoding="utf-8")
    assert "super-secret-value-123" not in raw and "***" in raw
