"""Automatic file versioning & rollback manager for Aegis Agent."""

from __future__ import annotations

import difflib
import json
import time
import uuid
from pathlib import Path
from typing import Any

from core.config import ROOT_DIR

HISTORY_DIR = ROOT_DIR / ".vexcore" / "history"
INDEX_FILE = HISTORY_DIR / "index.json"


class VersionManager:
    """Creates automatic snapshots & diffs before any file mutation, with 1-click rollback."""

    def __init__(self, history_dir: Path = HISTORY_DIR) -> None:
        self.history_dir = history_dir
        self.index_file = history_dir / "index.json"
        self.history_dir.mkdir(parents=True, exist_ok=True)
        if not self.index_file.exists():
            self._save_index([])

    def _load_index(self) -> list[dict[str, Any]]:
        try:
            return json.loads(self.index_file.read_text(encoding="utf-8"))
        except Exception:
            return []

    def _save_index(self, entries: list[dict[str, Any]]) -> None:
        # Keep most recent 100 snapshots
        self.index_file.write_text(
            json.dumps(entries[-100:], indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def record_change(
        self,
        file_path: Path,
        action: str,
        old_content: str | None,
        new_content: str | None,
    ) -> dict[str, Any]:
        snap_id = f"v_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        backup_file = self.history_dir / f"{snap_id}.bak"
        existed = old_content is not None
        if existed:
            backup_file.write_text(old_content or "", encoding="utf-8")

        old_lines = (old_content or "").splitlines()
        new_lines = (new_content or "").splitlines()
        diff_lines = list(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=f"avant/{file_path.name}",
                tofile=f"apres/{file_path.name}",
                lineterm="",
            )
        )
        added = sum(1 for l in diff_lines if l.startswith("+") and not l.startswith("+++"))
        removed = sum(1 for l in diff_lines if l.startswith("-") and not l.startswith("---"))

        entry = {
            "id": snap_id,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "file": str(file_path),
            "filename": file_path.name,
            "action": action,
            "existed": existed,
            "added": added,
            "removed": removed,
            "diff": "\n".join(diff_lines[:120]),
        }
        entries = self._load_index()
        entries.append(entry)
        self._save_index(entries)
        return entry

    def list_snapshots(self, limit: int = 30) -> list[dict[str, Any]]:
        return list(reversed(self._load_index()[-limit:]))

    def restore(self, snap_id: str) -> str:
        entries = self._load_index()
        target = next((e for e in entries if e["id"] == snap_id), None)
        if not target:
            return f"Erreur : snapshot '{snap_id}' introuvable."

        file_path = Path(target["file"])
        backup_file = self.history_dir / f"{snap_id}.bak"

        if not target["existed"]:
            if file_path.exists():
                file_path.unlink()
            return f"Restauré ({snap_id}) : fichier '{file_path.name}' supprimé (n'existait pas avant)."

        if not backup_file.exists():
            return f"Erreur : fichier de sauvegarde manquant pour '{snap_id}'."

        old_text = backup_file.read_text(encoding="utf-8")
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(old_text, encoding="utf-8")
        return f"Restauré ({snap_id}) : '{file_path.name}' remis à son état précédent."
