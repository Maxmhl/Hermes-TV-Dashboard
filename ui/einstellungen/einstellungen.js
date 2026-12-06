// Hermes TV – Einstellungsseite. Lädt die Konfiguration vom Steuerdienst, bearbeitet sie und speichert sie zurück.

const $ = (id) => document.getElementById(id);
const GEHEIM = '••••••••';

let config = null;        // Konfiguration, wie sie bearbeitet wird
let system = {};          // GPUs, Modus, Renderer, Pi-Status
let original = '';        // Stand beim Laden, für „ungespeichert“
let gruppen = [];         // Gruppen als Liste (im Speicherformat ein dict)
let entities = new Map(); // Entities aus Home Assistant

// --- Hilfen --------------------------------------------------------------------------

async function api(methode, pfad, daten) {
  const r = await fetch(pfad, {
    method: methode,
    headers: daten !== undefined ? { 'Content-Type': 'application/json' } : {},
    body: daten !== undefined ? JSON.stringify(daten) : undefined,
    credentials: 'same-origin',
  });
  if (r.status === 401 && !pfad.endsWith('/zugang')) {
    zeigeAnmeldung(true);
    throw new Error('Nicht angemeldet');
  }
  const typ = r.headers.get('content-type') || '';
  const inhalt = typ.includes('json') ? await r.json() : await r.text();
  if (!r.ok) throw new Error((inhalt && inhalt.detail) || `Fehler ${r.status}`);
  return inhalt;
}

function holen(obj, pfad) {
  return pfad.split('.').reduce((o, k) => (o == null ? undefined : o[k]), obj);
}
function setzen(obj, pfad, wert) {
  const teile = pfad.split('.');
  let o = obj;
  for (const k of teile.slice(0, -1)) o = o[k] ??= {};
  o[teile.at(-1)] = wert;
}
function el(tag, eigenschaften = {}, ...kinder) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(eigenschaften)) {
    if (k === 'class') e.className = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'list' || k === 'style') e.setAttribute(k, v);
    else if (k in e) e[k] = v;
    else e.setAttribute(k, v);
  }
  for (const kind of kinder) if (kind != null) e.append(kind);
  return e;
}
function feld(beschriftung, eingabe, klasse) {
  return el('label', klasse ? { class: klasse } : {}, beschriftung, eingabe);
}
function meldung(id, text, art = '') {
  const m = $(id);
  m.textContent = text;
  m.className = `meldung ${art}`;
}
const liste = (text) => (text || '').split(',').map((s) => s.trim()).filter(Boolean);
function schoenerTitel(name) {
  let t = name.replace(/[_-]+/g, ' ').trim();
  t = t.replace(/(?<=[a-z])ae(?=[a-z]|$)/g, 'ä').replace(/(?<=[a-z])oe(?=[a-z]|$)/g, 'ö').replace(/(?<=[a-z])ue(?=[a-z]|$)/g, 'ü');
  return t.charAt(0).toUpperCase() + t.slice(1);
}
async function kopieren(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const t = el('textarea', { value: text });
    document.body.append(t);
    t.select();
    document.execCommand('copy');
    t.remove();
  }
}

// --- Anmeldung -------------------------------------------------------------------------

let ersteEinrichtung = false;

function zeigeAnmeldung(eingerichtet) {
  ersteEinrichtung = !eingerichtet;
  $('app').hidden = true;
  $('anmeldung').hidden = false;
  $('anmelde-titel').textContent = ersteEinrichtung ? 'Passwort festlegen' : 'Anmelden';
  $('anmelde-text').textContent = ersteEinrichtung
    ? 'Erster Start: Lege ein Passwort für die Einstellungen fest (mindestens 6 Zeichen).'
    : 'Passwort für die Einstellungen eingeben.';
  $('pw2-zeile').hidden = !ersteEinrichtung;
  $('anmelde-knopf').textContent = ersteEinrichtung ? 'Festlegen' : 'Anmelden';
  $('pw1').focus();
}

