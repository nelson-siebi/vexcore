"""Persistent conversation session manager stored in .vexcore/sessions/."""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

from core.config import ROOT_DIR

SESSIONS_DIR = ROOT_DIR / ".vexcore" / "sessions"


class SessionManager:
    """Saves, lists, loads, renames, and deletes persistent chat sessions."""

    def __init__(self, sessions_dir: Path = SESSIONS_DIR) -> None:
        self.sessions_dir = sessions_dir
        self.sessions_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, session_id: str) -> Path:
        safe = "".join(c for c in session_id if c.isalnum() or c in ("_", "-"))
        return self.sessions_dir / f"{safe}.json"

    def create(self, title: str = "Nouvelle discussion", workspace_dir: str = "") -> dict[str, Any]:
        now = time.time()
        sid = f"conv_{int(now)}_{uuid.uuid4().hex[:6]}"
        data: dict[str, Any] = {
            "id": sid,
            "title": title,
            "created_at": now,
            "updated_at": now,
            "workspace_dir": workspace_dir,
            "messages": [],
        }
        self.save(data)
        return data

    def save(self, session_data: dict[str, Any]) -> None:
        session_data["updated_at"] = time.time()
        # Strip base64 images from saved messages if huge to keep JSON files fast & lightweight
        p = self._path(session_data["id"])
        p.write_text(json.dumps(session_data, indent=2, ensure_ascii=False), encoding="utf-8")

    def load(self, session_id: str) -> dict[str, Any] | None:
        p = self._path(session_id)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None

    def list_sessions(self, limit: int = 40) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for f in self.sessions_dir.glob("*.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                items.append(
                    {
                        "id": data["id"],
                        "title": data.get("title", "Discussion"),
                        "updated_at": data.get("updated_at", 0),
                        "message_count": len(data.get("messages", [])),
                    }
                )
            except Exception:
                continue
        items.sort(key=lambda x: x["updated_at"], reverse=True)
        return items[:limit]

    def rename(self, session_id: str, new_title: str) -> dict[str, Any] | None:
        data = self.load(session_id)
        if not data:
            return None
        data["title"] = new_title.strip()[:80] or data["title"]
        self.save(data)
        return data

    def delete(self, session_id: str) -> bool:
        p = self._path(session_id)
        if p.exists():
            p.unlink()
            return True
        return False

    @staticmethod
    def auto_title(first_user_text: str) -> str:
        clean = " ".join(first_user_text.strip().split())
        if len(clean) <= 44:
            return clean or "Nouvelle discussion"
        return clean[:44].rstrip() + "…"
