// Caricamento dei chunk: coda ordinata per distanza dalla camera, concorrenza limitata,
// costruzione delle mesh ground / roofs / walls con volumi di culling dal manifest.
import * as THREE from 'three';
import { parseChunk, fetchBuffer } from './data.js';
import { makeGroundMaterial, makeRoofMaterial, getWallMaterial } from './materials.js';
import { MAX_CONCURRENT_CHUNKS } from './config.js';

// Fronti di facciata, indipendenti da come il muro è spezzato in quad e dall'ordine dei
// triangoli. Funziona sia con muri a schegge (dataset v1) sia con un quad per facciata (v2).
//  1. componenti: triangoli dello stesso edificio (seed + stile) che si toccano (stessi x,z
//     arrotondati a 5 cm) formano una striscia continua di muro;
//  2. in ogni componente: base = quota del terreno più bassa (y − uv.y), così piani e
//     marcapiani sono orizzontali anche su strada in pendenza; altezza del fronte = media
//     pesata della gronda sopra la base; gronda locale per uv.x;
//  3. fronti: intervalli di uv.x ordinati e fusi; un cambio di direzione > 25° è uno spigolo.
// Attributi per vertice:
//   seg  = (inizio fronte, fine fronte, base, altezza)  [inizio/fine = ±1e5 se aperto]
//   eave = metri dal vertice alla gronda locale (si interpola linearmente nel quad)
// Le facce non verticali (archi, intradossi: solo stile plain, v2) restano fuori: seg.w = −1.
const OPEN = 1e5;
function computeSegments(pos, nor, uv, attr, index, vc) {
  const seg = new Float32Array(vc * 4);
  const eave = new Float32Array(vc);
  const triCount = index ? index.length / 3 : vc / 3;
  const vi = (t, k) => (index ? index[t * 3 + k] : t * 3 + k);
  const parent = new Int32Array(triCount);
  for (let t = 0; t < triCount; t++) parent[t] = t;
  const find = (x) => { while (parent[x] !== x) { parent[x] = parent[parent[x]]; x = parent[x]; } return x; };
  const vertical = new Uint8Array(triCount);
  const tmin = new Float32Array(triCount), tmax = new Float32Array(triCount), ang = new Float32Array(triCount);
  const owner = new Map();
  for (let t = 0; t < triCount; t++) {
    const a = vi(t, 0), b = vi(t, 1), c = vi(t, 2);
    // normale geometrica (quella fornita può essere mediata)
    const ux = pos[b * 3] - pos[a * 3], uy = pos[b * 3 + 1] - pos[a * 3 + 1], uz = pos[b * 3 + 2] - pos[a * 3 + 2];
    const wx = pos[c * 3] - pos[a * 3], wy = pos[c * 3 + 1] - pos[a * 3 + 1], wz = pos[c * 3 + 2] - pos[a * 3 + 2];
    const nx = uy * wz - uz * wy, ny = uz * wx - ux * wz, nz = ux * wy - uy * wx;
    const nl = Math.hypot(nx, ny, nz) || 1;
    vertical[t] = Math.abs(ny / nl) < 0.3 ? 1 : 0;
    for (let k = 0; k < 3; k++) { const v = vi(t, k); seg[v * 4 + 3] = -1; }
    if (!vertical[t]) continue;
    tmin[t] = Math.min(uv[a * 2], uv[b * 2], uv[c * 2]);
    tmax[t] = Math.max(uv[a * 2], uv[b * 2], uv[c * 2]);
    // direzione dalla normale fornita se c'è e coerente, altrimenti da quella geometrica
    const fx = nor ? nor[a * 3] : nx, fz = nor ? nor[a * 3 + 2] : nz;
    ang[t] = Math.atan2(fz, fx);
    const key = attr[a * 4 + 1] * 8 + attr[a * 4];
    // celle di 25 cm; si uniscono i triangoli dello stesso edificio nelle celle vicine
    // (i tratti di v1 non sempre combaciano al centimetro)
    for (let k = 0; k < 3; k++) {
      const v = vi(t, k);
      const cx = Math.round(pos[v * 3] * 4), cz = Math.round(pos[v * 3 + 2] * 4);
      for (let dx = -1; dx <= 1; dx++) for (let dz = -1; dz <= 1; dz++) {
        const o = owner.get(key + '|' + (cx + dx) + '|' + (cz + dz));
        if (o !== undefined) { const ra = find(o), rb = find(t); if (ra !== rb) parent[ra] = rb; }
      }
      const h = key + '|' + cx + '|' + cz;
      if (!owner.has(h)) owner.set(h, t);
    }
  }
  // angoli dei muri che toccano ogni punto (x,z): serve a riconoscere gli spigoli veri anche
  // all'inizio del perimetro o quando una facciata è un solo quad
  const ptAng = new Map();
  const pk = (v) => Math.round(pos[v * 3] * 10) + '|' + Math.round(pos[v * 3 + 2] * 10);
  for (let t = 0; t < triCount; t++) {
    if (!vertical[t]) continue;
    for (let k = 0; k < 3; k++) {
      const h = pk(vi(t, k));
      let l = ptAng.get(h); if (!l) { l = []; ptAng.set(h, l); }
      if (l.length < 12) l.push(ang[t]);
    }
  }
  const dA = (x, y) => { let d = Math.abs(x - y) % (2 * Math.PI); return d > Math.PI ? 2 * Math.PI - d : d; };
  const cornerAt = (t, u, a0) => {
    for (let k = 0; k < 3; k++) {
      const v = vi(t, k);
      if (Math.abs(uv[v * 2] - u) > 0.02) continue;
      const l = ptAng.get(pk(v));
      if (l) for (const a of l) { const d = dA(a, a0); if (d > 0.44 && d < 2.7) return true; }
    }
    return false;
  };
  const comps = new Map();
  for (let t = 0; t < triCount; t++) {
    if (!vertical[t]) continue;
    const r = find(t);
    let g = comps.get(r); if (!g) { g = []; comps.set(r, g); } g.push(t);
  }
  const dAng = (x, y) => { let d = Math.abs(x - y) % (2 * Math.PI); return d > Math.PI ? 2 * Math.PI - d : d; };
  const CORNER = 25 * Math.PI / 180, GAP = 0.3;
  for (const g of comps.values()) {
    // base e gronda locale per uv.x (chiave a 2 cm)
    let base = Infinity;
    const top = new Map();
    for (const t of g) for (let k = 0; k < 3; k++) {
      const v = vi(t, k), y = pos[v * 3 + 1];
      base = Math.min(base, y - uv[v * 2 + 1]);
      const ux = Math.round(uv[v * 2] * 50);
      const m = top.get(ux); if (m === undefined || y > m) top.set(ux, y);
    }
    const topAt = (v) => top.get(Math.round(uv[v * 2] * 50));
    let wsum = 0, hsum = 0;
    for (const t of g) {
      const wdt = Math.max(0.01, tmax[t] - tmin[t]);
      let tt = -Infinity; for (let k = 0; k < 3; k++) tt = Math.max(tt, topAt(vi(t, k)));
      wsum += wdt; hsum += (tt - base) * wdt;
    }
    const H = Math.max(1, Math.round((hsum / wsum) * 2) / 2);
    for (const t of g) for (let k = 0; k < 3; k++) {
      const v = vi(t, k);
      seg[v * 4 + 2] = base; seg[v * 4 + 3] = H;
      eave[v] = Math.max(0, topAt(v) - pos[v * 3 + 1]);
    }
    // fronti
    g.sort((p, q) => tmin[p] - tmin[q] || tmax[p] - tmax[q]);
    let i = 0, startCorner = false;
    while (i < g.length) {
      let j = i, rmin = tmin[g[i]], rmax = tmax[g[i]], endAng = ang[g[i]], endCorner = false;
      while (j < g.length) {
        const t = g[j];
        if (j > i) {
          if (tmin[t] > rmax + GAP) break;
          if (dAng(ang[t], endAng) > CORNER && tmin[t] >= rmax - 0.05) { endCorner = true; break; }
        }
        if (tmax[t] >= rmax) { rmax = tmax[t]; endAng = ang[t]; }
        j++;
      }
      // spigolo anche se il fronte confina con un muro d'angolo di un altro tratto/edificio
      let tFirst = g[i], tLast = g[i];
      for (let k = i; k < j; k++) { if (tmax[g[k]] >= tmax[tLast]) tLast = g[k]; }
      if (!startCorner) startCorner = cornerAt(tFirst, rmin, ang[tFirst]);
      if (!endCorner) endCorner = cornerAt(tLast, rmax, ang[tLast]);
      const s0 = startCorner ? rmin : -OPEN, s1 = endCorner ? rmax : OPEN;
      for (let k = i; k < j; k++) for (let q = 0; q < 3; q++) { const v = vi(g[k], q); seg[v * 4] = s0; seg[v * 4 + 1] = s1; }
      startCorner = endCorner;
      i = j;
    }
  }
  return { seg, eave };
}

