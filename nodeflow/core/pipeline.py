"""파이프라인 JSON 읽기·쓰기·검사 (설계서 3장, 5장 '실행 전 검사')."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from nodeflow.core.node import Node, Port, parse_ports, texts, types_compatible

if TYPE_CHECKING:
    from nodeflow.core.env import Env

IN, OUT = "$in", "$out"
_ID = re.compile(r"^[A-Za-z_가-힣][\w가-힣-]*$")
COMMON_DIR = "common"  # pipelines/common/<이름>/<버전>.json : 공통 노드 (버전별로 따로 둔다)
COMMON_PREFIX = "common."  # 파이프라인에서 공통 노드를 부르는 type 앞머리: "common.approval_line"
_COMMON_NAME = re.compile(r"^[A-Za-z_][\w-]*$")
_VERSION = re.compile(r"^[\w.-]+$")

# 표시 이름·설명: {"ko": "실행", "en": "Run"} (글자 하나만 적으면 한국어)
Texts = dict[str, str] | str | None


class NodeSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    type: str
    label: Texts = None  # 화면에 보일 이름 (없으면 노드 종류 이름)
    description: Texts = None  # 마우스를 올리면 보일 설명
    config: dict[str, Any] = Field(default_factory=dict)
    retry: int | None = None
    timeout: float | None = None
    note: str | None = None
    pos: list[float] | None = None  # 화면에서의 위치 [x, y]
    size: list[float] | None = None  # 화면에서 바꾼 크기 [너비, 높이] (없으면 내용에 맞춤)
    collapsed: bool | None = None  # 화면에서 제목만 보이게 접었는지


class Edge(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_: str = Field(alias="from")
    to: str


class Pipeline(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    version: str = "1.0"
    label: Texts = None  # 화면에 보일 이름 (위쪽 콤보, 경로)
    description: Texts = ""
    register_as: str | None = None  # 이 이름으로 노드처럼 쓸 수 있게 등록 (subflow)
    inputs: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)  # 부모 subflow가 덮어쓸 수 있는 설정값
    start: str | None = None
    nodes: list[NodeSpec] = Field(default_factory=list)
    edges: list[Edge] = Field(default_factory=list)
    layout: dict[str, list[float]] = Field(default_factory=dict)  # $in, $out 위치

    @field_validator("version", mode="before")
    @classmethod
    def _version_str(cls, v: Any) -> str:
        return str(v)

    def node(self, node_id: str) -> NodeSpec | None:
        for n in self.nodes:
            if n.id == node_id:
                return n
        return None

    def to_json(self) -> dict:
        return self.model_dump(by_alias=True, exclude_none=True)

    def input_ports(self) -> dict[str, Port]:
        return parse_ports(self.inputs)

    def output_ports(self) -> dict[str, Port]:
        return parse_ports(self.outputs)


class PipelineError(Exception):
    def __init__(self, message: str, errors: list[str] | None = None):
        super().__init__(message)
        self.errors = errors or [message]


def parse_pipeline(data: dict, source: str = "") -> Pipeline:
    try:
        return Pipeline.model_validate(data)
    except ValidationError as e:
        errs = []
        for err in e.errors():
            loc = ".".join(str(x) for x in err["loc"])
            errs.append(f"{loc}: {err['msg']}")
        raise PipelineError(f"{source or '파이프라인'} 형식 오류", errs) from None


@dataclass
class Endpoint:
    node: str
    port: str | None
    path: list[str]

    @property
    def text(self) -> str:
        return ".".join([self.node] + ([self.port] if self.port else []) + self.path)


def parse_endpoint(text: str) -> Endpoint:
    """"노드id.포트[.칸.칸]" 을 나눈다. 포트 없이 노드id만 쓰면 '순서만 잇는 선'이다."""
    parts = text.strip().split(".")
    return Endpoint(parts[0], parts[1] if len(parts) > 1 else None, parts[2:])


class PipelineLoader:
    """pipelines/ 폴더에서 파이프라인 파일을 찾는다. 부를 때마다 새로 읽어 최신 버전을 쓴다."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    def resolve(self, ref: str) -> Path:
        p = Path(ref)
        candidates = [p] if p.is_absolute() else [self.folder / ref, self.folder / f"{ref}.json", Path.cwd() / ref]
        for c in candidates:
            if c.is_file():
                return c
        raise PipelineError(f"파이프라인 파일 '{ref}'을 찾을 수 없습니다 (폴더: {self.folder})")

    def ref_of(self, path: Path) -> str:
        """저장용 이름: pipelines 폴더 안이면 파일 이름만."""
        path = Path(path).resolve()
        try:
            return path.relative_to(self.folder.resolve()).as_posix()
        except ValueError:
            return str(path)

    def load(self, ref: str) -> Pipeline:
        path = self.resolve(ref)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise PipelineError(f"{path.name}: JSON 문법 오류 ({e.msg}, {e.lineno}번째 줄)") from None
        return parse_pipeline(data, path.name)

    def save(self, ref: str, pipeline: Pipeline) -> Path:
        name = ref if ref.endswith(".json") else f"{ref}.json"
        if "/" in name or "\\" in name or name.startswith("."):
            raise PipelineError("파이프라인 파일 이름에는 폴더를 넣을 수 없습니다")
        path = self.folder / name
        self.folder.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(pipeline.to_json(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path

    def list(self) -> list[dict]:
        out = []
        for f in sorted(self.folder.glob("*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                out.append({
                    "file": f.name,
                    "name": data.get("name", f.stem),
                    "version": str(data.get("version", "")),
                    "label": texts(data.get("label")),
                    "description": texts(data.get("description")),
                    "register_as": data.get("register_as"),
                    "draft": not data.get("nodes"),  # 노드가 하나도 없으면 미완성 (13-12 빈 서브플로우)
                })
            except Exception as e:  # 깨진 파일도 목록에는 보여 준다
                out.append({"file": f.name, "name": f.stem, "error": str(e)})
        return out

    def aliases(self) -> dict[str, str]:
        """register_as로 노드처럼 등록된 파이프라인: 노드 type -> 파일 이름."""
        return {p["register_as"]: p["file"] for p in self.list() if p.get("register_as")}

    # ------------------------------------------------------------ 공통 노드 (13-5)

    @property
    def common_dir(self) -> Path:
        return self.folder / COMMON_DIR

    def common_versions(self, name: str) -> list[str]:
        d = self.common_dir / name
        if not _COMMON_NAME.match(name) or not d.is_dir():
            return []
        return sorted((f.stem for f in d.glob("*.json")), key=version_key)

    def common_ref(self, name: str, version: str | None = None) -> str:
        """공통 노드 한 버전의 파일 위치. 버전을 안 적으면 최신."""
        versions = self.common_versions(name)
        if not versions:
            raise PipelineError(f"공통 노드 '{name}'이 없습니다 (폴더: {self.common_dir})")
        v = str(version) if version not in (None, "") else versions[-1]
        if v not in versions:
            raise PipelineError(f"공통 노드 '{name}'에 버전 {v}이 없습니다 (있는 버전: {', '.join(versions)})")
        return f"{COMMON_DIR}/{name}/{v}.json"

    def common_list(self) -> list[dict]:
        out = []
        if not self.common_dir.is_dir():
            return out
        for d in sorted(self.common_dir.iterdir()):
            versions = self.common_versions(d.name)
            if not versions:
                continue
            item: dict[str, Any] = {"name": d.name, "type": COMMON_PREFIX + d.name, "versions": versions,
                                    "latest": versions[-1]}
            try:
                p = self.load(self.common_ref(d.name))
                item.update(label=texts(p.label), description=texts(p.description))
            except PipelineError as e:
                item["error"] = str(e)
            out.append(item)
        return out

    def publish_common(self, name: str, pipeline: Pipeline, version: str | None = None) -> str:
        """파이프라인을 공통 노드의 새 버전으로 올린다. 이미 있는 버전은 고칠 수 없다 (쓰는 화면이 모두 바뀌므로)."""
        if not _COMMON_NAME.match(name or ""):
            raise PipelineError("공통 노드 이름은 영문·숫자·_·- 로만 적습니다 (예: approval_line)")
        v = str(version or pipeline.version)
        if not _VERSION.match(v) or v.startswith("."):
            raise PipelineError(f"버전 '{v}'은 쓸 수 없습니다 (예: 1.0, 1.1)")
        if v in self.common_versions(name):
            raise PipelineError(
                f"공통 노드 '{name}'의 버전 {v}은 이미 있습니다. 이미 올린 버전은 고칠 수 없으니 새 버전 번호로 올리세요",
                [f"있는 버전: {', '.join(self.common_versions(name))}"],
            )
        data = pipeline.to_json()
        data["version"] = v
        data.pop("register_as", None)  # 공통 노드는 common.<이름> 으로만 부른다
        path = self.common_dir / name / f"{v}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return self.ref_of(path)


def version_key(v: str) -> tuple:
    """'1.10'이 '1.9'보다 뒤에 오도록 숫자로 비교한다."""
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"[.-]", str(v)))


