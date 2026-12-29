"""Universal OpenAI-compatible LLM client with real-time streaming, reasoning capture, and fallback tool parsing."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from urllib.parse import urlparse

DeltaCallback = Callable[[str], Awaitable[None]]


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]

    def to_openai_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": json.dumps(self.arguments, ensure_ascii=False),
            },
        }


@dataclass
class LLMResponse:
    content: str = ""
    reasoning: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)


_TOOL_CALL_TAG_RE = re.compile(
    r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL | re.IGNORECASE
)
_XML_TOOL_CALL_RE = re.compile(
    r"<tool_call>\s*<function=([a-zA-Z0-9_.-]+)>(.*?)</function>\s*</tool_call>",
    re.DOTALL | re.IGNORECASE,
)
_XML_PARAM_RE = re.compile(
    r"<parameter=([a-zA-Z0-9_.-]+)>(.*?)</parameter>", re.DOTALL | re.IGNORECASE
)
_THINK_TAG_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL | re.IGNORECASE)


class LLMClient:
    """Connects to any OpenAI-compatible API (Groq, Colab/vLLM, OpenRouter, Ollama, DeepSeek)."""

    def __init__(self, profile: dict[str, Any]) -> None:
        self.profile = profile
        self.client = self._build_client(profile)

    @staticmethod
    def _prefill_timeout(profile: dict[str, Any]) -> float:
        local = urlparse(str(profile.get('base_url') or '')).hostname in {'localhost', '127.0.0.1', '::1'}
        return max(30.0, min(900.0, float(profile.get('request_timeout', 360.0 if local else 120.0))))

    @staticmethod
    def _build_client(profile: dict[str, Any]) -> AsyncOpenAI:
        base_url = str(profile.get("base_url") or "").strip().rstrip("/")
        if "trycloudflare.com" in base_url and not base_url.endswith("/v1"):
            base_url = base_url + "/v1"
        # Les appels à un serveur d’inférence local ne doivent jamais passer par un proxy externe.
        prefill_timeout = LLMClient._prefill_timeout(profile)
        local_client = ({"http_client": DefaultAsyncHttpxClient(trust_env=False, timeout=prefill_timeout)}
                        if urlparse(base_url).hostname in {"localhost", "127.0.0.1", "::1"} else {})
        return AsyncOpenAI(
            base_url=base_url or None,
            api_key=profile.get("api_key") or "none",
            max_retries=0,
            timeout=prefill_timeout,
            **local_client,
        )

    def update_profile(self, profile: dict[str, Any]) -> None:
        self.profile = profile
        self.client = self._build_client(profile)

    async def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """Non-streaming convenience wrapper."""
        return await self.chat_stream(messages, tools=tools)

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        on_text_delta: DeltaCallback | None = None,
        on_reasoning_delta: DeltaCallback | None = None,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": self.profile["model"],
            "messages": messages,
            "temperature": float(self.profile.get("temperature", 0.2)),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        prefill_timeout = self._prefill_timeout(self.profile)
        idle_timeout = float(self.profile.get("stream_idle_timeout", 90.0 if prefill_timeout > 120 else 45.0))

        async def _open_stream(req_kwargs: dict[str, Any]) -> Any:
            try:
                return await asyncio.wait_for(
                    self.client.chat.completions.create(**req_kwargs),
                    timeout=prefill_timeout,
                )
            except asyncio.TimeoutError as exc:
                raise TimeoutError(f"Délai dépassé ({int(prefill_timeout)}s) lors de la connexion au modèle IA.") from exc

        try:
            stream = await _open_stream(kwargs)
        except Exception as exc:
            err_low = str(exc).lower()
            retried = False
            if "stream_options" in err_low or "include_usage" in err_low:
                kwargs.pop("stream_options", None)
                retried = True
            unsupported_tools = any(
                k in err_low
                for k in ("does not support tools", "unrecognized", "unknown field", "not supported")
            )
            if tools and unsupported_tools and self.profile.get("fallback_tool_parsing", True):
                kwargs.pop("tools", None)
                kwargs.pop("tool_choice", None)
                kwargs.pop("stream_options", None)
                retried = True
            if retried:
                stream = await _open_stream(kwargs)
            else:
                raise exc

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tc_acc: dict[int, dict[str, str]] = {}
        usage_info: dict[str, int] = {}
        in_think_tag = False

        stream_iter = stream.__aiter__()
        first_chunk = True
        while True:
            chunk_timeout = prefill_timeout if first_chunk else idle_timeout
            try:
                chunk = await asyncio.wait_for(stream_iter.__anext__(), timeout=chunk_timeout)
                first_chunk = False
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError as exc:
                try:
                    await stream.close()
                except Exception:
                    pass
                raise TimeoutError(
                    f"Délai dépassé ({int(chunk_timeout)}s) en attente de réponse du modèle IA."
                ) from exc

            chunk_usage = getattr(chunk, "usage", None)
            if chunk_usage is not None:
                pt = getattr(chunk_usage, "prompt_tokens", None) or 0
                ct = getattr(chunk_usage, "completion_tokens", None) or 0
                tt = getattr(chunk_usage, "total_tokens", None) or (pt + ct)
                if tt > 0:
                    usage_info = {
                        "prompt_tokens": int(pt),
                        "completion_tokens": int(ct),
                        "total_tokens": int(tt),
                    }

            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta

            # 1. Native reasoning tokens (Groq gpt-oss, Qwen3, DeepSeek-R1, OpenRouter)
            reasoning_chunk = (
                getattr(delta, "reasoning_content", None)
                or getattr(delta, "reasoning", None)
                or ""
            )
            if reasoning_chunk:
                reasoning_parts.append(reasoning_chunk)
                if on_reasoning_delta:
                    await on_reasoning_delta(reasoning_chunk)

            # 2. Text content tokens (also handles inline <think>...</think> tags)
            text_chunk = getattr(delta, "content", None) or ""
            if text_chunk:
                content_parts.append(text_chunk)
                if "<think>" in text_chunk:
                    in_think_tag = True
                    text_chunk = text_chunk.replace("<think>", "")
                if "</think>" in text_chunk:
                    before, after = text_chunk.split("</think>", 1)
                    if before and on_reasoning_delta:
                        await on_reasoning_delta(before)
                    in_think_tag = False
                    if after and on_text_delta:
                        await on_text_delta(after)
                elif in_think_tag:
                    if on_reasoning_delta:
                        await on_reasoning_delta(text_chunk)
                else:
                    if on_text_delta:
                        await on_text_delta(text_chunk)

            # 3. Streamed tool call fragments
            delta_tcs = getattr(delta, "tool_calls", None)
            if delta_tcs:
                for dtc in delta_tcs:
                    idx = dtc.index if dtc.index is not None else 0
                    entry = tc_acc.setdefault(
                        idx, {"id": "", "name": "", "arguments": ""}
                    )
                    if dtc.id:
                        entry["id"] = dtc.id
                    if dtc.function:
                        if dtc.function.name:
                            entry["name"] += dtc.function.name
                        if dtc.function.arguments:
                            entry["arguments"] += dtc.function.arguments

        raw_content = "".join(content_parts)
        raw_reasoning = "".join(reasoning_parts)

        # Strip <think>...</think> OR orphan leading "... </think>" from final content into reasoning
        think_matches = _THINK_TAG_RE.findall(raw_content)
        if think_matches:
            raw_reasoning = (raw_reasoning + "\n" + "\n".join(think_matches)).strip()
            raw_content = _THINK_TAG_RE.sub("", raw_content).strip()
        elif "</think>" in raw_content:
            before, after = raw_content.split("</think>", 1)
            raw_reasoning = (raw_reasoning + "\n" + before.strip()).strip()
            raw_content = after.strip()

        parsed_calls: list[ToolCall] = []
        for idx in sorted(tc_acc.keys()):
            entry = tc_acc[idx]
            if not entry["name"]:
                continue
            raw_args = entry["arguments"] or "{}"
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                args = {"raw": raw_args}
            parsed_calls.append(
                ToolCall(
                    id=entry["id"] or f"call_{uuid.uuid4().hex[:8]}",
                    name=entry["name"],
                    arguments=args if isinstance(args, dict) else {"value": args},
                )
            )

        if not parsed_calls and self.profile.get("fallback_tool_parsing", True):
            raw_content, parsed_calls = self._extract_fallback_tool_calls(raw_content)

        return LLMResponse(
            content=raw_content.strip(),
            reasoning=raw_reasoning.strip(),
            tool_calls=parsed_calls,
            usage=usage_info,
        )

    @staticmethod
    def _coerce_xml_value(raw: str) -> Any:
        val = raw.strip()
        if val.lower() == "true":
            return True
        if val.lower() == "false":
            return False
        if re.fullmatch(r"-?\d+", val):
            return int(val)
        if (val.startswith("{") and val.endswith("}")) or (val.startswith("[") and val.endswith("]")):
            try:
                return json.loads(val)
            except Exception:
                pass
        return val

    @staticmethod
    def _extract_fallback_tool_calls(text: str) -> tuple[str, list[ToolCall]]:
        calls: list[ToolCall] = []
        cleaned = text

        # 1. JSON format: <tool_call>{"name": "...", "arguments": {...}}</tool_call>
        for m in _TOOL_CALL_TAG_RE.finditer(text):
            raw_json = m.group(1)
            try:
                data = json.loads(raw_json)
                name = data.get("name")
                args = data.get("arguments", {})
                if isinstance(args, str):
                    args = json.loads(args)
                if name:
                    calls.append(
                        ToolCall(
                            id=f"call_{uuid.uuid4().hex[:8]}",
                            name=str(name),
                            arguments=args if isinstance(args, dict) else {},
                        )
                    )
                    cleaned = cleaned.replace(m.group(0), "")
            except Exception:
                continue

        # 2. Qwen3 XML format: <tool_call><function=name><parameter=k>v</parameter></function></tool_call>
        for m in _XML_TOOL_CALL_RE.finditer(cleaned):
            fn_name = m.group(1).strip()
            body = m.group(2)
            args: dict[str, Any] = {}
            for pm in _XML_PARAM_RE.finditer(body):
                args[pm.group(1).strip()] = LLMClient._coerce_xml_value(pm.group(2))
            if fn_name:
                calls.append(
                    ToolCall(
                        id=f"call_{uuid.uuid4().hex[:8]}",
                        name=fn_name,
                        arguments=args,
                    )
                )
                cleaned = cleaned.replace(m.group(0), "")

        return cleaned.strip(), calls
