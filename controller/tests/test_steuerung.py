import asyncio
from typing import Any

import pytest

from hermes_tv.config import Config, finde_kameras, normalisiere
from hermes_tv.steuerung import Steuerung


class FakeTV:
    def __init__(self, tv: str = "on") -> None:
        self.befehle: list[tuple[str, dict[str, Any]]] = []
        self._status = {"online": True, "tv": tv}

    async def befehl(self, cmd: str, **daten: Any) -> None:
        self.befehle.append((cmd, daten))

    @property
    def status(self) -> dict[str, Any]:
        return self._status


def cfg(**ueber: Any) -> Config:
    daten = {
        "kameras": [
            {"name": "haustuer", "titel": "Haustür", "aliase": ["Eingang"], "substream": "haustuer_sub"},
            {"name": "werkstatt", "titel": "Werkstatt"},
            {"name": "aussen1", "titel": "Außen 1"},
        ],
        "gruppen": {"aussen": {"kameras": ["haustuer", "aussen1"], "aliase": ["Außenkameras"]}},
        "fernseher": {"rueckgabe": "hdmi2", "anzeigezeit_min": 5},
        "gev": {"url": "http://gev:5173"},
    }
    daten.update(ueber)
    return Config.model_validate(daten)


def test_normalisiere():
    assert normalisiere("die Haustür") == "haustuer"
    assert normalisiere("Kamera Außen 1") == "aussen1"


def test_finde_kameras_aliase_und_gruppen():
    c = cfg()
    gefunden, unbekannt = finde_kameras(c, ["Eingang"])
    assert [k.name for k in gefunden] == ["haustuer"] and not unbekannt
    gefunden, _ = finde_kameras(c, ["Außenkameras"])
    assert [k.name for k in gefunden] == ["haustuer", "aussen1"]
    gefunden, _ = finde_kameras(c, ["alle"])
    assert len(gefunden) == 3
    _, unbekannt = finde_kameras(c, ["Garage"])
    assert unbekannt == ["Garage"]


def test_yaml_on_off_schluessel_werden_texte():
    c = Config.model_validate({"homeassistant": {"werte": [{"titel": "Tür", "entity": "binary_sensor.t", "texte": {True: "Offen", False: "Zu"}}]}})
    assert c.homeassistant.werte[0].texte == {"on": "Offen", "off": "Zu"}


def test_rueckgabe_wird_geprueft():
    with pytest.raises(ValueError):
        Config.model_validate({"fernseher": {"rueckgabe": "hdmi9"}})


async def test_anzeigen_schaltet_fernseher_ein_und_startet_timer():
    tv = FakeTV()
    s = Steuerung(cfg(), tv)
    r = await s.anzeigen("kamera", ["Haustür"])
    assert r["ok"] and r["ansicht"] == "kamera"
    assert tv.befehle == [("ein", {})]
    assert s.anzeige.bis is not None


async def test_mehrere_kameras_werden_mehrfachansicht():
    s = Steuerung(cfg(), FakeTV())
    r = await s.anzeigen("kamera", ["Haustür", "Werkstatt"])
    assert r["ansicht"] == "mehrfach"
    z = s.schnappschuss()
    assert z["kameras"][0]["substream"] == "haustuer_sub"
    assert z["kameras"][1]["substream"] == "werkstatt"


async def test_unbekannte_kamera_gibt_fehler():
    s = Steuerung(cfg(), FakeTV())
    r = await s.anzeigen("kamera", ["Garage"])
    assert not r["ok"] and "Garage" in r["fehler"]


async def test_fertig_wechselt_auf_standard_eingang():
    tv = FakeTV()
    s = Steuerung(cfg(), tv)
    await s.anzeigen("kamera", ["Haustür"])
    r = await s.fertig()
    assert r["rueckgabe"] == "hdmi2"
    assert tv.befehle[-1] == ("eingang", {"eingang": "hdmi2"})
    assert s.anzeige.ansicht == "start"


async def test_fertig_mit_standby():
    tv = FakeTV()
    s = Steuerung(cfg(fernseher={"rueckgabe": "standby"}), tv)
    await s.fertig()
    assert tv.befehle[-1] == ("standby", {})


async def test_zurueck_laesst_fernseher_auf_dem_dashboard():
    tv = FakeTV()
    s = Steuerung(cfg(), tv)
    await s.anzeigen("kamera", ["Haustür"])
    await s.zurueck()
    assert s.anzeige.ansicht == "start"
    assert all(cmd != "eingang" for cmd, _ in tv.befehle)


async def test_timer_gibt_fernseher_zurueck():
    tv = FakeTV()
    s = Steuerung(cfg(), tv)
    await s.anzeigen("kamera", ["Haustür"], dauer_s=0.05)
    await asyncio.sleep(0.15)
    assert s.anzeige.ansicht == "start"
    assert tv.befehle[-1] == ("eingang", {"eingang": "hdmi2"})


async def test_gev_mit_ort_vorlage():
    s = Steuerung(cfg(gev={"url": "http://gev:5173", "ort_url_vorlage": "http://gev:5173/?q={ort}"}), FakeTV())
    r = await s.anzeigen("gev", ort="New York")
    assert r["ok"]
    assert s.anzeige.gev_url == "http://gev:5173/?q=New%20York"


async def test_frigate_ereignis_nur_bei_laufendem_fernseher():
    tv = FakeTV(tv="standby")
    s = Steuerung(cfg(), tv)
    nachricht = {"type": "new", "after": {"id": "1", "camera": "haustuer", "label": "person", "start_time": 1.0}}
    await s.frigate_ereignis(nachricht)
    assert s.anzeige.ansicht == "start"
    assert s.ereignisse[0]["titel"] == "Haustür"

    tv._status["tv"] = "on"
    nachricht["after"]["id"] = "2"
    await s.frigate_ereignis(nachricht)
    assert s.anzeige.ansicht == "ereignis"


async def test_frigate_ereignis_unterbricht_keine_bewusste_ansicht():
    s = Steuerung(cfg(), FakeTV())
    await s.anzeigen("kamera", ["Werkstatt"])
    await s.frigate_ereignis({"type": "new", "after": {"id": "3", "camera": "haustuer", "label": "person"}})
    assert s.anzeige.ansicht == "kamera"


async def test_sprachstatus():
    s = Steuerung(cfg(), FakeTV())
    assert (await s.sprachstatus("hoert_zu", "Sehr wohl"))["ok"]
    assert s.sprache == {"status": "hoert_zu", "text": "Sehr wohl"}
    assert not (await s.sprachstatus("schlaeft"))["ok"]
