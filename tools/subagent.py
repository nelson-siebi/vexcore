"""Isolated Subagent tools (invoke_subagent & invoke_subagents_parallel) with optional model routing."""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

SubagentRunner = Callable[[str, str, bool, str | None, int], Awaitable[str]]


def get_subagent_tool_specs(runner: SubagentRunner) -> list[dict[str, Any]]:
    async def invoke_subagent(
        role: str,
        task: str,
        allow_write: bool = False,
        profile: str | None = None,
        max_steps: int = 10,
    ) -> str:
        return await runner(role, task, bool(allow_write), profile, max(1, min(int(max_steps), 15)))

    async def invoke_subagents_parallel(tasks: list[dict[str, Any]]) -> str:
        if not tasks or not isinstance(tasks, list):
            return "Erreur : `tasks` doit être une liste non vide de missions."
        capped = tasks[:5]

        async def _run_one(item: dict[str, Any]) -> tuple[str, str]:
            role = str(item.get("role") or "Sous-agent").strip()
            task_txt = str(item.get("task") or "").strip()
            allow_w = bool(item.get("allow_write", False))
            prof = item.get("profile")
            steps = max(1, min(int(item.get("max_steps", 10)), 15))
            if not task_txt:
                return role, "Erreur : champ 'task' vide."
            res = await runner(role, task_txt, allow_w, str(prof) if prof else None, steps)
            return role, res

        results = await asyncio.gather(*[_run_one(t) for t in capped])
        sections = [f"### Sous-agent : {role}\n{output}" for role, output in results]
        return "\n\n".join(sections)

    return [
        {
            "name": "invoke_subagent",
            "description": (
                "Délègue une sous-tâche ciblée (exploration d'un gros projet, recherche web approfondie, "
                "audit d'un module) à un sous-agent isolé avec sa propre mémoire propre et un profil modèle optionnel."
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
                    "profile": {
                        "type": "string",
                        "description": "Nom optionnel d'un profil LLM de config.json (ex: modèle rapide pour la recherche).",
                    },
                    "max_steps": {
                        "type": "integer",
                        "description": "Nombre maximal d'étapes du sous-agent (défaut: 10, max: 15).",
                    },
                },
                "required": ["role", "task"],
            },
            "handler": invoke_subagent,
            "risk_fn": lambda args: "medium" if args.get("allow_write") else "low",
        },
        {
            "name": "invoke_subagents_parallel",
            "description": (
                "Lance jusqu'à 5 sous-agents isolés EN PARALLÈLE (ex: auditer 3 modules ou lancer 3 recherches simultanément) "
                "et agrège leurs synthèses."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tasks": {
                        "type": "array",
                        "description": "Liste de 1 à 5 missions à exécuter en parallèle.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "role": {"type": "string", "description": "Rôle court du sous-agent."},
                                "task": {"type": "string", "description": "Mission précise."},
                                "allow_write": {"type": "boolean", "description": "Lecture seule (false) par défaut."},
                                "profile": {"type": "string", "description": "Profil LLM optionnel."},
                                "max_steps": {"type": "integer", "description": "Max étapes (défaut: 10)."},
                            },
                            "required": ["role", "task"],
                        },
                    }
                },
                "required": ["tasks"],
            },
            "handler": invoke_subagents_parallel,
            "risk_fn": lambda args: (
                "medium"
                if any(isinstance(t, dict) and t.get("allow_write") for t in (args.get("tasks") or []))
                else "low"
            ),
        },
    ]
