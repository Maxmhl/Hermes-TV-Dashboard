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
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__, homeassistant
from .config import lade_config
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


cfg = lade_config()
bruecke = MQTTBruecke(cfg.mqtt)
verbindungen = Verbindungen()
steuerung = Steuerung(cfg, bruecke, verbindungen.senden)
frigate = FrigateClient(cfg.frigate)
mcp = baue_mcp(lambda: steuerung)
mcp_app = mcp.streamable_http_app()


@contextlib.asynccontextmanager
async def lebensdauer(app: FastAPI):
    loop = asyncio.get_running_loop()
    bruecke.starten(loop, steuerung.frigate_ereignis, steuerung.melden)
    ha = asyncio.create_task(homeassistant.schleife(cfg.homeassistant, steuerung.ha_aktualisieren))
    async with mcp.session_manager.run():
        log.info("Hermes TV-Steuerdienst %s läuft, %d Kamera(s) eingetragen", __version__, len(cfg.kameras))
        yield
    ha.cancel()
    bruecke.stoppen()
    await frigate.schliessen()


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


# --- Oberfläche und MCP ---------------------------------------------------------

ui_pfad = Path(os.environ.get("HERMES_TV_UI", Path(__file__).resolve().parents[2] / "ui"))
if ui_pfad.is_dir():
    app.mount("/ui", StaticFiles(directory=ui_pfad, html=True), name="ui")


@app.get("/", include_in_schema=False)
async def wurzel() -> RedirectResponse:
    return RedirectResponse("/ui/")


# Muss als Letztes kommen: die MCP-App bedient /mcp und alles, was oben nicht passt.
app.mount("/", mcp_app)
