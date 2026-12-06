# Hermes TV-Dashboard

Ein Dashboard im Hermes-Look, das komplett auf dem Server läuft und als **ein einziger 1080p-Stream** auf den Fernseher kommt. Der Raspberry Pi Zero W am Hisense spielt nur diesen Stream ab und schaltet den Fernseher per CEC. Was zu sehen ist, entscheidet der Hermes Agent über MCP: Startbildschirm, Frigate-Kameras einzeln oder mehrere, God's Eye View oder eine Kombination.

- Konzept und Plan: [Hermes TV-Dashboard – Konzept und Plan](https://claude.ai/artifact/1aL6RHPnegv36Mkoupr1sE)
- Design: [Hermes TV-Dashboard Design](https://claude.ai/artifact/NftDPsYsxg9HYYtvPT1b6R)

```
Hermes ──MCP──► tv-controller ──WebSocket──► Chromium (tv-renderer) ──ffmpeg/NVENC──► go2rtc ──RTSP──► Pi Zero W ──HDMI──► Hisense
Home Assistant ─REST─┘   │                         ▲ Kameras per WebRTC                ▲
                         └──MQTT (CEC-Befehle)──────┼───────────────────────────────────┘ Pi-Agent
Frigate ──MQTT (Ereignisse)─► tv-controller         └── go2rtc holt die Kameras von Frigate
```

## Inhalt

| Ordner | Was | Läuft auf |
| --- | --- | --- |
| `controller/` | Steuerdienst: REST, MCP (`/mcp`), WebSocket, MQTT, Home-Assistant-Abfrage | Server (Docker) |
| `ui/` | Oberfläche: Startbildschirm, Kamera, Mehrfachansicht, Ereignis, God's Eye View, Kombi, Testbild | Chromium im Renderer |
| `renderer/` | Xorg (NVIDIA, virtueller Bildschirm) oder Xvfb, Chromium-Kiosk, ffmpeg-Encoder | Server (Docker, GPU) |
| `nativ/` | Installation ohne Docker (systemd-Dienste) | TrueNAS-Container |
| `pi/` | mpv-Player, CEC-Agent über MQTT, Installationsskript | Raspberry Pi |
| `config/` | Beispielkonfigurationen für Steuerdienst und go2rtc | Server |

## Installation im TrueNAS-Container (ohne Docker)

Alles läuft direkt in einem Linux-Container unter TrueNAS als systemd-Dienste. Den NVIDIA-Treiber liefert TrueNAS; im Container werden nur die passenden Bibliotheken nachinstalliert.

1. **TrueNAS:** Apps → Konfiguration → Einstellungen → „Install NVIDIA Drivers“ aktivieren. Danach muss `nvidia-smi` in der TrueNAS-Shell die V100 zeigen. Die GPU darf nicht für VMs isoliert sein.
2. **Container anlegen:** unter Container (in 25.04: Instanzen) einen Container mit **Debian 12** oder Ubuntu anlegen. Unter Geräte die NVIDIA-GPU hinzufügen und den Container starten. Hat der Container keine eigene IP im Heimnetz, beim Container eine Weiterleitung (Proxy) anlegen: **TCP, Host-Port 6789 → Container-Port 6789**. Über diesen einen Port laufen Oberfläche, MCP für Hermes und der Stream für den Pi.
3. **Im Container:**

   ```bash
   apt update && apt install -y git
   git clone https://github.com/Maxmhl/Hermes-TV-Dashboard.git
   cd Hermes-TV-Dashboard
   ./nativ/install.sh
   ```

   Das Skript installiert Chromium, Xvfb, ffmpeg, go2rtc und die Python-Umgebung nach `/opt/hermes-tv`, lädt die NVIDIA-Bibliotheken in genau der Version des TrueNAS-Treibers (ohne Kernelmodul), legt Grundeinstellungen an und richtet drei Dienste ein: `hermes-tv-go2rtc`, `hermes-tv-controller`, `hermes-tv-renderer`.
4. **Einstellen im Browser:** `http://<TrueNAS-IP>:6789/einstellungen/` öffnen. Beim ersten Aufruf ein Passwort festlegen. Dann der Reihe nach:
   - **Kameras:** Frigate verbinden, die Kameras werden samt Streams übernommen. Anzeigenamen, Sprach-Aliase und Gruppen eintragen.
   - **Fernseher:** Standard-Eingang nach „Hermes, fertig“, Anzeigezeit, Ereignisse.
   - **Home Assistant:** Adresse und Token, verbinden, dann die Werte für den Startbildschirm aus der Entity-Liste wählen.
   - **MQTT:** Broker eintragen (wird oft aus Frigate übernommen) und testen.
   - **Speichern.** Der Steuerdienst übernimmt alles sofort, go2rtc und der Renderer starten bei Bedarf selbst neu.
5. **Prüfen:**

   ```bash
   journalctl -u hermes-tv-renderer -f
   curl -s http://127.0.0.1:6789/api/status | grep -o '"renderer":{[^}]*}'
   ```

   Steht beim Renderer „NVIDIA“ oder „Tesla V100“, rechnet die GPU. Steht dort „SwiftShader“, läuft WebGL in Software – das Dashboard funktioniert, God's Eye View wird aber langsam.

**Frigate als TrueNAS-App:** Auf der Einstellungsseite die IP von TrueNAS und den Web-Port der App angeben (z. B. `192.168.178.99:30193`). Ist das der Port mit Anmeldung (HTTPS), wechselt die Seite selbst auf HTTPS und meldet, dass Frigate-Benutzer und Passwort nötig sind. Der Steuerdienst meldet sich damit an und liefert auch die Vorschaubilder der Ereignisse aus.

Von außen: Oberfläche `http://<TrueNAS-IP>:6789/ui/`, MCP für Hermes `http://<TrueNAS-IP>:6789/mcp`, Stream für den Pi `http://<TrueNAS-IP>:6789/stream.ts`.

Aktualisieren: `git pull && ./nativ/install.sh --update`. Die Einstellungen liegen in `/opt/hermes-tv/config/` (Passwort der Einstellungsseite vergessen: `zugang.json` dort löschen, dann neu festlegen).

Der Renderer probiert der Reihe nach: Xorg direkt auf der GPU, Xvfb mit GPU über Vulkan, Xvfb in Software (`RENDER_MODUS` in `/opt/hermes-tv/.env` legt das fest). Kodiert wird mit NVENC, wenn die GPU erreichbar ist, sonst mit x264.

## Alternative: mit Docker (VM)

Voraussetzung: Docker mit Compose und das NVIDIA Container Toolkit auf dem Rechner mit den V100.

```bash
git clone https://github.com/Maxmhl/Hermes-TV-Dashboard.git
cd Hermes-TV-Dashboard
cp .env.example .env
cp config/go2rtc.example.yaml config/go2rtc.yaml
docker compose up -d --build
```

Danach alles Weitere unter `http://<server>:8080/einstellungen/`. Einstellungen für den Renderer (GPU, Bitrate) gelten bei Docker erst nach `docker compose up -d`, weil sie aus `.env` kommen.

Prüfen:

1. `http://<server>:8080/ui/` im Browser zeigt den Startbildschirm (Vorschau, ohne Stream).
2. `http://<server>:1984/` (go2rtc) listet den Stream `hermes-tv` mit einem Abnehmer, sobald der Pi läuft. Mit VLC lässt sich `rtsp://<server>:8554/hermes-tv` auch direkt am PC testen.
3. `docker compose logs -f tv-renderer` zeigt, ob Xorg auf der GPU läuft (`Starte Xorg auf GPU …`) oder auf Xvfb ausgewichen ist, und welcher Encoder (`nvenc` oder `x264`) benutzt wird.

### Ansicht ohne Hermes umschalten

```bash
curl -X POST http://<server>:8080/api/anzeigen -H 'Content-Type: application/json' \
     -d '{"ansicht": "kamera", "kameras": ["Haustür"]}'
curl -X POST http://<server>:8080/api/anzeigen -H 'Content-Type: application/json' -d '{"ansicht": "test"}'
curl -X POST http://<server>:8080/api/fertig
```

## Raspberry Pi einrichten

Raspberry Pi OS Lite (Bookworm, 32 Bit für den Zero W), per SSH erreichbar. CEC am Hisense in den Einstellungen einschalten.

```bash
git clone https://github.com/Maxmhl/Hermes-TV-Dashboard.git
cd Hermes-TV-Dashboard/pi
sudo ./install.sh      # fragt Server-IP, MQTT und CEC-Gerät ab
sudo reboot
```

Die Werte stehen auf der Einstellungsseite unter „Raspberry Pi“. Später ändern: `sudo ./install.sh --neu`.

Der Pi holt den Stream per HTTP über den Port des Steuerdienstes (`http://<IP>:6789/stream.ts`), es muss also kein weiterer Port erreichbar sein. Danach laufen zwei Dienste: `hermes-tv-player` (mpv, spielt den Stream) und `hermes-tv-agent` (CEC-Befehle per MQTT). Logs: `journalctl -u hermes-tv-agent -f`.

## Hermes anbinden

Der Steuerdienst ist ein MCP-Server (Streamable HTTP) unter `http://<server>:8080/mcp`. In der Hermes-Konfiguration als MCP-Server mit dieser URL eintragen, zum Beispiel:

```yaml
mcp_servers:
  hermes-tv:
    url: "http://192.168.1.20:8080/mcp"
```

Das genaue Format hängt von der Hermes-Version ab, siehe dessen Dokumentation.

| Werkzeug | Wirkung |
| --- | --- |
| `tv_anzeigen(ansicht, kameras, ort, dauer_s)` | Ansicht umschalten, Fernseher bei Bedarf einschalten |
| `tv_kameras()` | Kameras, Gruppen und Aliase |
| `tv_status()` | Aktuelle Ansicht, Restzeit, Pi und Fernseher |
| `tv_zurueck()` | „Hermes, zurück“: Startbildschirm |
| `tv_fertig()` | „Hermes, fertig“: Fernseher auf den Standard-Eingang (`fernseher.rueckgabe`) |
| `tv_ein()` / `tv_aus()` | Fernseher ein / Standby |
| `gev_fliegen(ort)` | God's Eye View zeigen (Anfliegen eines Orts folgt in Phase 5) |

## REST-API (für Home Assistant und Tests)

| Methode | Pfad | Inhalt |
| --- | --- | --- |
| GET | `/api/status` | Gesamter Zustand |
| GET | `/einstellungen/` | Einstellungsseite (mit Passwort) |
| GET | `/api/kameras` | Kameras und Gruppen |
| GET | `/stream.ts` | Der Dashboard-Stream als MPEG-TS (für den Pi) |
| POST | `/api/anzeigen` | `{"ansicht", "kameras", "ort", "dauer_s"}` |
| POST | `/api/zurueck` | Startbildschirm |
| POST | `/api/fertig` | Fernseher zurückgeben |
| POST | `/api/tv/ein`, `/api/tv/aus` | CEC ein / Standby |
| POST | `/api/sprache` | `{"status": "bereit"\|"hoert_zu"\|"denkt"\|"spricht", "text"}` für die Sprachleiste |

Beispiel für Home Assistant (`configuration.yaml`):

```yaml
rest_command:
  hermes_tv_anzeigen:
    url: http://192.168.1.20:8080/api/anzeigen
    method: POST
    content_type: application/json
    payload: '{"ansicht": "{{ ansicht }}", "kameras": {{ kameras | default([]) | tojson }}}'
```

## Fernseher zurückgeben

Nach `fernseher.anzeigezeit_min` oder auf „Hermes, fertig“ wechselt der Fernseher auf `fernseher.rueckgabe`: `hdmi1` bis `hdmi4`, `tv` oder `standby`. HDMI-Eingänge schaltet der Pi per CEC um, indem er den Ziel-Eingang als aktive Quelle meldet. Ob der Hisense bei `tv` zuverlässig zum Fernsehprogramm zurückspringt, muss getestet werden; sonst über den lokalen MQTT-Dienst von VIDAA nachrüsten.

## Stand

- [x] Phase 1 – Stream-Grundgerüst: Renderer (Xorg-NVIDIA mit Xvfb-Ausweichlösung), Encoder (NVENC oder x264), go2rtc, Pi-Player, Testbild (`ansicht: test`)
- [x] Phase 2 – Kameras: Vollbild, Mehrfachansicht (bis 9), Substreams
- [x] Phase 3 – Steuerdienst, MCP, CEC-Agent, Rückgabe auf Standard-Eingang
- [x] Phase 4 – Startbildschirm mit Werten aus Home Assistant, Sprachleiste
- [ ] Phase 5 – God's Eye View: wird als Seite eingebettet; Orte anfliegen und Kameras öffnen fehlt noch
- [x] Phase 6 – Ereignis-Ansicht bei Frigate-Erkennungen (nur wenn der Fernseher an ist, außer `ereignis.einschalten: true`)

Getestet ohne GPU: Seite → Xvfb → ffmpeg (x264) → go2rtc liefert einen sauberen 1080p30-H.264-Stream. Noch nicht auf der echten Hardware getestet: GPU-Rendering und NVENC auf der V100 im TrueNAS-Container, CEC-Umschaltung am Hisense.

## Fehlersuche

- **Renderer fällt auf Xvfb zurück:** `docker compose exec tv-renderer cat /tmp/Xorg.0.log`. Häufig fehlt die Fähigkeit `display` des NVIDIA Container Toolkits oder der Container braucht Zugriff auf ein TTY; als Test `privileged: true` beim Dienst `tv-renderer` setzen.
- **Kein Bild am Pi:** Stream erst mit VLC am PC prüfen, dann `journalctl -u hermes-tv-player -f` auf dem Pi.
- **Kameras bleiben schwarz:** In go2rtc (`:1984`) prüfen, ob die Kamera-Streams laufen. H.265-Kameras in go2rtc nach H.264 umwandeln (Beispiel in `config/go2rtc.example.yaml`).
- **CEC reagiert nicht:** `cec-ctl -d /dev/cec0 --playback` und `cec-ctl -d /dev/cec0 --to 0 --give-device-power-status` direkt auf dem Pi testen; CEC muss am Hisense eingeschaltet sein.

## Entwicklung

```bash
cd controller
pip install -e '.[test]'
pytest
HERMES_TV_CONFIG=../config/hermes-tv.example.yaml uvicorn hermes_tv.app:app --port 8080 --reload
```

`ui/vendor/video-rtc.js` stammt aus [go2rtc](https://github.com/AlexxIT/go2rtc) (MIT-Lizenz, siehe `ui/vendor/LICENSE-go2rtc`).
