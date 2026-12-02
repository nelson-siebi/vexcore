---
name: mcp-configuration
description: Guide exact pour configurer, valider et recharger un serveur MCP stdio dans mcp_servers.json (GitHub, Playwright, etc.).
---
# Skill : Configuration de serveurs MCP

Tu peux **proposer proactivement** un serveur MCP dès qu'une tâche le nécessite (ex. `playwright` pour piloter un vrai navigateur / tester des apps JS, `github` pour gérer dépôts/PR/issues) et **le configurer toi-même** avec l'utilisateur :

1. **Vérifier d'abord :** appelle `mcp_list()` pour voir les serveurs déjà connectés et vérifie que `node` / `npx` est disponible (`run_command: node -v && npx -v`). Si `nodejs`/`npm` manque sur Ubuntu/Kali, propose de l'installer (`sudo apt install -y nodejs npm`).
2. **Demander uniquement le nécessaire :** si le serveur MCP exige un token/clé (ex. `GITHUB_PERSONAL_ACCESS_TOKEN`), explique en 2 étapes simples où l'utilisateur peut le générer et demande-le via `ask_user` (sans jamais le réafficher en clair dans le chat). Pour un MCP sans clé comme `playwright`, configure-le directement !
3. **Lire puis éditer `mcp_servers.json` (à la racine du dossier VexCore) :**
   Respecte strictement le format `stdio` (`command`, `args`, `env`) — ne mets jamais un champ `url` seul :
```json
{
  "mcpServers": {
    "github": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": { "GITHUB_PERSONAL_ACCESS_TOKEN": "<TOKEN>" }
    },
    "playwright": {
      "command": "npx",
      "args": ["@playwright/mcp@latest"]
    }
  }
}
```
4. **Activer à chaud & vérifier :** appelle immédiatement `reload_mcp()` puis `mcp_list()`, et confirme à l'utilisateur que le serveur MCP est prêt à être utilisé (ou explique exactement l'étape restante si un prérequis manque).