$('anmelde-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const pw = $('pw1').value;
  $('anmelde-fehler').hidden = true;
  if (ersteEinrichtung && pw !== $('pw2').value) {
    $('anmelde-fehler').textContent = 'Die Passwörter stimmen nicht überein.';
    $('anmelde-fehler').hidden = false;
    return;
  }
  try {
    await api('POST', '/api/einstellungen/zugang', { passwort: pw });
    $('pw1').value = $('pw2').value = '';
    $('anmeldung').hidden = true;
    await laden();
  } catch (err) {
    $('anmelde-fehler').textContent = err.message;
    $('anmelde-fehler').hidden = false;
  }
});

$('abmelden').addEventListener('click', async () => {
  await api('POST', '/api/einstellungen/abmelden');
  location.reload();
});

$('pw-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    await api('POST', '/api/einstellungen/zugang', { passwort: $('pw-alt').value, neues_passwort: $('pw-neu').value });
    $('pw-alt').value = $('pw-neu').value = '';
    meldung('pw-meldung', 'Passwort geändert', 'gut');
  } catch (err) {
    meldung('pw-meldung', err.message, 'fehler');
  }
});

// --- Laden, Binden, Speichern ----------------------------------------------------------------

async function laden() {
  const d = await api('GET', '/api/einstellungen');
  config = d.config;
  system = d.system;
  gruppen = Object.entries(config.gruppen || {}).map(([name, g]) => ({ name, kameras: g.kameras || [], aliase: g.aliase || [] }));
  if (!config.netz.adresse) config.netz.adresse = location.host;
  $('controller-port').value = system.controller_port;
  $('port-zeile').hidden = system.modus !== 'nativ';
  original = JSON.stringify(nutzlast());
  $('app').hidden = false;
  alleZeichnen();
  ladePiEnv();
  zeigeSeite();
}

function alleZeichnen() {
  binden();
  zeichneStatus();
  zeichneKameras();
  zeichneGruppen();
  zeichneEreignisKameras();
  zeichneWerte();
  zeichneGpus();
  geaendert();
}

function binden() {
  document.querySelectorAll('[data-pfad]').forEach((e) => {
    const wert = holen(config, e.dataset.pfad);
    if (e.type === 'checkbox') e.checked = !!wert;
    else if (e.dataset.typ === 'liste') e.value = (wert || []).join(', ');
    else e.value = wert ?? '';
  });
}

document.addEventListener('input', (ev) => {
  const e = ev.target;
  if (!e.dataset || !e.dataset.pfad || !config) return;
  let wert;
  if (e.type === 'checkbox') wert = e.checked;
  else if (e.dataset.typ === 'zahl') wert = e.value === '' ? null : Number(e.value);
  else if (e.dataset.typ === 'liste') wert = liste(e.value);
  else wert = e.value === '' ? null : e.value;
  setzen(config, e.dataset.pfad, wert);
  if (e.dataset.pfad === 'netz.adresse') zeichneStatus();
  geaendert();
});
document.addEventListener('change', (ev) => {
  if (ev.target.tagName === 'SELECT' || ev.target.type === 'checkbox') ev.target.dispatchEvent(new Event('input', { bubbles: true }));
});

function nutzlast() {
  const c = structuredClone(config);
  c.gruppen = Object.fromEntries(
    gruppen.filter((g) => g.name.trim()).map((g) => [g.name.trim().toLowerCase().replace(/[^a-z0-9_]+/g, '_'), { kameras: g.kameras, aliase: g.aliase }]),
  );
  for (const k of c.kameras) {
    if (k.substream_quelle && !k.substream) k.substream = `${k.name}_sub`;
    if (!k.substream_quelle && k.substream === `${k.name}_sub`) k.substream = null;
  }
  return { config: c, controller_port: Number($('controller-port').value) || system.controller_port };
}

function geaendert() {
  const anders = original && JSON.stringify(nutzlast()) !== original;
  document.querySelector('.speicherleiste').classList.toggle('ungespeichert', !!anders);
  if (anders) meldung('speicher-meldung', 'Ungespeicherte Änderungen', '');
  else if ($('speicher-meldung').textContent === 'Ungespeicherte Änderungen') meldung('speicher-meldung', '');
}

