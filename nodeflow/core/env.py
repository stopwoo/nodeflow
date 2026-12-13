"""도구 전체가 함께 쓰는 것들: 폴더 위치, 파이프라인 불러오기, 비밀값, 상태 저장소, 노드 만들기."""

from __future__ import annotations

import sys
from pathlib import Path

from nodeflow.core import registry
from nodeflow.core.node import Node
from nodeflow.core.pipeline import COMMON_PREFIX, NodeSpec, PipelineLoader
from nodeflow.core.secrets import Secrets
from nodeflow.core.store import RunStore
from nodeflow.core.template import resolve_params

MAX_DEPTH = 10  # subflow 재귀 깊이 상한
MAX_LOOP = 100  # loop 반복 상한의 최댓값
MAX_ASK = 3  # 같은 노드에서 ask 반복 상한


class Env:
    def __init__(
        self,
        root: Path | str = ".",
        pipelines_dir: Path | str | None = None,
        data_dir: Path | str | None = None,
        secrets: Secrets | None = None,
        plugin_dirs: list[Path] | None = None,
    ):
        self.root = Path(root).resolve()
        self.pipelines_dir = Path(pipelines_dir) if pipelines_dir else self.root / "pipelines"
        self.data_dir = Path(data_dir) if data_dir else self.root / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir = self.data_dir / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.loader = PipelineLoader(self.pipelines_dir)
        self.secrets = secrets or Secrets.load(self.root)
        self.store = RunStore(self.data_dir / "runs.db")
        # code 노드가 functions/ 의 함수를 import 할 수 있게
        if str(self.root) not in sys.path:
            sys.path.insert(0, str(self.root))
        registry.load_builtin()
        for folder in plugin_dirs if plugin_dirs is not None else [self.root / "plugins"]:
            registry.load_plugins(folder)

    def node_class(self, type_name: str, config: dict | None = None) -> tuple[type[Node], dict]:
        """노드 종류 찾기. 등록된 클래스가 없으면 공통 노드(common.이름)나 register_as로 등록된 파이프라인을 찾는다."""
        cls = registry.get(type_name)
        if cls is not None:
            return cls, {}
        if type_name.startswith(COMMON_PREFIX):
            ref = self.loader.common_ref(type_name[len(COMMON_PREFIX):], (config or {}).get("version"))
            return registry.get("subflow"), {"pipeline": ref}
        alias = self.loader.aliases().get(type_name)
        if alias:
            return registry.get("subflow"), {"pipeline": alias}
        known = ", ".join(registry.all_types())
        raise ValueError(f"모르는 노드 종류 '{type_name}' (등록된 종류: {known})")

    def child_ref(self, spec: NodeSpec) -> str | None:
        """이 노드가 안에 품은 하위 파이프라인 파일 (subflow, loop, 공통 노드, register_as). 없으면 None."""
        if spec.type in ("subflow", "loop"):
            ref = spec.config.get("pipeline")
            return ref if isinstance(ref, str) and ref and "{{" not in ref else None
        if registry.get(spec.type) is not None:
            return None
        _cls, preset = self.node_class(spec.type, spec.config)
        return preset.get("pipeline")

    def make_node(self, spec: NodeSpec, params: dict | None = None, depth: int = 0) -> Node:
        cls, preset = self.node_class(spec.type, spec.config)
        config = resolve_params({**spec.config, **preset}, params or {})
        node = cls(spec.id, config, self)
        node.depth = depth  # type: ignore[attr-defined]
        return node
