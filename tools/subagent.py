"""Isolated Subagent tool (invoke_subagent) to delegate research/analysis with clean memory."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

SubagentRunner = Callable[[str, str, bool], Awaitable[str]]


def get_subagent_tool_specs(runner: SubagentRunner) -> list[dict[str, Any]]:
    async def invoke_subagent(
        role: str,
        task: str,
        allow_write: bool = False,
    ) -> str:
        return await runner(role, task, bool(allow_write))

    return [
        {
            "name": "invoke_subagent",
            "description": (
                "Délègue une sous-tâche ciblée (exploration d'un gros projet, recherche web approfondie, "
                "audit d'un module) à un sous-agent isolé avec sa propre mémoire propre. "
                "Idéal pour ne pas saturer le contexte principal."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "role": {
                        "type": "string",
                        "description": "Rôle court du sous-agent (ex: 'Chercheur Codebase', 'Auditeur Sécurité').",
                    },
                    "task": {
                        "type": "string",
                        "description": "Mission précise et attendus clairs pour le sous-agent.",
                    },
                    "allow_write": {
                        "type": "boolean",
                        "description": "Autoriser le sous-agent à modifier des fichiers / exécuter des commandes (false = lecture seule par défaut).",
                    },
                },
                "required": ["role", "task"],
            },
            "handler": invoke_subagent,
            "risk_fn": lambda args: "medium" if args.get("allow_write") else "low",
        }
    ]
