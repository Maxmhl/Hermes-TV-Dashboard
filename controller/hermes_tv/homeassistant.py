"""Liest die Werte für den Startbildschirm aus Home Assistant (REST, nur lesend)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

import httpx

from .config import HAWert, HomeAssistant

log = logging.getLogger(__name__)


def formatiere(wert: HAWert, zustand: dict[str, Any] | None) -> dict[str, Any]:
    if zustand is None:
        text = "--"
    else:
        roh = zustand.get("attributes", {}).get(wert.attribut) if wert.attribut else zustand.get("state")
        if roh in (None, "unknown", "unavailable"):
            text = "--"
        else:
            text = wert.texte.get(str(roh), str(roh))
            if wert.einheit:
                text = f"{text} {wert.einheit}"
    return {"titel": wert.titel, "wert": text, "seite": wert.seite}


async def abfragen(cfg: HomeAssistant, client: httpx.AsyncClient) -> list[dict[str, Any]]:
    kopf = {"Authorization": f"Bearer {cfg.token}"}
    ergebnisse = []
    for w in cfg.werte:
        try:
            r = await client.get(f"{cfg.url.rstrip('/')}/api/states/{w.entity}", headers=kopf)
            zustand = r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            zustand = None
        ergebnisse.append(formatiere(w, zustand))
    return ergebnisse


async def schleife(cfg: HomeAssistant, weitergeben: Callable[[list[dict[str, Any]]], Awaitable[None]]) -> None:
    if not (cfg.url and cfg.token and cfg.werte):
        await weitergeben([formatiere(w, None) for w in cfg.werte])
        log.warning("Home Assistant nicht eingerichtet: Startbildschirm zeigt nur Platzhalter")
        return
    async with httpx.AsyncClient(timeout=5) as client:
        while True:
            try:
                await weitergeben(await abfragen(cfg, client))
            except Exception:
                log.exception("Abfrage von Home Assistant fehlgeschlagen")
            await asyncio.sleep(cfg.intervall_s)
