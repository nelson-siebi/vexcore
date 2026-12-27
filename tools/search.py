"""Fast codebase search tools: find_files and grep_search (ripgrep-accelerated with Python fallback)."""

from __future__ import annotations

import asyncio
import fnmatch
import re
import shutil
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


async def _rg_grep(
    rg_bin: str,
    query: str,
    root: Path,
    case_sensitive: bool,
    is_regex: bool,
    file_glob: str | None,
) -> list[str] | None:
    """Runs ripgrep (respects .gitignore automatically) and returns formatted matches or None on failure."""
    cmd = [rg_bin, "--line-number", "--no-heading", "--color=never", "--max-filesize", "1500K"]
    if not case_sensitive:
        cmd.append("--ignore-case")
    if not is_regex:
        cmd.append("--fixed-strings")
    if file_glob:
        cmd.extend(["--glob", file_glob])
    for ignored in (".vexcore", ".aegis_history"):
        cmd.extend(["--glob", f"!{ignored}/**"])
    cmd.extend(["--", query, str(root)])
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
        if proc.returncode not in (0, 1):
            return None
        lines = stdout_b.decode("utf-8", errors="replace").splitlines()
        hits: list[str] = []
        root_prefix = str(root).rstrip("/\\")
        for ln in lines[:80]:
            if root.is_dir() and ln.startswith(root_prefix):
                ln = ln[len(root_prefix) :].lstrip("/\\")
            hits.append(ln[:200])
        return hits
    except Exception:
        return None


def get_search_tool_specs(workspace_dir: Path) -> list[dict[str, Any]]:
    rg_bin = shutil.which("rg")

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
        file_glob: str | None = None,
    ) -> str:
        root = _resolve(path, workspace_dir)
        if not root.exists():
            return f"Erreur : chemin introuvable '{root}'."

        if rg_bin:
            rg_hits = await _rg_grep(rg_bin, query, root, case_sensitive, is_regex, file_glob)
            if rg_hits is not None:
                if not rg_hits:
                    return f"Aucune correspondance pour '{query}' dans {root}."
                suffix = " (tronqué à 80)" if len(rg_hits) >= 80 else ""
                return f"{len(rg_hits)} correspondance(s){suffix} pour '{query}' :\n" + "\n".join(rg_hits)

        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            regex = re.compile(query if is_regex else re.escape(query), flags)
        except re.error as exc:
            return f"Erreur regex : {exc}"

        hits: list[str] = []
        glob_low = file_glob.lower() if file_glob else None
        for f in _iter_files(root):
            rel = str(f.relative_to(root)) if f != root else f.name
            if glob_low and not (fnmatch.fnmatch(f.name.lower(), glob_low) or fnmatch.fnmatch(rel.lower(), glob_low)):
                continue
            try:
                if f.stat().st_size > 1_500_000:
                    continue
                text = f.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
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
            "description": (
                "Recherche rapide (ripgrep si disponible, respecte .gitignore) de texte ou regex dans les fichiers d'un dossier."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Texte ou motif regex à chercher."},
                    "path": {"type": "string", "description": "Fichier ou dossier cible ('.' par défaut)."},
                    "case_sensitive": {"type": "boolean", "description": "Respecter la casse (false par défaut)."},
                    "is_regex": {"type": "boolean", "description": "Traiter query comme regex (false par défaut)."},
                    "file_glob": {"type": "string", "description": "Filtre glob optionnel sur les fichiers (ex: '*.py', '*.ts')."},
                },
                "required": ["query"],
            },
            "handler": grep_search,
            "risk": "low",
        },
    ]
