"""Persistent structured diagnostic logger (JSONL with rotation and secret redaction).

Logs are stored in `<root>/.vexcore/logs/vexcore.jsonl` so users can easily inspect
or share diagnostics after real tests and projects.
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from core.config import ROOT_DIR

LOGS_DIR = ROOT_DIR / ".vexcore" / "logs"
LOG_FILE = LOGS_DIR / "vexcore.jsonl"
MAX_LOG_BYTES = 5 * 1024 * 1024  # 5 MB per file
MAX_BACKUPS = 3

_SECRET_KEY_RE = re.compile(
    r"(api[_-]?key|token|password|passwd|secret|authorization|cookie|bearer)",
    re.IGNORECASE,
)
_INLINE_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{12,}|gsk_[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9._-]{12,})"
)


def _redact(value: Any, depth: int = 0) -> Any:
    if depth > 4:
        return "[...]"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if _SECRET_KEY_RE.search(str(k)):
                out[str(k)] = "***REDACTED***"
            else:
                out[str(k)] = _redact(v, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact(v, depth + 1) for v in value[:30]]
    if isinstance(value, str):
        s = _INLINE_SECRET_RE.sub("***REDACTED***", value)
        return s[:800] + ("...[truncated]" if len(s) > 800 else "")
    return value


class DiagnosticLogger:
    """Thread-safe rotating JSONL logger for VexCore engine, tools, context, and errors."""

    def __init__(self, log_file: Path = LOG_FILE) -> None:
        self.log_file = log_file
        self._lock = threading.Lock()

    def _rotate_if_needed(self) -> None:
        try:
            if not self.log_file.exists() or self.log_file.stat().st_size < MAX_LOG_BYTES:
                return
            for idx in range(MAX_BACKUPS, 0, -1):
                src = self.log_file if idx == 1 else self.log_file.with_suffix(f".{idx - 1}.jsonl")
                dst = self.log_file.with_suffix(f".{idx}.jsonl")
                if src.exists():
                    if dst.exists():
                        dst.unlink()
                    src.rename(dst)
        except Exception:
            pass

    def log(self, event: str, level: str = "INFO", **fields: Any) -> None:
        """Appends a single sanitized JSONL event. Never raises."""
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z",
            "level": level.upper(),
            "event": event,
            **{k: _redact(v) for k, v in fields.items()},
        }
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with self._lock:
            try:
                self.log_file.parent.mkdir(parents=True, exist_ok=True)
                self._rotate_if_needed()
                with self.log_file.open("a", encoding="utf-8") as f:
                    f.write(line)
            except Exception:
                pass

    def read_recent(self, limit: int = 200, level: str | None = None) -> list[dict[str, Any]]:
        """Reads up to `limit` most recent log entries."""
        if not self.log_file.exists():
            return []
        try:
            lines = self.log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception:
            return []
        out: list[dict[str, Any]] = []
        lvl_filter = level.upper() if level else None
        for raw in reversed(lines):
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except Exception:
                continue
            if lvl_filter and obj.get("level") != lvl_filter:
                continue
            out.append(obj)
            if len(out) >= limit:
                break
        out.reverse()
        return out


diag_logger = DiagnosticLogger()
