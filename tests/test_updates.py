"""설계서 13장 (1차 시제품 이후 추가): 서브플로우·깊이, 표시 이름, run_id 이어 실행,
공통 노드와 버전, 결재선·본인/대리 공통 노드, ask 답 형식, notify·end, AI용 안내."""

import json

import pytest
from fastapi.testclient import TestClient

from nodeflow.core.node import NO_ANSWER, Context
from nodeflow.core.pipeline import NodeSpec, PipelineError, build_graph, parse_pipeline
from nodeflow.server.app import create_app


def _wrap(name, child, inputs=None):
    """child를 subflow 하나로 품은 파이프라인."""
    return {"name": name, "inputs": inputs or {}, "outputs": {}, "start": "inner",
            "nodes": [{"id": "inner", "type": "subflow", "config": {"pipeline": child}}], "edges": []}


# ---------------------------------------------------------------- 13-1, 13-2 서브플로우와 깊이


def test_cycle_between_two_pipelines_is_explained(kit):
    kit.write("a.json", _wrap("a", "b.json"))
    kit.write("b.json", _wrap("b", "a.json"))
    _, rep = build_graph(kit.env.loader.load("a.json"), kit.env, own_ref="a.json")
    msg = next(e for e in rep.errors if e.startswith("subflow 순환"))
    assert "a.json 안에 b.json" in msg and "b.json 안에 다시 a.json" in msg


def test_save_refuses_cycle_and_keeps_old_file(kit):
    kit.write("a.json", _wrap("a", "const_only.json"))
    kit.write("const_only.json", {"name": "const_only", "start": "c",
                                  "nodes": [{"id": "c", "type": "const", "config": {"value": 1}}]})
    kit.write("b.json", _wrap("b", "a.json"))
    with TestClient(create_app(env=kit.env)) as client:
        res = client.put("/api/pipelines/a.json", json=_wrap("a", "b.json"))  # a → b → a
        assert res.status_code == 400
        detail = res.json()["detail"]
        assert "저장하지 않았습니다" in detail["message"] and any("순환" in e for e in detail["errors"])
    assert json.loads((kit.pipelines / "a.json").read_text(encoding="utf-8"))["nodes"][0]["config"]["pipeline"] \
        == "const_only.json"


def test_depth_limit_and_readability_warning(kit):
    kit.write("p0.json", {"name": "p0", "start": "c", "nodes": [{"id": "c", "type": "const", "config": {"value": 1}}]})
    for i in range(1, 12):
        kit.write(f"p{i}.json", _wrap(f"p{i}", f"p{i - 1}.json"))
    _, rep5 = build_graph(kit.env.loader.load("p5.json"), kit.env, own_ref="p5.json")
    assert rep5.ok and any("3~4단계" in w for w in rep5.warnings)
    _, rep11 = build_graph(kit.env.loader.load("p11.json"), kit.env, own_ref="p11.json")
    assert any("깊이 상한은 10단계" in e for e in rep11.errors)


def test_subflow_tab_lists_common_and_mine_with_reach(kit):
    """13-12: 서브플로우 탭 목록. reach로 '넣으면 순환이 생기는지'를 화면이 미리 안다."""
    kit.write("leaf.json", {"name": "leaf", "label": {"ko": "잎"}, "start": "c",
                            "nodes": [{"id": "c", "type": "const", "config": {"value": 1}}]})
    kit.write("mid.json", _wrap("mid", "leaf.json"))
    kit.write("top.json", _wrap("top", "mid.json"))
    with TestClient(create_app(env=kit.env)) as client:
        data = client.get("/api/subflows").json()
        types = client.get("/api/node-types").json()
    mine = {p["file"]: p for p in data["mine"]}
    assert mine["leaf.json"]["label"]["ko"] == "잎" and mine["leaf.json"]["reach"] == []
    assert mine["top.json"]["reach"] == ["leaf.json", "mid.json"]  # 두 층 아래까지
    assert not any("/" in f for f in mine)  # 공통 노드 버전 파일은 '내가 만든 것'에 섞이지 않는다
    common = {c["name"]: c for c in data["common"]}
    assert common["approval_line"]["file"] == "common/approval_line/1.0.json"
    assert common["applicant"]["type"] == "common.applicant"
    # 노드 탭은 화면이 common/alias_of/internal 표시와 subflow로 걸러 낸다: 표시가 붙어 오는지 확인
    assert all(t.get("common") for t in types if t["type"].startswith("common."))
    by_type = {t["type"]: t for t in types}
    # 결재선 만들기는 공통 결재선 안의 부품으로만 남는다 (노드 탭에서 빠짐)
    assert by_type["approval.line"]["internal"] and not by_type["db.read"]["internal"]


