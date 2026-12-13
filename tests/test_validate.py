"""연결 검사: 없는 노드·포트, 타입 불일치, start 누락, 순환을 실행 전에 잡아내는가."""

import pytest

from nodeflow.core.node import Node
from nodeflow.core.pipeline import PipelineError, build_graph, parse_pipeline
from nodeflow.core.registry import RegistryError, register


def base(**over):
    p = {
        "name": "t",
        "inputs": {"a": "number"},
        "outputs": {"sum": "number"},
        "start": "add",
        "nodes": [{"id": "add", "type": "math.add"}],
        "edges": [{"from": "$in.a", "to": "add.a"}, {"from": "add.sum", "to": "$out.sum"}],
    }
    p.update(over)
    return p


def errors(kit, data):
    _, rep = build_graph(parse_pipeline(data), kit.env)
    return rep.errors


def test_valid(kit):
    assert errors(kit, base()) == []


def test_missing_node_and_port(kit):
    errs = errors(kit, base(edges=[{"from": "$in.a", "to": "nope.a"}, {"from": "add.total", "to": "$out.sum"}]))
    assert any("노드 'nope'가 없습니다" in e for e in errs)
    assert any("출력 포트 'total'" in e for e in errs)


def test_type_mismatch(kit):
    data = base(inputs={"a": "string"})
    assert any("타입이 맞지 않습니다 (string -> number)" in e for e in errors(kit, data))


def test_start_missing(kit):
    assert any("start" in e for e in errors(kit, base(start=None)))
    assert any("start" in e for e in errors(kit, base(start="ghost")))


def test_cycle(kit):
    data = base(
        nodes=[{"id": "add", "type": "math.add"}, {"id": "add2", "type": "math.add"}],
        edges=[
            {"from": "$in.a", "to": "add.b"},
            {"from": "add.sum", "to": "add2.a"},
            {"from": "add2.sum", "to": "add.a"},
            {"from": "add2.sum", "to": "$out.sum"},
        ],
    )
    assert any(e.startswith("순환") for e in errors(kit, data))


def test_required_input_and_out(kit):
    data = base(edges=[{"from": "$in.a", "to": "add.b"}])
    errs = errors(kit, data)
    assert any("'add.a'" in e for e in errs)
    assert any("$out.sum" in e for e in errs)


def test_unknown_type_and_bad_id(kit):
    errs = errors(kit, base(nodes=[{"id": "add", "type": "math.add"}, {"id": "x.y", "type": "math.add"},
                                   {"id": "z", "type": "nope"}]))
    assert any("모르는 노드 종류 'nope'" in e for e in errs)
    assert any("노드 id" in e for e in errs)


def test_loop_requires_max(kit):
    data = base(nodes=[{"id": "add", "type": "math.add"},
                       {"id": "lp", "type": "loop", "config": {"pipeline": "reason_check.json", "mode": "until",
                                                                "until": "verdict == 'OK'"}}])
    assert any("max" in e for e in errors(kit, data))


def test_recursive_subflow_is_caught(kit):
    kit.write("selfie.json", {
        "name": "selfie", "inputs": {"a": "number"}, "outputs": {}, "start": "me",
        "nodes": [{"id": "me", "type": "subflow", "config": {"pipeline": "selfie.json"}}],
        "edges": [{"from": "$in.a", "to": "me.a"}],
    })
    _, rep = build_graph(kit.env.loader.load("selfie.json"), kit.env)
    assert any("깊게" in e for e in rep.errors)


def test_bad_json_shape_reports_fields():
    with pytest.raises(PipelineError) as e:
        parse_pipeline({"name": "x", "nodes": [{"id": "a"}]})
    assert any("type" in x for x in e.value.errors)


def test_engine_refuses_invalid_pipeline(kit):
    kit.write("broken.json", base(edges=[{"from": "$in.a", "to": "add.zzz"}]))
    with pytest.raises(PipelineError) as e:
        kit.run("broken.json", {"a": 1})
    assert any("zzz" in x for x in e.value.errors)


def test_duplicate_registration():
    with pytest.raises(RegistryError):
        @register("math.add")
        class Another(Node):
            pass
