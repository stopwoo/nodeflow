"""mcp.call: MCP 서버의 도구 하나를 부른다 (설계서 15-1).

연결 이름을 고르고 도구를 고르면, 그 도구의 inputSchema로 입력 포트가 생긴다.
화면은 도구를 고를 때 inputSchema를 config.tool_schema에 같이 적어 둔다. 그래서 서버가 꺼져 있어도
포트가 그대로 보이고, 나중에 서버 쪽 도구가 바뀌면 검사에서 경고할 수 있다.
"""

from __future__ import annotations

from nodeflow.core import mcpconn
from nodeflow.core.mcpconn import McpError
from nodeflow.core.node import Context, Node, Port, Result
from nodeflow.core.registry import register


@register("mcp.call")
class McpCallNode(Node):
    label = {"ko": "MCP 도구", "en": "MCP tool"}
    description = {
        "ko": "MCP 서버의 도구 하나를 부른다. 연결과 도구를 고르면 도구의 입력값이 입력 포트가 된다.",
        "en": "Calls one tool on an MCP server. Pick a connection and a tool; the tool's arguments become input ports.",
    }
    category = "외부"
    outputs = {"result": "any", "text": "string", "is_error": "bool"}
    config = {"connection": "demo", "tool": "", "tool_schema": {}, "arguments": {}, "fail_on_error": True}
    config_help = {
        "connection": "MCP 연결 이름. MCP 연결 관리 화면에서 만든 것 중에 고른다 (주소·인증 값은 노드에 적지 않는다)",
        "tool": "부를 도구 이름. 설정 창의 도구 목록에서 고른다",
        "tool_schema": "도구를 고를 때 화면이 적어 두는 inputSchema. 직접 고치지 않는다",
        "arguments": "선 대신 고정으로 넣을 값. 예: {\"kind\": \"usb\"}. 같은 이름의 선이 오면 선 값이 앞선다",
        "fail_on_error": "도구가 오류를 돌려주면 실패로 볼지 (끄면 is_error=true로 다음 노드에 넘긴다)",
    }
    example = {
        "config": {"connection": "demo", "tool": "list_devices"},
        "inputs": {"user_id": "u1"},
        "outputs": {"result": {"user_id": "u1", "devices": [{"device_id": "D-101"}], "count": 1},
                    "text": "{\"user_id\": \"u1\", ...}", "is_error": False},
    }
    ui = {"color": "#059669", "icon": "plug"}  # 화면은 분류 색(외부 초록)으로 그린다 (14-5)
    timeout = 30
    secret_keys = ("connection",)

    # ---- 포트
    def _schema(self) -> dict:
        saved = self.config.get("tool_schema")
        if isinstance(saved, dict) and saved:
            return saved
        # 손으로 쓴 파이프라인(도구 이름만 있음): 서버의 도구 목록에서 찾아 본다 (기억해 둔 목록을 쓴다)
        tool = self._tool_info()
        return (tool or {}).get("inputSchema") or {}

    def _tool_info(self) -> dict | None:
        name = str(self.config.get("tool") or "")
        if not name or self.env is None:
            return None
        try:
            tools = self._client().list_tools()
        except Exception:
            return None
        return next((t for t in tools if t.get("name") == name), None)

    def _client(self) -> mcpconn.Client:
        name = str(self.config.get("connection") or "")
        return mcpconn.Client(name, self.env.secrets.mcp(name))

    def input_ports(self) -> dict[str, Port]:
        fixed = self.config.get("arguments") if isinstance(self.config.get("arguments"), dict) else {}
        ports = {}
        for pname, p in mcpconn.schema_ports(self._schema()).items():
            if pname in fixed:  # 고정값이 있으면 선은 없어도 된다
                ports[pname] = Port(p["type"], required=False, default=fixed[pname], description=p["description"])
            else:
                ports[pname] = Port(p["type"], required=p["required"], description=p["description"])
        return ports

    def output_ports(self) -> dict[str, Port]:
        return {"result": Port("any"), "text": Port("string"), "is_error": Port("bool")}

    # ---- 검사
    def connections(self) -> list[dict]:  # 연결 안 된 노드 표시 (15-5)
        return [{"kind": "mcp", "name": str(self.config.get("connection") or "")}]

    def validate(self) -> list[str]:
        errs = []
        try:
            self.env.secrets.mcp(str(self.config.get("connection") or ""))
        except Exception as e:
            errs.append(str(e))
        if not str(self.config.get("tool") or "").strip():
            errs.append("tool(부를 도구)을 골라야 합니다")
        if not isinstance(self.config.get("arguments") or {}, dict):
            errs.append("arguments는 {이름: 값} 모양이어야 합니다")
        if not isinstance(self.config.get("tool_schema") or {}, dict):
            errs.append("tool_schema는 JSON 객체여야 합니다")
        return errs

    def warnings(self) -> list[str]:
        """서버 쪽 도구가 사라졌거나 inputSchema가 바뀌었으면 알린다 (15-1 '도구가 바뀌었을 때')."""
        name = str(self.config.get("tool") or "")
        conn = self.config.get("connection")
        if not name:
            return []
        try:
            tools = self._client().list_tools()
        except Exception as e:
            return [f"MCP 서버 '{conn}'에서 도구 목록을 받지 못해 도구 '{name}'를 확인하지 못했습니다: {e}"]
        tool = next((t for t in tools if t.get("name") == name), None)
        if tool is None:
            return [f"도구 '{name}'가 MCP 서버 '{conn}'에 없습니다 (사라졌거나 이름이 바뀜). 도구를 다시 고르세요"]
        saved = self.config.get("tool_schema")
        if isinstance(saved, dict) and saved and \
                mcpconn.schema_fingerprint(saved) != mcpconn.schema_fingerprint(tool.get("inputSchema")):
            return [f"도구 '{name}'의 입력 형식(inputSchema)이 서버에서 바뀌었습니다. 도구를 다시 골라 포트를 맞추세요"]
        return []

    # ---- 실행
    def run(self, inputs: dict, ctx: Context) -> Result:
        tool = str(self.config["tool"])
        conn = str(self.config.get("connection") or "")
        meta = {"mcp_server": conn, "mcp_tool": tool}
        args = {**(self.config.get("arguments") or {}), **{k: v for k, v in inputs.items() if v is not None}}
        try:
            res = self._client().call_tool(tool, args, timeout=float(self.timeout or mcpconn.CALL_TIMEOUT))
        except McpError as e:
            return Result.fail(f"MCP '{conn}' 도구 '{tool}': {e}", **meta)
        out = mcpconn.tool_outputs(res)
        if out["is_error"] and self.config.get("fail_on_error", True):
            return Result.fail(f"MCP '{conn}' 도구 '{tool}'가 오류를 돌려줬습니다: {out['text'][:300]}", **meta)
        return Result.ok(out, **meta)