def test_empty_subflow_top_down(kit):
    """13-12 빈 서브플로우: 이름·설명·포트만 정해 두고 저장하면 빈 파일이 만들어지고, 실행하면 그 노드에서 멈춘다."""
    top = {"name": "top", "inputs": {"user": "string"}, "outputs": {"dev": "any"}, "start": "pick",
           "nodes": [{"id": "pick", "type": "subflow", "label": {"ko": "장치 선택"},
                      "description": "신청자의 저장 장치 중 하나를 고른다",
                      "config": {"pipeline": "", "params": {}, "inputs": {"user": "string"},
                                 "outputs": {"device": "string"}}}],
           "edges": [{"from": "$in.user", "to": "pick.user"}, {"from": "pick.device", "to": "$out.dev"}]}
    with TestClient(create_app(env=kit.env)) as client:
        # 저장 전: 미리 정한 포트로 선을 이을 수 있고, 미완성(new) 표시, 오류가 아니라 경고
        ports = client.post("/api/node-ports", json={"type": "subflow", "config": top["nodes"][0]["config"]}).json()
        assert list(ports["inputs"]) == ["user"] and list(ports["outputs"]) == ["device"] and ports["draft"] == "new"
        res = client.put("/api/pipelines/top.json", json=top)
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["created"] == ["장치_선택.json"]
        node = data["pipeline"]["nodes"][0]
        assert node["config"] == {"pipeline": "장치_선택.json", "params": {}}
        assert data["ports"]["pick"]["draft"] == "empty" and list(data["ports"]["pick"]["outputs"]) == ["device"]
        assert data["report"]["ok"] and any("아직 내용이 없습니다" in w for w in data["report"]["warnings"])
        child = client.get("/api/pipelines/장치_선택.json").json()["pipeline"]
        assert child["label"] == {"ko": "장치 선택"} and child["description"] == "신청자의 저장 장치 중 하나를 고른다"
        assert child["inputs"] == {"user": "string"} and child["nodes"] == []
        listed = {p["file"]: p for p in client.get("/api/subflows").json()["mine"]}
        assert listed["장치_선택.json"]["draft"] is True and listed["top.json"]["draft"] is False
        # 같은 이름으로 또 하나 만들면 겹치지 않게 _2
        again = client.put("/api/pipelines/top2.json", json={**top, "name": "top2"}).json()
        assert again["created"] == ["장치_선택_2.json"]
    rec = kit.run("top.json", {"user": "u1"})
    assert rec["status"] == "failed" and rec["error"]["node"] == "pick"
    assert "아직 내용이 없습니다" in rec["error"]["message"]


def test_internal_approval_line_still_runs_inside_common_node(kit):
    """노드 탭에서 뺀 approval.line을 쓰는 공통 결재선과 예전 파이프라인은 그대로 검사를 통과한다."""
    for ref in ("common/approval_line/1.0.json", "approval_line.json"):
        _, rep = build_graph(kit.env.loader.load(ref), kit.env, own_ref=ref)
        assert rep.ok, (ref, rep.errors)


def test_subflow_pipeline_can_be_opened_by_path(kit):
    with TestClient(create_app(env=kit.env)) as client:
        view = client.get("/api/pipelines/common/approval_line/1.0.json").json()
        assert view["readonly"] is True and view["pipeline"]["label"]["ko"] == "결재선"
        assert client.get("/api/pipelines/..%2Fsecrets.json").status_code in (400, 404)


