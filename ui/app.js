// Hermes TV-Dashboard – Oberfläche. Läuft im Chromium des Renderers, bekommt den Zustand per WebSocket.
import { VideoRTC } from './vendor/video-rtc.js';

// go2rtc-Player ohne Bedienelemente und Statustext
class HermesVideo extends VideoRTC {
  oninit() {
    super.oninit();
    this.video.controls = false;
    this.video.muted = true;
  }
}
customElements.define('hermes-video', HermesVideo);

const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);

const SEKTION = { start: 'start', kamera: 'kamera', ereignis: 'kamera', mehrfach: 'mehrfach', gev: 'gev', kombi: 'gev', test: 'test' };
const OBJEKTE = { person: 'Person', car: 'Auto', dog: 'Hund', cat: 'Katze', bicycle: 'Fahrrad', motorcycle: 'Motorrad', package: 'Paket', bird: 'Vogel' };
const SPRACHE = { bereit: 'BEREIT', hoert_zu: 'HÖRT ZU', denkt: 'DENKT NACH', spricht: 'SPRICHT' };
const RUECKGABE = { hdmi1: 'HDMI 1', hdmi2: 'HDMI 2', hdmi3: 'HDMI 3', hdmi4: 'HDMI 4', tv: 'Fernsehen' };

let uiConfig = { go2rtc: 'http://go2rtc:1984', frigate: null, rueckgabe: 'hdmi1' };
let zustand = null;
let verbunden = false;
let letzteAnsicht = null;
let letzteKameras = '';

// --- Video ---------------------------------------------------------------------

const videos = new Map(); // Stream-Name → <hermes-video>

function video(stream) {
  let el = videos.get(stream);
  if (!el) {
    el = document.createElement('hermes-video');
    el.mode = 'webrtc,mse';
    el.visibilityCheck = false;
    el.src = `${uiConfig.go2rtc}/api/ws?src=${encodeURIComponent(stream)}`;
    videos.set(stream, el);
  }
  return el;
}

function videosAufraeumen(benutzt) {
  for (const [stream, el] of videos) {
    if (!benutzt.has(stream)) {
      el.remove(); // go2rtc trennt die Verbindung nach kurzer Zeit selbst
      videos.delete(stream);
    }
  }
}

// --- Hilfen ----------------------------------------------------------------------

const zwei = (n) => String(n).padStart(2, '0');
const uhrzeit = (d) => `${zwei(d.getHours())}:${zwei(d.getMinutes())}`;
const datumLang = (d) => d.toLocaleDateString('de-DE', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
const datumKurz = (d) => d.toLocaleDateString('de-DE', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });

function gruss(d, name) {
  const h = d.getHours();
  const teil = h < 5 ? 'Gute Nacht' : h < 11 ? 'Guten Morgen' : h < 18 ? 'Guten Tag' : h < 23 ? 'Guten Abend' : 'Gute Nacht';
  return name ? `${teil}, ${name}` : teil;
}

function element(tag, klasse, text) {
  const el = document.createElement(tag);
  if (klasse) el.className = klasse;
  if (text !== undefined) el.textContent = text;
  return el;
}

function kachel(kamera, hinweis) {
  const k = element('div', 'kachel');
  if (hinweis) k.classList.add('ereignis-aktiv');
  const titel = element('div', 'kachel-titel');
  titel.append(element('span', 'punkt rot'), element('span', '', kamera.titel));
  k.append(video(kamera.substream), titel);
  if (hinweis) k.append(element('div', 'kachel-hinweis', hinweis));
  return k;
}

function frischesEreignis(kameraName) {
  const jetzt = Date.now() / 1000;
  return (zustand?.ereignisse || []).find((e) => e.kamera === kameraName && jetzt - (e.zeit || 0) < 120);
}

// --- Darstellung --------------------------------------------------------------------

function zeichnen() {
  if (!zustand) return;
  const ansicht = zustand.ansicht;
  const sektion = SEKTION[ansicht] || 'start';
  document.querySelectorAll('.ansicht').forEach((s) => s.classList.toggle('aktiv', s.dataset.ansicht === sektion));

  const kameraSchluessel = JSON.stringify([ansicht, zustand.kameras, zustand.gev_url]);
  const neu = kameraSchluessel !== letzteKameras;
  letzteKameras = kameraSchluessel;

  zeichneStart();
  if (neu) {
    const benutzt = new Set();
    if (sektion === 'kamera') zeichneKamera(benutzt);
    if (sektion === 'mehrfach') zeichneMehrfach(benutzt);
    if (sektion === 'gev') zeichneGev(benutzt);
    videosAufraeumen(benutzt);
  }
  zeichneKameraInfo();
  letzteAnsicht = ansicht;
}

