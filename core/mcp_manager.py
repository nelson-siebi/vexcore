"""Async MCP (Model Context Protocol) client manager supporting stdio (with auto-reconnect) and Streamable HTTP/SSE."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import httpx

from core.config import MCP_CONFIG_PATH, expand_env_str


def _format_mcp_content(resp: dict[str, Any]) -> str:
    content_blocks = resp.get("content", [])
    parts: list[str] = []
    for block in content_blocks:
        if isinstance(block, dict):
            if block.get("type") == "text":
                parts.append(str(block.get("text", "")))
            else:
                parts.append(json.dumps(block, ensure_ascii=False))
        else:
            parts.append(str(block))
    return "\n".join(parts) if parts else json.dumps(resp, ensure_ascii=False)


class StdioMCPConnection:
    """Manages a single stdio MCP server process via JSON-RPC 2.0 with transparent auto-reconnect."""

    def __init__(
        self,
        name: str,
        command: str,
        args: list[str],
        env: dict[str, str] | None = None,
        timeout: float = 45.0,
    ) -> None:
        self.name = name
        self.command = command
        self.args = args
        self.env = env or {}
        self.timeout = max(5.0, min(float(timeout), 300.0))
        self.proc: asyncio.subprocess.Process | None = None
        self._req_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._reader_task: asyncio.Task[None] | None = None
        self.tools: list[dict[str, Any]] = []

    async def start(self) -> None:
        merged_env = {**os.environ, **self.env}
        self.proc = await asyncio.create_subprocess_exec(
            self.command,
            *self.args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=merged_env,
        )
        self._reader_task = asyncio.create_task(self._read_loop())

        # MCP handshake
        await self._request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "vexcore", "version": "1.0.0"},
            },
        )
        await self._notify("notifications/initialized", {})
        resp = await self._request("tools/list", {})
        self.tools = resp.get("tools", [])

    async def _ensure_alive(self) -> None:
        if self.proc is None or self.proc.returncode is not None:
            await self.stop()
            await self.start()

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> str:
        await self._ensure_alive()
        try:
            resp = await self._request(
                "tools/call", {"name": tool_name, "arguments": arguments}
            )
        except Exception:
            # One transparent reconnect attempt if the stdio process crashed mid-call
            if self.proc is None or self.proc.returncode is not None:
                await self.stop()
                await self.start()
                resp = await self._request(
                    "tools/call", {"name": tool_name, "arguments": arguments}
                )
            else:
                raise
        return _format_mcp_content(resp)

    async def stop(self) -> None:
        if self._reader_task:
            self._reader_task.cancel()
            self._reader_task = None
        for fut in self._pending.values():
            if not fut.done():
                fut.cancel()
        self._pending.clear()
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                self.proc.kill()
        self.proc = None

    async def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self.proc or not self.proc.stdin:
            raise RuntimeError(f"Serveur MCP '{self.name}' non démarré.")
        self._req_id += 1
        req_id = self._req_id
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        self.proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        await self.proc.stdin.drain()
        return await asyncio.wait_for(fut, timeout=self.timeout)

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        if not self.proc or not self.proc.stdin:
            return
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        self.proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        await self.proc.stdin.drain()

    async def _read_loop(self) -> None:
        assert self.proc and self.proc.stdout
        while True:
            line = await self.proc.stdout.readline()
            if not line:
                break
            try:
                msg = json.loads(line.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            req_id = msg.get("id")
            if req_id is not None and req_id in self._pending:
                fut = self._pending.pop(req_id)
                if "error" in msg:
                    fut.set_exception(RuntimeError(str(msg["error"])))
                else:
                    fut.set_result(msg.get("result", {}))


class HttpMCPConnection:
    """Manages a remote Streamable HTTP / SSE MCP server via JSON-RPC 2.0."""

    def __init__(
        self,
        name: str,
        url: str,
        headers: dict[str, str] | None = None,
        timeout: float = 45.0,
    ) -> None:
        self.name = name
        self.url = url.strip()
        self.headers = dict(headers or {})
        self.timeout = max(5.0, min(float(timeout), 300.0))
        self.session_id: str | None = None
        self._req_id = 0
        self.tools: list[dict[str, Any]] = []

    async def start(self) -> None:
        await self._request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "vexcore", "version": "1.0.0"},
            },
        )
        await self._notify("notifications/initialized", {})
        resp = await self._request("tools/list", {})
        self.tools = resp.get("tools", [])

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> str:
        resp = await self._request("tools/call", {"name": tool_name, "arguments": arguments})
        return _format_mcp_content(resp)

    async def stop(self) -> None:
        self.session_id = None

    def _build_headers(self) -> dict[str, str]:
        hdrs = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.headers,
        }
        if self.session_id:
            hdrs["Mcp-Session-Id"] = self.session_id
        return hdrs

    @staticmethod
    def _parse_response(resp: httpx.Response) -> dict[str, Any]:
        ctype = resp.headers.get("content-type", "").lower()
        if "text/event-stream" in ctype:
            last_json: dict[str, Any] = {}
            for line in resp.text.splitlines():
                if line.startswith("data:"):
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            last_json = parsed
                    except json.JSONDecodeError:
                        continue
            return last_json
        return resp.json() if resp.text.strip() else {}

    async def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._req_id += 1
        payload = {"jsonrpc": "2.0", "id": self._req_id, "method": method, "params": params}
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            r = await client.post(self.url, headers=self._build_headers(), json=payload)
            r.raise_for_status()
            sid = r.headers.get("mcp-session-id")
            if sid:
                self.session_id = sid
            body = self._parse_response(r)
        if "error" in body:
            raise RuntimeError(str(body["error"]))
        return body.get("result", {})

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        payload = {"jsonrpc": "2.0", "method": method, "params": params}
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(self.url, headers=self._build_headers(), json=payload)
        except Exception:
            pass


class MCPManager:
    """Loads stdio and HTTP/SSE MCP servers from mcp_servers.json and exposes them to the ToolRegistry."""

    def __init__(self, config_path: Path = MCP_CONFIG_PATH) -> None:
        self.config_path = config_path
        self.connections: dict[str, StdioMCPConnection | HttpMCPConnection] = {}
        self.errors: dict[str, str] = {}

    async def load_all(self) -> dict[str, Any]:
        await self.close_all()
        self.errors.clear()

        if not self.config_path.exists():
            return {"connected": [], "errors": {}}

        with self.config_path.open("r", encoding="utf-8") as f:
            data = json.load(f)

        servers = data.get("mcpServers", {})
        for name, cfg in servers.items():
            if not isinstance(cfg, dict) or cfg.get("disabled"):
                continue
            timeout = float(cfg.get("timeout", 45.0))
            url = expand_env_str(cfg.get("url"))
            cmd = cfg.get("command")
            conn: StdioMCPConnection | HttpMCPConnection | None = None
            if isinstance(url, str) and url.strip():
                raw_hdrs = cfg.get("headers") or {}
                hdrs = {str(k): str(expand_env_str(v)) for k, v in raw_hdrs.items()} if isinstance(raw_hdrs, dict) else {}
                conn = HttpMCPConnection(
                    name, url=url.strip(), headers=hdrs, timeout=timeout
                )
            elif isinstance(cmd, str) and cmd.strip():
                raw_env = cfg.get("env") or {}
                env_map = {str(k): str(expand_env_str(v)) for k, v in raw_env.items()} if isinstance(raw_env, dict) else {}
                conn = StdioMCPConnection(
                    name,
                    command=cmd.strip(),
                    args=cfg.get("args", []),
                    env=env_map,
                    timeout=timeout,
                )
            if conn is None:
                continue
            try:
                await conn.start()
                self.connections[name] = conn
            except Exception as exc:
                self.errors[name] = str(exc)
                await conn.stop()

        return {"connected": list(self.connections.keys()), "errors": self.errors}

    async def close_all(self) -> None:
        for conn in self.connections.values():
            await conn.stop()
        self.connections.clear()

    def get_tool_definitions(self) -> list[dict[str, Any]]:
        """Returns tool definition dicts for all connected MCP servers."""
        items: list[dict[str, Any]] = []
        for server_name, conn in self.connections.items():
            for tool in conn.tools:
                items.append(
                    {
                        "full_name": f"mcp__{server_name}__{tool['name']}",
                        "server_name": server_name,
                        "tool_name": tool["name"],
                        "description": f"[MCP:{server_name}] {tool.get('description', '')}",
                        "parameters": tool.get(
                            "inputSchema", {"type": "object", "properties": {}}
                        ),
                    }
                )
        return items

    def get_compact_index(self) -> dict[str, list[str]]:
        """Returns {server_name: [tool_names]} for lightweight Lazy MCP prompting."""
        return {
            server_name: [t["name"] for t in conn.tools]
            for server_name, conn in self.connections.items()
        }

    def get_tool_schema(self, server_name: str, tool_name: str) -> str:
        conn = self.connections.get(server_name)
        if not conn:
            return f"Erreur : serveur MCP '{server_name}' introuvable. Serveurs actifs : {', '.join(self.connections.keys())}"
        for tool in conn.tools:
            if tool["name"] == tool_name:
                return json.dumps(tool, indent=2, ensure_ascii=False)
        available = ", ".join(t["name"] for t in conn.tools)
        return f"Erreur : outil '{tool_name}' introuvable sur '{server_name}'. Disponibles : {available}"

    async def call(self, server_name: str, tool_name: str, arguments: dict[str, Any]) -> str:
        conn = self.connections.get(server_name)
        if not conn:
            return f"Erreur : serveur MCP '{server_name}' non connecté."
        return await conn.call_tool(tool_name, arguments)
