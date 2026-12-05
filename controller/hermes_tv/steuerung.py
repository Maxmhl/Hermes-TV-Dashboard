"""Zustand des Dashboards: welche Ansicht läuft, wann der Fernseher zurückgegeben wird."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Protocol

from .config import Config, finde_kameras

log = logging.getLogger(__name__)

ANSICHTEN = ("start", "kamera", "mehrfach", "gev", "kombi", "ereignis", "test")
SPRACHSTATUS = ("bereit", "hoert_zu", "denkt", "spricht")


class Fernsehsteuerung(Protocol):
    """Schickt CEC-Befehle an den Pi (über MQTT) und kennt dessen letzten Status."""

    async def befehl(self, cmd: str, **daten: Any) -> None: ...

    @property
    def status(self) -> dict[str, Any]: ...


@dataclass
class Anzeige:
    ansicht: str = "start"
    kameras: list[str] = field(default_factory=list)
    ort: str | None = None
    gev_url: str | None = None
    ereignis: dict[str, Any] | None = None
    seit: float = field(default_factory=time.time)
    bis: float | None = None


class Steuerung:
    def __init__(
        self,
        cfg: Config,
        tv: Fernsehsteuerung,
        senden: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self.cfg = cfg
        self.tv = tv
        self._senden = senden
        self.anzeige = Anzeige()
        self.ha_werte: list[dict[str, Any]] = []
        self.ereignisse: list[dict[str, Any]] = []
        self.sprache: dict[str, Any] = {"status": "bereit", "text": ""}
        self.renderer: dict[str, Any] = {}
        self._timer: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    # --- Zustand für Oberfläche und Werkzeuge ---------------------------------

    def schnappschuss(self) -> dict[str, Any]:
        a = self.anzeige
        kameras = []
        for name in a.kameras:
            k = self.cfg.kamera(name)
            if k:
                kameras.append({"name": k.name, "titel": k.anzeigename, "substream": k.substream or k.name})
        return {
            "typ": "zustand",
            "ansicht": a.ansicht,
            "kameras": kameras,
            "ort": a.ort,
            "gev_url": a.gev_url,
            "ereignis": a.ereignis,
            "seit": a.seit,
            "bis": a.bis,
            "rueckgabe": self.cfg.fernseher.rueckgabe,
            "ha": self.ha_werte,
            "ereignisse": self.ereignisse,
            "sprache": self.sprache,
            "tv": self.tv.status,
            "renderer": self.renderer,
            "name": self.cfg.allgemein.name,
            "ort_zuhause": self.cfg.allgemein.ort,
        }

    async def melden(self) -> None:
        if self._senden:
            try:
                await self._senden(self.schnappschuss())
            except Exception:  # Oberfläche darf die Steuerung nie blockieren
                log.exception("Senden an die Oberfläche fehlgeschlagen")

    # --- Befehle ---------------------------------------------------------------

    async def anzeigen(
        self,
        ansicht: str,
        kameras: list[str] | None = None,
        ort: str | None = None,
        dauer_s: float | None = None,
    ) -> dict[str, Any]:
        ansicht = (ansicht or "").strip().lower()
        if ansicht not in ANSICHTEN:
            return {"ok": False, "fehler": f"Unbekannte Ansicht '{ansicht}'. Möglich: {', '.join(ANSICHTEN)}"}

        gefunden, unbekannt = finde_kameras(self.cfg, kameras or [])
        if unbekannt:
            bekannt = ", ".join(k.anzeigename for k in self.cfg.kameras) or "keine"
            return {"ok": False, "fehler": f"Kamera(s) nicht gefunden: {', '.join(unbekannt)}. Bekannt: {bekannt}"}

        if ansicht in ("kamera", "mehrfach", "ereignis") and not gefunden:
            return {"ok": False, "fehler": "Für diese Ansicht muss mindestens eine Kamera genannt werden."}
        if ansicht == "kamera" and len(gefunden) > 1:
            ansicht = "mehrfach"
        if ansicht == "mehrfach" and len(gefunden) == 1:
            ansicht = "kamera"

        gev_url = None
        if ansicht in ("gev", "kombi"):
            gev_url = self._gev_url(ort)
            if not gev_url:
                return {"ok": False, "fehler": "God's Eye View ist nicht eingerichtet (gev.url in der Konfiguration fehlt)."}

        async with self._lock:
            self.anzeige = Anzeige(
                ansicht=ansicht,
                kameras=[k.name for k in gefunden],
                ort=ort,
                gev_url=gev_url,
            )
            if ansicht == "start":
                self._timer_stoppen()
            else:
                await self._fernseher_holen()
                self._timer_starten(dauer_s if dauer_s else self.cfg.fernseher.anzeigezeit_min * 60)
        await self.melden()
        return {"ok": True, "ansicht": ansicht, "kameras": [k.anzeigename for k in gefunden], "bis": self.anzeige.bis}

    async def zurueck(self) -> dict[str, Any]:
        """Zurück zum Startbildschirm, der Fernseher bleibt auf dem Pi."""
        return await self.anzeigen("start")

    async def fertig(self) -> dict[str, Any]:
        """Startbildschirm und Fernseher auf den Standard-Eingang zurückgeben."""
        async with self._lock:
            self._timer_stoppen()
            self.anzeige = Anzeige()
        ziel = self.cfg.fernseher.rueckgabe
        if ziel == "standby":
            await self.tv.befehl("standby")
        else:
            await self.tv.befehl("eingang", eingang=ziel)
        await self.melden()
        return {"ok": True, "rueckgabe": ziel}

    async def tv_ein(self) -> dict[str, Any]:
        await self._fernseher_holen()
        return {"ok": True}

    async def tv_aus(self) -> dict[str, Any]:
        async with self._lock:
            self._timer_stoppen()
            self.anzeige = Anzeige()
        await self.tv.befehl("standby")
        await self.melden()
        return {"ok": True}

    async def sprachstatus(self, status: str, text: str | None = None) -> dict[str, Any]:
        status = status.strip().lower()
        if status not in SPRACHSTATUS:
            return {"ok": False, "fehler": f"Status muss eines von {', '.join(SPRACHSTATUS)} sein"}
        self.sprache = {"status": status, "text": text if text is not None else self.sprache.get("text", "")}
        await self.melden()
        return {"ok": True}

    async def ha_aktualisieren(self, werte: list[dict[str, Any]]) -> None:
        if werte != self.ha_werte:
            self.ha_werte = werte
            await self.melden()

    # --- Frigate ---------------------------------------------------------------

    async def frigate_ereignis(self, nachricht: dict[str, Any]) -> None:
        """Verarbeitet eine Nachricht von frigate/events."""
        typ = nachricht.get("type")
        daten = nachricht.get("after") or {}
        kamera = daten.get("camera")
        objekt = daten.get("label")
        if typ != "new" or not kamera:
            return

        eintrag = {
            "id": daten.get("id"),
            "kamera": kamera,
            "titel": (self.cfg.kamera(kamera).anzeigename if self.cfg.kamera(kamera) else kamera),
            "objekt": objekt,
            "zeit": daten.get("start_time") or time.time(),
        }
        self.ereignisse = [eintrag, *[e for e in self.ereignisse if e.get("id") != eintrag["id"]]][:3]

        e = self.cfg.ereignis
        passt = (
            e.aktiv
            and self.cfg.kamera(kamera) is not None
            and (not e.kameras or kamera in e.kameras)
            and (not e.objekte or objekt in e.objekte)
        )
        if not passt:
            await self.melden()
            return
        if self.anzeige.ansicht not in ("start", "ereignis"):
            # Jemand schaut gerade bewusst etwas anderes: nicht unterbrechen.
            await self.melden()
            return
        tv_an = self.tv.status.get("tv") == "on"
        if not tv_an and not e.einschalten:
            await self.melden()
            return

        async with self._lock:
            self.anzeige = Anzeige(ansicht="ereignis", kameras=[kamera], ereignis=eintrag)
            await self._fernseher_holen()
            self._timer_starten(e.dauer_s)
        await self.melden()

    # --- intern ----------------------------------------------------------------

    def _gev_url(self, ort: str | None) -> str | None:
        g = self.cfg.gev
        if ort and g.ort_url_vorlage:
            from urllib.parse import quote

            return g.ort_url_vorlage.replace("{ort}", quote(ort))
        return g.url

    async def _fernseher_holen(self) -> None:
        await self.tv.befehl("ein")

    def _timer_starten(self, sekunden: float) -> None:
        self._timer_stoppen()
        self.anzeige.bis = time.time() + sekunden
        self._timer = asyncio.create_task(self._ablauf(sekunden))

    def _timer_stoppen(self) -> None:
        if self._timer and not self._timer.done() and self._timer is not asyncio.current_task():
            self._timer.cancel()
        self._timer = None

    async def _ablauf(self, sekunden: float) -> None:
        try:
            await asyncio.sleep(sekunden)
        except asyncio.CancelledError:
            return
        log.info("Anzeigezeit abgelaufen, Fernseher wird zurückgegeben")
        await self.fertig()
