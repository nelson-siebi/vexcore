# VexCore

Agent d'ingénierie et de cybersécurité autonome, open-source, léger et ultra-modulaire. Conçu pour tourner nativement sous **Windows** et **Linux (Kali, Ubuntu, Debian)** sans Docker ni virtualisation matérielle.

## Architecture Modulaire
- **`prompts/`** — Prompts système en Markdown assemblés automatiquement (`01_identity.md`, `02_methodology.md`, `03_formatting.md`, `04_tools_and_mcp.md`).
- **`rules/`** — Règles persistantes de sécurité et de comportement.
- **`skills/`** — Compétences expertes chargées à la demande (`SKILL.md`).
- **`extensions/`** — Extensions Python auto-découvertes au démarrage (`register_tools(registry)`).
- **Lazy MCP (`mcp_servers.json`)** — Seuls les noms d'outils MCP sont injectés dans le contexte ; les schémas sont chargés à la demande via `mcp_get_schema` et exécutés via `mcp_call` (3× à 5× plus rapide).
- **`.vexcore/`** — Espace de session isolé (`history/` pour le versioning & rollback 1 clic, `scratch/` pour les scripts temporaires, `artifacts/` pour les rapports finaux).

## Double Interface
- **Mode Terminal (CLI)** : `python main.py --cli`
- **Mode Web temps réel** : `python main.py --web` → `http://127.0.0.1:8000`
  - Streaming mot par mot, réflexion & activités groupées en bas, plan d'exécution, choix cliquables, rendu Markdown riche (tableaux, alertes, badges de fichiers cliquables), upload d'images et panneau Historique/Restauration.

## Installation & Lancement
```bash
pip install -r requirements.txt
cp config.example.json config.json
python main.py --web
```