# ---------------------------------------------------------------- 13-3 표시 이름·설명


def test_labels_for_node_types_and_pipelines(kit):
    with TestClient(create_app(env=kit.env)) as client:
        types = {t["type"]: t for t in client.get("/api/node-types").json()}
        assert types["db.read"]["label"] == {"ko": "DB 읽기", "en": "DB read"}
        assert types["approval.line"]["descriptions"]["en"].startswith("Builds")
        assert types["db.read"]["description"].startswith("SELECT")  # 예전 화면용 한국어 글도 그대로
        files = {f["file"]: f for f in client.get("/api/pipelines").json()}
        assert files["stop_request_common.json"]["label"]["en"].startswith("Storage stop")
        assert not any("/" in f for f in files)  # 공통 노드 버전 파일은 위쪽 콤보에 안 섞인다

    p = parse_pipeline({"name": "x", "label": {"ko": "가", "en": "A"},
                        "nodes": [{"id": "n", "type": "const", "label": "이름 하나", "description": {"en": "d"}}]})
    assert p.to_json()["nodes"][0]["label"] == "이름 하나"


# ---------------------------------------------------------------- 13-4 run_id로 이어 실행


def test_call_api_continues_by_run_id(kit):
    with TestClient(create_app(env=kit.env)) as client:
        r = client.post("/api/call", json={"pipeline": "stop_request_common.json", "context": {"user_id": "u1"}}).json()
        assert r["status"] == "waiting" and r["waiting"] == ["who/mode"]
        assert "홍길동님" in r["questions"]["who/mode"]["message"]
        run_id = r["run_id"]

        r = client.post("/api/call", json={"run_id": run_id, "answer": "본인"}).json()
        assert r["waiting"] == ["pick_device"]
        r = client.post("/api/call", json={"run_id": run_id, "answer": "D-102"}).json()
        r = client.post("/api/call", json={"run_id": run_id, "answer": "부서 이동으로 더 이상 쓰지 않습니다"}).json()
        assert r["waiting"] == ["approval/pick_dept"]
        assert [c["value"] for c in r["questions"]["approval/pick_dept"]["choices"]][0] == "정보보호팀"
        r = client.post("/api/call", json={"run_id": run_id, "answer": "보안관제팀"}).json()
        assert r["status"] == "done" and r["outputs"]["request_no"].startswith("REQ-")
        assert r["outputs"]["approvers"][-1]["name"] == "보안관제팀 담당자"
        assert [m["type"] for m in r["messages"]] == ["notify"] and "REQ-" in r["messages"][0]["message"]

        # 같은 사용자가 신청을 두 개 해도 Run이 둘이라 섞이지 않는다
        r1 = client.post("/api/call", json={"pipeline": "stop_request_common.json", "context": {"user_id": "u1"}}).json()
        r2 = client.post("/api/call", json={"pipeline": "stop_request_common.json", "context": {"user_id": "u2"}}).json()
        assert r1["run_id"] != r2["run_id"] and "이영희님" in r2["questions"]["who/mode"]["message"]

        bad = client.post("/api/call", json={"run_id": run_id, "answer": "x"})
        assert bad.status_code == 400 and "기다리는 상태가 아닙니다" in bad.json()["detail"]["message"]
        assert client.post("/api/call", json={}).status_code == 400


def test_context_get_reports_missing_value(kit):
    node = kit.env.make_node(NodeSpec(id="c", type="context.get", config={"key": "user.dept"}))
    ok = node.run({}, Context(env=kit.env, run_id="t", path="c", vars={"user": {"dept": "품질팀"}}))
    assert ok.outputs == {"value": "품질팀"}
    bad = node.run({}, Context(env=kit.env, run_id="t", path="c", vars={"x": 1}))
    assert bad.status == "fail" and "user.dept" in bad.message


