# Inundation — Dam-Break Simulation Dashboard (Prototype Skeleton)

Prototype for SIH26161 (NTRO — Dam Break Inundation Modelling). This is the
**full-stack skeleton**: a working backend API, a 3D dashboard, and a
timeline-driven flood-extent viewer, all wired end-to-end — with the actual
hydrodynamic solve (SPH + Delft3D) stubbed out by a lightweight,
physically-motivated placeholder model. The point is to have a real,
runnable pipeline now, and swap in the real solvers without changing the
API contract, dashboard, or 3D viewer.

## Running it

```
cd backend
python3 app.py
```

Then open http://localhost:5050 in a browser. No API keys are required —
the 3D viewer uses OpenStreetMap imagery and Cesium's built-in ellipsoid
terrain (no Cesium ion token needed).

## Architecture

```
backend/
  app.py              Flask API + serves the frontend
  simulation.py       Breach hydrograph + flood-extent stub (the swap point)
  situation_report.py Builds the printable situational report from a
                       completed simulation (exposed settlements, ETA,
                       risk label — see its module docstring for scope)
  dams_data.json      Sample real Indian dam/river metadata (coords,
                       capacity, hand-placed downstream_assets)
frontend/
  index.html         Dashboard shell (control panel + 3D viewport + timeline)
  style.css          Visual design ("flood operations room" identity)
  app.js             CesiumJS wiring, API calls, playback control
```

### API

- `GET /api/dams` — list of available dam/river cases
- `POST /api/simulate` — body `{dam_id, breach_fraction}` → runs a scenario,
  returns `simulation_id` + summary stats (peak discharge, volume released,
  reach length)
- `GET /api/simulation/<id>` — full per-timestep series (discharge, flood
  polygon as GeoJSON, inundated area)
- `GET /api/simulation/<id>/export.geojson` — flood extent as a GeoJSON
  FeatureCollection, one feature per timestep
- `GET /api/simulation/<id>/situation_report` — structured situational
  report: scenario parameters, which downstream settlements the flood
  front reaches within the simulated window (with an estimated arrival
  time, discharge/depth at arrival, and a river-crossing flag), a
  simple risk-priority label, and a data caveat. The dashboard's
  "Situation report (printable)" link renders this as a printable page
  (see `situation_report.py` and `app.js`'s `renderSituationReportHtml`).

### What's real vs. stubbed

**Real / demo-ready now:**
- End-to-end request flow: pick a dam → set breach severity → run → animate
  the flood front along the actual downstream river alignment → export.
- Peak breach discharge uses the Froehlich (1995) empirical regression
  (`Qp = 0.607 · Vw^0.295 · hb^1.24`), a standard first-cut breach model in
  dam-safety literature — a reasonable stand-in until a full breach-erosion
  model is wired in.
- Dam/river metadata (coordinates, height, capacity) for three real Indian
  dams (Bhakra/Sutlej, Hirakud/Mahanadi, Tehri/Bhagirathi) as demo cases.
- Printable situational reports: which downstream settlements the flood
  front reaches within the simulated window, estimated arrival time,
  a simple risk-priority label, and a data caveat — generated from the
  same simulation output the dashboard already computes. The settlements
  themselves are hand-placed at real town locations along each modelled
  reach with rounded population figures (see `dams_data.json`'s
  `downstream_assets` and `situation_report.py`'s module docstring for
  exactly what is and isn't backed by real exposure/GIS data).

**Stubbed — see `# REPLACE:` comments in `simulation.py`:**
- Downstream routing is a simple diffusive-wave approximation (fixed
  celerity + linear attenuation with distance), not a real Saint-Venant or
  SPH solve.
- Flood-extent width is a power-law fit to local discharge, not derived
  from an actual DEM. There's no terrain-following inundation depth yet —
  the polygon is a geometric buffer around the river centerline.
- No DEM or satellite imagery is ingested yet.

## Wiring in the real hydrodynamic core

This is the actual scope of the PS and the next milestone. The seam is
`simulation.start_simulation()` in `backend/simulation.py`:

1. **Inputs**: replace `dams_data.json`'s hand-entered `downstream_path`
   with a real river centerline extracted from a DEM (e.g. Bhoonidhi /
   CartoDEM or SRTM 30m) plus a proper breach hydrograph derived from dam
   geometry (crest length, breach growth time — e.g. via Froehlich's full
   parametric breach model or NWS BREACH) rather than the single-number
   `breach_fraction` used here.
2. **Near-field breach (SPH)**: feed the breach geometry and initial head
   into an existing SPH solver (DualSPHysics or SPlisHSPlasH) to get the
   near-dam surge — velocity field and depth for the first few hundred
   metres / minutes.
3. **Reach-scale propagation (Delft3D)**: use the SPH near-field output (or
   the breach hydrograph directly) as an upstream boundary condition into
   Delft3D-FLOW / D-Flow FM running on the DEM-derived bathymetry/terrain
   grid for the full reach.
4. **Common output contract**: post-process both solvers' outputs into the
   same per-timestep shape `build_timesteps()` returns today — a list of
   `{t_min, discharge_m3s, polygon (GeoJSON), inundated_area_km2}` — so nothing
   in `app.py`, `index.html`, or `app.js` needs to change.
5. **Terrain-accurate extent**: once real depth grids exist, replace the
   geometric buffer polygon with the actual wet/dry raster boundary
   (e.g. via `rasterio` + `shapely` contouring), and drape it as a raster
   overlay or deforming mesh in Cesium instead of a flat polygon, for a
   depth-accurate 3D surface.
6. **Export formats**: `export.geojson` already returns the right shape to
   pipe through `ogr2ogr` (or `pyshp` / `simplekml` directly in Python) to
   produce the `.shp` / `.kml` outputs the PS requires.
7. **Near-real-time layer (Google Earth Engine)**: a separate, independent
   addition — a small GEE script (Sentinel-1 SAR water detection, or JRC
   Global Surface Water) that pulls actual observed flood extent for
   comparison against the simulated extent, exposed as another dashboard
   layer / toggle.

## Design notes

The visual identity intentionally avoids generic dashboard styling — a deep
teal/slate "flood operations room" palette with IBM Plex Mono for numeric
readouts (discharge, area, timestamps) and IBM Plex Sans for UI text, to
read as an instrument panel for a live hazard scenario rather than a
generic SaaS product.
