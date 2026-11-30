"""Exemple d'extension modulaire auto-chargée par Aegis Agent.

Tout fichier .py placé dans le dossier `extensions/` (ne commençant pas par `_`)
et exposant une fonction `register_tools(registry)` est automatiquement chargé au démarrage.
"""

from __future__ import annotations

import platform
import socket
from typing import Any


def register_tools(registry: Any) -> None:
    async def system_info() -> str:
        return (
            f"OS: {platform.system()} {platform.release()} ({platform.machine()})\n"
            f"Hostname: {socket.gethostname()}\n"
            f"Python: {platform.python_version()}"
        )

    registry.register(
        {
            "name": "system_info",
            "description": "Retourne rapidement les informations de base sur la machine hôte (OS, architecture, Python).",
            "parameters": {"type": "object", "properties": {}},
            "handler": system_info,
            "risk": "low",
        }
    )
