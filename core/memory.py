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

    def add_tool_result(
        self, tool_call_id: str, name: str, result: str, max_chars: int = 12000
    ) -> None:
        cap = max(3000, int(max_chars))
        if len(result) > cap:
            head = int(cap * 0.72)
            tail = cap - head
            result = (
                result[:head]
                + "\n\n...[sortie tronquée pour préserver le contexte]...\n\n"
                + result[-tail:]
            )
        self.messages.append(
            {
                "role": "tool",
                "tool_call_id": tool_call_id,
                "name": name,
                "content": result,
            }
        )
        self._trim()

    @staticmethod
    def _msg_len(m: dict[str, Any]) -> int:
        c = m.get("content")
        if isinstance(c, str):
            return len(c)
        if isinstance(c, list):
            return sum(len(str(p.get("text", ""))) for p in c if isinstance(p, dict))
        return 0

    def estimate_chars(self) -> int:
        return sum(self._msg_len(m) for m in self.messages)

    def get_compaction_slice(self, keep_recent: int = 8) -> tuple[list[dict[str, Any]], int]:
        """Returns (old_messages, split_index) suitable for semantic summarization without splitting tool turns."""
        if len(self.messages) <= keep_recent + 2:
            return [], 0
        split_idx = len(self.messages) - keep_recent
        # Never start the kept tail on an orphan `tool` message
        while split_idx > 0 and self.messages[split_idx].get("role") == "tool":
            split_idx -= 1
        if split_idx < 2:
            return [], 0
        return self.messages[:split_idx], split_idx

    def apply_compaction(self, summary_text: str, split_idx: int) -> None:
        """Replaces messages[:split_idx] with a single compact summary turn."""
        if split_idx <= 0 or split_idx >= len(self.messages):
            return
        summary_msg = {
            "role": "user",
            "content": f"[Mémoire compactée des échanges précédents]\n{summary_text.strip()}",
        }
        tail = self.messages[split_idx:]
        while tail and tail[0].get("role") == "tool":
            tail.pop(0)
        self.messages = [summary_msg, *tail]

    @staticmethod
    def _compact_tool_text(raw: str, keep: int = 320) -> str:
        if len(raw) <= keep + 80:
            return raw
        return raw[:keep].replace("\n", " ") + " ... [résultat précédent compacté]"

    def build_payload(
        self,
        system_prompt: str,
        max_history_chars: int = 36000,
        emergency_shrink: bool = False,
    ) -> list[dict[str, Any]]:
        """Builds an OpenAI message payload, compacting old AND intra-turn tool dumps to stay under context limits."""
        # Find index of the most recent user message (current turn starts here)
        last_user_idx = -1
        for i in range(len(self.messages) - 1, -1, -1):
            if self.messages[i].get("role") == "user":
                last_user_idx = i
                break

        # Also protect the last 2 tool results in the current turn unless emergency_shrink is requested
        recent_tool_indices: set[int] = set()
        for i in range(len(self.messages) - 1, max(-1, last_user_idx - 1), -1):
            if self.messages[i].get("role") == "tool":
                recent_tool_indices.add(i)
                if len(recent_tool_indices) >= (1 if emergency_shrink else 2):
                    break

        compacted: list[dict[str, Any]] = []
        for idx, msg in enumerate(self.messages):
            if msg.get("role") == "tool" and idx < last_user_idx:
                raw = str(msg.get("content") or "")
                compacted.append({**msg, "content": self._compact_tool_text(raw, keep=260)})
                continue
            compacted.append(dict(msg))

        # 1. If still over budget, compact older tool results INSIDE the current turn too
        total = sum(self._msg_len(m) for m in compacted)
        if total > max_history_chars or emergency_shrink:
            for idx in range(max(0, last_user_idx), len(compacted)):
                if total <= max_history_chars and not emergency_shrink:
                    break
                if idx in recent_tool_indices:
                    continue
                if compacted[idx].get("role") == "tool":
                    raw = str(compacted[idx].get("content") or "")
                    if len(raw) > 360:
                        shrunk = self._compact_tool_text(raw, keep=260)
                        total -= len(raw) - len(shrunk)
                        compacted[idx]["content"] = shrunk

        # 2. Trim oldest messages prior to current turn if still over budget
        cut = 0
        while total > max_history_chars and cut < max(0, last_user_idx):
            total -= self._msg_len(compacted[cut])
            cut += 1
        if cut > 0:
            compacted = compacted[cut:]
            while compacted and compacted[0].get("role") == "tool":
                compacted.pop(0)

        # 3. Last resort: if total is STILL over budget (e.g. a single giant file/tool result),
        # safely truncate oversized text blocks in the current turn while keeping head + tail.
        if total > max_history_chars:
            for m in compacted:
                if total <= max_history_chars:
                    break
                c = m.get("content")
                if isinstance(c, str) and len(c) > 1800:
                    target_len = max(1200, len(c) - (total - max_history_chars))
                    head = int(target_len * 0.68)
                    tail = target_len - head
                    new_c = (
                        c[:head]
                        + "\n\n...[contenu tronqué automatiquement pour tenir dans la fenêtre de contexte]...\n\n"
                        + c[-tail:]
                    )
                    total -= len(c) - len(new_c)
                    m["content"] = new_c

        return [{"role": "system", "content": system_prompt}, *compacted]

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
