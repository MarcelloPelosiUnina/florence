// Avvio: renderer, caricamento dati, assemblaggio della scena, ciclo di rendering.
import * as THREE from 'three';
import { dataBase, fetchJSON, fetchBuffer, Grids } from './data.js';
import { Atmosphere } from './atmosphere.js';
import { ChunkManager } from './chunks.js';
import { buildWater, Trees, buildSkirt } from './scenery.js';
import { Navigator } from './nav/navigator.js';
import { UI } from './ui.js';
import { QUALITY, DEFAULT_QUALITY, DEFAULT_HOUR } from './config.js';

const $ = (s) => document.querySelector(s);
const params = new URLSearchParams(location.search);
const base = dataBase();

function hasClipControl() {
  try {
    const c = document.createElement('canvas');
    const gl = c.getContext('webgl2');
    if (!gl) return false;
    const ok = !!gl.getExtension('EXT_clip_control');
    const lose = gl.getExtension('WEBGL_lose_context'); if (lose) lose.loseContext();
    return ok;
  } catch { return false; }
}

function fail(msg) {
  $('#loadText').innerHTML = `<span class="err">${msg}</span>`;
  $('#loadBar').style.width = '0';
}

function readHash() {
  const h = location.hash.replace(/^#/, '');
  if (!h) return null;
  const o = {}; for (const [k, v] of new URLSearchParams(h)) o[k] = v;
  return o;
}

async function main() {
  const canvas = $('#scene');
  if (!document.createElement('canvas').getContext('webgl2')) { fail('Questo browser non supporta WebGL 2.'); return; }

  let qualityKey = localStorage.getItem('fi3d.quality');
  if (!QUALITY[qualityKey]) qualityKey = DEFAULT_QUALITY;
  if (QUALITY[params.get('q')]) qualityKey = params.get('q');
  const loadQuality = QUALITY[qualityKey];

  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: 'high-performance', reversedDepthBuffer: hasClipControl() });
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.NeutralToneMapping;
  renderer.shadowMap.type = THREE.PCFShadowMap;
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, loadQuality.pixelRatio));
  renderer.setSize(window.innerWidth, window.innerHeight, false);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(50, window.innerWidth / window.innerHeight, 1, 26000);
  const atmosphere = new Atmosphere(renderer, scene);

  // ---------------------------------------------------------------- manifest
  let manifest;
  try { manifest = await fetchJSON(base + 'manifest.json'); }
  catch (e) { fail(`Impossibile leggere ${base}manifest.json — ${e.message}`); console.error(e); return; }
  if (manifest.version !== 1) console.info('[manifest] versione', manifest.version);
  manifest.bounds = Object.assign({ minX: -1000, maxX: 1000, minZ: -875, maxZ: 875 }, manifest.bounds);
  manifest.chunkSize = manifest.chunkSize || 250;

  const grids = new Grids(manifest);
  const nav = new Navigator(camera, canvas, grids);
  const ui = new UI({
    nav, camera, grids, manifest, base, atmosphere,
    onQuality: (k) => applyQuality(k, true),
    onHour: (h) => { atmosphere.setHour(h); hashDirty = true; },
  });

  ui.setQuality(qualityKey, false);
  // vista iniziale
  const hs = readHash();
  nav.orbit.target.set(10, 2, -60); nav.orbit.gTarget.copy(nav.orbit.target);
  nav.orbit.dist = nav.orbit.gDist = 1650; nav.orbit.az = 0.32; nav.orbit.pitch = 47 * Math.PI / 180;
  let hour = DEFAULT_HOUR;
  if (hs && Number.isFinite(+hs.ora)) hour = Math.min(20.5, Math.max(5.5, +hs.ora));
  atmosphere.setHour(hour); ui.setHour(hour);
  if (hs && hs.m === 'mappa') nav.restore(hs);
  nav.applyOrbitPose();

  // ---------------------------------------------------------------- progresso
  const essentials = { ground: 0, solid: 0, places: 0, water: 0, trees: 0, minimap: 0 };
  let chunks = null;
  let entered = false;
  const minChunks = Math.min(8, manifest.chunks.length);
  function progress() {
    const ess = Object.values(essentials).reduce((a, b) => a + b, 0);
    const total = 6 + manifest.chunks.length;
    const done = ess + (chunks ? chunks.loaded + chunks.failed : 0);
    const frac = done / total;
    $('#loadBar').style.width = (frac * 100).toFixed(1) + '%';
    const ready = essentials.ground >= 1 && essentials.solid >= 1 && chunks && chunks.loaded >= minChunks;
    $('#enterBtn').disabled = !ready;
    const nC = chunks ? chunks.loaded : 0;
    $('#loadText').textContent = ready && nC < manifest.chunks.length
      ? `Pronto · ${nC} di ${manifest.chunks.length} settori caricati, il resto arriva mentre esplori`
      : nC >= manifest.chunks.length ? 'Tutto caricato' : `Caricamento: terreno e ${nC} di ${manifest.chunks.length} settori`;
    const pr = $('#progress');
    if (entered) {
      const left = manifest.chunks.length - nC - (chunks ? chunks.failed : 0);
      pr.hidden = left <= 0;
      pr.querySelector('i').style.width = (frac * 100).toFixed(0) + '%';
      pr.querySelector('span').textContent = `settori ${nC}/${manifest.chunks.length}`;
    }
    if (ready && params.has('auto') && !entered) enter();
  }
  function enter() {
    if (entered) return;
    entered = true;
    $('#loading').classList.add('gone');
    document.body.classList.remove('loading');
    setTimeout(() => { $('#loading').hidden = true; }, 900);
    canvas.focus();
    ui.hint('Trascina per spostarti · tasto destro per ruotare · rotella per avvicinarti · doppio clic per volare', 5000);
    if (hs && hs.m && hs.m !== 'mappa') nav.restore(hs);
    progress();
  }
  $('#enterBtn').addEventListener('click', enter);
  window.addEventListener('keydown', (e) => { if (!entered && e.key === 'Enter' && !$('#enterBtn').disabled) enter(); });

  const warn = (what) => (e) => { console.error(`[${what}]`, e); };

  // ---------------------------------------------------------------- dati globali
  const groundP = fetchBuffer(base + manifest.ground.file).then((b) => { grids.setGround(b); essentials.ground = 1; progress(); }).catch(warn('ground'));
  fetchBuffer(base + manifest.solid.file).then((b) => { grids.setSolid(b); essentials.solid = 1; progress(); }).catch(warn('solid'));
  if (manifest.places) fetchJSON(base + manifest.places).then((p) => { ui.setPlaces(p); essentials.places = 1; progress(); }).catch(warn('places'));
  else essentials.places = 1;
  if (manifest.water) fetchJSON(base + manifest.water).then((w) => {
    const mesh = buildWater(w);
    if (renderer.capabilities.reversedDepthBuffer) mesh.material.polygonOffset = false;
    scene.add(mesh); waterMesh = mesh; essentials.water = 1; progress();
  }).catch(warn('water'));
  else essentials.water = 1;
  const trees = new Trees(scene);
  if (manifest.trees && manifest.trees.count > 0) fetchBuffer(base + manifest.trees.file).then((b) => {
    trees.build(b, manifest.trees.count); trees.setFraction(QUALITY[qualityKey].treeFraction); essentials.trees = 1; progress();
  }).catch(warn('trees'));
  else essentials.trees = 1;
  if (manifest.minimap) {
    const img = new Image();
    img.onload = () => { ui.setMinimapImage(img); essentials.minimap = 1; progress(); };
    img.onerror = () => { essentials.minimap = 1; progress(); };
    img.src = base + manifest.minimap.file;
  } else essentials.minimap = 1;
  let waterMesh = null;

  await groundP;
  scene.add(buildSkirt(grids));
  chunks = new ChunkManager({ manifest, base, scene, grids, renderer, quality: loadQuality, onChunk: () => { progress(); } });
  chunks.setFocus(nav.orbit.target);
  chunks.pump();
  progress();

  // ---------------------------------------------------------------- qualità
  function applyQuality(k, fromUser) {
    if (!QUALITY[k]) return;
    qualityKey = k;
    const q = QUALITY[k];
    localStorage.setItem('fi3d.quality', k);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, q.pixelRatio));
    renderer.setSize(window.innerWidth, window.innerHeight, false);
    atmosphere.setShadows(q.shadows, q.shadowMap, q.shadowRange);
    if (chunks) { chunks.drawDistance = q.drawDistance; chunks.shadowRange = q.shadows ? q.shadowRange + 150 : 0; }
    trees.setFraction(q.treeFraction);
    ui.setQuality(k, fromUser && q.orthoSize !== loadQuality.orthoSize);
  }
  applyQuality(qualityKey, false);

  window.addEventListener('resize', () => {
    camera.aspect = window.innerWidth / window.innerHeight; camera.updateProjectionMatrix();
    renderer.setSize(window.innerWidth, window.innerHeight, false);
  });

  // ---------------------------------------------------------------- stato nell'URL
  let hashDirty = false, hashTimer = 0, lastHash = '';
  nav.addEventListener('mode', () => { hashDirty = true; });

  // ---------------------------------------------------------------- ciclo
  let lastT = performance.now();
  const frameTimes = [];
  let frame = 0;
  const stats = params.has('debug') ? $('#stats') : null;
  if (stats) stats.hidden = false;
  const loop = () => {
    const now = performance.now();
    const dt = Math.min((now - lastT) / 1000, 0.1);
    lastT = now;
    const t0 = performance.now();
    nav.update(dt);
    camera.updateMatrixWorld();
    chunks.setFocus(nav.mode === 'mappa' ? nav.orbit.target : camera.position);
    chunks.pump();
    chunks.updateVisibility(camera.position);
    atmosphere.update(dt, camera);
    if (waterMesh) waterMesh.material.uniforms.uLight.value = atmosphere.state.waterLight;
    renderer.render(scene, camera);
    ui.updateLabels();
    if (frame % 2 === 0) ui.drawMinimap();
    frame++;
    hashTimer -= dt;
    if (hashTimer <= 0) {
      hashTimer = 0.5;
      const s = nav.serialize();
      s.ora = +atmosphere.hour.toFixed(2);
      const h = new URLSearchParams(Object.entries(s).map(([k, v]) => [k, String(v)])).toString();
      if (h !== lastHash && (hashDirty || entered)) { history.replaceState(null, '', '#' + h); lastHash = h; hashDirty = false; }
    }
    const ft = performance.now() - t0;
    frameTimes.push(dt * 1000); if (frameTimes.length > 120) frameTimes.shift();
    if (stats && frame % 15 === 0) {
      const avg = frameTimes.reduce((a, b) => a + b, 0) / frameTimes.length;
      const info = renderer.info.render;
      stats.textContent = `${avg.toFixed(1)} ms/frame (${(1000 / avg).toFixed(0)} fps)\ncpu ${ft.toFixed(1)} ms · draw ${info.calls} · tri ${(info.triangles / 1e6).toFixed(2)} M\nchunk ${chunks.loaded}/${chunks.total}`;
    }
  };
  renderer.setAnimationLoop(loop);

  // per i test automatici
  window.__fi = { THREE, renderer, scene, camera, nav, grids, chunks: () => chunks, ui, atmosphere, frameTimes, entered: () => entered, applyQuality, resume: () => { lastT = performance.now(); renderer.setAnimationLoop(loop); } };
}

main().catch((e) => { console.error(e); fail('Errore inatteso: ' + e.message); });
