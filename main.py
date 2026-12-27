"""Entry point for VexCore (supports --cli and --web modes)."""

from __future__ import annotations

import argparse
import asyncio
import os

import uvicorn

from core.config import ConfigManager
from ui.cli import CLIInterface
from ui.web.server import create_app


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="VexCore — Agent autonome open-source modulaire (CLI + Web + Lazy MCP + Skills)"
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--cli", action="store_true", help="Lancer en mode terminal interactif (défaut)"
    )
    mode_group.add_argument(
        "--web", action="store_true", help="Lancer l'interface Web locale"
    )
    parser.add_argument("--profile", type=str, help="Profil LLM à activer au démarrage")
    parser.add_argument(
        "--mode",
        type=str,
        choices=["smart", "ask_all", "auto"],
        help="Niveau de validation humaine",
    )
    parser.add_argument("--host", type=str, help="Hôte du serveur Web (défaut: 127.0.0.1)")
    parser.add_argument("--port", type=int, help="Port du serveur Web (défaut: 8000)")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = ConfigManager()

    if args.profile:
        config.set_active_profile(args.profile)
    if args.mode:
        config.approval_mode = args.mode

    if args.web:
        web_cfg = config.data.get("web", {})
        env_port = os.environ.get("PORT")
        default_host = "0.0.0.0" if env_port else web_cfg.get("host", "127.0.0.1")
        host = args.host or default_host
        port = args.port or int(env_port or web_cfg.get("port", 8000))
        app = create_app(config)
        print(f"VexCore Web UI disponible sur : http://{host}:{port}")
        uvicorn.run(app, host=host, port=port)
    else:
        cli = CLIInterface(config)
        asyncio.run(cli.run())


if __name__ == "__main__":
    main()
