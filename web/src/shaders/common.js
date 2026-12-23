// GLSL condiviso: rumore, cielo, prospettiva aerea, ombre attenuate, bump in screen-space.
// Il cielo e la nebbia lavorano nello spazio colore di uscita (dopo tone mapping),
// così l'orizzonte del cielo e la nebbia lontana coincidono esattamente.

export const NOISE = /* glsl */`
float fiHash(vec2 p) {
  vec3 p3 = fract(vec3(p.xyx) * 0.1031);
  p3 += dot(p3, p3.yzx + 33.33);
  return fract((p3.x + p3.y) * p3.z);
}
float fiHash1(float n) { return fiHash(vec2(n, n * 0.618 + 3.7)); }
float fiNoise(vec2 p) {
  vec2 i = floor(p), f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(mix(fiHash(i), fiHash(i + vec2(1.0, 0.0)), u.x),
             mix(fiHash(i + vec2(0.0, 1.0)), fiHash(i + vec2(1.0, 1.0)), u.x), u.y);
}
float fiFbm(vec2 p) {
  float s = 0.0, a = 0.5;
  for (int i = 0; i < 4; i++) { s += a * fiNoise(p); p = p * 2.03 + 17.1; a *= 0.5; }
  return s / 0.9375;
}
// box antialiasato: 1 dentro [a,b], larghezza del filtro w
float fiBox(float x, float a, float b, float w) {
  return clamp((x - a) / w + 0.5, 0.0, 1.0) * clamp((b - x) / w + 0.5, 0.0, 1.0);
}
float fiRect(vec2 p, vec2 a, vec2 b, vec2 w) { return fiBox(p.x, a.x, b.x, w.x) * fiBox(p.y, a.y, b.y, w.y); }
vec3 fiLin(vec3 c) { return pow(c, vec3(2.2)); }
`;

export const ATMO_PARS = /* glsl */`
uniform vec3 uSunDir;
uniform vec3 uZenith;
uniform vec3 uHorizon;
uniform vec3 uSunGlow;
uniform vec3 uHorAway;
uniform float uFogDensity;
uniform float uFogFalloff;
uniform float uTime;

vec3 fiFogColor(vec3 dir) {
  float sd = max(dot(dir, uSunDir), 0.0);
  // orizzonte caldo verso il sole, più freddo e chiaro dalla parte opposta (sera)
  float side = dot(normalize(dir.xz + vec2(1e-4)), normalize(uSunDir.xz + vec2(1e-4)));
  vec3 hor = mix(uHorAway, uHorizon, smoothstep(-0.8, 0.9, side));
  return mix(hor, uSunGlow, min(1.0, pow(sd, 12.0) * 0.7 + pow(sd, 3.0) * 0.12));
}
vec3 fiSkyColor(vec3 dir) {
  vec3 hor = fiFogColor(dir);
  float hy = max(dir.y, 0.0);
  vec3 col = mix(hor, uZenith, pow(hy, 0.5));
  if (dir.y < 0.0) col = mix(hor, uHorizon * 0.9, smoothstep(0.0, -0.25, dir.y));
  return col;
}
// nebbia esponenziale con decadimento in quota (integrale analitico lungo il raggio)
float fiFogAmount(vec3 wp) {
  vec3 rel = wp - cameraPosition;
  float d = length(rel);
  vec3 rd = rel / max(d, 1e-3);
  float b = uFogFalloff;
  float h0 = max(cameraPosition.y + 20.0, 0.0);
  float ry = rd.y;
  float f = abs(ry * d * b) < 1e-3 ? exp(-h0 * b) * d : exp(-h0 * b) * (1.0 - exp(-d * ry * b)) / (ry * b);
  return clamp(1.0 - exp(-uFogDensity * f), 0.0, 1.0);
}
vec3 fiAerial(vec3 col, vec3 wp) {
  vec3 rd = normalize(wp - cameraPosition);
  return mix(col, fiFogColor(rd), fiFogAmount(wp));
}
`;