// normali del suolo dalla griglia ground.bin (continue tra chunk)
function groundNormals(pos, grids) {
  const n = new Float32Array(pos.length);
  for (let i = 0; i < pos.length; i += 3) {
    const x = pos[i], z = pos[i + 2];
    let hx, hz;
    if (grids && grids.ground) {
      hx = (grids.groundAt(x + 2, z) - grids.groundAt(x - 2, z)) / 4;
      hz = (grids.groundAt(x, z + 2) - grids.groundAt(x, z - 2)) / 4;
    } else { hx = 0; hz = 0; }
    const l = Math.hypot(hx, 1, hz);
    n[i] = -hx / l; n[i + 1] = 1 / l; n[i + 2] = -hz / l;
  }
  return n;
}

export class ChunkManager {
  constructor({ manifest, base, scene, grids, renderer, quality, onChunk }) {
    this.m = manifest; this.base = base; this.scene = scene; this.grids = grids;
    this.renderer = renderer; this.quality = quality; this.onChunk = onChunk;
    this.size = manifest.chunkSize || 250;
    this.group = new THREE.Group();
    this.group.name = 'chunks';
    scene.add(this.group);
    this.items = manifest.chunks.map((c) => {
      const x0 = manifest.bounds.minX + this.size * c.ix, z0 = manifest.bounds.minZ + this.size * c.iz;
      const box = new THREE.Box3(new THREE.Vector3(x0, c.minY - 0.5, z0), new THREE.Vector3(x0 + this.size, c.maxY + 0.5, z0 + this.size));
      return { info: c, x0, z0, box, state: 'idle', meshes: [], bytes: 0 };
    });
    this.active = 0;
    this.loaded = 0;
    this.failed = 0;
    this.triangles = 0;
    this.focus = new THREE.Vector3();
    this.drawDistance = 1e9;
    this.shadowRange = 1e9;
  }