$('speichern').addEventListener('click', async () => {
  const knopf = $('speichern');
  knopf.disabled = true;
  const daten = nutzlast();
  const portNeu = daten.controller_port !== system.controller_port;
  try {
    const r = await api('PUT', '/api/einstellungen', daten);
    meldung('speicher-meldung', `Gespeichert${r.aktionen.length ? ' · ' + r.aktionen.join(' · ') : ''}`, 'gut');
    if (portNeu) {
      meldung('speicher-meldung', `Gespeichert. Der Steuerdienst wechselt auf Port ${daten.controller_port} – Weiterleitung in TrueNAS anpassen.`, 'gut');
    } else {
      setTimeout(() => laden().catch(() => {}), 800);
    }
  } catch (err) {
    meldung('speicher-meldung', err.message, 'fehler');
  } finally {
    knopf.disabled = false;
  }
});
$('verwerfen').addEventListener('click', () => laden().then(() => meldung('speicher-meldung', 'Änderungen verworfen')));

// --- Übersicht ---------------------------------------------------------------------------------

function zeichneStatus() {
  const kacheln = $('status-kacheln');
  kacheln.replaceChildren();
  const kachel = (titel, text, art) => kacheln.append(el('div', { class: 'kachel' }, el('div', { class: 'titel' }, titel),
    el('div', { class: 'wert' }, el('span', { class: `punkt ${art}` }), text)));

  const gpus = system.gpus || [];
  kachel('GPU', gpus.length ? gpus.map((g) => `${g.name} (Treiber ${g.treiber})`).join(', ') : 'keine sichtbar', gpus.length ? 'gut' : 'warnung');
  const webgl = (system.renderer || {}).webgl;
  const gpuWebgl = webgl && /nvidia|tesla|v100/i.test(webgl);
  kachel('Renderer (WebGL)', webgl || 'noch keine Meldung', !webgl ? '' : gpuWebgl ? 'gut' : 'warnung');
  const tv = system.tv || {};
  kachel('Raspberry Pi', tv.online ? 'verbunden' : 'nicht verbunden', tv.online ? 'gut' : 'fehler');
  kachel('Fernseher', tv.tv === 'on' ? 'an' : tv.tv === 'standby' ? 'Standby' : 'unbekannt', tv.tv === 'on' ? 'gut' : '');
  kachel('Kameras', `${config.kameras.length} eingetragen`, config.kameras.length ? 'gut' : 'warnung');
  kachel('Betrieb', system.modus === 'nativ' ? 'Container mit systemd' : 'Docker', '');

  const adresse = config.netz.adresse || location.host;
  $('hermes-yaml').textContent = `mcp_servers:\n  hermes-tv:\n    url: "http://${adresse}/mcp"`;
}

// --- Kameras ---------------------------------------------------------------------------------------

function zeichneKameras() {
  const ziel = $('kamera-liste');
  ziel.replaceChildren();
  if (!config.kameras.length) ziel.append(el('p', { class: 'leer' }, 'Noch keine Kameras. Oben mit Frigate verbinden oder von Hand hinzufügen.'));
  config.kameras.forEach((k, i) => {
    const eingabe = (schluessel, extra = {}) => el('input', {
      value: Array.isArray(k[schluessel]) ? k[schluessel].join(', ') : k[schluessel] ?? '',
      oninput: (e) => { k[schluessel] = schluessel === 'aliase' ? liste(e.target.value) : (e.target.value || null); geaendert(); },
      ...extra,
    });
    ziel.append(el('div', { class: 'eintrag' },
      el('div', { class: 'eintrag-kopf' },
        el('strong', {}, (k.titel || k.name).toUpperCase()),
        el('button', { type: 'button', class: 'loeschen', onclick: () => { config.kameras.splice(i, 1); zeichneKameras(); zeichneEreignisKameras(); zeichneGruppen(); geaendert(); } }, 'Entfernen')),
      el('div', { class: 'raster-kamera' },
        feld('Name (Stream)', eingabe('name', { placeholder: 'haustuer' })),
        feld('Anzeigename', eingabe('titel', { placeholder: 'Haustür' })),
        feld('Weitere Namen für Sprachbefehle', eingabe('aliase', { placeholder: 'mit Komma trennen' })),
        feld('Quelle Hauptstream', eingabe('quelle', { placeholder: 'rtsp://192.168.178.99:8554/haustuer' }), 'breit'),
        feld('Quelle Substream (optional)', eingabe('substream_quelle', { placeholder: 'rtsp://… (kleinerer Stream der Kamera)' }), 'breit'))));
  });
}

