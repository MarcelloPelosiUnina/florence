// Materiali: MeshStandardMaterial estesi con onBeforeCompile, così ombre, luce ambientale
// (IBL dal cielo) e tone mapping restano quelli di three.js; sostituiamo albedo, rilievo,
// ombra attenuata e nebbia.
import * as THREE from 'three';
import { NOISE, ATMO_PARS, CARPET, SHADE_PARS, patchLightsBegin } from './shaders/common.js';
import { FACADE } from './shaders/facade.js';
import { AOI } from './config.js';

// uniform condivisi da tutti i materiali (aggiornati da atmosphere.js)
export const atmo = {
  uSunDir: { value: new THREE.Vector3(0, 1, 0) },
  uZenith: { value: new THREE.Color() },
  uHorizon: { value: new THREE.Color() },
  uSunGlow: { value: new THREE.Color() },
  uHorAway: { value: new THREE.Color() },
  uFogDensity: { value: 2.4e-4 },
  uFogFalloff: { value: 1 / 420 },
  uTime: { value: 0 },
};
// ombre dinamiche sulle superfici con ortofoto: attenuate (l'ortofoto ha già le sue)
export const ortho = {
  uOrthoShadowK: { value: 0.4 },
  uOrthoLift: { value: 0.4 },
  uOrthoGain: { value: 1.0 },
  uDetail: { value: 1.0 },
};

const LIGHTS_BEGIN = patchLightsBegin(THREE.ShaderChunk.lights_fragment_begin);

function patch(mat, o) {
  mat.onBeforeCompile = (sh) => {
    Object.assign(sh.uniforms, atmo, o.uniforms || {});
    sh.uniforms.uShadowK = o.shadowK || { value: 1.0 };
    let vs = sh.vertexShader, fs = sh.fragmentShader;
    vs = vs.replace('#include <common>', `#include <common>
varying vec3 vFiWorld;
uniform float uTime;
${o.vertexPars || ''}`);
    vs = vs.replace('#include <begin_vertex>', `#include <begin_vertex>
${o.vertexBegin || ''}`);
    vs = vs.replace('#include <project_vertex>', `#include <project_vertex>
#ifdef USE_INSTANCING
  vFiWorld = (modelMatrix * instanceMatrix * vec4(transformed, 1.0)).xyz;
#else
  vFiWorld = (modelMatrix * vec4(transformed, 1.0)).xyz;
#endif
${o.vertexMain || ''}`);
    fs = fs.replace('#include <common>', `#include <common>
varying vec3 vFiWorld;
float fiBumpH = 0.0;
${NOISE}
${ATMO_PARS}
${SHADE_PARS}
${o.fragPars || ''}`);
    if (o.fragMap) fs = fs.replace('#include <map_fragment>', `#include <map_fragment>
${o.fragMap}`);
    if (o.fragRough) fs = fs.replace('#include <metalnessmap_fragment>', `#include <metalnessmap_fragment>
${o.fragRough}`);
    if (o.fragNormal) fs = fs.replace('#include <normal_fragment_maps>', `#include <normal_fragment_maps>
${o.fragNormal}`);
    fs = fs.replace('#include <lights_fragment_begin>', LIGHTS_BEGIN);
    if (o.fragLightsEnd) fs = fs.replace('#include <lights_fragment_end>', `#include <lights_fragment_end>
${o.fragLightsEnd}`);
    fs = fs.replace('#include <fog_fragment>', 'gl_FragColor.rgb = fiAerial(gl_FragColor.rgb, vFiWorld);' + (o.fragFog || ''));
    sh.vertexShader = vs; sh.fragmentShader = fs;
  };
  mat.customProgramCacheKey = () => o.key;
  return mat;
}