# ---------------------------------------------------------------- 13-5 공통 노드와 버전


def test_publish_new_version_and_pinning(kit):
    loader = kit.env.loader
    p = loader.load("common/approval_line/1.0.json")
    p.description = "1.1: 정보보호팀 대신 보안관제팀이 기본"
    p.nodes[1].config["value"] = ["보안관제팀", "정보보호팀"]
    loader.publish_common("approval_line", p, "1.1")
    with pytest.raises(PipelineError, match="이미 있습니다"):
        loader.publish_common("approval_line", p, "1.1")  # 올린 버전은 고칠 수 없다
    assert loader.common_versions("approval_line") == ["1.0", "1.1"]

    def wrapper(version):
        cfg = {"params": {"허가부서_필수": True}}
        if version:
            cfg["version"] = version
        return kit.write("w.json", {
            "name": "w", "inputs": {"who": "object"}, "outputs": {"approvers": "list"}, "start": "ap",
            "nodes": [{"id": "ap", "type": "common.approval_line", "config": cfg}],
            "edges": [{"from": "$in.who", "to": "ap.requester"}, {"from": "ap.approvers", "to": "$out.approvers"}],
        })

    first = lambda v: kit.run(wrapper(v), {"who": {"team_leader": "김팀장"}})["questions"]["ap/pick_dept"]["choices"][0]
    assert first("1.0")["value"] == "정보보호팀"  # 고정한 화면은 그대로
    assert first("1.1")["value"] == "보안관제팀"  # 옮겨 간 화면만 바뀐다
    assert first(None)["value"] == "보안관제팀"  # 안 적으면 최신

    with pytest.raises(PipelineError) as e:
        kit.run(wrapper("9.9"), {"who": {}})
    assert any("버전 9.9이 없습니다" in x for x in e.value.errors)


def test_common_nodes_in_palette_and_publish_api(kit):
    with TestClient(create_app(env=kit.env)) as client:
        types = {t["type"]: t for t in client.get("/api/node-types").json()}
        ap = types["common.approval_line"]
        assert ap["category"] == "공통 노드" and ap["versions"] == ["1.0"] and ap["config"]["version"] == "1.0"
        ports = client.post("/api/node-ports", json={"type": "common.approval_line", "config": {"version": "1.0"}}).json()
        assert set(ports["inputs"]) == {"requester", "허가부서"} and list(ports["outputs"]) == ["approvers"]

        res = client.post("/api/common", json={"file": "add_three.json", "name": "add_three", "version": "2.0"})
        assert res.status_code == 200 and res.json()["type"] == "common.add_three"
        assert client.post("/api/common", json={"file": "add_three.json", "name": "add_three",
                                                "version": "2.0"}).status_code == 400
        assert client.put("/api/pipelines/common%2Fadd_three%2F2.0.json",
                          json=kit.env.loader.load("add_three.json").to_json()).status_code >= 400


def test_approval_line_common_node(kit):
    def run(required, dept=None):
        inputs = {"who": {"team_leader": "박팀장"}}
        edges = [{"from": "$in.who", "to": "ap.requester"}, {"from": "ap.approvers", "to": "$out.approvers"}]
        if dept:
            inputs["dept"] = dept
            edges.append({"from": "$in.dept", "to": "ap.허가부서"})
        name = kit.write("ap.json", {
            "name": "ap", "inputs": {"who": "object", "dept": "string?"}, "outputs": {"approvers": "list"},
            "start": "ap", "edges": edges,
            "nodes": [{"id": "ap", "type": "common.approval_line",
                       "config": {"version": "1.0", "params": {"허가부서_필수": required}}}],
        })
        return kit.run(name, inputs)

    off = run(False)
    assert off["status"] == "done" and [a["role"] for a in off["outputs"]["approvers"]] == ["팀장"]
    given = run(True, "인프라운영팀")  # 이미 있으면 묻지 않는다
    assert given["status"] == "done" and given["outputs"]["approvers"][-1]["name"] == "인프라운영팀 담당자"
    asked = run(True)
    assert asked["waiting"] == ["ap/pick_dept"]
    done = kit.resume(asked["run_id"], "2")  # 번호로 골라도 된다
    assert done["outputs"]["approvers"][-1]["name"] == "보안관제팀 담당자"


