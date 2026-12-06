"""FastAPI-Anwendung: REST, WebSocket für die Oberfläche, MCP für Hermes."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import logging
import os
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__, einstellungen, homeassistant
from .config import Config
from .frigate import FrigateClient
from .mcp_werkzeuge import baue_mcp
from .mqtt_bruecke import MQTTBruecke
from .steuerung import Steuerung

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("hermes_tv")


class Verbindungen:
    """Alle offenen WebSockets der Oberfläche (normalerweise genau einer: der Renderer)."""

    def __init__(self) -> None:
        self.offen: set[WebSocket] = set()

    async def senden(self, daten: dict[str, Any]) -> None:
        for ws in list(self.offen):
            try:
                await ws.send_json(daten)
            except Exception:
                self.offen.discard(ws)


pfade = einstellungen.Pfade()
zugang = einstellungen.Zugang(pfade.zugang)
try:
    cfg = Config.model_validate(einstellungen.lade_daten(pfade))
except Exception:  # kaputte Datei: mit Standardwerten starten, damit die Einstellungsseite erreichbar bleibt
    logging.getLogger("hermes_tv").exception("Konfiguration fehlerhaft, starte mit Standardwerten")
    cfg = Config()
bruecke = MQTTBruecke(cfg.mqtt)
verbindungen = Verbindungen()
steuerung = Steuerung(cfg, bruecke, verbindungen.senden)
frigate = FrigateClient(cfg.frigate)
mcp = baue_mcp(lambda: steuerung)
mcp_app = mcp.streamable_http_app()


ha_aufgabe: asyncio.Task | None = None


async def dienste_starten() -> None:
    global ha_aufgabe
    bruecke.starten(asyncio.get_running_loop(), steuerung.frigate_ereignis, steuerung.melden)
    ha_aufgabe = asyncio.create_task(homeassistant.schleife(cfg.homeassistant, steuerung.ha_aktualisieren))


async def dienste_stoppen() -> None:
    if ha_aufgabe:
        ha_aufgabe.cancel()
    bruecke.stoppen()
    await frigate.schliessen()


async def anwenden(neu: Config) -> None:
    """Übernimmt eine neue Konfiguration ohne Neustart des Steuerdienstes."""
    global cfg
    await dienste_stoppen()
    cfg = neu
    steuerung.cfg = neu
    bruecke.cfg = neu.mqtt
    frigate.__init__(neu.frigate)
    await dienste_starten()
    await verbindungen.senden({"typ": "neu_laden"})  # Oberfläche holt sich ui-config und Kameras neu
    await steuerung.melden()


@contextlib.asynccontextmanager
async def lebensdauer(app: FastAPI):
    await dienste_starten()
    async with mcp.session_manager.run():
        log.info("Hermes TV-Steuerdienst %s läuft, %d Kamera(s) eingetragen", __version__, len(cfg.kameras))
        yield
    await dienste_stoppen()


app = FastAPI(title="Hermes TV-Dashboard", version=__version__, lifespan=lebensdauer)


# --- REST ---------------------------------------------------------------------


class AnzeigenAnfrage(BaseModel):
    ansicht: str
    kameras: list[str] | None = None
    ort: str | None = None
    dauer_s: float | None = None


class SprachAnfrage(BaseModel):
    status: str
    text: str | None = None


@app.get("/api/status")
async def status() -> dict[str, Any]:
    return steuerung.schnappschuss()


@app.get("/api/kameras")
async def kameras() -> dict[str, Any]:
    return {
        "kameras": [k.model_dump() for k in cfg.kameras],
        "gruppen": {n: g.model_dump() for n, g in cfg.gruppen.items()},
    }


@app.post("/api/anzeigen")
async def anzeigen(anfrage: AnzeigenAnfrage) -> dict[str, Any]:
    return await steuerung.anzeigen(anfrage.ansicht, anfrage.kameras, anfrage.ort, anfrage.dauer_s)


@app.post("/api/zurueck")
async def zurueck() -> dict[str, Any]:
    return await steuerung.zurueck()


@app.post("/api/fertig")
async def fertig() -> dict[str, Any]:
    return await steuerung.fertig()


@app.post("/api/tv/ein")
async def tv_ein() -> dict[str, Any]:
    return await steuerung.tv_ein()


@app.post("/api/tv/aus")
async def tv_aus() -> dict[str, Any]:
    return await steuerung.tv_aus()


@app.post("/api/sprache")
async def sprache(anfrage: SprachAnfrage) -> dict[str, Any]:
    return await steuerung.sprachstatus(anfrage.status, anfrage.text)


@app.get("/api/ui-config")
async def ui_config() -> dict[str, Any]:
    return {
        "go2rtc": cfg.go2rtc.url.rstrip("/"),
        "frigate": frigate.aktiv,
        "rueckgabe": cfg.fernseher.rueckgabe,
    }


@app.get("/api/frigate/vorschau/{ereignis_id}")
async def frigate_vorschau(ereignis_id: str) -> Response:
    """Vorschaubild eines Frigate-Ereignisses; der Steuerdienst meldet sich dafür bei Frigate an."""
    if not frigate.aktiv or not re.fullmatch(r"[A-Za-z0-9._-]+", ereignis_id):
        raise HTTPException(404)
    try:
        r = await frigate.holen(f"/api/events/{ereignis_id}/thumbnail.jpg")
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Frigate nicht erreichbar: {e}") from e
    if r.status_code != 200:
        raise HTTPException(r.status_code)
    return Response(r.content, media_type=r.headers.get("content-type", "image/jpeg"), headers={"Cache-Control": "max-age=3600"})


# --- Stream für den Pi über denselben Port ------------------------------------------


@app.get("/stream.ts")
async def stream_ts() -> StreamingResponse:
    """Reicht den Dashboard-Stream von go2rtc als MPEG-TS durch.

    So braucht der Pi nur den Port des Steuerdienstes (z. B. 6789), nicht zusätzlich den RTSP-Port.
    """
    client = httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=None))
    anfrage = client.build_request("GET", f"{cfg.go2rtc.url.rstrip('/')}/api/stream.ts", params={"src": "hermes-tv"})
    try:
        antwort = await client.send(anfrage, stream=True)
    except httpx.HTTPError as e:
        await client.aclose()
        raise HTTPException(502, f"go2rtc nicht erreichbar: {e}") from e
    if antwort.status_code != 200:
        await antwort.aclose()
        await client.aclose()
        raise HTTPException(502, f"go2rtc liefert keinen Stream (HTTP {antwort.status_code}) – läuft der Renderer?")

    async def daten():
        try:
            async for stueck in antwort.aiter_raw():
                yield stueck
        finally:
            await antwort.aclose()
            await client.aclose()

    return StreamingResponse(daten(), media_type="video/mp2t", headers={"Cache-Control": "no-store"})


# --- WebSocket für die Oberfläche -----------------------------------------------


@app.websocket("/ws")
async def ws(websocket: WebSocket) -> None:
    await websocket.accept()
    verbindungen.offen.add(websocket)
    await websocket.send_json(steuerung.schnappschuss())
    try:
        while True:
            text = await websocket.receive_text()  # Pings und die Renderer-Meldung
            if text.startswith("{"):
                try:
                    daten = json.loads(text)
                except ValueError:
                    continue
                if daten.get("typ") == "renderer":
                    steuerung.renderer = {"webgl": str(daten.get("webgl", ""))[:200]}
                    log.info("Oberfläche meldet WebGL-Renderer: %s", steuerung.renderer["webgl"])
    except WebSocketDisconnect:
        pass
    finally:
        verbindungen.offen.discard(websocket)


# --- Einstellungen (Weboberfläche unter /einstellungen/) ----------------------------


def angemeldet(request: Request) -> None:
    if not zugang.sitzung_gueltig(request.cookies.get(einstellungen.Zugang.COOKIE)):
        raise HTTPException(401, "Nicht angemeldet")


class PasswortAnfrage(BaseModel):
    passwort: str
    neues_passwort: str | None = None


@app.get("/api/einstellungen/zugang")
async def zugang_status(request: Request) -> dict[str, Any]:
    return {
        "eingerichtet": zugang.eingerichtet,
        "angemeldet": zugang.sitzung_gueltig(request.cookies.get(einstellungen.Zugang.COOKIE)),
    }


@app.post("/api/einstellungen/zugang")
async def anmelden(anfrage: PasswortAnfrage, request: Request) -> JSONResponse:
    if not zugang.eingerichtet:
        if len(anfrage.passwort) < 6:
            raise HTTPException(400, "Das Passwort muss mindestens 6 Zeichen haben")
        zugang.setzen(anfrage.passwort)
        log.info("Passwort für die Einstellungsseite gesetzt")
    elif not zugang.pruefen(anfrage.passwort):
        await asyncio.sleep(1)
        raise HTTPException(403, "Falsches Passwort")
    elif anfrage.neues_passwort:
        if len(anfrage.neues_passwort) < 6:
            raise HTTPException(400, "Das neue Passwort muss mindestens 6 Zeichen haben")
        zugang.setzen(anfrage.neues_passwort)
    antwort = JSONResponse({"ok": True})
    antwort.set_cookie(einstellungen.Zugang.COOKIE, zugang.sitzung(), max_age=einstellungen.Zugang.DAUER,
                       httponly=True, samesite="strict")
    return antwort


@app.post("/api/einstellungen/abmelden")
async def abmelden() -> JSONResponse:
    antwort = JSONResponse({"ok": True})
    antwort.delete_cookie(einstellungen.Zugang.COOKIE)
    return antwort


@app.get("/api/einstellungen", dependencies=[Depends(angemeldet)])
async def einstellungen_lesen() -> dict[str, Any]:
    return {
        "config": einstellungen.maskieren(cfg.model_dump(mode="json")),
        "system": {**einstellungen.system_info(pfade), "renderer": steuerung.renderer, "tv": bruecke.status},
    }


@app.put("/api/einstellungen", dependencies=[Depends(angemeldet)])
async def einstellungen_speichern(anfrage: Request) -> dict[str, Any]:
    daten = await anfrage.json()
    controller_port = int(daten.pop("controller_port", 0) or einstellungen.system_info(pfade)["controller_port"])
    neu_roh = einstellungen.entmaskieren(daten.get("config") or {}, cfg.model_dump(mode="json"))
    try:
        neu = Config.model_validate(neu_roh)
    except Exception as e:  # pydantic.ValidationError
        raise HTTPException(422, f"Ungültige Einstellungen: {e}") from e

    geaendert = einstellungen.speichern(pfade, neu, controller_port)
    await anwenden(neu)
    aktionen = []
    if geaendert["go2rtc"]:
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                await c.post(f"{neu.go2rtc.url.rstrip('/')}/api/restart")
            aktionen.append("go2rtc neu gestartet")
        except httpx.HTTPError:
            aktionen.append("go2rtc nicht erreichbar – bitte neu starten")
    if geaendert["renderer"] and pfade.modus == "nativ":
        aktionen.append("Renderer startet neu" if einstellungen.systemctl("hermes-tv-renderer") else "Renderer bitte neu starten")
    if geaendert["port"] and pfade.modus == "nativ":
        einstellungen.systemctl("hermes-tv-controller", verzoegerung=1.5)
        aktionen.append(f"Steuerdienst wechselt auf Port {controller_port}")
    log.info("Einstellungen gespeichert: %s", ", ".join(aktionen) or "nur Steuerdienst")
    return {"ok": True, "aktionen": aktionen}


class FrigateTest(BaseModel):
    url: str
    benutzer: str | None = None
    passwort: str | None = None
    rtsp_port: int = 8554


@app.post("/api/einstellungen/test/frigate", dependencies=[Depends(angemeldet)])
async def test_frigate(t: FrigateTest) -> dict[str, Any]:
    passwort = cfg.frigate.passwort if t.passwort == einstellungen.GEHEIM else t.passwort
    return await einstellungen.frigate_testen(t.url, t.benutzer, passwort, t.rtsp_port)


class HATest(BaseModel):
    url: str
    token: str | None = None


@app.post("/api/einstellungen/test/ha", dependencies=[Depends(angemeldet)])
async def test_ha(t: HATest) -> dict[str, Any]:
    token = cfg.homeassistant.token if t.token == einstellungen.GEHEIM else t.token
    return await einstellungen.ha_testen(t.url, token)


class MQTTTest(BaseModel):
    host: str
    port: int = 1883
    benutzer: str | None = None
    passwort: str | None = None


@app.post("/api/einstellungen/test/mqtt", dependencies=[Depends(angemeldet)])
async def test_mqtt(t: MQTTTest) -> dict[str, Any]:
    passwort = cfg.mqtt.passwort if t.passwort == einstellungen.GEHEIM else t.passwort
    return await einstellungen.mqtt_testen(t.host, t.port, t.benutzer, passwort)


@app.get("/api/einstellungen/pi.env", dependencies=[Depends(angemeldet)])
async def pi_env(request: Request) -> PlainTextResponse:
    adresse = cfg.netz.adresse or request.headers.get("host", "")
    m = cfg.mqtt
    text = (
        f"STREAM_URL=http://{adresse}/stream.ts\n"
        f"MQTT_HOST={m.host or ''}\nMQTT_PORT={m.port}\nMQTT_BENUTZER={m.benutzer or ''}\nMQTT_PASSWORT={m.passwort or ''}\n"
        f"MQTT_PRAEFIX={m.praefix}\nCEC_GERAET=/dev/cec0\nCEC_NAME=\"Hermes TV\"\nSTATUS_INTERVALL=30\n"
    )
    return PlainTextResponse(text)


# --- Oberfläche und MCP ---------------------------------------------------------

ui_pfad = Path(os.environ.get("HERMES_TV_UI", Path(__file__).resolve().parents[2] / "ui"))
if ui_pfad.is_dir():
    app.mount("/ui", StaticFiles(directory=ui_pfad, html=True), name="ui")
if (ui_pfad / "einstellungen").is_dir():
    app.mount("/einstellungen", StaticFiles(directory=ui_pfad / "einstellungen", html=True), name="einstellungen")


@app.get("/", include_in_schema=False)
async def wurzel() -> RedirectResponse:
    return RedirectResponse("/einstellungen/")


@app.get("/einstellungen", include_in_schema=False)
async def einstellungen_ohne_strich() -> RedirectResponse:
    return RedirectResponse("/einstellungen/")


# Muss als Letztes kommen: die MCP-App bedient /mcp und alles, was oben nicht passt.
app.mount("/", mcp_app)
