---
name: sast-code-review
description: Revue de sécurité statique (SAST) sur un codebase local (SQLi, XSS, SSRF, RCE, secrets codés en dur, failles d'authentification et dépendances).
---
# Skill : Code Review Sécurité (SAST)

## 1. Cartographie rapide du projet
- Utilise `find_files` pour repérer les points d'entrée (routes, contrôleurs, auth, DB, Dockerfiles, `.env*`, `package.json`, `requirements.txt`, `composer.json`).
- Ne lis jamais tout le projet aveuglément : cible les surfaces d'attaque avec `grep_search`.

## 2. Recherches prioritaires (`grep_search`)
1. **Secrets & identifiants :** `API_KEY`, `SECRET`, `PASSWORD`, `BEGIN PRIVATE KEY`, `ghp_`, `sk-`, `gsk_`, tokens JWT codés en dur.
2. **Injections (SQLi / Command / Code) :** concaténation dans des requêtes SQL (`SELECT .* \+`, `f"SELECT`, `raw(`), appels shell dangereux (`os.system`, `shell=True`, `eval(`, `exec(`, `child_process.exec`).
3. **XSS / Template Injection :** `innerHTML`, `dangerouslySetInnerHTML`, `|safe`, `v-html`, rendu HTML non échappé.
4. **SSRF & Path Traversal :** requêtes HTTP sur une URL contrôlée par l'utilisateur sans liste blanche, `open(user_path)` / `send_file` sans normalisation.
5. **Auth & Contrôle d'accès :** routes sensibles sans middleware d'auth, comparaison de secrets non constante, cookies sans `HttpOnly` / `Secure` / `SameSite`.

## 3. Vérification & Rapport
- Lis chaque fichier suspect avec `read_file` pour éliminer les faux positifs.
- Restitue un tableau clair : **Sévérité | Fichier & Ligne | Vulnérabilité | Correctif proposé**.
- Propose ensuite d'appliquer les correctifs directement avec `edit_file` (avec rollback automatique via versioning).
