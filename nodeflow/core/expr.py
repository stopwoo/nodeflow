"""if / switch / loop 조건식용 작은 계산기. 파이썬 문법의 안전한 일부만 허용한다.

예: value.verdict == "OK" and len(value.reason) >= 10
객체(dict)의 칸은 value.verdict 처럼 점으로, 또는 value["verdict"]로 꺼낸다.
"""

from __future__ import annotations

import ast
import operator
from typing import Any


class ExprError(Exception):
    pass


_BIN = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_CMP = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
}
_FUNCS = {
    "len": len,
    "str": str,
    "int": int,
    "float": float,
    "bool": bool,
    "abs": abs,
    "min": min,
    "max": max,
    "lower": lambda s: str(s).lower(),
    "upper": lambda s: str(s).upper(),
    "strip": lambda s: str(s).strip(),
}
_CONSTS = {"true": True, "false": False, "null": None, "none": None}


def _get(obj: Any, key: Any) -> Any:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    if isinstance(obj, (list, tuple, str)) and isinstance(key, int):
        return obj[key] if -len(obj) <= key < len(obj) else None
    return None


def compile_expr(source: str) -> ast.Expression:
    try:
        tree = ast.parse(source.strip(), mode="eval")
    except SyntaxError as e:
        raise ExprError(f"조건식 문법 오류: {source!r} ({e.msg})") from None
    for node in ast.walk(tree):
        allowed = (
            ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.BinOp, ast.UnaryOp, ast.Not, ast.USub,
            ast.Compare, ast.Name, ast.Load, ast.Constant, ast.Attribute, ast.Subscript, ast.List,
            ast.Tuple, ast.Dict, ast.Call, ast.IfExp, *(_BIN.keys()), *(_CMP.keys()),
        )
        if not isinstance(node, allowed):
            raise ExprError(f"조건식에 쓸 수 없는 문법: {type(node).__name__} ({source!r})")
        if isinstance(node, ast.Call) and not (isinstance(node.func, ast.Name) and node.func.id in _FUNCS):
            raise ExprError(f"조건식에서 부를 수 있는 함수: {', '.join(_FUNCS)} ({source!r})")
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            raise ExprError(f"'_'로 시작하는 이름은 쓸 수 없습니다 ({source!r})")
    return tree


def evaluate(source: str, names: dict[str, Any]) -> Any:
    tree = compile_expr(source)
    return _eval(tree.body, names)


def _eval(n: ast.AST, names: dict[str, Any]) -> Any:
    if isinstance(n, ast.Constant):
        return n.value
    if isinstance(n, ast.Name):
        if n.id in names:
            return names[n.id]
        if n.id in _CONSTS:
            return _CONSTS[n.id]
        raise ExprError(f"조건식에 모르는 이름 '{n.id}' (쓸 수 있는 이름: {', '.join(names) or '없음'})")
    if isinstance(n, ast.Attribute):
        return _get(_eval(n.value, names), n.attr)
    if isinstance(n, ast.Subscript):
        return _get(_eval(n.value, names), _eval(n.slice, names))
    if isinstance(n, ast.BoolOp):
        if isinstance(n.op, ast.And):
            val: Any = True
            for v in n.values:
                val = _eval(v, names)
                if not val:
                    return val
            return val
        val = False
        for v in n.values:
            val = _eval(v, names)
            if val:
                return val
        return val
    if isinstance(n, ast.UnaryOp):
        v = _eval(n.operand, names)
        return (not v) if isinstance(n.op, ast.Not) else -v
    if isinstance(n, ast.BinOp):
        return _BIN[type(n.op)](_eval(n.left, names), _eval(n.right, names))
    if isinstance(n, ast.Compare):
        left = _eval(n.left, names)
        for op, comp in zip(n.ops, n.comparators):
            right = _eval(comp, names)
            try:
                ok = _CMP[type(op)](left, right)
            except TypeError:
                ok = False
            if not ok:
                return False
            left = right
        return True
    if isinstance(n, ast.IfExp):
        return _eval(n.body, names) if _eval(n.test, names) else _eval(n.orelse, names)
    if isinstance(n, (ast.List, ast.Tuple)):
        return [_eval(e, names) for e in n.elts]
    if isinstance(n, ast.Dict):
        return {_eval(k, names): _eval(v, names) for k, v in zip(n.keys, n.values)}
    if isinstance(n, ast.Call):
        return _FUNCS[n.func.id](*[_eval(a, names) for a in n.args])
    raise ExprError(f"계산할 수 없는 식: {type(n).__name__}")
