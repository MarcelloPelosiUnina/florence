// Interfaccia: pannelli, luoghi ed etichette, minimappa, bussola, ora, qualità, aiuto, crediti.
import * as THREE from 'three';
import { QUALITY } from './config.js';

const $ = (s, r = document) => r.querySelector(s);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const KIND = {
  church: 'chiesa', palace: 'palazzo', museum: 'museo', square: 'piazza', bridge: 'ponte',
  tower: 'torre', monument: 'monumento', garden: 'giardino', other: 'luogo',
};

export const HELP = {
  mappa: {
    title: 'Comandi · Mappa',
    rows: [
      ['Trascina', 'sposta la mappa'],
      ['Tasto destro, Ctrl o Maiusc + trascina', 'ruota e inclina'],
      ['Rotella', 'avvicina / allontana verso il cursore'],
      ['Doppio clic', 'vola sul punto'],
      ['Clic', 'segna un punto da cui partire a piedi'],
      ['W A S D / frecce', 'sposta'],
      ['Q E · R F · + −', 'ruota · inclina · zoom'],
      ['Touch', 'un dito sposta, due dita zoom, rotazione e inclinazione'],
    ],
  },
  piedi: {
    title: 'Comandi · A piedi',
    rows: [
      ['Mouse', 'guarda intorno (clic sulla scena per catturare il puntatore)'],
      ['W A S D / frecce', 'cammina'],
      ['Maiusc', 'corri'],
      ['Q E', 'gira'],
      ['Esc', 'torna alla mappa, sopra dove eri'],
    ],
  },
  drone: {
    title: 'Comandi · Drone',
    rows: [
      ['Mouse', 'orienta lo sguardo (clic sulla scena per catturare il puntatore)'],
      ['W A S D', 'avanti, indietro, di lato'],
      ['E / Spazio · Q / Ctrl', 'sali · scendi'],
      ['Rotella', 'velocità'],
      ['Maiusc', 'velocità ×3'],
      ['Esc', 'torna alla mappa'],
    ],
  },
};

const HINTS = {
  mappa: 'Trascina per spostarti · tasto destro per ruotare · rotella per avvicinarti · doppio clic per volare',
  piedi: 'W A S D per camminare · Maiusc per correre · Esc per tornare alla mappa',
  drone: 'W A S D e Q / E per volare · rotella per la velocità · Esc per tornare alla mappa',
};

export class UI {
  constructor({ nav, camera, grids, manifest, base, atmosphere, onQuality, onHour }) {
    this.nav = nav; this.camera = camera; this.grids = grids; this.m = manifest; this.base = base;
    this.atmo = atmosphere; this.onQuality = onQuality; this.onHour = onHour;
    this.places = [];
    this.labels = [];
    this.showLabels = localStorage.getItem('fi3d.labels') !== '0';
    this._hintTimer = 0;
    this._labelCursor = 0;
    this._bindPanels();
    this._bindModes();
    this._bindKeys();
    this._bindTime();
    this._bindQuality();
    this._credits();
    this._minimapInit();
    $('#compass').addEventListener('click', () => this.nav.resetNorth());
    nav.addEventListener('mode', (e) => this._onMode(e.detail.mode));
    nav.addEventListener('marker', (e) => { this.marker = e.detail; });
    nav.addEventListener('speed', (e) => this.hint(`Velocità del drone: ${Math.round(e.detail.speed * 3.6)} km/h`, 1500));
    this._onMode(nav.mode, true);
  }