// tessuto urbano "lontano" usato oltre il bordo dell'area e per sfumare il bordo
export const CARPET = /* glsl */`
// città: isolati con tetti in cotto e strade, solo a ridosso del bordo dell'area
vec3 fiCity(vec2 xz, float fwp) {
  vec2 warp = vec2(fiNoise(xz / 70.0), fiNoise(xz / 70.0 + 7.3)) * 30.0;
  vec2 q = (xz + warp) / 34.0;
  vec2 cell = floor(q);
  float h = fiHash(cell);
  vec2 f = fract(q);
  float wq = max(fwp / 34.0 * 1.5, 0.08);
  float street = 1.0 - fiBox(f.x, 0.10, 0.90, wq) * fiBox(f.y, 0.10, 0.90, wq);
  vec3 roof = mix(fiLin(vec3(0.58, 0.49, 0.43)), fiLin(vec3(0.54, 0.51, 0.47)), h * 0.6);
  roof *= 0.9 + 0.2 * fiNoise(xz / 7.0) * (1.0 - smoothstep(1.0, 4.0, fwp));
  vec3 road = fiLin(vec3(0.50, 0.48, 0.45));
  vec3 city = mix(roof, road, street * 0.55 * (1.0 - smoothstep(6.0, 20.0, fwp)));
  return mix(city, mix(roof, road, 0.2), smoothstep(6.0, 20.0, fwp));
}
// colline toscane: oliveti grigio-verdi, boschi più scuri, qualche campo chiaro; dettagli
// tolti con la distanza (fwp = impronta del pixel in metri)
vec3 fiHills(vec2 xz, float fwp) {
  float big = fiFbm(xz / 1400.0);
  float mid = fiFbm(xz / 380.0 + 3.1);
  vec3 olive = fiLin(vec3(0.50, 0.52, 0.42));
  vec3 wood = fiLin(vec3(0.33, 0.38, 0.27));
  vec3 field = fiLin(vec3(0.62, 0.58, 0.45));
  vec3 c = mix(olive, wood, smoothstep(0.45, 0.7, big));
  float fieldM = smoothstep(0.62, 0.72, mid) * (1.0 - smoothstep(0.55, 0.7, big));
  c = mix(c, field, fieldM * 0.7);
  float fine = 1.0 - smoothstep(3.0, 12.0, fwp);
  c *= 1.0 + (fiNoise(xz / 23.0) - 0.5) * 0.18 * fine;
  return c;
}
vec3 fiCarpet(vec2 xz, float distOut, float fwp) {
  float urban = 1.0 - smoothstep(60.0, 340.0, distOut + 120.0 * (fiFbm(xz / 500.0) - 0.5));
  vec3 hl = fiHills(xz, fwp);
  // periferia: un velo di tetti radi tra città e colline, senza bordi netti
  float sub = (1.0 - smoothstep(200.0, 650.0, distOut)) * smoothstep(0.45, 0.7, fiNoise(xz / 90.0));
  hl = mix(hl, fiLin(vec3(0.57, 0.53, 0.48)), 0.25 * sub);
  return mix(hl, fiCity(xz, fwp), urban);
}
`;

// sostituisce lights_fragment_begin per attenuare l'ombra dinamica per materiale
export function patchLightsBegin(chunk) {
  let c = chunk;
  c = c.replace(/getSunShadow\( sunShadowMap\[ i \], sunLightShadow, UNROLLED_LOOP_INDEX \)/g,
    'fiShade( getSunShadow( sunShadowMap[ i ], sunLightShadow, UNROLLED_LOOP_INDEX ) )');
  c = c.replace(/getShadow\( directionalShadowMap\[ i \],([^;]*?)vDirectionalShadowCoord\[ i \] \)/g,
    (m) => `fiShade( ${m} )`);
  return c;
}

export const SHADE_PARS = /* glsl */`
uniform float uShadowK;
float fiShade(float s) { return mix(1.0, s, uShadowK); }
// bump in screen-space (Mikkelsen, sigma non normalizzati: scala fisica in metri)
vec3 fiBumpNormal(vec3 surfPos, vec3 n, float h) {
  vec3 sx = dFdx(surfPos), sy = dFdy(surfPos);
  vec3 r1 = cross(sy, n), r2 = cross(n, sx);
  float det = dot(sx, r1);
  vec2 dh = vec2(dFdx(h), dFdy(h));
  vec3 g = sign(det) * (dh.x * r1 + dh.y * r2);
  vec3 nn = abs(det) * n - g;
  float l = length(nn);
  return l > 1e-12 ? nn / l : n;
}
`;
