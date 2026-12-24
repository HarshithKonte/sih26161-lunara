/* ---------------------------------------------------------------------
   app.js — CesiumJS setup, API calls, and timeline playback for the
   Inundation dashboard. Imagery/terrain: Esri World Imagery (satellite)
   + Esri World Elevation 3D, both public/no-token, falling back to
   OpenStreetMap + flat ellipsoid if either is unreachable.
--------------------------------------------------------------------- */

(function () {
  "use strict";

  // ---- Cesium viewer -----------------------------------------------

  Cesium.Ion.defaultAccessToken = undefined;

  // Free, no-API-key sources:
  //   Imagery   — OpenStreetMap tiles, or Esri World Imagery (satellite)
  //   Elevation — Esri World Elevation 3D terrain service
  // Both are public ArcGIS Online services usable without a token; if
  // either fails to load (offline, service hiccup, corporate proxy), we
  // fall back to the flat OSM / ellipsoid combo automatically.
  const IMAGERY_URLS = {
    osm: "https://a.tile.openstreetmap.org/",
    satellite: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer",
  };
  const ELEVATION_URL =
    "https://elevation3d.arcgis.com/arcgis/rest/services/WorldElevation3D/Terrain3D/ImageServer";

  // ---- Map load diagnostics -----------------------------------------
  // The old version of this file swallowed tile-load failures entirely,
  // which is exactly how you end up staring at a black globe with no
  // clue why. This surfaces failures both in devtools and as an
  // on-screen banner, so a blocked/slow connection to Esri/OSM is
  // visible instead of silent.

  const mapWarningEl = document.getElementById("map-warning");

  function showMapWarning(msg) {
    if (!mapWarningEl) return;
    mapWarningEl.textContent = msg;
    mapWarningEl.style.display = "block";
  }

  function hideMapWarning() {
    if (!mapWarningEl) return;
    mapWarningEl.style.display = "none";
  }

  function attachTileDiagnostics(provider, label) {
    if (!provider || !provider.errorEvent) return provider;
    provider.errorEvent.addEventListener((err) => {
      console.error(`[map] ${label} failed to load a tile:`, err);
      showMapWarning(
        `${label} isn't loading — likely a blocked/unreachable network path to Esri/OpenStreetMap. ` +
          `Check the browser console (F12) for the failing request; a firewall/proxy blocking ` +
          `*.arcgisonline.com, elevation3d.arcgis.com, or *.tile.openstreetmap.org is the usual cause.`
      );
    });
    return provider;
  }

  async function makeImageryProvider(kind) {
    if (kind === "satellite") {
      try {
        const provider = await Cesium.ArcGisMapServerImageryProvider.fromUrl(IMAGERY_URLS.satellite);
        return attachTileDiagnostics(provider, "Satellite imagery");
      } catch (e) {
        console.warn("satellite imagery failed, falling back to OSM", e);
        showMapWarning("Satellite imagery service unreachable — falling back to OpenStreetMap streets.");
      }
    }
    return attachTileDiagnostics(
      new Cesium.OpenStreetMapImageryProvider({ url: IMAGERY_URLS.osm }),
      "OpenStreetMap imagery"
    );
  }

  async function makeTerrainProvider(kind) {
    if (kind === "elevation") {
      try {
        const provider = await Cesium.ArcGISTiledElevationTerrainProvider.fromUrl(ELEVATION_URL);
        return attachTileDiagnostics(provider, "Elevation terrain");
      } catch (e) {
        console.warn("elevation terrain failed, falling back to flat", e);
        showMapWarning("Elevation terrain service unreachable — falling back to flat terrain.");
      }
    }
    return new Cesium.EllipsoidTerrainProvider();
  }

  const viewer = new Cesium.Viewer("cesiumContainer", {
    imageryProvider: new Cesium.OpenStreetMapImageryProvider({ url: IMAGERY_URLS.osm }),
    terrainProvider: new Cesium.EllipsoidTerrainProvider(),
    baseLayerPicker: false,
    geocoder: false,
    homeButton: false,
    sceneModePicker: false,
    navigationHelpButton: false,
    animation: false,
    timeline: false,
    fullscreenButton: false,
    infoBox: false,
    selectionIndicator: false,
    creditContainer: document.createElement("div"), // suppress on-screen credit bulk
  });
  viewer.scene.globe.baseColor = Cesium.Color.fromCssColorString("#060f10");
  viewer.scene.globe.depthTestAgainstTerrain = true; // so entities hide behind real hills
  viewer.scene.globe.enableLighting = false;

  // Swap in the real satellite imagery / elevation terrain that the UI
  // defaults to (Satellite + Elevation toggles start active).
  (async () => {
    const [imagery, terrain] = await Promise.all([
      makeImageryProvider("satellite"),
      makeTerrainProvider("elevation"),
    ]);
    viewer.imageryLayers.removeAll();
    viewer.imageryLayers.addImageryProvider(imagery);
    viewer.terrainProvider = terrain;
  })();

  function wireToggle(containerId, onChange) {
    const container = document.getElementById(containerId);
    if (!container) return;
    container.addEventListener("click", async (e) => {
      const btn = e.target.closest(".toggle-btn");
      if (!btn) return;
      for (const sib of container.querySelectorAll(".toggle-btn")) sib.classList.remove("active");
      btn.classList.add("active");
      await onChange(btn.dataset.value);
    });
  }

  wireToggle("imagery-toggle", async (value) => {
    hideMapWarning();
    const provider = await makeImageryProvider(value);
    viewer.imageryLayers.removeAll();
    viewer.imageryLayers.addImageryProvider(provider);
  });

  wireToggle("terrain-toggle", async (value) => {
    hideMapWarning();
    viewer.terrainProvider = await makeTerrainProvider(value);
  });

  // View framing: "Regional" frames roughly a 300km-radius box around the
  // dam (covers the whole downstream reach with room to spare); "Focus
  // dam" zooms in tight on just the dam itself.
  wireToggle("view-toggle", (value) => {
    if (value === "regional") flyToRegional();
    else flyToDamFocus();
  });

  // ---- DOM refs -------------------------------------------------------

  const damSelect = document.getElementById("dam-select");
  const damMeta = document.getElementById("dam-meta");
  const breachSlider = document.getElementById("breach-slider");
  const breachValue = document.getElementById("breach-value");
  const runBtn = document.getElementById("run-btn");
  const statusDot = document.getElementById("status-dot");
  const statusText = document.getElementById("status-text");

  const peakDischargeEl = document.getElementById("peak-discharge");
  const volumeReleasedEl = document.getElementById("volume-released");
  const reachLengthEl = document.getElementById("reach-length");
  const peakDepthEl = document.getElementById("peak-depth");
  const maxWidthEl = document.getElementById("max-width");
  const exportLink = document.getElementById("export-link");
  const reportLink = document.getElementById("report-link");

  const liveT = document.getElementById("live-t");
  const liveQ = document.getElementById("live-q");
  const liveArea = document.getElementById("live-area");
  const liveDepth = document.getElementById("live-depth");
  const liveFront = document.getElementById("live-front");

  const playBtn = document.getElementById("play-btn");
  const timelineSlider = document.getElementById("timeline-slider");
  const timeLabel = document.getElementById("time-label");
  const timeTotal = document.getElementById("time-total");

  // ---- State ------------------------------------------------------

  let dams = [];
  let currentDam = null;
  let currentTimesteps = null;
  let currentSimulationId = null;
  let floodEntity = null;
  let damEntity = null;
  let damStemEntity = null;
  let pathEntity = null;      // full downstream reach, drawn once per dam
  let traveledEntity = null;  // bright sub-line: how far the wave has gotten
  let frontEntity = null;     // moving marker at the flood front's leading edge
  let activeTraveledPositions = null;
  let activeFrontPosition = null;
  let playing = false;
  let playTimer = null;

  function fmtMinSec(mins) {
    const total = Math.round(mins * 60);
    const m = Math.floor(total / 60);
    const s = total % 60;
    return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }

  function setStatus(mode, text) {
    statusDot.className = mode;
    statusText.textContent = text;
  }

  // ---- Camera framing -------------------------------------------------

  const KM_PER_DEG_LAT = 111.32;

  function regionalRectangle(lon, lat, radiusKm) {
    const dLat = radiusKm / KM_PER_DEG_LAT;
    const kmPerDegLon = KM_PER_DEG_LAT * Math.cos((lat * Math.PI) / 180) || 1e-6;
    const dLon = radiusKm / kmPerDegLon;
    return Cesium.Rectangle.fromDegrees(lon - dLon, lat - dLat, lon + dLon, lat + dLat);
  }

  function flyToRegional(radiusKm) {
    if (!currentDam) return;
    viewer.camera.flyTo({
      destination: regionalRectangle(currentDam.lon, currentDam.lat, radiusKm || 300),
      duration: 1.2,
    });
  }

  function flyToDamFocus() {
    if (!currentDam) return;
    viewer.camera.flyTo({
      destination: Cesium.Cartesian3.fromDegrees(currentDam.lon, currentDam.lat, 90000),
      duration: 1.2,
    });
  }

  // ---- Load dam list ------------------------------------------------

  async function loadDams() {
    const res = await fetch("/api/dams");
    dams = await res.json();
    damSelect.innerHTML = "";
    for (const dam of dams) {
      const opt = document.createElement("option");
      opt.value = dam.id;
      opt.textContent = `${dam.name} — ${dam.river}`;
      damSelect.appendChild(opt);
    }
    if (dams.length) {
      damSelect.value = dams[0].id;
      selectDam(dams[0].id);
    }
  }

  function selectDam(damId) {
    currentDam = dams.find((d) => d.id === damId);
    if (!currentDam) return;

    damMeta.innerHTML = `
      <div class="dam-meta-row"><span>State</span><span>${currentDam.state}</span></div>
      <div class="dam-meta-row"><span>Height</span><span>${currentDam.dam_height_m} m</span></div>
      <div class="dam-meta-row"><span>Capacity</span><span>${currentDam.reservoir_capacity_mcm.toLocaleString()} MCM</span></div>
    `;

    if (damEntity) viewer.entities.remove(damEntity);
    if (damStemEntity) viewer.entities.remove(damStemEntity);

    // The marker sits a couple hundred metres above the dam (not on the
    // ground) with depth-testing against terrain disabled, so it stays
    // visible as a pin above the ridgeline instead of getting lost
    // against the mountains once you zoom out to the regional view. A
    // thin vertical stem ties it visually back down to the dam's actual
    // location so it still reads as a marker "at the dam", not floating
    // free.
    const DAM_MARKER_HEIGHT_M = 2500;
    const damGroundPos = Cesium.Cartesian3.fromDegrees(currentDam.lon, currentDam.lat, 0);
    const damMarkerPos = Cesium.Cartesian3.fromDegrees(currentDam.lon, currentDam.lat, DAM_MARKER_HEIGHT_M);

    damStemEntity = viewer.entities.add({
      polyline: {
        positions: [damGroundPos, damMarkerPos],
        width: 2,
        material: Cesium.Color.fromCssColorString("#e0a23a").withAlpha(0.6),
        disableDepthTestDistanceToScene: Number.POSITIVE_INFINITY,
      },
    });

    damEntity = viewer.entities.add({
      position: damMarkerPos,
      point: {
        pixelSize: 14,
        color: Cesium.Color.fromCssColorString("#e0a23a"),
        outlineColor: Cesium.Color.fromCssColorString("#060f10"),
        outlineWidth: 2,
        disableDepthTestDistance: Number.POSITIVE_INFINITY,
      },
      label: {
        text: currentDam.name,
        font: "12px IBM Plex Sans",
        fillColor: Cesium.Color.fromCssColorString("#dceae7"),
        pixelOffset: new Cesium.Cartesian2(12, 0),
        horizontalOrigin: Cesium.HorizontalOrigin.LEFT,
        showBackground: true,
        backgroundColor: Cesium.Color.fromCssColorString("#0b1c1d").withAlpha(0.8),
        disableDepthTestDistance: Number.POSITIVE_INFINITY,
      },
    });

    // Full downstream reach — the whole potential flood path, drawn once
    // and left dim/dashed. The bright "traveled" line (added per-scenario
    // in runScenario) grows over the top of this as the wave moves.
    if (pathEntity) viewer.entities.remove(pathEntity);
    const pathFlat = [];
    for (const [lon, lat] of currentDam.downstream_path) pathFlat.push(lon, lat);
    pathEntity = viewer.entities.add({
      polyline: {
        positions: Cesium.Cartesian3.fromDegreesArray(pathFlat),
        width: 2,
        material: new Cesium.PolylineDashMaterialProperty({
          color: Cesium.Color.fromCssColorString("#52716f"),
          dashLength: 12,
        }),
        clampToGround: true,
      },
    });

    // Default framing: ~300km around the dam, wide enough to show the
    // whole reach plus surrounding terrain/imagery context. Use the
    // "Focus dam" button to zoom in tight afterward.
    flyToRegional();

    resetScenario();
  }

  damSelect.addEventListener("change", (e) => selectDam(e.target.value));

  breachSlider.addEventListener("input", () => {
    breachValue.textContent = `${Math.round(breachSlider.value * 100)}%`;
  });

  function resetScenario() {
    currentTimesteps = null;
    currentSimulationId = null;
    stopPlayback();
    playBtn.disabled = true;
    timelineSlider.disabled = true;
    timelineSlider.value = 0;
    timelineSlider.max = 0;
    timeLabel.textContent = "00:00";
    timeTotal.textContent = "00:00";
    peakDischargeEl.textContent = "—";
    volumeReleasedEl.textContent = "—";
    reachLengthEl.textContent = "—";
    peakDepthEl.textContent = "—";
    maxWidthEl.textContent = "—";
    exportLink.style.display = "none";
    reportLink.style.display = "none";
    liveT.textContent = "0 min";
    liveQ.textContent = "0 m³/s";
    liveArea.textContent = "0 km²";
    liveDepth.textContent = "0 m";
    liveFront.textContent = "—";
    if (floodEntity) {
      viewer.entities.remove(floodEntity);
      floodEntity = null;
    }
    if (traveledEntity) {
      viewer.entities.remove(traveledEntity);
      traveledEntity = null;
    }
    if (frontEntity) {
      viewer.entities.remove(frontEntity);
      frontEntity = null;
    }
    activeTraveledPositions = null;
    activeFrontPosition = null;
    setStatus("idle", "idle — select a case and run a scenario");
  }

  // ---- Run scenario -------------------------------------------------

  runBtn.addEventListener("click", runScenario);

  async function runScenario() {
    if (!currentDam) return;
    resetScenario();
    setStatus("running", "running scenario…");
    runBtn.disabled = true;

    try {
      const simRes = await fetch("/api/simulate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          dam_id: currentDam.id,
          breach_fraction: parseFloat(breachSlider.value),
        }),
      });
      if (!simRes.ok) throw new Error((await simRes.json()).error || "simulate failed");
      const summary = await simRes.json();

      const detailRes = await fetch(`/api/simulation/${summary.simulation_id}`);
      if (!detailRes.ok) throw new Error("failed to fetch simulation detail");
      const detail = await detailRes.json();

      currentTimesteps = detail.timesteps;
      currentSimulationId = summary.simulation_id;

      peakDischargeEl.textContent = `${summary.peak_discharge_m3s.toLocaleString()} m³/s`;
      volumeReleasedEl.textContent = `${summary.volume_released_mcm.toLocaleString()} MCM`;
      reachLengthEl.textContent = `${summary.reach_length_km} km`;
      peakDepthEl.textContent = `${summary.peak_depth_m} m`;
      maxWidthEl.textContent = `${summary.max_flood_width_km} km`;

      exportLink.href = `/api/simulation/${summary.simulation_id}/export.geojson`;
      exportLink.style.display = "inline-block";
      reportLink.style.display = "inline-block";

      timelineSlider.max = currentTimesteps.length - 1;
      timelineSlider.value = 0;
      timelineSlider.disabled = false;
      playBtn.disabled = false;
      timeTotal.textContent = fmtMinSec(currentTimesteps[currentTimesteps.length - 1].t_min);

      floodEntity = viewer.entities.add({
        polygon: {
          hierarchy: new Cesium.CallbackProperty(() => currentPolygonHierarchy(), false),
          material: Cesium.Color.fromCssColorString("#4fd1c1").withAlpha(0.45),
          outline: true,
          outlineColor: Cesium.Color.fromCssColorString("#4fd1c1"),
          heightReference: Cesium.HeightReference.CLAMP_TO_GROUND,
        },
      });

      // Trajectory: a bright line from the dam to wherever the flood
      // front has reached so far, plus a marker riding at its tip. Both
      // read from CallbackProperty so the timeline slider and the play
      // loop just update `active*` state and the scene follows.
      traveledEntity = viewer.entities.add({
        polyline: {
          positions: new Cesium.CallbackProperty(() => activeTraveledPositions, false),
          width: 4,
          material: Cesium.Color.fromCssColorString("#e0a23a"),
          clampToGround: true,
        },
      });

      frontEntity = viewer.entities.add({
        position: new Cesium.CallbackProperty(() => activeFrontPosition, false),
        point: {
          pixelSize: 12,
          color: Cesium.Color.fromCssColorString("#e0a23a"),
          outlineColor: Cesium.Color.fromCssColorString("#060f10"),
          outlineWidth: 2,
          heightReference: Cesium.HeightReference.CLAMP_TO_GROUND,
        },
      });

      renderTimestep(0);
      setStatus("ready", `ready — ${summary.dam_name}, breach ${Math.round(summary.breach_fraction * 100)}%`);
    } catch (err) {
      console.error(err);
      setStatus("idle", `error — ${err.message}`);
    } finally {
      runBtn.disabled = false;
    }
  }

  let activePolygonRing = null;

  function currentPolygonHierarchy() {
    if (!activePolygonRing) return undefined;
    const flat = [];
    for (const [lon, lat] of activePolygonRing) flat.push(lon, lat);
    return new Cesium.PolygonHierarchy(Cesium.Cartesian3.fromDegreesArray(flat));
  }

  // Mirrors simulation.py's truncate_path: the leading sub-path of a
  // lon/lat polyline covering the given fraction (0-1) of its length.
  function haversineKm(lon1, lat1, lon2, lat2) {
    const R = 6371.0;
    const toRad = (d) => (d * Math.PI) / 180;
    const dphi = toRad(lat2 - lat1);
    const dlambda = toRad(lon2 - lon1);
    const a =
      Math.sin(dphi / 2) ** 2 +
      Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dlambda / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(a));
  }

  function truncatedPath(path, frac) {
    frac = Math.max(0, Math.min(1, frac));
    let total = 0;
    for (let i = 0; i < path.length - 1; i++) {
      total += haversineKm(path[i][0], path[i][1], path[i + 1][0], path[i + 1][1]);
    }
    if (total === 0 || frac <= 0) return [path[0]];
    const target = total * frac;
    let accumulated = 0;
    const result = [path[0]];
    for (let i = 0; i < path.length - 1; i++) {
      const segLen = haversineKm(path[i][0], path[i][1], path[i + 1][0], path[i + 1][1]);
      if (accumulated + segLen >= target) {
        const remain = target - accumulated;
        const t = segLen > 0 ? remain / segLen : 0;
        const x = path[i][0] + t * (path[i + 1][0] - path[i][0]);
        const y = path[i][1] + t * (path[i + 1][1] - path[i][1]);
        result.push([x, y]);
        return result;
      }
      accumulated += segLen;
      result.push(path[i + 1]);
    }
    return path;
  }

  function renderTimestep(i) {
    if (!currentTimesteps || !currentTimesteps[i]) return;
    const ts = currentTimesteps[i];

    activePolygonRing = ts.polygon ? ts.polygon.coordinates[0] : null;

    if (currentDam) {
      const traveled = truncatedPath(currentDam.downstream_path, ts.frac_traveled);
      const flat = [];
      for (const [lon, lat] of traveled) flat.push(lon, lat);
      activeTraveledPositions = Cesium.Cartesian3.fromDegreesArray(flat);
      activeFrontPosition = Cesium.Cartesian3.fromDegrees(ts.front_lon, ts.front_lat);
    }

    liveT.textContent = `${ts.t_min} min`;
    liveQ.textContent = `${ts.discharge_m3s.toLocaleString()} m³/s`;
    liveArea.textContent = `${ts.inundated_area_km2} km²`;
    liveDepth.textContent = `${ts.depth_m} m`;
    liveFront.textContent = `${Math.round(ts.frac_traveled * 100)}% of reach`;

    timeLabel.textContent = fmtMinSec(ts.t_min);
    timelineSlider.value = i;
  }

  timelineSlider.addEventListener("input", (e) => {
    stopPlayback();
    renderTimestep(parseInt(e.target.value, 10));
  });

  // ---- Playback -------------------------------------------------------

  playBtn.addEventListener("click", () => {
    if (playing) {
      stopPlayback();
    } else {
      startPlayback();
    }
  });

  function startPlayback() {
    if (!currentTimesteps) return;
    playing = true;
    playBtn.textContent = "❚❚";
    playTimer = setInterval(() => {
      let i = parseInt(timelineSlider.value, 10) + 1;
      if (i >= currentTimesteps.length) {
        i = 0; // loop
      }
      renderTimestep(i);
    }, 180);
  }

  function stopPlayback() {
    playing = false;
    playBtn.textContent = "▶";
    if (playTimer) {
      clearInterval(playTimer);
      playTimer = null;
    }
  }

  // ---- Situation report -------------------------------------------

  reportLink.addEventListener("click", (e) => {
    e.preventDefault();
    if (!currentSimulationId) return;
    openSituationReport(currentSimulationId);
  });

  async function openSituationReport(simId) {
    // Open the tab synchronously (before the await) so browser popup
    // blockers see it as a direct response to the click.
    const win = window.open("", "_blank");
    if (win) {
      win.document.write(
        "<p style='font-family:sans-serif;color:#666;padding:24px;'>Generating situation report…</p>"
      );
    }
    try {
      const res = await fetch(`/api/simulation/${simId}/situation_report`);
      if (!res.ok) throw new Error((await res.json()).error || "situation_report failed");
      const report = await res.json();
      if (win) {
        win.document.open();
        win.document.write(renderSituationReportHtml(report));
        win.document.close();
      }
    } catch (err) {
      console.error(err);
      if (win) {
        win.document.open();
        win.document.write(
          `<p style='font-family:sans-serif;color:#a33;padding:24px;'>Could not generate situation report: ${escapeHtml(err.message)}</p>`
        );
        win.document.close();
      }
    }
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  const RISK_COLORS = {
    Low: "#3f8f6d",
    Moderate: "#b88e23",
    High: "#c2743a",
    Extreme: "#b0392f",
  };

  function fmtNum(n, digits) {
    if (n === null || n === undefined) return "—";
    return Number(n).toLocaleString(undefined, {
      maximumFractionDigits: digits === undefined ? 2 : digits,
    });
  }

  function settlementRows(rows, reached) {
    if (!rows.length) {
      return `<tr><td colspan="${reached ? 7 : 5}" class="empty">— none —</td></tr>`;
    }
    return rows
      .map((r) => {
        if (reached) {
          return `<tr>
            <td class="mono">${escapeHtml(r.estimated_arrival_hms)}</td>
            <td>${escapeHtml(r.name)}<span class="tag">${escapeHtml(r.type)}</span></td>
            <td class="mono">${fmtNum(r.distance_from_dam_km, 1)} km</td>
            <td class="mono">${r.population_estimate ? "~" + fmtNum(r.population_estimate, 0) : "—"}</td>
            <td class="mono">${fmtNum(r.discharge_at_arrival_m3s, 0)} m³/s</td>
            <td class="mono">${fmtNum(r.depth_at_arrival_m, 1)} m</td>
            <td>${r.has_river_crossing ? "<span class='flag'>⚠ crossing</span>" : "—"}</td>
          </tr>`;
        }
        return `<tr>
          <td>${escapeHtml(r.name)}<span class="tag">${escapeHtml(r.type)}</span></td>
          <td class="mono">${fmtNum(r.distance_from_dam_km, 1)} km</td>
          <td class="mono">${r.population_estimate ? "~" + fmtNum(r.population_estimate, 0) : "—"}</td>
          <td>${r.has_river_crossing ? "<span class='flag'>⚠ crossing</span>" : "—"}</td>
          <td class="dim">not reached in window</td>
        </tr>`;
      })
      .join("");
  }

  function renderSituationReportHtml(report) {
    const riskColor = RISK_COLORS[report.risk_level] || "#8a7a5e";
    const genDate = new Date(report.generated_at_utc);
    const genStr = isNaN(genDate) ? report.generated_at_utc : genDate.toUTCString();

    return `<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>Situation Report — ${escapeHtml(report.dam.name)}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
  :root {
    --ink: #2c2620; --ink-mid: #6b5f4a; --ink-low: #a99872;
    --paper: #fffefb; --line: #ddc98e; --amber: #b88e23; --teal: #2c7a71;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 28px 34px 40px;
    background: var(--paper); color: var(--ink);
    font-family: "IBM Plex Sans", -apple-system, sans-serif;
    font-size: 13.5px; line-height: 1.5;
    max-width: 900px; margin-left: auto; margin-right: auto;
  }
  .mono { font-family: "IBM Plex Mono", "SF Mono", monospace; }
  .no-print { }
  @media print { .no-print { display: none !important; } body { padding: 6mm; } }

  .toolbar { display: flex; justify-content: flex-end; margin-bottom: 14px; }
  .toolbar button {
    background: var(--teal); color: #fff; border: none; padding: 8px 16px;
    font-family: inherit; font-size: 12.5px; font-weight: 600; cursor: pointer;
    border-radius: 3px; letter-spacing: 0.02em;
  }
  .toolbar button:hover { background: #1f5951; }

  .masthead {
    display: flex; justify-content: space-between; align-items: flex-end;
    border-bottom: 3px solid var(--amber); padding-bottom: 10px; margin-bottom: 4px;
  }
  .masthead h1 { font-size: 20px; margin: 0; letter-spacing: 0.2px; }
  .masthead .brand { font-size: 11px; color: var(--ink-low); letter-spacing: 0.1em; text-transform: uppercase; }
  .subhead { font-size: 12px; color: var(--ink-mid); margin: 6px 0 20px; }

  .risk-banner {
    display: flex; align-items: center; gap: 14px;
    border: 1.5px solid ${riskColor}; background: ${riskColor}14;
    border-radius: 4px; padding: 10px 16px; margin-bottom: 20px;
  }
  .risk-banner .level {
    font-size: 15px; font-weight: 700; color: ${riskColor};
    text-transform: uppercase; letter-spacing: 0.04em; white-space: nowrap;
  }
  .risk-banner .note { font-size: 12.5px; color: var(--ink-mid); }

  h2 {
    font-size: 12px; text-transform: uppercase; letter-spacing: 0.08em;
    color: var(--ink-mid); border-bottom: 1px solid var(--line);
    padding-bottom: 5px; margin: 24px 0 10px;
  }

  .params { width: 100%; border-collapse: collapse; margin-bottom: 4px; }
  .params td { padding: 5px 10px 5px 0; font-size: 13px; }
  .params td.label { color: var(--ink-mid); width: 42%; }
  .params td.value { font-weight: 600; }

  table.assets { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  table.assets th {
    text-align: left; font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.04em;
    color: var(--ink-low); border-bottom: 1.5px solid var(--line); padding: 5px 8px;
  }
  table.assets td { padding: 6px 8px; border-bottom: 1px dotted var(--line); vertical-align: top; }
  table.assets tr:last-child td { border-bottom: none; }
  table.assets td.empty, table.assets td.dim { color: var(--ink-low); font-style: italic; }
  .tag {
    display: inline-block; margin-left: 6px; font-size: 9.5px; color: var(--ink-low);
    border: 1px solid var(--line); border-radius: 8px; padding: 1px 6px; vertical-align: middle;
  }
  .flag { color: #a33; font-weight: 600; }

  .stat-row { display: flex; gap: 24px; margin: 10px 0 4px; }
  .stat { }
  .stat .n { font-size: 20px; font-weight: 700; color: var(--teal); }
  .stat .l { font-size: 11px; color: var(--ink-mid); }

  .caveat {
    background: linear-gradient(100deg, #f6ecd6, #eddcae);
    border: 1px solid var(--amber); border-radius: 5px;
    padding: 10px 14px; font-size: 11.5px; line-height: 1.5; color: #5b4a1f;
    margin-top: 22px;
  }
  .caveat b { color: #8a5a10; }

  .footer {
    margin-top: 22px; padding-top: 10px; border-top: 1px solid var(--line);
    font-size: 10.5px; color: var(--ink-low); display: flex; justify-content: space-between;
  }
</style>
</head>
<body>

  <div class="toolbar no-print"><button onclick="window.print()">Print / Save as PDF</button></div>

  <div class="masthead">
    <h1>Situational Report — ${escapeHtml(report.dam.name)}</h1>
    <div class="brand">Inundation · dam-break scenario viewer</div>
  </div>
  <div class="subhead">
    ${escapeHtml(report.dam.river)} · ${escapeHtml(report.dam.state)}
    &nbsp;·&nbsp; generated ${escapeHtml(genStr)}
  </div>

  <div class="risk-banner">
    <div class="level">${escapeHtml(report.risk_level)} risk</div>
    <div class="note">${escapeHtml(report.risk_note)}</div>
  </div>

  <h2>Scenario parameters</h2>
  <table class="params">
    <tr><td class="label">Breach severity</td><td class="value mono">${Math.round(report.scenario.breach_fraction * 100)}% of reservoir capacity</td></tr>
    <tr><td class="label">Peak breach discharge</td><td class="value mono">${fmtNum(report.scenario.peak_discharge_m3s, 0)} m³/s</td></tr>
    <tr><td class="label">Volume released</td><td class="value mono">${fmtNum(report.scenario.volume_released_mcm, 1)} MCM</td></tr>
    <tr><td class="label">Reach length modelled</td><td class="value mono">${fmtNum(report.scenario.reach_length_km, 1)} km</td></tr>
    <tr><td class="label">Peak depth near dam</td><td class="value mono">${fmtNum(report.scenario.peak_depth_m, 1)} m</td></tr>
    <tr><td class="label">Max flood width</td><td class="value mono">${fmtNum(report.scenario.max_flood_width_km, 2)} km</td></tr>
  </table>

  <div class="stat-row">
    <div class="stat"><div class="n">${report.exposed_settlements.length}</div><div class="l">settlements reached</div></div>
    <div class="stat"><div class="n">${report.river_crossings_at_risk}</div><div class="l">river crossings at risk</div></div>
    <div class="stat"><div class="n">${report.settlements_not_reached.length}</div><div class="l">not reached in window</div></div>
  </div>

  <h2>Exposed settlements — by estimated arrival time</h2>
  <table class="assets">
    <thead><tr>
      <th>ETA</th><th>Settlement</th><th>Distance</th><th>Population (approx.)</th>
      <th>Discharge</th><th>Depth</th><th>Crossing</th>
    </tr></thead>
    <tbody>${settlementRows(report.exposed_settlements, true)}</tbody>
  </table>

  ${report.settlements_not_reached.length ? `
  <h2>Modelled settlements not reached within the simulated window</h2>
  <table class="assets">
    <thead><tr><th>Settlement</th><th>Distance</th><th>Population (approx.)</th><th>Crossing</th><th></th></tr></thead>
    <tbody>${settlementRows(report.settlements_not_reached, false)}</tbody>
  </table>` : ""}

  <div class="caveat">
    <b>Data &amp; model status.</b> ${escapeHtml(report.data_caveat)} Breach peak uses the
    Froehlich (1995) regression; routing is Muskingum-Cunge with per-segment Manning's-equation
    celerity — a 1D lumped approximation pending the DEM-driven SPH + Delft3D core described in
    the project README.
  </div>

  <div class="footer">
    <span>Inundation — SIH26161 prototype</span>
    <span class="mono">dam_id: ${escapeHtml(report.dam.id)}</span>
  </div>

</body>
</html>`;
  }

  // ---- Boot -------------------------------------------------------

  loadDams();
})();
