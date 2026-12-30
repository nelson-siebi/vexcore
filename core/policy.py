"""Granular permission rules (allow/ask/deny), lifecycle hooks, and immutable JSONL audit log."""

from __future__ import annotations

import asyncio
import base64
import fnmatch
import json
import os
import platform
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.config import ROOT_DIR

AUDIT_LOG_PATH = ROOT_DIR / ".vexcore" / "audit.jsonl"

_RULE_RE = re.compile(r"^([a-zA-Z0-9_.-]+)(?:\((.*)\))?$")
_SECRET_KEYS = ("api_key", "token", "password", "secret", "authorization")


def _extract_target_text(tool_name: str, arguments: dict[str, Any]) -> str:
    """Extracts the primary matching string for a tool invocation (command, path, url, server:tool)."""
    if tool_name in {"run_command", "run_background"}:
        return str(arguments.get("command", "")).strip()
    if tool_name in {"read_file", "write_file", "edit_file", "delete_file", "list_dir"}:
        return str(arguments.get("path", "")).strip()
    if tool_name in {"find_files", "grep_search"}:
        return str(arguments.get("path", ".")).strip()
    if tool_name == "fetch_url":
        return str(arguments.get("url", "")).strip()
    if tool_name == "search_web":
        return str(arguments.get("query", "")).strip()
    if tool_name in {"mcp_call", "mcp_get_schema"}:
        srv = str(arguments.get("server", "")).strip()
        tl = str(arguments.get("tool", "")).strip()
        return f"{srv}:{tl}" if srv or tl else ""
    return json.dumps(arguments, ensure_ascii=False, sort_keys=True)


def _match_rule(rule: str, tool_name: str, target_text: str) -> bool:
    rule = rule.strip()
    if not rule:
        return False
    m = _RULE_RE.match(rule)
    if not m:
        return False
    rule_tool, pattern = m.group(1), m.group(2)
    if not fnmatch.fnmatch(tool_name.lower(), rule_tool.lower()):
        return False
    if pattern is None or pattern == "*":
        return True
    pat = pattern.strip()
    return fnmatch.fnmatch(target_text.lower(), pat.lower()) or fnmatch.fnmatch(
        Path(target_text).name.lower(), pat.lower()
    )


