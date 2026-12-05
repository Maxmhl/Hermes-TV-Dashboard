#!/bin/bash
# Installiert das Hermes TV-Dashboard direkt in einem Linux-Container (TrueNAS → Container),
# ohne Docker. Getestet für Debian 12; Ubuntu 22.04/24.04 bekommt Google Chrome statt Chromium.
#
# Aufruf im Container, im Repo-Ordner:   sudo ./nativ/install.sh
# Nur aktualisieren (ohne Konfigurator):  sudo ./nativ/install.sh --update
set -euo pipefail

ZIEL=/opt/hermes-tv
REPO="$(cd "$(dirname "$0")/.." && pwd)"
UPDATE=0
[ "${1:-}" = "--update" ] && UPDATE=1

log()  { echo -e "\033[1;36m== $*\033[0m"; }
warn() { echo -e "\033[33m   ! $*\033[0m"; }

[ "$(id -u)" -eq 0 ] || { echo "Bitte mit sudo bzw. als root ausführen." >&2; exit 1; }
. /etc/os-release

# --- 1. Pakete -----------------------------------------------------------------------
log "Pakete installieren ($PRETTY_NAME)"
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
    ca-certificates curl wget gnupg git python3 python3-venv python3-pip \
    xserver-xorg-core xvfb x11-utils ffmpeg socat procps pciutils kmod libvulkan1 \
    pkg-config libglvnd-dev \
    fonts-dejavu-core fonts-noto-core

if [ "$ID" = "debian" ]; then
    apt-get install -y --no-install-recommends chromium
else
    # Ubuntu liefert Chromium nur als Snap, das läuft im Container nicht – deshalb Google Chrome
    if ! command -v google-chrome-stable >/dev/null; then
        log "Google Chrome installieren"
        curl -fsSL https://dl.google.com/linux/linux_signing_key.pub | gpg --dearmor -o /usr/share/keyrings/google-chrome.gpg
        echo "deb [arch=amd64 signed-by=/usr/share/keyrings/google-chrome.gpg] https://dl.google.com/linux/chrome/deb/ stable main" \
            > /etc/apt/sources.list.d/google-chrome.list
        apt-get update
        apt-get install -y google-chrome-stable
    fi
fi

# --- 2. NVIDIA-Bibliotheken passend zum Treiber von TrueNAS ------------------------------------
log "NVIDIA prüfen"
if [ ! -e /dev/nvidia0 ] && [ ! -e /dev/nvidiactl ]; then
    warn "Keine NVIDIA-GPU im Container sichtbar (/dev/nvidia*)."
    warn "In TrueNAS: Apps → Konfiguration → Einstellungen → 'Install NVIDIA Drivers' aktivieren,"
    warn "dann beim Container unter Geräte die GPU hinzufügen und den Container neu starten."
    warn "Es geht ohne GPU weiter (Xvfb und x264, mehr CPU-Last)."
else
    HOST_VERSION=""
    if [ -r /proc/driver/nvidia/version ]; then
        HOST_VERSION="$(grep -oE '[0-9]+\.[0-9]+(\.[0-9]+)?' /proc/driver/nvidia/version | head -1 || true)"
    fi
    if [ -z "$HOST_VERSION" ]; then
        echo "   Treiberversion von TrueNAS nicht lesbar. In der TrueNAS-Shell 'nvidia-smi' ausführen"
        read -r -p "   und die 'Driver Version' hier eingeben (z. B. 550.142): " HOST_VERSION
    fi
    CONTAINER_VERSION="$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -1 || true)"
    if [ "$CONTAINER_VERSION" = "$HOST_VERSION" ] && [ -f /usr/share/glvnd/egl_vendor.d/10_nvidia.json ]; then
        echo "   NVIDIA-Bibliotheken $HOST_VERSION sind schon da"
    else
        log "NVIDIA-Bibliotheken $HOST_VERSION installieren (ohne Kernelmodul, das liefert TrueNAS)"
        DATEI="NVIDIA-Linux-x86_64-${HOST_VERSION}.run"
        cd /tmp
        if ! wget -q --show-progress -O "$DATEI" "https://download.nvidia.com/XFree86/Linux-x86_64/${HOST_VERSION}/${DATEI}"; then
            if ! wget -q --show-progress -O "$DATEI" "https://us.download.nvidia.com/tesla/${HOST_VERSION}/${DATEI}"; then
                warn "Treiber $HOST_VERSION nicht gefunden. Die passende .run-Datei von nvidia.com nach /tmp/$DATEI legen und erneut starten."
                exit 1
            fi
        fi
        sh "$DATEI" --silent --no-kernel-module --no-questions --ui=none --no-x-check --no-nouveau-check
        rm -f "$DATEI"
        cd "$REPO"
    fi
    nvidia-smi -L || warn "nvidia-smi läuft nicht – Container-Geräte in TrueNAS prüfen"
fi

# --- 3. go2rtc -----------------------------------------------------------------------------
if [ ! -x /usr/local/bin/go2rtc ] || [ "$UPDATE" -eq 1 ]; then
    log "go2rtc herunterladen"
    curl -fsSL -o /usr/local/bin/go2rtc https://github.com/AlexxIT/go2rtc/releases/latest/download/go2rtc_linux_amd64
    chmod +x /usr/local/bin/go2rtc
fi

# --- 4. Programm nach /opt/hermes-tv ------------------------------------------------------------
log "Programm nach $ZIEL kopieren"
install -d "$ZIEL" "$ZIEL/config"
cp -r "$REPO/controller" "$REPO/ui" "$REPO/renderer" "$REPO/konfigurator.py" "$ZIEL/"
chmod +x "$ZIEL/renderer/"*.sh "$ZIEL/konfigurator.py"
[ -d "$ZIEL/venv" ] || python3 -m venv "$ZIEL/venv"
"$ZIEL/venv/bin/pip" install --quiet --upgrade pip
"$ZIEL/venv/bin/pip" install --quiet "$ZIEL/controller"

log "Dienste einrichten"
install -m 644 "$REPO"/nativ/hermes-tv-*.service /etc/systemd/system/
systemctl daemon-reload

# --- 5. Konfigurieren und starten -----------------------------------------------------------------
if [ "$UPDATE" -eq 0 ] || [ ! -f "$ZIEL/config/hermes-tv.yaml" ]; then
    HERMES_TV_INSTALL=1 python3 "$ZIEL/konfigurator.py" --nativ
fi
systemctl enable hermes-tv-go2rtc hermes-tv-controller hermes-tv-renderer >/dev/null
systemctl restart hermes-tv-go2rtc hermes-tv-controller hermes-tv-renderer

IP="$(hostname -I | awk '{print $1}')"
echo
log "Fertig"
echo "   Status:      systemctl status hermes-tv-renderer"
echo "   Logs:        journalctl -u hermes-tv-renderer -u hermes-tv-controller -f"
echo "   Vorschau:    http://$IP:$(grep -E '^CONTROLLER_PORT=' $ZIEL/.env | cut -d= -f2)/ui/"
echo "   GPU-Check:   curl -s http://127.0.0.1:$(grep -E '^CONTROLLER_PORT=' $ZIEL/.env | cut -d= -f2)/api/status | grep -o '\"renderer\":{[^}]*}'"
echo "   Neu konfigurieren: sudo python3 $ZIEL/konfigurator.py --nativ"
