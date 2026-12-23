// Facciata fiorentina procedurale, guidata da uv (metri) e attr (stile, seed, altezza, piani).
// Tutto è antialiasato analiticamente con l'impronta del pixel (fw, in metri per pixel) e il
// dettaglio sfuma verso un colore medio con la distanza, per non sfarfallare da lontano.
// Restituisce l'albedo lineare; scrive fiRough, fiBump (rilievo in metri), fiGlass.

export const FACADE = /* glsl */`
float fiRough;
float fiBump;
float fiGlass;

vec3 fiPlaster(float s) {
  // intonaci: ocra, crema, giallo paglia, grigio caldo, rosa antico, avorio, siena chiara, sabbia
  float k = floor(s * 8.0);
  vec3 c = vec3(0.84, 0.66, 0.40);
  if (k == 1.0) c = vec3(0.90, 0.83, 0.68);
  else if (k == 2.0) c = vec3(0.91, 0.79, 0.52);
  else if (k == 3.0) c = vec3(0.77, 0.73, 0.66);
  else if (k == 4.0) c = vec3(0.87, 0.71, 0.60);
  else if (k == 5.0) c = vec3(0.92, 0.88, 0.78);
  else if (k == 6.0) c = vec3(0.81, 0.61, 0.43);
  else if (k == 7.0) c = vec3(0.86, 0.78, 0.62);
  return fiLin(c);
}
vec3 fiShutter(float s) {
  float k = floor(s * 4.0);
  vec3 c = vec3(0.20, 0.30, 0.21);            // verde persiana
  if (k == 1.0) c = vec3(0.30, 0.38, 0.30);    // verde salvia
  else if (k == 2.0) c = vec3(0.36, 0.25, 0.16); // marrone
  else if (k == 3.0) c = vec3(0.26, 0.34, 0.26);
  return fiLin(c);
}
const vec3 FI_SERENA = vec3(0.30, 0.30, 0.28);   // pietra serena (lineare)
const vec3 FI_FORTE = vec3(0.40, 0.31, 0.20);    // pietra forte

// muratura a corsi: restituisce (giunto 0/1, tinta del concio, v locale nel concio)
vec3 fiAshlar(vec2 uv, float rh, float lenA, float lenB, float jw, vec2 fw, float seed) {
  float row = floor(uv.y / rh);
  float bl = mix(lenA, lenB, fiHash(vec2(row, seed)));
  float off = fiHash(vec2(row + 7.0, seed)) * bl;
  float bx = floor((uv.x + off) / bl);
  float fu = fract((uv.x + off) / bl) * bl;
  float fv = fract(uv.y / rh) * rh;
  float j = 1.0 - fiBox(fu, jw, bl - jw, fw.x) * fiBox(fv, jw, rh - jw, fw.y);
  return vec3(j, fiHash(vec2(bx, row + seed * 3.1)), fv / rh);
}

// finestra con cornice: p locale (x centrato, y dal davanzale), ritorna maschere
// x: apertura, y: cornice, z: davanzale
vec3 fiWindowMasks(vec2 p, float ww, float wh, float fr, vec2 w, bool arch) {
  float open = fiRect(p, vec2(-ww * 0.5, 0.0), vec2(ww * 0.5, wh), w);
  float outer = fiRect(p, vec2(-ww * 0.5 - fr, -fr * 0.5), vec2(ww * 0.5 + fr, wh + fr), w);
  if (arch) {
    float r = ww * 0.5;
    float yb = wh - r;
    float inA = p.y > yb ? 1.0 - smoothstep(r - w.x, r + w.x, length(vec2(p.x, p.y - yb))) : 1.0;
    float inB = p.y > yb ? 1.0 - smoothstep(r + fr - w.x, r + fr + w.x, length(vec2(p.x, p.y - yb))) : 1.0;
    open = fiRect(p, vec2(-ww * 0.5, 0.0), vec2(ww * 0.5, wh + 1.0), w) * inA;
    outer = fiRect(p, vec2(-ww * 0.5 - fr, -fr * 0.5), vec2(ww * 0.5 + fr, wh + fr + 1.0), w) * inB;
  }
  float sill = fiRect(p, vec2(-ww * 0.5 - fr - 0.08, -0.17), vec2(ww * 0.5 + fr + 0.08, -0.03), w);
  return vec3(open, max(outer - open, 0.0), sill);
}

vec3 fiGlassColor(vec2 p, float wh, float r) {
  // vetro scuro con riflesso verticale e talvolta una tenda chiara
  vec3 g = fiLin(vec3(0.10, 0.11, 0.12)) + fiLin(vec3(0.20, 0.22, 0.25)) * smoothstep(0.0, wh, p.y) * 0.5;
  if (r > 0.6) g = mix(g, fiLin(vec3(0.62, 0.58, 0.50)), 0.35);
  return g;
}

// versione lontana (nessun dettaglio): solo il colore medio del fronte
vec3 fiFacadeFar(float style, vec2 uv, float y, float H, float gH, float sA, float sB, float sD, float seed) {
  vec3 c;
  if (style > 6.5 && style < 7.5) {
    c = fiPlaster(sA) * (0.90 + 0.12 * sD) * (0.86 + 0.2 * fiNoise(uv * 0.18 + seed)) * 0.95;
  } else if (style < 0.5 || style > 6.5) {
    vec3 base = fiPlaster(sA) * (0.94 + 0.12 * sD) * (0.88 + 0.2 * fiNoise(uv * 0.18 + seed));
    base *= mix(0.80, 1.0, smoothstep(0.0, 1.6, y));
    c = mix(base, mix(fiLin(vec3(0.16)), fiShutter(sB), 0.45), 0.17);
    if (y < gH) c = mix(c, fiLin(vec3(0.14, 0.13, 0.12)), 0.3);
  } else if (style < 1.5) c = FI_FORTE * (0.88 + 0.25 * sA) * 0.86;
  else if (style < 2.5) c = (sB < 0.5 ? fiLin(vec3(0.66, 0.42, 0.30)) * (0.9 + 0.2 * sA) : FI_FORTE * (0.95 + 0.2 * sA)) * 0.95;
  else if (style < 3.5) c = mix(fiLin(vec3(0.90, 0.88, 0.82)), fiLin(vec3(0.30, 0.38, 0.33)), 0.2);
  else if (style < 4.5) c = FI_FORTE * (0.8 + 0.2 * sA) * 0.95;
  else if (style < 5.5) c = fiLin(vec3(0.66, 0.59, 0.48)) * (0.9 + 0.15 * sA) * 0.85;
  else c = mix(fiLin(vec3(0.80, 0.77, 0.70)) * (0.9 + 0.15 * sA), fiLin(vec3(0.14, 0.17, 0.2)), 0.35);
  return c;
}

vec3 fiFacadeNear(vec2 uv, vec4 at, vec2 seg, vec2 fw, float topL) {
  float style = floor(at.x + 0.5);
  float seed = at.y;
  float H = max(at.z, 1.0);
  float F = max(at.w, 1.0);
  float sA = fiHash1(seed * 0.137 + 0.11), sB = fiHash1(seed * 0.731 + 0.37);
  float sC = fiHash1(seed * 1.37 + 0.71), sD = fiHash1(seed * 2.17 + 0.13);
  float fwm = max(fw.x, fw.y);
  vec2 w = max(fw * 1.2, vec2(0.004));
  float dMid = 1.0 - smoothstep(0.16, 0.6, fwm);   // finestre, porte
  float dFine = 1.0 - smoothstep(0.025, 0.09, fwm); // lamelle, giunti, crepe
  float y = uv.y;
  float L = max(seg.y - seg.x, 0.0);
  float xs = uv.x - seg.x;          // metri dall'inizio del fronte
  float tTop = topL - y;            // metri sotto la gronda (locale)

  fiRough = 0.88; fiBump = 0.0; fiGlass = 0.0;

  vec3 col = vec3(0.5); vec3 avg = vec3(0.5);

  // ------------------------------------------------ piani e colonne (comuni)
  float gH = F >= 2.0 ? clamp(H / F * 1.3, 3.8, 6.2) : H;
  if (H < 8.0) gH = min(gH, H * 0.62);
  float nUp = F - 1.0;
  float fh = nUp > 0.0 ? (H - gH - 0.7) / nUp : 3.5;
  if (nUp > 0.0 && fh < 2.75) { nUp = max(0.0, floor((H - gH - 0.7) / 2.9)); fh = nUp > 0.0 ? (H - gH - 0.7) / nUp : 3.5; }
  float fi = floor((y - gH) / fh);
  float fy = y - gH - fi * fh;
  bool upper = y > gH && fi < nUp;
  upper = upper && (topL - (gH + (fi + 1.0) * fh)) > -0.4; // il piano entra sotto la gronda locale

  float sp = mix(3.1, 4.3, sA);
  float nCol = floor((L - 1.2) / sp);
  float x0 = seg.x + 0.5 * (L - nCol * sp);
  float ci = floor((uv.x - x0) / sp);
  float fx = uv.x - x0 - (ci + 0.5) * sp;
  bool colOk = nCol >= 1.0 && ci >= 0.0 && ci < nCol;
  float wr = fiHash(vec2(ci * 1.7 + seed, fi + 11.0));
  float wr2 = fiHash(vec2(ci + 31.0, fi * 2.3 + seed));

  if (style > 6.5 && style < 7.5) {
    // ================================================ 7 party: fianco cieco intonacato
    vec3 base = fiPlaster(sA) * (0.90 + 0.12 * sD);
    float stain = fiFbm(uv * vec2(0.18, 0.3) + seed);
    base *= 0.84 + 0.24 * stain;
    // colature sotto la gronda e qualche rappezzo d'intonaco
    base *= 1.0 - 0.12 * smoothstep(0.0, 6.0, max(tTop, 0.0)) * (1.0 - smoothstep(6.0, 14.0, tTop)) * fiNoise(vec2(uv.x * 1.3, 0.0));
    float patchm = step(0.72, fiNoise(floor(uv * vec2(0.5, 0.7)) + seed * 3.1));
    base = mix(base, base * vec3(1.06, 1.04, 1.0), patchm * 0.6);
    col = base * (1.0 + (fiNoise(uv * 11.0) - 0.5) * 0.08 * dFine);
    avg = base;
    fiRough = 0.92;
  } else if (style < 0.5 || style > 7.5) {
    // ================================================ 0 intonaco
    vec3 base = fiPlaster(sA) * (0.94 + 0.12 * sD);
    float stain = fiFbm(uv * vec2(0.22, 0.35) + seed);
    base *= 0.86 + 0.22 * stain;
    base *= mix(0.80, 1.0, smoothstep(0.0, 1.6, y)); // umidità di risalita
    col = base * (1.0 + (fiNoise(uv * 11.0) - 0.5) * 0.08 * dFine);
    avg = base;
    vec3 shut = fiShutter(sB);
    // bugnato a intonaco al piano terra (alcuni edifici)
    if (y < gH && sC > 0.62) {
      float lr = fract(y / 0.48);
      float line = 1.0 - fiBox(lr * 0.48, 0.025, 0.455, w.y);
      col *= 1.0 - 0.28 * line * dFine;
      fiBump -= 0.006 * line;
    }
    // zoccolo in pietra
    float zH = mix(0.45, 0.9, sB);
    float zoc = 1.0 - smoothstep(zH - w.y, zH + w.y, y);
    vec3 zc = mix(FI_SERENA, FI_FORTE, step(0.5, sC)) * (0.9 + 0.2 * fiNoise(uv * 3.0));
    col = mix(col, zc, zoc); avg = mix(avg, zc, zoc);
    fiBump += 0.04 * zoc;
    // cantonali
    if (sC > 0.45) {
      float qw = mod(floor(y / 0.42), 2.0) < 0.5 ? 0.75 : 0.48;
      float q = 1.0 - fiBox(xs, qw, L - qw, w.x);
      q *= step(zH, y) * step(y, H - 0.6);
      float qj = 1.0 - fiBox(fract(y / 0.42) * 0.42, 0.02, 0.40, w.y);
      vec3 qc = FI_SERENA * (1.05 - 0.4 * qj * dFine);
      col = mix(col, qc, q * 0.9); avg = mix(avg, qc, q * 0.5);
      fiBump += 0.03 * q;
    }
    // marcapiano sopra il piano terra
    if (F >= 2.0) {
      float mp = fiBox(y, gH - 0.1, gH + 0.16, w.y);
      float msh = fiBox(y, gH - 0.34, gH - 0.1, w.y);
      col = mix(col, FI_SERENA * 1.15, mp); col *= 1.0 - 0.25 * msh * dMid;
      avg = mix(avg, FI_SERENA * 1.15, mp * 0.7);
      fiBump += 0.08 * mp;
    }
    // finestre ai piani superiori
    if (upper && colOk) {
      float ww = mix(1.05, 1.35, sB), wh = min(fh * 0.58, mix(1.9, 2.4, sC));
      if (fi == nUp - 1.0 && nUp >= 3.0) wh *= 0.72; // mezzanino
      float sill = mix(0.85, 1.0, sD);
      vec2 p = vec2(fx, fy - sill);
      bool arch = sD > 0.82 && fi == 0.0;
      vec3 m = fiWindowMasks(p, ww, wh, 0.13, w, arch);
      vec3 frameC = mix(FI_SERENA * 1.25, base * 1.12, step(0.55, sA));
      vec3 c = col;
      c = mix(c, frameC, m.y); c = mix(c, FI_SERENA * 1.3, m.z);
      c *= 1.0 - 0.3 * fiBox(p.y, -0.38, -0.17, w.y) * fiBox(p.x, -ww * 0.5 - 0.2, ww * 0.5 + 0.2, w.x); // ombra del davanzale
      // stato: chiusa / mezza / aperta
      vec3 inside;
      float slat = 0.5 + 0.5 * sin(p.y * 6.2832 / 0.075);
      vec3 shC = shut * (0.82 + 0.3 * slat * dFine + 0.15 * (fiHash(vec2(ci, fi + seed)) - 0.5));
      float gap = 1.0 - fiBox(p.x, -0.025, 0.025, w.x) * 0.6;
      if (wr < 0.40) { inside = shC * mix(1.0, gap, dFine); fiRough = mix(fiRough, 0.6, m.x); }
      else {
        vec3 gl = fiGlassColor(p, wh, wr2);
        float mull = max(fiBox(p.x, -0.03, 0.03, w.x), fiBox(p.y, wh * 0.62 - 0.03, wh * 0.62 + 0.03, w.y));
        gl = mix(gl, fiLin(vec3(0.78, 0.75, 0.68)), mull * dFine * 0.8);
        if (wr < 0.52) { inside = p.x < 0.0 ? shC : gl; }
        else inside = gl;
        float isGlass = (wr < 0.52 ? step(0.0, p.x) : 1.0) * (1.0 - mull);
        fiGlass = m.x * isGlass;
        // ante aperte accostate al muro
        float leafL = fiRect(p, vec2(-ww * 1.0 - 0.13, 0.0), vec2(-ww * 0.5 - 0.13, wh), w);
        float leafR = fiRect(p, vec2(ww * 0.5 + 0.13, 0.0), vec2(ww * 1.0 + 0.13, wh), w);
        float leaf = (wr < 0.52 ? leafR : leafL + leafR) * step(0.15, sp - ww * 2.0 - 0.3);
        c = mix(c, shC * 0.92, leaf);
        fiBump += 0.03 * leaf;
      }
      // profondità della strombatura
      float ao = mix(0.55, 1.0, smoothstep(0.0, 0.28, wh - p.y)) * mix(0.75, 1.0, smoothstep(0.0, 0.12, ww * 0.5 - abs(p.x)));
      c = mix(c, inside * ao, m.x);
      fiBump += -0.16 * m.x + 0.04 * m.y + 0.09 * m.z;
      // colatura sotto la finestra
      c *= 1.0 - 0.07 * fiBox(p.x, -ww * 0.4, ww * 0.4, w.x) * fiBox(p.y, -fh * 0.5, -0.2, w.y) * fiNoise(vec2(uv.x * 4.0, y * 0.5));
      col = mix(col, c, dMid);
      float cover = (ww * wh) / (sp * fh);
      avg = mix(avg, mix(fiLin(vec3(0.16)), shut, 0.45), cover * 0.9);
    }
    // piano terra: porte e botteghe
    if (y < gH && colOk) {
      float tr = fiHash(vec2(ci * 3.1 + seed, 5.0));
      float dw = tr < 0.55 ? mix(2.1, 2.8, sB) : mix(1.5, 1.9, sB);
      float dh = min(gH - 1.0, tr < 0.55 ? mix(2.8, 3.4, sC) : mix(2.6, 3.2, sC));
      bool arched = tr > 0.55 && sD > 0.5;
      vec2 p = vec2(fx, y);
      vec3 m = fiWindowMasks(p, dw, dh, 0.16, w, arched);
      vec3 c = col;
      c = mix(c, FI_SERENA * 1.2, m.y);
      vec3 inside;
      if (tr < 0.55) {
        // bottega: vetrina con telaio scuro, o serranda abbassata
        float frame = 1.0 - fiRect(p, vec2(-dw * 0.5 + 0.12, 0.35), vec2(dw * 0.5 - 0.12, dh - 0.12), w);
        frame = max(frame, fiBox(p.x, -0.03, 0.03, w.x) * step(0.35, p.y));
        vec3 gl = fiGlassColor(p, dh, 0.0) * 0.9 + fiLin(vec3(0.20, 0.17, 0.12)) * 0.25 * fiNoise(vec2(fx * 2.0, y * 1.3));
        vec3 fc = mix(fiLin(vec3(0.12, 0.16, 0.13)), fiLin(vec3(0.10)), step(0.5, sA));
        if (tr < 0.14) {
          float ln = 0.5 + 0.5 * sin(p.y * 6.2832 / 0.1);
          inside = fiLin(vec3(0.52, 0.53, 0.52)) * (0.85 + 0.15 * ln * dFine);
          fiRough = mix(fiRough, 0.45, m.x);
        } else {
          inside = mix(gl, fc, frame);
          fiGlass = m.x * (1.0 - frame);
        }
      } else {
        // portone in legno a riquadri
        float px = fract((p.x + dw * 0.5) / (dw * 0.5)), py = fract(p.y / (dh / 3.0));
        float panel = fiBox(px, 0.12, 0.88, w.x / dw * 2.0) * fiBox(py, 0.1, 0.9, w.y / dh * 3.0);
        vec3 wood = fiLin(vec3(0.34, 0.22, 0.13)) * (0.8 + 0.2 * fiNoise(vec2(p.x * 30.0, p.y * 2.0)) * dFine);
        inside = wood * (1.0 - 0.18 * (1.0 - panel) * dFine);
        fiBump += -0.03 * (1.0 - panel) * m.x;
      }
      float ao = mix(0.6, 1.0, smoothstep(0.0, 0.3, dh - p.y));
      c = mix(c, inside * ao, m.x);
      fiBump += -0.22 * m.x + 0.05 * m.y;
      col = mix(col, c, dMid);
      avg = mix(avg, fiLin(vec3(0.14, 0.13, 0.12)), (dw * dh) / (sp * gH) * 0.85);
    }
    // gronda: cornice e ombra profonda sotto lo sporto
    float corn = fiBox(tTop, 0.55, 0.85, w.y);
    col = mix(col, base * 1.08, corn * 0.7);
    fiBump += 0.12 * corn;
  } else if (style < 1.5) {
    // ================================================ 1 pietra / bugnato
    vec3 base = FI_FORTE * (0.88 + 0.25 * sA) * vec3(1.0, 0.98 + 0.04 * sB, 0.95);
    bool rust = y < gH || sC > 0.65;
    float rh = rust ? mix(0.55, 0.7, sB) : mix(0.38, 0.46, sB);
    vec3 a = fiAshlar(uv, rh, rust ? 1.0 : 0.8, rust ? 1.9 : 1.4, rust ? 0.05 : 0.018, w, seed);
    float tint = 0.85 + 0.3 * a.y;
    col = base * mix(1.0, tint, dFine * 0.8 + 0.2);
    float pillow = rust ? (0.92 + 0.16 * smoothstep(0.0, 1.0, a.z)) : 1.0;
    col *= mix(1.0, pillow, dFine);
    col *= 1.0 - 0.45 * a.x * dFine;
    fiBump += rust ? (0.07 * (1.0 - a.x) * (0.6 + 0.4 * sin(a.z * 3.14159))) : -0.01 * a.x;
    col *= 0.88 + 0.2 * fiFbm(uv * 0.25 + seed);
    avg = base * 0.92;
    fiRough = 0.8;
    // finestre ad arco con ghiera
    if (upper && colOk) {
      float ww = mix(1.3, 1.6, sB), wh = min(fh * 0.62, 2.7);
      float sill = 0.95;
      vec2 p = vec2(fx, fy - sill);
      vec3 m = fiWindowMasks(p, ww, wh, 0.22, w, true);
      vec3 gl = fiGlassColor(p, wh, wr2);
      float col2 = fiBox(p.x, -0.05, 0.05, w.x) * step(p.y, wh - ww * 0.5); // colonnina della bifora
      gl = mix(gl, FI_SERENA * 1.3, col2 * dFine);
      fiGlass = m.x * (1.0 - col2);
      vec3 c = mix(col, FI_FORTE * 1.25, m.y);
      c = mix(c, FI_FORTE * 1.3, m.z);
      float ao = mix(0.55, 1.0, smoothstep(0.0, 0.35, wh - p.y));
      c = mix(c, gl * ao, m.x);
      fiBump += -0.25 * m.x + 0.05 * m.y + 0.08 * m.z;
      col = mix(col, c, dMid);
      avg = mix(avg, fiLin(vec3(0.15)), (ww * wh) / (sp * fh) * 0.9);
    }
    if (y < gH && colOk) {
      float tr = fiHash(vec2(ci * 3.1 + seed, 5.0));
      vec2 p = vec2(fx, y);
      vec3 m; vec3 inside;
      if (tr < 0.35) { // portale ad arco
        float dw = 2.6, dh = min(gH - 0.8, 4.2);
        m = fiWindowMasks(p, dw, dh, 0.3, w, true);
        inside = fiLin(vec3(0.30, 0.20, 0.12)) * (0.8 + 0.2 * fiNoise(vec2(p.x * 25.0, p.y)));
      } else { // finestra inginocchiata con inferriata
        float ww = 1.1, wh = 1.5;
        p.y -= 1.6;
        m = fiWindowMasks(p, ww, wh, 0.2, w, false);
        float bars = max(fiBox(fract(p.x / 0.18 + 0.5), 0.45, 0.55, w.x / 0.18), fiBox(fract(p.y / 0.3), 0.45, 0.55, w.y / 0.3));
        inside = mix(fiGlassColor(p, wh, 0.0), fiLin(vec3(0.05)), bars * dFine);
      }
      vec3 c = mix(col, FI_FORTE * 1.25, m.y + m.z);
      c = mix(c, inside * 0.85, m.x);
      fiBump += -0.25 * m.x + 0.06 * m.y;
      col = mix(col, c, dMid);
    }
    // cornicione rinascimentale
    float cor = fiBox(tTop, 0.0, 1.5, w.y);
    col = mix(col, FI_FORTE * 1.2 * (0.9 + 0.2 * step(0.5, fract(uv.x / 0.55))), cor * 0.8 * mix(0.6, 1.0, dFine));
    fiBump += 0.2 * cor;
  } else if (style < 2.5) {
    // ================================================ 2 chiesa
    bool brick = sB < 0.5;
    vec3 base;
    if (brick) {
      base = fiLin(vec3(0.66, 0.42, 0.30)) * (0.9 + 0.2 * sA);
      vec3 a = fiAshlar(uv, 0.085, 0.26, 0.30, 0.012, w, seed);
      col = base * (0.85 + 0.3 * a.y * dFine) * (1.0 - 0.3 * a.x * dFine);
    } else {
      base = FI_FORTE * (0.95 + 0.2 * sA);
      vec3 a = fiAshlar(uv, 0.3, 0.35, 0.9, 0.025, w, seed);
      col = base * (0.8 + 0.4 * a.y * dFine + 0.2 * (1.0 - dFine)) * (1.0 - 0.35 * a.x * dFine);
    }
    col *= 0.85 + 0.25 * fiFbm(uv * 0.15 + seed);
    avg = base * 0.95;
    fiRough = 0.9;
    // lesene
    float lp = 6.5;
    float lx = mod(xs + lp * 0.5, lp);
    float les = fiBox(lx, lp * 0.5 - 0.45, lp * 0.5 + 0.45, w.x) * step(xs, L - 0.5) * step(0.5, xs);
    vec3 lc = mix(col, FI_SERENA * 1.4, 0.55);
    col = mix(col, lc, les); avg = mix(avg, lc, les * 0.5);
    fiBump += 0.12 * les;
    // finestre alte e strette ad arco tra le lesene
    if (H > 10.0 && L > 4.0) {
      float cx = mod(xs, lp) - lp * 0.5;
      float wy0 = H * 0.45, wh = min(5.0, H * 0.3);
      vec2 p = vec2(cx, y - wy0);
      vec3 m = fiWindowMasks(p, 1.1, wh, 0.18, w, true);
      m *= step(1.0, xs) * step(xs, L - 1.0);
      vec3 gl = fiLin(vec3(0.12, 0.11, 0.10)) + fiLin(vec3(0.25, 0.22, 0.15)) * 0.3 * fiNoise(p * 4.0);
      vec3 c = mix(col, FI_SERENA * 1.3, m.y);
      c = mix(c, gl, m.x);
      fiGlass = m.x * 0.6;
      fiBump += -0.3 * m.x + 0.05 * m.y;
      col = mix(col, c, dMid);
    }
    // facciata corta: oculo e portale centrati
    if (L > 9.0 && L < 46.0) {
      float cx = xs - L * 0.5;
      float rr = clamp(L * 0.07, 1.2, 2.6);
      float d = length(vec2(cx, y - H * 0.72));
      float ring = fiBox(d, rr, rr + 0.45, w.x);
      float inner = 1.0 - smoothstep(rr - w.x, rr + w.x, d);
      float spokes = fiBox(abs(sin(atan(y - H * 0.72, cx) * 6.0)), 0.0, 0.18, 0.05) * step(0.35, d / rr);
      vec3 c = mix(col, FI_SERENA * 1.5, ring);
      c = mix(c, mix(fiLin(vec3(0.10, 0.10, 0.12)), FI_SERENA, spokes * dFine), inner);
      fiGlass = max(fiGlass, inner * 0.5);
      fiBump += 0.08 * ring - 0.2 * inner;
      vec2 p = vec2(cx, y);
      vec3 m = fiWindowMasks(p, 2.8, min(5.2, H * 0.3), 0.4, w, true);
      c = mix(c, FI_SERENA * 1.35, m.y);
      c = mix(c, fiLin(vec3(0.28, 0.18, 0.10)), m.x);
      fiBump += -0.3 * m.x + 0.1 * m.y;
      col = mix(col, c, dMid);
    }
    float cor = fiBox(tTop, 0.0, 0.7, w.y);
    col = mix(col, col * 0.75, cor);
  } else if (style < 3.5) {
    // ================================================ 3 marmo policromo
    vec3 white = fiLin(vec3(0.90, 0.88, 0.82));
    vec3 green = fiLin(vec3(0.30, 0.38, 0.33));
    vec3 pink = fiLin(vec3(0.86, 0.75, 0.71));
    float P = L > 3.0 ? L / max(1.0, floor(L / 5.5 + 0.5)) : 5.5;
    float px = mod(xs, P);
    float band = mix(3.6, 4.6, sC);
    float by = mod(y, band);
    float bi = floor(y / band);
    float pi = floor(xs / P);
    // venature
    float vein = fiFbm(uv * vec2(1.5, 0.6) + seed) ;
    col = white * (0.93 + 0.1 * vein);
    // lesene verdi e bianche
    float pil = 1.0 - fiBox(px, 0.55, P - 0.55, w.x);
    float pilStripe = fiBox(fract(y / 0.9), 0.0, 0.5, w.y / 0.9);
    col = mix(col, mix(white, green, pilStripe * 0.85), pil * dMid + pil * (1.0 - dMid) * 0.4);
    // fasce orizzontali
    float hb = fiBox(by, 0.0, 0.22, w.y);
    col = mix(col, green, hb);
    // riquadri: cornice verde, interno bianco o rosa
    vec2 q = vec2(px, by);
    float fr = fiRect(q, vec2(0.95, 0.55), vec2(P - 0.95, band - 0.35), w) - fiRect(q, vec2(1.08, 0.68), vec2(P - 1.08, band - 0.48), w);
    float inner = fiRect(q, vec2(1.35, 0.95), vec2(P - 1.35, band - 0.75), w);
    bool pk = mod(pi + bi * 2.0, 3.0) < 0.5 && sB > 0.45 && bi > 0.5;
    col = mix(col, green, max(fr, 0.0) * dMid);
    if (pk) col = mix(col, pink * (0.95 + 0.08 * vein), inner * dMid);
    else col = mix(col, white * 1.03, inner * dMid * 0.5);
    avg = mix(white, green, 0.2);
    if (pk) avg = mix(avg, pink, 0.12);
    fiBump += 0.06 * pil + 0.05 * hb + 0.02 * max(fr, 0.0);
    // bifore gotiche ogni due riquadri a media altezza
    if (H > 14.0 && mod(pi, 2.0) < 0.5 && L > 8.0) {
      vec2 p = vec2(px - P * 0.5, y - H * 0.48);
      float wh = min(6.0, H * 0.22);
      vec3 m = fiWindowMasks(p, 1.6, wh, 0.3, w, true);
      vec3 c = mix(col, white * 1.05, m.y);
      float colo = fiBox(p.x, -0.06, 0.06, w.x);
      c = mix(c, mix(fiLin(vec3(0.10, 0.11, 0.13)), white, colo), m.x);
      fiGlass = m.x * (1.0 - colo) * 0.7;
      fiBump += -0.3 * m.x + 0.06 * m.y;
      col = mix(col, c, dMid);
    }
    // zoccolo
    float zoc = 1.0 - smoothstep(1.2 - w.y, 1.2 + w.y, y);
    col = mix(col, mix(green, white, step(0.5, fract(xs / 1.2))) * 0.9, zoc * dMid);
    col *= 1.0 - 0.15 * (1.0 - smoothstep(0.0, 2.5, y)) * fiNoise(uv * 0.8);
    fiRough = 0.42;
    float cor = fiBox(tTop, 0.0, 0.9, w.y);
    col = mix(col, white * 0.95, cor);
    fiBump += 0.12 * cor;
  } else if (style < 4.5) {
    // ================================================ 4 torre
    vec3 base = FI_FORTE * (0.8 + 0.2 * sA);
    vec3 a = fiAshlar(uv, mix(0.42, 0.55, sB), 0.6, 1.4, 0.03, w, seed);
    col = base * (0.78 + 0.4 * a.y * dFine + 0.2 * (1.0 - dFine)) * (1.0 - 0.4 * a.x * dFine);
    col *= 0.85 + 0.25 * fiFbm(uv * vec2(0.2, 0.1) + seed);
    avg = base * 0.95;
    fiBump += 0.03 * (1.0 - a.x);
    fiRough = 0.92;
    // buche pontaie
    vec2 bp = vec2(fract(uv.x / 1.7), fract(y / 1.25));
    float hole = fiRect(bp, vec2(0.45, 0.45), vec2(0.55, 0.58), w / vec2(1.7, 1.25)) * step(0.55, fiHash(floor(vec2(uv.x / 1.7, y / 1.25)) + seed));
    col *= 1.0 - 0.7 * hole * dFine;
    // finestrelle sparse
    float row = floor(y / 6.0);
    float n = max(1.0, floor(L / 5.0));
    float cw = L / n;
    float cx = mod(xs, cw) - cw * 0.5;
    if (row >= 1.0 && y < H - 3.0) {
      vec2 p = vec2(cx, y - row * 6.0 - 1.2);
      bool show = fiHash(vec2(floor(xs / cw), row + seed)) > 0.35;
      vec3 m = fiWindowMasks(p, 0.7, 1.4, 0.16, w, true);
      if (show) {
        vec3 c = mix(col, FI_FORTE * 1.2, m.y);
        c = mix(c, fiLin(vec3(0.05, 0.05, 0.06)), m.x);
        fiBump += -0.3 * m.x;
        col = mix(col, c, dMid);
        avg = mix(avg, fiLin(vec3(0.05)), 0.03);
      }
    }
    // porta al piede
    if (L > 3.0) {
      vec2 p = vec2(xs - L * 0.5, y);
      vec3 m = fiWindowMasks(p, 1.5, 2.8, 0.25, w, true);
      vec3 c = mix(col, FI_FORTE * 1.2, m.y);
      c = mix(c, fiLin(vec3(0.25, 0.16, 0.10)), m.x);
      col = mix(col, c, dMid * step(H * 0.5, 30.0));
    }
    // beccatelli
    float bk = fiBox(tTop, 0.6, 2.2, w.y);
    float corb = fiBox(fract(uv.x / 0.8), 0.3, 0.7, w.x / 0.8) * fiBox(tTop, 0.6, 1.4, w.y);
    col = mix(col, col * mix(0.35, 1.05, corb), bk * mix(0.5, 1.0, dMid));
    fiBump += 0.15 * corb;
  } else if (style < 5.5) {
    // ================================================ 5 muro cieco (ponti, spallette)
    vec3 base = fiLin(vec3(0.66, 0.59, 0.48)) * (0.9 + 0.15 * sA);
    vec3 a = fiAshlar(uv, 0.45, 0.8, 1.5, 0.025, w, seed);
    col = base * (0.85 + 0.25 * a.y * dFine + 0.12 * (1.0 - dFine)) * (1.0 - 0.35 * a.x * dFine);
    col *= 0.8 + 0.3 * fiFbm(uv * vec2(0.3, 0.12) + seed);
    // colature e alga vicino alla base
    float wet = 1.0 - smoothstep(0.0, 1.8 + 0.6 * fiNoise(vec2(uv.x * 0.3, 0.0)), y);
    col = mix(col, fiLin(vec3(0.24, 0.27, 0.20)), wet * 0.65);
    float streak = fiNoise(vec2(uv.x * 2.5, y * 0.08)) * (1.0 - smoothstep(0.0, H, y));
    col *= 1.0 - 0.18 * streak;
    // copertina
    float cop = fiBox(tTop, 0.0, 0.3, w.y);
    col = mix(col, FI_FORTE * 1.35, cop);
    fiBump += 0.05 * cop;
    avg = mix(base * 0.85, fiLin(vec3(0.24, 0.27, 0.20)), wet * 0.6);
    fiRough = 0.92;
  } else {
    // ================================================ 6 moderno
    vec3 clad = fiLin(vec3(0.80, 0.77, 0.70)) * (0.9 + 0.15 * sA);
    float mh = max(3.2, (H - 0.5) / max(F, 1.0));
    float mi = floor(y / mh);
    float my = y - mi * mh;
    vec2 pq = vec2(fract(uv.x / 1.5) * 1.5, my);
    float joint = 1.0 - fiBox(pq.x, 0.01, 1.49, w.x) * fiBox(pq.y, 0.01, mh - 0.01, w.y);
    col = clad * (1.0 - 0.25 * joint * dFine);
    float ribbon = fiBox(my, 0.95, mh - 0.45, w.y) * step(1.0, mi) * step(y, H - 0.8);
    float mull = fiBox(fract(uv.x / 1.5), 0.0, 0.05, w.x / 1.5);
    vec3 gl = mix(fiLin(vec3(0.12, 0.15, 0.18)), fiLin(vec3(0.3, 0.33, 0.35)), smoothstep(0.9, mh - 0.4, my) * 0.5);
    col = mix(col, mix(gl, fiLin(vec3(0.2)), mull), ribbon * dMid);
    fiGlass = ribbon * (1.0 - mull);
    // piano terra vetrato
    float shop = fiBox(y, 0.4, min(3.2, mh - 0.3), w.y) * fiBox(xs, 0.6, L - 0.6, w.x);
    col = mix(col, mix(gl, fiLin(vec3(0.15)), mull), shop * dMid);
    fiGlass = max(fiGlass, shop * (1.0 - mull));
    avg = mix(clad, gl, 0.35);
    fiBump += -0.08 * (ribbon + shop);
    fiRough = 0.7;
  }

  // dettaglio → colore medio con la distanza
  col = mix(avg, col, dMid);
  fiBump *= dMid * 0.7;
  fiGlass *= dMid;
  // ombra sotto la gronda (sempre, anche da lontano)
  float eave = smoothstep(0.0, max(0.9, w.y * 2.0), tTop);
  col *= mix(style > 4.5 && style < 5.5 ? 0.9 : 0.42, 1.0, eave);
  fiRough = mix(fiRough, 0.12, fiGlass);
  return col;
}

vec3 fiPlainAny(vec2 q, vec4 at, vec2 fw) {
  float seed = at.y;
  float fwm = max(fw.x, fw.y);
  float dFine = 1.0 - smoothstep(0.03, 0.12, fwm);
  vec3 c = mix(FI_FORTE, FI_SERENA, 0.35 + 0.3 * fiHash1(seed * 0.37 + 0.2));
  c *= 0.82 + 0.26 * fiFbm(q * 0.35 + seed);
  c *= 1.0 + (fiNoise(q * 7.0) - 0.5) * 0.12 * dFine;
  fiRough = 0.9; fiBump = 0.0; fiGlass = 0.0;
  return c * 0.92;
}

vec3 fiFacade(vec2 uv, vec4 at, vec4 sg, vec2 fw, float topIn) {
  // sg = (inizio, fine, gronda locale, altezza del fronte); estremi ±1e5 = fronte aperto
  float style = floor(at.x + 0.5);
  float Hf = sg.w > 0.5 ? sg.w : at.z;
  float topL = topIn;
  vec4 a2 = vec4(at.x, at.y, Hf, at.w);
  bool o0 = sg.x < -1.0e4, o1 = sg.y > 1.0e4;
  vec2 seg = sg.xy;
  if (o0 && o1) seg = vec2(-500.0, 500.0);
  else if (o1) seg = vec2(sg.x, sg.x + 1000.0);
  else if (o0) seg = vec2(sg.y - 1000.0, sg.y);
  float H = max(Hf, 1.0), F = max(at.w, 1.0), seed = at.y;
  float dMid = 1.0 - smoothstep(0.16, 0.6, max(fw.x, fw.y));
  vec3 r;
  if (dMid < 0.01) {
    float sA = fiHash1(seed * 0.137 + 0.11), sB = fiHash1(seed * 0.731 + 0.37), sD = fiHash1(seed * 2.17 + 0.13);
    float gH0 = F >= 2.0 ? clamp(H / F * 1.3, 3.8, 6.2) : H;
    float tTop = topL - uv.y;
    r = fiFacadeFar(style, uv, uv.y, H, gH0, sA, sB, sD, seed);
    r *= mix(style > 4.5 && style < 5.5 ? 0.9 : 0.42, 1.0, smoothstep(0.0, max(0.9, fw.y * 2.4), tTop));
    fiRough = style > 2.5 && style < 3.5 ? 0.42 : 0.88; fiBump = 0.0; fiGlass = 0.0;
  } else {
    r = fiFacadeNear(uv, a2, seg, fw, topL);
  }
  return r;
}
`;
