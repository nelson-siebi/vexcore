"""Conversation memory manager supporting text, multimodal images, and tool calls."""

from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import Any


class ConversationMemory:
    """Stores OpenAI-format message history for a session."""

    def __init__(self, max_messages: int = 80) -> None:
        self.max_messages = max_messages
        self.messages: list[dict[str, Any]] = []

    def clear(self) -> None:
        self.messages.clear()

    def add_user_message(
        self,
        text: str,
        images: list[str] | None = None,
    ) -> None:
        """Adds a user turn, optionally with base64 data URLs or local image paths."""
        if not images:
            self.messages.append({"role": "user", "content": text})
        else:
            content: list[dict[str, Any]] = [{"type": "text", "text": text}]
            for img in images:
                data_url = self._to_data_url(img)
                if data_url:
                    content.append(
                        {"type": "image_url", "image_url": {"url": data_url}}
                    )
            self.messages.append({"role": "user", "content": content})
        self._trim()

    def add_assistant_message(
        self,
        content: str | None,
        tool_calls: list[dict[str, Any]] | None = None,
    ) -> None:
        msg: dict[str, Any] = {"role": "assistant", "content": content or ""}
        if tool_calls:
            msg["tool_calls"] = tool_calls
        self.messages.append(msg)
        self._trim()

    def add_tool_result(self, tool_call_id: str, name: str, result: str) -> None:
        # Keep tool outputs lean to protect TPM/rate limits on Groq & local models
        if len(result) > 8000:
            result = result[:5500] + "\n\n...[sortie tronquée pour préserver le contexte]...\n\n" + result[-1800:]
        self.messages.append(
            {
                "role": "tool",
                "tool_call_id": tool_call_id,
                "name": name,
                "content": result,
            }
        )
        self._trim()

    def build_payload(self, system_prompt: str) -> list[dict[str, Any]]:
        return [{"role": "system", "content": system_prompt}, *self.messages]

    def _trim(self) -> None:
        if len(self.messages) <= self.max_messages:
            return
        # Keep the most recent messages while avoiding starting on an orphan tool message
        sliced = self.messages[-self.max_messages :]
        while sliced and sliced[0].get("role") == "tool":
            sliced.pop(0)
        self.messages = sliced

    @staticmethod
    def _to_data_url(image_ref: str) -> str | None:
        if image_ref.startswith("data:image/"):
            return image_ref
        path = Path(image_ref)
        if path.exists() and path.is_file():
            mime, _ = mimetypes.guess_type(str(path))
            mime = mime or "image/png"
            b64 = base64.b64encode(path.read_bytes()).decode("ascii")
            return f"data:{mime};base64,{b64}"
        return None
