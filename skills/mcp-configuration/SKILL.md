---
name: mcp-configuration
description: Guide exact pour configurer, valider et recharger un serveur MCP stdio dans mcp_servers.json (GitHub, Playwright, etc.).
---
# Skill : Configuration de serveurs MCP

Pour ajouter ou corriger un serveur MCP dans `mcp_servers.json` :
1. Lis d'abord `mcp_servers.json` avec `read_file`.
2. Respecte strictement le format `stdio` (`command`, `args`, `env`) — ne mets jamais un champ `url` seul :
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
3. Modifie `mcp_servers.json` puis appelle immédiatement `reload_mcp` pour activer les nouveaux outils à chaud.
4. Vérifie le résultat retourné par `reload_mcp` (serveurs connectés vs erreurs éventuelles).
