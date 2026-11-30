"""Modern interactive CLI interface for VexCore powered by Rich."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax

from core.config import ConfigManager
from core.engine import AgentEngine
from core.sessions import SessionManager

console = Console()


def _format_tool_label(name: str, args: dict[str, Any]) -> str:
    if name == "mcp_call" and args.get("server") and args.get("tool"):
        return f"{args['server']} · {args['tool']}"
    if name == "mcp_get_schema" and args.get("server") and args.get("tool"):
        return f"schema · {args['server']}/{args['tool']}"
    if name in {"read_file", "write_file", "edit_file", "delete_file"} and args.get("path"):
        short = str(args["path"]).replace("\\", "/").split("/")[-1]
        return f"{name} · {short}"
    if name == "run_command" and args.get("command"):
        cmd = " ".join(str(args["command"]).split())
        return f"run_command · {cmd[:48] + '…' if len(cmd) > 48 else cmd}"
    return name


class CLIInterface:
    """Runs VexCore directly in the terminal with persistent sessions, choices, versioning, and MCP."""

    def __init__(self, config: ConfigManager) -> None:
        self.config = config
        self.sessions = SessionManager()
        self.current_session: dict[str, Any] | None = None
        self._tool_labels: dict[str, str] = {}
        self.engine = AgentEngine(
            config=config,
            on_event=self._handle_event,
            on_approval=self._handle_approval,
            on_question=self._handle_question,
            on_choices=self._handle_choices,
        )

    async def _handle_event(self, event_type: str, payload: dict[str, Any]) -> None:
        if event_type == "status":
            s = str(payload.get("state", ""))
            if s.startswith("Limite API"):
                console.print(f"[yellow]⏳ {s}[/yellow]")
        elif event_type == "stream_end":
            reasoning = payload.get("reasoning", "")
            text = payload.get("text", "")
            if reasoning:
                preview = reasoning if len(reasoning) <= 800 else reasoning[:800] + "\n…"
                console.print(
                    Panel(preview, title="[dim]💭 Réflexion[/dim]", border_style="dim")
                )
            if text:
                console.print()
                console.print(
                    Panel(
                        Markdown(text),
                        title="[bold cyan]VexCore[/bold cyan]",
                        border_style="cyan",
                    )
                )
        elif event_type == "plan_update":
            steps = payload.get("steps", [])
            icons = {
                "done": "[green]✓[/green]",
                "in_progress": "[yellow]●[/yellow]",
                "pending": "[dim]○[/dim]",
                "failed": "[red]✗[/red]",
            }
            done = sum(1 for s in steps if s.get("status") == "done")
            lines = [f"{icons.get(s['status'], '○')} {s['title']}" for s in steps]
            console.print(
                Panel(
                    "\n".join(lines),
                    title=f"[bold blue]📋 Plan d'exécution ({done}/{len(steps)})[/bold blue]",
                    border_style="blue",
                )
            )
        elif event_type == "assistant_text":
            text = payload.get("text", "")
            if text:
                console.print()
                console.print(
                    Panel(
                        Markdown(text),
                        title="[bold cyan]VexCore[/bold cyan]",
                        border_style="cyan",
                    )
                )
        elif event_type == "focus_update":
            console.print(f"[dim]⟳ {payload.get('focus', '')}[/dim]")
        elif event_type == "tool_call":
            name = payload["name"]
            if name in {"ask_user", "update_plan", "ask_choices", "update_focus"}:
                return
            pretty = _format_tool_label(name, payload.get("arguments", {}))
            self._tool_labels[payload["id"]] = pretty
            args_str = json.dumps(payload["arguments"], indent=2, ensure_ascii=False)
            risk = payload.get("risk", "medium")
            color = {"none": "dim", "low": "green", "medium": "yellow", "high": "red"}.get(
                risk, "yellow"
            )
            console.print(
                Panel(
                    Syntax(args_str, "json", theme="monokai", word_wrap=True),
                    title=f"[bold {color}]⚙ {pretty} (risque: {risk})[/bold {color}]",
                    border_style=color,
                )
            )
        elif event_type == "tool_result":
            name = payload.get("name", "")
            if name in {"ask_user", "update_plan", "ask_choices", "update_focus"}:
                return
            pretty = self._tool_labels.pop(payload.get("id", ""), name)
            out = str(payload.get("output", ""))
            preview = out if len(out) <= 1500 else out[:1500] + "\n...[tronqué à l'affichage]"
            is_err = bool(payload.get("denied") or payload.get("is_error"))
            style = "red" if is_err else "dim"
            icon = "⛔" if payload.get("denied") else ("✗" if payload.get("is_error") else "✓")
            sec = f" · {payload['elapsed_ms'] / 1000:.1f}s" if payload.get("elapsed_ms") else ""
            console.print(
                Panel(
                    preview or "(aucune sortie)",
                    title=f"[{style}]{icon} {pretty}{sec}[/{style}]",
                    border_style=style,
                )
            )
        elif event_type == "error":
            console.print(f"[bold red]Erreur :[/bold red] {payload.get('message')}")
        elif event_type == "mcp_status":
            connected = payload.get("connected", [])
            errors = payload.get("errors", {})
            if connected:
                console.print(f"[green]Lazy MCP connectés :[/green] {', '.join(connected)}")
            for srv, err in errors.items():
                console.print(f"[yellow]MCP '{srv}' en erreur :[/yellow] {err}")

    async def _handle_approval(
        self, tool_name: str, arguments: dict[str, Any], risk: str
    ) -> bool:
        pretty = _format_tool_label(tool_name, arguments)
        prompt = f"\n[bold yellow]Validation requise ({risk})[/bold yellow] pour [bold]{pretty}[/bold]. Approuver ? [O/n] : "
        console.print(prompt, end="")
        ans = await asyncio.to_thread(input)
        return ans.strip().lower() in {"", "o", "oui", "y", "yes"}

    async def _handle_question(self, question: str) -> str:
        console.print(
            Panel(
                Markdown(question),
                title="[bold magenta]✦ VexCore demande ton intervention[/bold magenta]",
                border_style="magenta",
            )
        )
        console.print("[bold magenta]Ta réponse > [/bold magenta]", end="")
        return await asyncio.to_thread(input)

    async def _handle_choices(self, question: str, options: list[str]) -> str:
        lines = [question, ""] + [f"  [bold]{i + 1}.[/bold] {opt}" for i, opt in enumerate(options)]
        console.print(
            Panel(
                "\n".join(lines),
                title="[bold magenta]✦ Choisis une option (numéro ou texte libre)[/bold magenta]",
                border_style="magenta",
            )
        )
        console.print("[bold magenta]Ton choix > [/bold magenta]", end="")
        raw = (await asyncio.to_thread(input)).strip()
        if raw.isdigit():
            idx = int(raw) - 1
            if 0 <= idx < len(options):
                return options[idx]
        return raw

    async def _run_turn_persisted(self, text: str, images: list[str] | None = None) -> None:
        if self.current_session is None:
            self.current_session = self.sessions.create(
                title=self.sessions.auto_title(text or "Image"),
                workspace_dir=str(self.config.workspace_dir),
            )
        self.engine.refresh_llm()
        await self.engine.run_turn(text, images=images)
        self.current_session["messages"] = self.engine.memory.messages
        self.current_session["workspace_dir"] = str(self.config.workspace_dir)
        self.sessions.save(self.current_session)

    async def run(self) -> None:
        await self.engine.initialize()
        prof = self.config.active_profile
        console.print(
            Panel(
                f"[bold cyan]VexCore[/bold cyan] — Mode Terminal\n"
                f"Profil actif : [bold]{self.config.active_profile_name}[/bold] ({prof.get('model')})\n"
                f"Workspace : [bold]{self.config.workspace_dir}[/bold]\n"
                f"Validation : [bold]{self.config.approval_mode}[/bold] | "
                f"Outils : [bold]{len(self.engine.registry.list_tool_names())}[/bold]\n"
                f"Commandes : [dim]/help, /sessions, /new, /workspace, /versions, /profile, /mode, /mcp, /exit[/dim]",
                border_style="bright_blue",
            )
        )

        try:
            while True:
                console.print("\n[bold green]Toi > [/bold green]", end="")
                try:
                    raw = (await asyncio.to_thread(input)).strip()
                except (EOFError, KeyboardInterrupt):
                    break

                if not raw:
                    continue
                if raw.startswith("/"):
                    should_exit = await self._handle_slash(raw)
                    if should_exit:
                        break
                    continue

                await self._run_turn_persisted(raw)
        finally:
            await self.engine.shutdown()
            console.print("\n[dim]Session VexCore fermée.[/dim]")

    async def _handle_slash(self, cmd_line: str) -> bool:
        parts = cmd_line.split(maxsplit=2)
        cmd = parts[0].lower()

        if cmd in {"/exit", "/quit"}:
            return True
        if cmd == "/help":
            console.print(
                "\n[bold]Commandes VexCore CLI :[/bold]\n"
                "  /sessions [num]        Lister ou charger une discussion enregistrée\n"
                "  /new ou /clear         Démarrer une nouvelle discussion\n"
                "  /workspace [chemin]    Afficher ou changer de dossier de travail\n"
                "  /versions              Voir l'historique des versions de fichiers\n"
                "  /restore <id>          Restaurer un fichier à une version précédente\n"
                "  /profile [nom]         Afficher ou changer de profil LLM (groq, groq_qwen, colab...)\n"
                "  /mode [smart|ask_all|auto]  Changer le niveau de validation\n"
                "  /tools                 Lister tous les outils actifs\n"
                "  /mcp                   Recharger mcp_servers.json\n"
                "  /image <chemin> <msg>  Envoyer une image + question au modèle\n"
                "  /exit                  Quitter\n"
            )
        elif cmd == "/sessions":
            items = self.sessions.list_sessions(limit=15)
            if len(parts) == 1:
                if not items:
                    console.print("[dim]Aucune discussion enregistrée.[/dim]")
                else:
                    for i, s in enumerate(items, 1):
                        mark = "*" if self.current_session and s["id"] == self.current_session["id"] else " "
                        console.print(f" {mark} [bold]{i}.[/bold] {s['title']} [dim]({s['message_count']} msg · {s['id']})[/dim]")
                    console.print("[dim]Tape `/sessions <numéro>` pour reprendre une discussion.[/dim]")
            else:
                sel = parts[1]
                target_id = sel
                if sel.isdigit() and 1 <= int(sel) <= len(items):
                    target_id = items[int(sel) - 1]["id"]
                loaded = self.sessions.load(target_id)
                if not loaded:
                    console.print(f"[red]Discussion introuvable : {sel}[/red]")
                else:
                    self.current_session = loaded
                    self.engine.memory.messages = list(loaded.get("messages", []))
                    console.print(f"[green]Discussion chargée : {loaded['title']} ({len(self.engine.memory.messages)} messages en mémoire)[/green]")
        elif cmd in {"/new", "/clear"}:
            self.current_session = None
            self.engine.reset_session()
            console.print("[green]Nouvelle discussion prête.[/green]")
        elif cmd == "/workspace":
            if len(parts) == 1:
                console.print(f"Workspace actif : [bold]{self.config.workspace_dir}[/bold]")
            else:
                path_arg = cmd_line.split(maxsplit=1)[1].strip().strip('"')
                try:
                    new_dir = self.config.set_workspace_dir(path_arg)
                    self.engine.refresh_llm()
                    console.print(f"[green]Workspace basculé sur : {new_dir}[/green]")
                except ValueError as exc:
                    console.print(f"[red]{exc}[/red]")
        elif cmd == "/versions":
            snaps = self.engine.versioning.list_snapshots(limit=10)
            if not snaps:
                console.print("[dim]Aucune version enregistrée.[/dim]")
            else:
                for s in snaps:
                    console.print(f"  [bold]{s['id']}[/bold] | {s['timestamp']} | {s['filename']} ([green]+{s['added']}[/green]/[red]-{s['removed']}[/red])")
        elif cmd == "/restore":
            if len(parts) < 2:
                console.print("[yellow]Usage : /restore <version_id>[/yellow]")
            else:
                console.print(self.engine.versioning.restore(parts[1]))
        elif cmd == "/profile":
            if len(parts) == 1:
                console.print(
                    f"Profil actif : [bold]{self.config.active_profile_name}[/bold]\n"
                    f"Disponibles : {', '.join(self.config.data['profiles'].keys())}"
                )
            else:
                try:
                    prof = self.engine.switch_profile(parts[1])
                    console.print(
                        f"[green]Profil basculé sur {parts[1]} ({prof['model']})[/green]"
                    )
                except KeyError as exc:
                    console.print(f"[red]{exc}[/red]")
        elif cmd == "/mode":
            if len(parts) == 1:
                console.print(f"Mode actuel : [bold]{self.config.approval_mode}[/bold]")
            else:
                try:
                    self.config.approval_mode = parts[1]
                    console.print(f"[green]Mode validation défini sur : {parts[1]}[/green]")
                except ValueError as exc:
                    console.print(f"[red]{exc}[/red]")
        elif cmd == "/tools":
            tools = self.engine.registry.list_tool_names()
            console.print(f"[bold]Outils ({len(tools)}) :[/bold] {', '.join(tools)}")
        elif cmd == "/mcp":
            res = await self.engine.reload_mcp()
            console.print(res)
        elif cmd == "/image":
            if len(parts) < 3:
                console.print("[yellow]Usage : /image <chemin_image> <votre question>[/yellow]")
            else:
                await self._run_turn_persisted(parts[2], images=[parts[1]])
        else:
            console.print(f"[yellow]Commande inconnue : {cmd}. Tape /help.[/yellow]")
        return False
