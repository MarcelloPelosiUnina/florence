// Navigazione: Mappa/orbita (predefinita), A piedi, Drone; voli animati tra le viste.
import * as THREE from 'three';
import { AOI } from '../config.js';

const DEG = Math.PI / 180;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const damp = (k, dt) => 1 - Math.exp(-k * dt);
const easeInOut = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);
const wrapAngle = (a) => { while (a > Math.PI) a -= 2 * Math.PI; while (a < -Math.PI) a += 2 * Math.PI; return a; };

export const MODES = { mappa: 'Mappa', piedi: 'A piedi', drone: 'Drone' };

export class Navigator extends EventTarget {
  constructor(camera, dom, grids) {
    super();
    this.camera = camera; this.dom = dom; this.grids = grids;
    this.mode = 'mappa';
    // orbita: target, distanza, azimut (0 = guardo verso nord, senso orario), inclinazione
    this.orbit = {
      target: new THREE.Vector3(0, 2, -100), dist: 1500, az: 0.35, pitch: 52 * DEG,
      gTarget: new THREE.Vector3(0, 2, -100), gDist: 1500,
      vel: new THREE.Vector2(), rotVel: new THREE.Vector2(),
    };
    this.walk = { x: 0, z: 0, y: 1.7, yaw: 0, pitch: 0, vx: 0, vz: 0, bob: 0 };
    this.drone = { pos: new THREE.Vector3(), yaw: 0, pitch: -0.2, speed: 25, vel: new THREE.Vector3() };
    this.flight = null;
    this.keys = new Set();
    this.pointers = new Map();
    this.drag = null;
    this.lastClick = null; // { x, y, z, time }
    this.locked = false;
    this.ray = new THREE.Raycaster();
    this._tmp = new THREE.Vector3();
    this._bind();
    this.applyOrbitPose();
  }

  // --------------------------------------------------------------------- utilità
  heading() {
    if (this.mode === 'mappa') return this.orbit.az;
    if (this.mode === 'piedi') return this.walk.yaw;
    return this.drone.yaw;
  }
  _ndc(ev) {
    const r = this.dom.getBoundingClientRect();
    return new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  }
  _rayFrom(ndc) {
    this.camera.updateMatrixWorld();
    this.ray.setFromCamera(ndc, this.camera);
    return this.ray.ray;
  }
  pick(ndc) {
    const r = this._rayFrom(ndc);
    return this.grids.raycast(r.origin, r.direction);
  }
  _planeHit(ndc, y) {
    const r = this._rayFrom(ndc);
    if (r.direction.y > -0.01) return null;
    const t = (r.origin.y - y) / -r.direction.y;
    return r.origin.clone().addScaledVector(r.direction, t);
  }
  _emit(type, detail) { this.dispatchEvent(new CustomEvent(type, { detail })); }

  // --------------------------------------------------------------------- pose
  orbitPose(target, dist, az, pitch, out = new THREE.Vector3()) {
    const ch = Math.cos(pitch) * dist;
    out.set(target.x - Math.sin(az) * ch, target.y + Math.sin(pitch) * dist, target.z + Math.cos(az) * ch);
    return out;
  }
  _clampAboveSurface(p, margin) {
    const h = this.grids.inside(p.x, p.z) ? this.grids.topMax(p.x, p.z, 3) : this.grids.groundAt(p.x, p.z);
    if (p.y < h + margin) p.y = h + margin;
    return p;
  }
  applyOrbitPose() {
    const o = this.orbit;
    const p = this.orbitPose(o.target, o.dist, o.az, o.pitch, this.camera.position);
    this._clampAboveSurface(p, 2.0);
    this.camera.up.set(0, 1, 0);
    this.camera.lookAt(o.target);
  }
  _lookFrom(pos, yaw, pitch) {
    this.camera.position.copy(pos);
    const d = new THREE.Vector3(Math.sin(yaw) * Math.cos(pitch), Math.sin(pitch), -Math.cos(yaw) * Math.cos(pitch));
    this.camera.up.set(0, 1, 0);
    this.camera.lookAt(this._tmp.copy(pos).add(d));
  }