// ------------------------------------------------------------ ortofoto: suolo e tetti
const ORTHO_PARS = `
uniform sampler2D uOrtho;
uniform vec2 uOrigin;
uniform float uChunk;
uniform float uOrthoLift;
uniform float uOrthoGain;
uniform float uDetail;
${CARPET}
// le ombre di volo sono scure e fredde: le schiarisco in parte (non le tolgo)
vec3 fiOrthoLift(vec3 o);
vec3 fiOrtho(vec2 xz) { return fiOrthoLift(texture2D(uOrtho, (xz - uOrigin) / uChunk).rgb); }
// livello di mip fisso: colore medio locale (facce ripide, dove l'ortofoto si stirerebbe)
vec3 fiOrthoAvg(vec2 xz, float lod) { return fiOrthoLift(textureLod(uOrtho, (xz - uOrigin) / uChunk, lod).rgb); }
vec3 fiOrthoLift(vec3 o) {
  float lum = dot(o, vec3(0.2126, 0.7152, 0.0722));
  // ombre di volo profonde e fredde (piazze all'ombra dei palazzi): le porto a circa metà
  // del contrasto originale, così non si sommano a quelle del sole dinamico
  float sh = 1.0 - smoothstep(0.02, 0.13, lum);
  float cold = smoothstep(-0.01, 0.03, o.b - o.r);
  vec3 lifted = o * (1.0 + sh * mix(0.9, 1.6, uOrthoLift) * mix(0.6, 1.0, cold));
  lifted = mix(lifted, lifted * vec3(1.07, 1.0, 0.86), sh * cold * mix(0.6, 1.0, uOrthoLift));
  return lifted * uOrthoGain;
}
float fiEdgeDist(vec2 xz) {
  return min(min(xz.x - (${AOI.minX.toFixed(1)}), (${AOI.maxX.toFixed(1)}) - xz.x), min(xz.y - (${AOI.minZ.toFixed(1)}), (${AOI.maxZ.toFixed(1)}) - xz.y));
}
`;


const ORTHO_LIGHTS_END = `
  // l'ortofoto è già "illuminata": niente riflessi speculari del cielo, luce ambiente neutra
  reflectedLight.indirectSpecular *= 0.08;
  reflectedLight.directSpecular *= 0.25;
  float fiLi = dot(reflectedLight.indirectDiffuse, vec3(0.2126, 0.7152, 0.0722));
  reflectedLight.indirectDiffuse = mix(reflectedLight.indirectDiffuse, vec3(fiLi) * vec3(1.05, 1.0, 0.92), 0.85);
`;

