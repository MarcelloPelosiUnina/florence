# Firenze 3D — contratto dati

Ricostruzione 3D navigabile nel browser (three.js) del centro storico di Firenze a partire
da dati pubblici. Questo file è l'interfaccia tra gli stadi della pipeline e il viewer:
chi produce un file lo scrive esattamente come descritto qui, chi lo consuma si fida solo
di quanto scritto qui. Se serve cambiare qualcosa, si aggiorna prima questo file.

## 1. Idea di fondo

Nessuna fotogrammetria e nessun modello 3D pronto. La forma reale dei tetti viene dal
LiDAR: per ogni isolato il tetto è una superficie triangolata campionata dal DSM a 0,5 m
(quindi falde, cupole, torri e campanili escono dai dati, senza "hero model"), i muri sono
estrusioni verticali delle impronte OpenStreetMap fino al terreno (DTM), il colore di tetti
e suolo è l'ortofoto proiettata dall'alto, le facciate sono procedurali (shader).

## 2. Area e sistema di coordinate

- CRS sorgente: **EPSG:25832** (ETRS89 / UTM 32N). Le griglie LiDAR del Comune non hanno
  .prj: vanno assegnate a questo CRS.
- AOI: **E 680500–682500, N 4848000–4849750** (2000 × 1750 m). Contiene Duomo, S. Maria
  Novella, S. Lorenzo, S. Croce, Palazzo Vecchio, Ponte Vecchio, Palazzo Pitti (facciata),
  S. Spirito, Carmine, SS. Annunziata, S. Marco.
- Origine scena: `E0 = 681500`, `N0 = 4848875`, `H0 = 45.0` (quota ortometrica in m).
- Coordinate scena (three.js, destrorso, Y in alto, 1 unità = 1 m):
  - `x = E − E0`   (est positivo)      → x ∈ [−1000, 1000]
  - `y = quota − H0` (alto positivo)
  - `z = −(N − N0)` (sud positivo)     → z ∈ [−875, 875]
- Chunk: quadrati da **250 m**. `ix` = 0…7 da ovest a est, `iz` = 0…6 da nord a sud.
  Il chunk `(ix, iz)` copre `x ∈ [−1000 + 250·ix, −750 + 250·ix]`,
  `z ∈ [−875 + 250·iz, −625 + 250·iz]`. Id: `c_{ix}_{iz}`.

## 3. Stadio A → stadio B: `data/work/` (dati puliti, non serviti al browser)

Tutti i raster hanno esattamente l'estensione dell'AOI, nord in alto, nessun nodata residuo.

| File | Contenuto |
|---|---|
| `dsm.tif` | float32, 0,5 m (4000 × 3500 px), superficie primo ritorno, quote ortometriche in m |
| `dtm.tif` | float32, 0,5 m, terreno nudo, stessa griglia del DSM |
| `ortho.tif` | RGB uint8, 0,2 m (10000 × 8750 px), ortofoto riproiettata in EPSG:25832 |
| `osm/buildings.geojson` | poligoni `building=*` con tutti i tag OSM in `properties` + `osm_id` |
| `osm/building_parts.geojson` | poligoni `building:part=*` |
| `osm/water.geojson` | poligoni d'acqua (Arno) |
| `osm/bridges.geojson` | ponti: poligoni `man_made=bridge` e linee `highway` con `bridge=*` |
| `osm/roads.geojson` | linee `highway=*` con `name`, `highway` |
| `osm/green.geojson` | parchi, giardini, aree verdi |
| `osm/trees.geojson` | punti `natural=tree` |
| `osm/pois.geojson` | punti/centroidi con `name` di chiese, musei, monumenti, piazze, attrazioni |
| `trees_comune.geojson` | alberi pubblici del Comune (specie, circonferenza) dentro l'AOI |
| `SOURCES.md` | per ogni dato: URL, data rilievo, licenza, attribuzione da mostrare |

I GeoJSON sono in **EPSG:25832** (coordinate E, N in metri), ritagliati all'AOI più 50 m di
margine, geometrie valide.

## 4. Stadio B → viewer: `web/data/` (tutto ciò che il browser scarica)

Tutti i binari sono little-endian. Le coordinate sono coordinate scena globali (§2).

### 4.1 `manifest.json`