  get total() { return this.items.length; }

  setFocus(v) { this.focus.copy(v); }

  pump() {
    while (this.active < MAX_CONCURRENT_CHUNKS) {
      let best = null, bd = Infinity;
      for (const it of this.items) {
        if (it.state !== 'idle') continue;
        const d = it.box.distanceToPoint(this.focus);
        if (d < bd) { bd = d; best = it; }
      }
      if (!best) return;
      this._load(best);
    }
  }

  async _load(it) {
    it.state = 'loading'; this.active++;
    try {
      const [buf, bmp] = await Promise.all([
        fetchBuffer(this.base + it.info.mesh),
        this._loadImage(this.base + it.info.ortho),
      ]);
      this._build(it, buf, bmp);
      it.state = 'ready'; this.loaded++;
    } catch (e) {
      console.error('[chunk]', it.info.id, e);
      it.state = 'failed'; this.failed++;
    } finally {
      this.active--;
      if (this.onChunk) this.onChunk(it);
      this.pump();
    }
  }

  async _loadImage(url) {
    const r = await fetch(url);
    if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
    const blob = await r.blob();
    const s = this.quality.orthoSize;
    const opts = { imageOrientation: 'none', colorSpaceConversion: 'none', premultiplyAlpha: 'none' };
    if (s && s < 1280) Object.assign(opts, { resizeWidth: s, resizeHeight: s, resizeQuality: 'high' });
    return createImageBitmap(blob, opts);
  }