export function makeGroundMaterial(tex, ox, oz, size) {
  const m = new THREE.MeshStandardMaterial({ roughness: 0.92, metalness: 0 });
  m.userData.ortho = tex;
  return patch(m, {
    key: 'fi-ground',
    shadowK: ortho.uOrthoShadowK,
    uniforms: { uOrtho: { value: tex }, uOrigin: { value: new THREE.Vector2(ox, oz) }, uChunk: { value: size }, ...ortho },
    fragPars: ORTHO_PARS,
    fragMap: `
  vec2 xz = vFiWorld.xz;
  vec3 o = fiOrtho(xz);
  float fwp = length(fwidth(xz));
  float dFine = (1.0 - smoothstep(0.03, 0.14, fwp)) * uDetail;
  vec3 d = o;
  float dPave = (1.0 - smoothstep(0.035, 0.22, fwp)) * uDetail;   // ~ fino a 60–80 m a piedi
  if (dPave > 0.001) {
    // lastricabile: né verde (giardini) né molto saturo né acqua scura
    float mx = max(o.r, max(o.g, o.b));
    float sat = (mx - min(o.r, min(o.g, o.b))) / max(mx, 1e-3);
    float greyish = (1.0 - smoothstep(0.32, 0.55, sat)) * (1.0 - smoothstep(-0.015, 0.02, o.g - o.r));
    // a terra l'ortofoto (20 cm, JPEG) è solo "colore e luce": la uso un po' sfocata come base
    vec3 ob = mix(o, fiOrthoAvg(xz, 1.6), 0.6 * dPave);
    // tono della pietra forte con la luminosità dell'ortofoto: toglie il freddo delle ombre
    // di volo e le auto/persone sfocate, ma lascia luci e ombre del luogo
    float lo = dot(ob, vec3(0.2126, 0.7152, 0.0722));
    vec3 pf = fiLin(vec3(0.62, 0.57, 0.50));
    vec3 pfl = pf * (max(lo, 0.035) * 1.12 / dot(pf, vec3(0.2126, 0.7152, 0.0722)));
    // dove l'ortofoto si allontana dal grigio-bruno (auto, tende, ombre fredde) pesa di più la pietra
    float off = length(ob / max(lo, 1e-3) - pf / dot(pf, vec3(0.2126, 0.7152, 0.0722)));
    ob = mix(ob, pfl, (0.5 + 0.35 * smoothstep(0.15, 0.6, off)) * dPave);
    // lastrico fiorentino: grandi lastre di pietra forte a filari irregolari
    vec2 q = vec2(dot(xz, vec2(0.966, 0.259)), dot(xz, vec2(-0.259, 0.966)));
    float rowH = 0.72;
    float row = floor(q.y / rowH);
    float rh = fiHash(vec2(row, 7.0));
    float fy = q.y - row * rowH;
    float lx = q.x / 1.15 + rh * 3.7;
    float cell = floor(lx);
    float fx = fract(lx);
    float split = mix(0.3, 0.7, fiHash(vec2(cell, row)));
    bool two = fiHash(vec2(cell * 1.3, row + 5.0)) > 0.45;
    float sid = two && fx > split ? 1.0 : 0.0;
    float x0 = two && fx > split ? split : 0.0, x1 = two && fx <= split ? split : 1.0;
    float slab = fiHash(vec2(cell * 2.0 + sid, row * 1.7));
    float wx = fwidth(lx) * 1.2, wy = fwidth(q.y) * 1.2 / rowH;
    float ex = min(fx - x0, x1 - fx) * 1.15, ey = min(fy, rowH - fy);
    float edge = min(ex, ey);
    float joint = 1.0 - smoothstep(0.012, 0.03 + wx * 1.15, edge);
    float wear = smoothstep(0.03, 0.12, edge);                     // spigoli consumati
    // tono per lastra (pietra forte: grigio-bruno), venature, macchie
    vec3 tint = mix(vec3(1.04, 0.99, 0.92), vec3(0.93, 0.95, 0.98), slab);
    float vein = fiNoise(vec2(q.x * 3.3 + slab * 9.0, q.y * 0.9));
    vec3 paved = ob * tint * (0.84 + 0.3 * slab) * (0.92 + 0.14 * vein);
    paved *= mix(0.55, 1.0, 1.0 - joint * dFine) * mix(0.94, 1.0, wear);
    d = mix(o, paved, greyish * dPave);
    if (dFine > 0.001) d *= 1.0 + (fiNoise(xz * 9.0) - 0.5) * 0.08 * dFine;
    fiBumpH = (wear * 0.004 - joint * 0.01 + vein * 0.0015) * greyish * dPave;
  }
  // scarpate ripide (muraglioni dell'Arno, salti di quota): pietra, non ortofoto stirata
  float gny = abs(normalize(cross(dFdx(vFiWorld), dFdy(vFiWorld))).y);
  float steep = 1.0 - smoothstep(0.45, 0.7, gny);
  if (steep > 0.001) {
    float hy = vFiWorld.y;
    float run = dot(xz, vec2(0.7071, 0.7071));
    vec3 st = fiLin(vec3(0.62, 0.57, 0.48)) * (0.8 + 0.3 * fiNoise(vec2(run * 0.4, hy * 0.9)));
    float jr = 1.0 - fiBox(fract(hy / 0.55), 0.05, 0.95, 0.12);
    st *= 1.0 - 0.2 * jr * dFine;
    st *= mix(0.72, 1.0, smoothstep(-3.5, 1.5, hy)); // umido verso l'acqua
    d = mix(d, st, steep);
    fiBumpH *= 1.0 - steep;
  }
  // bordo dell'area: sfuma nel tessuto lontano
  float e = fiEdgeDist(xz);
  if (e < 45.0) d = mix(fiCarpet(xz, 0.0, fwp), d, smoothstep(0.0, 45.0, e));
  diffuseColor.rgb = d;
`,
    fragRough: `roughnessFactor = 1.0;`,
    fragNormal: `normal = fiBumpNormal(-vViewPosition, normal, fiBumpH);`,
    fragLightsEnd: ORTHO_LIGHTS_END,
  });
  return m;
}

