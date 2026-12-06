import yaml

from hermes_tv import einstellungen
from hermes_tv.config import Config


def pfade(tmp_path, monkeypatch, env=True):
    monkeypatch.setenv("HERMES_TV_CONFIG", str(tmp_path / "config" / "hermes-tv.yaml"))
    monkeypatch.delenv("HERMES_TV_GO2RTC", raising=False)
    if env:
        monkeypatch.setenv("HERMES_TV_ENV", str(tmp_path / ".env"))
    else:
        monkeypatch.delenv("HERMES_TV_ENV", raising=False)
    return einstellungen.Pfade()


def beispiel() -> Config:
    return Config.model_validate({
        "kameras": [
            {"name": "haustuer", "titel": "Haustür", "quelle": "rtsp://nas:8554/haustuer",
             "substream": "haustuer_sub", "substream_quelle": "rtsp://nas:8554/haustuer_sub"},
            {"name": "werkstatt", "quelle": "rtsp://nas:8554/werkstatt"},
        ],
        "mqtt": {"host": "10.0.0.5", "passwort": "geheim"},
        "homeassistant": {"url": "http://ha:8123", "token": "tok"},
        "go2rtc": {"url": "http://127.0.0.1:1984"},
        "renderer": {"bitrate": "6M"},
    })


def test_speichern_schreibt_drei_dateien(tmp_path, monkeypatch):
    p = pfade(tmp_path, monkeypatch)
    geaendert = einstellungen.speichern(p, beispiel(), 6789)
    assert geaendert["go2rtc"]
    g2 = yaml.safe_load(p.go2rtc.read_text())
    assert g2["streams"] == {"hermes-tv": None, "haustuer": "rtsp://nas:8554/haustuer",
                             "haustuer_sub": "rtsp://nas:8554/haustuer_sub", "werkstatt": "rtsp://nas:8554/werkstatt"}
    assert g2["api"]["listen"] == ":1984"
    env = einstellungen.lies_env(p.env)
    assert env["CONTROLLER_PORT"] == "6789" and env["BITRATE"] == "6M"
    assert env["UI_URL"] == "http://127.0.0.1:6789/ui/"
    # wieder einlesen ergibt dasselbe
    assert Config.model_validate(einstellungen.lade_daten(p)).model_dump() == beispiel().model_dump()
    # zweites Speichern ohne Änderung startet nichts neu
    assert einstellungen.speichern(p, beispiel(), 6789) == {"go2rtc": False, "renderer": False, "port": False}


def test_port_und_renderer_aenderung_werden_erkannt(tmp_path, monkeypatch):
    p = pfade(tmp_path, monkeypatch)
    einstellungen.speichern(p, beispiel(), 6789)
    c = beispiel()
    c.renderer.bitrate = "8M"
    g = einstellungen.speichern(p, c, 6790)
    assert g["renderer"] and g["port"]


def test_alte_quellen_aus_go2rtc_yaml_uebernehmen(tmp_path, monkeypatch):
    p = pfade(tmp_path, monkeypatch)
    p.config.parent.mkdir(parents=True)
    p.config.write_text("kameras:\n  - name: haustuer\n    substream: haustuer_sub\n")
    p.go2rtc.write_text("streams:\n  haustuer: rtsp://a/1\n  haustuer_sub: rtsp://a/2\n")
    k = einstellungen.lade_daten(p)["kameras"][0]
    assert k["quelle"] == "rtsp://a/1" and k["substream_quelle"] == "rtsp://a/2"


def test_geheimnisse_werden_maskiert_und_behalten():
    alt = beispiel().model_dump(mode="json")
    m = einstellungen.maskieren(alt)
    assert m["mqtt"]["passwort"] == einstellungen.GEHEIM and m["homeassistant"]["token"] == einstellungen.GEHEIM
    zurueck = einstellungen.entmaskieren(m, alt)
    assert zurueck["mqtt"]["passwort"] == "geheim" and zurueck["homeassistant"]["token"] == "tok"


def test_zugang(tmp_path):
    z = einstellungen.Zugang(tmp_path / "zugang.json")
    assert not z.eingerichtet
    z.setzen("sicher123")
    assert z.eingerichtet and z.pruefen("sicher123") and not z.pruefen("falsch")
    s = z.sitzung()
    assert z.sitzung_gueltig(s)
    assert not z.sitzung_gueltig(s[:-1] + ("0" if s[-1] != "0" else "1"))
    assert not z.sitzung_gueltig(None)
