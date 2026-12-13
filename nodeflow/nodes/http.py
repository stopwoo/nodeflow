"""http: 외부 API 호출. 인증 키는 secrets.json에서 이름으로 읽는다. (MCP 서버 호출도 JSON-RPC POST로 이 노드를 쓴다)"""

from __future__ import annotations

import json
from urllib.parse import quote

from nodeflow.core.node import Context, Node, Port, Result
from nodeflow.core.registry import register
from nodeflow.core.template import lookup, template_vars, _VAR


@register("http")
class HttpNode(Node):
    label = {"ko": "HTTP 요청", "en": "HTTP request"}
    description = {
        "ko": "HTTP 요청을 보내고 응답 본문과 상태 코드를 돌려준다. URL의 {이름}이 입력 포트가 된다.",
        "en": "Sends an HTTP request and returns the body and status code. Each {name} in the URL becomes an input port.",
    }
    category = "외부"
    outputs = {"body": "any", "status": "number", "headers": "object"}
    inputs = {"body": "any?", "query": "object?"}
    config = {
        "url": "",
        "method": "GET",
        "headers": {},
        "auth_key": "",
        "auth_header": "Authorization",
        "auth_scheme": "Bearer",
        "fail_on_status": True,
    }
    config_help = {
        "url": "요청 주소. {이름} 자리는 같은 이름의 입력 값으로 채워진다",
        "method": "GET, POST, PUT, PATCH, DELETE",
        "headers": "추가 헤더",
        "auth_key": "secrets.json의 keys 이름 (값이 아니라 이름을 적는다)",
        "auth_header": "키를 넣을 헤더 이름",
        "auth_scheme": "키 앞에 붙일 말 (Bearer 등, 비우면 키만)",
        "fail_on_status": "400 이상 응답을 실패로 볼지",
    }
    example = {
        "config": {"url": "https://httpbin.org/get?q={q}", "method": "GET"},
        "inputs": {"q": "hello"},
        "outputs": {"status": 200, "body": {"args": {"q": "hello"}}},
    }
    ui = {"color": "#16a34a", "icon": "globe"}
    timeout = 30
    retry = 1
    secret_keys = ("auth_key",)

    def input_ports(self) -> dict[str, Port]:
        ports = {"body": Port("any", required=False), "query": Port("object", required=False)}
        for name in template_vars(str(self.config.get("url") or "")):
            ports[name] = Port("any")
        return ports

    def validate(self) -> list[str]:
        errs = []
        if not str(self.config.get("url") or "").startswith(("http://", "https://", "{")):
            errs.append("url은 http:// 또는 https:// 로 시작해야 합니다")
        if str(self.config.get("method", "GET")).upper() not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            errs.append("method는 GET, POST, PUT, PATCH, DELETE 중 하나")
        if self.config.get("auth_key"):
            try:
                self.env.secrets.key(self.config["auth_key"])
            except Exception as e:
                errs.append(str(e))
        return errs

    async def run(self, inputs: dict, ctx: Context) -> Result:
        import httpx

        url = _VAR.sub(lambda m: quote(str(lookup(inputs, m.group(1)) or ""), safe=""), self.config["url"])
        headers = dict(self.config.get("headers") or {})
        if self.config.get("auth_key"):
            key = ctx.env.secrets.key(self.config["auth_key"])
            scheme = self.config.get("auth_scheme") or ""
            headers[self.config.get("auth_header") or "Authorization"] = f"{scheme} {key}".strip()
        method = str(self.config.get("method") or "GET").upper()
        body = inputs.get("body")
        kwargs: dict = {"headers": headers, "params": inputs.get("query") or None}
        if body is not None and method != "GET":
            if isinstance(body, (dict, list)):
                kwargs["json"] = body
            else:
                kwargs["content"] = str(body)
        async with httpx.AsyncClient(timeout=None, follow_redirects=True) as client:
            resp = await client.request(method, url, **kwargs)
        try:
            out_body = resp.json() if "json" in resp.headers.get("content-type", "") else resp.text
        except json.JSONDecodeError:
            out_body = resp.text
        outputs = {"body": out_body, "status": resp.status_code, "headers": dict(resp.headers)}
        if self.config.get("fail_on_status", True) and resp.status_code >= 400:
            return Result.fail(f"HTTP {resp.status_code}: {str(resp.text)[:200]}")
        return Result.ok(outputs)
