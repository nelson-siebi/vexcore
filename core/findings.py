"""Structured Security Findings manager & Pentest Report generator (Markdown, HTML, SARIF 2.1.0)."""

from __future__ import annotations

import html
import json
import time
import uuid
from pathlib import Path
from typing import Any

from core.config import ROOT_DIR

ENGAGEMENTS_DIR = ROOT_DIR / ".vexcore" / "engagements"
ARTIFACTS_DIR = ROOT_DIR / ".vexcore" / "artifacts"

_SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
_SEVERITY_LABELS = {
    "critical": "Critical",
    "high": "High",
    "medium": "Medium",
    "low": "Low",
    "info": "Info",
}
_SARIF_LEVELS = {
    "critical": "error",
    "high": "error",
    "medium": "warning",
    "low": "note",
    "info": "note",
}


class FindingsManager:
    """Stores vulnerability findings per engagement and exports structured Markdown, HTML, and SARIF reports."""

    def __init__(
        self,
        engagements_dir: Path = ENGAGEMENTS_DIR,
        artifacts_dir: Path = ARTIFACTS_DIR,
    ) -> None:
        self.engagements_dir = engagements_dir
        self.artifacts_dir = artifacts_dir

    def _file(self, engagement: str) -> Path:
        safe = "".join(c for c in (engagement or "default") if c.isalnum() or c in ("-", "_"))[:48] or "default"
        d = self.engagements_dir / safe
        d.mkdir(parents=True, exist_ok=True)
        return d / "findings.json"

    def _load(self, engagement: str) -> list[dict[str, Any]]:
        f = self._file(engagement)
        if not f.exists():
            return []
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self, engagement: str, items: list[dict[str, Any]]) -> None:
        f = self._file(engagement)
        f.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")

    def add_finding(
        self,
        *,
        title: str,
        severity: str,
        asset: str,
        description: str,
        evidence: str = "",
        remediation: str = "",
        cvss_score: float | None = None,
        cwe: str = "",
        owasp: str = "",
        engagement: str = "default",
    ) -> dict[str, Any]:
        sev_key = severity.strip().lower()
        if sev_key not in _SEVERITY_ORDER:
            sev_key = "medium"
        fid = f"VEX-{uuid.uuid4().hex[:6].upper()}"
        entry: dict[str, Any] = {
            "id": fid,
            "title": title.strip(),
            "severity": _SEVERITY_LABELS[sev_key],
            "severity_key": sev_key,
            "cvss_score": float(cvss_score) if cvss_score is not None else None,
            "cwe": cwe.strip(),
            "owasp": owasp.strip(),
            "asset": asset.strip(),
            "description": description.strip(),
            "evidence": evidence.strip(),
            "remediation": remediation.strip(),
            "status": "open",
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        }
        items = self._load(engagement)
        items.append(entry)
        self._save(engagement, items)
        return entry

    def list_findings(self, engagement: str = "default") -> list[dict[str, Any]]:
        items = self._load(engagement)
        return sorted(items, key=lambda x: (_SEVERITY_ORDER.get(x.get("severity_key", "info"), 4), x.get("id", "")))

    def update_status(self, finding_id: str, status: str, engagement: str = "default") -> dict[str, Any] | None:
        items = self._load(engagement)
        for item in items:
            if item.get("id") == finding_id:
                item["status"] = status.strip().lower()
                self._save(engagement, items)
                return item
        return None

    def delete_finding(self, finding_id: str, engagement: str = "default") -> bool:
        items = self._load(engagement)
        kept = [i for i in items if i.get("id") != finding_id]
        if len(kept) == len(items):
            return False
        self._save(engagement, kept)
        return True

    def export_report(
        self,
        engagement: str = "default",
        fmt: str = "markdown",
        title: str | None = None,
    ) -> Path:
        items = self.list_findings(engagement)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        safe_eng = "".join(c for c in (engagement or "default") if c.isalnum() or c in ("-", "_"))[:48] or "default"
        report_title = title or f"Rapport d'Audit de Sécurité — {safe_eng}"
        fmt_l = fmt.strip().lower()

        if fmt_l == "sarif":
            out_path = self.artifacts_dir / f"report_{safe_eng}.sarif.json"
            out_path.write_text(
                json.dumps(self._build_sarif(items), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            return out_path

        if fmt_l == "html":
            out_path = self.artifacts_dir / f"report_{safe_eng}.html"
            out_path.write_text(self._build_html(report_title, items), encoding="utf-8")
            return out_path

        out_path = self.artifacts_dir / f"report_{safe_eng}.md"
        out_path.write_text(self._build_markdown(report_title, items), encoding="utf-8")
        return out_path

    @staticmethod
    def _counts(items: list[dict[str, Any]]) -> dict[str, int]:
        counts = {k: 0 for k in _SEVERITY_ORDER}
        for it in items:
            sk = it.get("severity_key", "info")
            counts[sk] = counts.get(sk, 0) + 1
        return counts

    def _build_markdown(self, title: str, items: list[dict[str, Any]]) -> str:
        counts = self._counts(items)
        lines = [
            f"# {title}",
            f"_Généré par VexCore le {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}_",
            "",
            "## Synthèse exécutive",
            "",
            "| Sévérité | Nombre |",
            "| :--- | :---: |",
            f"| **Critical** | {counts['critical']} |",
            f"| **High** | {counts['high']} |",
            f"| **Medium** | {counts['medium']} |",
            f"| **Low** | {counts['low']} |",
            f"| **Info** | {counts['info']} |",
            f"| **Total** | **{len(items)}** |",
            "",
            "## Constats détaillés",
            "",
        ]
        if not items:
            lines.append("_Aucun constat enregistré pour cet engagement._")
            return "\n".join(lines)

        for it in items:
            meta_parts = [f"**ID :** `{it['id']}`", f"**Sévérité :** `{it['severity']}`", f"**Actif :** `{it['asset']}`"]
            if it.get("cvss_score") is not None:
                meta_parts.append(f"**CVSS :** `{it['cvss_score']}`")
            if it.get("cwe"):
                meta_parts.append(f"**CWE :** `{it['cwe']}`")
            if it.get("owasp"):
                meta_parts.append(f"**OWASP :** `{it['owasp']}`")
            meta_parts.append(f"**Statut :** `{it.get('status', 'open')}`")

            lines.append(f"### [{it['severity']}] {it['title']} (`{it['id']}`)")
            lines.append(" · ".join(meta_parts))
            lines.append("")
            lines.append(f"**Description :**\n{it['description']}")
            if it.get("evidence"):
                lines.append(f"\n**Preuve / Observation :**\n```\n{it['evidence']}\n```")
            if it.get("remediation"):
                lines.append(f"\n**Remédiation recommandée :**\n{it['remediation']}")
            lines.append("\n---\n")
        return "\n".join(lines)

    def _build_html(self, title: str, items: list[dict[str, Any]]) -> str:
        counts = self._counts(items)
        colors = {
            "critical": "#dc2626",
            "high": "#ea580c",
            "medium": "#d97706",
            "low": "#2563eb",
            "info": "#6b7280",
        }
        cards: list[str] = []
        for it in items:
            sk = it.get("severity_key", "info")
            badge_bg = colors.get(sk, "#6b7280")
            ev_block = (
                f"<h4>Preuve</h4><pre>{html.escape(it['evidence'])}</pre>"
                if it.get("evidence")
                else ""
            )
            rem_block = (
                f"<h4>Remédiation</h4><p>{html.escape(it['remediation'])}</p>"
                if it.get("remediation")
                else ""
            )
            cards.append(
                f"""<section class="finding">
  <div class="finding-head">
    <span class="badge" style="background:{badge_bg}">{html.escape(it['severity'])}</span>
    <h3>{html.escape(it['title'])}</h3>
    <code>{html.escape(it['id'])}</code>
  </div>
  <div class="meta">Actif : <code>{html.escape(it['asset'])}</code> · CVSS : <code>{html.escape(str(it.get('cvss_score') or 'N/A'))}</code> · CWE : <code>{html.escape(it.get('cwe') or 'N/A')}</code> · Statut : <code>{html.escape(it.get('status', 'open'))}</code></div>
  <p>{html.escape(it['description'])}</p>
  {ev_block}
  {rem_block}
</section>"""
            )
        cards_html = "\n".join(cards) or "<p>Aucun constat enregistré.</p>"
        return f"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="UTF-8" />
<title>{html.escape(title)}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; max-width: 960px; margin: 32px auto; padding: 0 20px; color: #111827; line-height: 1.55; }}
  h1 {{ margin-bottom: 4px; }}
  .sub {{ color: #6b7280; font-size: 0.9rem; margin-bottom: 24px; }}
  .summary {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px; margin-bottom: 28px; }}
  .kpi {{ border: 1px solid #e5e7eb; border-radius: 10px; padding: 12px; text-align: center; }}
  .kpi strong {{ display: block; font-size: 1.5rem; }}
  .finding {{ border: 1px solid #e5e7eb; border-radius: 10px; padding: 16px 20px; margin-bottom: 16px; background: #fff; }}
  .finding-head {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
  .finding-head h3 {{ margin: 0; flex: 1; }}
  .badge {{ color: #fff; padding: 3px 10px; border-radius: 999px; font-size: 0.78rem; font-weight: 700; text-transform: uppercase; }}
  .meta {{ color: #4b5563; font-size: 0.85rem; margin: 8px 0 12px; }}
  pre {{ background: #111827; color: #f9fafb; padding: 12px; border-radius: 8px; overflow-x: auto; font-size: 0.84rem; }}
  code {{ background: #f3f4f6; padding: 1px 5px; border-radius: 4px; font-size: 0.88em; }}
</style>
</head>
<body>
  <h1>{html.escape(title)}</h1>
  <div class="sub">Généré par VexCore le {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}</div>
  <div class="summary">
    <div class="kpi"><strong style="color:#dc2626">{counts['critical']}</strong>Critical</div>
    <div class="kpi"><strong style="color:#ea580c">{counts['high']}</strong>High</div>
    <div class="kpi"><strong style="color:#d97706">{counts['medium']}</strong>Medium</div>
    <div class="kpi"><strong style="color:#2563eb">{counts['low']}</strong>Low</div>
    <div class="kpi"><strong style="color:#6b7280">{counts['info']}</strong>Info</div>
  </div>
  {cards_html}
</body>
</html>"""

    @staticmethod
    def _build_sarif(items: list[dict[str, Any]]) -> dict[str, Any]:
        rules = []
        results = []
        for it in items:
            rid = it.get("cwe") or it["id"]
            rules.append(
                {
                    "id": rid,
                    "name": it["title"],
                    "shortDescription": {"text": it["title"]},
                    "fullDescription": {"text": it["description"]},
                }
            )
            results.append(
                {
                    "ruleId": rid,
                    "level": _SARIF_LEVELS.get(it.get("severity_key", "info"), "note"),
                    "message": {"text": f"{it['title']} — {it['description']}"},
                    "locations": [
                        {"physicalLocation": {"artifactLocation": {"uri": it["asset"]}}}
                    ],
                }
            )
        return {
            "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {"driver": {"name": "VexCore", "version": "1.0.0", "rules": rules}},
                    "results": results,
                }
            ],
        }
