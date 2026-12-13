"""파이프라인 안의 파이프라인(subflow·loop·공통 노드)을 층으로 따라가며 검사한다 (설계서 13-2).

- 순환 금지: A 안에 B, B 안에 다시 A가 들어가면 실행 전에(저장할 때) 막고 이유를 알려 준다.
- 깊이 상한: MAX_DEPTH(기본 10)단계를 넘으면 막는다. 4단계를 넘으면 읽기 어렵다고 경고만 한다.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from nodeflow.core.pipeline import Pipeline, PipelineError

if TYPE_CHECKING:
    from nodeflow.core.env import Env

READABLE_DEPTH = 4


def child_refs(pipeline: Pipeline, env: "Env") -> list[tuple[str, str]]:
    """이 파이프라인이 안에 품은 하위 파이프라인: [(노드 id, 파일 위치)]. 못 찾는 것은 건너뛴다 (다른 검사가 알려 줌)."""
    out = []
    for spec in pipeline.nodes:
        try:
            ref = env.child_ref(spec)
        except Exception:
            continue
        if ref:
            out.append((spec.id, ref))
    return out


def reach_of(env: "Env", ref: str) -> list[str]:
    """ref 파일 안에 (몇 층을 거쳐서라도) 들어 있는 하위 파이프라인 파일 전부. 순환이 있어도 멈춘다."""
    loader = env.loader

    def key(r: str) -> str:
        try:
            return loader.ref_of(loader.resolve(r))
        except PipelineError:
            return r

    seen: set[str] = set()
    todo = [ref]
    while todo:
        cur = todo.pop()
        try:
            p = loader.load(cur)
        except PipelineError:
            continue
        for _nid, child in child_refs(p, env):
            k = key(child)
            if k not in seen:
                seen.add(k)
                todo.append(child)
    return sorted(seen)


def check_nesting(pipeline: Pipeline, env: "Env", own_ref: str | None = None) -> tuple[list[str], list[str]]:
    from nodeflow.core.env import MAX_DEPTH

    errors: list[str] = []
    warnings: list[str] = []
    loader = env.loader

    def key(ref: str) -> str:
        try:
            return loader.ref_of(loader.resolve(ref))
        except PipelineError:
            return ref

    root = key(own_ref) if own_ref else f"<{pipeline.name}>"
    height: dict[str, int] = {}  # 이미 다 본 파일 -> 그 아래 층 수
    reported: set[tuple] = set()

    def walk(p: Pipeline, me: str, stack: list[str]) -> int:
        deepest = 0
        for _nid, ref in child_refs(p, env):
            k = key(ref)
            if k in stack:
                loop = stack[stack.index(k):] + [k]
                sig = tuple(sorted(set(loop)))
                if sig not in reported:
                    reported.add(sig)
                    if len(loop) == 2:
                        errors.append(f"subflow 순환: {k} 안에 자기 자신이 들어 있습니다. 파이프라인은 자기를 품을 수 없습니다")
                    else:
                        chain = ", ".join(f"{a} 안에 {b}" for a, b in zip(loop, loop[1:-1]))
                        errors.append(f"subflow 순환: {chain}, {loop[-2]} 안에 다시 {loop[-1]}가 들어 있습니다 "
                                      f"({' → '.join(loop)}). 이렇게 돌면 끝나지 않아 저장할 수 없습니다")
                continue
            if k not in height:
                try:
                    child = loader.load(ref)
                except PipelineError:
                    continue  # 없는 파일은 노드 검사에서 알려 준다
                height[k] = walk(child, k, stack + [k])
            deepest = max(deepest, height[k] + 1)
        return deepest

    depth = walk(pipeline, root, [root])
    if depth > MAX_DEPTH:
        errors.append(f"subflow가 {depth}단계까지 들어갑니다. 깊이 상한은 {MAX_DEPTH}단계입니다")
    elif depth > READABLE_DEPTH:
        warnings.append(f"subflow가 {depth}단계까지 들어갑니다. 사람이 읽기 좋은 건 3~4단계까지입니다")
    return errors, warnings
