// Caricamento dei file di web/data/ secondo docs/data-contract.md §4.

const MAGIC = 0x44334946; // "FI3D"

export function dataBase() {
  const q = new URLSearchParams(location.search).get('data');
  let base = (q && /^[\w\-./]+$/.test(q) && !q.includes('..')) ? q : 'data';
  if (!base.endsWith('/')) base += '/';
  return base;
}

export async function fetchJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
  return r.json();
}

export async function fetchBuffer(url, onProgress) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
  if (!onProgress || !r.body) return r.arrayBuffer();
  const total = +r.headers.get('content-length') || 0;
  const reader = r.body.getReader();
  const parts = []; let got = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    parts.push(value); got += value.byteLength;
    onProgress(got, total);
  }
  const out = new Uint8Array(got); let o = 0;
  for (const p of parts) { out.set(p, o); o += p.byteLength; }
  return out.buffer;
}

const TYPES = {
  f32: Float32Array, u32: Uint32Array, u16: Uint16Array, u8: Uint8Array,
  i32: Int32Array, i16: Int16Array, i8: Int8Array,
};

// Restituisce { ground, roofs, walls } con TypedArray che puntano nel buffer.
export function parseChunk(buf) {
  const dv = new DataView(buf);
  if (dv.getUint32(0, true) !== MAGIC) throw new Error('chunk: magic non valido');
  const jsonBytes = dv.getUint32(4, true);
  const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 8, jsonBytes)));
  const payload = 8 + jsonBytes;
  const out = {};
  for (const [name, m] of Object.entries(header.meshes || {})) {
    if (!m || !m.vertexCount) continue;
    const attrs = {};
    for (const [an, a] of Object.entries(m.attributes || {})) {
      const T = TYPES[a.type];
      if (!T) throw new Error(`chunk: tipo ${a.type} non supportato`);
      attrs[an] = { array: new T(buf, payload + a.offset, m.vertexCount * a.size), size: a.size };
    }
    let index = null;
    if (m.index && m.indexCount) {
      const T = TYPES[m.index.type || 'u32'];
      index = new T(buf, payload + m.index.offset, m.indexCount);
    }
    out[name] = { vertexCount: m.vertexCount, attrs, index };
  }
  return out;
}

// Griglie a 1 m (§4.4) con campionamento.
export class Grids {
  constructor(manifest) {
    this.m = manifest;
    const g = manifest.ground;
    this.W = g.width; this.H = g.height; this.cell = g.cell || 1;
    this.minX = manifest.bounds.minX; this.minZ = manifest.bounds.minZ;
    this.ground = null; // Float32Array quota calpestabile
    this.solid = null;  // Uint8Array
    // superficie superiore (max di suolo e tetti), costruita dai chunk caricati
    this.top = null;
  }
  setGround(buf) {
    const g = this.m.ground;
    const u = new Uint16Array(buf);
    const f = new Float32Array(u.length);
    for (let i = 0; i < u.length; i++) f[i] = u[i] * g.scale + g.offset;
    this.ground = f;
    if (!this.top) this.top = new Float32Array(f);
    else for (let i = 0; i < f.length; i++) this.top[i] = Math.max(this.top[i], f[i]);
  }
  setSolid(buf) { this.solid = new Uint8Array(buf); }

  _bilinear(arr, x, z, fallback = 0) {
    if (!arr) return fallback;
    const fx = (x - this.minX) / this.cell - 0.5, fz = (z - this.minZ) / this.cell - 0.5;
    let c0 = Math.floor(fx), r0 = Math.floor(fz);
    const tx = fx - c0, tz = fz - r0;
    const W = this.W, H = this.H;
    const c1 = Math.min(W - 1, Math.max(0, c0 + 1)), r1 = Math.min(H - 1, Math.max(0, r0 + 1));
    c0 = Math.min(W - 1, Math.max(0, c0)); r0 = Math.min(H - 1, Math.max(0, r0));
    const a = arr[r0 * W + c0], b = arr[r0 * W + c1], c = arr[r1 * W + c0], d = arr[r1 * W + c1];
    return (a * (1 - tx) + b * tx) * (1 - tz) + (c * (1 - tx) + d * tx) * tz;
  }
  groundAt(x, z) { return this._bilinear(this.ground, x, z, 0); }
  topAt(x, z) { return this._bilinear(this.top, x, z, 0); }
  topMax(x, z, r = 2) {
    let h = -1e9;
    for (const [dx, dz] of [[0, 0], [r, 0], [-r, 0], [0, r], [0, -r]]) h = Math.max(h, this.topAt(x + dx, z + dz));
    return h;
  }
  inside(x, z) {
    return x >= this.minX && z >= this.minZ && x < this.minX + this.W * this.cell && z < this.minZ + this.H * this.cell;
  }
  solidAt(x, z) {
    if (!this.solid) return 0;
    const c = Math.floor((x - this.minX) / this.cell), r = Math.floor((z - this.minZ) / this.cell);
    if (c < 0 || r < 0 || c >= this.W || r >= this.H) return 3; // fuori dall'area: non percorribile
    return this.solid[r * this.W + c];
  }
  blocked(x, z) { return this.solidAt(x, z) !== 0; }

