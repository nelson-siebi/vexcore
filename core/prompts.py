"""Modular system prompt loader assembling prompts/, rules/, skills index, and Lazy MCP index."""

from __future__ import annotations

import platform
import re
from pathlib import Path
from typing import Iterable

from core.config import MCP_CONFIG_PATH, ROOT_DIR

PROMPTS_DIR = ROOT_DIR / "prompts"
RULES_DIR = ROOT_DIR / "rules"
SKILLS_DIR = ROOT_DIR / "skills"
VEXCORE_DIR = ROOT_DIR / ".vexcore"
SCRATCH_DIR = VEXCORE_DIR / "scratch"
ARTIFACTS_DIR = VEXCORE_DIR / "artifacts"


def ensure_vexcore_dirs() -> None:
    SCRATCH_DIR.mkdir(parents=True, exist_ok=True)
    ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)


def _read_markdown_folder(folder: Path) -> str:
    if not folder.exists():
        return ""
    parts: list[str] = []
    for md_file in sorted(folder.glob("*.md")):
        content = md_file.read_text(encoding="utf-8", errors="replace").strip()
        if content:
            parts.append(content)
    return "\n\n".join(parts)


def discover_skills() -> list[dict[str, str]]:
    """Scans skills/*/SKILL.md and extracts name, description, and path."""
    if not SKILLS_DIR.exists():
        return []
    skills: list[dict[str, str]] = []
    for skill_file in sorted(SKILLS_DIR.glob("*/SKILL.md")):
        text = skill_file.read_text(encoding="utf-8", errors="replace")
        name = skill_file.parent.name
        desc = ""
        fm = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
        if fm:
            block = fm.group(1)
            m_name = re.search(r"^name:\s*(.+)$", block, re.MULTILINE)
            m_desc = re.search(r"^description:\s*(.+)$", block, re.MULTILINE)
            if m_name:
                name = m_name.group(1).strip().strip("\"'")
            if m_desc:
                desc = m_desc.group(1).strip().strip("\"'")
        skills.append({"name": name, "description": desc, "path": str(skill_file)})
    return skills


def build_system_prompt(
    workspace_dir: Path,
    mcp_index: dict[str, list[str]] | None = None,
    extensions: Iterable[str] = (),
    tools_catalog: Iterable[tuple[str, str]] = (),
    fallback_tool_instructions: bool = False,
) -> str:
    ensure_vexcore_dirs()
    os_name = platform.system()
    os_release = platform.release()
    shell_name = "PowerShell" if os_name == "Windows" else "Bash"
    ext_list = ", ".join(extensions) if extensions else "aucune"

    # 1. Core prompts/*.md + rules/*.md
    base_prompts = _read_markdown_folder(PROMPTS_DIR)
    rules_text = _read_markdown_folder(RULES_DIR)

    # 2. Compact Skills index (loaded on demand with read_file)
    skills = discover_skills()
    skills_block = (
        "\n".join(
            f"- **{s['name']}** (`{s['path']}`) : {s['description']}" for s in skills
        )
        if skills
        else "- Aucun skill installé."
    )

    # 3. Compact Lazy MCP index (server -> tool names only, saving thousands of tokens!)
    mcp_index = mcp_index or {}
    if mcp_index:
        mcp_block = "\n".join(
            f"- **{srv}** ({len(tlist)} outils) : {', '.join(tlist)}"
            for srv, tlist in mcp_index.items()
        )
    else:
        mcp_block = "- Aucun serveur MCP connecté actuellement."

    # 4. Compact 1-line tool names (full schemas are already sent via API `tools`, saving ~1500 tokens/turn!)
    tool_names_line = ", ".join(name for name, _ in tools_catalog) or "standards"

    sections = [
        base_prompts,
        f"""## Environnement actuel
- OS : {os_name} {os_release} ({shell_name})
- Workspace : {workspace_dir}
- Scratch : {SCRATCH_DIR} | Artifacts : {ARTIFACTS_DIR}
- Config MCP : {MCP_CONFIG_PATH}
- Extensions : {ext_list}
- Outils natifs : {tool_names_line}""",
        f"## Serveurs MCP (Lazy MCP : `mcp_get_schema` puis `mcp_call`)\n{mcp_block}",
        f"## Skills (lis `SKILL.md` avec `read_file` si pertinent)\n{skills_block}",
    ]

    if rules_text:
        sections.append(rules_text)

    if fallback_tool_instructions:
        sections.append(
            """## Format de secours d'appel d'outils (si nécessaire)
Privilégie toujours les appels d'outils (`tool_calls`) natifs de l'API. Si ton serveur ne les supporte pas, émets :
<tool_call>
{"name": "nom_de_l_outil", "arguments": {"arg1": "valeur"}}
</tool_call>"""
        )

    return "\n\n".join(s.strip() for s in sections if s and s.strip())