def _applicant(kit):
    return kit.write("who.json", {
        "name": "who", "outputs": {"by": "object", "for": "object"}, "start": "w",
        "nodes": [{"id": "w", "type": "common.applicant", "config": {"version": "1.0"}}],
        "edges": [{"from": "w.신청자", "to": "$out.by"}, {"from": "w.대상자", "to": "$out.for"}],
    })


def test_applicant_self_and_proxy(kit):
    name = _applicant(kit)
    rec = kit.engine.prepare(name, {}, {"user_id": "u1"})
    import asyncio

    rec = asyncio.run(kit.engine.execute_run(rec))
    assert rec["waiting"] == ["w/mode"] and [c["value"] for c in rec["questions"]["w/mode"]["choices"]] == ["본인", "대리"]
    me = kit.resume(rec["run_id"], "본인")
    assert me["outputs"]["by"]["id"] == "u1" and me["outputs"]["for"]["id"] == "u1"

    rec = asyncio.run(kit.engine.run(name, {}, {"user_id": "u1"}))
    rec = kit.resume(rec["run_id"], "대리")
    assert rec["waiting"] == ["w/target_id"]
    rec = kit.resume(rec["run_id"], "u3")
    assert rec["outputs"]["by"]["name"] == "홍길동" and rec["outputs"]["for"]["name"] == "박철수"


def test_applicant_ends_when_target_not_found(kit):
    import asyncio

    rec = asyncio.run(kit.engine.run(_applicant(kit), {}, {"user_id": "u1"}))
    rec = kit.resume(rec["run_id"], "대리")
    rec = kit.resume(rec["run_id"], "nobody")
    assert rec["status"] == "done" and rec["ended_by"] == "w/not_found"  # 안쪽 end가 Run 전체를 끝낸다
    assert "찾지 못해" in rec["message"] and rec["messages"][-1]["type"] == "end"


def test_missing_context_fails_clearly(kit):
    rec = kit.run(_applicant(kit))
    assert rec["status"] == "failed" and "user_id" in rec["message"]


# ---------------------------------------------------------------- 13-7 ask 답 형식, notify, end


def _ask(kit, config, answer=NO_ANSWER, inputs=None):
    node = kit.env.make_node(NodeSpec(id="q", type="ask", config={"question": "질문?", **config}))
    return node.run(inputs or {}, Context(env=kit.env, run_id="t", path="q", answer=answer))


def test_ask_answer_types(kit):
    q = _ask(kit, {"answer_type": "yesno"})
    assert q.meta["questions"]["q"]["answer_type"] == "yesno"
    assert [c["label"] for c in q.meta["questions"]["q"]["choices"]] == ["예", "아니오"]
    assert _ask(kit, {"answer_type": "yesno"}, "네").outputs["answer"] is True
    assert _ask(kit, {"answer_type": "yesno"}, "no").outputs["answer"] is False
    assert _ask(kit, {"answer_type": "yesno"}, "글쎄").status == "ask"

    fixed = {"answer_type": "choice", "choices": ["본인", "대리"]}
    assert _ask(kit, fixed, "대리").outputs["answer"] == "대리"
    assert _ask(kit, fixed, "1").outputs["answer"] == "본인"
    assert _ask(kit, {"answer_type": "choice"}).status == "fail"  # 고를 목록이 없음

    text = _ask(kit, {"answer_type": "text"}, "자유롭게", inputs={"options": ["a", "b"]})
    assert text.outputs["answer"] == "자유롭게"  # text면 목록이 와도 글로 받는다
    assert any("answer_type" in e for e in kit.env.make_node(
        NodeSpec(id="q", type="ask", config={"question": "x", "answer_type": "radio"})).validate())


