"""Phase 4 tests: ${ENV_VAR} secrets, automatic fallback_profiles, fetch_url scope enforcement, multi_edit, OSV dependency parser, and Web Cyber/Audit/Policy APIs."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import ConfigManager, expand_env_str
from core.engine import AgentEngine
from core.llm import LLMClient, LLMResponse
from core.scope import ScopeManager
from tools.cyber import extract_dependencies_from_path
from tools.filesystem import get_filesystem_tool_specs
from tools.web import get_web_tool_specs
from ui.web.server import create_app


def test_env_var_expansion_and_config_redaction() -> None:
    os.environ["VEXCORE_TEST_SECRET"] = "sk-real-env-secret-42"
    try:
        assert expand_env_str("${VEXCORE_TEST_SECRET}") == "sk-real-env-secret-42"
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigManager(path=Path(td) / "config.json")
            cfg.upsert_profile(
                "env_prof",
                {
                    "label": "Env Prof",
                    "base_url": "https://api.example.com/v1",
                    "api_key": "${VEXCORE_TEST_SECRET}",
                    "model": "test-m",
                },
            )
            cfg.set_active_profile("env_prof")
            assert cfg.active_profile["api_key"] == "sk-real-env-secret-42"
            summary = cfg.public_summary()["profiles"]["env_prof"]
            assert "api_key" not in summary
            assert summary["api_key_masked"] == "${VEXCORE_TEST_SECRET}"
            assert summary["has_api_key"] is True
    finally:
        os.environ.pop("VEXCORE_TEST_SECRET", None)


async def test_automatic_fallback_profiles() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cfg = ConfigManager(path=tmp / "config.json")
        cfg.data["workspace_dir"] = str(tmp)
        cfg.upsert_profile("primary", {"base_url": "https://p1.test/v1", "api_key": "k1", "model": "m1"})
        cfg.upsert_profile("backup", {"base_url": "https://p2.test/v1", "api_key": "k2", "model": "m2"})
        cfg.set_active_profile("primary")
        cfg.data["fallback_profiles"] = ["backup"]

        async def on_ev(t: str, p: dict) -> None:
            pass

        async def on_app(n: str, a: dict, r: str) -> bool:
            return True

        async def on_q(q: str) -> str:
            return "ok"

        eng = AgentEngine(cfg, on_ev, on_app, on_q)
        await eng.initialize()

        # Primary fails with TPD quota error
        async def fail_primary(messages, tools=None, **kwargs):
            raise RuntimeError("429 tokens per day (TPD) exceeded")

        eng.llm.chat_stream = fail_primary  # type: ignore[method-assign]

        # Patch LLMClient.chat_stream for the newly instantiated backup client
        orig_stream = LLMClient.chat_stream

        async def fake_backup_stream(self, messages, tools=None, **kwargs):
            if self.profile.get("model") == "m2":
                return LLMResponse(content="Réponse réussie via profil de secours!")
            raise RuntimeError("Unexpected profile")

        LLMClient.chat_stream = fake_backup_stream  # type: ignore[method-assign]
        try:
            out = await eng.run_turn("Bonjour")
            assert "profil de secours" in out, out
        finally:
            LLMClient.chat_stream = orig_stream  # type: ignore[method-assign]
            await eng.shutdown()


async def test_fetch_url_scope_and_multi_edit_and_deps() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # 1. fetch_url enforces ScopeManager
        sm = ScopeManager(path=tmp / "scope.json")
        sm.configure(allow=["allowed.test"], enforced=True)
        web_specs = {s["name"]: s["handler"] for s in get_web_tool_specs(sm)}
        blocked = await web_specs["fetch_url"](url="https://blocked.example.com")
        assert "BLOQUÉ HORS PÉRIMÈTRE" in blocked, blocked

        # 2. multi_edit is atomic
        f = tmp / "code.py"
        f.write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
        fs_specs = {s["name"]: s["handler"] for s in get_filesystem_tool_specs(tmp)}
        multi_edit = fs_specs["multi_edit"]

        # Failing second edit must leave file completely untouched
        fail_res = await multi_edit(
            path="code.py",
            edits=[
                {"target": "a = 1", "replacement": "a = 10"},
                {"target": "NON_EXISTENT", "replacement": "x"},
            ],
        )
        assert fail_res.startswith("Erreur")
        assert f.read_text(encoding="utf-8") == "a = 1\nb = 2\nc = 3\n"

        # Valid multi_edit applies both atomically
        ok_res = await multi_edit(
            path="code.py",
            edits=[
                {"target": "a = 1", "replacement": "a = 10"},
                {"target": "c = 3", "replacement": "c = 30"},
            ],
        )
        assert "multi_edit atomique" in ok_res
        assert f.read_text(encoding="utf-8") == "a = 10\nb = 2\nc = 30\n"

        # 3. Dependency extraction across ecosystems
        (tmp / "requirements.txt").write_text("fastapi==0.115.0\nrequests>=2.31.0\n", encoding="utf-8")
        (tmp / "package.json").write_text(
            json.dumps({"dependencies": {"lodash": "^4.17.20"}}), encoding="utf-8"
        )
        deps = extract_dependencies_from_path(tmp)
        names = {(d["ecosystem"], d["name"], d["version"]) for d in deps}
        assert ("PyPI", "fastapi", "0.115.0") in names
        assert ("npm", "lodash", "4.17.20") in names


def test_web_cyber_audit_and_policy_endpoints() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cfg = ConfigManager(path=tmp / "config.json")
        cfg.data["workspace_dir"] = str(tmp)
        app = create_app(cfg, auth_token="p4-tok")
        client = TestClient(app)
        headers = {"X-VexCore-Token": "p4-tok"}

        # Policy GET/POST
        r_pol = client.post(
            "/api/policy",
            headers=headers,
            json={
                "permissions": {"allow": ["read_file(*)"], "ask": [], "deny": ["write_file(.env*)"]},
                "fallback_profiles": ["colab"],
            },
        )
        assert r_pol.status_code == 200 and r_pol.json()["ok"] is True
        assert client.get("/api/policy", headers=headers).json()["permissions"]["deny"] == ["write_file(.env*)"]

        # Cyber Scope & Findings & Audit endpoints respond cleanly
        assert client.get("/api/cyber/scope", headers=headers).status_code == 200
        assert client.get("/api/cyber/findings", headers=headers).status_code == 200
        assert client.get("/api/audit", headers=headers).status_code == 200


def run_all() -> None:
    test_env_var_expansion_and_config_redaction()
    asyncio.run(test_automatic_fallback_profiles())
    asyncio.run(test_fetch_url_scope_and_multi_edit_and_deps())
    test_web_cyber_audit_and_policy_endpoints()
    print("ALL PHASE 4 TESTS PASSED!")


if __name__ == "__main__":
    run_all()