export function makeRoofMaterial(tex, ox, oz, size) {
  const m = new THREE.MeshStandardMaterial({ roughness: 0.85, metalness: 0, flatShading: true });
  m.userData.ortho = tex;
  patch(m, {
    key: 'fi-roof',
    shadowK: ortho.uOrthoShadowK,
    uniforms: { uOrtho: { value: tex }, uOrigin: { value: new THREE.Vector2(ox, oz) }, uChunk: { value: size }, ...ortho },
    fragPars: ORTHO_PARS,
    fragMap: `
  vec2 xz = vFiWorld.xz;
  vec3 nW = normalize(cross(dFdx(vFiWorld), dFdy(vFiWorld)));
  float ny = abs(nW.y);
  float hz = sqrt(max(1.0 - ny * ny, 0.0));
  vec2 dn = normalize(nW.xz + vec2(1e-5));          // verso di massima pendenza (in pianta)
  // falde ripide (cupole, tamburi, guglie): l'ortofoto vista di lato si stira; uso il colore
  // medio del punto, preso un po' verso l'interno della falda, al mip grossolano
  float steep = 1.0 - smoothstep(0.6, 0.88, ny);
  vec3 o = fiOrtho(xz);
  if (steep > 0.001) {
    // L'ortofoto non è una true-ortho: cupole e torri vi compaiono spostate, e i loro fianchi
    // cadono sulla piazza chiara da un lato e sull'ombra portata dall'altro. Per le falde
    // ripide prendo la tinta media di un intorno ampio verso l'interno (~10 m) e ne fisso la
    // luminosità in un intervallo da "falda illuminata": la luce la fa il sole dinamico.
    vec3 oa = fiOrthoAvg(xz - dn * (2.0 + 7.0 * steep), mix(3.0, 5.4, steep));
    // tinta da un intorno largo (~25 m: metà illuminata e metà in ombra della cupola insieme),
    // luminosità locale ristretta a quella di una falda al sole
    vec3 oh = fiOrthoAvg(xz - dn * (4.0 + 9.0 * steep), 6.2);
    float lh = max(dot(oh, vec3(0.2126, 0.7152, 0.0722)), 1e-3);
    float la = dot(oa, vec3(0.2126, 0.7152, 0.0722));
    float red = max(smoothstep(0.0, 0.08, (oh.r - oh.b) / lh), smoothstep(0.03, 0.12, (oa.r - oa.b) / max(la, 1e-3)));
    vec3 chroma = mix(oa / max(la, 1e-3), oh / lh, 0.7);
    // a Firenze una falda ripida rossiccia è cotto: ne uso la tinta canonica
    vec3 cotto = vec3(0.50, 0.20, 0.11);
    chroma = mix(chroma, cotto / dot(cotto, vec3(0.2126, 0.7152, 0.0722)), 0.65 * red);
    oa = chroma * clamp(la, mix(0.12, 0.13, red), mix(0.30, 0.2, red));
    // il cotto visto dall'alto è sbiadito dalla foschia: gli restituisco saturazione
    float lm = dot(oa, vec3(0.2126, 0.7152, 0.0722));
    oa = max(mix(vec3(lm), oa, 1.0 + 0.15 * red), vec3(0.0));
    o = mix(o, oa, steep);
  }
  float fwp = length(fwidth(xz));
  float dFine = (1.0 - smoothstep(0.025, 0.12, fwp)) * uDetail;
  float fw3 = length(fwidth(vFiWorld));
  float dFine3 = (1.0 - smoothstep(0.025, 0.12, fw3)) * uDetail;
  vec3 c = o;
  float terr = smoothstep(0.01, 0.06, o.r - o.b);
  // coppi: canali lungo la pendenza, file ogni ~40 cm misurate sulla falda (vale anche ripida)
  float slopeM = smoothstep(0.995, 0.93, ny) * (1.0 - smoothstep(0.16, 0.06, ny));
  float k = slopeM * terr * dFine3;
  if (k > 0.001) {
    float across = dot(xz, vec2(-dn.y, dn.x));
    float along3 = dot(xz, dn) * ny - vFiWorld.y * hz;
    float ch = 0.5 + 0.5 * cos(across * 6.2832 / 0.28);
    float rowl = fiBox(fract(along3 / 0.42), 0.0, 0.88, 0.08);
    float tiles = mix(0.82, 1.08, ch) * mix(0.86, 1.0, rowl);
    c = o * mix(1.0, tiles, k);
    fiBumpH = (ch * 0.035 + rowl * 0.01) * k;
  }
  if (dFine3 > 0.001) c *= 1.0 + (fiNoise(vec2(dot(xz, vec2(0.8, 0.6)), vFiWorld.y) * 2.7) - 0.5) * 0.12 * dFine3;
  // facce davvero verticali (salti di quota tra edifici nel dataset v1): muro neutro
  float vert = 1.0 - smoothstep(0.06, 0.16, ny);
  if (vert > 0.001) {
    float hy = vFiWorld.y;
    vec3 wallC = mix(fiLin(vec3(0.74, 0.67, 0.56)), o * 1.15, 0.25) * (0.82 + 0.25 * fiNoise(vec2(dot(xz, vec2(0.7, 0.7)) * 0.3, hy * 0.4)));
    wallC *= 1.0 - 0.18 * (1.0 - fiBox(fract(hy / 3.6), 0.04, 0.96, 0.1)) * dFine3;
    c = mix(c, wallC, vert);
  }
  diffuseColor.rgb = c;
  fiBumpH *= 1.0 - vert;
`,
    fragNormal: `normal = fiBumpNormal(-vViewPosition, normal, fiBumpH);`,
    fragLightsEnd: ORTHO_LIGHTS_END + `
  // falde ripide: vedono metà cielo e il rimbalzo dei tetti vicini, l'ombra non è nera
  reflectedLight.indirectDiffuse *= 1.0 + 0.9 * steep;
`,
  });
  return m;
}

