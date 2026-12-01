# Manuel VexCore — Ubuntu / Debian / Kali Linux

Ce guide part d'un **Ubuntu tout neuf (vide)** et installe tout en une seule commande.

---

## 1. Installation automatique (1 seule commande)

Ouvre un terminal sur Ubuntu et colle :
```bash
sudo apt update && sudo apt install -y curl && curl -fsSL https://raw.githubusercontent.com/nelson-siebi/vexcore/main/install.sh | bash
```

Ce script s'occupe de tout automatiquement :
- Installe `python3`, `python3-venv`, `python3-pip`, `git`.
- Télécharge VexCore dans `~/vexcore`.
- Crée l'environnement virtuel et installe les dépendances.
- Génère `config.json` et `mcp_servers.json`.
- Crée la commande raccourcie globale **`vexcore`**.

---

## 2. Commandes du quotidien (ultra-courtes)

Depuis n'importe quel dossier de ton terminal :

| Commande | Action |
| :--- | :--- |
| **`vexcore`** | Lance l'interface Web sur **http://127.0.0.1:8000** |
| **`vexcore cli`** | Lance VexCore directement dans le terminal (avec `/add-api`, `/tasks`, `/skills`, `/sessions`) |
| **`vexcore root`** | Lance l'interface Web avec droits `root` (pour partitionnement, création d'utilisateurs, admin système) — **validation `Smart` forcée** pour ta sécurité |
| **`vexcore update`** | Met à jour VexCore depuis GitHub en 1 commande |

---

## 3. Brancher ton IA non censurée sur Google Colab (2 clics)

1. Ouvre le notebook prêt à l'emploi :  
   https://colab.research.google.com/github/nelson-siebi/vexcore/blob/main/colab/vexcore_colab_t4.ipynb
2. Vérifie **Exécution → Modifier le type d'exécution → GPU T4**.
3. Lance la **Cellule 1** (~2 min), puis la **Cellule 2** (~5 sec).
4. Copie l'URL affichée (`https://....trycloudflare.com/v1`).
5. Ouvre **http://127.0.0.1:8000 → ⚙ Paramètres**, sélectionne le profil `colab`, colle l'URL et clique **Enregistrer & Activer**.

---

## 4. Bonnes pratiques de sécurité
- Pour les tâches d'administration système (`vexcore root`), **garde toujours le mode de validation sur `Smart`** : VexCore vérifie ton système seul, mais te demandera toujours d'approuver explicitement avant toute commande critique (`mkfs`, `parted`, `rm -rf`, `useradd`…).
- Ne partage jamais tes fichiers `config.json` et `mcp_servers.json` (ils sont déjà ignorés par `.gitignore`).
