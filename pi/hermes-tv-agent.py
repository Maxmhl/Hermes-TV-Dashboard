#!/usr/bin/env python3
"""Hermes TV-Agent für den Raspberry Pi: führt CEC-Befehle aus, die per MQTT kommen, und meldet den Fernseher-Status.

Befehle auf <praefix>/pi/befehl (JSON):
  {"cmd": "ein"}                       Fernseher einschalten und auf den Pi umschalten
  {"cmd": "standby"}                   Fernseher ausschalten
  {"cmd": "eingang", "eingang": "hdmi2"}  auf HDMI 1–4 umschalten
  {"cmd": "eingang", "eingang": "tv"}     Pi gibt den Bildschirm frei (Fernseher springt meist aufs TV-Programm zurück)
Status auf <praefix>/pi/status (retained): {"online": true, "tv": "on"|"standby"|"unbekannt"}
"""

import json
import logging
import os
import re
import subprocess
import threading
import time

import paho.mqtt.client as mqtt

HOST = os.environ.get("MQTT_HOST", "localhost")
PORT = int(os.environ.get("MQTT_PORT", "1883"))
BENUTZER = os.environ.get("MQTT_BENUTZER") or None
PASSWORT = os.environ.get("MQTT_PASSWORT") or None
PRAEFIX = os.environ.get("MQTT_PRAEFIX", "hermes-tv")
CEC_GERAET = os.environ.get("CEC_GERAET", "/dev/cec0")
CEC_NAME = os.environ.get("CEC_NAME", "Hermes TV")
STATUS_INTERVALL = float(os.environ.get("STATUS_INTERVALL", "30"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("hermes-tv-agent")

STATUS_THEMA = f"{PRAEFIX}/pi/status"
BEFEHL_THEMA = f"{PRAEFIX}/pi/befehl"
eigene_adresse = "1.0.0.0"
tv_status = "unbekannt"
cec_lock = threading.Lock()


def cec(*argumente: str, timeout: float = 10) -> str:
    befehl = ["cec-ctl", "-d", CEC_GERAET, *argumente]
    with cec_lock:
        try:
            r = subprocess.run(befehl, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            log.error("cec-ctl fehlgeschlagen: %s", e)
            return ""
    if r.returncode != 0:
        log.warning("cec-ctl %s → Code %s: %s", " ".join(argumente), r.returncode, r.stderr.strip())
    return r.stdout


def cec_einrichten() -> None:
    """Meldet den Pi als Abspielgerät an und liest die eigene physische Adresse."""
    global eigene_adresse
    cec("--playback", "-o", CEC_NAME)
    ausgabe = cec()
    treffer = re.search(r"Physical Address\s*:\s*([0-9a-fA-F]\.[0-9a-fA-F]\.[0-9a-fA-F]\.[0-9a-fA-F])", ausgabe)
    if treffer and treffer.group(1) != "f.f.f.f":
        eigene_adresse = treffer.group(1)
    log.info("CEC bereit, physische Adresse %s", eigene_adresse)


def tv_abfragen() -> str:
    ausgabe = cec("--to", "0", "--give-device-power-status", timeout=5)
    if "pwr-state: on" in ausgabe or "to-on" in ausgabe:
        return "on"
    if "pwr-state: standby" in ausgabe or "to-standby" in ausgabe:
        return "standby"
    return "unbekannt"


def befehl_ausfuehren(daten: dict) -> None:
    cmd = daten.get("cmd")
    if cmd == "ein":
        cec("--to", "0", "--image-view-on")
        time.sleep(1.5)
        cec("--to", "15", f"--active-source=phys-addr={eigene_adresse}")
    elif cmd == "standby":
        cec("--to", "0", "--standby")
    elif cmd == "eingang":
        eingang = str(daten.get("eingang", "")).lower()
        treffer = re.fullmatch(r"hdmi([1-4])", eingang)
        if treffer:
            # Wir melden den gewünschten Eingang als aktive Quelle. Das ist ein bekannter Trick,
            # den die meisten Fernseher befolgen; am Hisense in Phase 3 testen.
            cec("--to", "15", f"--active-source=phys-addr={treffer.group(1)}.0.0.0")
        elif eingang == "tv":
            cec("--to", "0", f"--inactive-source=phys-addr={eigene_adresse}")
        else:
            log.warning("Unbekannter Eingang: %s", eingang)
    else:
        log.warning("Unbekannter Befehl: %s", daten)
        return
    log.info("Ausgeführt: %s", daten)


def status_senden(client) -> None:
    client.publish(STATUS_THEMA, json.dumps({"online": True, "tv": tv_status, "ts": time.time()}), qos=1, retain=True)


def bei_verbindung(client, userdata, *rest) -> None:
    log.info("MQTT verbunden mit %s:%s", HOST, PORT)
    client.subscribe(BEFEHL_THEMA, qos=1)
    status_senden(client)


def bei_nachricht(client, userdata, msg) -> None:
    global tv_status
    try:
        daten = json.loads(msg.payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        log.warning("Ungültiger Befehl: %r", msg.payload)
        return
    # Ältere als 60 s verwerfen (z. B. nach einem Neustart des Brokers)
    if time.time() - float(daten.get("ts", time.time())) > 60:
        log.info("Veralteten Befehl verworfen: %s", daten)
        return
    threading.Thread(target=lambda: (befehl_ausfuehren(daten), statusschleife_einmal(client)), daemon=True).start()


def statusschleife_einmal(client) -> None:
    global tv_status
    time.sleep(2)
    tv_status = tv_abfragen()
    status_senden(client)


def statusschleife(client) -> None:
    global tv_status
    while True:
        neu = tv_abfragen()
        if neu != tv_status:
            log.info("Fernseher: %s", neu)
        tv_status = neu
        status_senden(client)
        time.sleep(STATUS_INTERVALL)


def neuer_client():
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{PRAEFIX}-pi")
    except AttributeError:  # paho-mqtt 1.x (Raspberry Pi OS Bookworm)
        return mqtt.Client(client_id=f"{PRAEFIX}-pi")


def main() -> None:
    cec_einrichten()
    client = neuer_client()
    if BENUTZER:
        client.username_pw_set(BENUTZER, PASSWORT)
    client.will_set(STATUS_THEMA, json.dumps({"online": False, "tv": "unbekannt"}), qos=1, retain=True)
    client.on_connect = bei_verbindung
    client.on_message = bei_nachricht
    client.reconnect_delay_set(min_delay=1, max_delay=30)
    client.connect_async(HOST, PORT, keepalive=30)
    client.loop_start()
    statusschleife(client)


if __name__ == "__main__":
    main()