$('kamera-neu').addEventListener('click', () => {
  config.kameras.push({ name: `kamera${config.kameras.length + 1}`, titel: '', aliase: [], quelle: '', substream_quelle: '', substream: null });
  zeichneKameras();
  zeichneEreignisKameras();
  geaendert();
});

$('frigate-laden').addEventListener('click', async () => {
  const knopf = $('frigate-laden');
  knopf.disabled = true;
  meldung('frigate-meldung', 'Verbinde …');
  try {
    const r = await api('POST', '/api/einstellungen/test/frigate', {
      url: config.frigate.url || '', benutzer: config.frigate.benutzer, passwort: config.frigate.passwort,
      rtsp_port: Number($('frigate-rtsp').value) || 8554,
    });
    if (!r.ok) {
      if (r.url) config.frigate.url = r.url;
      binden();
      meldung('frigate-meldung', r.fehler, 'fehler');
      return;
    }
    config.frigate.url = r.url;
    let neu = 0;
    for (const fk of r.kameras) {
      const vorhanden = config.kameras.find((k) => k.name === fk.name);
      if (vorhanden) {
        vorhanden.quelle ||= fk.quelle;
        vorhanden.substream_quelle ||= fk.substream_quelle;
      } else {
        config.kameras.push({ name: fk.name, titel: schoenerTitel(fk.name), aliase: [], quelle: fk.quelle, substream_quelle: fk.substream_quelle, substream: null });
        neu++;
      }
    }
    let hinweis = '';
    if (!config.mqtt.host && r.mqtt.host && r.mqtt.host.includes('.')) {
      Object.assign(config.mqtt, { host: r.mqtt.host, port: r.mqtt.port || 1883, benutzer: r.mqtt.benutzer || config.mqtt.benutzer });
      hinweis = ' · MQTT aus Frigate übernommen';
    }
    config.mqtt.frigate_topic = r.mqtt.frigate_topic || config.mqtt.frigate_topic;
    binden();
    zeichneKameras();
    zeichneEreignisKameras();
    zeichneGruppen();
    geaendert();
    const ohneQuelle = r.kameras.filter((k) => !k.quelle).length;
    meldung('frigate-meldung', `Frigate ${r.version}: ${r.kameras.length} Kameras, ${neu} neu${hinweis}` +
      (ohneQuelle ? ` · ${ohneQuelle} ohne Stream – Quelle von Hand eintragen` : ''), 'gut');
  } catch (err) {
    meldung('frigate-meldung', err.message, 'fehler');
  } finally {
    knopf.disabled = false;
  }
});

function zeichneGruppen() {
  const ziel = $('gruppen-liste');
  ziel.replaceChildren();
  if (!gruppen.length) ziel.append(el('p', { class: 'leer' }, 'Keine Gruppen.'));
  gruppen.forEach((g, i) => {
    const chips = el('div', { class: 'chips' });
    for (const k of config.kameras) {
      chips.append(el('label', { class: 'chip' },
        el('input', { type: 'checkbox', checked: g.kameras.includes(k.name), onchange: (e) => {
          g.kameras = e.target.checked ? [...g.kameras, k.name] : g.kameras.filter((n) => n !== k.name);
          geaendert();
        } }), k.titel || k.name));
    }
    ziel.append(el('div', { class: 'eintrag' },
      el('div', { class: 'eintrag-kopf' },
        el('strong', {}, (g.name || 'Neue Gruppe').toUpperCase()),
        el('button', { type: 'button', class: 'loeschen', onclick: () => { gruppen.splice(i, 1); zeichneGruppen(); geaendert(); } }, 'Entfernen')),
      el('div', { class: 'raster2' },
        feld('Name', el('input', { value: g.name, placeholder: 'aussen', oninput: (e) => { g.name = e.target.value; geaendert(); } })),
        feld('Namen für Sprachbefehle', el('input', { value: g.aliase.join(', '), placeholder: 'Außenkameras, draußen',
          oninput: (e) => { g.aliase = liste(e.target.value); geaendert(); } }))),
      el('p', { class: 'leise' }, 'Kameras:'), chips));
  });
}
$('gruppe-neu').addEventListener('click', () => { gruppen.push({ name: '', kameras: [], aliase: [] }); zeichneGruppen(); geaendert(); });

