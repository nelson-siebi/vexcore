# Documentation Complète — VexCore

Bienvenue dans le manuel complet de **VexCore**, ton copilote autonome open-source dédié au développement, à l'administration système et à l'audit de sécurité.

---

## 1. Vue d'ensemble & Architecture

VexCore fonctionne nativement sous **Windows**, **Ubuntu**, **Debian** et **Kali Linux** — **sans Docker ni virtualisation matérielle**.

```
vexcore/
├── main.py                      # Point d'entrée (--web ou --cli)
├── install.sh                   # Installateur 1-ligne Ubuntu / Debian / Kali
├── config.json                  # Profils API locaux (ignoré par Git)
├── mcp_servers.json             # Serveurs MCP locaux (ignoré par Git)
├── colab/vexcore_colab_t4.ipynb # Notebook 1-clic Google Colab GPU T4
├── prompts/                     # Instructions système modulaires (.md)
├── rules/                       # Règles de sécurité persistantes (.md)
├── skills/                      # Compétences chargées à la demande (SKILL.md)
├── extensions/                  # Plugins Python auto-découverts au démarrage
├── core/                        # Moteur agentique, streaming, sessions, versioning, MCP
├── tools/                       # Terminal, fichiers, recherche rapide, interactions
├── ui/                          # Interface Web (FastAPI/WS) & CLI (Rich)
└── .vexcore/                    # Données locales (sessions/, history/, scratch/, artifacts/)
```

---

## 2. Installation

### Ubuntu / Debian / Kali Linux *(Recommandé — 1 seule commande)*
```bash
sudo apt update && sudo apt install -y curl && curl -fsSL https://raw.githubusercontent.com/nelson-siebi/vexcore/main/install.sh | bash
```
Le script vérifie et installe uniquement les paquets manquants (`python3`, `python3-venv`, `python3-pip`, `git`), crée l'environnement virtuel, initialise la configuration sans écraser l'existant, et crée la commande globale **`vexcore`**.

### Windows
```powershell
git clone https://github.com/nelson-siebi/vexcore.git
cd vexcore
pip install -r requirements.txt
copy config.example.json config.json
python main.py --web
```

---

## 3. Lancement au quotidien

### Sur Ubuntu / Debian / Kali Linux
| Commande | Usage |
| :--- | :--- |
| **`vexcore`** | Lance l'interface Web sur **http://127.0.0.1:8000** |
| **`vexcore cli`** | Lance VexCore directement dans le terminal |
| **`vexcore root`** | Lance l'interface Web avec droits `root` et **mode `Smart` forcé** (administration système / Kali) |
| **`vexcore update`** | Met à jour VexCore depuis GitHub en 1 seconde |

### Sur Windows
```powershell
python main.py --web    # Interface Web (http://127.0.0.1:8000)
python main.py --cli    # Mode Terminal
```

---

## 4. Configurer ton Modèle IA

VexCore est **100 % compatible OpenAI API** : tu peux basculer à tout moment entre un modèle non censuré sur Google Colab, Groq, OpenRouter, DeepSeek ou Ollama local.

### Option A — Modèle non censuré gratuit sur Google Colab (GPU T4 15 Go)
1. Ouvre le notebook en 1 clic :  
   https://colab.research.google.com/github/nelson-siebi/vexcore/blob/main/colab/vexcore_colab_t4.ipynb
2. Vérifie **Exécution → Modifier le type d'exécution → GPU T4**.
3. Lance la **Cellule 1** (~2 min : installe `zstd`, `ollama`, `cloudflared` et télécharge `huihui_ai/qwen3-abliterated:14b-v2`).
4. Lance la **Cellule 2** (~5 sec) et copie l'URL `https://....trycloudflare.com/v1`.
5. Dans **VexCore → ⚙ Paramètres** :
   - **Nom du profil :** `colab`
   - **Base URL :** l'URL copiée *(avec `/v1` à la fin)*
   - **Clé API :** `ollama`
   - **Modèle :** `huihui_ai/qwen3-abliterated:14b-v2`
   - Clique **Enregistrer & Activer**.

