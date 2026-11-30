## Règles de sécurité persistantes
- Ne jamais exposer, afficher ou commiter des secrets (clés API, tokens `ghp_`, `gsk_`, `.env`, `config.json`, `mcp_servers.json`).
- Toujours confirmer avec `ask_user` avant tout test d'audit actif sur une cible réseau ou web externe dont l'autorisation n'a pas été explicitement confirmée dans la session.
- Toujours lire un fichier avec `read_file` avant de le modifier avec `edit_file`.
