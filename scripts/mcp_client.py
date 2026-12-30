# -*- coding: utf-8 -*-
"""通用 MCP Streamable HTTP 客户端（仅 Python 标准库）。

GitHub Actions 不是 AI Agent，需要直接通过 JSON-RPC 调用远程 MCP：
    initialize -> notifications/initialized -> tools/call

兼容 application/json 与 text/event-stream (SSE) 两种响应；内置超时重试与
指数退避，应对下游偶发 504 / 限流。
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any


class HttpResult:
    def __init__(self, status: int, headers: Any, text: str):
        self.status = status
        self.headers = headers
        self.text = text


def http_post(url: str, headers: dict[str, str], body: dict[str, Any], timeout: int = 60) -> HttpResult:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return HttpResult(resp.status, resp.headers, resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", errors="replace")
        return HttpResult(exc.code, exc.headers, text)


def parse_sse_or_json(resp: HttpResult) -> dict[str, Any]:
    """解析 MCP HTTP 响应：兼容 JSON 与 SSE。"""
    ctype = (resp.headers.get("Content-Type") or "").lower()
    text = resp.text
    if "text/event-stream" in ctype or text.lstrip().startswith(("event:", "data:")):
        messages = []
        for line in text.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if not payload:
                    continue
                try:
                    messages.append(json.loads(payload))
                except json.JSONDecodeError:
                    continue
        if not messages:
            raise RuntimeError(f"MCP SSE 响应中未找到有效 JSON-RPC 消息: {text[:300]}")
        return messages[-1]
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"MCP 响应不是合法 JSON (HTTP {resp.status}): {text[:300]}") from exc


def unwrap_text(result: dict[str, Any]) -> Any:
    """从 tools/call 的 result 中解析 content[0].text 或 structuredContent。"""
    if not isinstance(result, dict):
        raise RuntimeError(f"MCP result 类型异常: {type(result).__name__}")
    payload = result.get("structuredContent")
    if payload is None:
        contents = result.get("content") or []
        texts = [c.get("text", "") for c in contents if isinstance(c, dict) and c.get("type") == "text"]
        if not texts:
            raise RuntimeError(f"MCP result 无文本内容: {json.dumps(result, ensure_ascii=False)[:500]}")
        raw = "\n".join(texts).strip()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"MCP 文本结果不是 JSON: {raw[:500]}") from exc
    return payload


class MCPClient:
    """最小可用的 MCP Streamable HTTP 客户端。"""

    def __init__(self, endpoint: str, auth_header: dict[str, str], timeout: int = 90, retries: int = 3):
        self.endpoint = endpoint
        self.auth_header = dict(auth_header)
        self.timeout = timeout
        self.retries = retries
        self._id = 1
        self._session_id: str | None = None
        self._initialized = False

    def _headers(self) -> dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.auth_header,
        }
        if self._session_id:
            h["Mcp-Session-Id"] = self._session_id
        return h

    def _post(self, body: dict[str, Any], timeout: int | None = None) -> HttpResult:
        return http_post(self.endpoint, self._headers(), body, timeout or self.timeout)

    def _rpc(self, method: str, params: dict[str, Any] | None = None, timeout: int | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": self._id, "method": method}
        self._id += 1
        if params is not None:
            body["params"] = params
        last_err: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                resp = self._post(body, timeout)
                sid = resp.headers.get("Mcp-Session-Id")
                if sid:
                    self._session_id = sid
                if resp.status >= 500 or resp.status == 429:
                    raise RuntimeError(f"MCP HTTP {resp.status}: {resp.text[:200]}")
                msg = parse_sse_or_json(resp)
                if msg.get("error"):
                    raise RuntimeError(f"MCP JSON-RPC 错误: {json.dumps(msg['error'], ensure_ascii=False)[:300]}")
                return msg
            except Exception as exc:
                last_err = exc
                if attempt == self.retries:
                    break
                wait = 1.5 * (attempt + 1)
                print(f"[MCP] {method} 第 {attempt + 1} 次失败({type(exc).__name__}: {exc})，{wait}s 后重试", flush=True)
                time.sleep(wait)
        raise last_err or RuntimeError(f"MCP {method} 调用失败")

    def initialize(self) -> None:
        if self._initialized:
            return
        self._rpc("initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "amz-ads-daily-brief", "version": "1.0"},
        })
        # notifications/initialized 无 id，服务端通常不返回正文
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, timeout=20)
        except Exception:
            pass
        self._initialized = True

    def call_tool(self, name: str, arguments: dict[str, Any], timeout: int | None = None) -> tuple[Any, bool]:
        """返回 (业务 payload, is_error)。"""
        self.initialize()
        msg = self._rpc("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
        result = msg.get("result") or {}
        is_error = bool(result.get("isError"))
        return unwrap_text(result), is_error
