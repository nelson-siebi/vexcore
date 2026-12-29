"""FastAPI + WebSocket backend for VexCore Web UI."""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import mimetypes
import os
import platform
import re
import secrets
import socket
import string
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, File, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel

from core.config import ConfigManager, MCP_CONFIG_PATH, ROOT_DIR, resolve_profile_dict
from core.engine import AgentEngine
from core.prompts import discover_skills
from core.sessions import SessionManager
from core.versioning import VersionManager

STATIC_HTML = Path(__file__).resolve().parent / "index.html"
LOGO_PATH = Path(__file__).resolve().parent / "assets" / "vexcore-logo.jpg"

_SENSITIVE_FILENAMES = {
    "config.json",
    "mcp_servers.json",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "authorized_keys",
    "shadow",
    "passwd",
}
_SENSITIVE_DIR_PARTS = {".ssh", ".gnupg", ".aws", ".kube"}
_SENSITIVE_EXTENSIONS = {".pem", ".key", ".p12", ".pfx", ".jks"}
_BLOCKED_SSRF_HOSTS = {
    "metadata.google.internal",
    "metadata.goog",
    "metadata",
    "169.254.169.254",
    "0.0.0.0",
}


def _is_sensitive_path(path: Path) -> bool:
    name_low = path.name.lower()
    if name_low in _SENSITIVE_FILENAMES or name_low == ".env" or name_low.startswith(".env."):
        return True
    if path.suffix.lower() in _SENSITIVE_EXTENSIONS:
        return True
    if any(part.lower() in _SENSITIVE_DIR_PARTS for part in path.parts):
        return True
    return False


def _validate_model_fetch_url(base_url: str) -> str | None:
    """Validates an LLM provider base URL against SSRF (blocks metadata/link-local/non-HTTP)."""
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return "URL invalide : seuls les schémas http:// et https:// avec un hôte valide sont autorisés."
    host = parsed.hostname.strip().lower()
    if host in _BLOCKED_SSRF_HOSTS or host.endswith(".internal"):
        return f"Hôte bloqué par la protection SSRF : {host}"
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            return f"Adresse IP bloquée par la protection SSRF : {host}"
    except ValueError:
        # Hostname: resolve best-effort to block DNS pointing to link-local/metadata IPs
        try:
            infos = socket.getaddrinfo(host, None)
            for info in infos:
                addr = info[4][0]
                ip = ipaddress.ip_address(addr)
                if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
                    return f"Résolution DNS bloquée par la protection SSRF ({host} -> {addr})."
        except Exception:
            pass
    return None


def _is_allowed_ws_origin(ws: WebSocket) -> bool:
    origin = ws.headers.get("origin")
    if not origin:
        return True
    # Option explicite pour une prévisualisation privée derrière le proxy Colab.
    # Une seule origine exacte, sans wildcard ; le jeton WebSocket reste obligatoire.
    extra_origin = os.environ.get("VEXCORE_WEB_ALLOWED_ORIGIN", "").strip().rstrip("/")
    if extra_origin and origin.rstrip("/") == extra_origin:
        return True
    parsed_origin = urlparse(origin)
    origin_host = (parsed_origin.hostname or "").lower()
    req_host = (ws.headers.get("host") or "").split(":")[0].lower()
    allowed = {"localhost", "127.0.0.1", "::1"}
    if req_host:
        allowed.add(req_host)
    return origin_host in allowed


class ProfileUpdateRequest(BaseModel):
    name: str
    label: str | None = None
    base_url: str
    api_key: str = ""
    model: str
    temperature: float = 0.2
    supports_vision: bool = False
    fallback_tool_parsing: bool = True
    activate: bool = True


class SettingsUpdateRequest(BaseModel):
    active_profile: str | None = None
    approval_mode: str | None = None
    workspace_dir: str | None = None