  // ------------------------------------------------------------------ pannelli
  _bindPanels() {
    for (const b of document.querySelectorAll('#tools button[data-panel]')) b.addEventListener('click', () => this.toggle(b.dataset.panel));
    for (const p of document.querySelectorAll('.panel .close')) p.addEventListener('click', () => this.toggle(p.closest('.panel').id.replace('panel-', ''), false));
  }
  toggle(name, force) {
    const p = $('#panel-' + name);
    const show = force ?? p.hidden;
    for (const q of document.querySelectorAll('.panel')) if (q !== p && show) q.hidden = true;
    p.hidden = !show;
    for (const b of document.querySelectorAll('#tools button[data-panel]')) b.classList.toggle('on', !$('#panel-' + b.dataset.panel).hidden);
    if (show && name === 'places') setTimeout(() => $('#placeSearch').focus(), 0);
    if (show && name === 'help') this._renderHelp();
    if (show && this.nav.locked) document.exitPointerLock();
  }
  closeAll() { for (const q of document.querySelectorAll('.panel')) q.hidden = true; for (const b of document.querySelectorAll('#tools button')) b.classList.remove('on'); }

  _bindModes() {
    for (const b of document.querySelectorAll('#modes button')) b.addEventListener('click', () => this.nav.setMode(b.dataset.mode));
  }
  _onMode(mode, initial) {
    document.body.classList.remove('mode-mappa', 'mode-piedi', 'mode-drone');
    document.body.classList.add('mode-' + mode);
    for (const b of document.querySelectorAll('#modes button')) b.setAttribute('aria-selected', b.dataset.mode === mode ? 'true' : 'false');
    $('#crosshair').hidden = mode === 'mappa';
    if (!$('#panel-help').hidden) this._renderHelp();
    if (!initial) this.hint(HINTS[mode], 4500);
  }
  _renderHelp() {
    const h = HELP[this.nav.mode];
    $('#helpTitle').textContent = h.title;
    $('#helpList').innerHTML = h.rows.map(([k, v]) => `<dt>${esc(k).replace(/\b([A-Z]|Esc|Maiusc|Ctrl|Spazio)\b/g, '<kbd>$1</kbd>')}</dt><dd>${esc(v)}</dd>`).join('');
  }
  hint(text, ms = 3000) {
    const h = $('#hint');
    h.textContent = text; h.classList.add('show');
    clearTimeout(this._hintTimer);
    this._hintTimer = setTimeout(() => h.classList.remove('show'), ms);
  }

