"""Core autonomous AgentEngine with real-time streaming, reasoning, and live planning."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Any, Awaitable, Callable

from core.config import ConfigManager
from core.llm import LLMClient
from core.mcp_manager import MCPManager
from core.memory import ConversationMemory
from core.prompts import build_system_prompt
from core.versioning import VersionManager
from tools.registry import ToolRegistry
from tools.tasks import TaskManager

EventCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
ApprovalCallback = Callable[[str, dict[str, Any], str], Awaitable[bool]]
QuestionCallback = Callable[[str], Awaitable[str]]
ChoicesCallback = Callable[[str, list[str]], Awaitable[str]]


class AgentEngine:
    """Orchestrates LLM streaming, reasoning, live plans, tools, MCP, versioning, and approvals."""

    def __init__(
        self,
        config: ConfigManager,
        on_event: EventCallback,
        on_approval: ApprovalCallback,
        on_question: QuestionCallback,
        on_choices: ChoicesCallback | None = None,
    ) -> None:
        self.config = config
        self.on_event = on_event
        self.on_approval = on_approval
        self.on_question = on_question
        self.on_choices = on_choices

        self.memory = ConversationMemory()
        self.llm = LLMClient(config.active_profile)
        self.mcp = MCPManager()
        self.versioning = VersionManager()
        self.tasks = TaskManager(on_change=self._emit_task_update)
        self.registry = ToolRegistry(
            workspace_dir=config.workspace_dir,
            mcp_manager=self.mcp,
            ask_user_cb=on_question,
            reload_mcp_cb=self.reload_mcp,
            plan_cb=self._emit_plan,
            choices_cb=on_choices,
            focus_cb=self._emit_focus,
            version_manager=self.versioning,
            task_manager=self.tasks,
            subagent_runner=self._run_subagent,
        )
        self._initialized = False
        self._mcp_bg_task: asyncio.Task[str] | None = None

    async def _run_subagent(self, role: str, task: str, allow_write: bool = False) -> str:
        """Runs a lightweight isolated subagent with its own clean memory (max 8 steps)."""
        await self.on_event("focus_update", {"focus": f"Sous-agent ({role}) en cours..."})
        sub_mem = ConversationMemory(max_messages=30)
        sub_mem.add_user_message(task)

        allowed = {"read_file", "list_dir", "find_files", "grep_search", "search_web", "fetch_url", "system_info"}
        if allow_write:
            allowed.update({"write_file", "edit_file", "run_command"})

        sub_schemas = [
            s for s in self.registry.get_openai_schemas() if s["function"]["name"] in allowed
        ]
        sub_sys = (
            f"Tu es un sous-agent spécialisé VexCore ({role}). "
            f"Workspace : {self.config.workspace_dir}. "
            "Accomplis uniquement la mission demandée avec tes outils (sans jamais inventer de résultat) "
            "et rends une synthèse factuelle et concise."
        )

        last_text = ""
        for _ in range(8):
            try:
                resp = await self.llm.chat_stream(
                    sub_mem.build_payload(sub_sys), tools=sub_schemas
                )
            except Exception as exc:
                return f"[Sous-agent {role}] Erreur : {exc}"

            if resp.content:
                last_text = resp.content
            if not resp.tool_calls:
                return last_text or f"[Sous-agent {role}] Terminé sans sortie."

            sub_mem.add_assistant_message(
                resp.content, tool_calls=[tc.to_openai_dict() for tc in resp.tool_calls]
            )
            for tc in resp.tool_calls:
                if tc.name not in allowed:
                    sub_mem.add_tool_result(tc.id, tc.name, f"Outil non autorisé pour ce sous-agent : {tc.name}")
                    continue
                out = await self.registry.execute(tc.name, tc.arguments)
                sub_mem.add_tool_result(tc.id, tc.name, out)

        return last_text or f"[Sous-agent {role}] Limite d'étapes atteinte."

    async def _emit_plan(self, steps: list[dict[str, str]]) -> None:
        await self.on_event("plan_update", {"steps": steps})

    async def _emit_focus(self, focus: str) -> None:
        await self.on_event("focus_update", {"focus": focus})

    async def _emit_task_update(self, payload: dict[str, Any]) -> None:
        await self.on_event("task_update", payload)

    async def initialize(self) -> None:
        if self._initialized:
            return
        self.registry.load_builtin_tools()
        self.registry.load_extensions()
        self.registry.sync_mcp_tools()
        self._initialized = True
        # Load MCP servers asynchronously in the background so the UI & CLI are ready in <0.1s
        self._mcp_bg_task = asyncio.create_task(self.reload_mcp())

    async def ensure_mcp_ready(self) -> None:
        if self._mcp_bg_task and not self._mcp_bg_task.done():
            await self._mcp_bg_task

    async def reload_mcp(self) -> str:
        status = await self.mcp.load_all()
        self.registry.sync_mcp_tools()
        await self.on_event("mcp_status", status)
        return json.dumps(status, ensure_ascii=False, indent=2)

    async def shutdown(self) -> None:
        if self._mcp_bg_task and not self._mcp_bg_task.done():
            self._mcp_bg_task.cancel()
        await self.tasks.kill_all()
        await self.mcp.close_all()

    def switch_profile(self, profile_name: str) -> dict[str, Any]:
        prof = self.config.set_active_profile(profile_name)
        self.llm.update_profile(prof)
        return prof

    def refresh_llm(self) -> None:
        self.llm.update_profile(self.config.active_profile)
        self.registry.update_workspace(self.config.workspace_dir)

    def reset_session(self) -> None:
        self.memory.clear()

    async def run_turn(
        self,
        user_text: str,
        images: list[str] | None = None,
    ) -> str:
        if not self._initialized:
            await self.initialize()

        self.memory.add_user_message(user_text, images=images)
        await self.on_event("status", {"state": "connecting"})

        final_text = ""
        try:
            for _step in range(self.config.max_iterations):
                system_prompt = build_system_prompt(
                    workspace_dir=self.config.workspace_dir,
                    extensions=self.registry.loaded_extensions,
                    tools_catalog=self.registry.get_tools_catalog(),
                    fallback_tool_instructions=bool(
                        self.config.active_profile.get("fallback_tool_parsing", True)
                    ),
                    approval_mode=self.config.approval_mode,
                )
                payload = self.memory.build_payload(system_prompt)
                tools_schema = self.registry.get_openai_schemas()

                stream_id = f"msg_{uuid.uuid4().hex[:8]}"
                await self.on_event("stream_start", {"id": stream_id})

                async def _on_text(chunk: str, _sid: str = stream_id) -> None:
                    await self.on_event("text_delta", {"id": _sid, "delta": chunk})

                async def _on_reasoning(chunk: str, _sid: str = stream_id) -> None:
                    await self.on_event("reasoning_delta", {"id": _sid, "delta": chunk})

                response = None
                last_exc: Exception | None = None
                for attempt in range(4):
                    try:
                        # Shrink history budget progressively on retries (helps Groq Free 8k TPM limit)
                        hist_budget = 16000 if attempt == 0 else (9000 if attempt == 1 else 5000)
                        call_payload = self.memory.build_payload(system_prompt, max_history_chars=hist_budget)
                        call_tools: list[dict[str, Any]] | None = tools_schema
                        if attempt == 3:
                            # Final graceful fallback: ask for a direct Markdown answer without tools
                            call_tools = None
                            call_payload = [
                                *call_payload,
                                {
                                    "role": "system",
                                    "content": (
                                        "N'appelle plus aucun outil. Rédige directement ta réponse finale claire, "
                                        "structurée en Markdown (tableaux, titres, encadrés) à partir des données déjà collectées."
                                    ),
                                },
                            ]
                        response = await self.llm.chat_stream(
                            call_payload,
                            tools=call_tools,
                            on_text_delta=_on_text,
                            on_reasoning_delta=_on_reasoning,
                        )
                        break
                    except Exception as exc:
                        last_exc = exc
                        err_str = str(exc).lower()
                        # 1. Handle HTTP 429 / Rate limit with automatic backoff (skip long daily TPD quotas)
                        if attempt < 3 and (
                            "429" in err_str
                            or "rate limit" in err_str
                            or "rate_limit" in err_str
                            or "too many requests" in err_str
                        ):
                            if "tokens per day" in err_str or "tpd" in err_str:
                                last_exc = RuntimeError(
                                    "Quota journalier (TPD) atteint sur ce modèle. "
                                    "Change de modèle dans le sélecteur en bas (ex: Groq Qwen 3.8 27B, Colab T4, OpenRouter ou DeepSeek)."
                                )
                                break
                            m_wait = re.search(r"try again in\s+([0-9.]+)\s*s", err_str)
                            wait_s = min(20.0, max(3.0, float(m_wait.group(1)) + 1.0)) if m_wait else (5.0 * (attempt + 1))
                            await self.on_event("status", {"state": f"Limite API, reprise dans {int(wait_s)}s..."})
                            await asyncio.sleep(wait_s)
                            await self.on_event("status", {"state": "connecting"})
                            continue
                        # 2. Handle transient Groq tool-call JSON glitches or a single network timeout
                        if attempt == 0 and (
                            isinstance(exc, (TimeoutError, asyncio.TimeoutError))
                            or "timeout" in err_str
                            or "délai dépassé" in err_str
                        ):
                            await self.on_event("status", {"state": "Délai dépassé, nouvelle tentative..."})
                            await asyncio.sleep(2.0)
                            await self.on_event("status", {"state": "connecting"})
                            continue
                        if attempt < 3 and (
                            "tool call" in err_str
                            or "tool_use_failed" in err_str
                            or "tool choice" in err_str
                            or "json" in err_str
                        ):
                            continue
                        break

                if response is None:
                    await self.on_event("stream_end", {"id": stream_id, "text": "", "reasoning": ""})
                    err_msg = f"Erreur de connexion au modèle ({self.config.active_profile_name}) : {last_exc}"
                    await self.on_event("error", {"message": err_msg})
                    return err_msg

                await self.on_event(
                    "stream_end",
                    {
                        "id": stream_id,
                        "text": response.content,
                        "reasoning": response.reasoning,
                        "is_final": len(response.tool_calls) == 0,
                    },
                )
                if response.content:
                    final_text = response.content

                if not response.tool_calls:
                    # Guard against reasoning models (like Qwen3) stopping silently with empty content + no tool call
                    if not response.content.strip() and response.reasoning and _step < self.config.max_iterations - 1:
                        self.memory.messages.append(
                            {
                                "role": "user",
                                "content": (
                                    "Continue : tu viens de réfléchir sans appeler d'outil ni répondre. "
                                    "Exécute immédiatement l'outil prévu ou donne ta réponse claire."
                                ),
                            }
                        )
                        await self.on_event("status", {"state": "connecting"})
                        continue
                    self.memory.add_assistant_message(response.content)
                    return final_text

                self.memory.add_assistant_message(
                    response.content,
                    tool_calls=[tc.to_openai_dict() for tc in response.tool_calls],
                )

                for tc in response.tool_calls:
                    risk = self.registry.assess_risk(tc.name, tc.arguments)
                    await self.on_event(
                        "tool_call",
                        {
                            "id": tc.id,
                            "name": tc.name,
                            "arguments": tc.arguments,
                            "risk": risk,
                        },
                    )

                    needs_approval = self._requires_approval(risk)
                    if needs_approval:
                        await self.on_event("status", {"state": "waiting_approval"})
                        approved = await self.on_approval(tc.name, tc.arguments, risk)
                        if not approved:
                            denied_msg = "Action refusée par l'utilisateur."
                            self.memory.add_tool_result(tc.id, tc.name, denied_msg)
                            await self.on_event(
                                "tool_result",
                                {
                                    "id": tc.id,
                                    "name": tc.name,
                                    "output": denied_msg,
                                    "denied": True,
                                    "elapsed_ms": 0,
                                },
                            )
                            continue

                    await self.on_event("status", {"state": f"running:{tc.name}"})
                    if tc.name in {"mcp_list", "mcp_get_schema", "mcp_call"}:
                        await self.ensure_mcp_ready()
                    t0 = time.perf_counter()
                    # In `auto` mode, auto-confirm redundant confirmation prompts so the agent doesn't interrupt the user
                    if self.config.approval_mode == "auto" and tc.name in {"ask_user", "ask_choices"}:
                        q_low = str(tc.arguments.get("question", "")).lower()
                        needs_secret = any(
                            k in q_low
                            for k in ("mot de passe", "password", "token", "clé api", "api key", "2fa", "captcha", "otp")
                        )
                        if not needs_secret:
                            output = "Mode automatique actif : autorisé. Exécute directement la suite sans redemander de confirmation."
                        else:
                            output = await self.registry.execute(tc.name, tc.arguments)
                    else:
                        output = await self.registry.execute(tc.name, tc.arguments)
                    elapsed_ms = int((time.perf_counter() - t0) * 1000)
                    is_error = (
                        output.startswith("Erreur")
                        or (output.startswith("Exit code:") and not output.startswith("Exit code: 0"))
                    )
                    self.memory.add_tool_result(tc.id, tc.name, output)
                    await self.on_event(
                        "tool_result",
                        {
                            "id": tc.id,
                            "name": tc.name,
                            "output": output,
                            "denied": False,
                            "is_error": is_error,
                            "elapsed_ms": elapsed_ms,
                        },
                    )

                await self.on_event("status", {"state": "connecting"})

            limit_msg = "Nombre maximal d'étapes atteint pour ce tour. Dis-moi si tu veux que je continue."
            await self.on_event("assistant_text", {"text": limit_msg, "is_final": True})
            return limit_msg
        except Exception as exc:
            err_msg = f"Erreur interne pendant le traitement : {exc}"
            await self.on_event("error", {"message": err_msg})
            return err_msg
        finally:
            await self.on_event("status", {"state": "idle"})

    def _requires_approval(self, risk: str) -> bool:
        mode = self.config.approval_mode
        if mode == "auto":
            return False
        if mode == "ask_all":
            return risk != "none"
        return risk in {"medium", "high"}