```jsonc
{
  "version": 1,
  "name": "Firenze — centro storico",
  "crs": "EPSG:25832",
  "origin": { "e": 681500, "n": 4848875, "h": 45.0, "lon": 0.0, "lat": 0.0 }, // lon/lat WGS84 dell'origine
  "bounds": { "minX": -1000, "maxX": 1000, "minZ": -875, "maxZ": 875, "minY": 0.0, "maxY": 0.0 },
  "chunkSize": 250,
  "chunks": [
    { "id": "c_0_0", "ix": 0, "iz": 0,
      "minY": -3.2, "maxY": 41.0,          // estensione verticale della geometria
      "mesh": "chunks/c_0_0.bin",
      "ortho": "ortho/c_0_0.jpg",
      "triangles": 12345 }
  ],
  "ground": { "file": "ground.bin", "width": 2000, "height": 1750, "cell": 1.0,
              "scale": 0.01, "offset": -20.0 },
  "solid":  { "file": "solid.bin",  "width": 2000, "height": 1750, "cell": 1.0 },
  "minimap": { "file": "minimap.jpg", "width": 1600, "height": 1400 },
  "trees": { "file": "trees.bin", "count": 0 },
  "water": "water.json",
  "places": "places.json",
  "attribution": [ { "label": "…", "license": "CC BY 4.0", "url": "…" } ]
}
```

### 4.2 Chunk geometria: `chunks/c_{ix}_{iz}.bin`

```
uint32  magic      = 0x44334946  ("FI3D" in ASCII, letto little-endian)
uint32  jsonBytes  lunghezza dell'header JSON, già riempito con spazi a multiplo di 4
bytes   JSON UTF-8
bytes   payload    gli offset nel JSON sono relativi all'inizio del payload, multipli di 4
```

Header JSON:

```jsonc
{
  "meshes": {
    "ground": { "vertexCount": 0, "indexCount": 0,
                "index": { "offset": 0, "type": "u32" },
                "attributes": { "position": { "offset": 0, "type": "f32", "size": 3 } } },
    "roofs":  { "…": "come ground" },
    "walls":  { "vertexCount": 0, "indexCount": 0,
                "index": { "offset": 0, "type": "u32" },
                "attributes": {
                  "position": { "offset": 0, "type": "f32", "size": 3 },
                  "normal":   { "offset": 0, "type": "f32", "size": 3 },
                  "uv":       { "offset": 0, "type": "f32", "size": 2 },
                  "attr":     { "offset": 0, "type": "u8",  "size": 4 } } }
  }
}
```

Una mesh può mancare o avere `vertexCount = 0`. Triangoli in senso antiorario visti
dall'esterno (dall'alto per suolo e tetti).

- **ground** — terreno dal DTM, continuo anche sotto gli edifici e sull'Arno (lì vale la
  quota dell'acqua). Niente normali: il viewer le deriva. Colore = ortofoto per posizione.
  I bordi tra chunk adiacenti devono combaciare (stessi vertici sul confine).
- **roofs** — una superficie per isolato (unione delle impronte adiacenti, cortili interni
  esclusi), quote dal DSM ripulito. Include anche gli impalcati dei ponti. Niente normali:
  il viewer usa flat shading. Colore = ortofoto per posizione; le facce quasi verticali
  (salti di quota tra edifici contigui) vengono colorate dal viewer come muro neutro.
  Un isolato a cavallo di più chunk viene assegnato per triangolo al chunk che contiene
  il baricentro del triangolo.
