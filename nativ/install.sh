#!/bin/bash
# Installiert das Hermes TV-Dashboard direkt in einem Linux-Container (TrueNAS → Container),
# ohne Docker. Getestet für Debian 12; Ubuntu 22.04/24.04 bekommt Google Chrome statt Chromium.
#
# Aufruf im Container, im Repo-Ordner:   ./nativ/install.sh   (als root)
# Aktualisieren nach git pull:          ./nativ/install.sh --update
# Eingestellt wird danach im Browser:    http://<Adresse>:6789/einstellungen/
set -euo pipefail

ZIEL=/opt/hermes-tv
REPO="$(cd "$(dirname "$0")/.." && pwd)"
UPDATE=0
[ "${1:-}" = "--update" ] && UPDATE=1

log()  { echo -e "\033[1;36m== $*\033[0m"; }
warn() { echo -e "\033[33m   ! $*\033[0m"; }

[ "$(id -u)" -eq 0 ] || { echo "Bitte mit sudo bzw. als root ausführen." >&2; exit 1; }
. /etc/os-release

# --- 0. Laufende Dienste anhalten, damit sich alle Dateien austauschen lassen --------------------------
if systemctl list-unit-files 'hermes-tv-*' >/dev/null 2>&1; then
    log "Dienste anhalten"
    systemctl stop hermes-tv-renderer hermes-tv-controller hermes-tv-go2rtc 2>/dev/null || true
    pkill -x Xorg 2>/dev/null || true
    pkill -x Xvfb 2>/dev/null || true
fi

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
    # erst in eine neue Datei laden und dann austauschen: die laufende Datei lässt sich nicht überschreiben
    curl -fsSL -o /usr/local/bin/go2rtc.neu https://github.com/AlexxIT/go2rtc/releases/latest/download/go2rtc_linux_amd64
    chmod +x /usr/local/bin/go2rtc.neu
    mv -f /usr/local/bin/go2rtc.neu /usr/local/bin/go2rtc
fi

# --- 4. Programm nach /opt/hermes-tv ------------------------------------------------------------
log "Programm nach $ZIEL kopieren"
install -d "$ZIEL" "$ZIEL/config"
rm -rf "$ZIEL/ui"
cp -r "$REPO/controller" "$REPO/ui" "$REPO/renderer" "$ZIEL/"
rm -f "$ZIEL/konfigurator.py"
chmod +x "$ZIEL/renderer/"*.sh
[ -d "$ZIEL/venv" ] || python3 -m venv "$ZIEL/venv"
"$ZIEL/venv/bin/pip" install --quiet --upgrade pip
"$ZIEL/venv/bin/pip" install --quiet "$ZIEL/controller"

log "Dienste einrichten"
install -m 644 "$REPO"/nativ/hermes-tv-*.service /etc/systemd/system/
systemctl daemon-reload

# --- 5. Grundeinstellungen anlegen und starten -------------------------------------------------------
if [ ! -f "$ZIEL/.env" ]; then
    log "Grundeinstellungen anlegen"
    printf '%s\n' \
        CONTROLLER_PORT=6789 RENDER_MODUS=auto ENCODER=auto GPU_INDEX=0 BITRATE=5M FPS=30 \
        GO2RTC_API_PORT=1984 GO2RTC_RTSP_PORT=8554 GO2RTC_WEBRTC_PORT=8555 \
        UI_URL=http://127.0.0.1:6789/ui/ STREAM_ZIEL=rtsp://127.0.0.1:8554/hermes-tv > "$ZIEL/.env"
    chmod 600 "$ZIEL/.env"
fi
[ -f "$ZIEL/config/hermes-tv.yaml" ] || printf 'go2rtc:\n  url: http://127.0.0.1:1984\n' > "$ZIEL/config/hermes-tv.yaml"
[ -f "$ZIEL/config/go2rtc.yaml" ] || printf 'api:\n  listen: ":1984"\n  origin: "*"\nrtsp:\n  listen: ":8554"\nwebrtc:\n  listen: ":8555"\nstreams:\n  hermes-tv:\n' > "$ZIEL/config/go2rtc.yaml"
chmod 600 "$ZIEL/config/hermes-tv.yaml"

systemctl enable hermes-tv-go2rtc hermes-tv-controller hermes-tv-renderer >/dev/null
systemctl restart hermes-tv-go2rtc hermes-tv-controller hermes-tv-renderer

PORT="$(grep -E '^CONTROLLER_PORT=' "$ZIEL/.env" | cut -d= -f2)"
IP="$(hostname -I | awk '{print $1}')"
echo
log "Fertig – alles Weitere im Browser"
echo "   Einstellungen:  http://<TrueNAS-IP>:$PORT/einstellungen/   (über die Weiterleitung in TrueNAS)"
echo "                   http://$IP:$PORT/einstellungen/   (direkt am Container)"
echo "   Beim ersten Aufruf legst du dort ein Passwort fest."
echo "   Logs:           journalctl -u hermes-tv-controller -u hermes-tv-renderer -f"