def create_app(config: ConfigManager, auth_token: str | None = None) -> FastAPI:
    app = FastAPI(title="VexCore Web UI")
    token = auth_token or os.environ.get("VEXCORE_WEB_TOKEN") or secrets.token_urlsafe(32)
    app.state.auth_token = token
    health_cache: dict[str, Any] = {"ts": 0.0, "data": None}

    @app.middleware("http")
    async def security_middleware(request: Request, call_next: Any) -> Any:
        if request.url.path.startswith("/api/"):
            supplied = request.headers.get("x-vexcore-token") or request.query_params.get("token") or ""
            if not supplied or not secrets.compare_digest(supplied, token):
                return JSONResponse(
                    {"error": "Accès non autorisé : jeton de session VexCore manquant ou invalide."},
                    status_code=401,
                )
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        html_text = STATIC_HTML.read_text(encoding="utf-8").replace("__VEXCORE_TOKEN__", token)
        return HTMLResponse(content=html_text, headers={"Cache-Control": "no-store"})

    @app.get("/assets/vexcore-logo.jpg")
    async def get_logo() -> FileResponse:
        return FileResponse(LOGO_PATH, media_type="image/jpeg")

    @app.get("/api/config")
    async def get_config() -> JSONResponse:
        return JSONResponse(config.public_summary())

    @app.post("/api/settings")
    async def update_settings(req: SettingsUpdateRequest) -> JSONResponse:
        if req.active_profile:
            config.set_active_profile(req.active_profile)
        if req.approval_mode:
            config.approval_mode = req.approval_mode
        if req.workspace_dir is not None:
            try:
                config.set_workspace_dir(req.workspace_dir)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(config.public_summary())

    @app.post("/api/profiles")
    async def upsert_profile(req: ProfileUpdateRequest) -> JSONResponse:
        existing = config.data.get("profiles", {}).get(req.name, {})
        resolved_key = req.api_key.strip() or str(existing.get("api_key", "")).strip() or "none"
        config.upsert_profile(
            req.name,
            {
                "label": req.label or req.name,
                "base_url": req.base_url,
                "api_key": resolved_key,
                "model": req.model,
                "temperature": req.temperature,
                "supports_vision": req.supports_vision,
                "fallback_tool_parsing": req.fallback_tool_parsing,
            },
        )
        if req.activate:
            config.set_active_profile(req.name)
        health_cache["ts"] = 0.0
        health_cache["data"] = None
        return JSONResponse(config.public_summary())

    @app.get("/api/mcp")
    async def get_mcp() -> JSONResponse:
        if MCP_CONFIG_PATH.exists():
            data = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
        else:
            data = {"mcpServers": {}}
        return JSONResponse(data)

    @app.post("/api/mcp")
    async def save_mcp(payload: dict[str, Any]) -> JSONResponse:
        servers = payload.get("mcpServers")
        if not isinstance(servers, dict):
            return JSONResponse({"error": "Format invalide : 'mcpServers' doit être un objet JSON."}, status_code=400)
        for srv_name, cfg in servers.items():
            if not isinstance(cfg, dict):
                return JSONResponse(
                    {"error": f"Serveur MCP '{srv_name}' invalide : objet JSON attendu."},
                    status_code=400,
                )
            has_cmd = isinstance(cfg.get("command"), str) and bool(cfg["command"].strip())
            has_url = isinstance(cfg.get("url"), str) and cfg["url"].strip().startswith(("http://", "https://"))
            if not has_cmd and not has_url:
                return JSONResponse(
                    {"error": f"Serveur MCP '{srv_name}' invalide : 'command' (stdio) ou 'url' (http/https) requis."},
                    status_code=400,
                )
            if "args" in cfg and not isinstance(cfg["args"], list):
                return JSONResponse(
                    {"error": f"Serveur MCP '{srv_name}' invalide : 'args' doit être une liste."},
                    status_code=400,
                )
        MCP_CONFIG_PATH.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return JSONResponse({"ok": True})

    @app.post("/api/models/fetch")
    async def fetch_provider_models(payload: dict[str, Any]) -> JSONResponse:
        base_url = str(payload.get("base_url", "")).strip().rstrip("/")
        api_key = str(payload.get("api_key", "")).strip()
        profile_name = str(payload.get("profile_name", "")).strip()
        if not api_key and profile_name:
            api_key = str(resolve_profile_dict(config.data.get("profiles", {}).get(profile_name, {})).get("api_key", "")).strip()
        if not base_url:
            return JSONResponse({"error": "Base URL requise."}, status_code=400)
        ssrf_err = _validate_model_fetch_url(base_url)
        if ssrf_err:
            return JSONResponse({"error": ssrf_err}, status_code=400)
        headers = {}
        if api_key and api_key != "none":
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            async with httpx.AsyncClient(timeout=15.0, trust_env=urlparse(base_url).hostname not in {"localhost", "127.0.0.1", "::1"}) as client:
                r = await client.get(f"{base_url}/models", headers=headers)
                r.raise_for_status()
                body = r.json()
            raw_list = body.get("data", []) if isinstance(body, dict) else []
            ids = [str(m.get("id")) for m in raw_list if isinstance(m, dict) and m.get("id")]
            # Put OpenRouter :free models first for instant discovery
            ids.sort(key=lambda x: (0 if ":free" in x.lower() else 1, x.lower()))
            return JSONResponse({"models": ids[:120], "total": len(ids)})
        except Exception as exc:
            return JSONResponse({"error": f"Impossible de charger les modèles : {exc}"}, status_code=400)

    @app.get("/api/profiles/health")
    async def api_profiles_health(force: bool = False) -> JSONResponse:
        now = asyncio.get_running_loop().time()
        if not force and health_cache["data"] is not None and (now - health_cache["ts"]) < 180.0:
            return JSONResponse(health_cache["data"])

        profiles = config.data.get("profiles", {})

        async def _probe(name: str, prof: dict[str, Any]) -> tuple[str, dict[str, Any]]:
            prof = resolve_profile_dict(prof)
            base_url = str(prof.get("base_url") or "").strip().rstrip("/")
            api_key = str(prof.get("api_key") or "").strip()
            model = str(prof.get("model") or "").strip()
            if (
                not base_url
                or not model
                or "VOTRE-TUNNEL" in base_url
                or "VOTRE_CLE" in api_key
                or "${" in api_key
                or "${" in base_url
                or base_url == "https://"
            ):
                return name, {"ok": False, "reason": "Non configuré"}

            if "trycloudflare.com" in base_url and not base_url.endswith("/v1"):
                base_url += "/v1"

            headers = {}
            if api_key and api_key != "none":
                headers["Authorization"] = f"Bearer {api_key}"
            try:
                async with httpx.AsyncClient(timeout=3.5, trust_env=urlparse(base_url).hostname not in {"localhost", "127.0.0.1", "::1"}) as client:
                    r = await asyncio.wait_for(
                        client.get(f"{base_url}/models", headers=headers),
                        timeout=4.0,
                    )
                    ok = r.status_code == 200
                    return name, {"ok": ok, "status": r.status_code}
            except Exception:
                return name, {"ok": False, "reason": "Injoignable"}

        results = await asyncio.gather(*[_probe(k, v) for k, v in profiles.items()])
        status_map = dict(results)
        operational = [k for k, v in status_map.items() if v.get("ok")]
        payload = {"profiles": status_map, "operational": operational}
        health_cache["ts"] = now
        health_cache["data"] = payload
        return JSONResponse(payload)

    @app.get("/api/skills")
    async def api_list_skills() -> JSONResponse:
        return JSONResponse({"skills": discover_skills()})

    @app.post("/api/skills")
    async def api_upsert_skill(payload: dict[str, Any]) -> JSONResponse:
        from tools.media import get_media_and_skills_tool_specs
        specs = {s["name"]: s["handler"] for s in get_media_and_skills_tool_specs(config.workspace_dir)}
        ms = specs["manage_skills"]
        url = str(payload.get("url") or "").strip()
        if url:
            msg = await ms(action="import_url", name=payload.get("name"), url=url)
        else:
            msg = await ms(
                action="create",
                name=payload.get("name"),
                description=payload.get("description"),
                instructions=payload.get("instructions"),
            )
        if msg.startswith("Erreur"):
            return JSONResponse({"error": msg}, status_code=400)
        return JSONResponse({"ok": True, "message": msg, "skills": discover_skills()})

    @app.delete("/api/skills/{skill_name}")
    async def api_delete_skill(skill_name: str) -> JSONResponse:
        from tools.media import get_media_and_skills_tool_specs
        specs = {s["name"]: s["handler"] for s in get_media_and_skills_tool_specs(config.workspace_dir)}
        msg = await specs["manage_skills"](action="delete", name=skill_name)
        if msg.startswith("Erreur"):
            return JSONResponse({"error": msg}, status_code=404)
        return JSONResponse({"ok": True, "message": msg, "skills": discover_skills()})

    def _allowed_file_roots() -> list[Path]:
        return [
            config.workspace_dir.resolve(),
            (ROOT_DIR / ".vexcore" / "artifacts").resolve(),
            (ROOT_DIR / ".vexcore" / "uploads").resolve(),
        ]

    def _resolve_readable_file(path: str) -> Path | None:
        raw = Path(path)
        allowed_roots = _allowed_file_roots()
        candidates = (
            [raw.resolve()]
            if raw.is_absolute()
            else [
                (config.workspace_dir / raw).resolve(),
                (ROOT_DIR / ".vexcore" / "artifacts" / raw.name).resolve(),
                (ROOT_DIR / ".vexcore" / "uploads" / raw.name).resolve(),
            ]
        )
        for c in candidates:
            if not c.exists() or not c.is_file():
                continue
            if _is_sensitive_path(c):
                continue
            if any(c.is_relative_to(root) for root in allowed_roots):
                return c
        return None

    @app.get("/api/file")
    async def read_workspace_file(path: str) -> JSONResponse:
        p = _resolve_readable_file(path)
        if not p:
            return JSONResponse(
                {"error": f"Fichier introuvable ou hors périmètre autorisé : {path}"},
                status_code=404,
            )
        ext = p.suffix.lower()
        is_binary = ext in {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".docx", ".pptx", ".xlsx", ".zip"}
        content = "" if is_binary else p.read_text(encoding="utf-8", errors="replace")[:80000]
        return JSONResponse(
            {
                "path": str(p),
                "name": p.name,
                "ext": ext,
                "size": p.stat().st_size,
                "is_binary": is_binary,
                "content": content,
            }
        )

    @app.get("/api/file/raw")
    async def read_workspace_file_raw(path: str) -> Any:
        p = _resolve_readable_file(path)
        if not p:
            return JSONResponse(
                {"error": f"Fichier introuvable ou hors périmètre autorisé : {path}"},
                status_code=404,
            )
        mime = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
        return FileResponse(p, media_type=mime, filename=p.name)

    @app.get("/api/fs/list")
    async def list_folders(path: str | None = None) -> JSONResponse:
        target = Path(path) if path else config.workspace_dir
        if not target.exists() or not target.is_dir():
            target = config.workspace_dir
        target = target.resolve()

        drives: list[str] = []
        if platform.system() == "Windows":
            for letter in string.ascii_uppercase:
                d = f"{letter}:\\"
                if os.path.exists(d):
                    drives.append(d)
        else:
            drives = ["/", str(Path.home())]

        dirs: list[dict[str, str]] = []
        try:
            for item in sorted(target.iterdir(), key=lambda x: x.name.lower()):
                if item.is_dir() and not item.name.startswith("."):
                    dirs.append({"name": item.name, "path": str(item)})
        except PermissionError:
            pass

        parent = str(target.parent) if target.parent != target else None
        return JSONResponse(
            {"current": str(target), "parent": parent, "drives": drives, "dirs": dirs}
        )

    @app.post("/api/fs/mkdir")
    async def create_folder(payload: dict[str, Any]) -> JSONResponse:
        parent = Path(str(payload.get("parent", config.workspace_dir))).resolve()
        name = str(payload.get("name", "")).strip()
        if not parent.exists() or not parent.is_dir():
            return JSONResponse({"error": "Dossier parent introuvable."}, status_code=400)
        if not name or name in {".", ".."} or any(c in name for c in '<>:"/\\|?*'):
            return JSONResponse({"error": "Nom de dossier invalide."}, status_code=400)
        new_dir = (parent / name).resolve()
        if new_dir.parent != parent:
            return JSONResponse({"error": "Chemin de dossier non autorisé."}, status_code=400)
        try:
            new_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"path": str(new_dir), "name": new_dir.name})

    @app.get("/api/snapshots")
    async def list_snapshots() -> JSONResponse:
        vm = VersionManager()
        return JSONResponse({"snapshots": vm.list_snapshots(limit=40)})

    @app.post("/api/snapshots/{snap_id}/restore")
    async def restore_snapshot(snap_id: str) -> JSONResponse:
        vm = VersionManager()
        msg = vm.restore(snap_id)
        return JSONResponse({"message": msg, "snapshots": vm.list_snapshots(limit=40)})

    @app.get("/api/sessions")
    async def api_list_sessions() -> JSONResponse:
        sm = SessionManager()
        return JSONResponse({"sessions": sm.list_sessions()})

    @app.post("/api/sessions/{session_id}/rename")
    async def api_rename_session(session_id: str, payload: dict[str, Any]) -> JSONResponse:
        sm = SessionManager()
        updated = sm.rename(session_id, str(payload.get("title", "")))
        if not updated:
            return JSONResponse({"error": "Discussion introuvable."}, status_code=404)
        return JSONResponse({"session": updated, "sessions": sm.list_sessions()})

    @app.delete("/api/sessions/{session_id}")
    async def api_delete_session(session_id: str) -> JSONResponse:
        sm = SessionManager()
        sm.delete(session_id)
        return JSONResponse({"ok": True, "sessions": sm.list_sessions()})

    @app.get("/api/cyber/scope")
    async def api_get_scope() -> JSONResponse:
        from core.scope import ScopeManager
        return JSONResponse(ScopeManager().data)

    @app.post("/api/cyber/scope")
    async def api_set_scope(payload: dict[str, Any]) -> JSONResponse:
        from core.scope import ScopeManager
        sm = ScopeManager()
        data = sm.configure(
            allow=payload.get("allow") if isinstance(payload.get("allow"), list) else None,
            exclude=payload.get("exclude") if isinstance(payload.get("exclude"), list) else None,
            enforced=bool(payload["enforced"]) if "enforced" in payload else None,
            engagement=str(payload["engagement"]) if payload.get("engagement") else None,
        )
        return JSONResponse(data)

    @app.get("/api/cyber/findings")
    async def api_get_findings(engagement: str | None = None) -> JSONResponse:
        from core.findings import FindingsManager
        from core.scope import ScopeManager
        eng = engagement or ScopeManager().data.get("engagement", "default")
        fm = FindingsManager()
        return JSONResponse({"engagement": eng, "findings": fm.list_findings(eng)})

    @app.post("/api/cyber/findings/export")
    async def api_export_findings(payload: dict[str, Any]) -> JSONResponse:
        from core.findings import FindingsManager
        from core.scope import ScopeManager
        eng = str(payload.get("engagement") or ScopeManager().data.get("engagement", "default"))
        fmt = str(payload.get("format") or "markdown").lower()
        if fmt not in {"markdown", "html", "sarif"}:
            return JSONResponse({"error": "Format invalide (markdown, html, sarif)."}, status_code=400)
        out_path = FindingsManager().export_report(engagement=eng, fmt=fmt)
        return JSONResponse({"ok": True, "path": str(out_path), "name": out_path.name})

    @app.get("/api/audit")
    async def api_get_audit(limit: int = 50) -> JSONResponse:
        from core.policy import AUDIT_LOG_PATH
        entries: list[dict[str, Any]] = []
        if AUDIT_LOG_PATH.exists():
            lines = AUDIT_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
            for ln in reversed(lines[-max(1, min(int(limit), 200)) :]):
                try:
                    entries.append(json.loads(ln))
                except Exception:
                    continue
        return JSONResponse({"entries": entries})

    @app.get("/api/policy")
    async def api_get_policy() -> JSONResponse:
        return JSONResponse(
            {
                "permissions": config.data.get("permissions", {"allow": [], "ask": [], "deny": []}),
                "hooks": config.data.get("hooks", {}),
                "fallback_profiles": config.fallback_profiles,
            }
        )

    @app.post("/api/policy")
    async def api_set_policy(payload: dict[str, Any]) -> JSONResponse:
        if "permissions" in payload:
            perms = payload["permissions"]
            if not isinstance(perms, dict):
                return JSONResponse({"error": "'permissions' doit être un objet JSON."}, status_code=400)
            config.data["permissions"] = {
                "allow": [str(x) for x in perms.get("allow", []) if isinstance(x, str)],
                "ask": [str(x) for x in perms.get("ask", []) if isinstance(x, str)],
                "deny": [str(x) for x in perms.get("deny", []) if isinstance(x, str)],
            }
        if "hooks" in payload:
            hooks = payload["hooks"]
            if not isinstance(hooks, dict):
                return JSONResponse({"error": "'hooks' doit être un objet JSON."}, status_code=400)
            config.data["hooks"] = hooks
        if "fallback_profiles" in payload and isinstance(payload["fallback_profiles"], list):
            config.data["fallback_profiles"] = [str(x) for x in payload["fallback_profiles"] if isinstance(x, str)]
        config.save()
        return JSONResponse(
            {
                "ok": True,
                "permissions": config.data.get("permissions", {}),
                "hooks": config.data.get("hooks", {}),
                "fallback_profiles": config.fallback_profiles,
            }
        )

    @app.post("/api/upload")
    async def api_upload_file(file: UploadFile = File(...)) -> JSONResponse:
        raw_name = Path(file.filename or "fichier").name
        safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", raw_name)[:80] or "fichier"
        data = await file.read()
        ext = Path(safe_name).suffix.lower()
        is_video = ext in {".mp4", ".mov", ".webm", ".mkv", ".avi"}
        max_bytes = (50 if is_video else 20) * 1024 * 1024
        if len(data) > max_bytes:
            return JSONResponse(
                {"error": f"Fichier trop volumineux (max {50 if is_video else 20} Mo)."},
                status_code=413,
            )

        uploads_dir = ROOT_DIR / ".vexcore" / "uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        dest = uploads_dir / f"{uuid.uuid4().hex[:8]}_{safe_name}"
        dest.write_bytes(data)

        is_image = ext in {".png", ".jpg", ".jpeg", ".gif", ".webp"}
        data_url = ""
        excerpt = ""

        if is_image:
            mime = file.content_type or mimetypes.guess_type(str(dest))[0] or "image/png"
            data_url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
        elif is_video:
            excerpt = (
                f"[Vidéo jointe : {raw_name} ({round(len(data) / (1024 * 1024), 2)} Mo) — "
                f"utilise `inspect_video(path='{dest}')` pour extraire durée, résolution, FPS et frames clés]"
            )
        elif ext == ".pdf":
            try:
                from pypdf import PdfReader
                reader = PdfReader(str(dest))
                parts: list[str] = []
                for idx, page in enumerate(reader.pages[:25], 1):
                    txt = (page.extract_text() or "").strip()
                    if txt:
                        parts.append(f"[Page {idx}/{len(reader.pages)}]\n{txt}")
                excerpt = "\n\n".join(parts)[:6000]
            except Exception as exc:
                excerpt = f"(Extraction PDF indisponible : {exc})"
        elif ext in {
            ".txt", ".md", ".json", ".csv", ".log", ".xml", ".yml", ".yaml",
            ".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".php",
            ".sql", ".sh", ".ps1", ".env", ".ini", ".toml", ".c", ".cpp",
            ".h", ".go", ".rs", ".java", ".rb", ".conf",
        }:
            excerpt = data.decode("utf-8", errors="replace")[:6000]

        return JSONResponse(
            {
                "name": raw_name,
                "path": str(dest),
                "size": len(data),
                "is_image": is_image,
                "is_video": is_video,
                "data_url": data_url,
                "excerpt": excerpt,
            }
        )

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        if not _is_allowed_ws_origin(ws):
            await ws.close(code=4403)
            return
        supplied = ws.query_params.get("token") or ws.headers.get("x-vexcore-token") or ""
        if not supplied or not secrets.compare_digest(supplied, token):
            await ws.close(code=4401)
            return
        await ws.accept()
        sm = SessionManager()
        current_session: dict[str, Any] | None = None
        pending_approval: asyncio.Future[bool] | None = None
        pending_question: asyncio.Future[str] | None = None
        pending_choices: asyncio.Future[str] | None = None
        active_task: asyncio.Task[Any] | None = None

        async def send_json(event_type: str, payload: dict[str, Any]) -> None:
            await ws.send_text(
                json.dumps({"type": event_type, "payload": payload}, ensure_ascii=False)
            )

        async def on_approval(
            tool_name: str, arguments: dict[str, Any], risk: str
        ) -> bool:
            nonlocal pending_approval
            pending_approval = asyncio.get_running_loop().create_future()
            await send_json(
                "approval_request",
                {"name": tool_name, "arguments": arguments, "risk": risk},
            )
            return await pending_approval

        async def on_question(question: str) -> str:
            nonlocal pending_question
            pending_question = asyncio.get_running_loop().create_future()
            await send_json("user_question", {"question": question})
            return await pending_question

        async def on_choices(question: str, options: list[str]) -> str:
            nonlocal pending_choices
            pending_choices = asyncio.get_running_loop().create_future()
            await send_json("choices_request", {"question": question, "options": options})
            return await pending_choices

        engine = AgentEngine(
            config=config,
            on_event=send_json,
            on_approval=on_approval,
            on_question=on_question,
            on_choices=on_choices,
        )
        await engine.initialize()
        await send_json(
            "init",
            {
                "config": config.public_summary(),
                "tools": engine.registry.list_tool_names(),
                "extensions": engine.registry.loaded_extensions,
                "mcp_servers": list(engine.mcp.connections.keys()),
                "sessions": sm.list_sessions(),
                "active_session_id": None,
            },
        )

        async def _run_and_persist(text: str, images: list[str]) -> None:
            nonlocal current_session
            if current_session is None:
                current_session = sm.create(
                    title=sm.auto_title(text or "Image"),
                    workspace_dir=str(config.workspace_dir),
                )
            elif current_session.get("title") == "Nouvelle discussion" and text:
                current_session["title"] = sm.auto_title(text)

            await engine.run_turn(text, images=images)
            current_session["messages"] = engine.memory.messages
            current_session["workspace_dir"] = str(config.workspace_dir)
            sm.save(current_session)
            await send_json(
                "sessions_updated",
                {
                    "sessions": sm.list_sessions(),
                    "active_session_id": current_session["id"],
                },
            )

        try:
            while True:
                raw = await ws.receive_text()
                msg = json.loads(raw)
                mtype = msg.get("type")

                if mtype == "chat":
                    text = str(msg.get("text", "")).strip()
                    images = msg.get("images") or []
                    engine.refresh_llm()
                    if active_task and not active_task.done():
                        await send_json(
                            "error", {"message": "Une tâche est déjà en cours."}
                        )
                    else:
                        active_task = asyncio.create_task(
                            _run_and_persist(text, images)
                        )

                elif mtype == "load_session":
                    sid = str(msg.get("id", ""))
                    loaded = sm.load(sid)
                    if loaded:
                        current_session = loaded
                        engine.memory.messages = list(loaded.get("messages", []))
                        await send_json(
                            "session_loaded",
                            {
                                "session": {
                                    "id": loaded["id"],
                                    "title": loaded.get("title", "Discussion"),
                                    "messages": loaded.get("messages", []),
                                },
                                "sessions": sm.list_sessions(),
                            },
                        )

                elif mtype == "approval_response":
                    if pending_approval and not pending_approval.done():
                        pending_approval.set_result(bool(msg.get("approved", False)))

                elif mtype == "question_response":
                    if pending_question and not pending_question.done():
                        pending_question.set_result(str(msg.get("answer", "")))

                elif mtype == "choices_response":
                    if pending_choices and not pending_choices.done():
                        pending_choices.set_result(str(msg.get("choice", "")))

                elif mtype == "reload_mcp":
                    await engine.reload_mcp()
                    await send_json(
                        "tools_updated",
                        {
                            "tools": engine.registry.list_tool_names(),
                            "mcp_servers": list(engine.mcp.connections.keys()),
                        },
                    )

                elif mtype == "cancel":
                    if active_task and not active_task.done():
                        active_task.cancel()
                        await send_json("assistant_text", {"text": "⏹ Tâche interrompue par l'utilisateur.", "is_final": True})
                        await send_json("status", {"state": "idle"})

                elif mtype == "list_tasks":
                    await send_json("task_update", {"event": "snapshot", "tasks": engine.tasks.serialize_all()})

                elif mtype == "kill_task":
                    tid = str(msg.get("id", "")).strip()
                    if tid:
                        await engine.tasks.kill(tid)

                elif mtype == "clear":
                    current_session = None
                    engine.reset_session()
                    await send_json(
                        "cleared",
                        {"sessions": sm.list_sessions(), "active_session_id": None},
                    )

        except WebSocketDisconnect:
            pass
        finally:
            if active_task and not active_task.done():
                active_task.cancel()
            await engine.shutdown()

    return app