def _redact_args(arguments: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for k, v in arguments.items():
        if any(sk in k.lower() for sk in _SECRET_KEYS):
            clean[k] = "***REDACTED***"
        elif isinstance(v, str) and len(v) > 300:
            clean[k] = v[:300] + "...[truncated]"
        else:
            clean[k] = v
    return clean


@dataclass
class HookResult:
    allowed: bool = True
    message: str = ""


class PolicyManager:
    """Evaluates granular tool permissions, runs Pre/Post hooks, and records an audit trail."""

    def __init__(self, config_data: dict[str, Any], audit_path: Path = AUDIT_LOG_PATH) -> None:
        self.config_data = config_data
        self.audit_path = audit_path

    def _permissions(self) -> dict[str, list[str]]:
        raw = self.config_data.get("permissions")
        if not isinstance(raw, dict):
            return {"allow": [], "ask": [], "deny": []}
        return {
            "allow": [str(r) for r in raw.get("allow", []) if isinstance(r, str)],
            "ask": [str(r) for r in raw.get("ask", []) if isinstance(r, str)],
            "deny": [str(r) for r in raw.get("deny", []) if isinstance(r, str)],
        }

    def evaluate_permission(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        risk: str,
        approval_mode: str,
    ) -> str:
        """Returns 'allow', 'ask', or 'deny'. Precedence: deny > ask > allow > mode/risk."""
        perms = self._permissions()
        target = _extract_target_text(tool_name, arguments)

        for rule in perms["deny"]:
            if _match_rule(rule, tool_name, target):
                return "deny"
        for rule in perms["ask"]:
            if _match_rule(rule, tool_name, target):
                return "ask"
        for rule in perms["allow"]:
            if _match_rule(rule, tool_name, target):
                return "allow"

        # Default fallback based on approval_mode & risk
        if approval_mode == "auto":
            return "allow"
        if approval_mode == "ask_all":
            return "allow" if risk == "none" else "ask"
        return "ask" if risk in {"medium", "high"} else "allow"

    async def run_hooks(
        self,
        event: str,
        tool_name: str,
        arguments: dict[str, Any],
        workspace_dir: Path,
        output: str = "",
        is_error: bool = False,
    ) -> HookResult:
        """Runs configured shell hooks for PreToolUse, PostToolUse, or OnError."""
        hooks_cfg = self.config_data.get("hooks")
        if not isinstance(hooks_cfg, dict):
            return HookResult(allowed=True)
        entries = hooks_cfg.get(event)
        if not isinstance(entries, list) or not entries:
            return HookResult(allowed=True)

        target = _extract_target_text(tool_name, arguments)
        messages: list[str] = []

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            matcher = str(entry.get("matcher", "*")).strip() or "*"
            cmd = str(entry.get("command", "")).strip()
            if not cmd:
                continue
            if matcher != "*" and not _match_rule(matcher, tool_name, target):
                continue

            timeout = max(2, min(int(entry.get("timeout", 15)), 60))
            env = {
                **os.environ,
                "VEXCORE_HOOK_EVENT": event,
                "VEXCORE_TOOL_NAME": tool_name,
                "VEXCORE_TOOL_TARGET": target,
                "VEXCORE_TOOL_ARGS_JSON": json.dumps(_redact_args(arguments), ensure_ascii=False),
                "VEXCORE_WORKSPACE": str(workspace_dir),
                "VEXCORE_TOOL_ERROR": "1" if is_error else "0",
                "VEXCORE_TOOL_OUTPUT_PREVIEW": output[:1000],
            }
            try:
                if platform.system() == "Windows":
                    ps_script = "$ProgressPreference = 'SilentlyContinue'\n" + cmd
                    encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
                    proc = await asyncio.create_subprocess_exec(
                        "powershell",
                        "-NoProfile",
                        "-NonInteractive",
                        "-OutputFormat",
                        "Text",
                        "-EncodedCommand",
                        encoded,
                        cwd=str(workspace_dir),
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=env,
                    )
                else:
                    proc = await asyncio.create_subprocess_exec(
                        "/bin/bash",
                        "-lc",
                        cmd,
                        cwd=str(workspace_dir),
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        env=env,
                    )
                stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
                out_txt = (stderr_b.decode("utf-8", errors="replace").strip() or stdout_b.decode("utf-8", errors="replace").strip())
                if proc.returncode != 0:
                    if event == "PreToolUse":
                        reason = out_txt or f"Bloqué par hook PreToolUse (code {proc.returncode})."
                        return HookResult(allowed=False, message=reason)
                    if out_txt:
                        messages.append(out_txt)
                elif out_txt:
                    messages.append(out_txt)
            except asyncio.TimeoutError:
                if event == "PreToolUse":
                    return HookResult(allowed=False, message=f"Hook PreToolUse expiré ({timeout}s).")
            except Exception as exc:
                if event == "PreToolUse":
                    return HookResult(allowed=False, message=f"Erreur hook PreToolUse : {exc}")

        return HookResult(allowed=True, message="\n".join(messages))

    def record_audit(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        risk: str,
        decision: str,
        elapsed_ms: int = 0,
        is_error: bool = False,
        actor: str = "main",
    ) -> None:
        """Appends a structured audit record to .vexcore/audit.jsonl."""
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            record = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "actor": actor,
                "tool": tool_name,
                "arguments": _redact_args(arguments),
                "risk": risk,
                "decision": decision,
                "elapsed_ms": elapsed_ms,
                "is_error": is_error,
            }
            with self.audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:
            pass
