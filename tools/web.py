"""Multi-engine Web Search (Yahoo, Brave, Startpage, DuckDuckGo, Wikipedia via ddgs + domain probe) and URL reader/auditor."""

from __future__ import annotations

import asyncio
import html
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx

try:
    from ddgs import DDGS
except ImportError:  # pragma: no cover
    DDGS = None  # type: ignore[assignment]

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_SECURITY_HEADERS = (
    "server",
    "x-powered-by",
    "strict-transport-security",
    "content-security-policy",
    "x-frame-options",
    "x-content-type-options",
    "referrer-policy",
    "permissions-policy",
    "access-control-allow-origin",
)

_SKIP_ASSET_EXTS = (
    ".css", ".js", ".ico", ".png", ".jpg", ".jpeg", ".gif", ".svg",
    ".webp", ".woff", ".woff2", ".ttf", ".eot", ".map", ".xml",
)


def _strip_html(raw_html: str) -> str:
    text = re.sub(r"(?is)<(script|style|noscript|svg).*?>.*?</\1>", " ", raw_html)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>|</h[1-6]>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _extract_title_and_desc(raw_html: str) -> tuple[str, str]:
    title_m = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw_html)
    title = _strip_html(title_m.group(1)).replace("\n", " ").strip() if title_m else ""
    desc_m = re.search(
        r'(?is)<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']',
        raw_html,
    )
    if not desc_m:
        desc_m = re.search(
            r'(?is)<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']description["\']',
            raw_html,
        )
    desc = html.unescape(desc_m.group(1)).strip() if desc_m else ""
    return title, desc


def _extract_links(raw_html: str, base_url: str, limit: int = 20) -> list[str]:
    seen: set[str] = set()
    links: list[str] = []
    for href in re.findall(r'<a[^>]+href=["\']([^"\'#]+)["\']', raw_html, re.IGNORECASE):
        href = html.unescape(href).strip()
        if not href or href.startswith(("javascript:", "mailto:", "tel:", "data:")):
            continue
        full = urljoin(base_url, href)
        path_lower = urlparse(full).path.lower()
        if any(path_lower.endswith(ext) for ext in _SKIP_ASSET_EXTS):
            continue
        if full not in seen and full.startswith(("http://", "https://")):
            seen.add(full)
            links.append(full)
            if len(links) >= limit:
                break
    return links


def _clean_ddg_href(href: str) -> str:
    if "uddg=" in href:
        qs = parse_qs(urlparse(href).query)
        if "uddg" in qs:
            return unquote(qs["uddg"][0])
    return href


def _ddgs_backend_sync(query: str, backend: str, limit: int, timeout: int = 10) -> list[dict[str, str]]:
    if DDGS is None:
        return []
    try:
        rows = DDGS(timeout=timeout).text(query, max_results=limit, backend=backend)
        return [
            {
                "title": str(r.get("title") or "").strip(),
                "url": str(r.get("href") or r.get("url") or "").strip(),
                "snippet": str(r.get("body") or r.get("snippet") or "").strip(),
                "engine": backend,
            }
            for r in (rows or [])
            if r.get("href") or r.get("url")
        ]
    except Exception:
        return []


async def _probe_direct_domains(query: str) -> list[dict[str, str]]:
    """If the query looks like a brand/product/domain name, probe likely official domains directly."""
    cleaned = query.strip().lower()
    if len(cleaned) > 40 or not re.fullmatch(r"[a-z0-9 .-]+", cleaned):
        return []
    tokens = [t for t in re.split(r"[\s-]+", cleaned) if t]
    if not (1 <= len(tokens) <= 2):
        return []

    candidates: list[str] = []
    if "." in cleaned and " " not in cleaned:
        candidates.append(f"https://{cleaned}")
    else:
        slug = "".join(tokens)
        candidates = [f"https://{slug}.com", f"https://{slug}.io", f"https://{slug}.fr", f"https://{slug}.org"]

    async def _check(url: str) -> dict[str, str] | None:
        try:
            async with httpx.AsyncClient(
                headers={"User-Agent": _UA}, follow_redirects=True, timeout=5.0
            ) as client:
                resp = await client.get(url)
                if resp.status_code < 400 and "html" in resp.headers.get("content-type", "").lower():
                    title, desc = _extract_title_and_desc(resp.text)
                    snippet = desc or _strip_html(resp.text)[:240].replace("\n", " ")
                    return {
                        "title": title or str(resp.url),
                        "url": str(resp.url),
                        "snippet": snippet,
                        "engine": "direct-site",
                    }
        except Exception:
            return None
        return None

    hits = await asyncio.gather(*[_check(u) for u in candidates])
    return [h for h in hits if h is not None]