### Option B — OpenRouter (Gratuit), Groq, DeepSeek, Mistral ou Ollama local
Dans **⚙ Paramètres → Modèles & API** (interface organisée en **4 onglets** : *Modèles & API*, *Sécurité*, *MCP & Outils*, *Skills*), clique sur un **Preset 1-clic** (`OpenRouter (Gratuit)`, `Groq`, `DeepSeek`, `Colab T4`, `Ollama Local`, `Mistral`), colle ta clé API, puis utilise le bouton **↻ Modèles** pour charger la liste réelle des modèles disponibles directement depuis le fournisseur — sans jamais toucher au code !
En mode Terminal (Ubuntu / Kali), tape simplement **`/add-api`** pour lancer l'assistant interactif d'ajout d'API.

- **OpenRouter (Gratuit) :** `https://openrouter.ai/api/v1` — `meta-llama/llama-3.3-70b-instruct:free` (ou tout modèle `:free`)
- **Groq :** `https://api.groq.com/openai/v1` — `openai/gpt-oss-120b`, `qwen/qwen3.8-27b`
- **DeepSeek API :** `https://api.deepseek.com/v1` — `deepseek-chat` ou `deepseek-reasoner`
- **Mistral :** `https://api.mistral.ai/v1` — `codestral-latest`
- **Ollama local :** `http://127.0.0.1:11434/v1` — `API Key: ollama`

---

## 5. Manuel d'utilisation — Interface Web

