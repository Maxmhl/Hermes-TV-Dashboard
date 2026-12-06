#!/bin/bash
# Startet X (NVIDIA oder Xvfb), Chromium im Kiosk-Modus und den Encoder. Stirbt ein Teil, startet er neu.
set -u

BREITE="${BREITE:-1920}"
HOEHE="${HOEHE:-1080}"
RENDER_MODUS="${RENDER_MODUS:-auto}"     # auto | nvidia | xvfb
UI_URL="${UI_URL:-http://tv-controller:8080/ui/}"
GPU_INDEX="${GPU_INDEX:-0}"
HIER="$(cd "$(dirname "$0")" && pwd)"
XORG_VORLAGE="${XORG_VORLAGE:-/etc/hermes-tv/xorg-nvidia.conf}"
[ -f "$XORG_VORLAGE" ] || XORG_VORLAGE="$HIER/xorg-nvidia.conf"
BROWSER="${CHROMIUM_BIN:-$(command -v chromium || command -v chromium-browser || command -v google-chrome-stable || command -v google-chrome)}"
export DISPLAY=:0

log() { echo "[renderer] $*"; }
log "Version 2026-12-06b"

busid_aus_nvidia_smi() {
    # 00000000:3B:00.0 → PCI:59@0:0:0
    local roh dom bus geraet fkt
    roh="$(nvidia-smi --query-gpu=pci.bus_id --format=csv,noheader -i "$GPU_INDEX" 2>/dev/null | tr -d ' ')" || return 1
    [ -n "$roh" ] || return 1
    IFS=':.' read -r dom bus geraet fkt <<<"$roh"
    printf 'PCI:%d@%d:%d:%d' "0x$bus" "0x$dom" "0x$geraet" "0x$fkt"
}

warte_auf_x() {
    for _ in $(seq 1 50); do
        if command -v xdpyinfo >/dev/null; then
            xdpyinfo >/dev/null 2>&1 && return 0
        elif [ -S /tmp/.X11-unix/X0 ]; then
            sleep 0.5; return 0
        fi
        sleep 0.2
    done
    return 1
}

starte_nvidia() {
    local busid
    busid="$(busid_aus_nvidia_smi)" || { log "nvidia-smi findet keine GPU"; return 1; }
    sed -e "s/@BUSID@/$busid/" -e "s/@BREITE@/$BREITE/" -e "s/@HOEHE@/$HOEHE/" \
        "$XORG_VORLAGE" > /tmp/xorg.conf
    log "Starte Xorg auf GPU $GPU_INDEX ($busid)"
    Xorg :0 -config /tmp/xorg.conf -noreset -nolisten tcp -novtswitch -sharevts -keeptty \
        -logfile /tmp/Xorg.0.log >/dev/null 2>&1 &
    local xpid=$!
    if warte_auf_x && kill -0 "$xpid" 2>/dev/null; then
        GPU_FLAGS=(--ignore-gpu-blocklist --enable-gpu-rasterization --enable-zero-copy)
        return 0
    fi
    log "Xorg mit NVIDIA startet nicht, Auszug aus /tmp/Xorg.0.log:"
    grep -E "\(EE\)" /tmp/Xorg.0.log | grep -vE "logind|module \"(mouse|kbd)\"" | head -12
    kill "$xpid" 2>/dev/null
    wait "$xpid" 2>/dev/null   # beendeten Prozess abholen, sonst hält "wait -n" unten ihn für einen Absturz
    rm -f /tmp/.X0-lock /tmp/.X11-unix/X0
    return 1
}

starte_xvfb() {
    log "Starte Xvfb (ohne GPU, WebGL läuft in Software)"
    Xvfb :0 -screen 0 "${BREITE}x${HOEHE}x24" -nolisten tcp >/dev/null 2>&1 &
    warte_auf_x || { log "Xvfb startet nicht"; exit 1; }
    # Neuere Chromium-Versionen schalten WebGL ohne GPU ab; God's Eye View braucht es aber.
    GPU_FLAGS=(--use-angle=swiftshader --enable-unsafe-swiftshader)
}

