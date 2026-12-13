import asyncio
import json
import shutil
from pathlib import Path

import pytest

from nodeflow.core.engine import Engine
from nodeflow.core.env import Env
from nodeflow.core.secrets import Secrets
from nodeflow.demo import seed_demo

ROOT = Path(__file__).resolve().parents[1]


class Kit:
    """테스트마다 새 폴더: 파이프라인 사본, 가짜 DB, Run 저장소."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.pipelines = tmp / "pipelines"
        shutil.copytree(ROOT / "pipelines", self.pipelines)
        secrets = Secrets(
            {
                "connections": {"demo": f"sqlite:///{(tmp / 'demo.db').as_posix()}"},
                "keys": {"TEST_API_KEY": "super-secret-value-123"},
                "llm": {},
            },
            root=tmp,
        )
        self.env = Env(ROOT, pipelines_dir=self.pipelines, data_dir=tmp / "data", secrets=secrets)
        seed_demo(secrets.connection("demo"))
        self.engine = Engine(self.env)

    def write(self, name: str, pipeline: dict) -> str:
        (self.pipelines / name).write_text(json.dumps(pipeline, ensure_ascii=False), encoding="utf-8")
        return name

    def run(self, ref: str, inputs: dict | None = None) -> dict:
        return asyncio.run(self.engine.run(ref, inputs or {}))

    def resume(self, run_id: str, answers) -> dict:
        return asyncio.run(self.engine.resume(run_id, answers))

    def logs(self, run_id: str) -> list[dict]:
        return [e for e in self.engine.logs(run_id) if "node_id" in e]


@pytest.fixture
def kit(tmp_path):
    k = Kit(tmp_path)
    yield k
    k.env.store.close()
