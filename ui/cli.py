"""Modern interactive CLI interface for VexCore powered by Rich."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.syntax import Syntax

from core.config import ConfigManager
from core.engine import AgentEngine
from core.prompts import discover_skills
from core.sessions import SessionManager

console = Console()

PROVIDER_PRESETS: list[tuple[str, str, str, str, str]] = [
    ("openrouter_free", "OpenRouter (Gratuit)", "https://openrouter.ai/api/v1", "meta-llama/llama-3.3-70b-instruct:free", ""),
    ("groq", "Groq Cloud (GPT-OSS 120B)", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", ""),
    ("colab", "Colab T4 (Qwen3 14B)", "https://VOTRE-TUNNEL.trycloudflare.com/v1", "huihui_ai/qwen3-abliterated:14b-v2", "ollama"),
    ("deepseek", "DeepSeek API", "https://api.deepseek.com/v1", "deepseek-chat", ""),
    ("ollama_local", "Ollama Local", "http://127.0.0.1:11434/v1", "qwen2.5-coder:7b", "ollama"),
    ("mistral", "Mistral / Codestral", "https://api.mistral.ai/v1", "codestral-latest", ""),
]


def _format_tool_label(name: str, args: dict[str, Any]) -> str:
    if name == "mcp_call" and args.get("server") and args.get("tool"):
        return f"{args['server']} · {args['tool']}"
    if name == "mcp_get_schema" and args.get("server") and args.get("tool"):
        return f"schema · {args['server']}/{args['tool']}"
    if name in {"read_file", "write_file", "edit_file", "delete_file"} and args.get("path"):
        short = str(args["path"]).replace("\\", "/").split("/")[-1]
        return f"{name} · {short}"
    if name in {"run_command", "run_background"} and args.get("command"):
        cmd = " ".join(str(args["command"]).split())
        return f"{name} · {cmd[:48] + '…' if len(cmd) > 48 else cmd}"
    if name == "search_web" and args.get("query"):
        return f"search_web · {str(args['query'])[:42]}"
    if name == "fetch_url" and args.get("url"):
        return f"fetch_url · {str(args['url'])[:46]}"
    if name == "invoke_subagent" and args.get("role"):
        return f"subagent · {args['role']}"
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
                f"[bold cyan]VexCore[/bold cyan] — Mode Terminal (Windows / Ubuntu / Kali)\n"
                f"Profil actif : [bold]{self.config.active_profile_name}[/bold] ({prof.get('model')})\n"
                f"Workspace : [bold]{self.config.workspace_dir}[/bold]\n"
                f"Validation : [bold]{self.config.approval_mode}[/bold] | "
                f"Outils : [bold]{len(self.engine.registry.list_tool_names())}[/bold] | "
                f"Skills : [bold]{len(discover_skills())}[/bold]\n"
                f"Astuce : tape [bold yellow]/settings[/bold yellow] (ou [bold yellow]/menu[/bold yellow]) pour configurer tes modèles IA facilement, ou [dim]/help[/dim].",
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
                "  /settings (ou /menu)   Menu interactif complet (modèles IA, clés API, mode sécurité, workspace, MCP)\n"
                "  /add-api               Assistant rapide pour ajouter une API (OpenRouter Gratuit, Groq, Colab, DeepSeek...)\n"
                "  /profile [nom|num]     Afficher ou changer de profil LLM (sélection par numéro)\n"
                "  /sessions [num]        Lister ou charger une discussion enregistrée\n"
                "  /new ou /clear         Démarrer une nouvelle discussion\n"
                "  /workspace [chemin]    Afficher ou changer de dossier de travail\n"
                "  /tasks [kill <id>]     Lister ou arrêter les tâches en arrière-plan\n"
                "  /skills                Lister les Skills disponibles dans skills/\n"
                "  /status                Afficher l'état complet (modèle, workspace, tokens, MCP, tâches)\n"
                "  /usage                 Afficher la consommation de tokens de la session\n"
                "  /compact               Compacter manuellement l'historique de conversation\n"
                "  /scope                 Afficher le périmètre autorisé (Rules of Engagement)\n"
                "  /findings [engagement] Lister les constats de sécurité enregistrés\n"
                "  /audit [N]             Afficher les N dernières actions du journal d'audit\n"
                "  /versions              Voir l'historique des versions de fichiers\n"
                "  /restore <id>          Restaurer un fichier à une version précédente\n"
                "  /mode [smart|ask_all|auto]  Changer le niveau de validation\n"
                "  /tools                 Lister tous les outils actifs\n"
                "  /mcp                   Recharger mcp_servers.json\n"
                "  /image <chemin> <msg>  Envoyer une image + question au modèle\n"
                "  /exit                  Quitter\n"
            )
        elif cmd in {"/settings", "/config", "/menu"}:
            await self._menu_settings()
        elif cmd == "/add-api":
            await self._wizard_add_api()
        elif cmd == "/tasks":
            if len(parts) >= 3 and parts[1].lower() == "kill":
                console.print(await self.engine.tasks.kill(parts[2]))
            else:
                console.print(self.engine.tasks.list_summary())
        elif cmd == "/skills":
            skills = discover_skills()
            if not skills:
                console.print("[dim]Aucun skill installé dans skills/.[/dim]")
            else:
                for s in skills:
                    console.print(f"  [bold cyan]{s['name']}[/bold cyan] — {s['description']}")
        elif cmd == "/usage":
            u = self.engine.session_usage
            console.print(
                f"[bold cyan]Tokens session :[/bold cyan] total=[bold]{u['total_tokens']}[/bold] "
                f"(prompt={u['prompt_tokens']}, completion={u['completion_tokens']}) | "
                f"mémoire={self.engine.memory.estimate_chars()} chars / {self.config.active_context_chars}"
            )
        elif cmd == "/compact":
            old_msgs, split_idx = self.engine.memory.get_compaction_slice(keep_recent=6)
            if not old_msgs:
                console.print("[dim]Mémoire trop courte pour être compactée.[/dim]")
            else:
                ok = await self.engine.maybe_compact_memory()
                if not ok:
                    console.print("[dim]Mémoire sous le seuil d'auto-compaction (rien à compacter).[/dim]")
                else:
                    console.print(f"[green]✓ Mémoire compactée ({len(self.engine.memory.messages)} messages restants).[/green]")
        elif cmd == "/scope":
            console.print(json.dumps(self.engine.scope.data, indent=2, ensure_ascii=False))
        elif cmd == "/findings":
            eng = parts[1] if len(parts) > 1 else self.engine.scope.data.get("engagement", "default")
            items = self.engine.findings.list_findings(eng)
            if not items:
                console.print(f"[dim]Aucun constat pour l'engagement '{eng}'.[/dim]")
            else:
                for it in items:
                    console.print(f"  [bold]{it['id']}[/bold] [{it['severity']}] {it['title']} — [dim]{it['asset']}[/dim]")
        elif cmd == "/audit":
            n = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 15
            ap = self.engine.policy.audit_path
            if not ap.exists():
                console.print("[dim]Aucune entrée dans le journal d'audit.[/dim]")
            else:
                lines = ap.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
                for ln in lines:
                    try:
                        rec = json.loads(ln)
                        console.print(
                            f"  [dim]{rec.get('ts', '')}[/dim] [bold]{rec.get('tool')}[/bold] "
                            f"({rec.get('risk')}) -> {rec.get('decision')} [{rec.get('elapsed_ms', 0)}ms]"
                        )
                    except Exception:
                        continue
        elif cmd == "/status":
            prof = self.config.active_profile
            mcps = ", ".join(self.engine.mcp.connections.keys()) or "aucun"
            u = self.engine.session_usage
            fb = ", ".join(self.config.fallback_profiles) or "aucun"
            console.print(
                Panel(
                    f"Profil : [bold]{self.config.active_profile_name}[/bold] ({prof.get('model')}) | Fallback : [dim]{fb}[/dim]\n"
                    f"URL    : [dim]{prof.get('base_url')}[/dim]\n"
                    f"Workspace : [bold]{self.config.workspace_dir}[/bold]\n"
                    f"Validation : [bold]{self.config.approval_mode}[/bold] | Tokens session : [bold]{u['total_tokens']}[/bold]\n"
                    f"MCP connectés : [bold]{mcps}[/bold] | Tâches : [bold]{len(self.engine.tasks.tasks)}[/bold] | PTY : [bold]{len(self.engine.pty.sessions)}[/bold]",
                    title="[bold]État VexCore[/bold]",
                    border_style="cyan",
                )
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
                await self._pick_profile_interactive()
            else:
                target = parts[1]
                names = list(self.config.data["profiles"].keys())
                if target.isdigit() and 1 <= int(target) <= len(names):
                    target = names[int(target) - 1]
                try:
                    prof = self.engine.switch_profile(target)
                    console.print(
                        f"[green]✓ Profil basculé sur {target} ({prof['model']})[/green]"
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

    async def _pick_profile_interactive(self) -> None:
        profiles = self.config.data.get("profiles", {})
        names = list(profiles.keys())
        console.print("\n[bold cyan]Modèles / Profils IA configurés :[/bold cyan]")
        for i, name in enumerate(names, 1):
            p = profiles[name]
            mark = "[green]●[/green]" if name == self.config.active_profile_name else " "
            console.print(
                f" {mark} [bold]{i}.[/bold] [bold]{name}[/bold] — {p.get('model')} [dim]({p.get('base_url')})[/dim]"
            )
        console.print("Numéro du profil à activer (Entrée pour annuler) > ", end="")
        raw = (await asyncio.to_thread(input)).strip()
        if not raw:
            return
        target = names[int(raw) - 1] if raw.isdigit() and 1 <= int(raw) <= len(names) else raw
        try:
            prof = self.engine.switch_profile(target)
            console.print(f"[green]✓ Profil activé : {target} ({prof['model']})[/green]")
        except KeyError as exc:
            console.print(f"[red]{exc}[/red]")

    async def _menu_settings(self) -> None:
        while True:
            prof = self.config.active_profile
            console.print(
                Panel(
                    f"[bold]1.[/bold] Changer de modèle IA actif [dim](actuel : {self.config.active_profile_name} · {prof.get('model')})[/dim]\n"
                    f"[bold]2.[/bold] Ajouter / Modifier une API IA [dim](OpenRouter Gratuit, Groq, Colab T4, DeepSeek, Ollama...)[/dim]\n"
                    f"[bold]3.[/bold] Mode de validation sécurité [dim](actuel : {self.config.approval_mode})[/dim]\n"
                    f"[bold]4.[/bold] Changer le dossier Workspace [dim](actuel : {self.config.workspace_dir})[/dim]\n"
                    f"[bold]5.[/bold] Voir l'état complet (MCP, Skills, Tâches)\n"
                    f"[bold]6.[/bold] Recharger les serveurs MCP\n"
                    f"[bold]0.[/bold] Retour au chat",
                    title="[bold cyan]⚙ Paramètres VexCore[/bold cyan]",
                    border_style="cyan",
                )
            )
            console.print("Choix [0] > ", end="")
            choice = (await asyncio.to_thread(input)).strip() or "0"
            if choice == "0":
                return
            elif choice == "1":
                await self._pick_profile_interactive()
            elif choice == "2":
                await self._wizard_add_api()
            elif choice == "3":
                console.print("\n  [bold]1.[/bold] smart (Recommandé : lecture auto, écriture/commandes sensibles demandent accord)")
                console.print("  [bold]2.[/bold] ask_all (Demande accord avant chaque outil)")
                console.print("  [bold]3.[/bold] auto (Tout exécuter sans demander)")
                console.print("Choix [1] > ", end="")
                m_raw = (await asyncio.to_thread(input)).strip() or "1"
                mode_map = {"1": "smart", "2": "ask_all", "3": "auto"}
                mode = mode_map.get(m_raw, m_raw)
                try:
                    self.config.approval_mode = mode
                    console.print(f"[green]✓ Mode validation défini sur : {mode}[/green]")
                except ValueError as exc:
                    console.print(f"[red]{exc}[/red]")
            elif choice == "4":
                console.print(f"Nouveau chemin Workspace [{self.config.workspace_dir}] > ", end="")
                new_ws = (await asyncio.to_thread(input)).strip().strip('"')
                if new_ws:
                    try:
                        p = self.config.set_workspace_dir(new_ws)
                        self.engine.refresh_llm()
                        console.print(f"[green]✓ Workspace : {p}[/green]")
                    except ValueError as exc:
                        console.print(f"[red]{exc}[/red]")
            elif choice == "5":
                await self._handle_slash("/status")
            elif choice == "6":
                console.print(await self.engine.reload_mcp())
            else:
                console.print("[yellow]Choix invalide.[/yellow]")

    async def _wizard_add_api(self) -> None:
        console.print("\n[bold cyan]Assistant d'ajout / modification d'API LLM :[/bold cyan]")
        for i, (pid, label, url, model, _) in enumerate(PROVIDER_PRESETS, 1):
            console.print(f"  [bold]{i}.[/bold] {label} [dim]({model})[/dim]")
        console.print(f"  [bold]{len(PROVIDER_PRESETS) + 1}.[/bold] Personnalisé (n'importe quelle API compatible OpenAI)")
        console.print("Choix [1] > ", end="")
        raw_choice = (await asyncio.to_thread(input)).strip() or "1"

        if raw_choice.isdigit() and 1 <= int(raw_choice) <= len(PROVIDER_PRESETS):
            pid, label, default_url, default_model, default_key = PROVIDER_PRESETS[int(raw_choice) - 1]
        else:
            pid, label, default_url, default_model, default_key = "custom", "API Custom", "https://", "", ""

        console.print(f"Nom du profil [{pid}] > ", end="")
        name = (await asyncio.to_thread(input)).strip() or pid
        console.print(f"Base URL [{default_url}] > ", end="")
        base_url = (await asyncio.to_thread(input)).strip() or default_url
        if "trycloudflare.com" in base_url and not base_url.rstrip("/").endswith("/v1"):
            base_url = base_url.rstrip("/") + "/v1"
        key_hint = default_key or "obligatoire"
        console.print(f"Clé API [{key_hint}] > ", end="")
        api_key = (await asyncio.to_thread(input)).strip() or default_key or "none"

        # Optional live model discovery from provider /models endpoint
        detected_models: list[str] = []
        try:
            headers = {"Authorization": f"Bearer {api_key}"} if api_key and api_key != "none" else {}
            async with httpx.AsyncClient(timeout=8.0) as client:
                r = await client.get(f"{base_url.rstrip('/')}/models", headers=headers)
                if r.status_code == 200:
                    data = r.json().get("data", [])
                    detected_models = [str(m.get("id")) for m in data if isinstance(m, dict) and m.get("id")]
        except Exception:
            detected_models = []

        if detected_models:
            free_first = [m for m in detected_models if ":free" in m]
            sample = (free_first[:10] if free_first else detected_models[:10])
            console.print(f"\n[green]✓ {len(detected_models)} modèle(s) détecté(s) sur cette API :[/green]")
            for idx, m_id in enumerate(sample, 1):
                console.print(f"  [bold]{idx}.[/bold] {m_id}")
            console.print(f"Modèle (numéro ou nom) [{default_model}] > ", end="")
            raw_m = (await asyncio.to_thread(input)).strip()
            if raw_m.isdigit() and 1 <= int(raw_m) <= len(sample):
                model = sample[int(raw_m) - 1]
            else:
                model = raw_m or default_model
        else:
            console.print(f"Modèle [{default_model}] > ", end="")
            model = (await asyncio.to_thread(input)).strip() or default_model

        self.config.upsert_profile(
            name,
            {
                "label": f"{label} ({model})",
                "base_url": base_url,
                "api_key": api_key,
                "model": model,
                "temperature": 0.2,
                "supports_vision": False,
                "fallback_tool_parsing": True,
            },
        )
        self.engine.switch_profile(name)
        console.print(f"[green]✓ Profil '{name}' enregistré et activé ({model}) ![/green]")
