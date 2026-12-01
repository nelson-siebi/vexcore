"""Smoke tests for VexCore core, modular prompts/skills, Lazy MCP, search tools, and Web UI."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import ConfigManager
from core.engine import AgentEngine
from core.llm import LLMClient
from core.prompts import build_system_prompt, discover_skills
from ui.web.server import create_app


async def run_tests() -> None:
    cfg = ConfigManager()
    events: list[tuple[str, dict]] = []

    async def on_ev(t: str, p: dict) -> None:
        events.append((t, p))

    async def on_app(name: str, args: dict, risk: str) -> bool:
        return True

    async def on_q(q: str) -> str:
        return "ok"

    eng = AgentEngine(cfg, on_ev, on_app, on_q)
    await eng.initialize()

    tools = eng.registry.list_tool_names()
    for required in (
        "run_command",
        "run_background",
        "manage_task",
        "read_file",
        "write_file",
        "edit_file",
        "find_files",
        "grep_search",
        "search_web",
        "fetch_url",
        "invoke_subagent",
        "update_focus",
        "update_plan",
        "ask_choices",
        "ask_user",
        "list_versions",
        "restore_version",
        "reload_mcp",
        "mcp_list",
        "mcp_get_schema",
        "mcp_call",
        "system_info",
    ):
        assert required in tools, f"Outil manquant : {required}"

    # Verify background task start + status + kill
    bg_out = await eng.registry.execute("run_background", {"command": "python -c \"import time; print('BG_ALIVE'); time.sleep(5)\""})
    assert "Tâche démarrée en arrière-plan" in bg_out, bg_out
    bg_list = await eng.registry.execute("manage_task", {"action": "list"})
    assert "bg_" in bg_list, bg_list

    # Verify Lazy MCP: if MCP connected, only mcp_get_schema & mcp_call are in schemas (not 26 raw mcp__ tools!)
    assert not any(t.startswith("mcp__") for t in tools), "Lazy MCP devrait remplacer les outils mcp__ directs"

    # Verify search tools against VexCore root directory (independent of user's active workspace)
    root = str(Path(__file__).resolve().parent.parent)
    found = await eng.registry.execute("find_files", {"pattern": "*.md", "path": root})
    assert "README.md" in found and "SKILL.md" in found, found
    grepped = await eng.registry.execute("grep_search", {"query": "VexCore", "path": f"{root}/prompts"})
    assert "01_identity.md" in grepped, grepped

    # Verify skills discovery & modular prompt assembly
    skills = discover_skills()
    assert len(skills) >= 3, skills
    sys_prompt = build_system_prompt(
        workspace_dir=cfg.workspace_dir,
        extensions=eng.registry.loaded_extensions,
        tools_catalog=eng.registry.get_tools_catalog(),
    )
    assert "VexCore" in sys_prompt and "system-diagnostic" in sys_prompt
    assert "mcp_list" in tools and "mcp_get_schema" in tools and "mcp_call" in tools

    # Verify fallback parser
    sample = (
        "Verification.\n"
        "<tool_call>"
        + json.dumps({"name": "run_command", "arguments": {"command": "whoami"}})
        + "</tool_call>"
    )
    txt, calls = LLMClient._extract_fallback_tool_calls(sample)
    assert txt == "Verification." and len(calls) == 1

    app = create_app(cfg)
    assert app is not None

    await eng.shutdown()
    print(
        f"ALL CHECKS PASSED! ({len(tools)} outils légers, {len(skills)} skills, "
        f"{len(eng.mcp.connections)} serveur(s) MCP en Lazy mode)"
    )


if __name__ == "__main__":
    asyncio.run(run_tests())
