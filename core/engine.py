"""Core autonomous AgentEngine with real-time streaming, reasoning, and live planning."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Any, Awaitable, Callable

from core.config import ConfigManager
from core.findings import FindingsManager
from core.llm import LLMClient, ToolCall
from core.mcp_manager import MCPManager
from core.memory import ConversationMemory
from core.policy import PolicyManager
from core.prompts import build_system_prompt
from core.scope import ScopeManager
from core.versioning import VersionManager
from tools.pty_session import PTYManager
from tools.registry import ToolRegistry
from tools.tasks import TaskManager

EventCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
ApprovalCallback = Callable[[str, dict[str, Any], str], Awaitable[bool]]
QuestionCallback = Callable[[str], Awaitable[str]]
ChoicesCallback = Callable[[str, list[str]], Awaitable[str]]

_PARALLEL_SAFE_TOOLS = frozenset(
    {
        "read_file",
        "list_dir",
        "find_files",
        "grep_search",
        "search_web",
        "fetch_url",
        "system_info",
        "list_versions",
        "mcp_list",
        "mcp_get_schema",
        "scan_secrets",
        "scan_dependencies",
        "parse_security_output",
    }
)


class AgentEngine:
    """Orchestrates LLM streaming, reasoning, live plans, tools, MCP, policy/hooks, compaction, and subagents."""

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
        self.policy = PolicyManager(config.data)
        self.scope = ScopeManager()
        self.findings = FindingsManager()
        self.pty = PTYManager()
        self.tasks = TaskManager(on_change=self._emit_task_update)
        self.session_usage: dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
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
            scope_manager=self.scope,
            findings_manager=self.findings,
            pty_manager=self.pty,
        )
        self._initialized = False
        self._mcp_bg_task: asyncio.Task[str] | None = None

    def _record_usage(self, usage: dict[str, int] | None) -> None:
        if not usage:
            return
        self.session_usage["prompt_tokens"] += int(usage.get("prompt_tokens", 0))
        self.session_usage["completion_tokens"] += int(usage.get("completion_tokens", 0))
        self.session_usage["total_tokens"] += int(usage.get("total_tokens", 0))

    async def maybe_compact_memory(self) -> bool:
        """Semantically summarizes older turns via the LLM when history approaches the profile's context budget."""
        budget = self.config.active_context_chars
        if self.memory.estimate_chars() < int(budget * 0.85):
            return False
        old_msgs, split_idx = self.memory.get_compaction_slice(keep_recent=8)
        if not old_msgs:
            return False

        await self.on_event("focus_update", {"focus": "Compaction intelligente de la mémoire..."})
        transcript_lines: list[str] = []
        for m in old_msgs:
            role = m.get("role", "unknown")
            content = m.get("content", "")
            if isinstance(content, list):
                content = " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
            snippet = str(content).strip()
            if len(snippet) > 900:
                snippet = snippet[:900] + "..."
            if snippet:
                transcript_lines.append(f"[{role}] {snippet}")

        compaction_prompt = [
            {
                "role": "system",
                "content": (
                    "Tu es un compresseur de mémoire technique. Résume fidèlement en français concis "
                    "(puces structurées, max 1200 caractères) : objectifs de l'utilisateur, fichiers créés/modifiés, "
                    "constats clés, erreurs résolues et décisions prises. Zéro invention."
                ),
            },
            {"role": "user", "content": "\n".join(transcript_lines)[-18000:]},
        ]
        try:
            resp = await self.llm.chat_stream(compaction_prompt, tools=None)
            self._record_usage(resp.usage)
            if resp.content.strip():
                self.memory.apply_compaction(resp.content.strip(), split_idx)
                return True
        except Exception:
            pass
        return False

    async def _run_subagent(
        self,
        role: str,
        task: str,
        allow_write: bool = False,
        profile: str | None = None,
        max_steps: int = 10,
    ) -> str:
        """Runs an isolated subagent with its own clean memory, optional model routing, and full policy enforcement."""
        await self.on_event("focus_update", {"focus": f"Sous-agent ({role}) en cours..."})
        sub_mem = ConversationMemory(max_messages=40)
        sub_mem.add_user_message(task)

        sub_llm = self.llm
        if profile and profile in self.config.data.get("profiles", {}):
            sub_llm = LLMClient(self.config.data["profiles"][profile])

        allowed = {
            "read_file",
            "list_dir",
            "find_files",
            "grep_search",
            "search_web",
            "fetch_url",
            "system_info",
            "mcp_list",
            "mcp_get_schema",
        }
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
        capped_steps = max(1, min(int(max_steps), 15))
        for _ in range(capped_steps):
            try:
                resp = await sub_llm.chat_stream(
                    sub_mem.build_payload(sub_sys, max_history_chars=self.config.active_context_chars),
                    tools=sub_schemas,
                )
                self._record_usage(resp.usage)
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
                risk = self.registry.assess_risk(tc.name, tc.arguments)
                decision = self.policy.evaluate_permission(
                    tc.name, tc.arguments, risk, self.config.approval_mode
                )
                if decision == "deny":
                    self.policy.record_audit(
                        tool_name=tc.name, arguments=tc.arguments, risk=risk,
                        decision="denied_by_policy", actor=f"subagent:{role}",
                    )
                    sub_mem.add_tool_result(tc.id, tc.name, "Action interdite par la politique de sécurité (deny).")
                    continue
                if decision == "ask":
                    await self.on_event("status", {"state": "waiting_approval"})
                    approved = await self.on_approval(f"[subagent:{role}] {tc.name}", tc.arguments, risk)
                    if not approved:
                        self.policy.record_audit(
                            tool_name=tc.name, arguments=tc.arguments, risk=risk,
                            decision="denied_by_user", actor=f"subagent:{role}",
                        )
                        sub_mem.add_tool_result(tc.id, tc.name, "Action refusée par l'utilisateur.")
                        continue

                pre = await self.policy.run_hooks(
                    "PreToolUse", tc.name, tc.arguments, self.config.workspace_dir
                )
                if not pre.allowed:
                    self.policy.record_audit(
                        tool_name=tc.name, arguments=tc.arguments, risk=risk,
                        decision="blocked_by_hook", actor=f"subagent:{role}",
                    )
                    sub_mem.add_tool_result(tc.id, tc.name, f"Bloqué par hook : {pre.message}")
                    continue

                if tc.name in {"mcp_list", "mcp_get_schema", "mcp_call"}:
                    await self.ensure_mcp_ready()
                t0 = time.perf_counter()
                out = await self.registry.execute(tc.name, tc.arguments)
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                is_err = out.startswith("Erreur") or (
                    out.startswith("Exit code:") and not out.startswith("Exit code: 0")
                )
                self.policy.record_audit(
                    tool_name=tc.name, arguments=tc.arguments, risk=risk,
                    decision="executed", elapsed_ms=elapsed_ms, is_error=is_err,
                    actor=f"subagent:{role}",
                )
                await self.policy.run_hooks(
                    "OnError" if is_err else "PostToolUse",
                    tc.name, tc.arguments, self.config.workspace_dir, output=out, is_error=is_err,
                )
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
        self.pty.close_all()
        await self.tasks.kill_all()
        await self.mcp.close_all()

    def switch_profile(self, profile_name: str) -> dict[str, Any]:
        prof = self.config.set_active_profile(profile_name)
        self.llm.update_profile(prof)
        return prof

    def refresh_llm(self) -> None:
        self.llm.update_profile(self.config.active_profile)
        self.registry.update_workspace(self.config.workspace_dir)
        self.policy.config_data = self.config.data

    def reset_session(self) -> None:
        self.memory.clear()
        self.session_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    async def _execute_single_tool(self, tc: ToolCall, risk: str) -> tuple[str, bool, int, bool]:
        """Executes a single tool call with Pre/Post/OnError hooks and audit logging. Returns (output, is_error, elapsed_ms, denied)."""
        pre = await self.policy.run_hooks(
            "PreToolUse", tc.name, tc.arguments, self.config.workspace_dir
        )
        if not pre.allowed:
            msg = f"Action bloquée par hook PreToolUse : {pre.message}"
            self.policy.record_audit(
                tool_name=tc.name, arguments=tc.arguments, risk=risk, decision="blocked_by_hook"
            )
            return msg, True, 0, True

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
        self.policy.record_audit(
            tool_name=tc.name,
            arguments=tc.arguments,
            risk=risk,
            decision="executed",
            elapsed_ms=elapsed_ms,
            is_error=is_error,
        )
        post = await self.policy.run_hooks(
            "OnError" if is_error else "PostToolUse",
            tc.name,
            tc.arguments,
            self.config.workspace_dir,
            output=output,
            is_error=is_error,
        )
        if post.message:
            output = f"{output}\n\n[Hook] {post.message}"
        return output, is_error, elapsed_ms, False

    async def _run_tool_calls(self, tool_calls: list[ToolCall]) -> None:
        """Executes consecutive read-only allowed tool calls in parallel while keeping mutating/approval calls sequential."""
        idx = 0
        n = len(tool_calls)
        max_tool_chars = max(5000, min(self.config.active_context_chars // 3, 20000))

        while idx < n:
            tc = tool_calls[idx]
            risk = self.registry.assess_risk(tc.name, tc.arguments)
            decision = self.policy.evaluate_permission(
                tc.name, tc.arguments, risk, self.config.approval_mode
            )

            # Check if we can batch consecutive parallel-safe allowed calls
            if tc.name in _PARALLEL_SAFE_TOOLS and decision == "allow":
                batch: list[tuple[ToolCall, str]] = [(tc, risk)]
                j = idx + 1
                while j < n:
                    nxt = tool_calls[j]
                    nxt_risk = self.registry.assess_risk(nxt.name, nxt.arguments)
                    nxt_dec = self.policy.evaluate_permission(
                        nxt.name, nxt.arguments, nxt_risk, self.config.approval_mode
                    )
                    if nxt.name in _PARALLEL_SAFE_TOOLS and nxt_dec == "allow":
                        batch.append((nxt, nxt_risk))
                        j += 1
                    else:
                        break

                if len(batch) > 1:
                    for b_tc, b_risk in batch:
                        await self.on_event(
                            "tool_call",
                            {"id": b_tc.id, "name": b_tc.name, "arguments": b_tc.arguments, "risk": b_risk},
                        )
                    await self.on_event("status", {"state": f"running:{len(batch)} outils en parallèle"})
                    results = await asyncio.gather(
                        *[self._execute_single_tool(b_tc, b_risk) for b_tc, b_risk in batch]
                    )
                    for (b_tc, _), (output, is_error, elapsed_ms, denied) in zip(batch, results):
                        self.memory.add_tool_result(b_tc.id, b_tc.name, output, max_chars=max_tool_chars)
                        await self.on_event(
                            "tool_result",
                            {
                                "id": b_tc.id,
                                "name": b_tc.name,
                                "output": output,
                                "denied": denied,
                                "is_error": is_error,
                                "elapsed_ms": elapsed_ms,
                            },
                        )
                    idx = j
                    continue

            # Sequential execution path (single tool, mutating, ask, or deny)
            await self.on_event(
                "tool_call",
                {"id": tc.id, "name": tc.name, "arguments": tc.arguments, "risk": risk},
            )
            if decision == "deny":
                denied_msg = "Action interdite par la politique de sécurité (permissions.deny)."
                self.policy.record_audit(
                    tool_name=tc.name, arguments=tc.arguments, risk=risk, decision="denied_by_policy"
                )
                self.memory.add_tool_result(tc.id, tc.name, denied_msg, max_chars=max_tool_chars)
                await self.on_event(
                    "tool_result",
                    {"id": tc.id, "name": tc.name, "output": denied_msg, "denied": True, "elapsed_ms": 0},
                )
                idx += 1
                continue

            if decision == "ask":
                await self.on_event("status", {"state": "waiting_approval"})
                approved = await self.on_approval(tc.name, tc.arguments, risk)
                if not approved:
                    denied_msg = "Action refusée par l'utilisateur."
                    self.policy.record_audit(
                        tool_name=tc.name, arguments=tc.arguments, risk=risk, decision="denied_by_user"
                    )
                    self.memory.add_tool_result(tc.id, tc.name, denied_msg, max_chars=max_tool_chars)
                    await self.on_event(
                        "tool_result",
                        {"id": tc.id, "name": tc.name, "output": denied_msg, "denied": True, "elapsed_ms": 0},
                    )
                    idx += 1
                    continue

            await self.on_event("status", {"state": f"running:{tc.name}"})
            output, is_error, elapsed_ms, denied = await self._execute_single_tool(tc, risk)
            self.memory.add_tool_result(tc.id, tc.name, output, max_chars=max_tool_chars)
            await self.on_event(
                "tool_result",
                {
                    "id": tc.id,
                    "name": tc.name,
                    "output": output,
                    "denied": denied,
                    "is_error": is_error,
                    "elapsed_ms": elapsed_ms,
                },
            )
            idx += 1

    async def run_turn(
        self,
        user_text: str,
        images: list[str] | None = None,
    ) -> str:
        if not self._initialized:
            await self.initialize()

        # Une requête de conversation simple n'a pas besoin des 35 schémas d'outils.
        # Le mode normal conserve tous les outils et les règles d'approbation.
        text = user_text.strip()
        explicit_chat = text.lower().startswith("/chat ")
        base_url = str(self.config.active_profile.get("base_url") or "").lower()
        is_local_model = (
            self.config.active_profile.get("model") == "vexcore-qwen3-coder-30b"
            or any(h in base_url for h in ("localhost", "127.0.0.1", "::1", "trycloudflare.com"))
        )
        greeting = text.casefold().rstrip("!?. ") in {"bonjour", "salut", "hello", "bonsoir", "coucou", "hi"}
        fast_chat = not images and (explicit_chat or (is_local_model and greeting))
        if explicit_chat and fast_chat:
            user_text = text[6:].strip()
        self.memory.add_user_message(user_text, images=images)
        await self.on_event("status", {"state": "connecting"})

        final_text = ""
        try:
            for _step in range(self.config.max_iterations):
                if fast_chat:
                    system_prompt = ("Tu es VexCore, un assistant de programmation. Réponds clairement à la question "
                                     "sans appeler d'outil ni prétendre avoir exécuté une action. "
                                     "Si une action sur un fichier, le terminal ou le Web est nécessaire, "
                                     "propose à l'utilisateur de passer au mode agent normal (sans /chat).")
                    tools_schema = []
                else:
                    await self.maybe_compact_memory()
                    system_prompt = build_system_prompt(
                        workspace_dir=self.config.workspace_dir,
                        extensions=self.registry.loaded_extensions,
                        tools_catalog=self.registry.get_tools_catalog(),
                        fallback_tool_instructions=bool(
                            self.config.active_profile.get("fallback_tool_parsing", True)
                        ),
                        approval_mode=self.config.approval_mode,
                    )
                    tools_schema = self.registry.get_openai_schemas()

                stream_id = f"msg_{uuid.uuid4().hex[:8]}"
                await self.on_event("stream_start", {"id": stream_id})

                async def _on_text(chunk: str, _sid: str = stream_id) -> None:
                    await self.on_event("text_delta", {"id": _sid, "delta": chunk})

                async def _on_reasoning(chunk: str, _sid: str = stream_id) -> None:
                    await self.on_event("reasoning_delta", {"id": _sid, "delta": chunk})

                response = None
                last_exc: Exception | None = None
                base_budget = min(self.config.active_context_chars, 3000) if fast_chat else self.config.active_context_chars
                for attempt in range(4):
                    try:
                        # Shrink history budget progressively on retries
                        hist_budget = (
                            base_budget
                            if attempt == 0
                            else (max(9000, base_budget // 2) if attempt == 1 else 5000)
                        )
                        if fast_chat:
                            hist_budget = min(hist_budget, 3000)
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

                if response is None and self.config.fallback_profiles:
                    for fb_name in self.config.fallback_profiles:
                        try:
                            fb_prof = self.config.get_resolved_profile(fb_name)
                            await self.on_event(
                                "focus_update",
                                {"focus": f"Bascule automatique vers le profil de secours '{fb_name}'..."},
                            )
                            fb_client = LLMClient(fb_prof)
                            fb_payload = self.memory.build_payload(
                                system_prompt, max_history_chars=self.config.active_context_chars
                            )
                            response = await fb_client.chat_stream(
                                fb_payload,
                                tools=tools_schema,
                                on_text_delta=_on_text,
                                on_reasoning_delta=_on_reasoning,
                            )
                            # Keep the working fallback active for subsequent steps in this turn
                            self.llm = fb_client
                            break
                        except Exception as fb_exc:
                            last_exc = fb_exc
                            continue

                if response is None:
                    await self.on_event("stream_end", {"id": stream_id, "text": "", "reasoning": ""})
                    err_msg = f"Erreur de connexion au modèle ({self.config.active_profile_name}) : {last_exc}"
                    await self.on_event("error", {"message": err_msg})
                    return err_msg

                if response.usage:
                    self._record_usage(response.usage)
                    await self.on_event(
                        "usage_update",
                        {"turn": response.usage, "session": dict(self.session_usage)},
                    )

                await self.on_event(
                    "stream_end",
                    {
                        "id": stream_id,
                        "text": response.content,
                        "reasoning": response.reasoning,
                        "is_final": len(response.tool_calls) == 0,
                        "usage": response.usage,
                    },
                )
                if response.content:
                    final_text = response.content

                if fast_chat and response.tool_calls:
                    # Défense supplémentaire : un tour sans outils ne peut jamais les exécuter.
                    final_text = response.content or "Mode chat rapide : aucun outil exécuté. Renvoie ta demande sans /chat pour utiliser les outils."
                    self.memory.add_assistant_message(final_text)
                    await self.on_event("assistant_text", {"text": final_text, "is_final": True})
                    return final_text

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

                await self._run_tool_calls(response.tool_calls)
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
