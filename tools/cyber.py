"""Authorized cybersecurity toolkit: Scope/RoE, Findings/Reports, HTTP Security Inspector, Scanner Parsers, and SAST Secret Scanner."""

from __future__ import annotations

import json
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx

from core.findings import FindingsManager
from core.scope import ScopeManager

_SEC_HEADERS = (
    "strict-transport-security",
    "content-security-policy",
    "x-frame-options",
    "x-content-type-options",
    "referrer-policy",
    "permissions-policy",
)

_IGNORED_SCAN_DIRS = {
    ".git",
    ".vexcore",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "dist",
    "build",
    ".mypy_cache",
    ".pytest_cache",
}

_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("AWS Access Key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("GitHub Token", re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("GitHub Fine-Grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("OpenAI / Anthropic Key", re.compile(r"\bsk-(proj-|ant-)?[A-Za-z0-9_-]{24,}\b")),
    ("Groq API Key", re.compile(r"\bgsk_[A-Za-z0-9]{24,}\b")),
    ("OpenRouter Key", re.compile(r"\bsk-or-v1-[A-Za-z0-9]{24,}\b")),
    ("Stripe Live Secret", re.compile(r"\bsk_live_[A-Za-z0-9]{20,}\b")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b")),
    ("Private Key Header", re.compile(r"-----BEGIN (RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----")),
    ("Google API Key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("JWT Token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
]

_ASSIGN_SECRET_RE = re.compile(
    r"(?i)(api_?key|secret|password|passwd|token|auth_?key)\s*[:=]\s*['\"]([A-Za-z0-9+/=._-]{16,})['\"]"
)


def _shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    freq: dict[str, int] = {}
    for ch in s:
        freq[ch] = freq.get(ch, 0) + 1
    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in freq.values())


def _mask_secret(val: str) -> str:
    if len(val) <= 10:
        return val[:2] + "***" + val[-2:]
    return val[:4] + "..." + val[-4:]


def parse_nmap_xml(xml_text: str) -> str:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        return f"Erreur parsing Nmap XML : {exc}"

    out: list[str] = ["### Résumé Nmap XML"]
    hosts = root.findall("host")
    if not hosts:
        return "Aucun hôte trouvé dans ce XML Nmap."

    for host in hosts:
        addr_el = host.find("address")
        ip = addr_el.get("addr", "?") if addr_el is not None else "?"
        hn_el = host.find("hostnames/hostname")
        hn = f" ({hn_el.get('name')})" if hn_el is not None and hn_el.get("name") else ""
        ports_rows: list[str] = []
        for port in host.findall("ports/port"):
            state_el = port.find("state")
            if state_el is None or state_el.get("state") != "open":
                continue
            pid = port.get("portid", "?")
            proto = port.get("protocol", "tcp")
            svc = port.find("service")
            svc_name = svc.get("name", "") if svc is not None else ""
            prod = svc.get("product", "") if svc is not None else ""
            ver = svc.get("version", "") if svc is not None else ""
            detail = " ".join(x for x in (prod, ver) if x).strip()
            ports_rows.append(f"| `{pid}/{proto}` | `{svc_name}` | {detail or '-'} |")

        out.append(f"\n**Hôte : `{ip}`{hn}** — {len(ports_rows)} port(s) ouvert(s)")
        if ports_rows:
            out.append("| Port | Service | Version / Détail |")
            out.append("| :--- | :--- | :--- |")
            out.extend(ports_rows)
    return "\n".join(out)


def parse_nuclei_jsonl(raw_text: str) -> str:
    rows: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                rows.append(obj)
        except json.JSONDecodeError:
            continue
    if not rows:
        return "Aucun résultat Nuclei JSONL valide détecté."

    sev_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
    rows.sort(key=lambda r: sev_rank.get(str(r.get("info", {}).get("severity", "info")).lower(), 4))
    lines = [
        f"### Résumé Nuclei ({len(rows)} constat(s))",
        "| Sévérité | Template | Cible | Détail |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for r in rows[:60]:
        info = r.get("info") if isinstance(r.get("info"), dict) else {}
        sev = str(info.get("severity", "info")).upper()
        tid = str(r.get("template-id") or info.get("name") or "?")
        matched = str(r.get("matched-at") or r.get("host") or "?")
        desc = str(info.get("name") or "")[:70]
        lines.append(f"| **{sev}** | `{tid}` | `{matched}` | {desc} |")
    return "\n".join(lines)


def parse_sarif_json(raw_text: str) -> str:
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return f"Erreur parsing SARIF : {exc}"

    findings: list[tuple[str, str, str, str]] = []
    for run in data.get("runs", []):
        for res in run.get("results", []):
            level = str(res.get("level", "warning")).upper()
            rule = str(res.get("ruleId", "?"))
            msg = str((res.get("message") or {}).get("text", ""))[:100].replace("\n", " ")
            loc_str = "?"
            locs = res.get("locations") or []
            if locs and isinstance(locs[0], dict):
                phys = locs[0].get("physicalLocation") or {}
                uri = (phys.get("artifactLocation") or {}).get("uri", "?")
                line = (phys.get("region") or {}).get("startLine")
                loc_str = f"{uri}:{line}" if line else str(uri)
            findings.append((level, rule, loc_str, msg))

    if not findings:
        return "Aucun constat dans ce rapport SARIF."
    lines = [
        f"### Résumé SARIF ({len(findings)} constat(s))",
        "| Niveau | Règle | Fichier & Ligne | Message |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for lvl, rule, loc, msg in findings[:60]:
        lines.append(f"| **{lvl}** | `{rule}` | `{loc}` | {msg} |")
    return "\n".join(lines)


def parse_ffuf_json(raw_text: str) -> str:
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return f"Erreur parsing ffuf JSON : {exc}"
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list) or not results:
        return "Aucun endpoint trouvé dans ce JSON ffuf."
    results.sort(key=lambda r: (int(r.get("status", 999)), -int(r.get("length", 0))))
    lines = [
        f"### Résumé ffuf ({len(results)} endpoint(s))",
        "| HTTP | Taille | Mots | URL |",
        "| :---: | :---: | :---: | :--- |",
    ]
    for r in results[:60]:
        lines.append(
            f"| `{r.get('status', '?')}` | {r.get('length', 0)} | {r.get('words', 0)} | `{r.get('url', '?')}` |"
        )
    return "\n".join(lines)


def _grade_security_headers(headers: httpx.Headers) -> tuple[str, list[str]]:
    present = 0
    lines: list[str] = []
    for h in _SEC_HEADERS:
        val = headers.get(h)
        if val:
            present += 1
            lines.append(f"- ✓ `{h}`: `{val[:120]}`")
        else:
            lines.append(f"- ✗ `{h}`: **(absent)**")
    grade_map = {6: "A+", 5: "A", 4: "B", 3: "C", 2: "D", 1: "E", 0: "F"}
    return grade_map.get(present, "F"), lines


def get_cyber_tool_specs(
    workspace_dir: Path,
    scope_manager: ScopeManager,
    findings_manager: FindingsManager,
) -> list[dict[str, Any]]:
    async def manage_scope(
        action: str = "status",
        target: str | None = None,
        allow: list[str] | None = None,
        exclude: list[str] | None = None,
        enforced: bool | None = None,
        engagement: str | None = None,
    ) -> str:
        act = action.strip().lower()
        if act == "status":
            return json.dumps(scope_manager.data, indent=2, ensure_ascii=False)
        if act == "set":
            data = scope_manager.configure(
                allow=allow, exclude=exclude, enforced=enforced, engagement=engagement
            )
            return "Périmètre (RoE) mis à jour :\n" + json.dumps(data, indent=2, ensure_ascii=False)
        if act == "add_allow":
            if not target:
                return "Erreur : `target` requis pour add_allow."
            data = scope_manager.add_allow(target)
            return f"Cible ajoutée à scope.allow : `{target}`\n" + json.dumps(data, indent=2, ensure_ascii=False)
        if act == "add_exclude":
            if not target:
                return "Erreur : `target` requis pour add_exclude."
            data = scope_manager.add_exclude(target)
            return f"Cible ajoutée à scope.exclude : `{target}`\n" + json.dumps(data, indent=2, ensure_ascii=False)
        if act == "check":
            if not target:
                return "Erreur : `target` requis pour check."
            ok, reason = scope_manager.check_target(target)
            return f"{'✓ AUTORISÉ' if ok else '✗ BLOQUÉ'} — {reason}"
        if act == "clear":
            scope_manager.clear()
            return "Périmètre (RoE) réinitialisé."
        return f"Erreur : action inconnue '{action}'. Utilise status, set, add_allow, add_exclude, check ou clear."

    async def http_inspect(
        url: str,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: str | None = None,
        follow_redirects: bool = False,
        timeout: int = 15,
    ) -> str:
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        ok, reason = scope_manager.check_target(url)
        if not ok:
            return f"Erreur : {reason}"

        meth = method.strip().upper()
        if meth not in {"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"}:
            return f"Erreur : méthode HTTP non supportée '{method}'."

        req_headers = {"User-Agent": "VexCore-Security-Inspector/1.0", **(headers or {})}
        try:
            async with httpx.AsyncClient(
                follow_redirects=bool(follow_redirects),
                timeout=max(3, min(int(timeout), 30)),
            ) as client:
                resp = await client.request(
                    meth,
                    url,
                    headers=req_headers,
                    content=body.encode("utf-8") if body is not None else None,
                )
        except Exception as exc:
            return f"Erreur HTTP ({meth} {url}) : {exc}"

        grade, sec_lines = _grade_security_headers(resp.headers)
        out = [
            f"### HTTP Inspect — `{meth} {resp.url}`",
            f"- **Statut :** `{resp.status_code}` | **Content-Type :** `{resp.headers.get('content-type', 'n/a')}` | **Taille :** `{len(resp.content)} octets`",
            f"- **Note En-têtes Sécurité :** **{grade}**",
        ]
        if resp.headers.get("server") or resp.headers.get("x-powered-by"):
            out.append(
                f"- **Empreinte serveur :** `Server={resp.headers.get('server', '-')}`, `X-Powered-By={resp.headers.get('x-powered-by', '-')}`"
            )
        acao = resp.headers.get("access-control-allow-origin")
        acac = resp.headers.get("access-control-allow-credentials")
        if acao:
            warn = " ⚠️ (wildcard + credentials !)" if acao == "*" and str(acac).lower() == "true" else ""
            out.append(f"- **CORS :** `ACAO={acao}`, `ACAC={acac or '-'}`{warn}")

        set_cookies = resp.headers.get_list("set-cookie")
        if set_cookies:
            c_lines = []
            for ck in set_cookies[:8]:
                low = ck.lower()
                cname = ck.split("=", 1)[0].strip()
                flags = []
                if "httponly" not in low:
                    flags.append("manque HttpOnly")
                if "secure" not in low:
                    flags.append("manque Secure")
                if "samesite" not in low:
                    flags.append("manque SameSite")
                c_lines.append(f"  - `{cname}` : " + (", ".join(flags) if flags else "✓ flags sécurisés"))
            out.append("- **Cookies :**\n" + "\n".join(c_lines))

        out.append("\n**En-têtes de sécurité :**\n" + "\n".join(sec_lines))
        preview = resp.text[:2500]
        if preview.strip():
            out.append(f"\n**Extrait corps ({min(len(resp.text), 2500)}/{len(resp.text)} chars) :**\n```\n{preview}\n```")
        return "\n".join(out)

    async def parse_security_output(
        format_type: str,
        file_path: str | None = None,
        raw_content: str | None = None,
    ) -> str:
        text = raw_content or ""
        if file_path:
            p = Path(file_path)
            if not p.is_absolute():
                p = (workspace_dir / p).resolve()
            if not p.exists() or not p.is_file():
                return f"Erreur : fichier introuvable '{p}'."
            text = p.read_text(encoding="utf-8", errors="replace")
        if not text.strip():
            return "Erreur : fournis `file_path` ou `raw_content`."

        fmt = format_type.strip().lower()
        if fmt == "nmap_xml":
            return parse_nmap_xml(text)
        if fmt == "nuclei_jsonl":
            return parse_nuclei_jsonl(text)
        if fmt == "sarif":
            return parse_sarif_json(text)
        if fmt == "ffuf_json":
            return parse_ffuf_json(text)
        return f"Erreur : format non supporté '{format_type}'. Utilise nmap_xml, nuclei_jsonl, sarif ou ffuf_json."

    async def scan_secrets(path: str = ".") -> str:
        root = Path(path)
        if not root.is_absolute():
            root = (workspace_dir / root).resolve()
        if not root.exists():
            return f"Erreur : chemin introuvable '{root}'."

        hits: list[str] = []
        files = [root] if root.is_file() else root.rglob("*")
        for f in files:
            if not f.is_file():
                continue
            if any(part in _IGNORED_SCAN_DIRS for part in f.parts):
                continue
            try:
                if f.stat().st_size > 1_000_000:
                    continue
                content = f.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            rel = str(f.relative_to(root)) if f != root else f.name
            for lineno, line in enumerate(content.splitlines(), 1):
                matched_line = False
                for label, rx in _SECRET_PATTERNS:
                    m = rx.search(line)
                    if m:
                        hits.append(f"| **{label}** | `{rel}:{lineno}` | `{_mask_secret(m.group(0))}` |")
                        matched_line = True
                        break
                if not matched_line:
                    am = _ASSIGN_SECRET_RE.search(line)
                    if am:
                        val = am.group(2)
                        if _shannon_entropy(val) >= 3.6 and "example" not in val.lower() and "votre" not in val.lower():
                            hits.append(
                                f"| **High-Entropy `{am.group(1)}`** | `{rel}:{lineno}` | `{_mask_secret(val)}` |"
                            )
                if len(hits) >= 60:
                    break
            if len(hits) >= 60:
                break

        if not hits:
            return f"✓ Aucun secret codé en dur détecté dans `{root}`."
        header = [
            f"### Secrets potentiels détectés ({len(hits)}) dans `{root}`",
            "| Type | Fichier & Ligne | Valeur masquée |",
            "| :--- | :--- | :--- |",
        ]
        return "\n".join(header + hits)

    async def manage_findings(
        action: str = "list",
        engagement: str | None = None,
        finding_id: str | None = None,
        title: str | None = None,
        severity: str = "medium",
        asset: str = "",
        description: str = "",
        evidence: str = "",
        remediation: str = "",
        cvss_score: float | None = None,
        cwe: str = "",
        owasp: str = "",
        status: str = "open",
        export_format: str = "markdown",
    ) -> str:
        eng = engagement or scope_manager.data.get("engagement", "default")
        act = action.strip().lower()
        if act == "list":
            items = findings_manager.list_findings(eng)
            if not items:
                return f"Aucun constat enregistré pour l'engagement '{eng}'."
            lines = [
                f"### Constats de sécurité — `{eng}` ({len(items)})",
                "| ID | Sévérité | Titre | Actif | Statut |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
            for it in items:
                lines.append(
                    f"| `{it['id']}` | **{it['severity']}** | {it['title']} | `{it['asset']}` | `{it['status']}` |"
                )
            return "\n".join(lines)
        if act == "add":
            if not title or not asset or not description:
                return "Erreur : `title`, `asset` et `description` sont requis pour ajouter un constat."
            entry = findings_manager.add_finding(
                title=title,
                severity=severity,
                asset=asset,
                description=description,
                evidence=evidence,
                remediation=remediation,
                cvss_score=cvss_score,
                cwe=cwe,
                owasp=owasp,
                engagement=eng,
            )
            return f"✓ Constat enregistré : `{entry['id']}` ([{entry['severity']}] {entry['title']})"
        if act == "update_status":
            if not finding_id:
                return "Erreur : `finding_id` requis."
            upd = findings_manager.update_status(finding_id, status, engagement=eng)
            return f"✓ Statut mis à jour : `{finding_id}` -> `{upd['status']}`" if upd else f"Erreur : constat '{finding_id}' introuvable."
        if act == "delete":
            if not finding_id:
                return "Erreur : `finding_id` requis."
            ok = findings_manager.delete_finding(finding_id, engagement=eng)
            return f"✓ Constat supprimé : `{finding_id}`" if ok else f"Erreur : constat '{finding_id}' introuvable."
        if act == "export_report":
            out_path = findings_manager.export_report(engagement=eng, fmt=export_format, title=title)
            return f"✓ Rapport généré ({export_format}) : `{out_path}`"
        return f"Erreur : action inconnue '{action}'. Utilise list, add, update_status, delete ou export_report."

    return [
        {
            "name": "manage_scope",
            "description": (
                "Gère le périmètre autorisé (Rules of Engagement / Scope) pour un audit de sécurité : "
                "définit les domaines/IPs/CIDRs autorisés et exclus, et vérifie techniquement qu'une cible est dans le périmètre."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["status", "set", "add_allow", "add_exclude", "check", "clear"]},
                    "target": {"type": "string", "description": "Domaine, URL, IP ou CIDR (pour add_allow, add_exclude, check)."},
                    "allow": {"type": "array", "items": {"type": "string"}, "description": "Liste des cibles autorisées (pour set)."},
                    "exclude": {"type": "array", "items": {"type": "string"}, "description": "Liste des cibles exclues (pour set)."},
                    "enforced": {"type": "boolean", "description": "Activer le blocage strict hors périmètre (pour set)."},
                    "engagement": {"type": "string", "description": "Nom de la mission / engagement."},
                },
                "required": ["action"],
            },
            "handler": manage_scope,
            "risk_fn": lambda args: "low" if str(args.get("action", "status")).lower() in {"status", "check"} else "medium",
        },
        {
            "name": "http_inspect",
            "description": (
                "Inspecteur HTTP de sécurité respectant le Scope (RoE) : envoie une requête HTTP personnalisée "
                "(méthode, headers, body), note les en-têtes de sécurité (A+ à F), audite CORS et les flags Cookies."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL complète de la cible autorisée."},
                    "method": {"type": "string", "enum": ["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"]},
                    "headers": {"type": "object", "description": "En-têtes HTTP personnalisés optionnels."},
                    "body": {"type": "string", "description": "Corps de requête optionnel (JSON ou texte)."},
                    "follow_redirects": {"type": "boolean", "description": "Suivre les redirections (false par défaut)."},
                    "timeout": {"type": "integer", "description": "Délai max en secondes (défaut: 15)."},
                },
                "required": ["url"],
            },
            "handler": http_inspect,
            "risk_fn": lambda args: "low" if str(args.get("method", "GET")).upper() in {"GET", "HEAD", "OPTIONS"} else "medium",
        },
        {
            "name": "parse_security_output",
            "description": (
                "Parse proprement la sortie brute d'outils de sécurité (nmap_xml, nuclei_jsonl, sarif, ffuf_json) "
                "depuis un fichier ou du texte brut en tableau structuré compact."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "format_type": {"type": "string", "enum": ["nmap_xml", "nuclei_jsonl", "sarif", "ffuf_json"]},
                    "file_path": {"type": "string", "description": "Chemin du fichier de sortie à parser."},
                    "raw_content": {"type": "string", "description": "Contenu brut alternatif si non enregistré dans un fichier."},
                },
                "required": ["format_type"],
            },
            "handler": parse_security_output,
            "risk": "low",
        },
        {
            "name": "scan_secrets",
            "description": (
                "Scanne localement un fichier ou dossier du codebase pour détecter les secrets codés en dur "
                "(clés AWS/GitHub/OpenAI/Groq/Stripe/JWT/clés privées + variables haute entropie) en masquant les valeurs."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Fichier ou dossier à scanner ('.' par défaut)."},
                },
            },
            "handler": scan_secrets,
            "risk": "low",
        },
        {
            "name": "manage_findings",
            "description": (
                "Enregistre et gère les vulnérabilités d'un audit (CVSS, CWE, OWASP, preuve, remédiation) "
                "et exporte un rapport professionnel Markdown, HTML ou SARIF 2.1.0 dans .vexcore/artifacts/."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "add", "update_status", "delete", "export_report"]},
                    "engagement": {"type": "string", "description": "Nom de l'engagement (défaut: engagement actif du scope)."},
                    "finding_id": {"type": "string", "description": "ID du constat (pour update_status/delete)."},
                    "title": {"type": "string", "description": "Titre du constat ou titre du rapport."},
                    "severity": {"type": "string", "enum": ["critical", "high", "medium", "low", "info"]},
                    "asset": {"type": "string", "description": "URL, fichier ou composant concerné."},
                    "description": {"type": "string", "description": "Description technique précise de la faille."},
                    "evidence": {"type": "string", "description": "Preuve reproductible (extrait HTTP, ligne de code)."},
                    "remediation": {"type": "string", "description": "Correction recommandée."},
                    "cvss_score": {"type": "number", "description": "Score CVSS optionnel (0.0 à 10.0)."},
                    "cwe": {"type": "string", "description": "Identifiant CWE (ex: CWE-89)."},
                    "owasp": {"type": "string", "description": "Catégorie OWASP (ex: A01:2021)."},
                    "status": {"type": "string", "enum": ["open", "confirmed", "fixed", "false_positive"]},
                    "export_format": {"type": "string", "enum": ["markdown", "html", "sarif"]},
                },
                "required": ["action"],
            },
            "handler": manage_findings,
            "risk_fn": lambda args: "low" if str(args.get("action", "list")).lower() == "list" else "medium",
        },
        {
            "name": "scan_dependencies",
            "description": (
                "Analyse les manifestes de dépendances (requirements.txt, package.json, go.mod, composer.json, Cargo.toml) "
                "et interroge l'API gratuite OSV.dev (zéro clé requise) pour lister les CVE connues."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Dossier ou fichier manifeste à auditer ('.' par défaut)."},
                },
            },
            "handler": _make_scan_dependencies(workspace_dir),
            "risk": "low",
        },
    ]