# ---------------------------------------------------------------- 검사


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    conn: dict[str, dict] = field(default_factory=dict)  # 노드 id -> 연결 상태 (15-5). 문제없는 노드는 없음

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return {"ok": self.ok, "errors": self.errors, "warnings": self.warnings, "conn": self.conn}


@dataclass
class Graph:
    """검사를 통과한 파이프라인의 실행용 모양."""

    pipeline: Pipeline
    nodes: dict[str, Node]
    specs: dict[str, NodeSpec]
    edges: list[tuple[Endpoint, Endpoint]]
    in_ports: dict[str, Port]
    out_ports: dict[str, Port]

    def incoming(self, node_id: str) -> list[tuple[Endpoint, Endpoint]]:
        return [(s, d) for s, d in self.edges if d.node == node_id]

    def outgoing_ports(self, node_id: str) -> frozenset:
        return frozenset(s.port for s, d in self.edges if s.node == node_id and s.port)


def build_graph(pipeline: Pipeline, env: "Env", params: dict | None = None, depth: int = 0,
                own_ref: str | None = None) -> tuple[Graph | None, Report]:
    """실행 전 검사. 하나라도 어긋나면 Graph 없이 Report.errors를 돌려준다."""
    rep = Report()
    if depth == 0:  # 맨 위에서 한 번만: 안에 품은 파이프라인을 층층이 따라가며 순환·깊이를 본다
        from nodeflow.core.nesting import check_nesting

        errs, warns = check_nesting(pipeline, env, own_ref)
        rep.errors.extend(errs)
        rep.warnings.extend(warns)
    try:
        in_ports = pipeline.input_ports()
        out_ports = pipeline.output_ports()
    except ValueError as e:
        rep.errors.append(f"inputs/outputs: {e}")
        return None, rep

    merged_params = {**pipeline.params, **(params or {})}
    nodes: dict[str, Node] = {}
    specs: dict[str, NodeSpec] = {}
    for i, spec in enumerate(pipeline.nodes):
        where = f"nodes[{i}] '{spec.id}'"
        if not _ID.match(spec.id) or spec.id.startswith("$"):
            rep.errors.append(f"{where}: 노드 id는 글자·숫자·_·- 로만 (점, 빈칸, $ 금지)")
            continue
        if spec.id in specs:
            rep.errors.append(f"{where}: 같은 id가 두 번 있습니다")
            continue
        specs[spec.id] = spec
        try:
            node = env.make_node(spec, merged_params, depth=depth)
        except Exception as e:
            rep.errors.append(f"{where}: {e}")
            continue
        try:
            problems = node.validate()
            node.input_ports(), node.output_ports()
        except Exception as e:
            problems = [str(e)]
        for p in problems:
            rep.errors.append(f"{where} ({spec.type}): {p}")
        # 연결 안 된 노드 (15-5): 비연결은 실행을 막고, 일부 비연결은 경고만 한다
        from nodeflow.core.connstatus import node_status

        status = node_status(env, node)
        if status:
            rep.conn[spec.id] = status
            if status["state"] == "off":
                if not problems:  # 연결 이름이 없다는 설정 오류가 이미 있으면 같은 말을 또 하지 않는다
                    rep.errors.append(f"{where} ({spec.type}): {status['message']}")
                    problems = [status["message"]]
            else:
                rep.warnings.append(f"{where}: {status['message']}")
        if not problems:
            nodes[spec.id] = node
            try:
                rep.warnings.extend(f"{where}: {w}" for w in node.warnings())
            except Exception:
                pass

    # 1) start 노드
    if not pipeline.start:
        rep.errors.append("start: 시작 노드가 정해지지 않았습니다")
    elif pipeline.start not in specs:
        rep.errors.append(f"start: 시작 노드 '{pipeline.start}'가 nodes에 없습니다")

    # 2) 연결의 양 끝, 3) 타입
    edges: list[tuple[Endpoint, Endpoint]] = []
    for i, e in enumerate(pipeline.edges):
        where = f"edges[{i}] {e.from_} -> {e.to}"
        src, dst = parse_endpoint(e.from_), parse_endpoint(e.to)
        s_type = _source_type(src, nodes, specs, in_ports, rep, where)
        d_type = _target_type(dst, nodes, specs, out_ports, rep, where)
        if s_type is None or d_type is None:
            continue
        if d_type != "*" and not types_compatible(s_type, d_type):
            rep.errors.append(f"{where}: 타입이 맞지 않습니다 ({s_type} -> {d_type})")
            continue
        edges.append((src, dst))

    # 4) 필수 입력에 연결이나 기본값이 있는가
    fed: dict[str, set] = {}
    for s, d in edges:
        fed.setdefault(d.node, set()).add(d.port)
    for nid, node in nodes.items():
        for pname, port in node.input_ports().items():
            if port.required and port.default is None and pname not in fed.get(nid, set()):
                rep.errors.append(f"'{nid}.{pname}': 꼭 필요한 입력인데 연결도 기본값도 없습니다")
    for pname in out_ports:
        if pname not in fed.get(OUT, set()):
            rep.errors.append(f"'$out.{pname}': 파이프라인 출력에 연결된 선이 없습니다")

    # 5) 순환 (loop 노드 밖에서 되돌아가는 화살표)
    cycle = _find_cycle(list(specs), edges)
    if cycle:
        rep.errors.append("순환: " + " -> ".join(cycle) + "  (반복은 loop 노드로 감싸세요)")

    # 경고: 어디서도 닿지 않는 노드
    reach = _reachable({IN} | ({pipeline.start} if pipeline.start else set()), edges, nodes, specs)
    for nid in specs:
        if nid not in reach:
            rep.warnings.append(f"'{nid}': start나 $in에서 닿지 않는 노드입니다 (들어오는 선이 없으면 처음에 바로 실행됨)")

    if rep.errors:
        return None, rep
    return Graph(pipeline, nodes, specs, edges, in_ports, out_ports), rep


