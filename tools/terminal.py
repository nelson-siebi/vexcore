"""Cross-platform terminal execution tool (PowerShell on Windows, Bash on Linux/macOS)."""

from __future__ import annotations

import asyncio
import base64
import platform
import re
from pathlib import Path
from typing import Any

_HIGH_RISK_PATTERNS = (
    "rm -rf",
    "del /f",
    "rmdir /s",
    "remove-item -recurse",
    "remove-item -r ",
    "format ",
    "mkfs",
    "shutdown",
    "reboot",
    "reg delete",
    "chmod 777",
    "stop-process",
    "kill -9",
    "/dev/tcp/",
    "/dev/udp/",
)

_HIGH_RISK_REGEXES = (
    # Privilege escalation
    re.compile(r"(^|[;&|]\s*)(sudo|su|doas|pkexec)(\s|$)", re.IGNORECASE),
    # rm with separated or combined -r and -f flags (e.g. rm -r -f, rm -fr, rm --recursive)
    re.compile(r"(^|[;&|]\s*)rm\s+.*(-[a-z]*r[a-z]*\s+.*-[a-z]*f|--recursive|--no-preserve-root|-rf|-fr)", re.IGNORECASE),
    # Pipe to shell (curl ... | sh, wget ... | bash, base64 -d | sh)
    re.compile(r"\|\s*(sh|bash|zsh|dash|ksh|pwsh|powershell|python3?|perl|ruby)(\s|$)", re.IGNORECASE),
    # Disk/device overwrite
    re.compile(r"(^|[;&|]\s*)dd\s+.*\bof=", re.IGNORECASE),
    # Reverse shell / netcat exec
    re.compile(r"(^|[;&|]\s*)(nc|ncat|netcat)\b.*\s(-e|-c|--exec)\b", re.IGNORECASE),
    # Encoded / eval shell execution
    re.compile(r"(^|[;&|]\s*)(eval|exec)\s+", re.IGNORECASE),
    re.compile(r"base64\s+(-d|--decode)", re.IGNORECASE),
    re.compile(r"powershell.*-(enc|encodedcommand)\b", re.IGNORECASE),
)

# Patterns indicating state mutation, package installation, file writes, or active network probes
_MUTATING_PATTERNS = (
    "pip install",
    "pip uninstall",
    "pip3 install",
    "npm install",
    "npm i ",
    "npx ",
    "yarn add",
    "pnpm add",
    "apt ",
    "apt-get",
    "winget install",
    "winget uninstall",
    "choco install",
    "cargo install",
    "go install",
    "git clone",
    "git commit",
    "git push",
    "git pull",
    "git reset",
    "git clean",
    "out-file",
    "set-content",
    "add-content",
    "new-item",
    "remove-item",
    "copy-item",
    "move-item",
    "rename-item",
    "clear-content",
    "invoke-restmethod -method post",
    "invoke-webrequest -method post",
    "start-process",
    "systemctl ",
    "service ",
    "netsh ",
    "schtasks",
    "reg add",
    "mkdir ",
    "rmdir ",
    "rm ",
    "del ",
    "erase ",
    "mv ",
    "cp ",
    "touch ",
    "sed -i",
    "tee ",
    "chmod ",
    "chown ",
    "sqlmap",
    "ffuf",
    "gobuster",
    "nikto",
    "hydra",
    "msfconsole",
    "nuclei",
    "masscan",
    ".write_text(",
    ".write_bytes(",
    "shutil.rmtree",
    "os.remove",
    "os.unlink",
    "os.system(",
    "subprocess.",
)

_MUTATING_REGEXES = (
    # Nested shell invocations
    re.compile(r"(^|[;&|]\s*)(sh|bash|zsh)\s+-c\b", re.IGNORECASE),
    # curl/wget writes or non-GET requests
    re.compile(r"(^|[;&|]\s*)(curl|wget)\b.*\s(-[oO]\b|--output\b|-X\s+(POST|PUT|DELETE|PATCH)\b|--data\b|-d\b)", re.IGNORECASE),
    # Python inline file write / exec
    re.compile(r"open\s*\([^)]*['\"][wax+]", re.IGNORECASE),
)

# Strip benign stderr redirections like 2>$null or 2>/dev/null before checking `>` file redirections
_STDERR_REDIRECT_RE = re.compile(r"2>\s*(\$null|/dev/null|&1)", re.IGNORECASE)


def assess_command_risk(command: str) -> str:
    cmd_low = command.strip().lower()
    if any(pat in cmd_low for pat in _HIGH_RISK_PATTERNS):
        return "high"
    if any(rx.search(cmd_low) for rx in _HIGH_RISK_REGEXES):
        return "high"

    if any(pat in cmd_low for pat in _MUTATING_PATTERNS):
        return "medium"
    if any(rx.search(cmd_low) for rx in _MUTATING_REGEXES):
        return "medium"

    # Active nmap scan (anything other than --version / -v / -h) requires approval
    if "nmap" in cmd_low and not any(
        flag in cmd_low for flag in ("nmap --version", "nmap -v", "nmap -h", "which nmap", "where nmap", "where.exe nmap", "get-command nmap", "'nmap'", '"nmap"')
    ):
        return "medium"

    cleaned = _STDERR_REDIRECT_RE.sub("", cmd_low)
    if ">" in cleaned:
        return "medium"

    return "low"


async def run_command(
    command: str,
    cwd: str | None = None,
    timeout: int = 60,
    workspace_dir: Path | None = None,
) -> str:
    work_dir = Path(cwd) if cwd else (workspace_dir or Path.cwd())
    if not work_dir.exists():
        return f"Erreur : le répertoire '{work_dir}' n'existe pas."

    is_windows = platform.system() == "Windows"
    if is_windows:
        # Suppress CLIXML progress noise, unalias curl/wget so real curl.exe works, and encode in UTF-16LE Base64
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
            cwd=str(work_dir),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    else:
        proc = await asyncio.create_subprocess_exec(
            "/bin/bash",
            "-lc",
            command,
            cwd=str(work_dir),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(), timeout=max(5, min(int(timeout), 180))
        )
    except asyncio.TimeoutError:
        proc.kill()
        return f"Erreur : la commande a dépassé le délai de {timeout}s et a été interrompue."

    stdout = stdout_b.decode("utf-8", errors="replace").strip()
    stderr = stderr_b.decode("utf-8", errors="replace").strip()

    parts = [f"Exit code: {proc.returncode}"]
    if stdout:
        parts.append(f"STDOUT:\n{stdout}")
    if stderr:
        parts.append(f"STDERR:\n{stderr}")
    return "\n".join(parts)


def get_terminal_tool_specs(workspace_dir: Path) -> list[dict[str, Any]]:
    async def _exec(command: str, cwd: str | None = None, timeout: int = 60) -> str:
        return await run_command(
            command=command, cwd=cwd, timeout=timeout, workspace_dir=workspace_dir
        )

    return [
        {
            "name": "run_command",
            "description": (
                "Exécute une commande directement dans le shell natif (PowerShell sur Windows, Bash sur Linux/Kali). "
                "IMPORTANT : tu es DÉJÀ dans PowerShell/Bash — n'imbrique JAMAIS `powershell -Command \"...\"` dans `command`. "
                "Écris directement du PowerShell natif ou `python -c \"...\"`."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Commande exacte à exécuter.",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "Répertoire d'exécution optionnel.",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Délai maximal en secondes (défaut: 60).",
                    },
                },
                "required": ["command"],
            },
            "handler": _exec,
            "risk_fn": lambda args: assess_command_risk(str(args.get("command", ""))),
        }
    ]