- **walls** — muri verticali esterni (lungo il perimetro degli isolati e dei cortili), dal
  bordo del tetto fino al terreno. Vertici non condivisi tra facce.
  - `uv.x` = metri lungo il fronte dell'edificio (continuo lungo il perimetro dello stesso
    edificio), `uv.y` = metri sopra il terreno (o l'impalcato del ponte) in quel punto.
    I muri scendono 0,30 m sotto il terreno per coprire l'errore della mesh del suolo,
    quindi `uv.y` vale −0,30 al piede del muro.
  - Un muro è assegnato al chunk che contiene il punto medio del quad; come per i tetti,
    i vertici possono sporgere di qualche metro oltre il quadrato del chunk.
  - `attr[0]` = stile (tabella sotto); `attr[1]` = seed colore 0–255, costante per
    edificio OSM (edifici diversi dello stesso isolato hanno seed diversi);
    `attr[2]` = altezza media del muro in quel quad, in metri arrotondati (max 255);
    `attr[3]` = numero di piani stimato (da `building:levels` se presente, altrimenti
    altezza / 3,6); vale 0 per i muri `plain`.

Stili muro (`attr[0]`):

| Id | Nome | Uso |
|---|---|---|
| 0 | `plaster` | casa/palazzo intonacato (default) |
| 1 | `stone` | palazzo in pietra forte / bugnato (palazzi storici, `historic`, `building=palace`) |
| 2 | `church` | chiesa in pietra o mattone a vista, poche aperture |
| 3 | `marble` | marmo policromo: Duomo, Battistero, Campanile di Giotto, facciate di S. Croce e S. Maria Novella |
| 4 | `tower` | torre, fortificazione, mura |
| 5 | `plain` | muro cieco: ponti, spallette dell'Arno, muri di sostegno |
| 6 | `modern` | edificio moderno (stazione, edifici del '900) |
| 7 | `party` | muro cieco intonacato: fianco di un edificio che sporge sopra il tetto del vicino, pozzi di luce. Colore dal seed, nessuna apertura |

**Muri interni all'isolato (v2).** Dove il tetto fa un salto di quota (tra due edifici
contigui, attorno a una torre, a un tamburo, a un cleristorio) il salto è un vero muro in
`walls`, non una faccia ripida in `roofs`. Va dal bordo del tetto alto al bordo del tetto
basso (non fino a terra); `uv.y` resta in metri sopra il terreno. Stile e seed sono quelli
dell'edificio più alto: se quello è `plaster` il muro è `party`, altrimenti ne eredita lo
stile (`stone`, `church`, `marble`, `tower`, `modern`).

**Facce non verticali in `walls` (v2).** Intradossi, archi e pile dei ponti stanno in
`walls` con stile `plain` e normale esplicita in qualunque direzione: per lo stile `plain`
il viewer non deve assumere che il muro sia verticale.

### 4.3 Ortofoto per chunk: `ortho/c_{ix}_{iz}.jpg`

JPEG **1280 × 1280 px** che copre esattamente i 250 × 250 m del chunk. Colonna 0 = bordo
ovest (x minimo), riga 0 = bordo nord (z minimo).

### 4.4 `ground.bin` e `solid.bin`

Griglie 2000 × 1750 a 1 m, per righe da nord a sud, ogni riga da ovest a est. La cella
`(col, row)` copre `x ∈ [−1000 + col, −999 + col]`, `z ∈ [−875 + row, −874 + row]`.

- `ground.bin`: uint16; `y = valore · scale + offset`. È la **superficie calpestabile**:
  DTM, più impalcato sui ponti. Sotto gli edifici vale la quota del terreno.
- `solid.bin`: uint8; `0` = libero, `1` = edificio (non attraversabile), `2` = acqua.

### 4.5 `trees.bin`

`count` record da 6 float32: `x, y, z, altezza, raggioChioma, seed` (`y` = quota della base,
`seed` ∈ [0, 1)). Fonti: alberi del Comune, OSM e massimi locali di (DSM − DTM) fuori dagli
edifici.

### 4.6 `water.json`

```json
{ "level": -3.41,
  "polygons": [ { "level": -8.19, "outer": [[x, z], …], "holes": [ [[x, z], …] ] } ] }
```

L'Arno ha tre tratti a quote diverse (le pescaie): **ogni poligono ha il proprio `level`**
ed è quello che il viewer deve usare. Il `level` in testa al file è solo il tratto più
esteso, da usare come ripiego. Il suolo (`ground`) sul fiume è esattamente a quella quota:
il viewer deve alzare di poco il piano dell'acqua o usare un polygon offset per evitare
z-fighting.

### 4.7 `places.json`

```json
[ { "name": "Cattedrale di Santa Maria del Fiore", "kind": "church",
    "x": 63.0, "y": 3.5, "z": -271.0, "height": 114.0, "rank": 1 } ]
```

`y` = quota del terreno nel punto, `height` = altezza massima sopra il terreno entro
~30 m (serve per inquadrare), `rank` 1 = luoghi principali (10–15), 2 = secondari,
3 = tutti gli altri con nome. `kind` ∈ `church | palace | museum | square | bridge | tower
| monument | garden | other`.

## 5. Struttura del progetto

```
pipeline/     script Python (stadi A e B) + README
data/raw/     download grezzi, in cache
data/work/    dati puliti (§3)
web/          index.html, src/, vendor/ (three.js locale, niente CDN), data/ (§4)
docs/         questo file
.venv/        ambiente Python condiviso
```
