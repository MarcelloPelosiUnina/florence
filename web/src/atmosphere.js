// Cielo, sole (ombre a cascata che seguono la camera), luce ambientale dal cielo, nebbia.
import * as THREE from 'three';
import { SunLight } from 'three/addons/lights/SunLight.js';
import { atmo, ortho, makeSkyMaterial } from './materials.js';
import { LAT } from './config.js';

// posizione del sole in un giorno d'estate (metà luglio, come il volo dell'ortofoto),
// ora solare locale → { el, az } in radianti (az da nord, senso orario)
export function sunPosition(hour, day = 196) {
  const phi = LAT * Math.PI / 180;
  const decl = 23.44 * Math.PI / 180 * Math.sin(2 * Math.PI * (284 + day) / 365);
  const H = (hour - 12) * 15 * Math.PI / 180;
  const sinEl = Math.sin(phi) * Math.sin(decl) + Math.cos(phi) * Math.cos(decl) * Math.cos(H);
  const el = Math.asin(sinEl);
  const az = Math.atan2(Math.sin(H), Math.cos(H) * Math.sin(phi) - Math.tan(decl) * Math.cos(phi)) + Math.PI;
  return { el, az };
}

const lerp = (a, b, t) => a + (b - a) * t;
const sstep = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };
function mixColor(out, a, b, t) { out.setRGB(lerp(a[0], b[0], t), lerp(a[1], b[1], t), lerp(a[2], b[2], t), THREE.SRGBColorSpace); return out; }

export class Atmosphere {
  constructor(renderer, scene) {
    this.renderer = renderer;
    this.scene = scene;
    this.hour = 10.5;

    // cielo visibile
    this.sky = new THREE.Mesh(new THREE.SphereGeometry(1, 48, 24), makeSkyMaterial(false));
    this.sky.frustumCulled = false;
    this.sky.renderOrder = -1;
    this.sky.onBeforeRender = (r, s, cam) => { this.sky.position.copy(cam.position); this.sky.scale.setScalar(cam.far * 0.9); this.sky.updateMatrixWorld(); };
    scene.add(this.sky);

    // cielo per la mappa d'ambiente (luce diffusa e riflessi)
    this.envScene = new THREE.Scene();
    const envSky = new THREE.Mesh(new THREE.SphereGeometry(10, 32, 16), makeSkyMaterial(true));
    this.envScene.add(envSky);
    // suolo caldo nella metà inferiore: luce rimbalzata
    this.pmrem = new THREE.PMREMGenerator(renderer);
    this.envRT = null;
    this._envDirty = true;
    this._envTimer = 0;

    this.sun = new SunLight(0xffffff, 3);
    this.sun.castShadow = true;
    this.sun.shadow.mapSize.set(2048, 2048);
    this.sun.shadow.bias = -0.0004;
    this.sun.shadow.normalBias = 0.05;
    this.sun.shadow.radius = 1.5;
    this.sun.shadow.camera.near = 1;
    this.sun.shadow.camera.far = 900;
    scene.add(this.sun);
    // luce rimbalzata dalle facciate e dal selciato: riempie le ombre (che altrimenti
    // con il solo cielo come ambiente diventano troppo scure e fredde)
    this.fill = new THREE.HemisphereLight(0xdfe6ee, 0xa8916f, 0.8);
    scene.add(this.fill);

    this.state = {};
    this.setHour(this.hour);
  }

  setShadows(enabled, mapSize, range) {
    this.sun.castShadow = !!enabled;
    if (enabled) {
      if (this.sun.shadow.mapSize.x !== mapSize) {
        this.sun.shadow.mapSize.set(mapSize, mapSize);
        if (this.sun.shadow.map) { this.sun.shadow.map.dispose(); this.sun.shadow.map = null; }
      }
      this.sun.shadow.camera.far = range;
    }
    this.renderer.shadowMap.enabled = !!enabled;
    this.renderer.shadowMap.needsUpdate = true;
  }