function zeichneStart() {
  const links = $('werte-links');
  const rechts = $('werte-rechts');
  links.replaceChildren();
  rechts.replaceChildren();
  const kopf = [];
  for (const w of zustand.ha || []) {
    if (w.seite === 'kopf') { kopf.push(w.wert === '--' ? `-- · ${w.titel}` : `${w.wert} · ${w.titel}`); continue; }
    const zeile = element('div', 'wert');
    zeile.append(element('span', 'titel', w.titel), element('span', 'inhalt', w.wert));
    (w.seite === 'rechts' ? rechts : links).append(zeile);
  }
  if (!links.children.length) links.append(element('div', 'leer', 'Keine Werte eingetragen'));
  if (!rechts.children.length) rechts.append(element('div', 'leer', 'Keine Werte eingetragen'));
  $('kopf-werte').textContent = kopf.join('   ');

  const liste = $('ereignis-liste');
  liste.replaceChildren();
  for (const e of zustand.ereignisse || []) {
    const box = element('div', 'ereignis');
    const bild = element('div', 'bild');
    if (uiConfig.frigate && e.id) bild.style.backgroundImage = `url("${uiConfig.frigate}/api/events/${encodeURIComponent(e.id)}/thumbnail.jpg")`;
    const zeit = e.zeit ? uhrzeit(new Date(e.zeit * 1000)) : '--:--';
    const text = element('div', 'text');
    text.append(document.createTextNode(e.titel), element('br'), document.createTextNode(`${OBJEKTE[e.objekt] || e.objekt || ''} · ${zeit}`));
    box.append(bild, text);
    liste.append(box);
  }
  if (!liste.children.length) liste.append(element('div', 'leer', 'Noch keine Ereignisse'));

  const s = zustand.sprache || { status: 'bereit', text: '' };
  $('sprachstatus').textContent = SPRACHE[s.status] || s.status.toUpperCase();
  $('sprachtext').textContent = s.text ? `„${s.text}“` : '';
}

function zeichneKamera(benutzt) {
  const k = zustand.kameras[0];
  const flaeche = $('kamera-video');
  flaeche.replaceChildren();
  if (!k) return;
  benutzt.add(k.name);
  flaeche.append(video(k.name));
  $('kamera-titel').textContent = k.titel;
}

function zeichneKameraInfo() {
  const ereignis = zustand.ansicht === 'ereignis' ? zustand.ereignis : frischesEreignis(zustand.kameras[0]?.name);
  $('ansicht-kamera').classList.toggle('ereignis-modus', zustand.ansicht === 'ereignis');
  $('kamera-erkannt').hidden = !ereignis;
  if (ereignis) $('kamera-objekt').textContent = OBJEKTE[ereignis.objekt] || ereignis.objekt || '';
}

function zeichneMehrfach(benutzt) {
  const raster = $('raster');
  const kameras = zustand.kameras;
  const n = kameras.length;
  const spalten = n <= 1 ? 1 : n <= 4 ? 2 : 3;
  const zeilen = Math.ceil(n / spalten) || 1;
  raster.style.gridTemplateColumns = `repeat(${spalten}, minmax(0, 1fr))`;
  raster.style.gridTemplateRows = `repeat(${zeilen}, minmax(0, 1fr))`;
  raster.replaceChildren();
  for (const k of kameras) {
    benutzt.add(k.substream);
    const e = frischesEreignis(k.name);
    raster.append(kachel(k, e ? `${OBJEKTE[e.objekt] || e.objekt} erkannt` : null));
  }
  $('mehrfach-titel').textContent = `MEHRFACHANSICHT · ${n} ${n === 1 ? 'KAMERA' : 'KAMERAS'}`;
}

function zeichneGev(benutzt) {
  const frame = $('gev-frame');
  if (zustand.gev_url && frame.getAttribute('src') !== zustand.gev_url) frame.setAttribute('src', zustand.gev_url);
  $('gev-titel').textContent = zustand.ort ? `GOD’S EYE VIEW · ${zustand.ort.toUpperCase()}` : 'GOD’S EYE VIEW';
  const kombi = zustand.ansicht === 'kombi' && zustand.kameras.length > 0;
  $('gev-haupt').classList.toggle('kombi', kombi);
  const seite = $('gev-kameras');
  seite.replaceChildren();
  if (kombi) {
    for (const k of zustand.kameras.slice(0, 3)) {
      benutzt.add(k.substream);
      seite.append(kachel(k));
    }
  }
}

// --- Uhr, Restzeit, Welle --------------------------------------------------------------