  _build(it, buf, bmp) {
    const data = parseChunk(buf);
    const tex = new THREE.Texture(bmp);
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.flipY = false;                    // riga 0 = nord = z minimo
    tex.wrapS = tex.wrapT = THREE.ClampToEdgeWrapping;
    tex.anisotropy = Math.min(this.quality.anisotropy, this.renderer.capabilities.getMaxAnisotropy());
    tex.generateMipmaps = true;
    tex.minFilter = THREE.LinearMipmapLinearFilter;
    tex.needsUpdate = true;
    const sphere = it.box.getBoundingSphere(new THREE.Sphere());
    const add = (geo, mat, name, opts) => {
      geo.boundingBox = it.box.clone();
      geo.boundingSphere = sphere.clone();
      const mesh = new THREE.Mesh(geo, mat);
      mesh.name = `${it.info.id}/${name}`;
      mesh.matrixAutoUpdate = false;
      mesh.castShadow = opts.cast; mesh.receiveShadow = true;
      mesh.userData.caster = opts.cast;
      this.group.add(mesh);
      it.meshes.push(mesh);
      this.triangles += (geo.index ? geo.index.count : geo.attributes.position.count) / 3;
    };
    const mk = (m) => {
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(m.attrs.position.array, 3));
      if (m.index) g.setIndex(new THREE.BufferAttribute(m.index, 1));
      return g;
    };
    if (data.ground) {
      const g = mk(data.ground);
      g.setAttribute('normal', new THREE.BufferAttribute(groundNormals(data.ground.attrs.position.array, this.grids), 3));
      add(g, makeGroundMaterial(tex, it.x0, it.z0, this.size), 'ground', { cast: false });
    }
    if (data.roofs) {
      const g = mk(data.roofs);
      add(g, makeRoofMaterial(tex, it.x0, it.z0, this.size), 'roofs', { cast: true });
      this.grids.addRoofs(data.roofs.attrs.position.array, data.roofs.index);
    }
    if (data.walls) {
      const w = data.walls, A = w.attrs;
      const g = mk(w);
      if (A.normal) g.setAttribute('normal', new THREE.BufferAttribute(A.normal.array, 3));
      else g.computeVertexNormals();
      const uv = A.uv ? A.uv.array : new Float32Array(w.vertexCount * 2);
      const at = A.attr ? A.attr.array : new Uint8Array(w.vertexCount * 4);
      g.setAttribute('uv', new THREE.BufferAttribute(uv, 2));
      g.setAttribute('attr', new THREE.BufferAttribute(at, 4, false));
      const fr = computeSegments(A.position.array, A.normal ? A.normal.array : null, uv, at, w.index, w.vertexCount);
      g.setAttribute('seg', new THREE.BufferAttribute(fr.seg, 4));
      g.setAttribute('eave', new THREE.BufferAttribute(fr.eave, 1));
      add(g, getWallMaterial(), 'walls', { cast: true });
    }
    it.tex = tex;
    this.renderer.initTexture(tex);
  }

  // visibilità per distanza (il frustum culling usa i bounding volume del manifest)
  updateVisibility(camPos) {
    const alt = Math.max(1, camPos.y / 300);
    const dd = this.drawDistance * alt;
    for (const it of this.items) {
      if (it.state !== 'ready') continue;
      const d = it.box.distanceToPoint(camPos);
      const vis = d < dd;
      // nel passo d'ombra solo i chunk entro la portata delle cascate (oltre non servono:
      // le ombre lì non vengono campionate, ma le cascate li includerebbero verso il sole)
      const cast = d < this.shadowRange;
      for (const m of it.meshes) { m.visible = vis; m.castShadow = m.userData.caster && cast; }
    }
  }
}