  _bindKeys() {
    window.addEventListener('keydown', (e) => {
      const t = e.target;
      if (t && (t.tagName === 'INPUT' && t.type !== 'range' && t.type !== 'checkbox')) {
        if (e.code === 'Escape') { t.blur(); this.closeAll(); }
        return;
      }
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.code === 'Digit1' || e.code === 'Numpad1') this.nav.setMode('mappa');
      else if (e.code === 'Digit2' || e.code === 'Numpad2') this.nav.setMode('piedi');
      else if (e.code === 'Digit3' || e.code === 'Numpad3') this.nav.setMode('drone');
      else if (e.code === 'KeyL' && this.nav.mode !== 'drone') this.toggle('places');
      else if (e.code === 'KeyT') this.toggle('time');
      else if (e.code === 'KeyH' || e.key === '?') this.toggle('help');
      else if (e.code === 'KeyN') this.nav.resetNorth();
      else if (e.code === 'Escape' && this.nav.mode === 'mappa') this.closeAll();
      else return;
      e.preventDefault();
    });
  }

  // ------------------------------------------------------------------ ora del giorno
  _bindTime() {
    const r = $('#timeRange');
    r.addEventListener('input', () => this.setHour(+r.value, true));
  }
  setHour(h, fromUser) {
    const hh = Math.floor(h), mm = Math.round((h - hh) * 60 / 5) * 5;
    $('#timeLabel').textContent = `${String(hh + (mm === 60 ? 1 : 0)).padStart(2, '0')}:${String(mm % 60).padStart(2, '0')}`;
    $('#timeRange').value = h;
    if (fromUser) this.onHour(h);
  }

  // ------------------------------------------------------------------ qualità
  _bindQuality() {
    for (const b of document.querySelectorAll('#qualityChoices button')) b.addEventListener('click', () => this.onQuality(b.dataset.q));
  }
  setQuality(key, needsReloadForOrtho) {
    const q = QUALITY[key];
    $('#qualityLabel').textContent = q.label;
    for (const b of document.querySelectorAll('#qualityChoices button')) b.classList.toggle('on', b.dataset.q === key);
    const parts = [
      `Risoluzione ×${q.pixelRatio}`,
      q.shadows ? `ombre ${q.shadowMap}px fino a ${q.shadowRange} m` : 'senza ombre dinamiche',
      q.drawDistance > 1e8 ? 'tutto visibile' : `vista fino a ${(q.drawDistance / 1000).toFixed(1)} km`,
      `alberi ${Math.round(q.treeFraction * 100)}%`,
    ];
    $('#qualityNote').textContent = parts.join(' · ') + '.' + (needsReloadForOrtho ? ' La risoluzione dell\'ortofoto cambia al prossimo caricamento.' : '');
  }

  // ------------------------------------------------------------------ crediti
  _credits() {
    const list = (this.m.attribution || []).map((a) => {
      const label = esc(a.label || '');
      const url = a.url && /^https?:\/\//.test(a.url) ? `<a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.url.replace(/^https?:\/\//, ''))}</a>` : '';
      return `<li><div class="l">${label}</div><div class="m">${esc(a.license || '')}${url ? ' · ' + url : ''}</div></li>`;
    });
    $('#creditList').innerHTML = list.join('') || '<li><div class="m">Nessuna attribuzione nel manifest.</div></li>';
  }

  // ------------------------------------------------------------------ luoghi
  setPlaces(arr) {
    this.places = (arr || []).filter((p) => p && p.name && Number.isFinite(p.x) && Number.isFinite(p.z))
      .map((p, i) => ({ ...p, rank: p.rank || 3, id: i }));
    this.places.sort((a, b) => a.rank - b.rank || a.name.localeCompare(b.name, 'it'));
    const input = $('#placeSearch');
    input.addEventListener('input', () => this._renderPlaces(input.value));
    input.addEventListener('keydown', (e) => {
      const items = [...document.querySelectorAll('#placeList li[data-id]')];
      let i = items.findIndex((li) => li.classList.contains('sel'));
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        i = Math.max(0, Math.min(items.length - 1, i + (e.key === 'ArrowDown' ? 1 : -1)));
        items.forEach((li, j) => li.classList.toggle('sel', j === i));
        items[i]?.scrollIntoView({ block: 'nearest' });
      } else if (e.key === 'Enter') {
        const li = items[Math.max(0, i)]; if (li) this.goPlace(+li.dataset.id);
      }
    });
    $('#placeList').addEventListener('click', (e) => { const li = e.target.closest('li[data-id]'); if (li) this.goPlace(+li.dataset.id); });
    const tog = $('#labelsToggle');
    tog.checked = this.showLabels;
    tog.addEventListener('change', () => { this.showLabels = tog.checked; localStorage.setItem('fi3d.labels', tog.checked ? '1' : '0'); });
    this._renderPlaces('');
    this._buildLabels();
  }
  _renderPlaces(q) {
    const norm = (s) => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
    const nq = norm(q.trim());
    const list = this.places.filter((p) => !nq || norm(p.name).includes(nq) || norm(KIND[p.kind] || '').includes(nq));
    let html = '', last = 0;
    const heads = { 1: 'Principali', 2: 'Da vedere', 3: 'Altri luoghi' };
    for (const p of list.slice(0, 300)) {
      if (p.rank !== last) { html += `<li class="sep">${heads[p.rank] || ''}</li>`; last = p.rank; }
      html += `<li data-id="${p.id}" class="r${p.rank}"><span class="n">${esc(p.name)}</span><span class="t">${esc(KIND[p.kind] || 'luogo')}</span></li>`;
    }
    $('#placeList').innerHTML = html || '<li class="sep">Nessun risultato</li>';
    const first = document.querySelector('#placeList li[data-id]'); if (first && nq) first.classList.add('sel');
  }
  goPlace(id) {
    const p = this.places.find((q) => q.id === id);
    if (!p) return;
    this.nav.flyToPlace(p);
    this.hint(p.name, 3500);
    if (window.innerWidth < 760) this.toggle('places', false);
  }

  _buildLabels() {
    const root = $('#labels');
    root.innerHTML = '';
    this.labels = this.places.filter((p) => p.rank <= 2).map((p) => {
      const el = document.createElement('div');
      el.className = 'lbl r' + p.rank;
      el.innerHTML = `<span class="txt">${esc(p.name)}</span>`;
      el.style.opacity = '0';
      el.addEventListener('click', () => this.goPlace(p.id));
      root.appendChild(el);
      return { p, el, occluded: false, vis: false, anchor: new THREE.Vector3(p.x, (p.y ?? 0) + (p.height || 10) + 4, p.z) };
    });
  }

  _occluded(cam, a) {
    // marcia lungo il segmento camera → ancora sulla superficie superiore
    const g = this.grids;
    const n = 28;
    for (let i = 2; i < n - 1; i++) {
      const t = i / n;
      const x = cam.x + (a.x - cam.x) * t, y = cam.y + (a.y - cam.y) * t, z = cam.z + (a.z - cam.z) * t;
      if (g.inside(x, z) && g.topAt(x, z) > y + 1) return true;
    }
    return false;
  }

  updateLabels() {
    const cam = this.camera.position;
    const W = window.innerWidth, H = window.innerHeight;
    const on = this.showLabels && this.nav.mode !== 'drone' || (this.showLabels && this.nav.mode === 'drone');
    // occlusione: poche etichette per fotogramma
    for (let k = 0; k < 4 && this.labels.length; k++) {
      const L = this.labels[this._labelCursor++ % this.labels.length];
      L.occluded = this._occluded(cam, L.anchor);
    }
    const placed = [];
    const v = new THREE.Vector3();
    this._fwd = this._fwd || new THREE.Vector3();
    this._camDir = this.camera.getWorldDirection(this._camDir || new THREE.Vector3());
    const order = this.labels.map((L) => ({ L, d: cam.distanceTo(L.anchor) })).sort((a, b) => a.L.p.rank - b.L.p.rank || a.d - b.d);
    // rango 2: entra man mano che si scende. Dall'alto (> 420 m sul suolo) solo rango 1;
    // sotto, raggio e numero crescono al diminuire della quota
    const walking = this.nav.mode === 'piedi';
    const alt = Math.max(0, cam.y - (this.grids && this.grids.ground ? this.grids.groundAt(cam.x, cam.z) : 0));
    const k2 = walking ? 1 : 1 - Math.min(1, Math.max(0, (alt - 90) / 330));
    const max2 = walking ? 5 : Math.round(k2 * 6);
    const maxD2 = walking ? 260 : 140 + 340 * k2;
    let n2 = 0;
    for (const { L, d } of order) {
      let show = on;
      const maxD = L.p.rank === 1 ? (walking ? 1400 : 6000) : maxD2;
      if (d > maxD || (L.p.rank === 2 && n2 >= max2)) show = false;
      if (show) {
        const ahead = this._fwd.copy(L.anchor).sub(cam).dot(this._camDir) > 0;
        v.copy(L.anchor).project(this.camera);
        if (!ahead || Math.abs(v.x) > 1.1 || Math.abs(v.y) > 1.1) show = false;
        else if (L.occluded) show = false;
        else {
          const x = (v.x * 0.5 + 0.5) * W, y = (-v.y * 0.5 + 0.5) * H;
          const w = L.p.name.length * (L.p.rank === 1 ? 7.6 : 7.4) + 10, h = L.p.rank === 1 ? 20 : 15;
          const r = { x0: x - w / 2 - 12, x1: x + w / 2 + 12, y0: y - h - 22, y1: y - 4 };
          if (placed.some((q) => r.x0 < q.x1 && r.x1 > q.x0 && r.y0 < q.y1 && r.y1 > q.y0)) show = false;
          else {
            placed.push(r);
            if (L.p.rank === 2) n2++;
            L.el.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
          }
        }
      }
      if (show !== L.vis) { L.vis = show; L.el.style.opacity = show ? '1' : '0'; L.el.style.pointerEvents = show ? 'auto' : 'none'; }
    }
    // marker del punto scelto
    const mk = $('#marker');
    if (this.marker && this.nav.mode === 'mappa') {
      const ahead = this._fwd.set(this.marker.x, this.marker.y, this.marker.z).sub(cam).dot(this._camDir) > 0;
      v.set(this.marker.x, this.marker.y, this.marker.z).project(this.camera);
      if (ahead) { mk.hidden = false; mk.style.transform = `translate(${((v.x * 0.5 + 0.5) * W).toFixed(1)}px, ${((-v.y * 0.5 + 0.5) * H).toFixed(1)}px)`; }
      else mk.hidden = true;
    } else mk.hidden = true;
  }

  // ------------------------------------------------------------------ minimappa e bussola
  _minimapInit() {
    const box = $('#minimap');
    this.mm = { canvas: $('#minimap canvas'), img: null };
    this.mm.ctx = this.mm.canvas.getContext('2d');
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    this.mm.canvas.width = 232 * dpr; this.mm.canvas.height = 203 * dpr;
    this.mm.canvas.addEventListener('click', (e) => {
      const r = this.mm.canvas.getBoundingClientRect();
      const b = this.m.bounds;
      const x = b.minX + (e.clientX - r.left) / r.width * (b.maxX - b.minX);
      const z = b.minZ + (e.clientY - r.top) / r.height * (b.maxZ - b.minZ);
      this.nav.moveTo(x, z);
    });
    $('#minimapToggle').addEventListener('click', (e) => {
      e.stopPropagation(); box.classList.toggle('min');
      $('#minimapToggle').textContent = box.classList.contains('min') ? '+' : '–';
    });
  }
  setMinimapImage(img) { this.mm.img = img; }
  drawMinimap() {
    const { ctx, canvas, img } = this.mm;
    const W = canvas.width, H = canvas.height, b = this.m.bounds;
    ctx.clearRect(0, 0, W, H);
    if (img) ctx.drawImage(img, 0, 0, W, H); else { ctx.fillStyle = '#d8d0c0'; ctx.fillRect(0, 0, W, H); }
    const toMap = (x, z) => [(x - b.minX) / (b.maxX - b.minX) * W, (z - b.minZ) / (b.maxZ - b.minZ) * H];
    const c = this.camera.position;
    const hd = this.nav.heading();
    let [px, py] = toMap(c.x, c.z);
    if (this.nav.mode === 'mappa') [px, py] = toMap(this.nav.orbit.target.x, this.nav.orbit.target.z);
    const s = W / 232;
    // cono di vista
    const fov = this.camera.fov * Math.PI / 180 * this.camera.aspect * 0.5;
    const len = 34 * s;
    ctx.save();
    ctx.translate(px, py);
    ctx.rotate(hd);
    ctx.beginPath(); ctx.moveTo(0, 0);
    ctx.arc(0, 0, len, -Math.PI / 2 - Math.min(fov, 1.2), -Math.PI / 2 + Math.min(fov, 1.2));
    ctx.closePath();
    const grd = ctx.createRadialGradient(0, 0, 0, 0, 0, len);
    grd.addColorStop(0, 'rgba(165,81,47,0.55)'); grd.addColorStop(1, 'rgba(165,81,47,0)');
    ctx.fillStyle = grd; ctx.fill();
    ctx.beginPath(); ctx.arc(0, 0, 4.2 * s, 0, Math.PI * 2);
    ctx.fillStyle = '#a5512f'; ctx.fill();
    ctx.lineWidth = 1.6 * s; ctx.strokeStyle = '#f6f1e6'; ctx.stroke();
    ctx.restore();
    // nord
    ctx.fillStyle = 'rgba(43,38,33,.75)'; ctx.font = `${10 * s}px Segoe UI, sans-serif`; ctx.fillText('N', W - 13 * s, 13 * s);
    // bussola
    $('#rose').setAttribute('transform', `rotate(${(-hd * 180 / Math.PI).toFixed(1)} 32 32)`);
  }
}