def _source_type(ep: Endpoint, nodes, specs, in_ports, rep: Report, where: str) -> str | None:
    if ep.node == IN:
        if ep.port not in in_ports:
            rep.errors.append(f"{where}: 파이프라인 입력 '{ep.port}'이 inputs에 없습니다 (있는 것: {', '.join(in_ports) or '없음'})")
            return None
        return "any" if ep.path else in_ports[ep.port].type
    if ep.node == OUT:
        rep.errors.append(f"{where}: $out은 선의 끝에만 올 수 있습니다")
        return None
    if ep.node not in specs:
        rep.errors.append(f"{where}: 노드 '{ep.node}'가 없습니다")
        return None
    node = nodes.get(ep.node)
    if node is None:
        return None  # 노드 자체 오류는 이미 기록됨
    if ep.port is None:
        rep.errors.append(f"{where}: 선의 시작에는 출력 포트를 적어야 합니다 (예: {ep.node}.out)")
        return None
    outs = node.output_ports()
    exits = node.exit_names()
    if ep.port in exits:
        return "any"
    if ep.port not in outs:
        have = ", ".join(list(outs) + exits) or "없음"
        rep.errors.append(f"{where}: '{ep.node}'에 출력 포트 '{ep.port}'이 없습니다 (있는 것: {have})")
        return None
    return "any" if ep.path else outs[ep.port].type


