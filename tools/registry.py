"""Modular Tool Registry with Lazy MCP, built-in tools, search tools, and Python extensions."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, Awaitable, Callable

from core.config import ROOT_DIR
from core.findings import FindingsManager
from core.mcp_manager import MCPManager
from core.scope import ScopeManager
from core.versioning import VersionManager
from tools.cyber import get_cyber_tool_specs
from tools.filesystem import get_filesystem_tool_specs
from tools.human import get_human_and_meta_tool_specs
from tools.media import get_media_and_skills_tool_specs
from tools.pty_session import PTYManager, get_pty_tool_specs
from tools.search import get_search_tool_specs
from tools.subagent import SubagentRunner, get_subagent_tool_specs
from tools.tasks import TaskManager, get_task_tool_specs
from tools.terminal import get_terminal_tool_specs
from tools.web import get_web_tool_specs


class ToolRegistry:
    """Central registry of all tools callable by the LLM."""

    def __init__(
        self,
        workspace_dir: Path,
        mcp_manager: MCPManager,
        ask_user_cb: Callable[[str], Awaitable[str]],
        reload_mcp_cb: Callable[[], Awaitable[str]],
        plan_cb: Callable[[list[dict[str, str]]], Awaitable[None]] | None = None,
        choices_cb: Callable[[str, list[str]], Awaitable[str]] | None = None,
        focus_cb: Callable[[str], Awaitable[None]] | None = None,
        version_manager: VersionManager | None = None,
        task_manager: TaskManager | None = None,
        subagent_runner: SubagentRunner | None = None,
        scope_manager: ScopeManager | None = None,
        findings_manager: FindingsManager | None = None,
        pty_manager: PTYManager | None = None,
    ) -> None:
        self.workspace_dir = workspace_dir
        self.mcp_manager = mcp_manager
        self.ask_user_cb = ask_user_cb
        self.reload_mcp_cb = reload_mcp_cb
        self.plan_cb = plan_cb
        self.choices_cb = choices_cb
        self.focus_cb = focus_cb
        self.version_manager = version_manager or VersionManager()
        self.task_manager = task_manager or TaskManager()
        self.subagent_runner = subagent_runner
        self.scope_manager = scope_manager or ScopeManager()
        self.findings_manager = findings_manager or FindingsManager()
        self.pty_manager = pty_manager or PTYManager()
        self._tools: dict[str, dict[str, Any]] = {}
        self.loaded_extensions: list[str] = []

    def register(self, spec: dict[str, Any]) -> None:
        self._tools[spec["name"]] = spec

    def load_builtin_tools(self) -> None:
        for spec in get_terminal_tool_specs(self.workspace_dir):
            self.register(spec)
        for spec in get_pty_tool_specs(self.workspace_dir, self.pty_manager):
            self.register(spec)
        for spec in get_task_tool_specs(self.workspace_dir, self.task_manager):
            self.register(spec)
        for spec in get_filesystem_tool_specs(self.workspace_dir, self.version_manager):
            self.register(spec)
        for spec in get_search_tool_specs(self.workspace_dir):
            self.register(spec)
        for spec in get_web_tool_specs(self.scope_manager):
            self.register(spec)
        for spec in get_cyber_tool_specs(
            self.workspace_dir, self.scope_manager, self.findings_manager
        ):
            self.register(spec)
        for spec in get_media_and_skills_tool_specs(self.workspace_dir):
            self.register(spec)
        if self.subagent_runner:
            for spec in get_subagent_tool_specs(self.subagent_runner):
                self.register(spec)
        for spec in get_human_and_meta_tool_specs(
            self.ask_user_cb,
            self.reload_mcp_cb,
            self.plan_cb,
            self.choices_cb,
            self.focus_cb,
        ):
            self.register(spec)

    def update_workspace(self, new_dir: Path) -> None:
        if new_dir == self.workspace_dir:
            return
        self.workspace_dir = new_dir
        self.load_builtin_tools()

    def load_extensions(self) -> None:
        """Auto-discovers and loads Python extensions from the extensions/ directory."""
        ext_dir = ROOT_DIR / "extensions"
        if not ext_dir.exists():
            return
        self.loaded_extensions.clear()
        for py_file in sorted(ext_dir.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            try:
                spec = importlib.util.spec_from_file_location(
                    f"vexcore_ext_{py_file.stem}", py_file
                )
                if spec and spec.loader:
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    if hasattr(module, "register_tools"):
                        module.register_tools(self)
                        self.loaded_extensions.append(py_file.stem)
            except Exception as exc:
                print(f"[Extension Warning] Impossible de charger '{py_file.name}': {exc}")

    def sync_mcp_tools(self) -> None:
        """Registers lightweight On-Demand MCP tools (mcp_list, mcp_get_schema, mcp_call)."""
        for key in ("mcp_list", "mcp_get_schema", "mcp_call"):
            self._tools.pop(key, None)

        async def mcp_list() -> str:
            idx = self.mcp_manager.get_compact_index()
            if not idx:
                return "Aucun serveur MCP connecté actuellement. Vérifie `mcp_servers.json` ou appelle `reload_mcp`."
            lines = [
                f"- {srv} ({len(tools)} outils) : {', '.join(tools)}"
                for srv, tools in idx.items()
            ]
            return "Serveurs MCP connectés :\n" + "\n".join(lines)

        async def mcp_get_schema(server: str, tool: str) -> str:
            return self.mcp_manager.get_tool_schema(server, tool)

        async def mcp_call(server: str, tool: str, arguments: dict[str, Any] | None = None) -> str:
            return await self.mcp_manager.call(server, tool, arguments or {})

        self.register(
            {
                "name": "mcp_list",
                "description": "Liste en direct les serveurs MCP actuellement connectés et les noms de leurs outils disponibles.",
                "parameters": {"type": "object", "properties": {}},
                "handler": mcp_list,
                "risk": "low",
            }
        )
        self.register(
            {
                "name": "mcp_get_schema",
                "description": "Lit le schéma JSON exact (paramètres requis/optionnels) d'un outil MCP avant de l'appeler.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "server": {"type": "string", "description": "Nom du serveur MCP (ex: github)."},
                        "tool": {"type": "string", "description": "Nom exact de l'outil MCP."},
                    },
                    "required": ["server", "tool"],
                },
                "handler": mcp_get_schema,
                "risk": "low",
            }
        )
        self.register(
            {
                "name": "mcp_call",
                "description": "Exécute un outil d'un serveur MCP connecté en passant son nom et ses arguments.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "server": {"type": "string", "description": "Nom du serveur MCP (ex: github)."},
                        "tool": {"type": "string", "description": "Nom exact de l'outil MCP."},
                        "arguments": {
                            "type": "object",
                            "description": "Arguments JSON de l'outil MCP.",
                        },
                    },
                    "required": ["server", "tool"],
                },
                "handler": mcp_call,
                "risk": "medium",
            }
        )

    def get_openai_schemas(self, only: set[str] | None = None) -> list[dict[str, Any]]:
        schemas = []
        for tool in self._tools.values():
            if only is not None and tool["name"] not in only:
                continue
            schemas.append(
                {
                    "type": "function",
                    "function": {
                        "name": tool["name"],
                        "description": tool["description"],
                        "parameters": tool.get(
                            "parameters", {"type": "object", "properties": {}}
                        ),
                    },
                }
            )
        return schemas

    def assess_risk(self, name: str, arguments: dict[str, Any]) -> str:
        tool = self._tools.get(name)
        if not tool:
            return "low"
        if "risk_fn" in tool and callable(tool["risk_fn"]):
            return str(tool["risk_fn"](arguments))
        return str(tool.get("risk", "medium"))

    async def execute(self, name: str, arguments: dict[str, Any]) -> str:
        tool = self._tools.get(name)
        if not tool:
            return f"Erreur : outil inconnu '{name}'. Outils disponibles : {', '.join(self._tools.keys())}"
        try:
            return str(await tool["handler"](**arguments))
        except TypeError as exc:
            return f"Erreur d'arguments pour '{name}' : {exc}"
        except Exception as exc:
            return f"Erreur d'exécution de '{name}' : {exc}"

    def list_tool_names(self) -> list[str]:
        return sorted(self._tools.keys())

    def get_tools_catalog(self) -> list[tuple[str, str]]:
        return [
            (name, str(self._tools[name].get("description", "")))
            for name in sorted(self._tools.keys())
        ]
