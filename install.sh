#!/bin/bash
# Installation de l'Analyseur d'échecs (Linux Mint / Ubuntu), dans le dossier personnel :
#
#   curl -fsSL https://raw.githubusercontent.com/vtflosa/chess-analyser/main/install.sh -o /tmp/install-chess-analyzer.sh && bash /tmp/install-chess-analyzer.sh
#
# Relancer ce script répare ou réinstalle le programme sans toucher aux parties ni aux
# réglages. Ensuite, les mises à jour sont automatiques (src/chess_analyzer/update.py).
# Option : --no-desktop (pas de raccourci sur le Bureau).
set -euo pipefail

REPO="vtflosa/chess-analyser"
BRANCH="main"
# Réservé aux tests de bout en bout : adresse d'un faux GitHub local.
SERVER="${CHESS_ANALYZER_UPDATE_SERVER:-https://codeload.github.com}"
APP="${XDG_DATA_HOME:-$HOME/.local/share}/chess_analyzer/app"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'
info() { echo -e "${GREEN}[•]${NC} $1"; }
warn() { echo -e "${YELLOW}[!]${NC} $1"; }
fail() { echo -e "${RED}[✗]${NC} $1" >&2; exit 1; }

download() {
    # $1 = adresse, $2 = fichier
    if command -v curl >/dev/null; then
        curl -fL --progress-bar "$1" -o "$2"
    elif command -v wget >/dev/null; then
        wget -q --show-progress "$1" -O "$2"
    else
        fail "Ni curl ni wget : impossible de télécharger le programme."
    fi
}

echo "╔══════════════════════════════════════════════════╗"
echo "║  Analyseur d'échecs : installation               ║"
echo "╚══════════════════════════════════════════════════╝"

[ "$(id -u)" -ne 0 ] || fail "Lance ce script sans sudo : il installe dans ton dossier personnel et demande le mot de passe seulement pour les paquets système manquants."

# --- Python ------------------------------------------------------------------------------
command -v python3 >/dev/null || fail "Python 3 n'est pas installé."
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
    || fail "Python 3.11 ou plus récent est nécessaire ($(python3 --version) trouvé)."
PY_MINOR="$(python3 -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
info "Python $PY_MINOR"

# --- Paquets système (seulement s'ils manquent) ------------------------------------------
# venv : il faut ensurepip (paquet python3.X-venv). Fenêtre : PyGObject, GTK 3 et WebKitGTK 4.1
# (fournis par le système, d'où un venv --system-site-packages). Son : GStreamer (WAV, MP3).
missing() {
    PKGS=()
    python3 -c "import ensurepip" 2>/dev/null || PKGS+=("python${PY_MINOR}-venv")
    python3 -c "import gi" 2>/dev/null || PKGS+=("python3-gi")
    python3 -c "import gi; gi.require_version('Gtk', '3.0')" 2>/dev/null || PKGS+=("gir1.2-gtk-3.0")
    python3 -c "import gi; gi.require_version('WebKit2', '4.1')" 2>/dev/null || PKGS+=("gir1.2-webkit2-4.1")
    if command -v gst-inspect-1.0 >/dev/null && ! gst-inspect-1.0 wavparse >/dev/null 2>&1; then
        PKGS+=("gstreamer1.0-plugins-good")
    fi
}
missing
if [ "${#PKGS[@]}" -gt 0 ]; then
    command -v apt-get >/dev/null \
        || fail "Distribution non prise en charge (Mint / Ubuntu seulement). Paquets nécessaires : ${PKGS[*]}"
    warn "Paquets système à installer : ${PKGS[*]}"
    sudo apt-get update
    sudo apt-get install -y "${PKGS[@]}"
    missing
    [ "${#PKGS[@]}" -eq 0 ] || fail "Paquets toujours manquants : ${PKGS[*]}"
fi
info "Paquets système présents"

# --- Environnement Python ------------------------------------------------------------------
mkdir -p "$APP"
if ! "$APP/venv/bin/python" -c "import gi" 2>/dev/null; then
    info "Création de l'environnement Python ($APP/venv)…"
    python3 -m venv --clear --system-site-packages "$APP/venv"
fi
"$APP/venv/bin/python" -m pip install --quiet --disable-pip-version-check --upgrade pip

# --- Programme : le code d'installation de main, puis la version testée ------------------------
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
info "Téléchargement du programme depuis GitHub…"
download "$SERVER/$REPO/tar.gz/$BRANCH" "$TMP/main.tar.gz"
tar -xzf "$TMP/main.tar.gz" -C "$TMP" --strip-components=1
info "Installation (dépendances, Stockfish, menu) : quelques minutes la première fois…"
PYTHONPATH="$TMP/src" "$APP/venv/bin/python" -m chess_analyzer.update --install "$@"

echo ""
info "Installé. Lance-le depuis le menu (Jeux → Analyseur d'échecs), le raccourci du Bureau"
info "ou la commande chess-analyzer (après une reconnexion si ~/.local/bin vient d'être créé)."
info "Mises à jour : automatiques. Désinstaller : $APP/uninstall.sh"
