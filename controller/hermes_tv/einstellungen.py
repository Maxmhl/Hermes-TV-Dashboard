"""Einstellungen: Laden, Speichern, Passwortschutz und Verbindungstests für die Weboberfläche."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml

from .config import Config, _ersetze_variablen

GEHEIM = "••••••••"  # Platzhalter für gesetzte Passwörter in der Oberfläche
GEHEIME_FELDER = [("mqtt", "passwort"), ("homeassistant", "token"), ("frigate", "passwort")]
RENDERER_ENV = {"modus": "RENDER_MODUS", "encoder": "ENCODER", "gpu_index": "GPU_INDEX", "bitrate": "BITRATE", "fps": "FPS"}


class Pfade:
    def __init__(self) -> None:
        self.config = Path(os.environ.get("HERMES_TV_CONFIG", "/config/hermes-tv.yaml"))
        self.go2rtc = Path(os.environ.get("HERMES_TV_GO2RTC", str(self.config.with_name("go2rtc.yaml"))))
        env = os.environ.get("HERMES_TV_ENV")
        self.env = Path(env) if env else None
        self.zugang = self.config.with_name("zugang.json")
        self.modus = os.environ.get("HERMES_TV_MODUS", "nativ" if self.env else "docker")


# --- Laden und Speichern ---------------------------------------------------------------------


def lade_daten(p: Pfade) -> dict[str, Any]:
    """Konfiguration als dict, mit ersetzten ${VAR} und Kameraquellen aus einer vorhandenen go2rtc.yaml."""
    daten: dict[str, Any] = {}
    if p.config.exists():
        daten = yaml.safe_load(_ersetze_variablen(p.config.read_text(encoding="utf-8"))) or {}
    # Ältere Konfigurationen hatten die Kameraquellen nur in go2rtc.yaml
    if p.go2rtc.exists():
        try:
            streams = (yaml.safe_load(p.go2rtc.read_text(encoding="utf-8")) or {}).get("streams") or {}
        except yaml.YAMLError:
            streams = {}
        for k in daten.get("kameras") or []:
            if not k.get("quelle") and isinstance(streams.get(k.get("name")), str):
                k["quelle"] = streams[k["name"]]
            sub = k.get("substream")
            if sub and not k.get("substream_quelle") and isinstance(streams.get(sub), str):
                k["substream_quelle"] = streams[sub]
    return Config.model_validate(daten).model_dump()


def maskieren(daten: dict[str, Any]) -> dict[str, Any]:
    daten = json.loads(json.dumps(daten))
    for bereich, feld in GEHEIME_FELDER:
        if daten.get(bereich, {}).get(feld):
            daten[bereich][feld] = GEHEIM
    return daten


def entmaskieren(neu: dict[str, Any], alt: dict[str, Any]) -> dict[str, Any]:
    for bereich, feld in GEHEIME_FELDER:
        if neu.get(bereich, {}).get(feld) == GEHEIM:
            neu[bereich][feld] = alt.get(bereich, {}).get(feld)
    return neu


def go2rtc_daten(cfg: Config) -> dict[str, Any]:
    api_port = urlparse(cfg.go2rtc.url).port or 1984
    streams: dict[str, Any] = {"hermes-tv": None}
    for k in cfg.kameras:
        if k.quelle:
            streams[k.name] = k.quelle
        if k.substream and k.substream_quelle:
            streams[k.substream] = k.substream_quelle
    return {
        "api": {"listen": f":{api_port}", "origin": "*"},
        "rtsp": {"listen": f":{cfg.go2rtc.rtsp_port}"},
        "webrtc": {"listen": f":{cfg.go2rtc.webrtc_port}", "candidates": [f"127.0.0.1:{cfg.go2rtc.webrtc_port}"]},
        "streams": streams,
    }


def lies_env(pfad: Path | None) -> dict[str, str]:
    werte: dict[str, str] = {}
    if pfad and pfad.exists():
        for zeile in pfad.read_text(encoding="utf-8").splitlines():
            if "=" in zeile and not zeile.lstrip().startswith("#"):
                k, v = zeile.split("=", 1)
                werte[k.strip()] = v.strip().strip('"')
    return werte


def env_werte(cfg: Config, controller_port: int) -> dict[str, str]:
    r = cfg.renderer
    api_port = urlparse(cfg.go2rtc.url).port or 1984
    return {
        "CONTROLLER_PORT": str(controller_port),
        "RENDER_MODUS": r.modus,
        "ENCODER": r.encoder,
        "GPU_INDEX": str(r.gpu_index),
        "BITRATE": r.bitrate,
        "FPS": str(r.fps),
        "GO2RTC_API_PORT": str(api_port),
        "GO2RTC_RTSP_PORT": str(cfg.go2rtc.rtsp_port),
        "GO2RTC_WEBRTC_PORT": str(cfg.go2rtc.webrtc_port),
        "UI_URL": f"http://127.0.0.1:{controller_port}/ui/",
        "STREAM_ZIEL": f"rtsp://127.0.0.1:{cfg.go2rtc.rtsp_port}/hermes-tv",
    }


def _schreiben(pfad: Path, text: str, modus: int = 0o600) -> None:
    pfad.parent.mkdir(parents=True, exist_ok=True)
    tmp = pfad.with_suffix(pfad.suffix + ".neu")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, modus)
    tmp.replace(pfad)


def speichern(p: Pfade, cfg: Config, controller_port: int) -> dict[str, bool]:
    """Schreibt hermes-tv.yaml, go2rtc.yaml und (nativ) .env. Gibt zurück, was sich geändert hat."""
    geaendert = {"go2rtc": False, "renderer": False, "port": False}
    kopf = "# Verwaltet über die Einstellungsseite (/einstellungen/). Änderungen hier werden dort überschrieben.\n"

    daten = cfg.model_dump(mode="json")
    _schreiben(p.config, kopf + yaml.safe_dump(daten, allow_unicode=True, sort_keys=False))

    g2 = kopf + yaml.safe_dump(go2rtc_daten(cfg), allow_unicode=True, sort_keys=False)
    if not p.go2rtc.exists() or p.go2rtc.read_text(encoding="utf-8") != g2:
        _schreiben(p.go2rtc, g2, 0o644)
        geaendert["go2rtc"] = True

    if p.env:
        alt = lies_env(p.env)
        neu = {**alt, **env_werte(cfg, controller_port)}
        renderer_schluessel = [*RENDERER_ENV.values(), "UI_URL", "STREAM_ZIEL"]
        geaendert["renderer"] = any(alt.get(k) != neu.get(k) for k in renderer_schluessel)
        geaendert["port"] = alt.get("CONTROLLER_PORT") not in (None, neu["CONTROLLER_PORT"])
        if neu != alt:
            _schreiben(p.env, "".join(f"{k}={v}\n" for k, v in neu.items()))
    return geaendert


def systemctl(*dienste: str, verzoegerung: float = 0) -> bool:
    if not shutil.which("systemctl"):
        return False
    befehl = ["systemctl", "restart", *dienste]
    if verzoegerung:
        subprocess.Popen(["sh", "-c", f"sleep {verzoegerung}; {' '.join(befehl)}"], start_new_session=True)
        return True
    return subprocess.run(befehl, capture_output=True).returncode == 0


# --- Passwortschutz ---------------------------------------------------------------------------


class Zugang:
    """Ein Passwort für die Einstellungsseite, gespeichert als PBKDF2-Hash neben der Konfiguration."""

    COOKIE = "hermes_tv_sitzung"
    DAUER = 30 * 24 * 3600

    def __init__(self, pfad: Path) -> None:
        self.pfad = pfad

    def _lesen(self) -> dict[str, str]:
        try:
            return json.loads(self.pfad.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    @property
    def eingerichtet(self) -> bool:
        return bool(self._lesen().get("hash"))

    @staticmethod
    def _hash(passwort: str, salz: bytes) -> str:
        return base64.b64encode(hashlib.pbkdf2_hmac("sha256", passwort.encode(), salz, 200_000)).decode()

    def setzen(self, passwort: str) -> None:
        salz = secrets.token_bytes(16)
        daten = {"salz": base64.b64encode(salz).decode(), "hash": self._hash(passwort, salz), "schluessel": secrets.token_hex(32)}
        _schreiben(self.pfad, json.dumps(daten))

    def pruefen(self, passwort: str) -> bool:
        d = self._lesen()
        if not d.get("hash"):
            return False
        return hmac.compare_digest(d["hash"], self._hash(passwort, base64.b64decode(d["salz"])))

    def sitzung(self) -> str:
        bis = str(int(time.time()) + self.DAUER)
        sig = hmac.new(self._lesen()["schluessel"].encode(), bis.encode(), "sha256").hexdigest()
        return f"{bis}.{sig}"

    def sitzung_gueltig(self, wert: str | None) -> bool:
        d = self._lesen()
        if not wert or "." not in wert or not d.get("schluessel"):
            return False
        bis, sig = wert.split(".", 1)
        soll = hmac.new(d["schluessel"].encode(), bis.encode(), "sha256").hexdigest()
        return hmac.compare_digest(sig, soll) and bis.isdigit() and int(bis) > time.time()


# --- Verbindungstests ------------------------------------------------------------------------------


def _url(roh: str, standard_port: int) -> str:
    roh = (roh or "").strip().rstrip("/")
    if not roh:
        return ""
    if "://" not in roh:
        roh = f"http://{roh}"
    u = urlparse(roh)
    if u.port is None:
        roh = f"{u.scheme}://{u.hostname}:{standard_port}{u.path}"
    return roh


async def frigate_testen(url: str, benutzer: str | None, passwort: str | None, rtsp_port: int = 8554) -> dict[str, Any]:
    url = _url(url, 5000)
    if not url:
        return {"ok": False, "fehler": "Keine Adresse angegeben"}
    letzter_fehler = "Frigate nicht erreichbar"
    for _ in range(2):
        async with httpx.AsyncClient(verify=False, timeout=8, follow_redirects=True) as c:
            try:
                r = await c.get(f"{url}/api/version")
            except httpx.HTTPError as e:
                letzter_fehler = f"Frigate nicht erreichbar: {e or type(e).__name__}"
                if url.startswith("http://"):  # Port spricht HTTPS und schließt die Verbindung
                    url = "https://" + url[7:]
                    continue
                return {"ok": False, "url": url, "fehler": letzter_fehler}
            if r.status_code == 400 and "HTTPS" in r.text and url.startswith("http://"):
                url = "https://" + url[7:]
                continue
            try:
                if r.status_code in (401, 403):
                    if not benutzer:
                        return {"ok": False, "url": url, "login_noetig": True,
                                "fehler": "Dieser Port verlangt eine Anmeldung – Frigate-Benutzer und Passwort eintragen"}
                    login = await c.post(f"{url}/api/login", json={"user": benutzer, "password": passwort or ""})
                    if login.status_code >= 400:
                        return {"ok": False, "url": url, "login_noetig": True, "fehler": "Anmeldung abgelehnt – Benutzer oder Passwort falsch"}
                    r = await c.get(f"{url}/api/version")
                if r.status_code != 200:
                    return {"ok": False, "url": url, "fehler": f"Frigate antwortet mit HTTP {r.status_code}"}
                version = r.text.strip()
                fcfg = (await c.get(f"{url}/api/config")).json()
            except (httpx.HTTPError, ValueError) as e:
                return {"ok": False, "url": url, "fehler": f"Fehler beim Lesen von Frigate: {e or type(e).__name__}"}
        break
    else:
        return {"ok": False, "url": url, "fehler": letzter_fehler}

    host = urlparse(url).hostname
    streams = list(((fcfg.get("go2rtc") or {}).get("streams") or {}).keys())
    kameras = []
    for name in (fcfg.get("cameras") or {}):
        haupt = name if name in streams else next((s for s in streams if s.startswith(name) and "sub" not in s), None)
        sub = next((s for s in streams if s.startswith(name) and re.search(r"sub|low|detect|klein", s)), None)
        kameras.append({
            "name": name,
            "quelle": f"rtsp://{host}:{rtsp_port}/{haupt}" if haupt else "",
            "substream_quelle": f"rtsp://{host}:{rtsp_port}/{sub}" if sub else "",
        })
    m = fcfg.get("mqtt") or {}
    return {
        "ok": True, "url": url, "version": version, "kameras": kameras,
        "mqtt": {"host": m.get("host"), "port": m.get("port"), "benutzer": m.get("user"),
                 "frigate_topic": f"{(m.get('topic_prefix') or 'frigate').strip('/')}/events"},
    }


async def ha_testen(url: str, token: str | None) -> dict[str, Any]:
    url = _url(url, 8123)
    if not url or not token:
        return {"ok": False, "fehler": "Adresse und Token angeben"}
    try:
        async with httpx.AsyncClient(verify=False, timeout=10) as c:
            r = await c.get(f"{url}/api/states", headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as e:
        return {"ok": False, "url": url, "fehler": f"Home Assistant nicht erreichbar: {e}"}
    if r.status_code == 401:
        return {"ok": False, "url": url, "fehler": "Token wird abgelehnt"}
    if r.status_code != 200:
        return {"ok": False, "url": url, "fehler": f"Home Assistant antwortet mit HTTP {r.status_code}"}
    entities = [
        {"entity": z["entity_id"], "name": z.get("attributes", {}).get("friendly_name", ""), "zustand": z.get("state"),
         "einheit": z.get("attributes", {}).get("unit_of_measurement"), "klasse": z.get("attributes", {}).get("device_class")}
        for z in r.json()
    ]
    entities.sort(key=lambda e: e["entity"])
    return {"ok": True, "url": url, "anzahl": len(entities), "entities": entities}


async def mqtt_testen(host: str, port: int, benutzer: str | None, passwort: str | None) -> dict[str, Any]:
    if not host:
        return {"ok": False, "fehler": "Kein Broker angegeben"}

    def versuch() -> dict[str, Any]:
        import paho.mqtt.client as mqtt

        ergebnis: dict[str, Any] = {}
        fertig = __import__("threading").Event()

        def verbunden(client, userdata, flags, reason_code, properties=None):  # noqa: ANN001
            ergebnis["code"] = str(reason_code)
            ergebnis["ok"] = not getattr(reason_code, "is_failure", False)
            fertig.set()

        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"hermes-tv-test-{secrets.token_hex(3)}")
        if benutzer:
            c.username_pw_set(benutzer, passwort)
        c.on_connect = verbunden
        try:
            c.connect(host, int(port), keepalive=10)
        except OSError as e:
            return {"ok": False, "fehler": f"Broker nicht erreichbar: {e}"}
        c.loop_start()
        fertig.wait(6)
        c.loop_stop()
        c.disconnect()
        if "ok" not in ergebnis:
            return {"ok": False, "fehler": "Keine Antwort vom Broker"}
        if not ergebnis["ok"]:
            return {"ok": False, "fehler": f"Broker lehnt ab: {ergebnis['code']}"}
        return {"ok": True}

    return await asyncio.to_thread(versuch)


def system_info(p: Pfade) -> dict[str, Any]:
    gpus = []
    if shutil.which("nvidia-smi"):
        r = subprocess.run(["nvidia-smi", "--query-gpu=index,name,memory.total,driver_version", "--format=csv,noheader"],
                           capture_output=True, text=True)
        for zeile in r.stdout.strip().splitlines():
            t = [x.strip() for x in zeile.split(",")]
            if len(t) >= 4:
                gpus.append({"index": int(t[0]), "name": t[1], "speicher": t[2], "treiber": t[3]})
    env = lies_env(p.env)
    return {
        "modus": p.modus,
        "gpus": gpus,
        "controller_port": int(env.get("CONTROLLER_PORT") or os.environ.get("CONTROLLER_PORT") or 8080),
        "hostname": socket.gethostname(),
    }
