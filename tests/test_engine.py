"""엔진: 순서, 갈림길, subflow, 동시 실행, 안전장치(loop 상한, ask 3회, timeout, 재시도)."""

import time


def test_stage1_three_adds(kit):
    rec = kit.run("add_three", {"a": 1, "b": 2, "c": 3, "d": 4})
    assert rec["status"] == "done" and rec["outputs"] == {"sum": 10}


def test_inputs_are_coerced_from_text(kit):
    assert kit.run("add_three", {"a": "1", "b": "2.5", "c": "0", "d": "0"})["outputs"] == {"sum": 3.5}


def test_branch_runs_only_chosen_path(kit):
    rec = kit.run("branch_demo", {"score": 95})
    assert rec["outputs"] == {"result": "합격", "grade_message": "아주 잘했어요"}
    st = rec["state"]["node_status"]
    assert st["msg_fail"] == "skipped" and st["msg_b"] == "skipped" and st["msg_c"] == "skipped"
    rec = kit.run("branch_demo", {"score": 40})
    assert rec["outputs"] == {"result": "불합격", "grade_message": "다음에 더 잘해 봐요"}
    assert rec["state"]["node_status"]["msg_pass"] == "skipped"


def _approval_wrapper(kit, node_type, params):
    cfg = {"params": params}
    if node_type == "subflow":
        cfg["pipeline"] = "approval_line.json"
    return kit.write("wrap.json", {
        "name": "wrap", "inputs": {"who": "object"}, "outputs": {"approvers": "list"}, "start": "ap",
        "nodes": [{"id": "ap", "type": node_type, "config": cfg}],
        "edges": [{"from": "$in.who", "to": "ap.requester"}, {"from": "ap.approvers", "to": "$out.approvers"}],
    })


def test_subflow_output_and_params_override(kit):
    who = {"name": "홍길동", "team_leader": "김팀장"}
    off = kit.run(_approval_wrapper(kit, "subflow", {}), {"who": who})
    assert [a["role"] for a in off["outputs"]["approvers"]] == ["팀장"]
    on = kit.run(_approval_wrapper(kit, "subflow", {"허가부서_필수": True}), {"who": who})
    assert [a["role"] for a in on["outputs"]["approvers"]] == ["팀장", "허가부서"]
    logs = kit.logs(on["run_id"])
    assert any(e["node_id"] == "ap/line" for e in logs)  # 안쪽 노드도 로그에 남는다


def test_registered_subflow_works_like_a_node(kit):
    rec = kit.run(_approval_wrapper(kit, "approval.common", {"허가부서_필수": True}),
                  {"who": {"team_leader": "박팀장"}})
    assert rec["outputs"]["approvers"][0]["name"] == "박팀장" and len(rec["outputs"]["approvers"]) == 2


def test_independent_nodes_run_at_the_same_time(kit):
    t0 = time.perf_counter()
    rec = kit.run("parallel_demo", {"x": 5})
    elapsed = time.perf_counter() - t0
    assert rec["outputs"] == {"total": 20}
    assert elapsed < 1.8, f"두 노드(각 1초)가 차례로 돈 것 같습니다: {elapsed:.2f}s"


def _code(id_, fn, **extra):
    return {"id": id_, "type": "code",
            "config": {"function": f"functions.demo:{fn}", "inputs": {"x": "any"}, "outputs": {"y": "any"}}, **extra}


def _one_node(kit, node):
    return kit.write("one.json", {
        "name": "one", "inputs": {"x": "any"}, "outputs": {"y": "any"}, "start": node["id"],
        "nodes": [node],
        "edges": [{"from": "$in.x", "to": f"{node['id']}.x"}, {"from": f"{node['id']}.y", "to": "$out.y"}],
    })