  // --------------------------------------------------------------------- modalità
  setMode(mode, opts = {}) {
    if (mode === this.mode && !opts.force) return;
    const prev = this.mode;
    this.flight = null;
    if (mode === 'piedi') this._enterWalk(opts);
    else if (mode === 'drone') this._enterDrone(opts);
    else this._enterOrbit(prev, opts);
    this._emit('mode', { mode, prev });
  }

  _enterOrbit(prev, opts) {
    this._unlock();
    this.mode = 'mappa';
    const o = this.orbit;
    if (opts.instant) { this.applyOrbitPose(); return; }
    if (prev === 'piedi' || prev === 'drone') {
      const src = prev === 'piedi' ? { x: this.walk.x, z: this.walk.z, yaw: this.walk.yaw } : { x: this.drone.pos.x, z: this.drone.pos.z, yaw: this.drone.yaw };
      // vista aerea sopra dove eravamo, guardando nella stessa direzione
      const gy = this.grids.groundAt(src.x, src.z);
      o.target.set(src.x, gy, src.z); o.gTarget.copy(o.target);
      o.az = src.yaw; o.pitch = 48 * DEG;
      o.dist = o.gDist = prev === 'drone' ? clamp(this.drone.pos.y - gy + 150, 180, 1500) : 240;
      o.vel.set(0, 0); o.rotVel.set(0, 0);
      const pos = this.orbitPose(o.target, o.dist, o.az, o.pitch);
      this._clampAboveSurface(pos, 2);
      const q = this._quatLookAt(pos, o.target);
      this._poseFlight(pos, q, 1.3, () => this.applyOrbitPose());
    }
  }

  _quatLookAt(pos, target) {
    const m = new THREE.Matrix4().lookAt(pos, target, new THREE.Vector3(0, 1, 0));
    return new THREE.Quaternion().setFromRotationMatrix(m);
  }

  _enterWalk(opts) {
    let p = opts.point;
    if (!p && this.lastClick && performance.now() - this.lastClick.time < 120000) p = this.lastClick;
    if (!p) p = this.pick(new THREE.Vector2(0, 0)) || this.orbit.target;
    let free = this.grids.nearestFree(p.x, p.z, 120);
    if (!free) free = [p.x, p.z];
    const w = this.walk;
    w.x = free[0]; w.z = free[1];
    w.yaw = opts.yaw ?? (this.mode === 'drone' ? this.drone.yaw : this.orbit.az);
    w.pitch = opts.pitch ?? 0; w.vx = w.vz = 0;
    w.y = this.grids.groundAt(w.x, w.z) + 1.7;
    this.mode = 'piedi';
    this.lastClick = null;
    this._emit('marker', null);
    this._lock();
    if (opts.instant) { this._applyWalk(); return; }
    const pos = new THREE.Vector3(w.x, w.y, w.z);
    const q = new THREE.Quaternion().setFromEuler(new THREE.Euler(w.pitch, -w.yaw, 0, 'YXZ'));
    this._poseFlight(pos, q, 1.6, null, true);
  }

  _enterDrone(opts) {
    const d = this.drone;
    const fwd = new THREE.Vector3(); this.camera.getWorldDirection(fwd);
    d.pos.copy(opts.pos || this.camera.position);
    if (this.mode === 'piedi') d.pos.y += 25;
    d.yaw = opts.yaw ?? Math.atan2(fwd.x, -fwd.z);
    d.pitch = opts.pitch ?? clamp(Math.asin(fwd.y), -1.2, 0.6);
    if (this.mode === 'mappa' && !opts.pos) d.pitch = clamp(d.pitch, -0.6, 0.3);
    d.vel.set(0, 0, 0);
    this._clampAboveSurface(d.pos, 3);
    this.mode = 'drone';
    this._emit('marker', null);
    this._lock();
    if (opts.instant) { this._applyDrone(); return; }
    const q = new THREE.Quaternion().setFromEuler(new THREE.Euler(d.pitch, -d.yaw, 0, 'YXZ'));
    this._poseFlight(d.pos.clone(), q, 0.9, null, true);
  }

  _lock() {
    if (!this.dom.requestPointerLock) return;
    try {
      const r = this.dom.requestPointerLock();
      if (r && r.catch) r.catch(() => {});
    } catch { /* senza pointer lock si guarda trascinando */ }
  }
  _unlock() { if (document.pointerLockElement === this.dom) document.exitPointerLock(); }

