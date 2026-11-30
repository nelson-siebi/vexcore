"""Human-in-the-loop, interactive choices, live planning, and self-management tools."""

from __future__ import annotations

from typing import Any, Awaitable, Callable


def get_human_and_meta_tool_specs(
    ask_user_cb: Callable[[str], Awaitable[str]],
    reload_mcp_cb: Callable[[], Awaitable[str]],
    plan_cb: Callable[[list[dict[str, str]]], Awaitable[None]] | None = None,
    choices_cb: Callable[[str, list[str]], Awaitable[str]] | None = None,
    focus_cb: Callable[[str], Awaitable[None]] | None = None,
) -> list[dict[str, Any]]:
    async def ask_user(question: str) -> str:
        answer = await ask_user_cb(question)
        return f"Réponse de l'utilisateur : {answer}"

    async def update_focus(focus: str) -> str:
        if focus_cb:
            await focus_cb(focus)
        return f"Focus mis à jour : {focus}"

    async def ask_choices(question: str, options: list[str]) -> str:
        if choices_cb:
            answer = await choices_cb(question, options)
        else:
            opts = "\n".join(f"  {i + 1}. {opt}" for i, opt in enumerate(options))
            answer = await ask_user_cb(f"{question}\n{opts}")
        return f"Choix de l'utilisateur : {answer}"

    async def reload_mcp() -> str:
        return await reload_mcp_cb()

    async def update_plan(steps: list[dict[str, str]]) -> str:
        normalized: list[dict[str, str]] = []
        for s in steps:
            if isinstance(s, dict) and s.get("title"):
                status = str(s.get("status", "pending")).lower()
                if status not in {"pending", "in_progress", "done", "failed"}:
                    status = "pending"
                normalized.append({"title": str(s["title"]), "status": status})
        if plan_cb:
            await plan_cb(normalized)
        done_count = sum(1 for s in normalized if s["status"] == "done")
        return f"Plan mis à jour ({done_count}/{len(normalized)} étapes terminées)."

    return [
        {
            "name": "update_focus",
            "description": (
                "Met à jour la courte phrase de statut affichée en direct à l'utilisateur pendant que tu travailles "
                "(ex: 'Analyse de la configuration réseau...')."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "focus": {"type": "string", "description": "Phrase concise (3 à 8 mots) décrivant ton action actuelle."}
                },
                "required": ["focus"],
            },
            "handler": update_focus,
            "risk": "none",
        },
        {
            "name": "update_plan",
            "description": (
                "Affiche ou met à jour en temps réel ta checklist d'étapes dans l'interface utilisateur. "
                "Utilise-le dès qu'une tâche demande 2 étapes ou plus pour que l'utilisateur voie ta progression en direct."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "description": "Liste ordonnée des étapes du plan.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "description": "Titre court de l'étape."},
                                "status": {
                                    "type": "string",
                                    "enum": ["pending", "in_progress", "done", "failed"],
                                },
                            },
                            "required": ["title", "status"],
                        },
                    }
                },
                "required": ["steps"],
            },
            "handler": update_plan,
            "risk": "none",
        },
        {
            "name": "ask_choices",
            "description": (
                "Pose une question à choix multiples cliquables à l'utilisateur (ex: choisir une architecture, "
                "un outil ou une option de configuration). L'interface affiche des boutons cliquables."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "Question claire à poser."},
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Liste de 2 à 5 options cliquables (mets la recommandée en premier).",
                    },
                },
                "required": ["question", "options"],
            },
            "handler": ask_choices,
            "risk": "none",
        },
        {
            "name": "ask_user",
            "description": (
                "Met l'agent en pause pour poser une question ouverte à l'utilisateur ou lui demander "
                "une action manuelle (connexion 2FA, CAPTCHA, clé API)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "Question ou action demandée."}
                },
                "required": ["question"],
            },
            "handler": ask_user,
            "risk": "none",
        },
        {
            "name": "reload_mcp",
            "description": "Recharge les serveurs MCP définis dans mcp_servers.json à chaud.",
            "parameters": {"type": "object", "properties": {}},
            "handler": reload_mcp,
            "risk": "low",
        },
    ]