starte_xvfb_gpu() {
    # Für Systeme ohne NVIDIA-X-Treiber (z. B. TrueNAS-Apps): Xvfb zeigt das Fenster,
    # Chromium rechnet WebGL über Vulkan auf der GPU. Die Oberfläche meldet dem Steuerdienst,
    # welche GPU WebGL wirklich benutzt (GET /api/status → renderer).
    nvidia-smi >/dev/null 2>&1 || { log "nvidia-smi findet keine GPU"; return 1; }
    log "Starte Xvfb mit GPU-Beschleunigung über Vulkan"
    Xvfb :0 -screen 0 "${BREITE}x${HOEHE}x24" -nolisten tcp >/dev/null 2>&1 &
    warte_auf_x || { log "Xvfb startet nicht"; exit 1; }
    if ls /usr/share/vulkan/icd.d/nvidia* /etc/vulkan/icd.d/nvidia* 2>/dev/null | grep -q .; then
        GPU_FLAGS=(--ignore-gpu-blocklist --use-angle=vulkan --enable-features=Vulkan,VulkanFromANGLE,DefaultANGLEVulkan
                   --disable-vulkan-surface --enable-gpu-rasterization --enable-unsafe-swiftshader)
    else
        log "Hinweis: keine NVIDIA-Vulkan-Datei (icd.d/nvidia*.json) – WebGL läuft in Software, Video-Encoding trotzdem per NVENC"
        GPU_FLAGS=(--use-angle=swiftshader --enable-unsafe-swiftshader)
    fi
}

[ -n "$BROWSER" ] || { log "Kein Chromium/Chrome gefunden"; exit 1; }
# Reste eines früheren Laufs (nach einem Neustart des Dienstes)
pkill -x Xorg 2>/dev/null; pkill -x Xvfb 2>/dev/null; rm -f /tmp/.X0-lock /tmp/.X11-unix/X0

GPU_FLAGS=()
case "$RENDER_MODUS" in
    nvidia)   starte_nvidia || exit 1 ;;
    xvfb-gpu) starte_xvfb_gpu || exit 1 ;;
    xvfb)     starte_xvfb ;;
    *)        starte_nvidia || starte_xvfb_gpu || starte_xvfb ;;
esac

# Chromium hört nur auf 127.0.0.1; socat reicht den DevTools-Port für den Steuerdienst durch (Phase 5).
if command -v socat >/dev/null; then
    socat TCP-LISTEN:9223,fork,reuseaddr TCP:127.0.0.1:9222 &
fi

chromium_schleife() {
    while true; do
        rm -rf /tmp/chromium/Singleton*
        # Übersetzen-Angebot und Absturz-Hinweise abschalten
        mkdir -p /tmp/chromium/Default
        echo '{"translate":{"enabled":false},"intl":{"accept_languages":"de-DE,de"},"profile":{"exit_type":"Normal","exited_cleanly":true}}' \
            > /tmp/chromium/Default/Preferences
        "$BROWSER" \
            --kiosk --no-first-run --noerrdialogs --disable-infobars \
            --disable-session-crashed-bubble --disable-features=Translate,TranslateUI,MediaRouter \
            --lang=de-DE --accept-lang=de-DE,de --disable-translate \
            --autoplay-policy=no-user-gesture-required \
            --window-position=0,0 --window-size="${BREITE},${HOEHE}" --force-device-scale-factor=1 \
            --user-data-dir=/tmp/chromium --no-sandbox --disable-dev-shm-usage --hide-scrollbars \
            --remote-debugging-port=9222 --remote-allow-origins='*' \
            "${GPU_FLAGS[@]}" \
            "$UI_URL" >/tmp/chromium.log 2>&1
        log "Chromium beendet (Code $?), Neustart in 2 s"
        sleep 2
    done
}

chromium_schleife &
sleep 3
"$HIER/stream.sh" &

wait -n
log "Ein Teilprozess ist beendet, Container wird neu gestartet"
exit 1
