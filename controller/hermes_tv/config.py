"""Konfiguration des Steuerdienstes (YAML, Umgebungsvariablen werden ersetzt)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator

RUECKGABE_ZIELE = {"hdmi1", "hdmi2", "hdmi3", "hdmi4", "tv", "standby"}


class Kamera(BaseModel):
    name: str = Field(description="Name des Streams in go2rtc, z. B. haustuer")
    titel: str | None = Field(default=None, description="Anzeigename, z. B. Haustür")
    aliase: list[str] = Field(default_factory=list)
    substream: str | None = Field(default=None, description="go2rtc-Stream für die Mehrfachansicht")
    quelle: str | None = Field(default=None, description="Quelle des Hauptstreams für go2rtc, z. B. rtsp://truenas:8554/haustuer")
    substream_quelle: str | None = Field(default=None, description="Quelle des Substreams für go2rtc")

    @property
    def anzeigename(self) -> str:
        return self.titel or self.name


class Gruppe(BaseModel):
    kameras: list[str]
    aliase: list[str] = Field(default_factory=list)


class Fernseher(BaseModel):
    rueckgabe: str = "hdmi1"
    anzeigezeit_min: float = 5.0

    @field_validator("rueckgabe")
    @classmethod
    def _pruefe_rueckgabe(cls, wert: str) -> str:
        wert = wert.strip().lower()
        if wert not in RUECKGABE_ZIELE:
            raise ValueError(f"rueckgabe muss eines von {sorted(RUECKGABE_ZIELE)} sein")
        return wert


class Ereignis(BaseModel):
    aktiv: bool = True
    kameras: list[str] = Field(default_factory=list, description="leer = alle Kameras")
    objekte: list[str] = Field(default_factory=lambda: ["person"])
    dauer_s: int = 60
    einschalten: bool = Field(default=False, description="Fernseher für ein Ereignis einschalten, wenn er aus ist")


class MQTT(BaseModel):
    host: str | None = None
    port: int = 1883
    benutzer: str | None = None
    passwort: str | None = None
    praefix: str = "hermes-tv"
    frigate_topic: str = "frigate/events"


class Go2rtc(BaseModel):
    url: str = Field(default="http://go2rtc:1984", description="Adresse von go2rtc, wie der Browser im Renderer sie erreicht")
    rtsp_port: int = 8554
    webrtc_port: int = 8555


class Netz(BaseModel):
    adresse: str | None = Field(default=None, description="Wie das Dashboard von außen erreichbar ist, z. B. 192.168.178.99:6789")


class Renderer(BaseModel):
    modus: Literal["auto", "nvidia", "xvfb-gpu", "xvfb"] = "auto"
    encoder: Literal["auto", "nvenc", "x264"] = "auto"
    gpu_index: int = 0
    bitrate: str = "5M"
    fps: int = 30


class Frigate(BaseModel):
    url: str | None = Field(default=None, description="Frigate-Adresse, z. B. https://truenas:30193 oder http://truenas:5000")
    benutzer: str | None = Field(default=None, description="Frigate-Benutzer, wenn der Port eine Anmeldung verlangt")
    passwort: str | None = None
    tls_pruefen: bool = Field(default=False, description="Zertifikat prüfen (Frigate nutzt meist ein selbst signiertes)")


class HAWert(BaseModel):
    titel: str
    entity: str
    seite: Literal["links", "rechts", "kopf"] = "links"
    einheit: str | None = None
    attribut: str | None = None
    texte: dict[str, str] = Field(default_factory=dict, description="Zustände übersetzen, z. B. off: Geschlossen")

    @field_validator("texte", mode="before")
    @classmethod
    def _yaml_bool_schluessel(cls, wert):
        # YAML liest unquotiertes on/off als true/false – zurück in die Zustände von Home Assistant
        if isinstance(wert, dict):
            return {("on" if k is True else "off" if k is False else str(k)): str(v) for k, v in wert.items()}
        return wert


class HomeAssistant(BaseModel):
    url: str | None = None
    token: str | None = None
    intervall_s: float = 15.0
    werte: list[HAWert] = Field(default_factory=list)


class GEV(BaseModel):
    url: str | None = Field(default=None, description="Adresse von God's Eye View für den Browser im Renderer")
    ort_url_vorlage: str | None = Field(
        default=None,
        description="Optional: Adresse mit {ort}, die einen Ort direkt öffnet (falls God's Eye View das unterstützt)",
    )


class Allgemein(BaseModel):
    name: str = "Max"
    ort: str = ""


class Config(BaseModel):
    allgemein: Allgemein = Field(default_factory=Allgemein)
    kameras: list[Kamera] = Field(default_factory=list)
    gruppen: dict[str, Gruppe] = Field(default_factory=dict)
    fernseher: Fernseher = Field(default_factory=Fernseher)
    ereignis: Ereignis = Field(default_factory=Ereignis)
    mqtt: MQTT = Field(default_factory=MQTT)
    go2rtc: Go2rtc = Field(default_factory=Go2rtc)
    frigate: Frigate = Field(default_factory=Frigate)
    homeassistant: HomeAssistant = Field(default_factory=HomeAssistant)
    gev: GEV = Field(default_factory=GEV)
    netz: Netz = Field(default_factory=Netz)
    renderer: Renderer = Field(default_factory=Renderer)

    def kamera(self, name: str) -> Kamera | None:
        return next((k for k in self.kameras if k.name == name), None)


_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def _ersetze_variablen(text: str) -> str:
    """Ersetzt ${VAR} und ${VAR:-standard} durch Umgebungsvariablen."""
    return _VAR.sub(lambda m: os.environ.get(m.group(1), m.group(2) or ""), text)


def lade_config(pfad: str | Path | None = None) -> Config:
    pfad = Path(pfad or os.environ.get("HERMES_TV_CONFIG", "/config/hermes-tv.yaml"))
    if not pfad.exists():
        return Config()
    daten = yaml.safe_load(_ersetze_variablen(pfad.read_text(encoding="utf-8"))) or {}
    return Config.model_validate(daten)


# --- Namen auflösen ---------------------------------------------------------

_UMLAUTE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def normalisiere(text: str) -> str:
    text = text.strip().lower().translate(_UMLAUTE)
    text = re.sub(r"^(die|der|das|den|kamera|cam)\s+", "", text)
    text = re.sub(r"[^a-z0-9]+", "", text)
    return text


def finde_kameras(cfg: Config, eingaben: list[str]) -> tuple[list[Kamera], list[str]]:
    """Löst Namen, Aliase und Gruppen auf. Gibt (gefundene Kameras, unbekannte Eingaben) zurück."""
    gefunden: list[Kamera] = []
    unbekannt: list[str] = []

    def hinzu(k: Kamera) -> None:
        if k not in gefunden:
            gefunden.append(k)

    for eingabe in eingaben:
        n = normalisiere(eingabe)
        if n in {"alle", "allekameras"}:
            for k in cfg.kameras:
                hinzu(k)
            continue
        treffer = None
        for name, gruppe in cfg.gruppen.items():
            if n in {normalisiere(name), *map(normalisiere, gruppe.aliase)}:
                treffer = [cfg.kamera(x) for x in gruppe.kameras]
                break
        if treffer is None:
            for k in cfg.kameras:
                if n in {normalisiere(k.name), normalisiere(k.anzeigename), *map(normalisiere, k.aliase)}:
                    treffer = [k]
                    break
        if not treffer:
            unbekannt.append(eingabe)
            continue
        for k in treffer:
            if k is not None:
                hinzu(k)
    return gefunden, unbekannt
