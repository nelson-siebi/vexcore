"""Rules of Engagement (Scope) manager enforcing authorized targets in code."""

from __future__ import annotations

import fnmatch
import ipaddress
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from core.config import ROOT_DIR

SCOPE_FILE = ROOT_DIR / ".vexcore" / "scope.json"

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _extract_host(target: str) -> str:
    raw = target.strip()
    if "://" in raw:
        parsed = urlparse(raw)
        return (parsed.hostname or "").strip().lower()
    # Handle host:port without scheme (skip raw IPv6 with multiple colons)
    if raw.count(":") == 1 and "/" not in raw:
        return raw.split(":", 1)[0].strip().lower()
    return raw.split("/", 1)[0].strip().lower()


def _matches_entry(host: str, entry: str) -> bool:
    entry = entry.strip().lower()
    if not entry:
        return False
    # CIDR / IP check
    try:
        host_ip = ipaddress.ip_address(host)
        try:
            net = ipaddress.ip_network(entry, strict=False)
            return host_ip in net
        except ValueError:
            return False
    except ValueError:
        pass
    # Exact or wildcard domain check (*.example.com also matches example.com if written *.example.com)
    if entry.startswith("*."):
        base = entry[2:]
        return host == base or host.endswith("." + base)
    return fnmatch.fnmatch(host, entry)


class ScopeManager:
    """Stores and enforces Rules of Engagement (allowed/excluded domains, IPs, CIDRs)."""

    def __init__(self, path: Path = SCOPE_FILE) -> None:
        self.path = path
        self.data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return {
                        "enforced": bool(raw.get("enforced", False)),
                        "engagement": str(raw.get("engagement", "default")),
                        "allow": [str(x) for x in raw.get("allow", []) if x],
                        "exclude": [str(x) for x in raw.get("exclude", []) if x],
                    }
            except Exception:
                pass
        return {"enforced": False, "engagement": "default", "allow": [], "exclude": []}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")

    def configure(
        self,
        allow: list[str] | None = None,
        exclude: list[str] | None = None,
        enforced: bool | None = None,
        engagement: str | None = None,
    ) -> dict[str, Any]:
        if allow is not None:
            self.data["allow"] = sorted({str(x).strip().lower() for x in allow if str(x).strip()})
        if exclude is not None:
            self.data["exclude"] = sorted({str(x).strip().lower() for x in exclude if str(x).strip()})
        if enforced is not None:
            self.data["enforced"] = bool(enforced)
        if engagement:
            safe = "".join(c for c in engagement.strip() if c.isalnum() or c in ("-", "_"))[:48]
            if safe:
                self.data["engagement"] = safe
        self.save()
        return self.data

    def add_allow(self, target: str) -> dict[str, Any]:
        t = target.strip().lower()
        if t and t not in self.data["allow"]:
            self.data["allow"].append(t)
            self.save()
        return self.data

    def add_exclude(self, target: str) -> dict[str, Any]:
        t = target.strip().lower()
        if t and t not in self.data["exclude"]:
            self.data["exclude"].append(t)
            self.save()
        return self.data

    def clear(self) -> dict[str, Any]:
        self.data = {"enforced": False, "engagement": "default", "allow": [], "exclude": []}
        self.save()
        return self.data

    def check_target(self, target_or_url: str) -> tuple[bool, str]:
        """Checks whether a target host/IP/URL is authorized under current RoE scope."""
        host = _extract_host(target_or_url)
        if not host:
            return False, "Cible invalide (hôte vide)."

        # Exclusions always win (even if enforced is False)
        for exc in self.data.get("exclude", []):
            if _matches_entry(host, exc):
                return False, f"Cible '{host}' explicitement EXCLUE du périmètre (règle '{exc}')."

        if not self.data.get("enforced", False):
            return True, f"Périmètre non verrouillé (enforced=false) — '{host}' autorisé."

        if host in _LOCAL_HOSTS:
            return True, f"Cible locale '{host}' autorisée."

        for rule in self.data.get("allow", []):
            if _matches_entry(host, rule):
                return True, f"Cible '{host}' autorisée par la règle '{rule}'."

        return (
            False,
            f"BLOQUÉ HORS PÉRIMÈTRE (RoE) : '{host}' ne correspond à aucune règle dans scope.allow "
            f"({', '.join(self.data.get('allow', [])) or 'aucune'}).",
        )