  // punto con almeno `clr` metri di spazio libero attorno
  clear(x, z, clr = 0.6) {
    if (this.blocked(x, z)) return false;
    for (let i = 0; i < 8; i++) {
      const a = i * Math.PI / 4;
      if (this.blocked(x + Math.cos(a) * clr, z + Math.sin(a) * clr)) return false;
    }
    return true;
  }
  // punto libero più vicino (ricerca ad anelli sulla griglia), raggio massimo in m
  nearestFree(x, z, maxR = 60, clr = 0.6) {
    if (this.clear(x, z, clr)) return [x, z];
    const c0 = Math.floor((x - this.minX) / this.cell), r0 = Math.floor((z - this.minZ) / this.cell);
    for (let r = 0; r <= maxR; r++) {
      let best = null, bd = 1e9;
      for (let i = -r; i <= r; i++) for (const [dc, dr] of [[i, -r], [i, r], [-r, i], [r, i]]) {
        const px = this.minX + (c0 + dc + 0.5) * this.cell, pz = this.minZ + (r0 + dr + 0.5) * this.cell;
        if (!this.clear(px, pz, clr)) continue;
        const d = (px - x) ** 2 + (pz - z) ** 2; if (d < bd) { bd = d; best = [px, pz]; }
      }
      if (best) return best;
    }
    return null;
  }

  // rasterizza i triangoli di un tetto nella griglia "top"
  addRoofs(pos, index) {
    if (!this.top) { this.top = new Float32Array(this.W * this.H).fill(-1e4); }
    const top = this.top, W = this.W, H = this.H, cell = this.cell, x0 = this.minX, z0 = this.minZ;
    const put = (c, r, y) => { if (c >= 0 && r >= 0 && c < W && r < H) { const k = r * W + c; if (y > top[k]) top[k] = y; } };
    const n = index ? index.length : pos.length / 3;
    for (let t = 0; t < n; t += 3) {
      const ia = (index ? index[t] : t) * 3, ib = (index ? index[t + 1] : t + 1) * 3, ic = (index ? index[t + 2] : t + 2) * 3;
      const ax = (pos[ia] - x0) / cell, az = (pos[ia + 2] - z0) / cell, ay = pos[ia + 1];
      const bx = (pos[ib] - x0) / cell, bz = (pos[ib + 2] - z0) / cell, by = pos[ib + 1];
      const cx = (pos[ic] - x0) / cell, cz = (pos[ic + 2] - z0) / cell, cy = pos[ic + 1];
      // vertici (copre i triangoli più piccoli di una cella)
      put(Math.floor(ax), Math.floor(az), ay); put(Math.floor(bx), Math.floor(bz), by); put(Math.floor(cx), Math.floor(cz), cy);
      const minC = Math.max(0, Math.floor(Math.min(ax, bx, cx))), maxC = Math.min(W - 1, Math.ceil(Math.max(ax, bx, cx)));
      const minR = Math.max(0, Math.floor(Math.min(az, bz, cz))), maxR = Math.min(H - 1, Math.ceil(Math.max(az, bz, cz)));
      if (maxC - minC < 1 && maxR - minR < 1) continue;
      const det = (bz - cz) * (ax - cx) + (cx - bx) * (az - cz);
      if (Math.abs(det) < 1e-9) continue;
      for (let r = minR; r <= maxR; r++) for (let c = minC; c <= maxC; c++) {
        const px = c + 0.5, pz = r + 0.5;
        const l1 = ((bz - cz) * (px - cx) + (cx - bx) * (pz - cz)) / det;
        const l2 = ((cz - az) * (px - cx) + (ax - cx) * (pz - cz)) / det;
        const l3 = 1 - l1 - l2;
        if (l1 < -1e-4 || l2 < -1e-4 || l3 < -1e-4) continue;
        put(c, r, l1 * ay + l2 * by + l3 * cy);
      }
    }
  }

  // intersezione raggio/superficie superiore: marcia a passi + bisezione
  raycast(origin, dir, maxDist = 12000) {
    if (!this.top) return null;
    const step0 = 1.0;
    let t = 0, prevT = 0;
    let insideOnce = false;
    // salta fino al volume utile
    const yTop = 200, yBot = -30;
    if (origin.y > yTop && dir.y < 0) t = (origin.y - yTop) / -dir.y;
    while (t < maxDist) {
      const x = origin.x + dir.x * t, y = origin.y + dir.y * t, z = origin.z + dir.z * t;
      if (y < yBot) break;
      if (this.inside(x, z)) {
        insideOnce = true;
        const h = this.topAt(x, z);
        if (y <= h) {
          let lo = prevT, hi = t;
          for (let i = 0; i < 12; i++) {
            const m = (lo + hi) / 2;
            const yy = origin.y + dir.y * m;
            if (yy <= this.topAt(origin.x + dir.x * m, origin.z + dir.z * m)) hi = m; else lo = m;
          }
          return { x: origin.x + dir.x * hi, y: origin.y + dir.y * hi, z: origin.z + dir.z * hi, t: hi };
        }
      } else if (insideOnce) {
        // uscito dall'area: interseca il piano del suolo medio
        break;
      }
      prevT = t;
      const above = y - (this.inside(x, z) ? this.topAt(x, z) : 0);
      t += Math.max(step0, Math.min(6, above * 0.5));
    }
    // fallback: piano y = 0 (fuori dall'area)
    if (dir.y < -1e-4) {
      const tt = (origin.y - 0) / -dir.y;
      return { x: origin.x + dir.x * tt, y: 0, z: origin.z + dir.z * tt, t: tt, outside: true };
    }
    return null;
  }
}
