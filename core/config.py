"""Configuration manager for VexCore."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "config.json"
MCP_CONFIG_PATH = ROOT_DIR / "mcp_servers.json"

_ENV_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def expand_env_str(value: Any) -> Any:
    """Expands ${ENV_VAR} placeholders at runtime without mutating stored config files."""
    if not isinstance(value, str) or "${" not in value:
        return value
    return _ENV_VAR_RE.sub(lambda m: os.environ.get(m.group(1), m.group(0)), value)


def resolve_profile_dict(profile: dict[str, Any]) -> dict[str, Any]:
    """Returns a copy of a profile dict with ${ENV_VAR} expanded in api_key and base_url."""
    resolved = dict(profile)
    for k in ("api_key", "base_url"):
        if k in resolved:
            resolved[k] = expand_env_str(resolved[k])
    return resolved


DEFAULT_CONFIG: dict[str, Any] = {
    "active_profile": "colab",
    "fallback_profiles": [],
    "approval_mode": "smart",  # smart | ask_all | auto
    "max_iterations": 25,
    "workspace_dir": ".",
    "web": {"host": "127.0.0.1", "port": 8000},
    "permissions": {"allow": [], "ask": [], "deny": []},
    "hooks": {},
    "profiles": {
        "colab": {
            "label": "Google Colab (vLLM / Ollama)",
            "base_url": "http://localhost:11434/v1",
            "api_key": "colab-token",
            "model": "qwen2.5-coder:14b",
            "context_window": 16384,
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

    def get_resolved_profile(self, name: str) -> dict[str, Any]:
        profiles = self.data.get("profiles", {})
        if name not in profiles:
            raise KeyError(f"Profil inconnu : {name}")
        return resolve_profile_dict(profiles[name])

    @property
    def active_profile(self) -> dict[str, Any]:
        profiles = self.data.get("profiles", {})
        name = self.active_profile_name
        if name not in profiles:
            name = next(iter(profiles))
            self.data["active_profile"] = name
        return resolve_profile_dict(profiles[name])

    @property
    def fallback_profiles(self) -> list[str]:
        raw = self.data.get("fallback_profiles", [])
        if not isinstance(raw, list):
            return []
        profiles = self.data.get("profiles", {})
        return [
            str(p)
            for p in raw
            if isinstance(p, str) and p in profiles and p != self.active_profile_name
        ]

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
        """Returns realistic history char budget after reserving room for system prompt, tool schemas, and output."""
        prof = self.active_profile
        ctx_tokens = prof.get("context_window")
        if ctx_tokens:
            tokens = max(2048, int(ctx_tokens))
            # Mixed code/French averages ~3.2 chars/token; reserve 20% for completion/reasoning
            # and ~5500 tokens for system prompt + compact toolset schemas.
            usable_tokens = max(1200, int(tokens * 0.80) - 5500)
            return max(4500, min(int(usable_tokens * 3.2), 200000))
        base_url = str(prof.get("base_url", "")).lower()
        if "groq.com" in base_url:
            return 10000
        return 36000

    def public_summary(self) -> dict[str, Any]:
        """Returns config safe for UI display (never exposes raw API keys)."""
        profiles_safe: dict[str, Any] = {}
        for k, v in self.data.get("profiles", {}).items():
            resolved = resolve_profile_dict(v)
            key = str(resolved.get("api_key", ""))
            raw_key = str(v.get("api_key", ""))
            if raw_key.startswith("${") and raw_key.endswith("}"):
                masked = raw_key
            else:
                masked = key if len(key) <= 8 else f"{key[:4]}...{key[-4:]}"
            safe_entry = {pk: pv for pk, pv in v.items() if pk != "api_key"}
            safe_entry["api_key_masked"] = masked
            safe_entry["has_api_key"] = bool(key and key != "none" and "VOTRE_CLE" not in key and not key.startswith("${"))
            profiles_safe[k] = safe_entry
        return {
            "active_profile": self.active_profile_name,
            "fallback_profiles": self.fallback_profiles,
            "approval_mode": self.approval_mode,
            "max_iterations": self.max_iterations,
            "workspace_dir": str(self.workspace_dir),
            "permissions": self.data.get("permissions", {"allow": [], "ask": [], "deny": []}),
            "hooks": self.data.get("hooks", {}),
            "profiles": profiles_safe,
        }
