#!/bin/bash
# Startet X (NVIDIA oder Xvfb), Chromium im Kiosk-Modus und den Encoder. Stirbt ein Teil, startet er neu.
set -u

BREITE="${BREITE:-1920}"
HOEHE="${HOEHE:-1080}"
RENDER_MODUS="${RENDER_MODUS:-auto}"     # auto | nvidia | xvfb
UI_URL="${UI_URL:-http://tv-controller:8080/ui/}"
GPU_INDEX="${GPU_INDEX:-0}"
export DISPLAY=:0

log() { echo "[renderer] $*"; }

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
        xdpyinfo >/dev/null 2>&1 && return 0
        sleep 0.2
    done
    return 1
}

starte_nvidia() {
    local busid
    busid="$(busid_aus_nvidia_smi)" || { log "nvidia-smi findet keine GPU"; return 1; }
    sed -e "s/@BUSID@/$busid/" -e "s/@BREITE@/$BREITE/" -e "s/@HOEHE@/$HOEHE/" \
        /etc/hermes-tv/xorg-nvidia.conf > /tmp/xorg.conf
    log "Starte Xorg auf GPU $GPU_INDEX ($busid)"
    Xorg :0 -config /tmp/xorg.conf -noreset -nolisten tcp -novtswitch -sharevts -keeptty \
        -logfile /tmp/Xorg.0.log >/dev/null 2>&1 &
    if warte_auf_x; then
        GPU_FLAGS=(--ignore-gpu-blocklist --enable-gpu-rasterization --enable-zero-copy)
        return 0
    fi
    log "Xorg mit NVIDIA startet nicht, Auszug aus /tmp/Xorg.0.log:"
    grep -E "\(EE\)" /tmp/Xorg.0.log | head -20
    pkill Xorg
    return 1
}

starte_xvfb() {
    log "Starte Xvfb (ohne GPU, WebGL läuft in Software)"
    Xvfb :0 -screen 0 "${BREITE}x${HOEHE}x24" -nolisten tcp >/dev/null 2>&1 &
    warte_auf_x || { log "Xvfb startet nicht"; exit 1; }
    GPU_FLAGS=()
}

GPU_FLAGS=()
case "$RENDER_MODUS" in
    nvidia) starte_nvidia || exit 1 ;;
    xvfb)   starte_xvfb ;;
    *)      starte_nvidia || starte_xvfb ;;
esac

# Chromium hört nur auf 127.0.0.1; socat reicht den DevTools-Port für den Steuerdienst durch (Phase 5).
socat TCP-LISTEN:9223,fork,reuseaddr TCP:127.0.0.1:9222 &

chromium_schleife() {
    while true; do
        rm -rf /tmp/chromium/Singleton*
        chromium \
            --kiosk --no-first-run --noerrdialogs --disable-infobars \
            --disable-session-crashed-bubble --disable-features=Translate,MediaRouter \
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
/usr/local/bin/stream.sh &

wait -n
log "Ein Teilprozess ist beendet, Container wird neu gestartet"
exit 1
