"""설계서 15-2: llm 노드의 프롬프트 틀, 판정·분류 출구, 형식이 틀리면 한 번 다시 묻기, LLM 연결 관리."""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from nodeflow.core import llmconn
from nodeflow.core.pipeline import NodeSpec
from nodeflow.server.app import create_app

FAKE = "functions.fake_llm:"


def node(kit, **config):
    return kit.env.make_node(NodeSpec(id="j", type="llm", config={"provider": "fake", **config}))


def pipe(nodes, edges, inputs=None, outputs=None):
    return {"name": "t", "version": "1.0", "start": nodes[0]["id"], "inputs": inputs or {}, "outputs": outputs or {},
            "nodes": nodes, "edges": edges}


def test_template_exits_and_validation(kit):
    judge = node(kit, template="judge", condition="사유가 구체적", fake=FAKE + "judge")
    assert judge.exit_names() == ["OK", "LOOP"] and judge.validate() == []
    assert "condition" in node(kit, template="judge", fake=FAKE + "judge").validate()[0]
    cls = node(kit, template="classify", labels=["장비 교체", "분실", "기타"], fake=FAKE + "classify")
    assert cls.exit_names() == ["장비 교체", "분실", "기타"]
    assert "쓸 수 없는" in node(kit, template="classify", labels=["text"], fake=FAKE + "classify").validate()[0]
    assert node(kit, template="extract", fake=FAKE + "extract").validate()[0].startswith("fields")
    assert node(kit, template="summarize", fake=FAKE + "summarize").exit_names() == []


def test_templates_are_described_for_the_screen(kit):
    app = create_app(kit.env.root, env=kit.env)
    with TestClient(app) as tc:
        llm = next(t for t in tc.get("/api/node-types").json() if t["type"] == "llm")
    assert set(llm["templates"]) == {"judge", "classify", "extract", "summarize", "custom"}
    assert "{condition}" in llm["templates"]["judge"]["prompt"]


def judge_pipe():
    return pipe(
        [{"id": "j", "type": "llm", "config": {"template": "judge", "condition": "10자 이상 구체적인 사유",
                                                "provider": "fake", "fake": FAKE + "judge"}}],
        [{"from": "$in.reason", "to": "j.text"}, {"from": "j.OK", "to": "$out.ok"}, {"from": "j.LOOP", "to": "$out.loop"}],
        inputs={"reason": "string"}, outputs={"ok": "any?", "loop": "any?"})


def test_judge_splits_ok_and_loop(kit):
    kit.write("j.json", judge_pipe())
    ok = kit.run("j.json", {"reason": "노후 장비 교체로 더 이상 쓰지 않습니다"})
    assert ok["status"] == "done" and ok["outputs"]["ok"]["result"] == "OK" and ok["outputs"].get("loop") is None
    loop = kit.run("j.json", {"reason": "그냥"})
    assert loop["outputs"]["loop"]["result"] == "LOOP" and loop["outputs"].get("ok") is None
    log = [e for e in kit.logs(loop["run_id"]) if e["node_id"] == "j"][0]
    assert log["route"] == "LOOP" and log["template"] == "judge" and log["llm_model"].startswith("fake:")


def test_classify_routes_by_label(kit):
    kit.write("c.json", pipe(
        [{"id": "c", "type": "llm", "config": {"template": "classify", "labels": ["교체", "분실", "기타"],
                                                "provider": "fake", "fake": FAKE + "classify"}}],
        [{"from": "$in.t", "to": "c.text"}, {"from": "c.분실", "to": "$out.lost"}, {"from": "c.json", "to": "$out.j"}],
        inputs={"t": "string"}, outputs={"lost": "any?", "j": "any"}))
    rec = kit.run("c.json", {"t": "USB를 분실했습니다"})
    assert rec["outputs"]["lost"]["label"] == "분실" and rec["outputs"]["j"]["label"] == "분실"


