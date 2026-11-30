---
name: web-security-audit
description: Méthodologie structurée d'audit de sécurité web autorisé (vérification d'autorisation, reconnaissance passive, en-têtes HTTP, rapport structuré).
---
# Skill : Audit de Sécurité Web Autorisé

1. **Périmètre & Autorisation :** Vérifie d'abord avec `ask_user` que l'utilisateur est bien propriétaire ou explicitement autorisé sur la cible si elle est externe (inutile pour `localhost` / `127.0.0.1`).
2. **Reconnaissance passive rapide :** Vérifie les en-têtes de sécurité HTTP (`Strict-Transport-Security`, `Content-Security-Policy`, `X-Frame-Options`, `X-Content-Type-Options`), le certificat TLS, `robots.txt` et les technologies exposées en 1 script Python propre.
3. **Rapport clair :** Présente les constats sous forme de tableau (*Vérification | Statut | Gravité | Recommandation*) et enregistre le rapport complet dans `.vexcore/artifacts/` si demandé.