- **Workspace actif :** Clique sur **📁 Choisir / Créer un dossier** pour naviguer dans tes disques (`C:\`, `E:\` sous Windows ou `/`, `/home` sous Linux) et sélectionner ou créer le dossier de travail de ton projet.
- **Discussions persistantes :** Toutes tes conversations sont sauvegardées dans `.vexcore/sessions/`. Clique sur une discussion dans la barre latérale pour reprendre exactement là où tu t'étais arrêté (mémoire IA incluse), ou survole-la pour la renommer (`✏`) ou la supprimer (`🗑`).
- **Activité & Réflexion en direct :** En bas du chat, un bloc discret affiche `Thinking...` / `Working : ...` avec un chrono. Clique dessus à tout moment pour consulter le détail complet (réflexion, commandes exécutées, sorties).
- **Modes de validation (`⚙ Paramètres`) :**
  - **`Smart` (Recommandé) :** exécute les diagnostics en lecture seule automatiquement, demande ton accord (**Approuver / Refuser**) avant toute écriture, installation ou commande sensible.
  - **`Tout valider` :** demande confirmation avant chaque outil.
  - **`Automatique` :** exécution sans interruption *(à éviter en mode `root`)*.
- **Versioning & Rollback 1 clic (`🕒 Historique des versions`) :** chaque fichier créé, modifié ou supprimé par VexCore est sauvegardé automatiquement dans `.vexcore/history/` avec son diff (`+ / -`) et un bouton **Restaurer**.
- **Images :** clique sur **📷 Image** dans la barre de saisie pour envoyer des captures d'écran à un modèle compatible vision.

---

## 6. Manuel d'utilisation — Mode Terminal (CLI)

Lance `vexcore cli` (Linux) ou `python main.py --cli` (Windows). Commandes slash disponibles :

| Commande | Description |
| :--- | :--- |
| `/settings` (ou `/menu`) | Menu interactif complet (changer de modèle par numéro, ajouter une API avec détection live des modèles, sécurité, workspace, MCP) |
| `/add-api` | Assistant rapide pour ajouter/activer OpenRouter (Gratuit), Groq, Colab, DeepSeek, Mistral ou une API custom |
| `/profile [nom\|num]` | Changer de modèle IA par numéro ou par nom (`colab`, `deepseek`, `groq`, `openrouter`...) |
| `/sessions [num]` | Lister ou reprendre une discussion enregistrée (partagée avec le Web) |
| `/new` ou `/clear` | Démarrer une nouvelle discussion |
| `/workspace [chemin]` | Afficher ou changer de dossier de travail |
| `/tasks [kill <id>]` | Lister ou arrêter les tâches en arrière-plan (serveurs, scans longs) |
| `/skills` | Lister les Skills disponibles dans `skills/` |
| `/status` | Afficher l'état complet (modèle actif, workspace, MCP, tâches) |
| `/versions` | Voir l'historique des versions de fichiers |
| `/restore <id>` | Restaurer un fichier à une version précédente |
| `/mode [smart\|ask_all\|auto]` | Changer le niveau de validation |
| `/mcp` | Recharger `mcp_servers.json` à chaud |
| `/image <chemin> <msg>` | Envoyer une image + question |
| `/exit` | Quitter |

### Outils autonomes intégrés
VexCore dispose désormais de **24 outils natifs** :
- **Code & Fichiers :** `read_file`, `write_file`, `edit_file`, `delete_file`, `list_dir`, `find_files`, `grep_search`, `list_versions`, `restore_version`.
- **Terminal & Tâches de fond :** `run_command`, `run_background`, `manage_task`.
- **Web & Audit :** `search_web` (recherche multi-moteurs sans clé API + sonde de domaine directe), `fetch_url` (lecture texte/docs API/JSON, analyse design `mode="design"`, code source `mode="raw"`, extraction de liens `include_links=true` et audit d'en-têtes HTTP de sécurité `inspect_headers=true`).
- **Multi-agent & Interaction :** `invoke_subagent` (sous-agent isolé), `update_focus`, `update_plan`, `ask_choices`, `ask_user`.
- **MCP asynchrone à la demande :** `mcp_list`, `mcp_get_schema`, `mcp_call`, `reload_mcp` (démarrage en arrière-plan `<0,1 s`, sans bloquer le chat).

---

## 7. Utilisation sur Kali Linux & Administration Système

Sur **Kali Linux**, VexCore détecte automatiquement `/bin/bash` et peut piloter tous tes outils CLI/API (`nmap`, `ffuf`, `gobuster`, `nikto`, `sqlmap`, `curl`, `mitmproxy`, **OWASP ZAP API**, **Burp Suite Pro API**, `lsblk`, `parted`, `useradd`, `ufw`, `systemd`...).

- Pour les tâches nécessitant les droits `root` (gestion d'utilisateurs, disques, pare-feu, scans avancés), lance **`vexcore root`**.
- **Règle de sécurité :** en mode `root`, garde **toujours** la validation sur **`Smart`** pour relire et approuver chaque commande critique avant exécution.

---

## 8. Personnaliser et Étendre VexCore (Open-Source)

### Modifier le comportement (`prompts/` & `rules/`)
Édite directement les fichiers Markdown dans `prompts/` (`01_identity.md` à `04_tools_and_mcp.md`) et `rules/security.md` — ils sont rechargés dynamiquement à chaque tour, sans redémarrer VexCore.

### Ajouter un Skill (`skills/<nom>/SKILL.md`) & Mémoire projet (`VEXCORE.md`)
VexCore embarque **6 Skills natifs** (`web-security-audit`, `api-pentest`, `sast-code-review`, `ctf-recon`, `system-diagnostic`, `mcp-configuration`). Tu peux aussi déposer un fichier **`VEXCORE.md`** à la racine de ton workspace pour injecter automatiquement le contexte permanent de ton projet.
Pour ajouter un nouveau Skill, crée un dossier `skills/mon-skill/SKILL.md` avec un en-tête YAML :
```markdown
---
name: mon-skill
description: Quand utiliser cette procédure experte.
---
# Procédure
1. Étape 1...
```
VexCore indexe automatiquement tous les Skills et lit leur `SKILL.md` uniquement quand le sujet est pertinent.

### Connecter un serveur MCP (`mcp_servers.json`)
VexCore utilise une **découverte MCP 100 % à la demande** (`mcp_list` → `mcp_get_schema` → `mcp_call`) : zéro surcharge de tokens au repos !
Exemple pour GitHub ou Playwright (pilotage navigateur) :
```json
{
  "mcpServers": {
    "github": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": { "GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_..." }
    },
    "playwright": {
      "command": "npx",
      "args": ["@playwright/mcp@latest"]
    }
  }
}
```
Ensuite, clique **↻ Recharger MCP** dans **⚙ Paramètres** (ou tape `/mcp` en CLI).

### Ajouter une Extension Python (`extensions/`)
Dépose un fichier `extensions/mon_outil.py` exposant `register_tools(registry)` (voir `extensions/system_info_ext.py` comme modèle) : il est chargé automatiquement au démarrage.

---

## 9. Dépannage rapide

- **Le port `8000` est déjà utilisé :** lance sur un autre port avec `vexcore --port 8080` (ou `python main.py --web --port 8080`).
- **Colab s'est déconnecté après quelques heures :** relance les 2 cellules du notebook Colab et colle la nouvelle URL `trycloudflare.com/v1` dans **⚙ Paramètres**.
- **Erreur `429` sur Groq gratuit :** VexCore attend et relance automatiquement ; pour zéro limite de requêtes, bascule sur ton profil **Colab T4** ou **`Groq (Qwen 3.8 27B)`**.