def _merge_results(batches: list[list[dict[str, str]]], limit: int) -> list[dict[str, str]]:
    seen: set[str] = set()
    merged: list[dict[str, str]] = []
    for batch in batches:
        for item in batch:
            url = item.get("url", "").strip()
            if not url:
                continue
            key = url.rstrip("/").lower()
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)
            if len(merged) >= limit:
                return merged
    return merged


def _extract_design_summary(raw_html: str, base_url: str) -> str:
    title, desc = _extract_title_and_desc(raw_html)
    stylesheets = [
        urljoin(base_url, html.unescape(u))
        for u in re.findall(
            r'<link[^>]+rel=["\']stylesheet["\'][^>]+href=["\']([^"\']+)["\']|'
            r'<link[^>]+href=["\']([^"\']+)["\'][^>]+rel=["\']stylesheet["\']',
            raw_html,
            re.IGNORECASE,
        )
        for u in u if u
    ]
    fonts = sorted(
        set(
            re.findall(r"fonts\.googleapis\.com/css2?\?[^\"'\s)>]+", raw_html, re.IGNORECASE)
            + re.findall(r"font-family\s*:\s*([^;\"'}{]+)", raw_html, re.IGNORECASE)
        )
    )[:15]
    colors = sorted(
        set(re.findall(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]+\)|hsl\([^)]+\)", raw_html))
    )[:25]
    css_vars = sorted(set(re.findall(r"--[a-zA-Z0-9_-]+\s*:\s*[^;\"'}{]+", raw_html)))[:25]
    headings = [
        _strip_html(h).replace("\n", " ").strip()
        for h in re.findall(r"(?is)<h[1-3][^>]*>(.*?)</h[1-3]>", raw_html)
    ][:20]

    lines = [
        f"### Analyse Design — {title or base_url}",
        f"- **Description :** {desc or '(aucune)'}",
        f"- **Feuilles de style ({len(stylesheets)}) :** " + (", ".join(stylesheets[:8]) if stylesheets else "(CSS inline / bundlé)"),
        f"- **Polices détectées :** " + (", ".join(fonts[:10]) if fonts else "(dans les feuilles CSS externes — utilise fetch_url en mode='raw' sur le CSS)"),
        f"- **Palette / couleurs inline :** " + (", ".join(colors[:15]) if colors else "(dans le CSS externe)"),
    ]
    if css_vars:
        lines.append("- **Variables CSS :** " + "; ".join(css_vars[:12]))
    if headings:
        lines.append("- **Structure / Titres (H1–H3) :**\n  " + "\n  ".join(f"- {h}" for h in headings if h))
    return "\n".join(lines)


