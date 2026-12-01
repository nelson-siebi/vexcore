"""Native Web Search (DuckDuckGo HTML, no API key) and clean URL reader tools."""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


def _strip_html(raw_html: str) -> str:
    text = re.sub(r"(?is)<(script|style|noscript|svg).*?>.*?</\1>", " ", raw_html)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>|</h[1-6]>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _clean_ddg_href(href: str) -> str:
    if "uddg=" in href:
        qs = parse_qs(urlparse(href).query)
        if "uddg" in qs:
            return unquote(qs["uddg"][0])
    return href


def get_web_tool_specs() -> list[dict[str, Any]]:
    async def search_web(query: str, max_results: int = 6) -> str:
        limit = max(1, min(int(max_results), 10))
        try:
            async with httpx.AsyncClient(
                headers={"User-Agent": _UA}, follow_redirects=True, timeout=20.0
            ) as client:
                resp = await client.post(
                    "https://html.duckduckgo.com/html/",
                    data={"q": query},
                )
                resp.raise_for_status()
                body = resp.text
        except Exception as exc:
            return f"Erreur de recherche web : {exc}"

        links = re.findall(
            r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
            body,
            re.IGNORECASE | re.DOTALL,
        )
        snippets = re.findall(
            r'<a[^>]+class="result__snippet"[^>]*>(.*?)</a>|<div[^>]+class="result__snippet"[^>]*>(.*?)</div>',
            body,
            re.IGNORECASE | re.DOTALL,
        )

        if not links:
            return f"Aucun résultat web trouvé pour : {query}"

        out: list[str] = [f"Résultats web pour « {query} » :"]
        for i, (href, raw_title) in enumerate(links[:limit]):
            title = _strip_html(raw_title).replace("\n", " ").strip()
            url = _clean_ddg_href(html.unescape(href))
            snip = ""
            if i < len(snippets):
                raw_snip = snippets[i][0] or snippets[i][1]
                snip = _strip_html(raw_snip).replace("\n", " ").strip()
            out.append(f"{i + 1}. **{title}**\n   URL: {url}\n   {snip}")
        return "\n".join(out)

    async def fetch_url(url: str, max_chars: int = 8000) -> str:
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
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

        cleaned = _strip_html(raw) if "html" in ctype.lower() else raw
        if len(cleaned) > cap:
            cleaned = cleaned[:cap] + "\n...[contenu tronqué]"
        return f"HTTP {resp.status_code} ({ctype}) — {resp.url}\n---\n{cleaned}"

    return [
        {
            "name": "search_web",
            "description": (
                "Effectue une recherche sur le web (documentation, CVE, erreurs techniques, infos à jour) "
                "et retourne les titres, URLs et résumés."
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
                "Télécharge et lit le contenu texte/JSON d'une URL (documentation, API, ou serveur local http://127.0.0.1:...)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "URL complète à lire."},
                    "max_chars": {"type": "integer", "description": "Limite de caractères (défaut: 8000)."},
                },
                "required": ["url"],
            },
            "handler": fetch_url,
            "risk": "low",
        },
    ]
