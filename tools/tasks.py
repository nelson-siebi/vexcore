"""Background task manager (run_background & manage_task) for servers, watchers, and long commands."""

from __future__ import annotations

import asyncio
import base64
import platform
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from core.config import ROOT_DIR
from tools.terminal import assess_command_risk

TASKS_LOG_DIR = ROOT_DIR / ".vexcore" / "tasks"
TaskChangeCallback = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass
class BackgroundTask:
    id: str
    command: str
    cwd: str
    log_path: Path
    proc: asyncio.subprocess.Process
    started_at: float = field(default_factory=time.time)
    _pump_task: asyncio.Task[None] | None = None

    @property
    def status(self) -> str:
        if self.proc.returncode is None:
            return "running"
        return f"exited ({self.proc.returncode})"

    def read_tail(self, lines: int = 40) -> str:
        if not self.log_path.exists():
            return "(aucun log pour le moment)"
        content = self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-max(1, min(lines, 200)) :]) or "(vide)"


class TaskManager:
    """Spawns, tracks, inspects, waits on, and stops background shell tasks."""

    def __init__(self, on_change: TaskChangeCallback | None = None) -> None:
        self.tasks: dict[str, BackgroundTask] = {}
        self.on_change = on_change
        TASKS_LOG_DIR.mkdir(parents=True, exist_ok=True)

    async def _notify(self, event: str, bg: BackgroundTask) -> None:
        if not self.on_change:
            return
        try:
            await self.on_change(
                {
                    "event": event,
                    "task": self._serialize_one(bg),
                    "tasks": self.serialize_all(),
                }
            )
        except Exception:
            pass

    @staticmethod
    def _serialize_one(bg: BackgroundTask) -> dict[str, Any]:
        return {
            "id": bg.id,
            "command": bg.command,
            "cwd": bg.cwd,
            "status": bg.status,
            "running": bg.proc.returncode is None,
            "returncode": bg.proc.returncode,
            "elapsed_s": int(time.time() - bg.started_at),
            "tail": bg.read_tail(30),
        }

    def serialize_all(self) -> list[dict[str, Any]]:
        return [
            self._serialize_one(bg)
            for bg in sorted(self.tasks.values(), key=lambda t: t.started_at, reverse=True)
        ]

    async def start(self, command: str, cwd: Path) -> BackgroundTask:
        tid = f"bg_{uuid.uuid4().hex[:6]}"
        log_path = TASKS_LOG_DIR / f"{tid}.log"
        log_path.write_text("", encoding="utf-8")

        if platform.system() == "Windows":
            ps_script = (
                "$ProgressPreference = 'SilentlyContinue'\n"
                "Remove-Item Alias:curl -ErrorAction SilentlyContinue\n"
                "Remove-Item Alias:wget -ErrorAction SilentlyContinue\n"
                + command
            )
            encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
            proc = await asyncio.create_subprocess_exec(
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-OutputFormat",
                "Text",
                "-EncodedCommand",
                encoded,
                cwd=str(cwd),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
        else:
            proc = await asyncio.create_subprocess_exec(
                "/bin/bash",
                "-lc",
                command,
                cwd=str(cwd),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )

        bg = BackgroundTask(id=tid, command=command, cwd=str(cwd), log_path=log_path, proc=proc)
        self.tasks[tid] = bg
        bg._pump_task = asyncio.create_task(self._pump_output(bg))
        await self._notify("started", bg)
        return bg

    async def _pump_output(self, bg: BackgroundTask) -> None:
        assert bg.proc.stdout
        try:
            with bg.log_path.open("ab") as fh:
                while True:
                    chunk = await bg.proc.stdout.read(2048)
                    if not chunk:
                        break
                    fh.write(chunk)
                    fh.flush()
            await bg.proc.wait()
            await self._notify("finished", bg)
        except asyncio.CancelledError:
            pass

    async def wait_for(self, task_id: str, timeout: float = 20.0) -> str:
        bg = self.tasks.get(task_id)
        if not bg:
            return f"Erreur : tâche '{task_id}' introuvable."
        cap = max(1.0, min(float(timeout), 60.0))
        if bg.proc.returncode is None:
            try:
                await asyncio.wait_for(bg.proc.wait(), timeout=cap)
            except asyncio.TimeoutError:
                pass
        age = int(time.time() - bg.started_at)
        return f"Tâche `{bg.id}` ({bg.status}, {age}s) — `{bg.command}`\n---\n{bg.read_tail(40)}"

    async def kill(self, task_id: str) -> str:
        bg = self.tasks.get(task_id)
        if not bg:
            return f"Erreur : tâche '{task_id}' introuvable."
        if bg.proc.returncode is None:
            bg.proc.terminate()
            try:
                await asyncio.wait_for(bg.proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                bg.proc.kill()
        if bg._pump_task and not bg._pump_task.done():
            bg._pump_task.cancel()
        await self._notify("killed", bg)
        return f"Tâche '{task_id}' arrêtée ({bg.status})."

    async def kill_all(self) -> None:
        for tid in list(self.tasks.keys()):
            await self.kill(tid)

    def list_summary(self) -> str:
        if not self.tasks:
            return "Aucune tâche en arrière-plan."
        lines = []
        for tid, bg in self.tasks.items():
            age = int(time.time() - bg.started_at)
            cmd_short = bg.command.replace("\n", " ")[:60]
            lines.append(f"- {tid} | {bg.status} | {age}s | `{cmd_short}`")
        return "Tâches en arrière-plan :\n" + "\n".join(lines)


def get_task_tool_specs(workspace_dir: Path, task_manager: TaskManager) -> list[dict[str, Any]]:
    async def run_background(command: str, cwd: str | None = None) -> str:
        work_dir = Path(cwd) if cwd else workspace_dir
        if not work_dir.exists():
            return f"Erreur : dossier '{work_dir}' introuvable."
        bg = await task_manager.start(command, work_dir)
        await asyncio.sleep(0.6)
        preview = bg.read_tail(15)
        return (
            f"Tâche démarrée en arrière-plan : `{bg.id}` ({bg.status})\n"
            f"Log : {bg.log_path}\n"
            f"Début de sortie :\n{preview}"
        )

    async def manage_task(
        action: str = "list",
        task_id: str | None = None,
        tail_lines: int = 40,
        wait_seconds: int = 20,
    ) -> str:
        act = action.strip().lower()
        if act == "list":
            return task_manager.list_summary()
        if not task_id:
            return "Erreur : `task_id` est requis pour 'status', 'wait' ou 'kill'."
        if act == "status":
            bg = task_manager.tasks.get(task_id)
            if not bg:
                return f"Erreur : tâche '{task_id}' introuvable."
            age = int(time.time() - bg.started_at)
            return f"Tâche `{bg.id}` ({bg.status}, {age}s) — `{bg.command}`\n---\n{bg.read_tail(int(tail_lines))}"
        if act == "wait":
            return await task_manager.wait_for(task_id, timeout=float(wait_seconds))
        if act == "kill":
            return await task_manager.kill(task_id)
        return f"Erreur : action inconnue '{action}'. Utilise 'list', 'status', 'wait' ou 'kill'."

    return [
        {
            "name": "run_background",
            "description": (
                "Démarre une commande longue ou un serveur (ex: serveur PHP/Python/Node, watcher, scan long) "
                "en arrière-plan sans bloquer le chat. Retourne un `task_id` inspectable via `manage_task`."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Commande à exécuter en arrière-plan."},
                    "cwd": {"type": "string", "description": "Répertoire optionnel."},
                },
                "required": ["command"],
            },
            "handler": run_background,
            "risk_fn": lambda args: assess_command_risk(str(args.get("command", ""))),
        },
        {
            "name": "manage_task",
            "description": (
                "Gère les tâches en arrière-plan : 'list' (lister), 'status' (voir état + logs), "
                "'wait' (attendre jusqu'à N secondes la fin ou les prochains logs sans boucler), 'kill' (arrêter)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "status", "wait", "kill"]},
                    "task_id": {"type": "string", "description": "ID de la tâche (requis pour status/wait/kill)."},
                    "tail_lines": {"type": "integer", "description": "Nombre de dernières lignes de log (défaut: 40)."},
                    "wait_seconds": {"type": "integer", "description": "Secondes max d'attente pour 'wait' (défaut: 20, max: 60)."},
                },
                "required": ["action"],
            },
            "handler": manage_task,
            "risk": "low",
        },
    ]
