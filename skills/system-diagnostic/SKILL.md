---
name: system-diagnostic
description: Procédure rapide pour diagnostiquer le matériel, l'OS et les outils installés sur Windows ou Linux en 1 seule commande.
---
# Skill : Diagnostic Système Rapide

Quand l'utilisateur demande un diagnostic de son PC ou la liste des outils installés :
1. Crée un plan court en 3 étapes (`Collecter les infos système`, `Recenser les outils installés`, `Rédiger la synthèse`) avec `update_plan`.
2. Exécute **1 seule commande Python** (`python -c "..."`) via `run_command` pour relever rapidement :
   - OS, CPU, architecture, version Python, disques libres (`shutil.disk_usage`).
   - Présence (`shutil.which`) des outils clés : `python`, `pip`, `git`, `node`, `npm`, `php`, `java`, `docker`, `code`, `curl`, `ssh`, `openssl`, `nmap`.
3. Passe toutes les étapes à `done` puis présente le résultat dans **2 tableaux Markdown propres** (*Matériel & OS* et *Outils installés* avec `✓` / `✗`).