def test_extract_and_summarize(kit):
    ex = node(kit, template="extract", fields={"device_id": "장치 번호", "date": "날짜"}, fake=FAKE + "extract")
    res = _run(ex, "D-102는 2026-12-13부터 안 씁니다")
    assert res.status == "ok" and res.outputs["json"] == {"device_id": "D-102", "date": "2026-12-13"}
    sm = node(kit, template="summarize", max_sentences=1, fake=FAKE + "summarize")
    res = _run(sm, "첫 문장입니다. 둘째 문장입니다.")
    assert res.outputs["text"] == "첫 문장입니다."


def test_template_prompt_is_filled(kit):
    seen = {}

    def spy(messages=None):
        seen["m"] = messages
        return {"result": "OK", "reason": "ok"}

    import functions.fake_llm as fl
    fl._spy = spy
    try:
        n = node(kit, template="judge", condition="사유가 10자 이상", fake="functions.fake_llm:_spy")
        _run(n, "답")
    finally:
        del fl._spy
    assert "OK" in seen["m"][0]["content"]  # 판정 틀의 시스템 프롬프트
    assert seen["m"][1]["content"] == "조건: 사유가 10자 이상\n\n사용자 답: 답"


def test_wrong_format_is_asked_again_once(kit):
    sloppy = node(kit, template="judge", condition="c", fake=FAKE + "judge", fake_sloppy=True)
    res = _run(sloppy, "노후 장비 교체로 더 이상 쓰지 않습니다")
    assert res.status == "ok" and res.route == "OK" and res.meta["format_retry"]

    def always_bad(**_):
        return {"label": "z"}

    import functions.fake_llm as fl
    fl._bad = always_bad
    try:
        res = _run(node(kit, template="classify", labels=["a", "b"], fake="functions.fake_llm:_bad"), "x")
    finally:
        del fl._bad
    assert res.status == "fail" and "한 번 다시 물었음" in res.message and res.meta["no_retry"]


def _run(n, text):
    import asyncio

    from nodeflow.core.node import Context

    return asyncio.run(n.run({"text": text}, Context(env=n.env, run_id="r", path=n.id)))


# ---------------------------------------------------------------- LLM 연결 관리


def test_llm_connection_api_keeps_key_secret(kit):
    app = create_app(kit.env.root, env=kit.env)
    with TestClient(app) as tc:
        r = tc.put("/api/llm/deepseek", json={"base_url": "https://api.example/v1/", "model": "m1", "key_value": "sk-secret-1"})
        assert r.status_code == 200
        view = r.json()
        assert view == {"name": "deepseek", "base_url": "https://api.example/v1", "model": "m1",
                        "api_key": "DEEPSEEK_API_KEY", "has_key": True}
        assert kit.env.secrets.llm("deepseek")["api_key_value"] == "sk-secret-1"
        # 키를 비워 두면 예전 키 그대로
        tc.put("/api/llm/deepseek", json={"base_url": "https://api.example/v1", "model": "m2", "key_value": ""})
        assert kit.env.secrets.llm("deepseek")["api_key_value"] == "sk-secret-1"
        assert tc.put("/api/llm/fake", json={"base_url": "https://x"}).status_code == 400
        assert tc.put("/api/llm/bad", json={"base_url": "ftp://x"}).status_code == 400
        assert [c["name"] for c in tc.get("/api/llm").json()["connections"]] == ["deepseek"]
        assert tc.delete("/api/llm/deepseek").status_code == 200


def test_llm_connection_test_steps():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.headers.get("authorization") != "Bearer good":
            return httpx.Response(401, json={"error": "no"})
        return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]})

    tr = httpx.MockTransport(handler)
    ok = llmconn.test_connection({"base_url": "https://x/v1", "model": "m1"}, "good", tr)
    assert ok["ok"] and [s["step"] for s in ok["steps"]] == ["설정", "주소·인증", "모델"]
    denied = llmconn.test_connection({"base_url": "https://x/v1", "model": "m1"}, "bad", tr)
    assert denied["failed_step"] == "주소·인증" and "bad" not in str(denied)
    nomodel = llmconn.test_connection({"base_url": "https://x/v1", "model": "zz"}, "good", tr)
    assert nomodel["failed_step"] == "모델"
