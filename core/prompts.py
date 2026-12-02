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
    extensions: Iterable[str] = (),
    tools_catalog: Iterable[tuple[str, str]] = (),
    fallback_tool_instructions: bool = False,
    approval_mode: str = "smart",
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

    # 3. Compact 1-line tool names (full schemas are sent via API `tools`; MCP is discovered on demand via mcp_list!)
    tool_names_line = ", ".join(name for name, _ in tools_catalog) or "standards"

    mode_note = (
        "- Mode d'exécution : **AUTOMATIQUE (`auto`)** — L'utilisateur a explicitement autorisé l'exécution directe de toutes les commandes, audits et actions demandées. **N'appelle JAMAIS `ask_user` ni `ask_choices` pour demander une confirmation ou autorisation**, et ne demande rien en texte : exécute directement de bout en bout (ne sollicite l'utilisateur qu'en cas de mot de passe privé manquant, 2FA ou CAPTCHA)."
        if approval_mode == "auto"
        else f"- Mode d'exécution : `{approval_mode}` (les validations d'outils sont gérées automatiquement par VexCore)."
    )

    sections = [
        base_prompts,
        f"""## Environnement actuel
- OS : {os_name} {os_release} ({shell_name})
- Workspace : {workspace_dir}
- Scratch : {SCRATCH_DIR} | Artifacts : {ARTIFACTS_DIR}
- Config MCP : {MCP_CONFIG_PATH}
- Extensions : {ext_list}
- Outils : {tool_names_line}
{mode_note}""",
        f"## Skills (lis `SKILL.md` avec `read_file` si pertinent)\n{skills_block}",
    ]

    if rules_text:
        sections.append(rules_text)

    # 4. Persistent per-project memory (VEXCORE.md in active workspace, like CLAUDE.md)
    project_mem = workspace_dir / "VEXCORE.md"
    if project_mem.exists() and project_mem.is_file():
        mem_text = project_mem.read_text(encoding="utf-8", errors="replace").strip()
        if mem_text:
            if len(mem_text) > 3000:
                mem_text = mem_text[:3000] + "\n...[VEXCORE.md tronqué]"
            sections.append(f"## Mémoire du projet (`VEXCORE.md`)\n{mem_text}")

    if fallback_tool_instructions:
        sections.append(
            """## Format de secours d'appel d'outils (si nécessaire)
Privilégie toujours les appels d'outils (`tool_calls`) natifs de l'API. Si ton serveur ne les supporte pas, émets :
<tool_call>
{"name": "nom_de_l_outil", "arguments": {"arg1": "valeur"}}
</tool_call>"""
        )

    return "\n\n".join(s.strip() for s in sections if s and s.strip())
