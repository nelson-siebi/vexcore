"""Phase 2 tests: granular permissions, hooks, audit log, auto-compaction, usage tracking, parallel tools/subagents, ripgrep, and HTTP/SSE MCP."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import ConfigManager
from core.engine import AgentEngine
from core.llm import LLMResponse, ToolCall
from core.mcp_manager import HttpMCPConnection
from core.policy import PolicyManager
from tools.search import get_search_tool_specs


def _make_cfg(tmp: Path) -> ConfigManager:
    cfg = ConfigManager(path=tmp / "config.json")
    cfg.data["workspace_dir"] = str(tmp)
    cfg.upsert_profile(
        "test",
        {
            "label": "Test",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-test-1234",
            "model": "test-model",
            "context_window": 10000,
        },
    )
    cfg.set_active_profile("test")
    return cfg


def test_permissions_and_audit() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        audit_file = tmp / "audit.jsonl"
        pm = PolicyManager(
            {
                "permissions": {
                    "allow": ["run_command(git status*)", "read_file(*.md)"],
                    "ask": ["write_file(*)"],
                    "deny": ["run_command(rm -rf*)", "write_file(.env*)"],
                }
            },
            audit_path=audit_file,
        )
        # deny > ask > allow
        assert pm.evaluate_permission("run_command", {"command": "rm -rf /"}, "high", "auto") == "deny"
        assert pm.evaluate_permission("write_file", {"path": ".env.local"}, "medium", "auto") == "deny"
        assert pm.evaluate_permission("write_file", {"path": "app.py"}, "medium", "auto") == "ask"
        assert pm.evaluate_permission("run_command", {"command": "git status -s"}, "medium", "ask_all") == "allow"
        assert pm.evaluate_permission("read_file", {"path": "README.md"}, "low", "ask_all") == "allow"

        # Audit redacts secrets
        pm.record_audit(
            tool_name="mcp_call",
            arguments={"api_key": "super_secret_token", "server": "github"},
            risk="medium",
            decision="executed",
            elapsed_ms=12,
        )
        lines = audit_file.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        rec = json.loads(lines[0])
        assert rec["arguments"]["api_key"] == "***REDACTED***"
        assert rec["decision"] == "executed"


async def test_hooks_block_and_post() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        pm = PolicyManager(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "run_command(*forbidden*)",
                            "command": "echo 'Commande interdite par hook' >&2; exit 2",
                        }
                    ],
                    "PostToolUse": [
                        {
                            "matcher": "write_file(*)",
                            "command": "echo 'Lint OK'",
                        }
                    ],
                }
            },
            audit_path=tmp / "audit.jsonl",
        )
        blocked = await pm.run_hooks("PreToolUse", "run_command", {"command": "echo forbidden"}, tmp)
        assert not blocked.allowed and "interdite par hook" in blocked.message

        allowed = await pm.run_hooks("PreToolUse", "run_command", {"command": "echo ok"}, tmp)
        assert allowed.allowed

        post = await pm.run_hooks("PostToolUse", "write_file", {"path": "a.py"}, tmp, output="ok")
        assert post.allowed and "Lint OK" in post.message


async def test_parallel_readonly_tools_and_usage_and_compaction() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cfg = _make_cfg(tmp)
        events: list[tuple[str, dict]] = []

        async def on_ev(t: str, p: dict) -> None:
            events.append((t, p))

        async def on_app(name: str, args: dict, risk: str) -> bool:
            return True

        async def on_q(q: str) -> str:
            return "ok"

        eng = AgentEngine(cfg, on_ev, on_app, on_q)
        await eng.initialize()

        # Replace read_file with a 0.15s async stub to prove 3 calls run in parallel (< 0.35s)
        async def slow_read(path: str, **kwargs) -> str:
            await asyncio.sleep(0.15)
            return f"CONTENT:{path}"

        eng.registry._tools["read_file"]["handler"] = slow_read

        step = 0

        async def fake_stream(messages, tools=None, **kwargs):
            nonlocal step
            step += 1
            if step == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(id="c1", name="read_file", arguments={"path": "a.py"}),
                        ToolCall(id="c2", name="read_file", arguments={"path": "b.py"}),
                        ToolCall(id="c3", name="read_file", arguments={"path": "c.py"}),
                    ],
                    usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
                )
            return LLMResponse(
                content="Tous les fichiers lus.",
                usage={"prompt_tokens": 150, "completion_tokens": 10, "total_tokens": 160},
            )

        eng.llm.chat_stream = fake_stream  # type: ignore[method-assign]

        t0 = time.perf_counter()
        out = await eng.run_turn("Lis a.py, b.py, c.py")
        dt = time.perf_counter() - t0
        assert "Tous les fichiers lus." in out
        assert dt < 0.40, f"Expected parallel execution (<0.40s), took {dt:.2f}s"

        # Verify order preserved in memory
        tool_msgs = [m for m in eng.memory.messages if m.get("role") == "tool"]
        assert [m["content"] for m in tool_msgs] == ["CONTENT:a.py", "CONTENT:b.py", "CONTENT:c.py"]

        # Verify token usage accumulated & emitted
        assert eng.session_usage["total_tokens"] == 280
        assert any(t == "usage_update" for t, _ in events)

        # Verify auto-compaction triggers when memory exceeds 85% of budget
        eng.config.active_profile["context_window"] = 5000  # -> active_context_chars = 12000
        for i in range(12):
            eng.memory.add_user_message(f"Question {i} " + ("x" * 900))
            eng.memory.add_assistant_message(f"Réponse {i} " + ("y" * 900))

        async def fake_compact_stream(messages, tools=None, **kwargs):
            return LLMResponse(content="- Résumé fidèle des échanges précédents.", usage={"prompt_tokens": 50, "completion_tokens": 15, "total_tokens": 65})

        eng.llm.chat_stream = fake_compact_stream  # type: ignore[method-assign]
        before_len = len(eng.memory.messages)
        did_compact = await eng.maybe_compact_memory()
        assert did_compact is True
        assert len(eng.memory.messages) < before_len
        assert "[Mémoire compactée" in eng.memory.messages[0]["content"]

        # Verify parallel subagents tool
        async def fake_sub_stream(messages, tools=None, **kwargs):
            await asyncio.sleep(0.1)
            return LLMResponse(content="OK_SUB")

        eng.llm.chat_stream = fake_sub_stream  # type: ignore[method-assign]
        par_out = await eng.registry.execute(
            "invoke_subagents_parallel",
            {
                "tasks": [
                    {"role": "Recon", "task": "Inspect A"},
                    {"role": "Audit", "task": "Inspect B"},
                ]
            },
        )
        assert "### Sous-agent : Recon" in par_out and "### Sous-agent : Audit" in par_out
        await eng.shutdown()


async def test_search_with_file_glob() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        (tmp / "a.py").write_text("VEXCORE_NEEDLE = 1\n", encoding="utf-8")
        (tmp / "b.txt").write_text("VEXCORE_NEEDLE = 2\n", encoding="utf-8")
        specs = {s["name"]: s["handler"] for s in get_search_tool_specs(tmp)}
        res = await specs["grep_search"](query="VEXCORE_NEEDLE", path=".", file_glob="*.py")
        assert "a.py" in res and "b.txt" not in res, res


def test_http_mcp_sse_and_json_parsing() -> None:
    r_json = httpx.Response(
        200,
        headers={"content-type": "application/json"},
        text=json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "ping"}]}}),
    )
    assert HttpMCPConnection._parse_response(r_json)["result"]["tools"][0]["name"] == "ping"

    sse_body = 'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"content":[{"type":"text","text":"pong"}]}}\n\n'
    r_sse = httpx.Response(200, headers={"content-type": "text/event-stream"}, text=sse_body)
    assert HttpMCPConnection._parse_response(r_sse)["result"]["content"][0]["text"] == "pong"


def run_all() -> None:
    test_permissions_and_audit()
    asyncio.run(test_hooks_block_and_post())
    asyncio.run(test_parallel_readonly_tools_and_usage_and_compaction())
    asyncio.run(test_search_with_file_glob())
    test_http_mcp_sse_and_json_parsing()
    print("ALL PHASE 2 TESTS PASSED!")


if __name__ == "__main__":
    run_all()
