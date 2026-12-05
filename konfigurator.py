#!/usr/bin/env python3
"""Hermes TV-Dashboard – Konfigurator für das Terminal.

Server mit Docker:          python3 konfigurator.py
Container ohne Docker:      sudo python3 /opt/hermes-tv/konfigurator.py --nativ   (macht nativ/install.sh)
Raspberry Pi:               sudo python3 konfigurator.py --pi

Schreibt .env, config/hermes-tv.yaml und config/go2rtc.yaml (bzw. auf dem Pi /etc/hermes-tv/agent.env).
Braucht nur die Python-Standardbibliothek.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

WURZEL = Path(__file__).resolve().parent
NATIV = False  # True: alles läuft direkt im Container (systemd), ohne Docker
FARBE = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def _f(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if FARBE else text


def titel(text: str) -> None:
    print()
    print(_f("1;36", f"━━ {text} " + "━" * max(0, 60 - len(text))))


def info(text: str) -> None:
    print(_f("37", f"   {text}"))


def gut(text: str) -> None:
    print(_f("32", f"   ✓ {text}"))


def warnung(text: str) -> None:
    print(_f("33", f"   ! {text}"))


def fehler(text: str) -> None:
    print(_f("31", f"   ✗ {text}"))


# --- Eingabe -------------------------------------------------------------------------


def frage(text: str, standard: str | None = None, pflicht: bool = False) -> str:
    hinweis = f" [{standard}]" if standard not in (None, "") else ""
    while True:
        try:
            antwort = input(_f("1", f"? {text}{hinweis}: ")).strip()
        except EOFError:
            antwort = ""
        if not antwort and standard is not None:
            antwort = standard
        if antwort or not pflicht:
            return antwort
        warnung("Bitte etwas eingeben.")


def geheim(text: str, standard: str | None = None) -> str:
    hinweis = " [vorhanden, Enter = behalten]" if standard else ""
    try:
        antwort = getpass.getpass(_f("1", f"? {text}{hinweis}: ")) if sys.stdin.isatty() else input().strip()
    except EOFError:
        antwort = ""
    return antwort or (standard or "")


def ja_nein(text: str, standard: bool = True) -> bool:
    while True:
        antwort = frage(f"{text} (j/n)", "j" if standard else "n").lower()
        if antwort in ("j", "ja", "y", "yes"):
            return True
        if antwort in ("n", "nein", "no"):
            return False
        warnung("Bitte j oder n.")


def zahl(text: str, standard: float, minimum: float | None = None, ganz: bool = True) -> float:
    while True:
        roh = frage(text, str(int(standard) if ganz else standard))
        try:
            wert = int(roh) if ganz else float(roh.replace(",", "."))
        except ValueError:
            warnung("Bitte eine Zahl.")
            continue
        if minimum is not None and wert < minimum:
            warnung(f"Mindestens {minimum}.")
            continue
        return wert


def auswahl(text: str, optionen: list[str], standard: int = 0) -> int:
    for i, o in enumerate(optionen, 1):
        print(f"   {i:>2}) {o}")
    while True:
        roh = frage(text, str(standard + 1))
        if roh.isdigit() and 1 <= int(roh) <= len(optionen):
            return int(roh) - 1
        warnung(f"Bitte eine Zahl von 1 bis {len(optionen)}.")


def mehrfachauswahl(text: str, optionen: list[str], standard: list[int] | None = None) -> list[int]:
    for i, o in enumerate(optionen, 1):
        print(f"   {i:>2}) {o}")
    vorgabe = ",".join(str(i + 1) for i in (standard if standard is not None else range(len(optionen))))
    while True:
        roh = frage(f"{text} (Nummern mit Komma, 'alle' oder leer für keine)", vorgabe or "")
        if roh.lower() == "alle":
            return list(range(len(optionen)))
        if not roh:
            return []
        try:
            nummern = sorted({int(x) - 1 for x in re.split(r"[,\s]+", roh) if x})
        except ValueError:
            warnung("Nur Nummern, z. B. 1,3,4")
            continue
        if all(0 <= n < len(optionen) for n in nummern):
            return nummern
        warnung("Eine Nummer ist außerhalb der Liste.")


def liste(text: str, standard: list[str] | None = None) -> list[str]:
    roh = frage(f"{text} (mit Komma trennen)", ", ".join(standard or []))
    return [x.strip() for x in roh.split(",") if x.strip()]


# --- Netzwerk ------------------------------------------------------------------------------


SSL_OHNE_PRUEFUNG = ssl._create_unverified_context()  # Frigate & Co. nutzen selbst signierte Zertifikate


def http_anfrage(url: str, token: str | None = None, cookie: str | None = None, daten=None, timeout: float = 5):
    kopf = {}
    if token:
        kopf["Authorization"] = f"Bearer {token}"
    if cookie:
        kopf["Cookie"] = cookie
    inhalt = None
    if daten is not None:
        inhalt = json.dumps(daten).encode()
        kopf["Content-Type"] = "application/json"
    anfrage = urllib.request.Request(url, data=inhalt, headers=kopf)
    return urllib.request.urlopen(anfrage, timeout=timeout, context=SSL_OHNE_PRUEFUNG if url.startswith("https") else None)


def http_json(url: str, token: str | None = None, timeout: float = 5, cookie: str | None = None):
    with http_anfrage(url, token=token, cookie=cookie, timeout=timeout) as antwort:
        return json.loads(antwort.read().decode("utf-8"))


def tcp_offen(host: str, port: int, timeout: float = 3) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def port_frei(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


def eigene_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # sendet nichts, wählt nur die Schnittstelle
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def host_aus_url(url: str) -> str:
    return urllib.parse.urlparse(url).hostname or ""


def url_normal(roh: str, port: int) -> str:
    roh = roh.strip().rstrip("/")
    if not roh:
        return ""
    if "://" not in roh:
        roh = f"http://{roh}"
    teile = urllib.parse.urlparse(roh)
    if teile.port is None:
        roh = f"{teile.scheme}://{teile.hostname}:{port}{teile.path}"
    return roh


# --- Dateien -------------------------------------------------------------------------------


YAML_SONDERWOERTER = {"on", "off", "yes", "no", "y", "n", "true", "false", "null", "~"}


def yaml_wert(wert) -> str:
    if wert is None:
        return ""
    if isinstance(wert, bool):
        return "true" if wert else "false"
    if isinstance(wert, (int, float)):
        return str(wert)
    text = str(wert)
    if text.startswith("${") and text.endswith("}") and " " not in text:
        return text
    return json.dumps(text, ensure_ascii=False)


def zu_yaml(obj, einzug: int = 0) -> str:
    pad = "  " * einzug
    zeilen = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            sicher = re.fullmatch(r"[A-Za-z0-9_\-]+", k) and k.lower() not in YAML_SONDERWOERTER
            schluessel = k if sicher else json.dumps(k, ensure_ascii=False)
            if isinstance(v, dict) and v:
                zeilen.append(f"{pad}{schluessel}:")
                zeilen.append(zu_yaml(v, einzug + 1))
            elif isinstance(v, list) and v and any(isinstance(x, (dict, list)) for x in v):
                zeilen.append(f"{pad}{schluessel}:")
                zeilen.append(zu_yaml(v, einzug + 1))
            elif isinstance(v, list):
                zeilen.append(f"{pad}{schluessel}: [{', '.join(yaml_wert(x) for x in v)}]")
            elif isinstance(v, dict):
                zeilen.append(f"{pad}{schluessel}: {{}}")
            else:
                zeilen.append(f"{pad}{schluessel}: {yaml_wert(v)}".rstrip())
    elif isinstance(obj, list):
        for eintrag in obj:
            if isinstance(eintrag, dict):
                innen = zu_yaml(eintrag, einzug + 1).splitlines()
                zeilen.append(f"{pad}- {innen[0].strip()}")
                zeilen.extend(innen[1:])
            else:
                zeilen.append(f"{pad}- {yaml_wert(eintrag)}")
    return "\n".join(zeilen)


def sichern_und_schreiben(pfad: Path, inhalt: str, modus: int | None = None) -> None:
    pfad.parent.mkdir(parents=True, exist_ok=True)
    if pfad.exists():
        sicherung = pfad.with_name(pfad.name + time.strftime(".%Y%m%d-%H%M%S.bak"))
        shutil.copy2(pfad, sicherung)
        info(f"Alte Datei gesichert: {sicherung.name}")
    pfad.write_text(inhalt, encoding="utf-8")
    if modus is not None:
        os.chmod(pfad, modus)
    gut(f"Geschrieben: {pfad}")


def lies_env(pfad: Path) -> dict[str, str]:
    werte: dict[str, str] = {}
    if pfad.exists():
        for zeile in pfad.read_text(encoding="utf-8").splitlines():
            if "=" in zeile and not zeile.lstrip().startswith("#"):
                k, v = zeile.split("=", 1)
                werte[k.strip()] = v.strip().strip('"')
    return werte


def lies_alte_config() -> dict:
    pfad = WURZEL / "config" / "hermes-tv.yaml"
    if not pfad.exists():
        return {}
    try:
        import yaml  # nur zum Vorbelegen, nicht nötig

        return yaml.safe_load(pfad.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


# --- Server-Konfiguration --------------------------------------------------------------------


def pruefe_voraussetzungen() -> list[dict]:
    titel("1/9 Voraussetzungen")
    if NATIV:
        for dienst in ("go2rtc", "chromium", "google-chrome-stable", "ffmpeg", "Xvfb"):
            if shutil.which(dienst):
                gut(f"{dienst} gefunden")
        if not (shutil.which("chromium") or shutil.which("google-chrome-stable")):
            fehler("Kein Chromium/Chrome – erst nativ/install.sh ausführen")
    elif shutil.which("docker"):
        gut("Docker gefunden")
        r = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True)
        gut("Docker Compose gefunden") if r.returncode == 0 else fehler("'docker compose' fehlt (Compose-Plugin installieren)")
        r = subprocess.run(["docker", "info", "--format", "{{json .Runtimes}}"], capture_output=True, text=True)
        if "nvidia" in r.stdout:
            gut("NVIDIA Container Toolkit ist in Docker eingerichtet")
        else:
            warnung("NVIDIA Container Toolkit nicht in Docker gefunden – ohne läuft der Renderer nur in Software")
    else:
        fehler("Docker nicht gefunden. Erst Docker installieren, dann den Konfigurator erneut starten.")

    gpus: list[dict] = []
    if shutil.which("nvidia-smi"):
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=index,name,memory.total,pci.bus_id", "--format=csv,noheader"],
            capture_output=True, text=True,
        )
        for zeile in r.stdout.strip().splitlines():
            teile = [t.strip() for t in zeile.split(",")]
            if len(teile) >= 3:
                gpus.append({"index": teile[0], "name": teile[1], "speicher": teile[2]})
        for g in gpus:
            gut(f"GPU {g['index']}: {g['name']} ({g['speicher']})")
    if not gpus:
        warnung("Keine NVIDIA-GPU sichtbar (nvidia-smi). Ist die V100 an den Container bzw. die VM durchgereicht?")
    return gpus


def frage_allgemein(alt: dict) -> dict:
    titel("2/9 Allgemein")
    a = alt.get("allgemein", {})
    return {
        "name": frage("Wie soll Hermes dich begrüßen", a.get("name", "Max")),
        "ort": frage("Ort für die Kopfzeile", a.get("ort", "Frankenheim")),
    }


def frage_netzwerk(env: dict) -> dict:
    titel("3/9 Server und Ports")
    weiterleitung = False
    if NATIV:
        info("Hat der Container keine eigene IP im Heimnetz, leitet TrueNAS einen Port weiter.")
        info("Dann läuft alles über diesen einen Port: Oberfläche, MCP für Hermes und der Stream für den Pi.")
        weiterleitung = ja_nein("Container nur über eine Portweiterleitung von TrueNAS erreichbar?", env.get("WEITERLEITUNG", "1") == "1")
    if weiterleitung:
        ip = frage("IP-Adresse von TrueNAS im Heimnetz", env.get("OEFFENTLICHE_IP") or "", pflicht=True)
    else:
        ip = frage("IP-Adresse dieses Rechners bzw. Containers (der Pi holt hier den Stream ab)", env.get("OEFFENTLICHE_IP") or eigene_ip(), pflicht=True)

    ports = {}
    liste_ports = [
        ("Steuerdienst (Oberfläche, MCP, Stream für den Pi)", "CONTROLLER_PORT", 6789 if NATIV else 8080),
        ("go2rtc Web/API", "GO2RTC_API_PORT", 1984),
        ("go2rtc RTSP", "GO2RTC_RTSP_PORT", 8554),
        ("go2rtc WebRTC", "GO2RTC_WEBRTC_PORT", 8555),
    ]
    for nr, (name, schluessel, standard) in enumerate(liste_ports):
        vorschlag = int(env.get(schluessel, standard))
        if not port_frei(vorschlag) and str(vorschlag) == env.get(schluessel):
            info(f"Port {vorschlag} ({name}) ist belegt – vermutlich vom laufenden Dashboard, bleibt so")
        elif not port_frei(vorschlag):
            warnung(f"Port {vorschlag} ({name}) ist hier schon belegt")
            vorschlag = next((p for p in range(vorschlag + 1, vorschlag + 50) if port_frei(p)), vorschlag)
        if weiterleitung and nr > 0:
            ports[schluessel] = vorschlag  # nur innerhalb des Containers benutzt, nicht fragen
            continue
        text = f"Port {name}" + (" – diesen Port in TrueNAS weiterleiten" if weiterleitung else "")
        ports[schluessel] = int(zahl(text, vorschlag, minimum=1))
    if weiterleitung:
        info(f"In TrueNAS beim Container eine Weiterleitung (Proxy) anlegen: TCP, Host-Port {ports['CONTROLLER_PORT']} → Container-Port {ports['CONTROLLER_PORT']}")
    return {"ip": ip, "ports": ports, "weiterleitung": weiterleitung}


def frigate_holen(url: str, env: dict) -> tuple[dict | None, str, dict]:
    """Liest die Frigate-Konfiguration. Wechselt selbst auf HTTPS und fragt bei Bedarf nach dem Login.

    Gibt (Konfiguration oder None, endgültige URL, Zugangsdaten) zurück.
    """
    zugang = {"FRIGATE_BENUTZER": env.get("FRIGATE_BENUTZER", ""), "FRIGATE_PASSWORT": env.get("FRIGATE_PASSWORT", "")}
    cookie = None
    for _ in range(5):
        try:
            with http_anfrage(f"{url}/api/version", cookie=cookie) as r:
                version = r.read().decode().strip()
            gut(f"Frigate erreichbar (Version {version})")
            return http_json(f"{url}/api/config", cookie=cookie), url, zugang
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="ignore") if hasattr(e, "read") else ""
            if e.code == 400 and "HTTPS" in text and url.startswith("http://"):
                url = "https://" + url[len("http://"):]
                info(f"Der Port spricht HTTPS – versuche {url}")
                continue
            if e.code in (401, 403):
                info("Dieser Frigate-Port verlangt eine Anmeldung (Port mit Login, intern 8971).")
                zugang["FRIGATE_BENUTZER"] = frage("  Frigate-Benutzer", zugang["FRIGATE_BENUTZER"] or "admin", pflicht=True)
                zugang["FRIGATE_PASSWORT"] = geheim("  Frigate-Passwort", zugang["FRIGATE_PASSWORT"] or None)
                try:
                    with http_anfrage(f"{url}/api/login", daten={"user": zugang["FRIGATE_BENUTZER"], "password": zugang["FRIGATE_PASSWORT"]}) as r:
                        cookies = r.headers.get_all("Set-Cookie") or []
                    cookie = next((c.split(";")[0] for c in cookies if c.startswith("frigate_token=")), None)
                    if not cookie:
                        fehler("Anmeldung ohne Token-Antwort – ist das wirklich Frigate?")
                        return None, url, zugang
                    gut("Bei Frigate angemeldet")
                    continue
                except urllib.error.HTTPError as e2:
                    fehler(f"Anmeldung abgelehnt (HTTP {e2.code}) – Benutzer oder Passwort falsch")
                    zugang["FRIGATE_PASSWORT"] = ""
                    continue
            fehler(f"Frigate antwortet mit HTTP {e.code}")
            return None, url, zugang
        except (urllib.error.URLError, OSError, ValueError) as e:
            fehler(f"Frigate nicht erreichbar: {e}")
            return None, url, zugang
    return None, url, zugang


def schoener_titel(name: str) -> str:
    t = name.replace("_", " ").replace("-", " ").strip()
    for a, b in (("ae", "ä"), ("oe", "ö"), ("ue", "ü")):
        t = re.sub(rf"(?<=[a-z]){a}(?=[a-z]|$)", b, t)
    return t[:1].upper() + t[1:]


def frage_kameras(alt: dict, env: dict) -> tuple[dict, list[dict], dict[str, str], dict]:
    titel("4/9 Frigate und Kameras")
    info("Bei der TrueNAS-App: IP von TrueNAS und der Web-Port der App (z. B. 192.168.178.99:30193).")
    frigate_url = url_normal(frage("Adresse von Frigate (IP:Port oder URL)", (alt.get("frigate") or {}).get("url") or ""), 5000)
    frigate_cfg, zugang = None, {"FRIGATE_BENUTZER": "", "FRIGATE_PASSWORT": ""}
    if frigate_url:
        frigate_cfg, frigate_url, zugang = frigate_holen(frigate_url, env)
    while frigate_url and frigate_cfg is None and ja_nein("Andere Adresse versuchen?", True):
        frigate_url = url_normal(frage("Adresse von Frigate", frigate_url), 5000)
        frigate_cfg, frigate_url, zugang = frigate_holen(frigate_url, env)

    kameras: list[dict] = []
    streams: dict[str, str] = {}
    frigate_host = host_aus_url(frigate_url) if frigate_url else ""

    if frigate_cfg:
        f_kameras = list((frigate_cfg.get("cameras") or {}).keys())
        f_streams = (frigate_cfg.get("go2rtc") or {}).get("streams") or {}
        info(f"{len(f_kameras)} Kamera(s) in Frigate, {len(f_streams)} Stream(s) im go2rtc von Frigate")
        rtsp_port = 8554
        if f_streams:
            rtsp_port = int(zahl("RTSP-Port des go2rtc in Frigate", 8554, minimum=1))
        gewaehlt = mehrfachauswahl("Welche Kameras soll das Dashboard kennen", f_kameras)
        for i in gewaehlt:
            name = f_kameras[i]
            print()
            info(_f("1", f"Kamera '{name}'"))
            k = {"name": name, "titel": frage("  Anzeigename", schoener_titel(name))}
            k["aliase"] = liste("  Weitere Namen für Sprachbefehle", [])
            haupt, sub = _streams_fuer(name, f_streams, frigate_cfg["cameras"][name], frigate_host, rtsp_port)
            haupt = frage("  Hauptstream (RTSP-URL)", haupt, pflicht=True)
            sub = frage("  Substream für Mehrfachansicht (leer = Hauptstream)", sub or "")
            if ja_nein("  Sendet die Kamera H.265 (HEVC)?", False):
                info("  go2rtc wandelt in H.264 um (kostet CPU auf der VM)")
                haupt = f"ffmpeg:{haupt}#video=h264#width=1920"
                if sub:
                    sub = f"ffmpeg:{sub}#video=h264#width=1280"
            streams[name] = haupt
            if sub and sub != haupt:
                streams[f"{name}_sub"] = sub
                k["substream"] = f"{name}_sub"
            kameras.append(k)
    else:
        info("Kameras von Hand eintragen (leerer Name beendet).")
        while True:
            name = frage("Kamera-Name (klein, ohne Leerzeichen, z. B. haustuer)", "")
            if not name:
                break
            name = re.sub(r"[^a-z0-9_]+", "_", name.lower())
            k = {"name": name, "titel": frage("  Anzeigename", schoener_titel(name))}
            k["aliase"] = liste("  Weitere Namen für Sprachbefehle", [])
            streams[name] = frage("  Hauptstream (RTSP-URL)", "", pflicht=True)
            sub = frage("  Substream (leer = keiner)", "")
            if sub:
                streams[f"{name}_sub"] = sub
                k["substream"] = f"{name}_sub"
            kameras.append(k)

    gruppen: dict = {}
    if len(kameras) > 1:
        while ja_nein("Eine Kameragruppe anlegen (z. B. 'Außenkameras')?", not gruppen):
            gname = re.sub(r"[^a-z0-9_]+", "_", frage("  Gruppenname (z. B. aussen)", "aussen").lower())
            idx = mehrfachauswahl("  Kameras der Gruppe", [k["titel"] for k in kameras])
            gruppen[gname] = {
                "kameras": [kameras[i]["name"] for i in idx],
                "aliase": liste("  Namen für Sprachbefehle", ["Außenkameras"] if gname == "aussen" else []),
            }
    if not kameras:
        warnung("Keine Kameras eingetragen – das Dashboard zeigt dann nur Startbildschirm und God's Eye View.")
    return {"url": frigate_url or None, "cfg": frigate_cfg, "zugang": zugang}, kameras, streams, gruppen


def _streams_fuer(name: str, f_streams: dict, kamera_cfg: dict, host: str, port: int) -> tuple[str, str]:
    """Schlägt Haupt- und Substream vor: zuerst aus dem go2rtc von Frigate, sonst aus den Kamera-Eingängen."""
    if f_streams:
        namen = list(f_streams.keys())
        haupt = name if name in f_streams else next((s for s in namen if s.startswith(name) and "sub" not in s), None)
        sub = next((s for s in namen if s.startswith(name) and re.search(r"sub|low|detect|klein", s)), None)
        if haupt:
            return f"rtsp://{host}:{port}/{haupt}", (f"rtsp://{host}:{port}/{sub}" if sub else "")
    eingaenge = ((kamera_cfg.get("ffmpeg") or {}).get("inputs")) or []
    haupt = next((e.get("path") for e in eingaenge if "record" in (e.get("roles") or [])), None)
    sub = next((e.get("path") for e in eingaenge if "detect" in (e.get("roles") or [])), None)
    if haupt and "*" in haupt:
        warnung("Frigate zeigt das Kamera-Passwort nicht – bitte die URL vollständig eingeben")
        haupt = None
    if sub and "*" in sub:
        sub = None
    return haupt or "", (sub if sub and sub != haupt else "")


def frage_fernseher(alt: dict, kameras: list[dict]) -> tuple[dict, dict]:
    titel("5/9 Fernseher und Ereignisse")
    f = alt.get("fernseher", {})
    ziele = ["hdmi1", "hdmi2", "hdmi3", "hdmi4", "tv", "standby"]
    texte = ["HDMI 1", "HDMI 2", "HDMI 3", "HDMI 4", "Fernsehprogramm (tv)", "ausschalten (standby)"]
    alt_ziel = f.get("rueckgabe", "hdmi1")
    i = auswahl("Wohin soll der Fernseher nach 'Hermes, fertig' wechseln", texte, ziele.index(alt_ziel) if alt_ziel in ziele else 0)
    fernseher = {
        "rueckgabe": ziele[i],
        "anzeigezeit_min": zahl("Nach wie vielen Minuten automatisch zurück", float(f.get("anzeigezeit_min", 5)), 0.5, ganz=False),
    }

    e = alt.get("ereignis", {})
    ereignis: dict = {"aktiv": ja_nein("Bei Frigate-Erkennungen die Kamera automatisch zeigen?", e.get("aktiv", True))}
    if ereignis["aktiv"] and kameras:
        alt_k = e.get("kameras") or []
        vorgabe = [i for i, k in enumerate(kameras) if k["name"] in alt_k] or [0]
        idx = mehrfachauswahl("  Bei welchen Kameras", [k["titel"] for k in kameras], vorgabe)
        ereignis["kameras"] = [kameras[i]["name"] for i in idx]
        ereignis["objekte"] = liste("  Welche Objekte (Frigate-Labels)", e.get("objekte", ["person"]))
        ereignis["dauer_s"] = int(zahl("  Wie viele Sekunden anzeigen", e.get("dauer_s", 60), 5))
        ereignis["einschalten"] = ja_nein("  Fernseher dafür auch einschalten, wenn er aus ist?", e.get("einschalten", False))
    return fernseher, ereignis


def frage_mqtt(alt: dict, env: dict, frigate_cfg: dict | None) -> tuple[dict, dict]:
    titel("6/9 MQTT")
    m = alt.get("mqtt", {})
    fm = (frigate_cfg or {}).get("mqtt") or {}
    host = frage("MQTT-Broker (IP)", m.get("host") or fm.get("host") or "", pflicht=True)
    port = int(zahl("Port", m.get("port") or fm.get("port") or 1883, 1))
    if tcp_offen(host, port):
        gut(f"Broker {host}:{port} erreichbar")
    else:
        warnung(f"Broker {host}:{port} nicht erreichbar – Angaben trotzdem übernommen")
    benutzer = frage("Benutzer (leer = ohne Anmeldung)", env.get("MQTT_BENUTZER") or fm.get("user") or "")
    passwort = geheim("Passwort", env.get("MQTT_PASSWORT")) if benutzer else ""
    praefix = (fm.get("topic_prefix") or "frigate").strip("/")
    mqtt = {
        "host": host,
        "port": port,
        "benutzer": "${MQTT_BENUTZER}",
        "passwort": "${MQTT_PASSWORT}",
        "praefix": m.get("praefix", "hermes-tv"),
        "frigate_topic": f"{praefix}/events",
    }
    return mqtt, {"MQTT_BENUTZER": benutzer, "MQTT_PASSWORT": passwort}


# Vorschläge für den Startbildschirm: (Titel, Seite, Domains, Suchwörter, device_class, Einheit, Texte)
HA_PLAETZE = [
    ("Außentemperatur", "kopf", ["sensor"], ["temp", "aussen", "wetter", "outdoor"], ["temperature"], "°C", {}),
    ("Alarmanlage", "links", ["alarm_control_panel"], [], [], None,
     {"disarmed": "Unscharf", "armed_home": "Scharf (zu Hause)", "armed_away": "Scharf", "armed_night": "Scharf (Nacht)", "triggered": "AUSGELÖST"}),
    ("Haustür", "links", ["binary_sensor"], ["tuer", "tür", "door", "haustuer"], ["door", "opening"], None, {"off": "Geschlossen", "on": "Offen"}),
    ("Schloss", "links", ["lock"], [], [], None, {"locked": "Verriegelt", "unlocked": "Offen", "jammed": "Blockiert"}),
    ("Radar Zimmer", "links", ["binary_sensor"], ["radar", "presence", "anwesen", "zimmer"], ["occupancy", "presence", "motion"], None, {"off": "Leer", "on": "Anwesend"}),
    ("Bambu P2S", "links", ["sensor"], ["p2s", "bambu", "print_status", "drucker"], [], None, {}),
    ("GPU-Server", "rechts", ["sensor"], ["gpu", "v100", "nvidia"], [], "%", {}),
    ("TrueNAS Speicher", "rechts", ["sensor"], ["truenas", "pool", "nas"], [], "%", {}),
    ("Energie (Victron)", "rechts", ["sensor"], ["victron", "leistung", "power", "pv"], ["power"], "W", {}),
]


def _kandidaten(zustaende: list[dict], domains, woerter, klassen) -> list[dict]:
    treffer = []
    for z in zustaende:
        eid = z.get("entity_id", "")
        if eid.split(".")[0] not in domains:
            continue
        name = (z.get("attributes", {}).get("friendly_name") or "").lower()
        klasse = z.get("attributes", {}).get("device_class")
        punkte = sum(3 for w in woerter if w in eid.lower() or w in name) + (2 if klasse in klassen else 0)
        if punkte or not woerter:
            treffer.append((punkte, z))
    treffer.sort(key=lambda t: -t[0])
    return [z for _, z in treffer[:12]]


def frage_homeassistant(alt: dict, env: dict, standard_ort: str) -> tuple[dict, dict]:
    titel("7/9 Home Assistant (Werte für den Startbildschirm)")
    h = alt.get("homeassistant", {})
    if not ja_nein("Home Assistant anbinden?", True):
        return {"url": None, "token": "${HA_TOKEN}", "intervall_s": 15, "werte": []}, {"HA_TOKEN": env.get("HA_TOKEN", "")}
    url = url_normal(frage("Adresse von Home Assistant (IP oder URL)", h.get("url") or "", pflicht=True), 8123)
    info("Langzeit-Token: in Home Assistant unten links auf dein Profil → Sicherheit → Langlebige Zugangstoken → Token erstellen")
    token = geheim("Token", env.get("HA_TOKEN"))
    zustaende: list[dict] = []
    try:
        http_json(f"{url}/api/", token)
        zustaende = http_json(f"{url}/api/states", token, timeout=10)
        gut(f"Home Assistant erreichbar, {len(zustaende)} Entities")
    except urllib.error.HTTPError as e:
        fehler("Token wird abgelehnt (401)" if e.code == 401 else f"Fehler {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        fehler(f"Home Assistant nicht erreichbar: {e}")

    werte = []
    if zustaende:
        info("Für jeden Platz eine Entity wählen. 0 = weglassen, m = von Hand eintippen.")
        for platz_titel, seite, domains, woerter, klassen, einheit, texte in HA_PLAETZE:
            if platz_titel == "Außentemperatur":
                platz_titel = standard_ort or platz_titel
            kandidaten = _kandidaten(zustaende, domains, woerter, klassen)
            print()
            info(_f("1", f"{platz_titel} ({'oben' if seite == 'kopf' else seite})"))
            if not kandidaten:
                info("  keine passende Entity gefunden")
                eid = frage("  Entity von Hand (leer = weglassen)", "")
            else:
                for i, z in enumerate(kandidaten, 1):
                    name = z.get("attributes", {}).get("friendly_name", "")
                    zusatz = _f("37", f"{name} = {z.get('state')}")
                    print(f"   {i:>2}) {z['entity_id']}  {zusatz}")
                roh = frage("  Nummer (0 = weglassen, m = von Hand)", "0").lower()
                if roh == "m":
                    eid = frage("  Entity", "", pflicht=True)
                elif roh.isdigit() and 1 <= int(roh) <= len(kandidaten):
                    eid = kandidaten[int(roh) - 1]["entity_id"]
                else:
                    eid = ""
            if not eid:
                continue
            eintrag = {"titel": frage("  Titel auf dem Bildschirm", platz_titel), "entity": eid, "seite": seite}
            if einheit:
                eintrag["einheit"] = frage("  Einheit", einheit)
            if texte:
                eintrag["texte"] = texte
            werte.append(eintrag)

    while ja_nein("Weiteren eigenen Wert hinzufügen?", False):
        eintrag = {
            "titel": frage("  Titel", pflicht=True),
            "entity": frage("  Entity (z. B. sensor.xyz)", pflicht=True),
            "seite": ["links", "rechts", "kopf"][auswahl("  Wo", ["links (Haus)", "rechts (Systeme)", "oben (Kopfzeile)"])],
        }
        einheit = frage("  Einheit (leer = keine)", "")
        if einheit:
            eintrag["einheit"] = einheit
        werte.append(eintrag)

    return {"url": url, "token": "${HA_TOKEN}", "intervall_s": 15, "werte": werte}, {"HA_TOKEN": token}


def frage_renderer(env: dict, gpus: list[dict]) -> dict:
    titel("8/9 Renderer")
    werte = {}
    if gpus:
        idx = auswahl("Welche GPU rendert das Dashboard", [f"GPU {g['index']}: {g['name']}" for g in gpus],
                      next((i for i, g in enumerate(gpus) if g["index"] == env.get("GPU_INDEX", "0")), 0))
        werte["GPU_INDEX"] = gpus[idx]["index"]
        werte["RENDER_MODUS"] = "auto"
        werte["ENCODER"] = "auto"
    else:
        warnung("Ohne GPU läuft der Renderer mit Xvfb und x264 (mehr CPU-Last)")
        werte["GPU_INDEX"] = "0"
        werte["RENDER_MODUS"] = "xvfb"
        werte["ENCODER"] = "x264"
    werte["BITRATE"] = frage("Bitrate zum Pi (z. B. 5M)", env.get("BITRATE", "5M"))
    werte["LOG_LEVEL"] = env.get("LOG_LEVEL", "INFO")
    return werte


def frage_gev(alt: dict) -> dict:
    titel("9/9 God's Eye View (Phase 5, optional)")
    g = alt.get("gev", {})
    if not ja_nein("Läuft God's Eye View schon?", bool(g.get("url"))):
        return {"url": None, "ort_url_vorlage": None}
    return {
        "url": frage("Adresse von God's Eye View aus Sicht des Renderers", g.get("url") or "http://gev:5173"),
        "ort_url_vorlage": frage("Adresse mit {ort} zum direkten Öffnen eines Orts (leer = keine)", g.get("ort_url_vorlage") or "") or None,
    }


def server_konfigurieren() -> None:
    print(_f("1;36", "\n  HERMES TV-DASHBOARD · KONFIGURATOR\n"))
    info("Enter übernimmt den Vorschlag in [Klammern]. Abbrechen mit Strg+C, es wird erst am Ende geschrieben.")
    env = lies_env(WURZEL / ".env")
    alt = lies_alte_config()

    gpus = pruefe_voraussetzungen()
    allgemein = frage_allgemein(alt)
    netz = frage_netzwerk(env)
    frigate, kameras, streams, gruppen = frage_kameras(alt, env)
    fernseher, ereignis = frage_fernseher(alt, kameras)
    mqtt, mqtt_env = frage_mqtt(alt, env, frigate["cfg"])
    ha, ha_env = frage_homeassistant(alt, env, allgemein["ort"])
    renderer = frage_renderer(env, gpus)
    gev = frage_gev(alt)

    config = {
        "allgemein": allgemein,
        "kameras": kameras,
        "gruppen": gruppen,
        "fernseher": fernseher,
        "ereignis": ereignis,
        "mqtt": mqtt,
        "go2rtc": {"url": f"http://127.0.0.1:{netz['ports']['GO2RTC_API_PORT']}" if NATIV else "http://go2rtc:1984"},
        "frigate": {"url": frigate["url"], "benutzer": "${FRIGATE_BENUTZER}", "passwort": "${FRIGATE_PASSWORT}"},
        "homeassistant": ha,
        "gev": gev,
    }
    p = netz["ports"]
    innen = p if NATIV else {"GO2RTC_API_PORT": 1984, "GO2RTC_RTSP_PORT": 8554, "GO2RTC_WEBRTC_PORT": 8555}
    go2rtc = {
        "api": {"listen": f":{innen['GO2RTC_API_PORT']}", "origin": "*"},
        "rtsp": {"listen": f":{innen['GO2RTC_RTSP_PORT']}"},
        "webrtc": {"listen": f":{innen['GO2RTC_WEBRTC_PORT']}",
                   "candidates": [f"127.0.0.1:{p['GO2RTC_WEBRTC_PORT']}" if NATIV else f"{netz['ip']}:{p['GO2RTC_WEBRTC_PORT']}"]},
        "streams": {"hermes-tv": None, **streams},
    }
    neue_env = {**ha_env, **mqtt_env, **frigate["zugang"], **renderer, **{k: str(v) for k, v in netz["ports"].items()}}
    neue_env["OEFFENTLICHE_IP"] = netz["ip"]
    neue_env["WEITERLEITUNG"] = "1" if netz["weiterleitung"] else "0"
    if NATIV:
        neue_env["UI_URL"] = f"http://127.0.0.1:{p['CONTROLLER_PORT']}/ui/"
        neue_env["STREAM_ZIEL"] = f"rtsp://127.0.0.1:{p['GO2RTC_RTSP_PORT']}/hermes-tv"

    titel("Zusammenfassung")
    info(f"Kameras: {', '.join(k['titel'] for k in kameras) or 'keine'}")
    info(f"Fernseher zurück auf: {fernseher['rueckgabe']} nach {fernseher['anzeigezeit_min']} min")
    info(f"Werte auf dem Startbildschirm: {len(ha['werte'])}")
    info(f"Stream für den Pi: http://{netz['ip']}:{netz['ports']['CONTROLLER_PORT']}/stream.ts")
    info(f"MCP für Hermes:    http://{netz['ip']}:{netz['ports']['CONTROLLER_PORT']}/mcp")
    if not ja_nein("Dateien jetzt schreiben?", True):
        warnung("Nichts geschrieben.")
        return

    kopf = "# Erzeugt vom Konfigurator am " + time.strftime("%d.%m.%Y %H:%M") + ". Erneut ausführen: python3 konfigurator.py\n"
    sichern_und_schreiben(WURZEL / "config" / "hermes-tv.yaml", kopf + zu_yaml(config) + "\n")
    sichern_und_schreiben(WURZEL / "config" / "go2rtc.yaml", kopf + zu_yaml(go2rtc) + "\n")
    env_text = kopf + "".join(f"{k}={v}\n" for k, v in neue_env.items())
    sichern_und_schreiben(WURZEL / ".env", env_text, 0o600)

    pi_env = {
        "STREAM_URL": f"http://{netz['ip']}:{netz['ports']['CONTROLLER_PORT']}/stream.ts",
        "MQTT_HOST": mqtt["host"],
        "MQTT_PORT": str(mqtt["port"]),
        "MQTT_BENUTZER": mqtt_env["MQTT_BENUTZER"],
        "MQTT_PASSWORT": mqtt_env["MQTT_PASSWORT"],
        "MQTT_PRAEFIX": mqtt["praefix"],
        "CEC_GERAET": "/dev/cec0",
        "CEC_NAME": '"Hermes TV"',
        "STATUS_INTERVALL": "30",
    }
    sichern_und_schreiben(WURZEL / "pi" / "agent.env", "".join(f"{k}={v}\n" for k, v in pi_env.items()), 0o600)
    info("pi/agent.env ist für den Pi: dort 'sudo python3 konfigurator.py --pi' ausführen oder die Datei nach /etc/hermes-tv/agent.env kopieren.")

    if NATIV:
        if os.environ.get("HERMES_TV_INSTALL"):
            return  # install.sh startet die Dienste selbst
        if shutil.which("systemctl") and ja_nein("Dienste jetzt neu starten?", True):
            r = subprocess.run(["systemctl", "restart", "hermes-tv-go2rtc", "hermes-tv-controller", "hermes-tv-renderer"])
            gut("Dienste neu gestartet") if r.returncode == 0 else fehler("Neustart fehlgeschlagen – erst nativ/install.sh ausführen")
            info(f"Vorschau im Browser: http://{netz['ip']}:{p['CONTROLLER_PORT']}/ui/")
        return
    if shutil.which("docker") and ja_nein("Dashboard jetzt bauen und starten (docker compose up -d --build)?", True):
        subprocess.run(["docker", "compose", "up", "-d", "--build"], cwd=WURZEL)
        info("Logs ansehen: docker compose logs -f tv-renderer")
        info(f"Vorschau im Browser: http://{netz['ip']}:{netz['ports']['CONTROLLER_PORT']}/ui/")


# --- Raspberry Pi ----------------------------------------------------------------------------


def pi_konfigurieren(ausgabe: Path) -> None:
    print(_f("1;36", "\n  HERMES TV · PI-KONFIGURATOR\n"))
    env = lies_env(ausgabe)
    titel("Stream vom Server")
    stream = env.get("STREAM_URL", "")
    alt = urllib.parse.urlparse(stream.replace("rtsp://", "http://")) if stream else None
    server = frage("IP-Adresse des Dashboards (bei TrueNAS-Weiterleitung: IP von TrueNAS)", (alt.hostname if alt else "") or "", pflicht=True)
    port = int(zahl("Port des Dashboards", (alt.port if alt and stream.startswith("http") else None) or 6789, 1))
    gut("Server erreichbar") if tcp_offen(server, port) else warnung(f"{server}:{port} gerade nicht erreichbar")

    titel("MQTT")
    host = frage("MQTT-Broker (IP)", env.get("MQTT_HOST", ""), pflicht=True)
    mport = int(zahl("Port", int(env.get("MQTT_PORT", 1883)), 1))
    gut("Broker erreichbar") if tcp_offen(host, mport) else warnung("Broker gerade nicht erreichbar")
    benutzer = frage("Benutzer (leer = ohne Anmeldung)", env.get("MQTT_BENUTZER", ""))
    passwort = geheim("Passwort", env.get("MQTT_PASSWORT")) if benutzer else ""

    titel("CEC")
    geraete = sorted(str(p) for p in Path("/dev").glob("cec*"))
    if geraete:
        gut(f"CEC-Gerät gefunden: {', '.join(geraete)}")
    else:
        warnung("Kein /dev/cec* gefunden – ist dtoverlay=vc4-kms-v3d in config.txt aktiv?")
    cec_geraet = frage("CEC-Gerät", env.get("CEC_GERAET", geraete[0] if geraete else "/dev/cec0"))

    inhalt = (
        f"STREAM_URL=http://{server}:{port}/stream.ts\n"
        f"MQTT_HOST={host}\nMQTT_PORT={mport}\nMQTT_BENUTZER={benutzer}\nMQTT_PASSWORT={passwort}\n"
        f"MQTT_PRAEFIX={env.get('MQTT_PRAEFIX', 'hermes-tv')}\n"
        f"CEC_GERAET={cec_geraet}\nCEC_NAME=\"Hermes TV\"\nSTATUS_INTERVALL=30\n"
    )
    try:
        sichern_und_schreiben(ausgabe, inhalt, 0o640)
    except PermissionError:
        fehler(f"Keine Rechte für {ausgabe} – mit sudo starten.")
        sys.exit(1)
    if os.geteuid() == 0 and shutil.which("systemctl") and ja_nein("Dienste neu starten?", True):
        r = subprocess.run(["systemctl", "restart", "hermes-tv-agent", "hermes-tv-player"])
        gut("Dienste neu gestartet") if r.returncode == 0 else fehler("Neustart fehlgeschlagen – sind die Dienste installiert (pi/install.sh)?")


def main() -> None:
    p = argparse.ArgumentParser(description="Konfigurator für das Hermes TV-Dashboard")
    p.add_argument("--pi", action="store_true", help="Raspberry Pi einrichten statt des Servers")
    p.add_argument("--nativ", action="store_true", help="Installation ohne Docker (Container mit systemd, nativ/install.sh)")
    p.add_argument("--ausgabe", default="/etc/hermes-tv/agent.env", help="Zieldatei für --pi")
    args = p.parse_args()
    global NATIV
    NATIV = args.nativ
    try:
        if args.pi:
            pi_konfigurieren(Path(args.ausgabe))
        else:
            server_konfigurieren()
    except KeyboardInterrupt:
        print()
        warnung("Abgebrochen, nichts geschrieben.")
        sys.exit(130)


if __name__ == "__main__":
    main()
