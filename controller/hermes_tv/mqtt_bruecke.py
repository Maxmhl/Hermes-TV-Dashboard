"""MQTT: CEC-Befehle an den Pi, Status vom Pi, Ereignisse von Frigate."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Awaitable, Callable

import paho.mqtt.client as mqtt

from .config import MQTT

log = logging.getLogger(__name__)


class MQTTBruecke:
    """Implementiert die Fernsehsteuerung über MQTT.

    Themen (Präfix aus der Konfiguration, Standard ``hermes-tv``):

    * ``<praefix>/pi/befehl``  – Steuerdienst → Pi, JSON ``{"cmd": "ein"|"standby"|"eingang", "eingang": "hdmi1"}``
    * ``<praefix>/pi/status``  – Pi → Steuerdienst, JSON ``{"online": true, "tv": "on"|"standby"|"unbekannt"}`` (retained)
    """

    def __init__(self, cfg: MQTT) -> None:
        self.cfg = cfg
        self._status: dict[str, Any] = {"online": False, "tv": "unbekannt"}
        self._client: mqtt.Client | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._bei_frigate: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self._bei_status: Callable[[], Awaitable[None]] | None = None

    @property
    def aktiv(self) -> bool:
        return bool(self.cfg.host)

    @property
    def status(self) -> dict[str, Any]:
        return dict(self._status)

    def starten(
        self,
        loop: asyncio.AbstractEventLoop,
        bei_frigate: Callable[[dict[str, Any]], Awaitable[None]],
        bei_status: Callable[[], Awaitable[None]],
    ) -> None:
        if not self.aktiv:
            log.warning("Kein MQTT-Host eingetragen: CEC-Befehle und Frigate-Ereignisse sind abgeschaltet")
            return
        self._loop = loop
        self._bei_frigate = bei_frigate
        self._bei_status = bei_status
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{self.cfg.praefix}-controller")
        if self.cfg.benutzer:
            c.username_pw_set(self.cfg.benutzer, self.cfg.passwort)
        c.on_connect = self._verbunden
        c.on_message = self._nachricht
        c.reconnect_delay_set(min_delay=1, max_delay=30)
        c.connect_async(self.cfg.host, self.cfg.port, keepalive=30)
        c.loop_start()
        self._client = c

    def stoppen(self) -> None:
        if self._client:
            self._client.loop_stop()
            self._client.disconnect()
            self._client = None

    async def befehl(self, cmd: str, **daten: Any) -> None:
        nutzlast = json.dumps({"cmd": cmd, **daten, "ts": time.time()})
        if not self._client:
            log.info("MQTT aus, Befehl verworfen: %s", nutzlast)
            return
        self._client.publish(f"{self.cfg.praefix}/pi/befehl", nutzlast, qos=1)
        log.info("CEC-Befehl an den Pi: %s", nutzlast)

    # --- Callbacks aus dem MQTT-Thread ------------------------------------------

    def _verbunden(self, client, userdata, flags, reason_code, properties=None) -> None:  # noqa: ANN001
        log.info("MQTT verbunden (%s)", reason_code)
        client.subscribe(f"{self.cfg.praefix}/pi/status")
        if self.cfg.frigate_topic:
            client.subscribe(self.cfg.frigate_topic)

    def _nachricht(self, client, userdata, msg) -> None:  # noqa: ANN001
        try:
            daten = json.loads(msg.payload.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            log.warning("Ungültige Nachricht auf %s", msg.topic)
            return
        if msg.topic == f"{self.cfg.praefix}/pi/status":
            self._status = {"online": bool(daten.get("online")), "tv": daten.get("tv", "unbekannt")}
            self._weiter(self._bei_status())
        elif msg.topic == self.cfg.frigate_topic and self._bei_frigate:
            self._weiter(self._bei_frigate(daten))

    def _weiter(self, coro: Awaitable[None] | None) -> None:
        if coro is not None and self._loop:
            asyncio.run_coroutine_threadsafe(coro, self._loop)
