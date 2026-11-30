"""Fast pure-Python codebase search tools: find_files and grep_search."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import Any

_IGNORED_DIRS = {
    ".git",
    ".vexcore",
    ".aegis_history",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
}


def _resolve(path_str: str, workspace_dir: Path) -> Path:
    p = Path(path_str)
    if not p.is_absolute():
        p = (workspace_dir / p).resolve()
    return p


def _iter_files(root: Path):
    if root.is_file():
        yield root
        return
    for item in root.rglob("*"):
        if any(part in _IGNORED_DIRS for part in item.parts):
            continue
        if item.is_file():
            yield item


def get_search_tool_specs(workspace_dir: Path) -> list[dict[str, Any]]:
    async def find_files(pattern: str = "*", path: str = ".") -> str:
        root = _resolve(path, workspace_dir)
        if not root.exists():
            return f"Erreur : chemin introuvable '{root}'."
        matches: list[str] = []
        pat_low = pattern.lower()
        for f in _iter_files(root):
            rel = str(f.relative_to(root)) if f != root else f.name
            if fnmatch.fnmatch(f.name.lower(), pat_low) or fnmatch.fnmatch(rel.lower(), pat_low):
                matches.append(rel)
                if len(matches) >= 150:
                    break
        if not matches:
            return f"Aucun fichier trouvé pour le motif '{pattern}' dans {root}."
        return f"{len(matches)} fichier(s) trouvé(s) dans {root} :\n" + "\n".join(matches)

    async def grep_search(
        query: str,
        path: str = ".",
        case_sensitive: bool = False,
        is_regex: bool = False,
    ) -> str:
        root = _resolve(path, workspace_dir)
        if not root.exists():
            return f"Erreur : chemin introuvable '{root}'."

        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            regex = re.compile(query if is_regex else re.escape(query), flags)
        except re.error as exc:
            return f"Erreur regex : {exc}"

        hits: list[str] = []
        for f in _iter_files(root):
            try:
                if f.stat().st_size > 1_500_000:
                    continue
                text = f.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            rel = str(f.relative_to(root)) if f != root else f.name
            for lineno, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    snippet = line.strip()[:160]
                    hits.append(f"{rel}:{lineno}: {snippet}")
                    if len(hits) >= 80:
                        return f"80+ correspondances (tronqué) pour '{query}' :\n" + "\n".join(hits)

        if not hits:
            return f"Aucune correspondance pour '{query}' dans {root}."
        return f"{len(hits)} correspondance(s) pour '{query}' :\n" + "\n".join(hits)

    return [
        {
            "name": "find_files",
            "description": "Recherche rapidement des fichiers par motif glob (ex: '*.py', '*config*') dans un dossier.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Motif glob (ex: '*.py', '*.json')."},
                    "path": {"type": "string", "description": "Dossier de départ ('.' par défaut)."},
                },
            },
            "handler": find_files,
            "risk": "low",
        },
        {
            "name": "grep_search",
            "description": "Recherche rapide de texte ou d'expression régulière dans le contenu des fichiers d'un dossier.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Texte ou motif regex à chercher."},
                    "path": {"type": "string", "description": "Fichier ou dossier cible ('.' par défaut)."},
                    "case_sensitive": {"type": "boolean", "description": "Respecter la casse (false par défaut)."},
                    "is_regex": {"type": "boolean", "description": "Traiter query comme regex (false par défaut)."},
                },
                "required": ["query"],
            },
            "handler": grep_search,
            "risk": "low",
        },
    ]
