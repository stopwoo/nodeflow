"""명령줄 실행.

  nodeflow run storage_stop_request --input user_id=u1 [-i]
  nodeflow resume <run_id> --answer "사유 글"            (기다리는 곳이 하나일 때)
  nodeflow resume <run_id> --answer pick_device=D-101    (어디에 줄 답인지 적을 때)
  nodeflow validate <파이프라인>
  nodeflow runs | show <run_id> | types | seed-demo | serve
  nodeflow common                                        (공통 노드와 버전 목록)
  nodeflow publish <파이프라인> --name approval_line --version 1.1   (공통 노드 새 버전으로 올리기)
  nodeflow guide [-o docs/pipeline_json_guide.md]        (AI에게 줄 작성 안내 한 장)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from nodeflow.core.engine import Engine, RunError
from nodeflow.core.env import Env
from nodeflow.core.pipeline import PipelineError, build_graph


def _root() -> Path:
    return Path(os.environ.get("NODEFLOW_ROOT") or Path.cwd())


def ensure_demo_db(env: Env) -> None:
    from nodeflow.demo import seed_demo

    seed_demo(env.secrets.connection("demo"))


def _pairs(items: list[str] | None) -> dict:
    out = {}
    for item in items or []:
        if "=" not in item:
            raise SystemExit(f"'{item}': 이름=값 형식으로 적어 주세요")
        k, _, v = item.partition("=")
        out[k.strip()] = v
    return out


def _answers(items: list[str] | None, waiting: list[str]):
    if not items:
        return None
    if len(items) == 1 and len(waiting) == 1:
        item = items[0]
        k, sep, v = item.partition("=")
        if sep and k.strip() in waiting:
            return {k.strip(): v}
        return item
    return _pairs(items)


def _dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def _print_run(rec: dict, shown: int = 0) -> int:
    status = rec["status"]
    messages = rec.get("messages") or []
    for m in messages[shown:]:
        print(f"  [{'알림' if m.get('type') == 'notify' else '종료'}] {m.get('message')}")
    print(f"\n[{rec['run_id']}] {rec['pipeline']}@{rec['version']} → {status}")
    if status == "done" and rec.get("ended_by"):
        print(f"end 노드 '{rec['ended_by']}'에서 끝났습니다: {rec.get('message')}")
    if status == "done":
        print("출력:", _dump(rec["outputs"]))
    elif status == "waiting":
        for path, q in (rec.get("questions") or {}).items():
            print(f"  ? {path}: {q.get('message')}")
            for i, c in enumerate(q.get("choices") or [], 1):
                print(f"      {i}) {c['label']}  [{c['value']}]")
        print(f"  이어 가기: nodeflow resume {rec['run_id']} --answer \"답\"")
    elif status == "failed":
        print("실패:", rec.get("message"))
    return len(messages)


async def _interactive(engine: Engine, rec: dict) -> dict:
    shown = 0
    while rec["status"] == "waiting":
        shown = _print_run(rec, shown)
        answers = {}
        for path, q in rec["questions"].items():
            try:
                answers[path] = input(f"{path}> ")
            except EOFError:
                return rec
        rec = await engine.resume(rec["run_id"], answers)
    return rec


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog="nodeflow", description="노드 기반 파이프라인 도구")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="파이프라인 실행")
    p.add_argument("pipeline")
    p.add_argument("--input", "-I", action="append", help="이름=값 (여러 번)")
    p.add_argument("--context", "-C", action="append", help="공용 정보 이름=값 (예: user_id=u1)")
    p.add_argument("-i", "--interactive", action="store_true", help="질문이 나오면 바로 답하며 끝까지")
    p = sub.add_parser("resume", help="답을 넣고 이어 가기")
    p.add_argument("run_id")
    p.add_argument("--answer", "-a", action="append", help="답 하나, 또는 경로=답")
    p.add_argument("-i", "--interactive", action="store_true")
    p = sub.add_parser("validate", help="실행 전 검사만")
    p.add_argument("pipeline")
    sub.add_parser("runs", help="Run 목록")
    p = sub.add_parser("show", help="Run 상태와 노드 로그")
    p.add_argument("run_id")
    sub.add_parser("types", help="등록된 노드 종류")
    sub.add_parser("seed-demo", help="연습용 가짜 DB 만들기")
    sub.add_parser("common", help="공통 노드와 버전 목록")
    p = sub.add_parser("publish", help="파이프라인을 공통 노드의 새 버전으로 올리기")
    p.add_argument("pipeline")
    p.add_argument("--name", help="공통 노드 이름 (없으면 파이프라인 name)")
    p.add_argument("--version", help="버전 (없으면 파이프라인 version)")
    p = sub.add_parser("guide", help="AI에게 줄 파이프라인 JSON 작성 안내 만들기")
    p.add_argument("-o", "--output", help="저장할 파일 (없으면 화면에 출력)")
    p = sub.add_parser("serve", help="웹 화면 서버 실행")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    args = ap.parse_args(argv)

    if args.cmd == "serve":
        import uvicorn

        from nodeflow.server.app import create_app

        print(f"웹 화면: http://{args.host}:{args.port}")
        uvicorn.run(create_app(_root()), host=args.host, port=args.port)
        return 0

    env = Env(_root())
    engine = Engine(env)
    try:
        if args.cmd == "run":
            ensure_demo_db(env)
            rec = asyncio.run(engine.run(args.pipeline, _pairs(args.input), _pairs(args.context)))
            if args.interactive:
                rec = asyncio.run(_interactive(engine, rec))
            _print_run(rec)
            return 0 if rec["status"] != "failed" else 1
        if args.cmd == "resume":
            existing = env.store.get(args.run_id)
            if existing is None:
                raise RunError(f"Run '{args.run_id}'이 없습니다")
            answers = _answers(args.answer, existing.get("waiting") or [])
            if answers is None and not args.interactive:
                raise RunError("--answer로 답을 주세요")

            async def go():
                rec = await engine.resume(args.run_id, answers) if answers is not None else existing
                return await _interactive(engine, rec) if args.interactive else rec

            rec = asyncio.run(go())
            _print_run(rec)
            return 0 if rec["status"] != "failed" else 1
        if args.cmd == "validate":
            pipeline = env.loader.load(args.pipeline)
            graph, rep = build_graph(pipeline, env, own_ref=env.loader.ref_of(env.loader.resolve(args.pipeline)))
            for w in rep.warnings:
                print("경고:", w)
            if rep.ok:
                print(f"검사 통과: {pipeline.name}@{pipeline.version} (노드 {len(pipeline.nodes)}개, 선 {len(pipeline.edges)}개)")
                return 0
            print(f"검사 실패: {pipeline.name}")
            for e in rep.errors:
                print("  -", e)
            return 1
        if args.cmd == "runs":
            for r in env.store.list():
                print(f"{r['run_id']}  {r['status']:8}  {r['pipeline']}@{r['version']}  {r['updated_at']}")
            return 0
        if args.cmd == "show":
            rec = env.store.get(args.run_id)
            if rec is None:
                raise RunError(f"Run '{args.run_id}'이 없습니다")
            summary = {k: rec.get(k) for k in ("run_id", "pipeline", "version", "status", "current_node", "waiting",
                                                "inputs", "outputs", "message", "history")}
            if rec.get("state"):
                summary["values"] = rec["state"].get("values")
                summary["ask_count"] = rec["state"].get("ask_count")
            print(_dump(summary))
            print("\n--- 노드 로그 ---")
            for e in engine.logs(args.run_id):
                if "event" in e:
                    print(f"{e['ts']}  == {e['event']} ==")
                    continue
                line = f"{e['ts']}  {e.get('status', ''):6} {e.get('node_id')} ({e.get('node_type')})"
                if e.get("route"):
                    line += f" → {e['route']}"
                if e.get("elapsed_ms") is not None:
                    line += f"  {e['elapsed_ms']}ms"
                if e.get("error"):
                    line += f"  에러: {e['error']}"
                print(line)
            return 0
        if args.cmd == "types":
            from nodeflow.core import registry

            from nodeflow.core.node import pick_text

            for t, cls in registry.all_types().items():
                print(f"{t:16} {pick_text(cls.label):10} {pick_text(cls.description)}")
            for alias, file in env.loader.aliases().items():
                print(f"{alias:16} (subflow: {file})")
            for c in env.loader.common_list():
                print(f"{c['type']:16} {pick_text(c.get('label')):10} (공통 노드, 버전 {', '.join(c['versions'])})")
            return 0
        if args.cmd == "common":
            from nodeflow.core.node import pick_text

            for c in env.loader.common_list():
                print(f"{c['type']:24} 최신 {c['latest']:6} 버전: {', '.join(c['versions'])}  {pick_text(c.get('label'))}")
            return 0
        if args.cmd == "publish":
            pipeline = env.loader.load(args.pipeline)
            graph, rep = build_graph(pipeline, env)
            if graph is None:
                raise PipelineError("검사를 통과한 파이프라인만 공통 노드로 올릴 수 있습니다", rep.errors)
            ref = env.loader.publish_common(args.name or pipeline.name, pipeline, args.version)
            print(f"공통 노드로 올렸습니다: {ref}  (type: common.{args.name or pipeline.name})")
            return 0
        if args.cmd == "guide":
            from nodeflow.guide import build_guide

            text = build_guide(env)
            if args.output:
                out = Path(args.output)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(text, encoding="utf-8")
                print(f"저장했습니다: {out}")
            else:
                print(text)
            return 0
        if args.cmd == "seed-demo":
            ensure_demo_db(env)
            print("가짜 DB 준비 완료:", env.secrets.connection("demo"))
            return 0
    except PipelineError as e:
        print(f"오류: {e}")
        for err in e.errors:
            if err != str(e):
                print("  -", err)
        return 1
    except RunError as e:
        print(f"오류: {e}")
        return 1
    finally:
        env.store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
