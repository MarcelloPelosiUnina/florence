// Acqua (water.json), alberi istanziati (trees.bin), raccordo oltre il bordo dell'area.
import * as THREE from 'three';
import { makeWaterMaterial, makeTreeMaterial, makeSkirtMaterial } from './materials.js';
import { AOI } from './config.js';

// ------------------------------------------------------------------ acqua
export function buildWater(json) {
  const level = json.level ?? 0;
  const positions = [], indices = [];
  for (const poly of json.polygons || []) {
    if (!poly.outer || poly.outer.length < 3) continue;
    const outer = poly.outer.map(([x, z]) => new THREE.Vector2(x, z));
    const holes = (poly.holes || []).filter((h) => h.length >= 3).map((h) => h.map(([x, z]) => new THREE.Vector2(x, z)));
    // ShapeUtils vuole contorno e fori con versi opposti
    if (THREE.ShapeUtils.isClockWise(outer)) outer.reverse();
    for (const h of holes) if (!THREE.ShapeUtils.isClockWise(h)) h.reverse();
    const tris = THREE.ShapeUtils.triangulateShape(outer, holes);
    const pts = outer.concat(...holes);
    const base = positions.length / 3;
    const lv = Number.isFinite(poly.level) ? poly.level : level; // ogni tratto ha la sua quota (pescaie)
    for (const p of pts) positions.push(p.x, lv + 0.12, p.y);
    for (const t of tris) {
      // CCW visto dall'alto (y su): in x,z con z verso sud va invertito rispetto al piano xy
      indices.push(base + t[0], base + t[2], base + t[1]);
    }
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  g.setIndex(indices);
  g.computeBoundingBox(); g.computeBoundingSphere();
  const mat = makeWaterMaterial();
  mat.side = THREE.DoubleSide;
  const mesh = new THREE.Mesh(g, mat);
  mesh.name = 'water';
  mesh.renderOrder = 1;
  return mesh;
}

// ------------------------------------------------------------------ alberi
THREE.BufferGeometry.prototype.__ni = function () { return this.index ? this.toNonIndexed() : this; };
function jitter(geo, amt, seed) {
  const p = geo.attributes.position;
  let s = seed;
  const rnd = () => { s = (s * 16807) % 2147483647; return s / 2147483647; };
  const map = new Map();
  for (let i = 0; i < p.count; i++) {
    const key = `${p.getX(i).toFixed(3)},${p.getY(i).toFixed(3)},${p.getZ(i).toFixed(3)}`;
    let d = map.get(key);
    if (!d) { d = [(rnd() - 0.5) * amt, (rnd() - 0.5) * amt, (rnd() - 0.5) * amt]; map.set(key, d); }
    p.setXYZ(i, p.getX(i) + d[0], p.getY(i) + d[1], p.getZ(i) + d[2]);
  }
  geo.computeVertexNormals();
  return geo;
}
function colorize(geo, c, sway) {
  const n = geo.attributes.position.count;
  const col = new Float32Array(n * 3), sw = new Float32Array(n);
  for (let i = 0; i < n; i++) { col[i * 3] = c.r; col[i * 3 + 1] = c.g; col[i * 3 + 2] = c.b; sw[i] = sway ? Math.max(0, geo.attributes.position.getY(i)) : 0; }
  geo.setAttribute('color', new THREE.BufferAttribute(col, 3));
  geo.setAttribute('aSway', new THREE.BufferAttribute(sw, 1));
  return geo;
}
function merge(geos) {
  let n = 0; for (const g of geos) n += g.attributes.position.count;
  const out = new THREE.BufferGeometry();
  for (const name of ['position', 'normal', 'color', 'aSway']) {
    const size = geos[0].attributes[name].itemSize;
    const arr = new Float32Array(n * size); let o = 0;
    for (const g of geos) { arr.set(g.attributes[name].array, o); o += g.attributes[name].array.length; }
    out.setAttribute(name, new THREE.BufferAttribute(arr, size));
  }
  return out;
}
const lin = (r, g, b) => new THREE.Color().setRGB(r, g, b, THREE.SRGBColorSpace);
// geometrie unitarie: altezza 1, raggio chioma 1
function treeVariants() {
  const bark = lin(0.36, 0.28, 0.2);
  const trunk = (h, r) => colorize(new THREE.CylinderGeometry(r * 0.7, r, h, 5, 1, true).translate(0, h / 2, 0).__ni(), bark, false);
  const v = [];
  { // latifoglia (leccio, tiglio, platano)
    const crown = jitter(new THREE.IcosahedronGeometry(1, 1).__ni(), 0.28, 7).scale(1, 0.62, 1).translate(0, 0.62, 0);
    const c2 = jitter(new THREE.IcosahedronGeometry(0.62, 1).__ni(), 0.2, 11).translate(0.35, 0.82, 0.2);
    v.push(merge([trunk(0.45, 0.07), colorize(crown, lin(0.36, 0.46, 0.25), true), colorize(c2, lin(0.36, 0.46, 0.25), true)]));
  }
  { // cipresso
    const pts = [];
    for (let i = 0; i <= 8; i++) { const t = i / 8; pts.push(new THREE.Vector2(Math.max(0.001, Math.sin(Math.PI * Math.pow(t, 0.75)) * (1 - t * 0.55)), 0.06 + t * 0.94)); }
    const crown = jitter(new THREE.LatheGeometry(pts, 7).__ni(), 0.06, 3);
    v.push(merge([trunk(0.1, 0.12), colorize(crown, lin(0.2, 0.3, 0.17), true)]));
  }
  { // pino domestico (a ombrello)
    const crown = jitter(new THREE.IcosahedronGeometry(1, 1).__ni(), 0.25, 5).scale(1, 0.32, 1).translate(0, 0.82, 0);
    const t = colorize(new THREE.CylinderGeometry(0.035, 0.05, 0.8, 5, 1, true).translate(0, 0.4, 0).rotateZ(0.06).__ni(), bark, false);
    v.push(merge([t, colorize(crown, lin(0.27, 0.36, 0.2), true)]));
  }
  { // latifoglia alta e irregolare
    const a = jitter(new THREE.IcosahedronGeometry(0.75, 1).__ni(), 0.3, 17).scale(1, 0.8, 1).translate(-0.2, 0.62, 0);
    const b = jitter(new THREE.IcosahedronGeometry(0.6, 1).__ni(), 0.25, 23).translate(0.3, 0.75, -0.25);
    v.push(merge([trunk(0.4, 0.07), colorize(a, lin(0.34, 0.44, 0.22), true), colorize(b, lin(0.38, 0.48, 0.26), true)]));
  }
  return v;
}

export class Trees {
  constructor(scene) {
    this.scene = scene; this.meshes = []; this.total = 0;
  }
  build(buf, count) {
    const f = new Float32Array(buf, 0, Math.min(count, Math.floor(buf.byteLength / 24)) * 6);
    const n = f.length / 6;
    this.total = n;
    const variants = treeVariants();
    const buckets = variants.map(() => []);
    for (let i = 0; i < n; i++) {
      const h = f[i * 6 + 3], r = f[i * 6 + 4], seed = f[i * 6 + 5];
      if (!(h > 0.5) || !(r > 0.2)) continue;
      const ratio = r / h;
      let k;
      if (ratio < 0.16) k = 1; else if (ratio > 0.3 && h > 12) k = 2; else k = seed < 0.5 ? 0 : 3;
      buckets[k].push(i);
    }
    const mat = makeTreeMaterial();
    const m4 = new THREE.Matrix4(), q = new THREE.Quaternion(), s = new THREE.Vector3(), p = new THREE.Vector3(), up = new THREE.Vector3(0, 1, 0);
    const col = new THREE.Color();
    variants.forEach((geo, k) => {
      const ids = buckets[k];
      if (!ids.length) return;
      // ordino per seed: un sottoinsieme (qualità ridotta) resta uniforme nello spazio
      ids.sort((a, b) => f[a * 6 + 5] - f[b * 6 + 5]);
      const mesh = new THREE.InstancedMesh(geo, mat, ids.length);
      const box = new THREE.Box3();
      ids.forEach((i, j) => {
        const x = f[i * 6], y = f[i * 6 + 1], z = f[i * 6 + 2], h = f[i * 6 + 3], r = f[i * 6 + 4], seed = f[i * 6 + 5];
        q.setFromAxisAngle(up, seed * Math.PI * 2 * 7.13);
        const sq = 0.85 + 0.3 * ((seed * 13.7) % 1);
        s.set(r * sq, h, r / sq);
        p.set(x, y - 0.2, z);
        m4.compose(p, q, s);
        mesh.setMatrixAt(j, m4);
        const v = (seed * 91.3) % 1;
        col.setRGB(0.82 + 0.3 * v, 0.88 + 0.22 * ((seed * 57.1) % 1), 0.8 + 0.25 * (1 - v));
        mesh.setColorAt(j, col);
        box.expandByPoint(p); box.expandByPoint(p.clone().add(new THREE.Vector3(0, h, 0)));
      });
      box.expandByScalar(10);
      mesh.boundingBox = box;
      mesh.boundingSphere = box.getBoundingSphere(new THREE.Sphere());
      mesh.castShadow = true; mesh.receiveShadow = true;
      mesh.name = 'trees-' + k;
      mesh.userData.full = ids.length;
      this.scene.add(mesh);
      this.meshes.push(mesh);
    });
  }
  setFraction(fr) {
    for (const m of this.meshes) m.count = Math.max(0, Math.round(m.userData.full * fr));
  }
}

// ------------------------------------------------------------------ oltre il bordo
// anello che parte dal perimetro dell'area alla quota del suolo e sale verso colline lontane
export function buildSkirt(grids) {
  const xs = [], zs = [];
  const ring = [0, 40, 120, 300, 600, 1000, 1600, 2400, 3400, 4600, 6200, 8500, 12000];
  for (let i = ring.length - 1; i > 0; i--) xs.push(AOI.minX - ring[i]);
  for (let x = AOI.minX; x <= AOI.maxX; x += 50) xs.push(x);
  for (let i = 1; i < ring.length; i++) xs.push(AOI.maxX + ring[i]);
  for (let i = ring.length - 1; i > 0; i--) zs.push(AOI.minZ - ring[i]);
  for (let z = AOI.minZ; z <= AOI.maxZ; z += 50) zs.push(z);
  for (let i = 1; i < ring.length; i++) zs.push(AOI.maxZ + ring[i]);
  const nx = xs.length, nz = zs.length;
  const pos = new Float32Array(nx * nz * 3);
  const hash = (x, z) => { const s = Math.sin(x * 12.9898 + z * 78.233) * 43758.5453; return s - Math.floor(s); };
  const vn = (x, z) => { const i = Math.floor(x), j = Math.floor(z), fx = x - i, fz = z - j; const u = fx * fx * (3 - 2 * fx), v = fz * fz * (3 - 2 * fz); const a = hash(i, j), b = hash(i + 1, j), c = hash(i, j + 1), d = hash(i + 1, j + 1); return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v; };
  const edgeY = (x, z) => {
    const cx = Math.min(AOI.maxX - 0.5, Math.max(AOI.minX + 0.5, x)), cz = Math.min(AOI.maxZ - 0.5, Math.max(AOI.minZ + 0.5, z));
    return grids && grids.ground ? grids.groundAt(cx, cz) : 0;
  };
  for (let j = 0; j < nz; j++) for (let i = 0; i < nx; i++) {
    const x = xs[i], z = zs[j];
    const dx = Math.max(AOI.minX - x, x - AOI.maxX, 0), dz = Math.max(AOI.minZ - z, z - AOI.maxZ, 0);
    const d = Math.hypot(dx, dz);
    let y = edgeY(x, z);
    // colline: più alte a nord (Fiesole) e a sud (Bellosguardo, San Miniato); valle dell'Arno a est/ovest
    const t = Math.min(1, Math.max(0, (d - 300) / 3500));
    const ns = Math.abs(z) / (Math.abs(z) + Math.abs(x) * 0.6 + 1);
    const hills = (0.35 + 0.65 * ns) * (90 + 260 * vn(x / 2600, z / 2600) + 80 * vn(x / 900, z / 900));
    y = y * (1 - t) + (y + hills) * t * t * (3 - 2 * t) - (d > 0 && d < 30 ? 0.3 : 0);
    const k = (j * nx + i) * 3; pos[k] = x; pos[k + 1] = y; pos[k + 2] = z;
  }
  const idx = [];
  for (let j = 0; j < nz - 1; j++) for (let i = 0; i < nx - 1; i++) {
    const cx = (xs[i] + xs[i + 1]) / 2, cz = (zs[j] + zs[j + 1]) / 2;
    if (cx > AOI.minX && cx < AOI.maxX && cz > AOI.minZ && cz < AOI.maxZ) continue;
    const a = j * nx + i, b = a + 1, c = a + nx, d = c + 1;
    idx.push(a, c, b, b, c, d);
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  g.setIndex(idx);
  g.computeVertexNormals();
  g.computeBoundingBox(); g.computeBoundingSphere();
  const mesh = new THREE.Mesh(g, makeSkirtMaterial());
  mesh.receiveShadow = false;
  mesh.name = 'skirt';
  return mesh;
}