def extract_dependencies_from_path(root: Path) -> list[dict[str, str]]:
    """Extracts (name, version, ecosystem, source) tuples from common dependency manifests."""
    deps: list[dict[str, str]] = []
    files = [root] if root.is_file() else [
        f for f in root.rglob("*")
        if f.is_file()
        and not any(part in _IGNORED_SCAN_DIRS for part in f.parts)
        and f.name in {"requirements.txt", "package.json", "go.mod", "composer.json", "Cargo.toml"}
    ]

    for f in files[:25]:
        rel = str(f.relative_to(root)) if f != root else f.name
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue

        if f.name == "requirements.txt":
            for ln in text.splitlines():
                ln = ln.split("#", 1)[0].strip()
                if not ln or ln.startswith(("-", "http://", "https://")):
                    continue
                m = re.match(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?\s*(?:==|>=|~=)\s*([A-Za-z0-9._-]+)", ln)
                if m:
                    deps.append({"name": m.group(1), "version": m.group(2), "ecosystem": "PyPI", "source": rel})
        elif f.name == "package.json":
            try:
                data = json.loads(text)
                for sec in ("dependencies", "devDependencies"):
                    for pkg, ver in (data.get(sec) or {}).items():
                        clean_v = re.sub(r"^[\^~>=<\s]+", "", str(ver)).split()[0]
                        if re.match(r"^\d+\.\d+", clean_v):
                            deps.append({"name": str(pkg), "version": clean_v, "ecosystem": "npm", "source": rel})
            except Exception:
                pass
        elif f.name == "go.mod":
            for m in re.finditer(r"^\s*([a-zA-Z0-9._/-]+)\s+v([0-9]+\.[0-9]+\.[0-9]+[^\s]*)", text, re.MULTILINE):
                deps.append({"name": m.group(1), "version": m.group(2), "ecosystem": "Go", "source": rel})
        elif f.name == "composer.json":
            try:
                data = json.loads(text)
                for pkg, ver in (data.get("require") or {}).items():
                    if "/" not in str(pkg):
                        continue
                    clean_v = re.sub(r"^[\^~>=<\sv]+", "", str(ver)).split()[0]
                    if re.match(r"^\d+\.\d+", clean_v):
                        deps.append({"name": str(pkg), "version": clean_v, "ecosystem": "Packagist", "source": rel})
            except Exception:
                pass
        elif f.name == "Cargo.toml":
            for m in re.finditer(r'^([A-Za-z0-9_-]+)\s*=\s*"[\^~>=<\s]*([0-9]+\.[0-9]+[^"]*)"', text, re.MULTILINE):
                deps.append({"name": m.group(1), "version": m.group(2), "ecosystem": "crates.io", "source": rel})

    # Deduplicate
    seen: set[tuple[str, str, str]] = set()
    unique: list[dict[str, str]] = []
    for d in deps:
        key = (d["ecosystem"], d["name"].lower(), d["version"])
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique[:120]


def _make_scan_dependencies(workspace_dir: Path):
    async def scan_dependencies(path: str = ".") -> str:
        root = Path(path)
        if not root.is_absolute():
            root = (workspace_dir / root).resolve()
        if not root.exists():
            return f"Erreur : chemin introuvable '{root}'."

        deps = extract_dependencies_from_path(root)
        if not deps:
            return f"Aucune dépendance versionnée trouvée (requirements.txt, package.json, go.mod, composer.json, Cargo.toml) dans `{root}`."

        queries = [
            {"package": {"name": d["name"], "ecosystem": d["ecosystem"]}, "version": d["version"]}
            for d in deps
        ]
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                r = await client.post("https://api.osv.dev/v1/querybatch", json={"queries": queries})
                r.raise_for_status()
                results = r.json().get("results", [])
        except Exception as exc:
            return f"Erreur lors de l'interrogation OSV.dev ({len(deps)} dépendances extraites) : {exc}"

        vuln_rows: list[str] = []
        for dep, res in zip(deps, results):
            vulns = res.get("vulns") or []
            if not vulns:
                continue
            ids = ", ".join(str(v.get("id", "?")) for v in vulns[:5])
            if len(vulns) > 5:
                ids += f" (+{len(vulns) - 5})"
            vuln_rows.append(
                f"| `{dep['name']}` | `{dep['version']}` | `{dep['ecosystem']}` | `{dep['source']}` | **{len(vulns)}** (`{ids}`) |"
            )

        if not vuln_rows:
            return f"✓ Aucune vulnérabilité connue (OSV.dev) détectée sur {len(deps)} dépendance(s) analysée(s)."

        header = [
            f"### Vulnérabilités de dépendances OSV.dev ({len(vuln_rows)} paquet(s) affecté(s) sur {len(deps)} analysés)",
            "| Paquet | Version | Écosystème | Source | CVE / OSV IDs |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        return "\n".join(header + vuln_rows)

    return scan_dependencies