def test_notify_does_not_wait_and_end_stops_other_branches(kit):
    name = kit.write("talk.json", {
        "name": "talk", "inputs": {"go": "bool"}, "outputs": {"y": "any"}, "start": "hello",
        "nodes": [
            {"id": "hello", "type": "notify", "config": {"message": "{context.who}님 안녕하세요", "inputs": {}}},
            {"id": "gate", "type": "if", "config": {"condition": "value"}},
            {"id": "stop", "type": "end", "config": {"message": "여기서 끝", "inputs": {}}},
            {"id": "slow", "type": "code", "config": {"function": "functions.demo:sleep_forever",
                                                      "inputs": {"x": "any"}, "outputs": {"y": "any"}}},
            {"id": "after", "type": "const", "config": {"value": "다음", "type": "string"}},
        ],
        "edges": [
            {"from": "$in.go", "to": "gate.value"},
            {"from": "gate.false", "to": "stop"},
            {"from": "$in.go", "to": "slow.x"},
            {"from": "hello.message", "to": "after"},
            {"from": "slow.y", "to": "$out.y"},
        ],
    })
    import asyncio

    rec = asyncio.run(kit.engine.run(name, {"go": False}, {"who": "홍길동"}))
    assert rec["status"] == "done" and rec["ended_by"] == "stop" and rec["message"] == "여기서 끝"
    assert [(m["type"], m["message"]) for m in rec["messages"]] == [("notify", "홍길동님 안녕하세요"), ("end", "여기서 끝")]
    st = rec["state"]["node_status"]
    assert st["after"] == "done" and st["slow"] == "skipped"  # 느린 노드는 기다리지 않고 멈춘다
    assert rec["outputs"] == {"y": None}


def test_end_inside_loop_ends_whole_run(kit):
    kit.write("stopper.json", {"name": "stopper", "inputs": {"item": "any"}, "start": "e",
                               "nodes": [{"id": "e", "type": "end", "config": {"message": "{data}에서 멈춤",
                                                                              "inputs": {"data": "any"}}}],
                               "edges": [{"from": "$in.item", "to": "e.data"}]})
    name = kit.write("lp2.json", {
        "name": "lp2", "inputs": {"xs": "list"}, "outputs": {"n": "any"}, "start": "lp",
        "nodes": [{"id": "lp", "type": "loop", "config": {"pipeline": "stopper.json", "mode": "each", "max": 5}}],
        "edges": [{"from": "$in.xs", "to": "lp.items"}, {"from": "lp.count", "to": "$out.n"}],
    })
    rec = kit.run(name, {"xs": ["첫째", "둘째"]})
    assert rec["status"] == "done" and rec["ended_by"] == "lp/e" and rec["message"] == "첫째에서 멈춤"


# ---------------------------------------------------------------- 13-8 AI에게 줄 안내


def test_guide_lists_every_node_and_common_node(kit):
    from nodeflow.core import registry
    from nodeflow.guide import build_guide

    text = build_guide(kit.env)
    for t in registry.all_types():
        assert f"| `{t}` |" in text, t
    assert "`common.approval_line`" in text and "허가부서_필수=false" in text
    sample = json.loads(text.split("```json\n", 1)[1].split("```", 1)[0])  # 안내에 든 예시도 검사를 통과해야 한다
    _, rep = build_graph(parse_pipeline(sample), kit.env)
    assert rep.ok, rep.errors
    with TestClient(create_app(env=kit.env)) as client:
        assert client.get("/api/guide").text.startswith("# 파이프라인 JSON 작성 안내")


def test_example_pipelines_pass_validation(kit):
    for f in kit.env.loader.list():
        p = kit.env.loader.load(f["file"])
        _, rep = build_graph(p, kit.env, own_ref=f["file"])
        assert rep.ok, (f["file"], rep.errors)
    for c in kit.env.loader.common_list():
        _, rep = build_graph(kit.env.loader.load(kit.env.loader.common_ref(c["name"])), kit.env)
        assert rep.ok, (c["name"], rep.errors)