function sekundenTakt() {
  const d = new Date();
  for (const id of ['uhr', 'kamera-uhr', 'mehrfach-uhr', 'gev-uhr']) $(id).textContent = uhrzeit(d);
  $('datum').textContent = datumLang(d);
  $('kamera-datum').textContent = datumKurz(d);
  $('gruss').textContent = gruss(d, zustand?.name);

  const bis = zustand?.bis;
  const ziel = zustand?.rueckgabe || uiConfig.rueckgabe;
  if (bis) {
    const rest = Math.max(0, Math.round(bis - Date.now() / 1000));
    const zeit = `${Math.floor(rest / 60)}:${zwei(rest % 60)}`;
    $('kamera-rest').textContent = ziel === 'standby' ? `Aus in ${zeit}` : `Zurück auf ${RUECKGABE[ziel] || ziel} in ${zeit}`;
  } else {
    $('kamera-rest').textContent = '';
  }
  $('system-punkt').className = verbunden ? 'punkt gruen' : 'punkt rot';
  $('system-text').textContent = verbunden ? 'SYSTEM BEREIT' : 'VERBINDUNG GETRENNT';
  $('online-punkt').className = verbunden ? 'punkt' : 'punkt aus';
  $('online-text').textContent = verbunden ? 'ONLINE' : 'OFFLINE';
}

const BALKEN = 14;
function welleZeichnen() {
  const svg = $('welle');
  const status = zustand?.sprache?.status || 'bereit';
  const aktiv = status === 'hoert_zu' || status === 'spricht';
  const denkt = status === 'denkt';
  const t = performance.now() / 1000;
  let inhalt = '';
  for (let i = 0; i < BALKEN; i++) {
    let h;
    if (aktiv) h = 8 + Math.abs(Math.sin(t * 6 + i * 0.9) * Math.cos(t * 2.3 + i * 0.4)) * 52;
    else if (denkt) h = 8 + (Math.sin(t * 3 - i * 0.5) + 1) * 10;
    else h = 4;
    const x = i * 14;
    inhalt += `<rect x="${x}" y="${(64 - h) / 2}" width="6" height="${h}" rx="3" opacity="${aktiv || denkt ? 1 : 0.35}"/>`;
  }
  svg.innerHTML = inhalt;
}
setInterval(welleZeichnen, 80);

function testTakt() {
  if (zustand?.ansicht === 'test') {
    const d = new Date();
    $('test-uhr').textContent = `${zwei(d.getHours())}:${zwei(d.getMinutes())}:${zwei(d.getSeconds())}.${String(d.getMilliseconds()).padStart(3, '0')}`;
    $('test-zeiger').style.left = `${(d.getMilliseconds() / 1000) * 1560}px`;
  }
  requestAnimationFrame(testTakt);
}

// Welche GPU rechnet WebGL? (SwiftShader/llvmpipe = Software, sonst die echte GPU)
function webglRenderer() {
  try {
    const gl = document.createElement('canvas').getContext('webgl2') || document.createElement('canvas').getContext('webgl');
    if (!gl) return 'kein WebGL';
    const info = gl.getExtension('WEBGL_debug_renderer_info');
    return info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
  } catch (e) {
    return `Fehler: ${e}`;
  }
}

// --- Verbindung zum Steuerdienst ----------------------------------------------------------

function verbinden() {
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  let ping;
  ws.onopen = () => {
    verbunden = true;
    ws.send(JSON.stringify({ typ: 'renderer', webgl: webglRenderer() }));
    $('verbindung').hidden = true;
    ping = setInterval(() => ws.readyState === WebSocket.OPEN && ws.send('ping'), 20000);
  };
  ws.onmessage = (m) => {
    const daten = JSON.parse(m.data);
    if (daten.typ === 'zustand') {
      zustand = vorschau ? { ...daten, ansicht: vorschau } : daten;
      zeichnen();
    }
  };
  ws.onclose = () => {
    verbunden = false;
    clearInterval(ping);
    $('verbindung').hidden = false;
    setTimeout(verbinden, 2000);
  };
}

// ?vorschau=test (oder start, …) erzwingt eine Ansicht, z. B. für die Latenzmessung im Laptop-Browser.
const vorschau = params.get('vorschau');

async function starten() {
  try {
    const r = await fetch('/api/ui-config');
    if (r.ok) uiConfig = { ...uiConfig, ...(await r.json()) };
  } catch (e) {
    console.warn('ui-config nicht erreichbar', e);
  }
  zustand = { ansicht: vorschau || 'start', kameras: [], ha: [], ereignisse: [], sprache: { status: 'bereit', text: '' } };
  zeichnen();
  sekundenTakt();
  setInterval(sekundenTakt, 1000);
  requestAnimationFrame(testTakt);
  verbinden();
}

starten();
