"""Configuration manager for VexCore."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config.json"
MCP_CONFIG_PATH = ROOT_DIR / "mcp_servers.json"


DEFAULT_CONFIG: dict[str, Any] = {
    "active_profile": "colab",
    "approval_mode": "smart",  # smart | ask_all | auto
    "max_iterations": 25,
    "workspace_dir": ".",
    "web": {"host": "127.0.0.1", "port": 8000},
    "profiles": {
        "colab": {
            "label": "Google Colab (vLLM / Ollama)",
            "base_url": "http://localhost:11434/v1",
            "api_key": "colab-token",
            "model": "qwen2.5-coder:14b",
            "temperature": 0.2,
            "supports_vision": False,
            "fallback_tool_parsing": True,
        }
    },
}


class ConfigManager:
    """Loads, validates, and persists runtime configuration."""

    def __init__(self, path: Path = CONFIG_PATH) -> None:
        self.path = path
        self.data: dict[str, Any] = {}
        self.load()

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            self.data = json.loads(json.dumps(DEFAULT_CONFIG))
            self.save()
        else:
            with self.path.open("r", encoding="utf-8") as f:
                self.data = json.load(f)
        return self.data

    def save(self) -> None:
        with self.path.open("w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2, ensure_ascii=False)

    @property
    def active_profile_name(self) -> str:
        return self.data.get("active_profile", "colab")

    @property
    def active_profile(self) -> dict[str, Any]:
        profiles = self.data.get("profiles", {})
        name = self.active_profile_name
        if name not in profiles:
            name = next(iter(profiles))
            self.data["active_profile"] = name
        return profiles[name]

    @property
    def approval_mode(self) -> str:
        return self.data.get("approval_mode", "smart")

    @approval_mode.setter
    def approval_mode(self, mode: str) -> None:
        if mode not in {"smart", "ask_all", "auto"}:
            raise ValueError(f"Invalid approval_mode: {mode}")
        self.data["approval_mode"] = mode
        self.save()

    @property
    def max_iterations(self) -> int:
        return int(self.data.get("max_iterations", 25))

    @property
    def workspace_dir(self) -> Path:
        raw = self.data.get("workspace_dir", ".")
        p = Path(raw)
        if not p.is_absolute():
            p = (ROOT_DIR / p).resolve()
        return p

    def set_workspace_dir(self, path_str: str) -> Path:
        p = Path(path_str.strip())
        if not p.is_absolute():
            p = (ROOT_DIR / p).resolve()
        if not p.exists() or not p.is_dir():
            raise ValueError(f"Dossier introuvable : {p}")
        self.data["workspace_dir"] = str(p)
        self.save()
        return p

    def set_active_profile(self, name: str) -> dict[str, Any]:
        if name not in self.data.get("profiles", {}):
            raise KeyError(f"Profil inconnu : {name}")
        self.data["active_profile"] = name
        self.save()
        return self.active_profile

    def upsert_profile(self, name: str, profile_data: dict[str, Any]) -> None:
        self.data.setdefault("profiles", {})[name] = profile_data
        self.save()

    @property
    def active_context_chars(self) -> int:
        """Returns adaptive history char budget based on the active profile's context_window."""
        prof = self.active_profile
        ctx_tokens = prof.get("context_window")
        if ctx_tokens:
            # Reserve ~35% for system prompt, tool schemas, and completion; ~4 chars/token
            return max(12000, min(int(int(ctx_tokens) * 2.4), 240000))
        base_url = str(prof.get("base_url", "")).lower()
        if "groq.com" in base_url:
            return 16000
        return 48000

    def public_summary(self) -> dict[str, Any]:
        """Returns config safe for UI display (never exposes raw API keys)."""
        profiles_safe: dict[str, Any] = {}
        for k, v in self.data.get("profiles", {}).items():
            key = str(v.get("api_key", ""))
            masked = key if len(key) <= 8 else f"{key[:4]}...{key[-4:]}"
            safe_entry = {pk: pv for pk, pv in v.items() if pk != "api_key"}
            safe_entry["api_key_masked"] = masked
            safe_entry["has_api_key"] = bool(key and key != "none" and "VOTRE_CLE" not in key)
            profiles_safe[k] = safe_entry
        return {
            "active_profile": self.active_profile_name,
            "approval_mode": self.approval_mode,
            "max_iterations": self.max_iterations,
            "workspace_dir": str(self.workspace_dir),
            "permissions": self.data.get("permissions", {"allow": [], "ask": [], "deny": []}),
            "hooks": self.data.get("hooks", {}),
            "profiles": profiles_safe,
        }