function zeichneEreignisKameras() {
  const ziel = $('ereignis-kameras');
  ziel.replaceChildren();
  config.ereignis.kameras ||= [];
  for (const k of config.kameras) {
    ziel.append(el('label', { class: 'chip' },
      el('input', { type: 'checkbox', checked: config.ereignis.kameras.includes(k.name), onchange: (e) => {
        const l = config.ereignis.kameras;
        config.ereignis.kameras = e.target.checked ? [...l, k.name] : l.filter((n) => n !== k.name);
        geaendert();
      } }), k.titel || k.name));
  }
  if (!config.kameras.length) ziel.append(el('span', { class: 'leer' }, 'Erst Kameras eintragen.'));
}

// --- Home Assistant ------------------------------------------------------------------------------------

const TEXTE = {
  alarm_control_panel: { disarmed: 'Unscharf', armed_home: 'Scharf (zu Hause)', armed_away: 'Scharf', armed_night: 'Scharf (Nacht)', triggered: 'AUSGELÖST' },
  lock: { locked: 'Verriegelt', unlocked: 'Offen', jammed: 'Blockiert' },
  door: { off: 'Geschlossen', on: 'Offen' }, window: { off: 'Geschlossen', on: 'Offen' }, opening: { off: 'Geschlossen', on: 'Offen' },
  occupancy: { off: 'Leer', on: 'Anwesend' }, presence: { off: 'Weg', on: 'Anwesend' }, motion: { off: 'Ruhig', on: 'Bewegung' },
};
const texteZuText = (t) => Object.entries(t || {}).map(([k, v]) => `${k}=${v}`).join(', ');
const textZuTexte = (s) => Object.fromEntries(liste(s).map((p) => p.split('=').map((x) => x.trim())).filter((p) => p.length === 2 && p[0]));

function zeichneWerte() {
  const ziel = $('wert-liste');
  ziel.replaceChildren();
  const werte = config.homeassistant.werte;
  if (!werte.length) ziel.append(el('p', { class: 'leer' }, 'Noch keine Werte. Erst oben verbinden, dann „+ Wert“.'));
  werte.forEach((w, i) => {
    const texte = el('input', { value: texteZuText(w.texte), placeholder: 'off=Geschlossen, on=Offen',
      oninput: (e) => { w.texte = textZuTexte(e.target.value); geaendert(); } });
    const titel = el('input', { value: w.titel || '', placeholder: 'Haustür', oninput: (e) => { w.titel = e.target.value; geaendert(); } });
    const einheit = el('input', { value: w.einheit || '', placeholder: '°C', oninput: (e) => { w.einheit = e.target.value || null; geaendert(); } });
    const entity = el('input', { value: w.entity || '', placeholder: 'binary_sensor.haustuer', list: 'entity-liste',
      oninput: (e) => {
        w.entity = e.target.value;
        const info = entities.get(w.entity);
        if (info) {
          if (!w.titel) { w.titel = info.name || w.entity; titel.value = w.titel; }
          if (!w.einheit && info.einheit) { w.einheit = info.einheit; einheit.value = info.einheit; }
          const vorlage = TEXTE[info.klasse] || TEXTE[w.entity.split('.')[0]];
          if (vorlage && !Object.keys(w.texte || {}).length) { w.texte = { ...vorlage }; texte.value = texteZuText(w.texte); }
        }
        geaendert();
      } });
    const seite = el('select', { onchange: (e) => { w.seite = e.target.value; geaendert(); } },
      ...[['links', 'Links (Haus)'], ['rechts', 'Rechts (Systeme)'], ['kopf', 'Oben (Kopfzeile)']]
        .map(([v, t]) => el('option', { value: v, selected: w.seite === v }, t)));
    ziel.append(el('div', { class: 'eintrag' },
      el('div', { class: 'raster-wert' },
        feld('Entity', entity), feld('Titel', titel), feld('Platz', seite), feld('Einheit', einheit),
        el('button', { type: 'button', class: 'loeschen', onclick: () => { werte.splice(i, 1); zeichneWerte(); geaendert(); } }, 'Entfernen')),
      el('div', { style: 'margin-top:10px' }, feld('Zustände übersetzen (optional)', texte))));
  });
}
$('wert-neu').addEventListener('click', () => {
  config.homeassistant.werte.push({ titel: '', entity: '', seite: 'links', einheit: null, attribut: null, texte: {} });
  zeichneWerte();
  geaendert();
});