// ------------------------------------------------------------ muri: facciata procedurale
let wallMat = null;
export function getWallMaterial() {
  if (wallMat) return wallMat;
  const m = new THREE.MeshStandardMaterial({ roughness: 0.88, metalness: 0 });
  patch(m, {
    key: 'fi-wall',
    vertexPars: `
attribute vec4 attr;
attribute vec4 seg;
attribute float eave;
varying vec2 vFacUv;
varying vec4 vFacAttr;
varying vec4 vFacSeg;
varying float vFacTop;`,
    vertexMain: `
  // y di impaginazione = quota sopra la base dell'edificio (orizzontale anche in pendenza)
  vFacUv = seg.w > 0.0 ? vec2(uv.x, vFiWorld.y - seg.z) : uv;
  vFacAttr = attr;
  vFacSeg = seg;
  vFacTop = eave;`,
    fragPars: `
varying vec2 vFacUv;
varying vec4 vFacAttr;
varying vec4 vFacSeg;
varying float vFacTop;
uniform float uDetail;
${FACADE}`,
    uniforms: { uDetail: ortho.uDetail },
    fragMap: `
  vec2 fw = fwidth(vFacUv);
  vec4 at = floor(vFacAttr + 0.5);
  vec3 fc;
  if (vFacSeg.w < 0.0) {
    // faccia non verticale (archi, intradossi, pile): pietra, senza impaginazione
    vec2 q = vec2(vFiWorld.x + vFiWorld.y * 0.7, vFiWorld.z - vFiWorld.y * 0.7);
    fc = fiPlainAny(q, at, fwidth(q) / max(uDetail, 0.3));
  } else {
    fc = fiFacade(vFacUv, at, vFacSeg, fw / max(uDetail, 0.3), vFacUv.y + vFacTop);
  }
  diffuseColor.rgb = fc;
  fiBumpH = fiBump;
`,
    fragRough: `roughnessFactor = fiRough; metalnessFactor = 0.0;`,
    fragNormal: `normal = fiBumpNormal(-vViewPosition, normal, fiBumpH);`,
    fragLightsEnd: `
  float fiLi = dot(reflectedLight.indirectDiffuse, vec3(0.2126, 0.7152, 0.0722));
  reflectedLight.indirectDiffuse = mix(reflectedLight.indirectDiffuse, vec3(fiLi) * vec3(1.04, 1.0, 0.94), 0.45);
  reflectedLight.indirectSpecular *= mix(0.25, 1.0, fiGlass);
`,
  });
  wallMat = m;
  return m;
}

