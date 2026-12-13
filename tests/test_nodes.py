"""노드 하나씩: 같은 입력이면 항상 같은 출력과 상태가 나오는가."""

import asyncio

import httpx
import pytest

from nodeflow.core.expr import ExprError, evaluate
from nodeflow.core.node import NO_ANSWER, Context
from nodeflow.core.pipeline import NodeSpec
from nodeflow.core.template import render, resolve_params


def make(kit, type_, config=None, id_="n"):
    return kit.env.make_node(NodeSpec(id=id_, type=type_, config=config or {}))


def ctx(kit, answer=NO_ANSWER, path="n", connected=frozenset()):
    return Context(env=kit.env, run_id="t", path=path, answer=answer, connected=connected)


def call(node, inputs, c):
    res = node.run(inputs, c)
    return asyncio.run(res) if asyncio.iscoroutine(res) else res


def test_add_is_deterministic(kit):
    node = make(kit, "math.add")
    results = [call(node, {"a": 2, "b": 3}, ctx(kit)) for _ in range(3)]
    assert all(r.status == "ok" and r.outputs == {"sum": 5} for r in results)


def test_const(kit):
    node = make(kit, "const", {"value": [1, 2], "type": "list"})
    assert node.output_ports()["value"].type == "list"
    assert call(node, {}, ctx(kit)).outputs == {"value": [1, 2]}


@pytest.mark.parametrize("value,route", [(70, "true"), (10, "false")])
def test_if(kit, value, route):
    res = call(make(kit, "if", {"condition": "value >= 60"}), {"value": value}, ctx(kit))
    assert res.route == route and res.outputs == {route: value}


def test_switch_cases_and_default(kit):
    node = make(kit, "switch", {"cases": {"red": "stop", "green": "go", "1": "one"}})
    assert node.exit_names() == ["stop", "go", "one", "default"]
    assert call(node, {"value": "red"}, ctx(kit)).route == "stop"
    assert call(node, {"value": 1}, ctx(kit)).route == "one"
    assert call(node, {"value": "blue"}, ctx(kit)).route == "default"


def test_ask_without_answer_stops(kit):
    node = make(kit, "ask", {"question": "{data.name}님 사유는?"})
    res = call(node, {"data": {"name": "홍길동"}}, ctx(kit))
    assert res.status == "ask" and res.message == "홍길동님 사유는?"


def test_ask_answer_and_validation(kit):
    node = make(kit, "ask", {"question": "사유?", "min_length": 3})
    assert call(node, {}, ctx(kit, answer="  ")).status == "ask"  # 빈 답
    assert call(node, {}, ctx(kit, answer="짧")).status == "ask"  # 너무 짧음
    res = call(node, {}, ctx(kit, answer="충분한 사유"))
    assert res.status == "ok" and res.outputs["answer"] == "충분한 사유"


def test_ask_choices(kit):
    node = make(kit, "ask", {"question": "골라요", "value_key": "id", "label_key": "name"})
    opts = [{"id": "A", "name": "에이"}, {"id": "B", "name": "비"}]
    asked = call(node, {"options": opts}, ctx(kit))
    assert asked.meta["questions"]["n"]["choices"] == [{"value": "A", "label": "에이"}, {"value": "B", "label": "비"}]
    for answer in ("B", "비", 2, "2"):
        res = call(node, {"options": opts}, ctx(kit, answer=answer))
        assert res.status == "ok" and res.outputs == {"answer": "B", "selected": opts[1]}
    assert call(node, {"options": opts}, ctx(kit, answer="Z")).status == "ask"


def test_code_node(kit):
    node = make(kit, "code", {"function": "functions.demo:shout", "inputs": {"text": "string"},
                              "outputs": {"text": "string"}})
    assert call(node, {"text": "hi"}, ctx(kit)).outputs == {"text": "HI!"}
    bad = make(kit, "code", {"function": "functions.demo:nope"})
    assert bad.validate()


def test_llm_fake_with_schema(kit):
    cfg = {
        "provider": "fake",
        "fake": "functions.fake_llm:judge_reason",
        "output_schema": {"type": "object", "required": ["verdict"],
                          "properties": {"verdict": {"enum": ["OK", "LOOP"]}}},
        "prompt_version": "p1",
    }
    node = make(kit, "llm", cfg)
    ok = call(node, {"text": "노후 장비 교체로 더 이상 사용하지 않습니다"}, ctx(kit))
    assert ok.status == "ok" and ok.outputs["json"]["verdict"] == "OK"
    assert ok.meta == {"llm_model": "fake:functions.fake_llm:judge_reason", "prompt_version": "p1", "template": "custom"}
    assert call(node, {"text": "그냥"}, ctx(kit)).outputs["json"]["verdict"] == "LOOP"


def test_llm_schema_violation_fails(kit):
    cfg = {"provider": "fake", "fake": "functions.demo:shout",
           "output_schema": {"type": "object", "required": ["verdict"]}}
    res = call(make(kit, "llm", cfg), {"text": "x"}, ctx(kit))
    # 15-2: 형식이 틀리면 한 번 다시 묻고, 그래도 틀리면 실패 (노드 재시도는 하지 않음)
    assert res.status == "fail" and "정해진 형식" in res.message and "verdict" in res.message
    assert res.meta.get("no_retry")


def test_db_read_and_write(kit):
    read = make(kit, "db.read", {"sql": "SELECT * FROM users WHERE id = :user_id", "required": True})
    assert list(read.input_ports()) == ["user_id"]
    res = call(read, {"user_id": "u1"}, ctx(kit))
    assert res.outputs["row"]["name"] == "홍길동" and res.outputs["count"] == 1
    assert call(read, {"user_id": "nobody"}, ctx(kit)).status == "fail"

    write = make(kit, "db.write", {"sql": "UPDATE devices SET status = :st WHERE device_id = :d"})
    assert write.retry == 0
    assert call(write, {"st": "stopped", "d": "D-101"}, ctx(kit)).outputs["affected"] == 1


def test_db_rejects_string_building(kit):
    node = make(kit, "db.read", {"sql": "SELECT * FROM users WHERE id = '{user_id}'"})
    assert any("바인딩" in e for e in node.validate())


def test_http_with_secret_key(kit, monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json={"ok": True})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    node = make(kit, "http", {"url": "https://api.example.com/users/{uid}", "auth_key": "TEST_API_KEY"})
    assert "uid" in node.input_ports()
    res = call(node, {"uid": "a b"}, ctx(kit))
    assert res.status == "ok" and res.outputs["body"] == {"ok": True} and res.outputs["status"] == 200
    assert seen["url"] == "https://api.example.com/users/a%20b"
    assert seen["auth"] == "Bearer super-secret-value-123"


def test_expr_is_safe():
    assert evaluate('value.verdict == "OK" and len(value.list) > 1', {"value": {"verdict": "OK", "list": [1, 2]}})
    for bad in ("__import__('os')", "value.__class__", "open('x')", "[x for x in value]"):
        with pytest.raises(ExprError):
            evaluate(bad, {"value": 1})


def test_template_and_params():
    assert render("{a.b}님 {missing}!", {"a": {"b": "홍"}}) == "홍님 !"
    assert resolve_params({"x": "{{params.flag}}", "y": "값={{params.flag}}"}, {"flag": True}) == {"x": True, "y": "값=True"}