  // --------------------------------------------------------------------- voli
  // volo nello spazio dei parametri dell'orbita, con "salto" in quota per tragitti lunghi
  flyOrbit(dst, duration) {
    if (this.mode !== 'mappa') { this._unlock(); this.mode = 'mappa'; this._emit('mode', { mode: 'mappa' }); }
    const o = this.orbit;
    const from = { target: o.target.clone(), dist: o.dist, az: o.az, pitch: o.pitch };
    const to = {
      target: dst.target.clone(), dist: dst.dist ?? o.dist,
      az: from.az + wrapAngle((dst.az ?? o.az) - from.az), pitch: dst.pitch ?? o.pitch,
    };
    const travel = from.target.distanceTo(to.target);
    const hump = Math.min(travel * 0.6, 1800);
    const T = duration ?? clamp(1.2 + travel / 900, 1.4, 4.2);
    o.vel.set(0, 0); o.rotVel.set(0, 0);
    // se la camera non è in orbita (es. transizione), parto dalla posa corrente
    this.flight = {
      t: 0, T, kind: 'orbit',
      step: (k) => {
        const e = easeInOut(k);
        o.target.lerpVectors(from.target, to.target, e);
        const ld = Math.log(from.dist) + (Math.log(to.dist) - Math.log(from.dist)) * e;
        o.dist = Math.exp(ld) + hump * Math.sin(Math.PI * e);
        o.az = from.az + (to.az - from.az) * e;
        o.pitch = from.pitch + (to.pitch - from.pitch) * e;
        o.gTarget.copy(o.target); o.gDist = o.dist;
        this.applyOrbitPose();
      },
      done: () => { o.dist = o.gDist = to.dist; o.az = wrapAngle(to.az); this.applyOrbitPose(); this._emit('flightend'); },
    };
  }

  _poseFlight(pos, quat, T, done, lockAfter) {
    const p0 = this.camera.position.clone(), q0 = this.camera.quaternion.clone();
    const travel = p0.distanceTo(pos);
    const hump = Math.min(travel * 0.25, 400);
    this.flight = {
      t: 0, T, kind: 'pose',
      step: (k) => {
        const e = easeInOut(k);
        this.camera.position.lerpVectors(p0, pos, e);
        this.camera.position.y += hump * Math.sin(Math.PI * e);
        this.camera.quaternion.slerpQuaternions(q0, quat, e);
      },
      done: () => { if (done) done(); this._emit('flightend'); },
    };
    void lockAfter;
  }

  flyToPlace(pl) {
    const h = Math.max(8, pl.height || 20);
    const dist = clamp(h * 2.6 + 70, 90, 900);
    const target = new THREE.Vector3(pl.x, (pl.y ?? 0) + h * 0.35, pl.z);
    this.flyOrbit({ target, dist, pitch: clamp(26 + h * 0.08, 26, 42) * DEG, az: this.orbit.az });
  }

  moveTo(x, z) {
    if (this.mode === 'mappa') {
      this.flyOrbit({ target: new THREE.Vector3(x, this.grids.groundAt(x, z), z) });
    } else if (this.mode === 'piedi') {
      const f = this.grids.nearestFree(x, z, 120);
      if (f) { this.walk.x = f[0]; this.walk.z = f[1]; this.walk.y = this.grids.groundAt(f[0], f[1]) + 1.7; }
    } else {
      this.drone.pos.x = x; this.drone.pos.z = z; this._clampAboveSurface(this.drone.pos, 3);
    }
  }

  resetNorth() {
    if (this.mode === 'mappa') this.flyOrbit({ target: this.orbit.target, az: 0, pitch: this.orbit.pitch }, 0.8);
    else if (this.mode === 'piedi') this._turnTo('walk', 0);
    else this._turnTo('drone', 0);
  }
  _turnTo(which, yaw) {
    const s = which === 'walk' ? this.walk : this.drone;
    const a0 = s.yaw, a1 = a0 + wrapAngle(yaw - a0);
    this.flight = { t: 0, T: 0.6, kind: 'turn', step: (k) => { s.yaw = a0 + (a1 - a0) * easeInOut(k); }, done: () => { s.yaw = wrapAngle(a1); } };
  }