def get_web_tool_specs(scope_manager: Any | None = None) -> list[dict[str, Any]]:
    async def search_web(query: str, max_results: int = 6) -> str:
        limit = max(1, min(int(max_results), 10))
        merged: list[dict[str, str]] = []

        if DDGS is not None:
            # Query multiple real ddgs backends in parallel (Yahoo, Brave, DuckDuckGo, Startpage)
            wave1 = await asyncio.gather(
                asyncio.to_thread(_ddgs_backend_sync, query, "yahoo", limit, 10),
                asyncio.to_thread(_ddgs_backend_sync, query, "brave", limit, 8),
                asyncio.to_thread(_ddgs_backend_sync, query, "duckduckgo", limit, 8),
                asyncio.to_thread(_ddgs_backend_sync, query, "startpage", limit, 8),
            )
            merged = _merge_results(list(wave1), limit)

            if not merged:
                wave2 = await asyncio.gather(
                    asyncio.to_thread(_ddgs_backend_sync, query, "mojeek", limit, 8),
                    asyncio.to_thread(_ddgs_backend_sync, query, "wikipedia", limit, 8),
                )
                merged = _merge_results(list(wave2), limit)

        # Smart fallback: if query looks like a brand/domain name and engines returned nothing, probe directly
        if not merged:
            merged = await _probe_direct_domains(query)

        if not merged:
            return (
                f"Aucun résultat web trouvé pour : « {query} ». "
                "Astuce : si tu cherches un site précis, essaie fetch_url('https://...') "
                "ou reformule la requête avec des mots-clés plus larges."
            )

        engines = sorted({r["engine"] for r in merged if r.get("engine")})
        out: list[str] = [f"Résultats web pour « {query} » (sources: {', '.join(engines)}) :"]
        for i, item in enumerate(merged[:limit], 1):
            out.append(
                f"{i}. **{item['title'] or item['url']}**\n"
                f"   URL: {item['url']}\n"
                f"   {item['snippet']}"
            )
        return "\n".join(out)

    async def fetch_url(
        url: str,
        max_chars: int = 8000,
        include_links: bool = False,
        inspect_headers: bool = False,
        mode: str = "text",
    ) -> str:
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        if scope_manager is not None:
            ok, reason = scope_manager.check_target(url)
            if not ok:
                return f"Erreur : {reason}"
        cap = max(500, min(int(max_chars), 20000))
        try:
            async with httpx.AsyncClient(
                headers={"User-Agent": _UA}, follow_redirects=True, timeout=20.0
            ) as client:
                resp = await client.get(url)
                ctype = resp.headers.get("content-type", "")
                raw = resp.text
        except Exception as exc:
            return f"Erreur lors de la lecture de '{url}' : {exc}"

        parts: list[str] = [f"HTTP {resp.status_code} ({ctype}) — {resp.url}"]

        if inspect_headers:
            hdr_lines = ["\n### En-têtes HTTP & Sécurité"]
            for h in _SECURITY_HEADERS:
                val = resp.headers.get(h)
                hdr_lines.append(f"- `{h}`: {val if val is not None else '(absent)'}")
            parts.append("\n".join(hdr_lines))

        mode_l = (mode or "text").strip().lower()
        if mode_l == "design" and "html" in ctype.lower():
            parts.append("\n" + _extract_design_summary(raw, str(resp.url)))
        elif mode_l == "raw":
            body = raw[:cap] + ("\n...[contenu tronqué]" if len(raw) > cap else "")
            parts.append("---\n" + body)
        else:
            cleaned = _strip_html(raw) if "html" in ctype.lower() else raw
            if len(cleaned) > cap:
                cleaned = cleaned[:cap] + "\n...[contenu tronqué]"
            parts.append("---\n" + cleaned)

        if include_links and "html" in ctype.lower():
            links = _extract_links(raw, str(resp.url), limit=20)
            if links:
                parts.append("\n### Liens détectés\n" + "\n".join(f"- {lnk}" for lnk in links))

        return "\n".join(parts)

    return [
        {
            "name": "search_web",
            "description": (
                "Effectue une recherche multi-moteurs sur le web (Yahoo, Brave, DuckDuckGo, Startpage, Wikipedia + sonde de domaine) "
                "pour trouver des sites, entreprises, documentations, CVE ou informations à jour."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Requête de recherche."},
                    "max_results": {"type": "integer", "description": "Nombre de résultats (défaut: 6)."},
                },
                "required": ["query"],
            },
            "handler": search_web,
            "risk": "low",
        },
        {
            "name": "fetch_url",
            "description": (
                "Télécharge et analyse une URL (site web, doc API, JSON, CSS, serveur local). "
                "mode='text' (texte propre), mode='design' (couleurs, polices, feuilles CSS, structure H1-H3), "
                "mode='raw' (code source HTML/CSS/JSON brut). Optionnel : include_links=true, inspect_headers=true."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL complète à lire."},
                    "max_chars": {"type": "integer", "description": "Limite de caractères (défaut: 8000)."},
                    "include_links": {"type": "boolean", "description": "Inclure les liens de navigation trouvés sur la page (défaut: false)."},
                    "inspect_headers": {"type": "boolean", "description": "Afficher les en-têtes HTTP de sécurité (défaut: false)."},
                    "mode": {
                        "type": "string",
                        "enum": ["text", "design", "raw"],
                        "description": "Mode d'extraction : 'text' (défaut), 'design' (audit UI/CSS/polices/couleurs), ou 'raw' (source HTML/CSS brut).",
                    },
                },
                "required": ["url"],
            },
            "handler": fetch_url,
            "risk": "low",
        },
    ]
