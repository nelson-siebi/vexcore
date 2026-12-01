"""Background task manager (run_background & manage_task) for servers, watchers, and long commands."""

from __future__ import annotations

import asyncio
import base64
import platform
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.config import ROOT_DIR
from tools.terminal import assess_command_risk

TASKS_LOG_DIR = ROOT_DIR / ".vexcore" / "tasks"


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
    """Spawns, tracks, inspects, and stops background shell tasks."""

    def __init__(self) -> None:
        self.tasks: dict[str, BackgroundTask] = {}
        TASKS_LOG_DIR.mkdir(parents=True, exist_ok=True)

    async def start(self, command: str, cwd: Path) -> BackgroundTask:
        tid = f"bg_{uuid.uuid4().hex[:6]}"
        log_path = TASKS_LOG_DIR / f"{tid}.log"
        log_path.write_text("", encoding="utf-8")

        if platform.system() == "Windows":
            ps_script = "$ProgressPreference = 'SilentlyContinue'\n" + command
            encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
            proc = await asyncio.create_subprocess_exec(
                "powershell",
                "-NoProfile",
                "-NonInteractive",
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
        bg._pump_task = asyncio.create_task(self._pump_output(bg))
        self.tasks[tid] = bg
        return bg

    @staticmethod
    async def _pump_output(bg: BackgroundTask) -> None:
        assert bg.proc.stdout
        with bg.log_path.open("ab") as fh:
            while True:
                chunk = await bg.proc.stdout.read(2048)
                if not chunk:
                    break
                fh.write(chunk)
                fh.flush()
        await bg.proc.wait()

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
    ) -> str:
        act = action.strip().lower()
        if act == "list":
            return task_manager.list_summary()
        if not task_id:
            return "Erreur : `task_id` est requis pour 'status' ou 'kill'."
        if act == "status":
            bg = task_manager.tasks.get(task_id)
            if not bg:
                return f"Erreur : tâche '{task_id}' introuvable."
            return f"Tâche `{bg.id}` ({bg.status}) — `{bg.command}`\n---\n{bg.read_tail(int(tail_lines))}"
        if act == "kill":
            return await task_manager.kill(task_id)
        return f"Erreur : action inconnue '{action}'. Utilise 'list', 'status' ou 'kill'."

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
            "description": "Gère les tâches en arrière-plan : 'list' (lister), 'status' (voir état + logs), 'kill' (arrêter).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["list", "status", "kill"]},
                    "task_id": {"type": "string", "description": "ID de la tâche (requis pour status/kill)."},
                    "tail_lines": {"type": "integer", "description": "Nombre de dernières lignes de log (défaut: 40)."},
                },
                "required": ["action"],
            },
            "handler": manage_task,
            "risk": "low",
        },
    ]
