<p align="center">
  <img src="ui/web/assets/vexcore-logo.jpg" alt="VexCore Logo" width="120" style="border-radius: 24px;" />
</p>

<h1 align="center">VexCore</h1>

<p align="center">
  Agent d'ingénierie logicielle et de cybersécurité autonome, open-source, léger et ultra-modulaire.<br/>
  Tourne nativement sur <strong>Windows</strong>, <strong>Ubuntu</strong>, <strong>Debian</strong> et <strong>Kali Linux</strong> (sans Docker ni virtualisation matérielle).
</p>

---

## Architecture Modulaire
- **`prompts/`** — Prompts système en Markdown assemblés automatiquement (`01_identity.md`, `02_methodology.md`, `03_formatting.md`, `04_tools_and_mcp.md`).
- **`rules/`** — Règles persistantes de sécurité et de comportement.
- **`skills/`** — 6 compétences expertes chargées à la demande (`web-security-audit`, `api-pentest`, `sast-code-review`, `ctf-recon`, `system-diagnostic`, `mcp-configuration`).
- **`VEXCORE.md`** — Mémoire persistante optionnelle à la racine de n'importe quel workspace (comme `CLAUDE.md`) pour retenir stack, cibles et conventions du projet.
- **`extensions/`** — Extensions Python auto-découvertes au démarrage (`register_tools(registry)`).
- **Lazy MCP asynchrone (`mcp_servers.json`)** — Les serveurs MCP démarrent en arrière-plan (`<0,1 s` au lancement) avec découverte à la demande (`mcp_list` → `mcp_get_schema` → `mcp_call`) et zéro surcharge de tokens au repos.
- **Web & Audit intégrés (`tools/web.py`)** — Recherche multi-moteurs sans clé API (`search_web` + sonde de domaine) et `fetch_url` avec extraction texte, design (`mode="design"` : CSS, polices, couleurs, structure), source brute (`mode="raw"`), liens et en-têtes HTTP de sécurité (`inspect_headers=true`).
- **`.vexcore/`** — Espace de session isolé (`sessions/` pour la mémoire persistante, `history/` pour le versioning & rollback 1 clic, `scratch/` pour les scripts temporaires, `artifacts/` pour les rapports finaux).

## Double Interface
- **Mode Web temps réel :** `python main.py --web` → `http://127.0.0.1:8000`
  - Streaming temps réel, réflexion & activités groupées en bas, plan d'exécution, choix cliquables, explorateur de Workspace, discussions persistantes, rendu Markdown riche (tableaux, alertes, badges de fichiers cliquables), panneau Historique/Restauration et **Paramètres structurés en 4 onglets** (*Modèles & API* avec presets 1-clic + détection live des modèles, *Sécurité*, *MCP & Outils*, *Skills*).
- **Mode Terminal (CLI) :** `python main.py --cli` (partage les mêmes discussions, versions, skills et outils).

---

## Installation & Lancement

### Windows
```powershell
git clone https://github.com/nelson-siebi/vexcore.git
cd vexcore
pip install -r requirements.txt
copy config.example.json config.json
python main.py --web
```

### Ubuntu / Debian / Kali Linux (Installation 1-ligne)
```bash
sudo apt update && sudo apt install -y curl && curl -fsSL https://raw.githubusercontent.com/nelson-siebi/vexcore/main/install.sh | bash
```
Ensuite, lance simplement : `vexcore` (Web), `vexcore cli` (Terminal), `vexcore root` (Admin système) ou `vexcore update`.  
📖 **Documentation complète (Windows, Ubuntu, Debian, Kali Linux, Colab, MCP, Skills) :** [`DOCUMENTATION.md`](DOCUMENTATION.md) | Guide rapide Linux : [`GUIDE_UBUNTU.md`](GUIDE_UBUNTU.md).

---

## Héberger un modèle non censuré sur Google Colab (GPU T4 gratuit)
1. Importe [`colab/vexcore_colab_t4.ipynb`](colab/vexcore_colab_t4.ipynb) dans Google Colab (**Exécution → GPU T4**).
2. Lance les 2 cellules pour démarrer **Ollama** (`huihui_ai/qwen3-abliterated:14b-v2`, contexte 16k) et le tunnel gratuit `cloudflared`.
3. Colle l'URL `https://....trycloudflare.com/v1` dans **VexCore → ⚙ Paramètres** (`API Key: ollama`).