  setHour(h) {
    this.hour = h;
    const { el, az } = sunPosition(h);
    this.state.el = el; this.state.az = az;
    const dir = new THREE.Vector3(Math.sin(az) * Math.cos(el), Math.sin(el), -Math.cos(az) * Math.cos(el));
    atmo.uSunDir.value.copy(dir);
    this.sun.position.copy(dir).multiplyScalar(100);
    this.sun.updateMatrixWorld();

    const s = Math.sin(el);
    const day = sstep(-0.05, 0.25, s);   // 0 crepuscolo → 1 pieno giorno
    const low = 1 - sstep(0.08, 0.45, s);  // luce radente
    // colori del cielo (spazio d'uscita sRGB). La sera: zenit ancora azzurro, fascia calda
    // stretta verso il sole, orizzonte opposto lilla chiaro; aria più limpida, luce dorata
    const tw = 1 - sstep(-0.04, 0.06, s);  // crepuscolo vero (sole sotto/sull'orizzonte)
    const zen = [lerp(0.16, 0.30, day), lerp(0.22, 0.50, day), lerp(0.38, 0.80, day)];
    const hor = [lerp(0.86, 0.80, day), lerp(0.72, 0.86, day), lerp(0.62, 0.93, day)];
    mixColor(atmo.uZenith.value, zen, [0.25, 0.42, 0.72], low * 0.6 * (1 - tw));
    mixColor(atmo.uHorizon.value, hor, [0.98, 0.80, 0.62], low * 0.75);
    mixColor(atmo.uHorAway.value, hor, [0.76, 0.80, 0.90], low * 0.7);
    mixColor(atmo.uSunGlow.value, [1.0, 0.93, 0.80], [1.0, 0.66, 0.36], low);
    atmo.uFogDensity.value = lerp(2.2e-4, 1.7e-4, low * (1 - tw)) + 0.6e-4 * tw;

    // luce del sole (lineare): dorata, non arancio, e abbastanza forte da far brillare i fronti
    const sc = new THREE.Color();
    mixColor(sc, [1.0, 0.97, 0.92], [1.0, 0.76, 0.50], low);
    this.sun.color.copy(sc);
    // sole radente: più intenso (artistico) perché i piani con ortofoto, quasi orizzontali,
    // altrimenti ricevono pochissima luce e la città diventa bruna
    this.sun.intensity = lerp(0.0, 3.2, sstep(-0.03, 0.12, s)) * lerp(1.0, 1.9, low);
    this.renderer.toneMappingExposure = lerp(1.0, 1.08, low) * lerp(1.0, 0.9, tw);
    this.scene.environmentIntensity = lerp(0.6, 0.75, day) * lerp(1.0, 1.3, low);
    this.fill.intensity = lerp(0.8, 1.05, day) * lerp(1.0, 1.45, low);
    // ombre serali: luce del cielo azzurro-lilla, rimbalzo caldo da terra
    mixColor(this.fill.color, [0.86, 0.90, 0.95], [0.78, 0.82, 0.96], low * 0.9);
    mixColor(this.fill.groundColor, [0.66, 0.57, 0.44], [0.74, 0.56, 0.42], low * 0.8);

    // ortofoto: ombre di volo (sole alto, estate). Con sole alto l'ombra dinamica sui piani
    // con ortofoto è debole (coincide grosso modo con quella già nell'immagine); con sole
    // basso cresce e le ombre di volo vengono schiarite di più.
    ortho.uOrthoShadowK.value = lerp(0.35, 0.65, low);
    ortho.uOrthoLift.value = lerp(0.3, 0.75, low);
    ortho.uOrthoGain.value = lerp(0.9, 1.0, day);
    this.state.waterLight = day;
    this._envDirty = true;
  }

  update(dt, camera) {
    atmo.uTime.value += dt;
    this._envTimer -= dt;
    if (this._envDirty && this._envTimer <= 0) {
      const old = this.envRT;
      this.envRT = this.pmrem.fromScene(this.envScene, 0, 0.1, 100);
      this.scene.environment = this.envRT.texture;
      if (old) old.dispose();
      this._envDirty = false;
      this._envTimer = 0.25;
    }
  }
}
