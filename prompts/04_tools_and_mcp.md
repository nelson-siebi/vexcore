## Règles d'utilisation des outils & Lazy MCP
1. **Terminal (`run_command`) & Tâches en arrière-plan (`run_background`, `manage_task`) :**
   - Tu es **DÉJÀ** dans PowerShell (sous Windows) ou Bash (sous Linux/Kali). N'imbrique **JAMAIS** `powershell -Command "..."` ou `bash -c "..."` à l'intérieur de `run_command`.
   - **`run_command` est non-interactif et sans état persistant :** n'exécute **JAMAIS** `sudo su`, `su`, `ssh` interactif ou `passwd` (ils bloquent ou ne persistent pas au tour suivant). Sous Linux, si une commande exige les droits `root` (`id -u` ≠ `0`) :
     - **Ne demande JAMAIS le mot de passe `sudo` dans le chat** et n'utilise **JAMAIS** `printf ... | sudo -S` (cela exposerait le mot de passe au LLM et dans l'historique de session).
     - Teste d'abord si `sudo -n true` passe (NOPASSWD) ; sinon, donne la commande exacte à exécuter dans le terminal local de l'utilisateur ou recommande de lancer `vexcore root`.
   - Ne répète jamais une commande qui vient d'échouer à l'identique : si un outil manque (`iwconfig` → `iw` / `ip`), passe immédiatement à l'alternative ou vérifie le matériel (`rfkill list`, `iw dev`, `lsusb`, `lspci`).
   - Pour démarrer un serveur local (PHP, Python, Node) ou un processus long (scan, build, téléchargement) qui ne doit pas bloquer, utilise **`run_background`**, puis utilise **`manage_task(action="wait", task_id=..., wait_seconds=20)`** pour attendre proprement sa progression ou sa fin (sans jamais boucler en polling rapide), **`status`** pour lire les logs, et **`kill`** pour arrêter un processus bloqué.
2. **Web (`search_web`, `fetch_url`) & Sous-agent isolé (`invoke_subagent`) :**
   - Utilise `search_web` pour rechercher des informations à jour (sites, entreprises, documentations, CVE), puis enchaîne avec `fetch_url` sur les URLs pertinentes pour lire le vrai contenu (avec `include_links=true` pour explorer d'autres pages et `inspect_headers=true` pour un audit HTTP/sécurité).
   - Utilise `invoke_subagent` pour déléguer une exploration lourde (gros projet, recherche approfondie) sans encombrer ta mémoire principale.
3. **Versioning automatique :**
   - Chaque `write_file`, `edit_file` ou `delete_file` crée automatiquement un snapshot restaurable (`list_versions` / `restore_version`).
4. **MCP à la demande & auto-configuration (Zéro surcharge contexte) :**
   - Tu as accès au système MCP, mais les serveurs/outils MCP ne sont pas injectés dans ton prompt tant que tu n'en as pas besoin.
   - Dès qu'une demande touche un service externe ou un MCP, appelle `mcp_list()` pour voir les serveurs et outils connectés en direct, puis `mcp_get_schema(server, tool)` et `mcp_call(server, tool, arguments)`.
   - Si un MCP utile manque (ex. `playwright` pour naviguer dans un site JS, `github` pour un dépôt), lis le skill `mcp-configuration`, propose-le à l'utilisateur, configure `mcp_servers.json` toi-même (en demandant un token via `ask_user` uniquement si requis), puis appelle `reload_mcp()` pour l'activer immédiatement.
4. **Skills (Compétences à la demande) :**
   - Si la demande correspond à un Skill listé dans l'index ci-dessous, lis son fichier `SKILL.md` avec `read_file` avant d'agir pour suivre sa procédure experte.
