#!/usr/bin/env bash
# AIPlus CLI - script cai dat 1 lenh (Linux / macOS)
# Cach dung sau khi repo da nam tren GitHub cua ban:
#   curl -fsSL https://raw.githubusercontent.com/lamgameproz-sketch/aiplus-cli/main/install.sh | bash
# Hoac tai file nay ve va chay:
#   bash install.sh
#   REPO_URL=https://github.com/USERNAME/aiplus-cli.git bash install.sh
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/lamgameproz-sketch/aiplus-cli.git}"
INSTALL_DIR="${INSTALL_DIR:-$HOME/aiplus-cli}"

command -v git >/dev/null 2>&1 || { echo "[LOI] Khong tim thay 'git'. Hay cai Git truoc." >&2; exit 1; }
PYTHON_BIN="$(command -v python3 || command -v python || true)"
if [ -z "$PYTHON_BIN" ]; then
  echo "[LOI] Khong tim thay Python >= 3.10." >&2; exit 1
fi

if [ -d "$INSTALL_DIR/.git" ]; then
  echo "[AIPlus] Repo da co tai $INSTALL_DIR - dang cap nhat..."
  git -C "$INSTALL_DIR" pull --ff-only
else
  echo "[AIPlus] Dang tai AIPlus CLI tu GitHub: $REPO_URL"
  git clone "$REPO_URL" "$INSTALL_DIR"
fi

echo "[AIPlus] Dang cai dat (pip install -e .)..."
"$PYTHON_BIN" -m pip install --upgrade pip >/dev/null
"$PYTHON_BIN" -m pip install -e "$INSTALL_DIR"

echo ""
echo "[OK] Da cai xong AIPlus CLI!"
"$PYTHON_BIN" -c "import aiplus; print('Phien ban:', aiplus.__version__)"
echo "Buoc tiep theo:"
echo "  1. Dat token HF (Space private):  aiplus auth hf_xxxxxxxxxxxx"
echo "  2. Kiem tra ket noi:               aiplus auth --check"
echo "  3. Mo AIPlus CLI:                  aiplus"