// ------------------------------------------------------------ alberi
export function makeTreeMaterial() {
  const m = new THREE.MeshStandardMaterial({ roughness: 0.95, metalness: 0, vertexColors: true });
  patch(m, {
    key: 'fi-tree',
    vertexPars: `attribute float aSway;`,
    vertexBegin: `
  #ifdef USE_INSTANCING
    float ph = instanceMatrix[3].x * 0.13 + instanceMatrix[3].z * 0.07;
    transformed.x += sin(uTime * 1.3 + ph) * 0.03 * aSway;
    transformed.z += cos(uTime * 1.1 + ph) * 0.03 * aSway;
  #endif`,
    fragMap: `
  float leaf = fiNoise(vFiWorld.xz * 1.7 + vFiWorld.y * 1.3) * 0.6 + fiNoise(vFiWorld.xy * 4.1) * 0.4;
  diffuseColor.rgb *= 0.72 + 0.5 * leaf;
`,
  });
  return m;
}

// ------------------------------------------------------------ fuori dall'area: tessuto e colline
export function makeSkirtMaterial() {
  const m = new THREE.MeshStandardMaterial({ roughness: 0.95, metalness: 0 });
  patch(m, {
    key: 'fi-skirt',
    fragPars: `${CARPET}
float fiEdgeOut(vec2 xz) {
  vec2 d = max(vec2(${AOI.minX.toFixed(1)}, ${AOI.minZ.toFixed(1)}) - xz, xz - vec2(${AOI.maxX.toFixed(1)}, ${AOI.maxZ.toFixed(1)}));
  return length(max(d, 0.0));
}`,
    fragMap: `
  float dOut = fiEdgeOut(vFiWorld.xz);
  diffuseColor.rgb = fiCarpet(vFiWorld.xz, dOut, length(fwidth(vFiWorld.xz)));
`,
    // foschia di lontananza: le colline si sciolgono nell'orizzonte (niente bordo netto)
    fragFog: `
  {
    vec3 rel = vFiWorld - cameraPosition;
    float dh = length(rel.xz);
    float haze = smoothstep(2500.0, 10500.0, dh);
    vec3 hc = fiFogColor(normalize(vec3(rel.x, max(rel.y, 0.0) * 0.2, rel.z)));
    gl_FragColor.rgb = mix(gl_FragColor.rgb, hc, haze * 0.92);
    gl_FragColor.rgb = mix(gl_FragColor.rgb, mix(gl_FragColor.rgb, hc, 0.35), smoothstep(800.0, 3000.0, dh));
  }`,
  });
  return m;
}

