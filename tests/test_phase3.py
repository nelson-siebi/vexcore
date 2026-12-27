"""Phase 3 tests: Scope/RoE enforcement, Findings & MD/HTML/SARIF reports, Scanner Parsers, Secret Scanner, and PTY sessions."""

from __future__ import annotations

import asyncio
import json
import platform
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.findings import FindingsManager
from core.scope import ScopeManager
from tools.cyber import (
    get_cyber_tool_specs,
    parse_ffuf_json,
    parse_nmap_xml,
    parse_nuclei_jsonl,
    parse_sarif_json,
)
from tools.pty_session import PTYManager, get_pty_tool_specs


def test_scope_manager_roe() -> None:
    with tempfile.TemporaryDirectory() as td:
        sm = ScopeManager(path=Path(td) / "scope.json")
        sm.configure(
            allow=["*.example.com", "10.10.0.0/16"],
            exclude=["prod.example.com", "10.10.99.5"],
            enforced=True,
            engagement="client_demo",
        )
        ok, _ = sm.check_target("https://api.example.com/v1")
        assert ok
        ok, _ = sm.check_target("10.10.1.42")
        assert ok
        ok, _ = sm.check_target("http://127.0.0.1:8000")
        assert ok

        # Excluded host always blocked
        ok, msg = sm.check_target("https://prod.example.com")
        assert not ok and "EXCLUE" in msg
        ok, _ = sm.check_target("10.10.99.5")
        assert not ok

        # Out-of-scope host blocked
        ok, msg = sm.check_target("https://google.com")
        assert not ok and "HORS PÉRIMÈTRE" in msg


def test_findings_and_report_exports() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        fm = FindingsManager(engagements_dir=tmp / "eng", artifacts_dir=tmp / "art")
        f1 = fm.add_finding(
            title="SQL Injection on /search",
            severity="critical",
            cvss_score=9.8,
            cwe="CWE-89",
            owasp="A03:2021",
            asset="https://api.example.com/search",
            description="Unsanitized parameter concatenated into SQL query.",
            evidence="GET /search?q=' OR 1=1-- -> 500 SQL syntax error",
            remediation="Use parameterized queries.",
            engagement="audit1",
        )
        fm.add_finding(
            title="Missing HSTS Header",
            severity="low",
            asset="https://api.example.com/",
            description="Strict-Transport-Security header is missing.",
            engagement="audit1",
        )
        listed = fm.list_findings("audit1")
        assert len(listed) == 2 and listed[0]["severity"] == "Critical"

        md_path = fm.export_report("audit1", fmt="markdown")
        assert md_path.exists() and "SQL Injection on /search" in md_path.read_text(encoding="utf-8")

        html_path = fm.export_report("audit1", fmt="html")
        html_txt = html_path.read_text(encoding="utf-8")
        assert html_path.exists() and "CWE-89" in html_txt and "Critical" in html_txt

        sarif_path = fm.export_report("audit1", fmt="sarif")
        sarif = json.loads(sarif_path.read_text(encoding="utf-8"))
        assert sarif["version"] == "2.1.0" and len(sarif["runs"][0]["results"]) == 2

        assert fm.update_status(f1["id"], "fixed", engagement="audit1")["status"] == "fixed"


def test_security_output_parsers() -> None:
    nmap_sample = """<?xml version="1.0"?>
    <nmaprun>
      <host>
        <address addr="10.10.1.5"/>
        <hostnames><hostname name="web.lab"/></hostnames>
        <ports>
          <port protocol="tcp" portid="80"><state state="open"/><service name="http" product="nginx" version="1.24"/></port>
          <port protocol="tcp" portid="22"><state state="closed"/></port>
        </ports>
      </host>
    </nmaprun>"""
    n_out = parse_nmap_xml(nmap_sample)
    assert "10.10.1.5" in n_out and "80/tcp" in n_out and "nginx 1.24" in n_out and "22/tcp" not in n_out

    nuclei_sample = json.dumps(
        {"template-id": "git-config", "matched-at": "https://a.test/.git/config", "info": {"severity": "high", "name": "Exposed Git Config"}}
    )
    nu_out = parse_nuclei_jsonl(nuclei_sample)
    assert "HIGH" in nu_out and "git-config" in nu_out

    sarif_sample = json.dumps(
        {
            "version": "2.1.0",
            "runs": [
                {
                    "results": [
                        {
                            "ruleId": "python.lang.security.audit.eval",
                            "level": "error",
                            "message": {"text": "Avoid eval()"},
                            "locations": [{"physicalLocation": {"artifactLocation": {"uri": "app.py"}, "region": {"startLine": 42}}}],
                        }
                    ]
                }
            ],
        }
    )
    s_out = parse_sarif_json(sarif_sample)
    assert "app.py:42" in s_out and "Avoid eval()" in s_out

    ffuf_sample = json.dumps({"results": [{"status": 200, "length": 1024, "words": 120, "url": "https://a.test/admin"}]})
    f_out = parse_ffuf_json(ffuf_sample)
    assert "200" in f_out and "https://a.test/admin" in f_out


async def test_secret_scanner_and_http_scope_block() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        fake_key = "AKIA" + "1234567890ABCDEF"
        (tmp / "leak.py").write_text(f'AWS_KEY = "{fake_key}"\n', encoding="utf-8")
        sm = ScopeManager(path=tmp / "scope.json")
        sm.configure(allow=["allowed.test"], enforced=True)
        fm = FindingsManager(engagements_dir=tmp / "eng", artifacts_dir=tmp / "art")
        specs = {s["name"]: s["handler"] for s in get_cyber_tool_specs(tmp, sm, fm)}

        # Secret scanner detects & masks the key
        scan_out = await specs["scan_secrets"](path=".")
        assert "AWS Access Key ID" in scan_out and "leak.py:1" in scan_out
        assert fake_key not in scan_out, "Raw secret must be masked in scan_secrets output!"

        # http_inspect blocks out-of-scope target before sending any request
        http_out = await specs["http_inspect"](url="https://outofscope.example.com")
        assert "BLOQUÉ HORS PÉRIMÈTRE" in http_out


async def test_pty_persistent_session() -> None:
    if platform.system() == "Windows":
        return
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        pm = PTYManager()
        specs = {s["name"]: s["handler"] for s in get_pty_tool_specs(tmp, pm)}
        pty_tool = specs["pty_session"]

        opened = await pty_tool(action="open", command="/bin/bash")
        assert "Session PTY ouverte" in opened
        sid = list(pm.sessions.keys())[0]

        # Set an env var in step 1 and read it back in step 2 (proving persistence!)
        await pty_tool(action="send", session_id=sid, input_text="export VEX_STATE=PERSIST_OK")
        out = await pty_tool(action="send", session_id=sid, input_text="echo $VEX_STATE")
        assert "PERSIST_OK" in out, out

        closed = await pty_tool(action="close", session_id=sid)
        assert "fermée" in closed and not pm.sessions


def run_all() -> None:
    test_scope_manager_roe()
    test_findings_and_report_exports()
    test_security_output_parsers()
    asyncio.run(test_secret_scanner_and_http_scope_block())
    asyncio.run(test_pty_persistent_session())
    print("ALL PHASE 3 TESTS PASSED!")


if __name__ == "__main__":
    run_all()