  // --------------------------------------------------------------------- input
  _bind() {
    const el = this.dom;
    el.addEventListener('contextmenu', (e) => e.preventDefault());
    el.addEventListener('pointerdown', (e) => this._down(e));
    window.addEventListener('pointermove', (e) => this._move(e));
    window.addEventListener('pointerup', (e) => this._up(e));
    window.addEventListener('pointercancel', (e) => this._up(e));
    el.addEventListener('wheel', (e) => this._wheel(e), { passive: false });
    el.addEventListener('dblclick', (e) => this._dbl(e));
    window.addEventListener('keydown', (e) => this._key(e, true));
    window.addEventListener('keyup', (e) => this._key(e, false));
    window.addEventListener('blur', () => this.keys.clear());
    document.addEventListener('pointerlockchange', () => {
      const was = this.locked;
      this.locked = document.pointerLockElement === el;
      this._emit('lock', { locked: this.locked });
      // Esc (che il browser usa per rilasciare il puntatore) → torna alla mappa
      if (was && !this.locked && (this.mode === 'piedi' || this.mode === 'drone')) this.setMode('mappa');
    });
    el.style.touchAction = 'none';
  }

  _cancelFlight() {
    if (this.flight && this.flight.kind === 'orbit') { this.flight = null; this.orbit.gTarget.copy(this.orbit.target); this.orbit.gDist = this.orbit.dist; }
  }