$('ha-laden').addEventListener('click', async () => {
  const knopf = $('ha-laden');
  knopf.disabled = true;
  meldung('ha-meldung', 'Verbinde …');
  try {
    const r = await api('POST', '/api/einstellungen/test/ha', { url: config.homeassistant.url || '', token: config.homeassistant.token });
    if (!r.ok) { meldung('ha-meldung', r.fehler, 'fehler'); return; }
    config.homeassistant.url = r.url;
    binden();
    entities = new Map(r.entities.map((e) => [e.entity, e]));
    $('entity-liste').replaceChildren(...r.entities.map((e) =>
      el('option', { value: e.entity, label: `${e.name || ''} = ${e.zustand}${e.einheit ? ' ' + e.einheit : ''}` })));
    meldung('ha-meldung', `Verbunden · ${r.anzahl} Entities zur Auswahl`, 'gut');
    geaendert();
  } catch (err) {
    meldung('ha-meldung', err.message, 'fehler');
  } finally {
    knopf.disabled = false;
  }
});

// --- MQTT, Darstellung, Pi --------------------------------------------------------------------------------

$('mqtt-testen').addEventListener('click', async () => {
  meldung('mqtt-meldung', 'Teste …');
  const m = config.mqtt;
  try {
    const r = await api('POST', '/api/einstellungen/test/mqtt', { host: m.host || '', port: m.port || 1883, benutzer: m.benutzer, passwort: m.passwort });
    meldung('mqtt-meldung', r.ok ? 'Verbindung klappt' : r.fehler, r.ok ? 'gut' : 'fehler');
  } catch (err) {
    meldung('mqtt-meldung', err.message, 'fehler');
  }
});

function zeichneGpus() {
  const auswahl = $('gpu-auswahl');
  const gpus = system.gpus || [];
  const optionen = gpus.length ? gpus.map((g) => [g.index, `GPU ${g.index}: ${g.name}`]) : [[0, 'GPU 0 (keine sichtbar)']];
  auswahl.replaceChildren(...optionen.map(([v, t]) => el('option', { value: v, selected: config.renderer.gpu_index === v }, t)));
}

async function ladePiEnv() {
  try {
    $('pi-env').textContent = await api('GET', '/api/einstellungen/pi.env');
  } catch {
    $('pi-env').textContent = 'Erst speichern, dann erscheinen hier die Werte für den Pi.';
  }
}

document.querySelectorAll('[data-kopieren]').forEach((k) => k.addEventListener('click', async () => {
  await kopieren($(k.dataset.kopieren).textContent);
  const alt = k.textContent;
  k.textContent = 'Kopiert';
  setTimeout(() => { k.textContent = alt; }, 1500);
}));

// --- Navigation -----------------------------------------------------------------------------------

function zeigeSeite() {
  const ziel = (location.hash || '#uebersicht').slice(1);
  document.querySelectorAll('.seite').forEach((s) => { s.hidden = s.id !== `seite-${ziel}`; });
  document.querySelectorAll('.navi a').forEach((a) => a.classList.toggle('aktiv', a.dataset.ziel === ziel));
  if (ziel === 'pi') ladePiEnv();
  window.scrollTo(0, 0);
}
window.addEventListener('hashchange', zeigeSeite);
window.addEventListener('beforeunload', (e) => {
  if (original && JSON.stringify(nutzlast()) !== original) e.preventDefault();
});

// --- Start -------------------------------------------------------------------------------------------

(async () => {
  const z = await api('GET', '/api/einstellungen/zugang');
  if (!z.angemeldet) zeigeAnmeldung(z.eingerichtet);
  else await laden();
})();
