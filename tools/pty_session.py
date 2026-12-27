"""Persistent interactive PTY terminal session manager (Linux/macOS) for stateful CLI workflows."""

from __future__ import annotations

import asyncio
import os
import platform
import select
import signal
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    import pty
except ImportError:  # Windows
    pty = None  # type: ignore[assignment]


@dataclass
class PTYSession:
    id: str
    command: str
    cwd: str
    master_fd: int
    proc: subprocess.Popen[bytes]
    started_at: float = field(default_factory=time.time)

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None


class PTYManager:
    """Manages persistent interactive PTY sessions (gdb, python REPL, docker exec, bash, etc.)."""

    def __init__(self) -> None:
        self.sessions: dict[str, PTYSession] = {}

    def open_session(self, command: str = "/bin/bash", cwd: Path | None = None) -> PTYSession:
        if pty is None or platform.system() == "Windows":
            raise RuntimeError("Les sessions PTY interactives nécessitent Linux ou macOS.")
        work_dir = str(cwd or Path.cwd())
        master_fd, slave_fd = pty.openpty()
        env = {**os.environ, "TERM": "dumb", "PS1": "vexcore$ "}
        proc = subprocess.Popen(
            command,
            shell=True,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            cwd=work_dir,
            env=env,
            preexec_fn=os.setsid,
            close_fds=True,
        )
        os.close(slave_fd)
        sid = f"pty_{uuid.uuid4().hex[:6]}"
        sess = PTYSession(id=sid, command=command, cwd=work_dir, master_fd=master_fd, proc=proc)
        self.sessions[sid] = sess
        return sess

    def _read_available(self, sess: PTYSession, wait_seconds: float = 0.6) -> str:
        deadline = time.monotonic() + max(0.05, min(wait_seconds, 15.0))
        chunks: list[bytes] = []
        while time.monotonic() < deadline:
            remaining = max(0.02, deadline - time.monotonic())
            r, _, _ = select.select([sess.master_fd], [], [], min(0.15, remaining))
            if not r:
                if chunks:
                    break
                if not sess.alive:
                    break
                continue
            try:
                data = os.read(sess.master_fd, 4096)
                if not data:
                    break
                chunks.append(data)
            except OSError:
                break
        return b"".join(chunks).decode("utf-8", errors="replace")

    async def send(self, session_id: str, text: str, wait_seconds: float = 0.8) -> str:
        sess = self.sessions.get(session_id)
        if not sess:
            return f"Erreur : session PTY '{session_id}' introuvable."
        if not sess.alive:
            return f"Erreur : la session PTY '{session_id}' est déjà terminée (code {sess.proc.returncode})."
        payload = text if text.endswith("\n") else (text + "\n")
        os.write(sess.master_fd, payload.encode("utf-8"))
        out = await asyncio.to_thread(self._read_available, sess, wait_seconds)
        return out or "(aucune nouvelle sortie)"

    async def read(self, session_id: str, wait_seconds: float = 0.5) -> str:
        sess = self.sessions.get(session_id)
        if not sess:
            return f"Erreur : session PTY '{session_id}' introuvable."
        out = await asyncio.to_thread(self._read_available, sess, wait_seconds)
        return out or "(aucune nouvelle sortie)"

    def close(self, session_id: str) -> str:
        sess = self.sessions.pop(session_id, None)
        if not sess:
            return f"Erreur : session PTY '{session_id}' introuvable."
        try:
            if sess.alive:
                os.killpg(os.getpgid(sess.proc.pid), signal.SIGTERM)
                try:
                    sess.proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    os.killpg(os.getpgid(sess.proc.pid), signal.SIGKILL)
        except Exception:
            try:
                sess.proc.kill()
            except Exception:
                pass
        try:
            os.close(sess.master_fd)
        except OSError:
            pass
        return f"Session PTY '{session_id}' fermée."

    def close_all(self) -> None:
        for sid in list(self.sessions.keys()):
            self.close(sid)

    def list_summary(self) -> str:
        if not self.sessions:
            return "Aucune session PTY active."
        lines = []
        for sid, s in self.sessions.items():
            state = "active" if s.alive else f"exited ({s.proc.returncode})"
            age = int(time.time() - s.started_at)
            lines.append(f"- `{sid}` | {state} | {age}s | `{s.command}`")
        return "Sessions PTY :\n" + "\n".join(lines)


def get_pty_tool_specs(workspace_dir: Path, pty_manager: PTYManager) -> list[dict[str, Any]]:
    async def pty_session(
        action: str = "list",
        session_id: str | None = None,
        command: str = "/bin/bash",
        input_text: str | None = None,
        wait_seconds: float = 0.8,
    ) -> str:
        act = action.strip().lower()
        if act == "list":
            return pty_manager.list_summary()
        if act == "open":
            sess = pty_manager.open_session(command=command, cwd=workspace_dir)
            banner = await pty_manager.read(sess.id, wait_seconds=0.4)
            return f"Session PTY ouverte : `{sess.id}` (`{sess.command}`)\n---\n{banner}"
        if not session_id:
            return "Erreur : `session_id` est requis pour send, read ou close."
        if act == "send":
            if input_text is None:
                return "Erreur : `input_text` est requis pour send."
            return await pty_manager.send(session_id, input_text, wait_seconds=float(wait_seconds))
        if act == "read":
            return await pty_manager.read(session_id, wait_seconds=float(wait_seconds))
        if act == "close":
            return pty_manager.close(session_id)
        return f"Erreur : action inconnue '{action}'. Utilise open, send, read, list ou close."

    return [
        {
            "name": "pty_session",
            "description": (
                "Gère un terminal interactif persistant (PTY Linux/macOS) pour les workflows avec état "
                "(shell bash persistant, REPL Python, gdb, docker exec, psql, etc.). "
                "Actions : open, send, read, list, close."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["open", "send", "read", "list", "close"]},
                    "session_id": {"type": "string", "description": "ID de session PTY (requis pour send/read/close)."},
                    "command": {"type": "string", "description": "Commande à lancer pour open (défaut: '/bin/bash')."},
                    "input_text": {"type": "string", "description": "Texte/commande à envoyer dans le PTY (pour send)."},
                    "wait_seconds": {"type": "number", "description": "Temps d'attente de lecture en secondes (défaut: 0.8)."},
                },
                "required": ["action"],
            },
            "handler": pty_session,
            "risk_fn": lambda args: (
                "low" if str(args.get("action", "list")).lower() in {"list", "read", "close"} else "medium"
            ),
        }
    ]