// ------------------------------------------------------------ acqua (Arno)
export function makeWaterMaterial() {
  const m = new THREE.ShaderMaterial({
    uniforms: { ...atmo, uLight: { value: 1.0 } },
    vertexShader: `
varying vec3 vW;
void main() {
  vec4 w = modelMatrix * vec4(position, 1.0);
  vW = w.xyz;
  gl_Position = projectionMatrix * viewMatrix * w;
}`,
    fragmentShader: `
varying vec3 vW;
uniform float uLight;
${NOISE}
${ATMO_PARS}
float wh(vec2 q) {
  vec2 flow = vec2(-0.35, 0.0) * uTime;
  return fiNoise(q * 0.18 + flow * 0.18) * 0.55
       + fiNoise(q * 0.7 + flow * 0.5 + vec2(uTime * 0.05, uTime * 0.11)) * 0.3
       + fiNoise(q * 2.3 - vec2(uTime * 0.31, -uTime * 0.17)) * 0.08;
}
void main() {
  vec2 p = vW.xz;
  vec3 v = normalize(cameraPosition - vW);
  float fwp = length(fwidth(p));
  float amp = 0.55 * (1.0 - smoothstep(0.3, 3.0, fwp));
  float e = 0.25;
  float hx = (wh(p + vec2(e, 0.0)) - wh(p - vec2(e, 0.0))) / (2.0 * e);
  float hz = (wh(p + vec2(0.0, e)) - wh(p - vec2(0.0, e))) / (2.0 * e);
  vec3 n = normalize(vec3(-hx * amp, 1.0, -hz * amp));
  float fres = 0.03 + 0.97 * pow(1.0 - max(dot(n, v), 0.0), 5.0);
  vec3 r = reflect(-v, n);
  r.y = abs(r.y);
  vec3 sky = fiSkyColor(r);
  vec3 body = vec3(0.21, 0.24, 0.17) * (0.35 + 0.65 * uLight);
  body *= 0.9 + 0.2 * fiNoise(p * 0.05);
  vec3 col = mix(body, sky * 0.9, clamp(fres, 0.0, 1.0));
  float spec = pow(max(dot(r, uSunDir), 0.0), 140.0) * 1.6 * uLight * (1.0 - smoothstep(0.05, 0.6, fwp));
  col += uSunGlow * spec;
  col = mix(col, fiFogColor(-v), fiFogAmount(vW));
  gl_FragColor = vec4(col, 1.0);
}`,
    depthWrite: true,
    polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -4,
  });
  m.toneMapped = false;
  return m;
}

// ------------------------------------------------------------ cielo
export function makeSkyMaterial(forEnv = false) {
  return new THREE.ShaderMaterial({
    uniforms: { ...atmo },
    vertexShader: `
varying vec3 vDir;
void main() {
  vDir = position;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}`,
    fragmentShader: `
varying vec3 vDir;
${NOISE}
${ATMO_PARS}
void main() {
  vec3 d = normalize(vDir);
  vec3 col = fiSkyColor(d);
  float sd = dot(d, uSunDir);
  ${forEnv ? '' : `
  float disc = smoothstep(0.99985, 0.99992, sd);
  col = mix(col, vec3(1.0, 0.98, 0.92) * 1.2, disc * smoothstep(-0.02, 0.02, uSunDir.y));
  col += uSunGlow * pow(max(sd, 0.0), 600.0) * 0.6;
  // velature leggere
  vec2 cp = d.xz / max(d.y, 0.06) * 2.0 + vec2(uTime * 0.003, 0.0);
  float cl = smoothstep(0.55, 0.85, fiFbm(cp)) * smoothstep(0.02, 0.25, d.y);
  col = mix(col, mix(uHorizon, vec3(1.0), 0.6), cl * 0.35);
  `}
  ${forEnv ? `
  col = mix(col, vec3(dot(col, vec3(0.2126, 0.7152, 0.0722))), 0.35);
  if (d.y < 0.0) col = mix(col, vec3(0.50, 0.46, 0.40), smoothstep(0.0, -0.3, d.y));
  col = pow(col, vec3(2.2));` : ''}
  gl_FragColor = vec4(col, 1.0);
}`,
    side: THREE.BackSide,
    depthWrite: false,
    depthTest: false,
  });
}
