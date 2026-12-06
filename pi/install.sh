#!/bin/bash
# Richtet einen Raspberry Pi (Zero W oder neuer, Raspberry Pi OS Lite Bookworm) als Hermes-TV-Player ein.
# Aufruf auf dem Pi im Ordner pi/:  sudo ./install.sh
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "Bitte mit sudo ausführen." >&2
    exit 1
fi

cd "$(dirname "$0")"

echo "== Pakete installieren"
apt-get update
apt-get install -y --no-install-recommends mpv v4l-utils python3-paho-mqtt

echo "== Benutzer hermes-tv anlegen"
id hermes-tv >/dev/null 2>&1 || useradd --system --no-create-home --groups video,render hermes-tv

echo "== Dateien kopieren"
install -d /opt/hermes-tv /etc/hermes-tv
install -m 755 player.sh /opt/hermes-tv/player.sh
install -m 755 hermes-tv-agent.py /opt/hermes-tv/hermes-tv-agent.py
install -m 644 hermes-tv-player.service hermes-tv-agent.service /etc/systemd/system/

echo "== Konfiguration"
if [ ! -f /etc/hermes-tv/agent.env ] || [ "${1:-}" = "--neu" ]; then
    echo "   Die Werte stehen auf der Einstellungsseite des Dashboards unter „Raspberry Pi“."
    read -r -p "   Adresse des Dashboards (IP:Port, z. B. 192.168.178.99:6789): " ADRESSE
    read -r -p "   MQTT-Broker (IP): " MQTT_HOST
    read -r -p "   MQTT-Port [1883]: " MQTT_PORT
    read -r -p "   MQTT-Benutzer (leer = ohne Anmeldung): " MQTT_BENUTZER
    MQTT_PASSWORT=""
    if [ -n "$MQTT_BENUTZER" ]; then read -r -s -p "   MQTT-Passwort: " MQTT_PASSWORT; echo; fi
    printf '%s\n' \
        "STREAM_URL=http://${ADRESSE}/stream.ts" \
        "MQTT_HOST=${MQTT_HOST}" "MQTT_PORT=${MQTT_PORT:-1883}" \
        "MQTT_BENUTZER=${MQTT_BENUTZER}" "MQTT_PASSWORT=${MQTT_PASSWORT}" \
        "MQTT_PRAEFIX=hermes-tv" "CEC_GERAET=/dev/cec0" 'CEC_NAME="Hermes TV"' "STATUS_INTERVALL=30" \
        > /etc/hermes-tv/agent.env
fi
chgrp hermes-tv /etc/hermes-tv/agent.env && chmod 640 /etc/hermes-tv/agent.env

echo "== HDMI fest auf 1080p stellen"
CMDLINE=/boot/firmware/cmdline.txt
[ -f "$CMDLINE" ] || CMDLINE=/boot/cmdline.txt
if ! grep -q "video=HDMI-A-1:" "$CMDLINE"; then
    sed -i '1 s/$/ video=HDMI-A-1:1920x1080@60D/' "$CMDLINE"
    echo "   video=HDMI-A-1:1920x1080@60D zu $CMDLINE hinzugefügt (wirkt nach Neustart)"
fi

echo "== Konsole auf HDMI ausblenden"
systemctl disable --now getty@tty1.service 2>/dev/null || true

echo "== Dienste starten"
systemctl daemon-reload
systemctl enable --now hermes-tv-agent.service hermes-tv-player.service

echo
echo "Fertig. Status:  systemctl status hermes-tv-agent hermes-tv-player"
echo "CEC testen:      cec-ctl -d /dev/cec0 --to 0 --give-device-power-status"
echo "Nach dem ersten Einrichten einmal neu starten: sudo reboot"
