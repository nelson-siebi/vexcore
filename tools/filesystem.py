"""Filesystem tools with automatic versioning & rollback support."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from core.versioning import VersionManager


def _resolve(path_str: str, workspace_dir: Path) -> Path:
    p = Path(path_str)
    if not p.is_absolute():
        p = (workspace_dir / p).resolve()
    return p


def get_filesystem_tool_specs(
    workspace_dir: Path,
    version_manager: VersionManager | None = None,
) -> list[dict[str, Any]]:
    vm = version_manager or VersionManager()

    async def read_file(path: str, start_line: int = 1, end_line: int | None = None) -> str:
        target = _resolve(path, workspace_dir)
        if not target.exists():
            return f"Erreur : le fichier '{target}' n'existe pas."
        if target.is_dir():
            return f"Erreur : '{target}' est un dossier. Utilise list_dir."
        try:
            if target.suffix.lower() == ".pdf":
                try:
                    from pypdf import PdfReader
                except ImportError:
                    return (
                        "Erreur : le module 'pypdf' n'est pas installé pour lire les PDF. "
                        "Installe-le avec `pip install pypdf`."
                    )
                reader = PdfReader(str(target))
                page_texts: list[str] = []
                for idx, page in enumerate(reader.pages, 1):
                    txt = (page.extract_text() or "").strip()
                    if txt:
                        page_texts.append(f"--- Page {idx}/{len(reader.pages)} ---\n{txt}")
                raw_text = "\n\n".join(page_texts) or "(PDF sans texte extractible — possiblement scanné en image)"
                lines = raw_text.splitlines()
            else:
                lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception as exc:
            return f"Erreur de lecture : {exc}"
        s = max(1, int(start_line))
        e = min(len(lines), int(end_line)) if end_line else min(len(lines), s + 249)
        chunk = [f"{i}: {lines[i - 1]}" for i in range(s, e + 1)]
        header = f"Fichier: {target} (lignes {s}-{e} sur {len(lines)})"
        footer = (
            f"\n...[suite disponible avec start_line={e + 1}]"
            if e < len(lines)
            else ""
        )
        return header + "\n" + "\n".join(chunk) + footer

    async def write_file(path: str, content: str) -> str:
        target = _resolve(path, workspace_dir)
        try:
            old_content = target.read_text(encoding="utf-8", errors="replace") if target.exists() else None
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            snap = vm.record_change(target, "write_file", old_content, content)
            return (
                f"Fichier écrit : {target} (+{snap['added']}/-{snap['removed']} lignes, "
                f"version: {snap['id']})."
            )
        except Exception as exc:
            return f"Erreur d'écriture : {exc}"

    async def edit_file(
        path: str,
        target: str,
        replacement: str,
        start_line: int | None = None,
        end_line: int | None = None,
        allow_multiple: bool = False,
    ) -> str:
        file_path = _resolve(path, workspace_dir)
        if not file_path.exists():
            return f"Erreur : le fichier '{file_path}' n'existe pas."
        if not target:
            return "Erreur : le bloc 'target' ne peut pas être vide."
        old_text = file_path.read_text(encoding="utf-8", errors="replace")

        if start_line is not None or end_line is not None:
            lines = old_text.splitlines(keepends=True)
            s = max(1, int(start_line or 1))
            e = min(len(lines), int(end_line or len(lines)))
            if s > e or s > len(lines):
                return f"Erreur : plage de lignes invalide ({s}-{e} sur {len(lines)} lignes)."
            prefix = "".join(lines[: s - 1])
            window = "".join(lines[s - 1 : e])
            suffix = "".join(lines[e:])
            count = window.count(target)
            if count == 0:
                return f"Erreur : le bloc cible exact n'a pas été trouvé entre les lignes {s} et {e}."
            if count > 1 and not allow_multiple:
                return (
                    f"Erreur : le bloc cible apparaît {count} fois entre les lignes {s} et {e}. "
                    "Ajoute plus de contexte ou passe `allow_multiple=true`."
                )
            new_text = prefix + window.replace(target, replacement) + suffix
        else:
            count = old_text.count(target)
            if count == 0:
                return "Erreur : le bloc cible exact n'a pas été trouvé dans le fichier."
            if count > 1 and not allow_multiple:
                return (
                    f"Erreur : le bloc cible apparaît {count} fois dans '{file_path.name}'. "
                    "Précise `start_line`/`end_line`, ajoute plus de lignes de contexte, "
                    "ou passe `allow_multiple=true` pour toutes les remplacer."
                )
            new_text = old_text.replace(target, replacement)

        file_path.write_text(new_text, encoding="utf-8")
        snap = vm.record_change(file_path, "edit_file", old_text, new_text)
        return (
            f"Fichier modifié : {file_path} ({count} remplacement(s), "
            f"+{snap['added']}/-{snap['removed']} lignes, version: {snap['id']})."
        )

    async def multi_edit(path: str, edits: list[dict[str, Any]]) -> str:
        file_path = _resolve(path, workspace_dir)
        if not file_path.exists():
            return f"Erreur : le fichier '{file_path}' n'existe pas."
        if not edits or not isinstance(edits, list):
            return "Erreur : `edits` doit être une liste non vide de {target, replacement}."

        old_text = file_path.read_text(encoding="utf-8", errors="replace")
        # Atomic validation pass: apply sequentially on an in-memory buffer before writing
        buf = old_text
        for idx, item in enumerate(edits, 1):
            if not isinstance(item, dict) or not item.get("target"):
                return f"Erreur : édition #{idx} invalide (champ 'target' requis)."
            tgt = str(item["target"])
            rep = str(item.get("replacement", ""))
            allow_m = bool(item.get("allow_multiple", False))
            cnt = buf.count(tgt)
            if cnt == 0:
                return f"Erreur (aucune modification écrite) : cible #{idx} introuvable dans '{file_path.name}'."
            if cnt > 1 and not allow_m:
                return (
                    f"Erreur (aucune modification écrite) : cible #{idx} apparaît {cnt} fois dans '{file_path.name}'. "
                    "Ajoute plus de contexte ou passe `allow_multiple: true`."
                )
            buf = buf.replace(tgt, rep)

        file_path.write_text(buf, encoding="utf-8")
        snap = vm.record_change(file_path, "multi_edit", old_text, buf)
        return (
            f"Fichier modifié (multi_edit atomique) : {file_path} ({len(edits)} bloc(s), "
            f"+{snap['added']}/-{snap['removed']} lignes, version: {snap['id']})."
        )

    async def list_dir(path: str = ".") -> str:
        target = _resolve(path, workspace_dir)
        if not target.exists():
            return f"Erreur : le dossier '{target}' n'existe pas."
        if not target.is_dir():
            return f"Erreur : '{target}' n'est pas un dossier."
        entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        lines = []
        for item in entries[:200]:
            if item.name in {".aegis_history"}:
                continue
            tag = "[DIR] " if item.is_dir() else "[FILE]"
            lines.append(f"{tag} {item.name}")
        return f"Contenu de {target} ({len(lines)} éléments) :\n" + "\n".join(lines)

    async def delete_file(path: str) -> str:
        target = _resolve(path, workspace_dir)
        if not target.exists():
            return f"Erreur : '{target}' n'existe pas."
        if target.is_dir():
            return "Erreur : delete_file ne supprime pas les dossiers."
        old_text = target.read_text(encoding="utf-8", errors="replace")
        target.unlink()
        snap = vm.record_change(target, "delete_file", old_text, None)
        return f"Fichier supprimé : {target} (sauvegardé sous version: {snap['id']})."

    async def list_versions(limit: int = 10) -> str:
        snaps = vm.list_snapshots(limit=int(limit))
        if not snaps:
            return "Aucune version enregistrée pour le moment."
        lines = [
            f"- {s['id']} | {s['timestamp']} | {s['action']} | {s['filename']} (+{s['added']}/-{s['removed']})"
            for s in snaps
        ]
        return "Historique des versions :\n" + "\n".join(lines)

    async def restore_version(version_id: str) -> str:
        return vm.restore(version_id)

    return [
        {
            "name": "read_file",
            "description": "Lit le contenu d'un fichier texte avec numéros de lignes.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Chemin du fichier."},
                    "start_line": {"type": "integer", "description": "Ligne de début (1 par défaut)."},
                    "end_line": {"type": "integer", "description": "Ligne de fin optionnelle."},
                },
                "required": ["path"],
            },
            "handler": read_file,
            "risk": "low",
        },
        {
            "name": "write_file",
            "description": "Crée ou remplace entièrement un fichier (sauvegarde automatique d'une version avant écriture).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Chemin du fichier."},
                    "content": {"type": "string", "description": "Contenu complet du fichier."},
                },
                "required": ["path", "content"],
            },
            "handler": write_file,
            "risk": "medium",
        },
        {
            "name": "edit_file",
            "description": (
                "Remplace un bloc de texte exact dans un fichier existant (avec sauvegarde automatique de version). "
                "Exige une occurrence unique par défaut pour éviter les remplacements accidentels."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Chemin du fichier."},
                    "target": {"type": "string", "description": "Texte exact existant à remplacer."},
                    "replacement": {"type": "string", "description": "Nouveau texte de remplacement."},
                    "start_line": {"type": "integer", "description": "Ligne de début optionnelle pour restreindre la recherche."},
                    "end_line": {"type": "integer", "description": "Ligne de fin optionnelle pour restreindre la recherche."},
                    "allow_multiple": {"type": "boolean", "description": "Autoriser le remplacement de plusieurs occurrences identiques (false par défaut)."},
                },
                "required": ["path", "target", "replacement"],
            },
            "handler": edit_file,
            "risk": "medium",
        },
        {
            "name": "multi_edit",
            "description": (
                "Applique atomiquement plusieurs remplacements exacts dans un même fichier en 1 seul appel "
                "(si un bloc échoue, aucune modification n'est écrite ; 1 seul snapshot de version créé)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Chemin du fichier."},
                    "edits": {
                        "type": "array",
                        "description": "Liste ordonnée d'éditions {target, replacement, allow_multiple?}.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "target": {"type": "string", "description": "Bloc exact existant."},
                                "replacement": {"type": "string", "description": "Nouveau texte."},
                                "allow_multiple": {"type": "boolean", "description": "Optionnel (false par défaut)."},
                            },
                            "required": ["target", "replacement"],
                        },
                    },
                },
                "required": ["path", "edits"],
            },
            "handler": multi_edit,
            "risk": "medium",
        },
        {
            "name": "list_dir",
            "description": "Liste les fichiers et sous-dossiers d'un répertoire.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Chemin du dossier ('.' par défaut)."},
                },
            },
            "handler": list_dir,
            "risk": "low",
        },
        {
            "name": "delete_file",
            "description": "Supprime un fichier spécifique (avec sauvegarde automatique permettant la restauration).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Chemin du fichier à supprimer."},
                },
                "required": ["path"],
            },
            "handler": delete_file,
            "risk": "high",
        },
        {
            "name": "list_versions",
            "description": "Liste les dernières versions/snapshots automatiques des fichiers modifiés.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Nombre de versions à afficher (10 par défaut)."},
                },
            },
            "handler": list_versions,
            "risk": "low",
        },
        {
            "name": "restore_version",
            "description": "Restaure un fichier à l'état exact d'une version précédente par son version_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "version_id": {"type": "string", "description": "Identifiant de version (ex: v_1795999_ab12cd)."},
                },
                "required": ["version_id"],
            },
            "handler": restore_version,
            "risk": "medium",
        },
    ]
