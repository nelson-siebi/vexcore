"""FastAPI + WebSocket backend for VexCore Web UI."""

from __future__ import annotations

import asyncio
import base64
import copy
import ipaddress
import json
import mimetypes
import os
import platform
import re
import secrets
import socket
import string
import time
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


class _WebConnection:
    """A disposable transport. The agent never waits on browser network I/O."""

    def __init__(self) -> None:
        self.outbox: asyncio.Queue[str] = asyncio.Queue(maxsize=2048)
        self.closed = asyncio.Event()

    def put(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.closed.is_set():
            return
        try:
            self.outbox.put_nowait(json.dumps({"type": event_type, "payload": payload}, ensure_ascii=False))
        except asyncio.QueueFull:
            # Reconnect and replay rather than block the agent on a suspended tab.
            self.closed.set()


class _BrowserWork:
    """One authenticated browser tab's work, independent of any WebSocket."""

    def __init__(self, config: ConfigManager) -> None:
        self.config = config
        self.sm = SessionManager()
        self.current_session: dict[str, Any] | None = None
        self.connection: _WebConnection | None = None
        self.active_task: asyncio.Task[Any] | None = None
        self.pending: asyncio.Future[Any] | None = None
        self.pending_event: tuple[str, dict[str, Any]] | None = None
        self.history_before_turn: list[dict[str, Any]] | None = None
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.journal_size = 0
        self.journal_truncated = False
        self.phase = "idle"
        self.turn_started_at = 0.0
        self.turn_finished_at: float | None = None
        self.last_seen = time.monotonic()
        self.engine = AgentEngine(
            config=config,
            on_event=self.emit,
            on_approval=self.on_approval,
            on_question=self.on_question,
            on_choices=self.on_choices,
        )

    @property
    def busy(self) -> bool:
        return self.active_task is not None and not self.active_task.done()

    @property
    def evictable(self) -> bool:
        return self.connection is None and not self.busy and not any(
            t.proc.returncode is None for t in self.engine.tasks.tasks.values()
        )

    def send(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.connection is not None:
            self.connection.put(event_type, payload)

    async def emit(self, event_type: str, payload: dict[str, Any]) -> None:
        if event_type == "status":
            self.phase = str(payload.get("state", "idle"))
        elif event_type == "text_delta":
            self.phase = "Rédaction de la réponse..."
        elif event_type == "reasoning_delta":
            self.phase = "thinking"
        # The current turn is replayable. Consecutive token deltas are batched
        # in the journal only; the connected browser still receives them live.
        if self.history_before_turn is not None and event_type not in {
            "mcp_status", "task_update", "tools_updated", "sessions_updated"
        }:
            if not self.journal_truncated:
                size = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
                if self.journal_size + size > 8_000_000 or len(self.events) >= 1000:
                    self.journal_truncated = True
                else:
                    self.journal_size += size
                    if (event_type in {"text_delta", "reasoning_delta"} and self.events
                            and self.events[-1][0] == event_type
                            and self.events[-1][1].get("id") == payload.get("id")):
                        self.events[-1][1]["delta"] += payload.get("delta", "")
                    else:
                        self.events.append((event_type, copy.deepcopy(payload)))
        self.send(event_type, payload)

    async def _ask(self, kind: str, payload: dict[str, Any]) -> Any:
        self.pending = asyncio.get_running_loop().create_future()
        self.pending_event = (kind, payload)
        try:
            self.send(kind, payload)
            return await self.pending
        finally:
            self.pending = None
            self.pending_event = None

    async def on_approval(self, name: str, arguments: dict[str, Any], risk: str) -> bool:
        return bool(await self._ask("approval_request", {"name": name, "arguments": arguments, "risk": risk}))

    async def on_question(self, question: str) -> str:
        return str(await self._ask("user_question", {"question": question}))

    async def on_choices(self, question: str, options: list[str]) -> str:
        return str(await self._ask("choices_request", {"question": question, "options": options}))

    def attach(self) -> _WebConnection:
        # No await here: snapshot and transport swap are atomic on the event loop.
        if self.connection is not None:
            self.connection.closed.set()
        connection = _WebConnection()
        self.connection = connection
        self.last_seen = time.monotonic()
        sid = self.current_session["id"] if self.current_session else None
        sessions = self.sm.list_sessions()
        connection.put("init", {
            "config": self.config.public_summary(),
            "tools": self.engine.registry.list_tool_names(),
            "extensions": self.engine.registry.loaded_extensions,
            "mcp_servers": list(self.engine.mcp.connections.keys()),
            "sessions": sessions,
            "active_session_id": sid,
            "resumable": True,
            "busy": self.busy,
        })
        if self.current_session is not None:
            replay = self.history_before_turn is not None and not self.journal_truncated
            messages = self.history_before_turn if replay else self.current_session.get("messages", [])
            connection.put("session_loaded", {
                "session": {"id": sid, "title": self.current_session.get("title", "Discussion"), "messages": messages},
                "sessions": sessions,
            })
            if replay:
                for kind, payload in self.events:
                    if kind == "user_message":
                        elapsed = int(((self.turn_finished_at or time.monotonic()) - self.turn_started_at) * 1000)
                        connection.put(kind, {**payload, "elapsed_ms": max(0, elapsed)})
                    else:
                        connection.put(kind, payload)
            elif self.journal_truncated and self.busy:
                connection.put("assistant_text", {"text": "Le journal de cette tâche est volumineux. Le travail continue sur le serveur ; la réponse finale sera enregistrée dans la discussion."})
        if self.pending_event:
            connection.put(*self.pending_event)
        connection.put("task_update", {"event": "snapshot", "tasks": self.engine.tasks.serialize_all()})
        connection.put("status", {"state": self.phase if self.busy else "idle"})
        connection.put("resume_complete", {"busy": self.busy})
        return connection

    def detach(self, connection: _WebConnection) -> None:
        if self.connection is connection:
            self.connection = None
            self.last_seen = time.monotonic()

    def reset_journal(self) -> None:
        self.history_before_turn = None
        self.events.clear()
        self.journal_size = 0
        self.journal_truncated = False
        self.turn_started_at = 0.0
        self.turn_finished_at = None

    async def run_turn(self, text: str, images: list[str]) -> None:
        assert self.current_session is not None
        try:
            await self.engine.run_turn(text, images=images)
        except asyncio.CancelledError:
            # Do not leave unmatched tool-call messages in the next request.
            self.engine.memory.messages = copy.deepcopy(self.history_before_turn or [])
            self.engine.memory.add_user_message(text, images=images)
            notice = "⏹ Tâche interrompue par l'utilisateur. Les actions déjà effectuées ne sont pas annulées."
            self.engine.memory.add_assistant_message(notice)
            await self.emit("assistant_text", {"text": notice, "is_final": True})
        except Exception as exc:
            await self.emit("error", {"message": f"Erreur du traitement : {exc}"})
        finally:
            self.pending_event = None
            self.current_session["messages"] = copy.deepcopy(self.engine.memory.messages)
            self.current_session["workspace_dir"] = str(self.config.workspace_dir)
            try:
                self.sm.save(self.current_session)
                self.send("sessions_updated", {
                    "sessions": self.sm.list_sessions(),
                    "active_session_id": self.current_session["id"],
                })
            except Exception as exc:
                await self.emit("error", {"message": f"Impossible d'enregistrer la discussion : {exc}"})
            if self.journal_truncated:
                # Recover the final saved answer even when replay was too large.
                self.send("session_loaded", {
                    "session": self.current_session,
                    "sessions": self.sm.list_sessions(),
                })
            self.turn_finished_at = time.monotonic()
            await self.emit("status", {"state": "idle"})

    async def handle(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "chat":
            if self.busy:
                self.send("error", {"message": "Une tâche est déjà en cours."})
                return
            text = str(msg.get("text", "")).strip()
            images = msg.get("images") or []
            if not text and not images:
                return
            self.engine.refresh_llm()
            if self.current_session is None:
                self.current_session = self.sm.create(
                    title=self.sm.auto_title(text or "Image"), workspace_dir=str(self.config.workspace_dir)
                )
            elif self.current_session.get("title") == "Nouvelle discussion" and text:
                self.current_session["title"] = self.sm.auto_title(text)
            self.reset_journal()
            self.history_before_turn = copy.deepcopy(self.engine.memory.messages)
            self.turn_started_at = time.monotonic()
            await self.emit("user_message", {"text": str(msg.get("visible_text") or text or "Image jointe")})
            await self.emit("status", {"state": "connecting"})
            self.active_task = asyncio.create_task(self.run_turn(text, images))
        elif kind in {"approval_response", "question_response", "choices_response"}:
            expected = {
                "approval_response": "approval_request",
                "question_response": "user_question",
                "choices_response": "choices_request",
            }[kind]
            if self.pending is not None and not self.pending.done() and self.pending_event and self.pending_event[0] == expected:
                value = msg.get("approved") is True if kind == "approval_response" else str(msg.get("answer" if kind == "question_response" else "choice", ""))
                self.pending.set_result(value)
                self.pending_event = None
        elif kind == "cancel":
            if self.busy:
                self.active_task.cancel()
                await asyncio.gather(self.active_task, return_exceptions=True)
                if self.phase != "idle":
                    self.turn_finished_at = time.monotonic()
                    await self.emit("assistant_text", {"text": "⏹ Tâche interrompue par l'utilisateur.", "is_final": True})
                    await self.emit("status", {"state": "idle"})
        elif kind in {"load_session", "clear"}:
            if self.busy:
                self.send("error", {"message": "Attends la fin de la tâche ou appuie sur Stop avant de changer de discussion."})
                return
            if kind == "load_session":
                loaded = self.sm.load(str(msg.get("id", "")))
                if loaded:
                    self.current_session = loaded
                    self.engine.memory.messages = copy.deepcopy(loaded.get("messages", []))
                    self.reset_journal()
                    self.send("session_loaded", {"session": loaded, "sessions": self.sm.list_sessions()})
            else:
                self.current_session = None
                self.engine.reset_session()
                self.reset_journal()
                self.send("cleared", {"sessions": self.sm.list_sessions(), "active_session_id": None})
        elif kind == "reload_mcp":
            if self.busy:
                self.send("error", {"message": "Attends la fin de la tâche avant de recharger les outils MCP."})
                return
            await self.engine.reload_mcp()
            self.send("tools_updated", {"tools": self.engine.registry.list_tool_names(), "mcp_servers": list(self.engine.mcp.connections.keys())})
        elif kind == "list_tasks":
            self.send("task_update", {"event": "snapshot", "tasks": self.engine.tasks.serialize_all()})
        elif kind == "kill_task":
            tid = str(msg.get("id", "")).strip()
            if tid:
                await self.engine.tasks.kill(tid)

    async def shutdown(self) -> None:
        if self.connection is not None:
            self.connection.closed.set()
        if self.busy:
            self.active_task.cancel()
            await asyncio.gather(self.active_task, return_exceptions=True)
        await self.engine.shutdown()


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
            ROOT_DIR.resolve(),
            (ROOT_DIR / ".vexcore" / "artifacts").resolve(),
            (ROOT_DIR / ".vexcore" / "uploads").resolve(),
            (ROOT_DIR / ".vexcore" / "scratch").resolve(),
        ]

    def _resolve_readable_file(path: str) -> Path | None:
        from urllib.parse import unquote

        cleaned = unquote(str(path or "").strip().strip("`'\""))
        if not cleaned:
            return None
        if cleaned.lower().startswith("file:///"):
            cleaned = cleaned[8:] if platform.system() == "Windows" else cleaned[7:]
        elif cleaned.lower().startswith("file://"):
            cleaned = cleaned[7:]

        raw = Path(cleaned)
        allowed_roots = _allowed_file_roots()
        base_name = raw.name or Path(cleaned.replace("\\", "/")).name

        candidates: list[Path] = []
        if raw.is_absolute():
            candidates.append(raw.resolve())
        else:
            candidates.extend(
                [
                    (config.workspace_dir / raw).resolve(),
                    (ROOT_DIR / raw).resolve(),
                    (ROOT_DIR / ".vexcore" / "artifacts" / raw).resolve(),
                    (ROOT_DIR / ".vexcore" / "uploads" / raw).resolve(),
                    (ROOT_DIR / ".vexcore" / "scratch" / raw).resolve(),
                ]
            )
        if base_name:
            candidates.extend(
                [
                    (config.workspace_dir / base_name).resolve(),
                    (ROOT_DIR / ".vexcore" / "artifacts" / base_name).resolve(),
                    (ROOT_DIR / ".vexcore" / "scratch" / base_name).resolve(),
                    (ROOT_DIR / ".vexcore" / "uploads" / base_name).resolve(),
                ]
            )

        for c in candidates:
            if not c.exists() or not c.is_file():
                continue
            if _is_sensitive_path(c):
                continue
            if any(c.is_relative_to(root) for root in allowed_roots):
                return c

        # Fallback: search by filename (case-insensitive) inside allowed dirs (max depth 3), picking newest
        if base_name:
            target_low = base_name.lower()
            skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"}
            search_roots = [
                (ROOT_DIR / ".vexcore" / "artifacts").resolve(),
                (ROOT_DIR / ".vexcore" / "scratch").resolve(),
                (ROOT_DIR / ".vexcore" / "uploads").resolve(),
                config.workspace_dir.resolve(),
            ]
            matches: list[Path] = []
            for sroot in search_roots:
                if not sroot.exists():
                    continue
                for cur_root, dirnames, filenames in os.walk(sroot):
                    rel_depth = len(Path(cur_root).relative_to(sroot).parts)
                    if rel_depth >= 3:
                        dirnames[:] = []
                    else:
                        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
                    for fn in filenames:
                        if fn.lower() == target_low:
                            cand = (Path(cur_root) / fn).resolve()
                            if not _is_sensitive_path(cand) and cand.is_file():
                                matches.append(cand)
            if matches:
                matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                return matches[0]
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

    @app.get("/api/logs")
    async def api_get_logs(limit: int = 200, level: str = "") -> JSONResponse:
        from core.logger import LOG_FILE, diag_logger
        capped = max(10, min(int(limit), 1000))
        entries = diag_logger.read_recent(limit=capped, level=level.strip() or None)
        return JSONResponse({
            "path": str(LOG_FILE),
            "exists": LOG_FILE.exists(),
            "size_bytes": LOG_FILE.stat().st_size if LOG_FILE.exists() else 0,
            "count": len(entries),
            "entries": entries,
        })

    @app.get("/api/logs/download")
    async def api_download_logs():
        from core.logger import LOG_FILE
        if not LOG_FILE.exists():
            return JSONResponse({"error": "Aucun journal disponible pour le moment."}, status_code=404)
        return FileResponse(
            path=str(LOG_FILE),
            filename="vexcore-diagnostics.jsonl",
            media_type="application/x-ndjson",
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

        # Adapter la taille de l'extrait injecté dans le chat au budget de contexte du modèle actif
        max_ctx_chars = config.active_context_chars
        excerpt_cap = 2200 if max_ctx_chars < 16000 else (4000 if max_ctx_chars < 32000 else 6000)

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
                full_pdf = "\n\n".join(parts)
                excerpt = full_pdf[:excerpt_cap]
                if len(full_pdf) > excerpt_cap:
                    excerpt += (
                        f"\n...[extrait tronqué ({len(full_pdf)} chars au total). "
                        f"Lis la suite ciblée avec `read_file(path='{dest}', start_line=..., end_line=...)`]"
                    )
            except Exception as exc:
                excerpt = f"(Extraction PDF indisponible : {exc})"
        elif ext in {
            ".txt", ".md", ".json", ".csv", ".log", ".xml", ".yml", ".yaml",
            ".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".php",
            ".sql", ".sh", ".ps1", ".env", ".ini", ".toml", ".c", ".cpp",
            ".h", ".go", ".rs", ".java", ".rb", ".conf",
        }:
            full_txt = data.decode("utf-8", errors="replace")
            excerpt = full_txt[:excerpt_cap]
            if len(full_txt) > excerpt_cap:
                excerpt += (
                    f"\n...[extrait tronqué ({len(full_txt)} chars au total). "
                    f"Lis les sections nécessaires avec `read_file(path='{dest}', start_line=..., end_line=...)`]"
                )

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

    # Browser identity is an unguessable per-tab ID, scoped to the existing
    # authenticated Web UI. The task lives here, not in the socket handler.
    browser_workers: dict[str, _BrowserWork] = {}
    workers_lock = asyncio.Lock()

    @app.on_event("shutdown")
    async def shutdown_browser_workers() -> None:
        await asyncio.gather(*(w.shutdown() for w in browser_workers.values()), return_exceptions=True)
        browser_workers.clear()

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        if not _is_allowed_ws_origin(ws):
            await ws.close(code=4403)
            return
        supplied = ws.query_params.get("token") or ws.headers.get("x-vexcore-token") or ""
        if not supplied or not secrets.compare_digest(supplied, token):
            await ws.close(code=4401)
            return
        cid = ws.query_params.get("client_id") or ""
        if cid and not re.fullmatch(r"[a-f0-9]{32}", cid):
            await ws.close(code=4400)
            return
        persistent = bool(cid)
        await ws.accept()
        async with workers_lock:
            if persistent:
                worker = browser_workers.get(cid)
                if worker is None:
                    # Bound retained state. Never evict an active agent or background task.
                    if len(browser_workers) >= 16:
                        idle = sorted(
                            ((k, v) for k, v in browser_workers.items() if v.evictable),
                            key=lambda kv: kv[1].last_seen,
                        )
                        if not idle:
                            await ws.close(code=1013)
                            return
                        key, old = idle[0]
                        browser_workers.pop(key)
                        await old.shutdown()
                    worker = _BrowserWork(config)
                    await worker.engine.initialize()
                    browser_workers[cid] = worker
            else:
                # Compatibility for existing CLI/test WebSocket clients.
                worker = _BrowserWork(config)
                await worker.engine.initialize()
            connection = worker.attach()

        async def writer() -> None:
            while not connection.closed.is_set():
                raw = await connection.outbox.get()
                await asyncio.wait_for(ws.send_text(raw), timeout=10)

        async def reader() -> None:
            while not connection.closed.is_set() and worker.connection is connection:
                raw = await ws.receive_text()
                if connection.closed.is_set() or worker.connection is not connection:
                    return
                try:
                    msg = json.loads(raw)
                    if isinstance(msg, dict):
                        await worker.handle(msg)
                except (ValueError, TypeError):
                    connection.put("error", {"message": "Message WebSocket invalide."})

        jobs = [asyncio.create_task(writer()), asyncio.create_task(reader()), asyncio.create_task(connection.closed.wait())]
        try:
            await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        finally:
            connection.closed.set()
            worker.detach(connection)
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            if not persistent:
                await worker.shutdown()
            # A suspended/closed browser must not cancel a persistent worker.
            try:
                await asyncio.wait_for(ws.close(), timeout=2)
            except Exception:
                pass

    return app