#!/usr/bin/env bash
# VexCore — Installateur automatique idempotent pour Ubuntu / Debian / Kali Linux
set -e

INSTALL_DIR="${VEXCORE_DIR:-$HOME/vexcore}"
REPO_URL="https://github.com/nelson-siebi/vexcore.git"
SUDO=""
if [ "$(id -u)" -ne 0 ] && command -v sudo >/dev/null 2>&1; then
  SUDO="sudo"
fi

echo "=========================================="
echo "  Installation / Mise à jour de VexCore"
echo "=========================================="

# 1. Prérequis système (n'installe que ce qui manque vraiment)
echo "[1/5] Vérification des prérequis système (python3, venv, pip, git, curl)..."
MISSING_PKGS=""
for pkg in python3 python3-venv python3-pip git curl; do
  if ! dpkg -s "$pkg" >/dev/null 2>&1; then
    MISSING_PKGS="$MISSING_PKGS $pkg"
  fi
done
if [ -n "$MISSING_PKGS" ]; then
  $SUDO apt-get update -qq
  $SUDO apt-get install -y -qq $MISSING_PKGS
else
  echo "      -> Tous les paquets système sont déjà présents."
fi

# 2. Clonage ou mise à jour sans bloquer sur d'éventuelles modifs locales
if [ -d "$INSTALL_DIR/.git" ]; then
  echo "[2/5] Dépôt déjà présent dans $INSTALL_DIR — mise à jour..."
  git -C "$INSTALL_DIR" pull --ff-only || echo "      -> Modifications locales détectées, code conservé tel quel."
else
  echo "[2/5] Téléchargement de VexCore dans $INSTALL_DIR..."
  git clone "$REPO_URL" "$INSTALL_DIR"
fi

cd "$INSTALL_DIR"

# 3. Environnement virtuel Python (réutilisé s'il est déjà valide)
echo "[3/5] Vérification de l'environnement virtuel Python (.venv)..."
if [ ! -x ".venv/bin/pip" ]; then
  rm -rf .venv
  python3 -m venv .venv
fi
.venv/bin/pip install --upgrade pip -q
.venv/bin/pip install -r requirements.txt -q

# 4. Fichiers de configuration (jamais écrasés s'ils existent déjà)
echo "[4/5] Vérification des fichiers de configuration..."
[ -f config.json ] || cp config.example.json config.json
[ -f mcp_servers.json ] || cp mcp_servers.example.json mcp_servers.json

# 5. Commande globale `vexcore`
echo "[5/5] Installation de la commande globale 'vexcore'..."
$SUDO tee /usr/local/bin/vexcore > /dev/null <<EOF
#!/usr/bin/env bash
DIR="$INSTALL_DIR"
cd "\$DIR"
case "\${1:-web}" in
  cli)
    shift || true
    exec "\$DIR/.venv/bin/python" "\$DIR/main.py" --cli "\$@"
    ;;
  root)
    shift || true
    if [ "\$(id -u)" -eq 0 ]; then
      exec "\$DIR/.venv/bin/python" "\$DIR/main.py" --web --mode smart "\$@"
    else
      exec sudo "\$DIR/.venv/bin/python" "\$DIR/main.py" --web --mode smart "\$@"
    fi
    ;;
  update)
    git -C "\$DIR" pull --ff-only || true
    "\$DIR/.venv/bin/pip" install -r "\$DIR/requirements.txt" -q
    echo "VexCore mis à jour !"
    ;;
  web|*)
    [ "\${1:-}" = "web" ] && shift || true
    exec "\$DIR/.venv/bin/python" "\$DIR/main.py" --web "\$@"
    ;;
esac
EOF
$SUDO chmod +x /usr/local/bin/vexcore

echo ""
echo "=========================================="
echo "  VexCore est prêt !"
echo "=========================================="
echo "  vexcore        -> Interface Web (http://127.0.0.1:8000)"
echo "  vexcore cli    -> Mode Terminal"
echo "  vexcore root   -> Mode Admin système (validation Smart forcée)"
echo "  vexcore update -> Mettre à jour VexCore"
echo ""