  _down(e) {
    if (this.flight && this.flight.kind === 'pose') return;
    this._cancelFlight();
    el_focus(this.dom);
    this.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY, x0: e.clientX, y0: e.clientY });
    try { this.dom.setPointerCapture(e.pointerId); } catch { /* */ }
    if (this.mode !== 'mappa') {
      if (!this.locked) { this.drag = { kind: 'look', x: e.clientX, y: e.clientY }; if (e.pointerType === 'mouse' && e.button === 0) this._lock(); }
      return;
    }
    const o = this.orbit;
    o.vel.set(0, 0); o.rotVel.set(0, 0);
    if (this.pointers.size === 2) { this._startPinch(); return; }
    const rotate = e.button === 2 || e.button === 1 || e.ctrlKey || e.shiftKey;
    const ndc = this._ndc(e);
    if (rotate) {
      this.drag = { kind: 'rotate', x: e.clientX, y: e.clientY, t: performance.now() };
    } else {
      const hit = this.pick(ndc);
      const y = hit ? hit.y : o.target.y;
      this.drag = { kind: 'pan', y, grab: this._planeHit(ndc, y), t: performance.now() };
    }
  }

  _startPinch() {
    const [a, b] = [...this.pointers.values()];
    const mid = { clientX: (a.x + b.x) / 2, clientY: (a.y + b.y) / 2 };
    const hit = this.pick(this._ndc(mid));
    this.drag = {
      kind: 'pinch', d: Math.hypot(a.x - b.x, a.y - b.y), ang: Math.atan2(b.y - a.y, b.x - a.x),
      my: mid.clientY, point: hit ? new THREE.Vector3(hit.x, hit.y, hit.z) : this.orbit.target.clone(),
    };
  }

  _move(e) {
    const pt = this.pointers.get(e.pointerId);
    if (pt) { pt.x = e.clientX; pt.y = e.clientY; }
    if (this.mode !== 'mappa') {
      let dx = 0, dy = 0;
      if (this.locked) { dx = e.movementX || 0; dy = e.movementY || 0; }
      else if (this.drag && this.drag.kind === 'look') { dx = e.clientX - this.drag.x; dy = e.clientY - this.drag.y; this.drag.x = e.clientX; this.drag.y = e.clientY; }
      else return;
      if (this.flight && this.flight.kind === 'pose') return;
      const s = this.mode === 'piedi' ? this.walk : this.drone;
      s.yaw = wrapAngle(s.yaw + dx * 0.0022);
      s.pitch = clamp(s.pitch - dy * 0.0022, -1.45, 1.45);
      return;
    }
    if (!this.drag) return;
    const o = this.orbit;
    const now = performance.now();
    if (this.drag.kind === 'pan' && this.pointers.size === 1) {
      if (!this.drag.grab) return;
      const q = this._planeHit(this._ndc(e), this.drag.y);
      if (!q) return;
      const d = this.drag.grab.clone().sub(q); d.y = 0;
      const maxStep = o.dist * 2;
      if (d.length() > maxStep) d.setLength(maxStep);
      o.target.add(d); o.gTarget.add(d);
      this._clampTarget();
      this.applyOrbitPose();
      const dt = Math.max(1, now - this.drag.t) / 1000;
      o.vel.lerp(new THREE.Vector2(d.x / dt, d.z / dt), 0.5);
      this.drag.t = now;
    } else if (this.drag.kind === 'rotate') {
      const dx = e.clientX - this.drag.x, dy = e.clientY - this.drag.y;
      this.drag.x = e.clientX; this.drag.y = e.clientY;
      this._rotate(dx * 0.005, dy * 0.004);
      const dt = Math.max(1, now - this.drag.t) / 1000;
      o.rotVel.lerp(new THREE.Vector2(dx * 0.005 / dt, dy * 0.004 / dt), 0.5);
      this.drag.t = now;
    } else if (this.drag.kind === 'pinch' && this.pointers.size >= 2) {
      const [a, b] = [...this.pointers.values()];
      const d = Math.hypot(a.x - b.x, a.y - b.y), ang = Math.atan2(b.y - a.y, b.x - a.x), my = (a.y + b.y) / 2;
      const f = this.drag.d / Math.max(d, 1);
      this._zoomAt(this.drag.point, f, true);
      this._rotate(-wrapAngle(ang - this.drag.ang), (my - this.drag.my) * 0.004);
      this.drag.d = d; this.drag.ang = ang; this.drag.my = my;
    }
  }

  _up(e) {
    const pt = this.pointers.get(e.pointerId);
    this.pointers.delete(e.pointerId);
    if (this.mode === 'mappa' && pt && this.drag && this.drag.kind === 'pan' && Math.hypot(pt.x - pt.x0, pt.y - pt.y0) < 4) {
      // clic semplice: memorizza il punto (per entrare "a piedi" lì)
      const hit = this.pick(this._ndc(e));
      if (hit && !hit.outside) { this.lastClick = { ...hit, time: performance.now() }; this._emit('marker', this.lastClick); }
      this.orbit.vel.set(0, 0);
    }
    if (this.drag && performance.now() - (this.drag.t || 0) > 80) { this.orbit.vel.set(0, 0); this.orbit.rotVel.set(0, 0); }
    if (this.pointers.size === 1 && this.mode === 'mappa') {
      const [p] = [...this.pointers.values()];
      const hit = this.pick(this._ndc({ clientX: p.x, clientY: p.y }));
      const y = hit ? hit.y : this.orbit.target.y;
      this.drag = { kind: 'pan', y, grab: this._planeHit(this._ndc({ clientX: p.x, clientY: p.y }), y), t: performance.now() };
      return;
    }
    if (this.pointers.size === 0) this.drag = null;
  }

  _rotate(da, dp) {
    const o = this.orbit;
    o.az = wrapAngle(o.az + da);
    o.pitch = clamp(o.pitch + dp, 6 * DEG, 89 * DEG);
    this.applyOrbitPose();
  }

  _zoomAt(point, factor, immediate) {
    const o = this.orbit;
    const base = immediate ? o.dist : o.gDist;
    const nd = clamp(base * factor, 12, 6000);
    const k = 1 - nd / base;
    const gt = immediate ? o.target : o.gTarget;
    gt.x += (point.x - gt.x) * k; gt.z += (point.z - gt.z) * k; gt.y += (point.y - gt.y) * k;
    if (immediate) { o.dist = o.gDist = nd; o.gTarget.copy(o.target); this._clampTarget(); this.applyOrbitPose(); }
    else o.gDist = nd;
  }

  _wheel(e) {
    e.preventDefault();
    let dy = e.deltaY;
    if (e.deltaMode === 1) dy *= 33; else if (e.deltaMode === 2) dy *= 400;
    if (this.mode === 'drone') {
      this.drone.speed = clamp(this.drone.speed * Math.exp(-dy * 0.0015), 2, 400);
      this._emit('speed', { speed: this.drone.speed });
      return;
    }
    if (this.mode !== 'mappa') return;
    this._cancelFlight();
    const hit = this.pick(this._ndc(e));
    const p = hit ? new THREE.Vector3(hit.x, hit.y, hit.z) : this.orbit.target.clone();
    this._zoomAt(p, Math.exp(dy * 0.0012), false);
  }

  _dbl(e) {
    if (this.mode !== 'mappa') return;
    const hit = this.pick(this._ndc(e));
    if (!hit) return;
    const o = this.orbit;
    this.flyOrbit({ target: new THREE.Vector3(hit.x, hit.y, hit.z), dist: clamp(o.dist * 0.45, 50, 600), pitch: Math.max(o.pitch, 30 * DEG) }, 1.2);
  }

  _key(e, down) {
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA')) return;
    const k = e.code;
    if (down) {
      if (k === 'Escape' && this.mode !== 'mappa') { this.setMode('mappa'); return; }
      this.keys.add(k);
      if (['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Space', 'PageUp', 'PageDown'].includes(k)) e.preventDefault();
      if (this.flight && this.flight.kind === 'orbit' && /^(Key[WASDQERF]|Arrow)/.test(k)) this._cancelFlight();
    } else this.keys.delete(k);
  }

  _clampTarget() {
    const o = this.orbit, m = 600;
    o.target.x = clamp(o.target.x, AOI.minX - m, AOI.maxX + m); o.target.z = clamp(o.target.z, AOI.minZ - m, AOI.maxZ + m);
    o.gTarget.x = clamp(o.gTarget.x, AOI.minX - m, AOI.maxX + m); o.gTarget.z = clamp(o.gTarget.z, AOI.minZ - m, AOI.maxZ + m);
  }

  // --------------------------------------------------------------------- aggiornamento
  update(dt) {
    dt = Math.min(dt, 0.1);
    if (this.flight) {
      const f = this.flight;
      f.t += dt;
      const k = Math.min(1, f.t / f.T);
      f.step(k);
      if (k >= 1) { this.flight = null; f.done && f.done(); }
      if (f.kind !== 'turn') { this._updateNear(); return; }
    }
    if (this.mode === 'mappa') this._updateOrbit(dt);
    else if (this.mode === 'piedi') this._updateWalk(dt);
    else this._updateDrone(dt);
    this._updateNear();
  }

  _updateNear() {
    const c = this.camera;
    const h = c.position.y - (this.grids.inside(c.position.x, c.position.z) ? this.grids.topAt(c.position.x, c.position.z) : 0);
    const near = clamp(h * 0.03, 0.15, 8);
    const far = this.mode === 'piedi' ? 9000 : 26000;
    if (Math.abs(near - c.near) / c.near > 0.15 || c.far !== far) { c.near = near; c.far = far; c.updateProjectionMatrix(); }
  }

  _updateOrbit(dt) {
    const o = this.orbit, K = this.keys;
    // tastiera
    const fwd = new THREE.Vector2(Math.sin(o.az), -Math.cos(o.az)), right = new THREE.Vector2(Math.cos(o.az), Math.sin(o.az));
    let mx = 0, mz = 0;
    if (K.has('KeyW') || K.has('ArrowUp')) mz += 1;
    if (K.has('KeyS') || K.has('ArrowDown')) mz -= 1;
    if (K.has('KeyD') || K.has('ArrowRight')) mx += 1;
    if (K.has('KeyA') || K.has('ArrowLeft')) mx -= 1;
    if (mx || mz) {
      const sp = o.dist * 0.9 * dt;
      const dx = (fwd.x * mz + right.x * mx) * sp, dz = (fwd.y * mz + right.y * mx) * sp;
      o.target.x += dx; o.target.z += dz; o.gTarget.x += dx; o.gTarget.z += dz;
    }
    if (K.has('KeyQ')) o.az = wrapAngle(o.az - 1.2 * dt);
    if (K.has('KeyE')) o.az = wrapAngle(o.az + 1.2 * dt);
    if (K.has('KeyR')) o.pitch = clamp(o.pitch + 0.9 * dt, 6 * DEG, 89 * DEG);
    if (K.has('KeyF')) o.pitch = clamp(o.pitch - 0.9 * dt, 6 * DEG, 89 * DEG);
    if (K.has('Equal') || K.has('NumpadAdd')) o.gDist = clamp(o.gDist * Math.exp(-1.6 * dt), 12, 6000);
    if (K.has('Minus') || K.has('NumpadSubtract')) o.gDist = clamp(o.gDist * Math.exp(1.6 * dt), 12, 6000);
    // inerzia
    const dragging = this.drag && this.pointers.size > 0;
    if (!dragging) {
      if (o.vel.lengthSq() > 0.01) {
        o.target.x += o.vel.x * dt; o.target.z += o.vel.y * dt; o.gTarget.x += o.vel.x * dt; o.gTarget.z += o.vel.y * dt;
        o.vel.multiplyScalar(Math.exp(-4.5 * dt));
      }
      if (o.rotVel.lengthSq() > 1e-5) {
        o.az = wrapAngle(o.az + o.rotVel.x * dt); o.pitch = clamp(o.pitch + o.rotVel.y * dt, 6 * DEG, 89 * DEG);
        o.rotVel.multiplyScalar(Math.exp(-6 * dt));
      }
    }
    // avvicinamento morbido allo zoom
    const k = damp(10, dt);
    o.dist += (o.gDist - o.dist) * k;
    o.target.lerp(o.gTarget, k);
    // il target segue dolcemente il suolo quando non è su un tetto scelto con lo zoom
    if (!dragging && this.grids.ground && Math.abs(o.gDist - o.dist) < 1) {
      const gy = this.grids.groundAt(o.target.x, o.target.z);
      if (o.target.y < gy) { o.target.y = gy; o.gTarget.y = gy; }
    }
    this._clampTarget();
    this.applyOrbitPose();
  }

  _blockedCircle(x, z, r = 0.32) {
    const g = this.grids;
    if (g.blocked(x, z)) return true;
    for (let i = 0; i < 8; i++) { const a = i * Math.PI / 4; if (g.blocked(x + Math.cos(a) * r, z + Math.sin(a) * r)) return true; }
    return false;
  }

  _updateWalk(dt) {
    const w = this.walk, K = this.keys;
    let f = 0, s = 0;
    if (K.has('KeyW') || K.has('ArrowUp')) f += 1;
    if (K.has('KeyS') || K.has('ArrowDown')) f -= 1;
    if (K.has('KeyD') || K.has('ArrowRight')) s += 1;
    if (K.has('KeyA') || K.has('ArrowLeft')) s -= 1;
    if (K.has('KeyQ')) w.yaw = wrapAngle(w.yaw - 1.6 * dt);
    if (K.has('KeyE')) w.yaw = wrapAngle(w.yaw + 1.6 * dt);
    const run = K.has('ShiftLeft') || K.has('ShiftRight');
    const speed = run ? 9.0 : 3.2;
    const len = Math.hypot(f, s) || 1;
    const fx = Math.sin(w.yaw), fz = -Math.cos(w.yaw);
    const tvx = ((fx * f) + (-fz * s)) / len * speed * (f || s ? 1 : 0);
    const tvz = ((fz * f) + (fx * s)) / len * speed * (f || s ? 1 : 0);
    const k = damp(f || s ? 9 : 12, dt);
    w.vx += (tvx - w.vx) * k; w.vz += (tvz - w.vz) * k;
    // spinta fuori se per qualche motivo siamo dentro un ostacolo
    if (this._blockedCircle(w.x, w.z)) {
      const fr = this.grids.nearestFree(w.x, w.z, 60, 0.45);
      if (fr) { w.x = fr[0]; w.z = fr[1]; }
    }
    // movimento a sotto-passi, separato per asse: scivola lungo i muri
    const dx = w.vx * dt, dz = w.vz * dt;
    const n = Math.max(1, Math.ceil(Math.hypot(dx, dz) / 0.2));
    for (let i = 0; i < n; i++) {
      const sx = dx / n, sz = dz / n;
      if (!this._blockedCircle(w.x + sx, w.z)) w.x += sx; else w.vx *= 0.5;
      if (!this._blockedCircle(w.x, w.z + sz)) w.z += sz; else w.vz *= 0.5;
    }
    const sp = Math.hypot(w.vx, w.vz);
    w.bob += sp * dt * 1.9;
    const target = this.grids.groundAt(w.x, w.z) + 1.7 + Math.sin(w.bob * 2) * 0.025 * Math.min(1, sp / 3);
    w.y += (target - w.y) * damp(14, dt);
    this._applyWalk();
  }
  _applyWalk() { const w = this.walk; this._lookFrom(this._tmp2().set(w.x, w.y, w.z), w.yaw, w.pitch); }
  _applyDrone() { const d = this.drone; this._lookFrom(d.pos, d.yaw, d.pitch); }
  _tmp2() { return this.__t2 || (this.__t2 = new THREE.Vector3()); }

  _updateDrone(dt) {
    const d = this.drone, K = this.keys;
    let f = 0, s = 0, u = 0;
    if (K.has('KeyW') || K.has('ArrowUp')) f += 1;
    if (K.has('KeyS') || K.has('ArrowDown')) f -= 1;
    if (K.has('KeyD') || K.has('ArrowRight')) s += 1;
    if (K.has('KeyA') || K.has('ArrowLeft')) s -= 1;
    if (K.has('KeyE') || K.has('Space')) u += 1;
    if (K.has('KeyQ') || K.has('ControlLeft')) u -= 1;
    const boost = K.has('ShiftLeft') || K.has('ShiftRight') ? 3 : 1;
    const sp = d.speed * boost;
    const fx = Math.sin(d.yaw), fz = -Math.cos(d.yaw);
    const tv = new THREE.Vector3(fx * f - fz * s, 0, fz * f + fx * s);
    if (tv.lengthSq() > 0) tv.normalize().multiplyScalar(sp);
    tv.y = u * sp * 0.6;
    d.vel.lerp(tv, damp(4, dt));
    d.pos.addScaledVector(d.vel, dt);
    d.pos.x = clamp(d.pos.x, AOI.minX - 3000, AOI.maxX + 3000);
    d.pos.z = clamp(d.pos.z, AOI.minZ - 3000, AOI.maxZ + 3000);
    d.pos.y = Math.min(d.pos.y, 3000);
    const before = d.pos.y;
    this._clampAboveSurface(d.pos, 2.5);
    if (d.pos.y > before && d.vel.y < 0) d.vel.y = 0;
    this._lookFrom(d.pos, d.yaw, d.pitch);
  }

  // --------------------------------------------------------------------- stato (URL)
  serialize() {
    const r = (v, n = 1) => +v.toFixed(n);
    if (this.mode === 'piedi') return { m: 'piedi', x: r(this.walk.x), z: r(this.walk.z), h: r(this.walk.yaw / DEG, 0), p: r(this.walk.pitch / DEG, 0) };
    if (this.mode === 'drone') return { m: 'drone', x: r(this.drone.pos.x), y: r(this.drone.pos.y), z: r(this.drone.pos.z), h: r(this.drone.yaw / DEG, 0), p: r(this.drone.pitch / DEG, 0) };
    const o = this.orbit;
    return { m: 'mappa', x: r(o.gTarget.x), y: r(o.gTarget.y), z: r(o.gTarget.z), d: r(o.gDist, 0), h: r(o.az / DEG, 0), t: r(o.pitch / DEG, 0) };
  }
  restore(s) {
    const n = (v, d) => (Number.isFinite(+v) && v !== '' && v != null ? +v : d);
    if (s.m === 'piedi') {
      this.mode = 'mappa';
      this.setMode('piedi', { point: { x: n(s.x, 0), z: n(s.z, 0) }, yaw: n(s.h, 0) * DEG, pitch: n(s.p, 0) * DEG, instant: true, force: true });
    } else if (s.m === 'drone') {
      this.mode = 'mappa';
      this.setMode('drone', { pos: new THREE.Vector3(n(s.x, 0), n(s.y, 200), n(s.z, 0)), yaw: n(s.h, 0) * DEG, pitch: n(s.p, -20) * DEG, instant: true, force: true });
    } else {
      const o = this.orbit;
      o.target.set(n(s.x, o.target.x), n(s.y, o.target.y), n(s.z, o.target.z)); o.gTarget.copy(o.target);
      o.dist = o.gDist = clamp(n(s.d, o.dist), 12, 6000);
      o.az = n(s.h, o.az / DEG) * DEG; o.pitch = clamp(n(s.t, o.pitch / DEG), 6, 89) * DEG;
      this.applyOrbitPose();
    }
  }
}

function el_focus(el) { if (document.activeElement && document.activeElement !== document.body && document.activeElement.blur) document.activeElement.blur(); void el; }