def test_failure_stops_and_is_recorded(kit):
    import functions.demo as demo

    demo._calls["n"] = 0
    rec = kit.run(_one_node(kit, _code("bad", "flaky")), {"x": 1})
    assert rec["status"] == "failed"
    assert rec["error"]["node"] == "bad" and "첫 번째 실패" in rec["error"]["message"]
    assert rec["error"]["inputs"] == {"x": 1}


def test_retry_when_configured(kit):
    import functions.demo as demo

    demo._calls["n"] = 0
    rec = kit.run(_one_node(kit, _code("again", "flaky", retry=1)), {"x": 7})
    assert rec["status"] == "done" and rec["outputs"] == {"y": 7}
    assert any(e.get("status") == "retry" for e in kit.logs(rec["run_id"]))


def test_timeout_stops_node(kit):
    rec = kit.run(_one_node(kit, _code("slow", "sleep_forever", timeout=0.3)), {"x": 1})
    assert rec["status"] == "failed" and "시간 초과" in rec["message"]
    # 엔진은 0.3초에 포기하고 넘어간다 (파이썬 스레드는 강제로 못 멈춰서 함수 자체는 뒤에서 끝까지 돈다)
    entry = [e for e in kit.logs(rec["run_id"]) if e["node_id"] == "slow"][-1]
    assert entry["elapsed_ms"] < 1500


def _loop_pipeline(kit, mode, max_, items_edge=True, limit_edge=False):
    kit.write("double.json", {
        "name": "double", "inputs": {"item": "number"}, "outputs": {"y": "number"}, "start": "add",
        "nodes": [{"id": "add", "type": "math.add"}],
        "edges": [{"from": "$in.item", "to": "add.a"}, {"from": "$in.item", "to": "add.b"},
                  {"from": "add.sum", "to": "$out.y"}],
    })
    edges = [{"from": "$in.xs", "to": "lp.items"}, {"from": "lp.results", "to": "$out.results"}]
    nodes = [{"id": "lp", "type": "loop", "config": {"pipeline": "double.json", "mode": mode, "max": max_}}]
    outputs = {"results": "list"}
    if limit_edge:
        nodes.append({"id": "over", "type": "const", "config": {"value": "상한 초과", "type": "string"}})
        edges.append({"from": "lp.limit", "to": "over"})
        edges.append({"from": "over.value", "to": "$out.note"})
        outputs["note"] = "string?"
    return kit.write("lp.json", {"name": "lp", "inputs": {"xs": "list"}, "outputs": outputs, "start": "lp",
                                 "nodes": nodes, "edges": edges})


def test_loop_each(kit):
    rec = kit.run(_loop_pipeline(kit, "each", 10), {"xs": [1, 2, 3]})
    assert rec["outputs"]["results"] == [{"y": 2}, {"y": 4}, {"y": 6}]


def test_loop_limit_without_exit_stops(kit):
    rec = kit.run(_loop_pipeline(kit, "each", 2), {"xs": [1, 2, 3]})
    assert rec["status"] == "failed" and "최대 2회" in rec["message"]


def test_loop_limit_exit(kit):
    rec = kit.run(_loop_pipeline(kit, "each", 2, limit_edge=True), {"xs": [1, 2, 3]})
    assert rec["status"] == "done" and rec["outputs"]["note"] == "상한 초과"
    assert len(rec["outputs"]["results"]) == 2


def test_same_question_more_than_three_times_stops(kit):
    name = kit.write("q.json", {
        "name": "q", "inputs": {}, "outputs": {"a": "any"}, "start": "q",
        "nodes": [{"id": "q", "type": "ask", "config": {"question": "이름?", "required": True}}],
        "edges": [{"from": "q.answer", "to": "$out.a"}],
    })
    rec = kit.run(name)
    for _ in range(2):
        rec = kit.resume(rec["run_id"], "")
        assert rec["status"] == "waiting" and "비어" in rec["message"]
    rec = kit.resume(rec["run_id"], "")
    assert rec["status"] == "failed" and "3번 넘게" in rec["message"]
