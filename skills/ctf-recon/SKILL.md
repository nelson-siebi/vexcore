---
name: ctf-recon
description: Méthodologie rapide de reconnaissance réseau/web et résolution de challenges CTF (nmap, ffuf, gobuster, nuclei, forensics, crypto/décodage Python).
---
# Skill : Recon Kali & CTF Solver

## 1. Inventaire & Recon rapide (1 commande combinée)
- Vérifie les outils disponibles sur la machine (`which nmap ffuf gobuster nuclei nikto sqlmap whatweb exiftool strings binwalk gdb`).
- Pour une cible réseau/CTF autorisée :
  - Scan rapide des ports ouverts : `nmap -sC -sV -T4 <cible>` (ou `run_background` si scan complet `-p-`).
  - Recon HTTP : `fetch_url(..., inspect_headers=true, include_links=true)` + `whatweb` / `ffuf` / `gobuster` sur les répertoires communs.

## 2. Forensics, Crypto & Reverse (Python dans `.vexcore/scratch/`)
- Analyse de fichiers : `file`, `strings`, `exiftool`, `binwalk`, `xxd`.
- Décodage / crypto (Base64, Hex, XOR, ROT, JWT, RSA faible) : écris un court script Python dans `.vexcore/scratch/` et exécute-le directement pour vérifier le flag ou le résultat.

## 3. Discipline
- Ne répète jamais un scan identique : exploite chaque piste trouvée (nouveau port, sous-domaine, endpoint caché, commentaire HTML, header) étape par étape jusqu'à la preuve concrète.