def _target_type(ep: Endpoint, nodes, specs, out_ports, rep: Report, where: str) -> str | None:
    if ep.path:
        rep.errors.append(f"{where}: 선의 끝은 '노드.포트'까지만 적습니다")
        return None
    if ep.node == OUT:
        if ep.port not in out_ports:
            rep.errors.append(f"{where}: 파이프라인 출력 '{ep.port}'이 outputs에 없습니다")
            return None
        return out_ports[ep.port].type
    if ep.node == IN:
        rep.errors.append(f"{where}: $in은 선의 시작에만 올 수 있습니다")
        return None
    if ep.node not in specs:
        rep.errors.append(f"{where}: 노드 '{ep.node}'가 없습니다")
        return None
    node = nodes.get(ep.node)
    if node is None:
        return None
    if ep.port is None:
        return "*"  # 값 없이 순서만 잇는 선
    ins = node.input_ports()
    if ep.port not in ins:
        rep.errors.append(f"{where}: '{ep.node}'에 입력 포트 '{ep.port}'이 없습니다 (있는 것: {', '.join(ins) or '없음'})")
        return None
    return ins[ep.port].type


def _find_cycle(ids: list[str], edges) -> list[str] | None:
    adj: dict[str, list[str]] = {i: [] for i in ids}
    for s, d in edges:
        if s.node in adj and d.node in adj:
            adj[s.node].append(d.node)
    color: dict[str, int] = {}
    stack: list[str] = []

    def dfs(u: str) -> list[str] | None:
        color[u] = 1
        stack.append(u)
        for v in adj[u]:
            if color.get(v) == 1:
                return stack[stack.index(v):] + [v]
            if not color.get(v):
                found = dfs(v)
                if found:
                    return found
        stack.pop()
        color[u] = 2
        return None

    for i in ids:
        if not color.get(i):
            found = dfs(i)
            if found:
                return found
    return None


def _reachable(seeds: set, edges, nodes, specs) -> set:
    seen = set(seeds)
    changed = True
    while changed:
        changed = False
        for s, d in edges:
            if s.node in seen and d.node not in seen:
                seen.add(d.node)
                changed = True
    return seen
