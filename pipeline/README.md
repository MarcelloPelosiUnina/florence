# Pipeline — stadio A (dati)

Interprete: `.venv\Scripts\python.exe` (serve anche `inflate64`). Eseguire da `pipeline/`:

```
python 01_fetch_lidar.py     # 16+16 tile DSM/DTM via HTTP Range dagli zip del Comune  (~72 MB)
python 02_fetch_ortho.py 8   # tile WMTS ortofoto 2017, livello 8, 4 richieste parallele (~240 MB)
python 03_fetch_osm.py       # Overpass + alberi pubblici del Comune (~37 MB)
python 04_prepare.py         # -> data/work/ (contratto §3); argomenti opzionali: dem ortho osm trees
python 05_preview.py         # -> data/work/preview/ (PNG di allineamento + checks.json)
```

Download in cache in `data/raw/`: rilanciare salta ciò che esiste (cancellare per aggiornare).
`04_prepare.py` riscrive sempre gli output e registra riempimenti/conteggi in
`data/work/prepare_log.json`.

Campi extra rispetto ai tag OSM: tutti gli strati OSM hanno `osm_id`, `osm_type`;
`pois.geojson` ha anche `_kind` (church|palace|museum|square|bridge|tower|monument|garden|other,
euristico) e `_area_m2` (area dell'elemento sorgente, 0 per i nodi).

# Pipeline — stadio B (geometria, `data/work/` → `web/data/`)

Dipendenze aggiuntive nel `.venv`: `triangle` (Delaunay vincolato di Shewchuk) e `numba`.
Eseguire da `pipeline/`, in quest'ordine (ricostruzione completa ≈ 30–40 s su 24 core):

```
python 10_build_geometry.py   # chunks/*.bin (ground, roofs, walls), ground.bin, solid.bin, water.json
python 11_build_rasters.py    # ortho/c_*.jpg (1280 px), minimap.jpg
python 12_build_extras.py     # trees.bin, places.json, manifest.json
python 13_validate.py         # verifica indipendente (contract_reader.py); exit 1 se un controllo fallisce
python 14_render_previews.py OUT_DIR [shot ...]   # render offline z-buffer (tetti/muri/suolo a tinte)
```

`10_build_geometry.py --region x0 z0 x1 z1` limita il calcolo a un riquadro (coordinate scena) per
prove rapide; `--workers 0` esegue tutto nel processo principale (debug). Intermedi e log in
`data/stageB/` (`*.npy` dei campi, `geometry_stats.json`, `chunks_meta.json`, `extras_stats.json`,
`validate_report.json`).

Moduli: `geomlib.py` (TIN adattivo a errore limitato, vincoli, scrittura chunk §4.2),
`contract_reader.py` (lettori scritti dal testo del contratto, usati da 13 e 14).

Sintesi del metodo (dettagli e parametri in testa a `10_build_geometry.py`):
- isolati = unione delle impronte OSM (chiusura 0,1 m), tagliati sull'AOI; cortili = buchi OSM +
  zone dentro le impronte a quota terreno (DSM − DTM < 1,5 m, ≥ 4 m², estese al verde contiguo);
- DSM per isolato: chiusura in scala di grigi mascherata lungo il perimetro (fino a 2,5 m) contro la
  "frangia" di pixel stradali, chiusura 3×3 contro i pozzetti, rimozione picchi isolati, filtro
  toggle che rende netti i gradini sfumati, mediana 3×3 lontano dai gradini;
- TIN di Delaunay vincolato al contorno, inserimento greedy a lotti finché l'errore verticale è
  ≤ 0,20 m (sui gradini è ammesso 1 px di scarto orizzontale); contorni densificati con
  Douglas–Peucker sul profilo di quota (0,15 m); muri = spigoli di bordo del TIN dei tetti, quindi
  stessi vertici (stagni per costruzione);
- terreno: DTM con l'Arno appiattito ai tre livelli d'acqua misurati (36,81 / 41,59 / 42,18 m),
  TIN per chunk con vertici di confine condivisi;
- ponti: profilo dell'impalcato lungo l'asse (25° percentile del DSM fuori dagli edifici, lisciato),
  impalcato in `roofs`, fianchi `plain` fino all'acqua; le botteghe di Ponte Vecchio poggiano
  sull'impalcato (muro dell'edificio fino all'impalcato, sotto un muro `plain` fino all'acqua).

## Round 2 (tetti v2, archi) — `roofs_v2.py`, attivo con `V2 = True` / `ARCHES = True` in 10
- ogni isolato è suddiviso in **regioni di tetto**: prima le impronte OSM (la più piccola vince le
  sovrapposizioni), poi i `building:part` OSM (cupole e `roof:shape=dome` non si suddividono
  oltre), poi i salti del DSM (seconda differenza > 1,5 m; componenti fuse se il dislivello medio
  al bordo è < 1,5 m o se < 10 m²); contorni DSM semplificati con `shapely.coverage_simplify`
  (1,5 m) e agganciati a una griglia di 1 cm perché i bordi condivisi coincidano;
- superficie per regione: interno della regione esteso verso il bordo (2 px di bordo misto
  scartati), piccoli pozzi/comignoli (> 1,5 m dalla mediana 4,5 m, < 15 m²) eliminati, mediana
  5×5 + 3×3; un solo TIN vincolato per isolato con quote per regione (tolleranza 0,40 m); i
  profili di gronda e di confine sono mediana 1D (6,5 m) + Douglas–Peucker 0,45 m, quindi quad
  lunghi e dritti;
- salto di quota tra regioni = **muro interno** (`kind` 3) dal bordo alto al bordo basso, del
  edificio più alto, stile `party` se intonaco (contratto §4.2 v2); quote entro 0,6 m allo stesso
  vertice sono unificate (nessun muro);
- `building=roof` (pensiline, logge): solo tetto, nessun muro, libero in `solid.bin`;
- ponti: archi ribassati (segmento di cerchio) con piloni a passo uguale tra le sponde
  (`ARCH_SPANS`, `PIER_W`), spessore 1,2 m in chiave, intradossi e facce dei piloni come facce
  `plain` con normale esplicita, fianchi fino all'arco (o all'acqua sui piloni); Vespucci a
  travata (intradosso piano); impalcato lisciato (mediana 5×5, ≤ 0,8 m sopra il profilo);
- Triangle va in segfault su vertici duplicati: deduplicazione prima di ogni chiamata e
  `ProcessPoolExecutor` (un worker che muore fa fallire la build invece di bloccarla); se un
  isolato fallisce si torna al TIN singolo del round 1 (7 parti su ~540 isolati).
