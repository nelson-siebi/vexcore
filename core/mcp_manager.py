"""Lightweight async MCP (Model Context Protocol) stdio client manager."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from core.config import MCP_CONFIG_PATH


class StdioMCPConnection:
    """Manages a single stdio MCP server process via JSON-RPC 2.0."""

    def __init__(self, name: str, command: str, args: list[str], env: dict[str, str] | None = None) -> None:
        self.name = name
        self.command = command
        self.args = args
        self.env = env or {}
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
                "clientInfo": {"name": "aegis-agent", "version": "0.1.0"},
            },
        )
        await self._notify("notifications/initialized", {})
        resp = await self._request("tools/list", {})
        self.tools = resp.get("tools", [])

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> str:
        resp = await self._request(
            "tools/call", {"name": tool_name, "arguments": arguments}
        )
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

    async def stop(self) -> None:
        if self._reader_task:
            self._reader_task.cancel()
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                self.proc.kill()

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
        return await asyncio.wait_for(fut, timeout=30.0)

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


class MCPManager:
    """Loads MCP servers from mcp_servers.json and exposes them to the ToolRegistry."""

    def __init__(self, config_path: Path = MCP_CONFIG_PATH) -> None:
        self.config_path = config_path
        self.connections: dict[str, StdioMCPConnection] = {}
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
            if cfg.get("disabled"):
                continue
            cmd = cfg.get("command")
            args = cfg.get("args", [])
            env = cfg.get("env", {})
            if not cmd:
                continue
            conn = StdioMCPConnection(name, cmd, args, env)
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
        """Returns (full_name, server_name, tool_name, description, parameters) tuples."""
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
