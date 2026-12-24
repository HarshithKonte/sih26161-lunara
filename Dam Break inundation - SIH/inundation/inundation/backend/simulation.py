"""
simulation.py — Breach hydrograph, flow routing, depth estimation and
flood-footprint model for the Inundation prototype.

This module is the seam described in the README: everything here is a
physically-motivated approximation of the real hydrodynamic core (SPH
near-field + Delft3D reach-scale routing on a surveyed DEM). It has been
upgraded from a single-number "fixed celerity + linear attenuation" stub
to a per-segment model that is much closer to what an actual dam-safety
routing study would use as a first cut, while still being explicit about
what a full 2D solve would add. Each remaining approximation is marked
with a `# REPLACE:` comment naming what should go in its place.

What this version adds over the previous stub:

  * Flow routing — Muskingum-Cunge routing (Cunge, 1969), a standard
    diffusive-wave method used operationally in flood forecasting. Each
    reach segment gets its own wave celerity from Manning's equation
    driven by that segment's own bed slope, roughness and channel width
    (derived from the dam's per-waypoint elevation/terrain profile),
    instead of one constant celerity + linear attenuation for the whole
    river.
  * Depth estimation — normal flow depth at every waypoint and timestep
    is solved from Manning's equation (rectangular-channel
    approximation) rather than assumed away. Depth then drives width, so
    the two are physically linked instead of width alone following a
    discharge power law.
  * Flood-footprint accuracy — flood width is no longer a single number
    applied uniformly along the whole visible reach. It is computed
    per-waypoint from local depth and the local terrain's confinement
    (gorge/valley/hills/plains), so the polygon narrows through gorges
    and widens across floodplains, and the flood front position comes
    from where the routed hydrograph actually exceeds an arrival
    threshold rather than an assumed constant wave speed.

The single entry point other code should call is `start_simulation()`,
which returns the same per-timestep shape as before (plus a few extra
physically-grounded fields) — so swapping the internals here for a real
SPH + Delft3D pipeline still never requires touching app.py, index.html,
or app.js.
"""

import math

# ---------------------------------------------------------------------------
# Geometry helpers (pure Python — no GIS deps, so this drops in anywhere)
# ---------------------------------------------------------------------------

EARTH_RADIUS_KM = 6371.0


def haversine_km(lon1, lat1, lon2, lat2):
    """Great-circle distance between two lon/lat points, in km."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def path_length_km(path):
    """Total length of a lon/lat polyline, in km."""
    return sum(
        haversine_km(path[i][0], path[i][1], path[i + 1][0], path[i + 1][1])
        for i in range(len(path) - 1)
    )


def buffer_polygon_km(path_coords, half_widths_km):
    """
    Builds a ribbon polygon around a lon/lat polyline by offsetting each
    vertex perpendicular to the local path direction. `half_widths_km`
    may be a single number (constant width, kept for callers that don't
    need per-vertex variation) or a list matching `path_coords` in
    length, giving each vertex its own half-width — this is what lets
    the flood polygon narrow through a gorge and widen across a
    floodplain instead of tracing a constant-width tube.

    # REPLACE: still a geometric offset from the centerline, not a
    # terrain-following inundation boundary. Once real depth grids exist
    # (SPH near-field + Delft3D reach-scale), replace this with the
    # actual wet/dry raster boundary — e.g. contour a depth raster with
    # `rasterio` + `shapely` — and drape it as a raster overlay /
    # deforming mesh in Cesium instead of a flat polygon.
    """
    if len(path_coords) < 2:
        return None

    n = len(path_coords)
    if isinstance(half_widths_km, (int, float)):
        half_widths = [half_widths_km] * n
    else:
        half_widths = list(half_widths_km)
        if len(half_widths) < n:
            half_widths += [half_widths[-1]] * (n - len(half_widths))

    lat0 = path_coords[0][1]
    km_per_deg_lat = 111.32
    km_per_deg_lon = 111.32 * math.cos(math.radians(lat0)) or 1e-9

    left_side, right_side = [], []
    for i in range(n):
        if i == 0:
            dx = path_coords[1][0] - path_coords[0][0]
            dy = path_coords[1][1] - path_coords[0][1]
        elif i == n - 1:
            dx = path_coords[i][0] - path_coords[i - 1][0]
            dy = path_coords[i][1] - path_coords[i - 1][1]
        else:
            dx = path_coords[i + 1][0] - path_coords[i - 1][0]
            dy = path_coords[i + 1][1] - path_coords[i - 1][1]

        dx_km = dx * km_per_deg_lon
        dy_km = dy * km_per_deg_lat
        length = math.hypot(dx_km, dy_km)
        if length == 0:
            perp_x_km, perp_y_km = 0.0, 0.0
        else:
            perp_x_km = -dy_km / length
            perp_y_km = dx_km / length

        half_w = max(half_widths[i], 0.005)
        offset_lon = perp_x_km * half_w / km_per_deg_lon
        offset_lat = perp_y_km * half_w / km_per_deg_lat

        lon, lat = path_coords[i][0], path_coords[i][1]
        left_side.append([lon + offset_lon, lat + offset_lat])
        right_side.append([lon - offset_lon, lat - offset_lat])

    ring = left_side + right_side[::-1] + [left_side[0]]
    return {"type": "Polygon", "coordinates": [ring]}


# ---------------------------------------------------------------------------
# Reach geometry & terrain parameters
# ---------------------------------------------------------------------------
# Manning's n, bankfull channel dimensions, and floodplain confinement by
# terrain class. Values are standard textbook ranges (Chow, "Open-Channel
# Hydraulics") for the class of river each label describes, not a
# site-specific survey:
#   gorge  — steep, boulder-bed mountain reach, valley walls hard against
#            the channel (e.g. the Sutlej gorge below Bhakra, the
#            Bhagirathi above Devprayag).
#   valley — confined but not sheer; a narrow dun/valley floor.
#   hills  — foothill reach easing out of confinement.
#   plains — wide alluvial floodplain (e.g. the Punjab plains, the
#            Mahanadi/Ganga plains) able to spread far under a severe
#            breach.
TERRAIN_PARAMS = {
    "gorge":  {"n": 0.045, "bankfull_width_m": 80,  "bankfull_depth_m": 4.0, "floodplain_max_width_m": 300},
    "valley": {"n": 0.040, "bankfull_width_m": 150, "bankfull_depth_m": 3.0, "floodplain_max_width_m": 1200},
    "hills":  {"n": 0.035, "bankfull_width_m": 200, "bankfull_depth_m": 2.5, "floodplain_max_width_m": 2500},
    "plains": {"n": 0.030, "bankfull_width_m": 300, "bankfull_depth_m": 2.0, "floodplain_max_width_m": 9000},
}
DEFAULT_TERRAIN = "valley"
OVERBANK_SPREAD_RATE = 0.8  # per metre of overbank depth; higher = floodplain width saturates faster


def _fallback_elevation_profile(dam):
    """
    # REPLACE: real per-waypoint elevation from a DEM-derived long
    # profile (Bhoonidhi / CartoDEM / SRTM 30m).
    Used only if a dam entry doesn't carry its own elevation_m array —
    synthesizes a monotonically descending profile from the dam's crest
    height down to an assumed base level, so the routing/depth model
    degrades gracefully instead of failing.
    """
    path = dam["downstream_path"]
    top = dam["crest_elevation_m"] - dam["dam_height_m"]
    bottom = max(top - 250.0, 10.0)
    cum = [0.0]
    for i in range(len(path) - 1):
        cum.append(cum[-1] + haversine_km(path[i][0], path[i][1], path[i + 1][0], path[i + 1][1]))
    total = cum[-1] or 1.0
    return [top - (top - bottom) * (c / total) for c in cum]


def build_segments(dam):
    """
    Precompute per-segment (between consecutive waypoints) physical
    properties used for Manning's-equation depth/velocity and
    Muskingum-Cunge routing: length, bed slope, roughness, bankfull
    channel width/depth, and floodplain confinement.
    """
    path = dam["downstream_path"]
    elevations = dam.get("elevation_m") or _fallback_elevation_profile(dam)
    terrains = dam.get("terrain") or [DEFAULT_TERRAIN] * len(path)

    segments = []
    cum_km = 0.0
    for i in range(len(path) - 1):
        seg_len_km = haversine_km(path[i][0], path[i][1], path[i + 1][0], path[i + 1][1])
        seg_len_km = max(seg_len_km, 1e-4)
        drop_m = elevations[i] - elevations[i + 1]
        slope = max(drop_m, 0.5) / (seg_len_km * 1000.0)  # floor avoids zero/adverse slope
        terrain = terrains[i] if i < len(terrains) else DEFAULT_TERRAIN
        params = TERRAIN_PARAMS.get(terrain, TERRAIN_PARAMS[DEFAULT_TERRAIN])
        segments.append({
            "start_km": cum_km,
            "end_km": cum_km + seg_len_km,
            "length_km": seg_len_km,
            "slope": slope,
            "terrain": terrain,
            **params,
        })
        cum_km += seg_len_km
    return segments


def waypoint_cum_km(segments):
    """Cumulative distance (km) from the dam to each waypoint (including waypoint 0 = 0)."""
    cum = [0.0]
    for seg in segments:
        cum.append(seg["end_km"])
    return cum


# ---------------------------------------------------------------------------
# Manning's-equation depth & velocity
# ---------------------------------------------------------------------------

def manning_normal_depth(discharge_m3s, width_m, slope, n, max_depth_m=200.0):
    """
    Solve Manning's equation for normal flow depth in a rectangular
    channel: Q = (1/n) * A * R^(2/3) * S^(1/2), with A = width*depth and
    R = A / (width + 2*depth) (wetted perimeter of a rectangle). Solved
    by bisection since Q is monotonically increasing in depth.

    # REPLACE: a rectangular-channel Manning solve is a 1D lumped
    # approximation; a real solve would use surveyed cross-sections at
    # each chainage (or just take depth directly from the SPH/Delft3D
    # output grid).
    """
    if discharge_m3s <= 0 or width_m <= 0 or slope <= 0:
        return 0.0

    def q_of_depth(d):
        area = width_m * d
        perimeter = width_m + 2 * d
        r = area / perimeter if perimeter > 0 else 0.0
        return (1.0 / n) * area * (r ** (2.0 / 3.0)) * (slope ** 0.5)

    lo, hi = 0.0, max_depth_m
    for _ in range(50):
        mid = 0.5 * (lo + hi)
        if q_of_depth(mid) < discharge_m3s:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def node_depth_and_width(discharge_m3s, segment):
    """
    Depth from Manning's equation, then width from how far that depth
    sits above the segment's assumed bankfull depth: in-bank flow stays
    at the channel's bankfull width; overbank flow spreads toward the
    terrain class's floodplain width, saturating with overbank depth
    (steep valley walls in a gorge cap the spread hard; a floodplain
    keeps opening up).
    """
    depth_m = manning_normal_depth(discharge_m3s, segment["bankfull_width_m"], segment["slope"], segment["n"])
    bankfull_depth = segment["bankfull_depth_m"]
    if depth_m <= bankfull_depth:
        width_m = segment["bankfull_width_m"]
    else:
        overbank = depth_m - bankfull_depth
        spread = 1 - math.exp(-OVERBANK_SPREAD_RATE * overbank)
        width_m = segment["bankfull_width_m"] + (segment["floodplain_max_width_m"] - segment["bankfull_width_m"]) * spread
    return depth_m, width_m


# ---------------------------------------------------------------------------
# Breach hydrology
# ---------------------------------------------------------------------------

def froehlich_peak_discharge(volume_m3, breach_height_m):
    """
    Froehlich (1995) peak breach discharge regression:
        Qp = 0.607 * Vw^0.295 * hb^1.24
    A standard first-cut empirical breach model in dam-safety literature.
    Vw in m^3, hb in m, Qp in m^3/s.
    """
    return 0.607 * (volume_m3 ** 0.295) * (breach_height_m ** 1.24)


def build_hydrograph(peak_discharge, duration_min, n_points=60):
    """
    # REPLACE: with a full parametric breach model (Froehlich's full
    # method, or NWS BREACH) driven by crest length and breach growth
    # time, rather than this triangular-rise / exponential-recession
    # shape keyed off a single peak value.
    """
    t_peak = duration_min * 0.25
    times, hydro = [], []
    for i in range(n_points):
        t = i * duration_min / (n_points - 1)
        if t <= t_peak:
            q = peak_discharge * (t / t_peak) if t_peak > 0 else peak_discharge
        else:
            q = peak_discharge * math.exp(-2.2 * (t - t_peak) / max(1e-6, duration_min - t_peak))
        times.append(t)
        hydro.append(q)
    return times, hydro


def interp_series(times, values, t):
    """Linear interpolation of a (times, values) series at time t."""
    if t <= times[0]:
        return values[0]
    if t >= times[-1]:
        return values[-1]
    for i in range(len(times) - 1):
        if times[i] <= t <= times[i + 1]:
            span = times[i + 1] - times[i]
            frac = (t - times[i]) / span if span > 0 else 0
            return values[i] + frac * (values[i + 1] - values[i])
    return values[-1]


# ---------------------------------------------------------------------------
# Muskingum-Cunge flow routing
# ---------------------------------------------------------------------------

def route_hydrograph(segments, hydro_times, hydro_values, sim_duration_min, dt_route_min=1.0):
    """
    Routes the breach hydrograph downstream through each reach segment
    in turn using Muskingum-Cunge (Cunge, 1969) — a diffusive-wave
    routing scheme standard in operational flood forecasting, computed
    here with per-segment parameters (celerity from Manning's equation
    on that segment's own slope/roughness/width) rather than one
    constant celerity + linear attenuation for the whole river. This
    naturally reproduces both translation (travel time) and attenuation
    (peak reduction / hydrograph spreading) from real channel physics
    instead of two independently-tuned constants.

    # REPLACE: Muskingum-Cunge is a lumped 1D diffusive-wave
    # approximation with constant-in-time parameters per event; a real
    # reach-scale solve would run Delft3D-FLOW / D-Flow FM (full
    # Saint-Venant / shallow-water) on DEM-derived bathymetry, seeded by
    # the SPH near-field surge at the breach.

    Returns (node_times, node_hydrographs) where node_hydrographs[j] is
    the discharge series (m^3/s) at waypoint j (node 0 = the dam).
    """
    n_route = max(int(round(sim_duration_min / dt_route_min)) + 1, 2)
    node_times = [i * dt_route_min for i in range(n_route)]
    inflow = [interp_series(hydro_times, hydro_values, t) for t in node_times]

    node_hydrographs = [inflow]
    current = inflow
    dt_s = dt_route_min * 60.0

    for seg in segments:
        peak_q = max(max(current), 1e-3)
        depth = max(manning_normal_depth(peak_q, seg["bankfull_width_m"], seg["slope"], seg["n"]), 0.05)
        velocity = max(peak_q / (seg["bankfull_width_m"] * depth), 0.1)
        celerity = max((5.0 / 3.0) * velocity, 0.2)  # wide-channel Manning kinematic celerity, c ~ (5/3)V

        dx_m = seg["length_km"] * 1000.0
        K = dx_m / celerity
        denom_x = seg["bankfull_width_m"] * seg["slope"] * celerity * dx_m
        X = 0.5 * (1 - peak_q / denom_x) if denom_x > 1e-9 else 0.2
        X = max(0.0, min(0.5, X))

        denom = K - K * X + 0.5 * dt_s
        if abs(denom) < 1e-6:
            denom = 1e-6
        c0 = (-K * X + 0.5 * dt_s) / denom
        c1 = (K * X + 0.5 * dt_s) / denom
        c2 = (K - K * X - 0.5 * dt_s) / denom
        # Numerical guard: keeps the explicit scheme well-behaved even
        # if dt_route is coarse relative to this segment's own travel
        # time, without needing an adaptive timestep per segment.
        c0, c1, c2 = (max(-0.5, min(1.5, c)) for c in (c0, c1, c2))
        total = c0 + c1 + c2
        if abs(total) > 1e-6:
            c0, c1, c2 = c0 / total, c1 / total, c2 / total

        outflow = [current[0]]
        for i in range(1, len(current)):
            o = c0 * current[i] + c1 * current[i - 1] + c2 * outflow[i - 1]
            outflow.append(max(0.0, o))
        node_hydrographs.append(outflow)
        current = outflow

    return node_times, node_hydrographs


# ---------------------------------------------------------------------------
# Top-level entry point
# ---------------------------------------------------------------------------

def start_simulation(dam, breach_fraction, n_steps=48, sim_duration_min=240):
    """
    Run a full scenario for `dam` (a dict from dams_data.json) at the
    given breach_fraction (0-1, fraction of reservoir capacity assumed
    released). Returns (timesteps, summary) where:

      timesteps — list of {t_min, discharge_m3s, polygon,
                  inundated_area_km2, front_lon, front_lat,
                  frac_traveled, depth_m, front_width_m} in the shape
                  the API/frontend expect (depth_m/front_width_m are new
                  fields, additive so nothing existing breaks).
      summary   — {peak_discharge_m3s, volume_released_mcm,
                   reach_length_km, peak_depth_m, max_flood_width_km}

    # REPLACE (the actual scope of the PS): swap this function's body to
    # 1) pull downstream_path/elevation from a DEM-derived centerline +
    #    a proper parametric breach hydrograph, 2) run
    #    DualSPHysics/SPlisHSPlasH for the near-field surge, 3) feed that
    #    into Delft3D-FLOW / D-Flow FM for reach-scale propagation on DEM
    #    bathymetry, and 4) post-process into this same per-timestep
    #    shape.
    """
    path = dam["downstream_path"]
    segments = build_segments(dam)
    reach_length_km = path_length_km(path)
    cum_km = waypoint_cum_km(segments)

    volume_mcm = dam["reservoir_capacity_mcm"] * breach_fraction
    volume_m3 = volume_mcm * 1e6
    # Deeper breaches for more severe scenarios: interpolate between a
    # shallow partial breach and a near-full-height catastrophic one.
    breach_height_m = dam["dam_height_m"] * (0.25 + 0.65 * breach_fraction)

    peak_discharge = froehlich_peak_discharge(volume_m3, breach_height_m)
    hydro_duration_min = sim_duration_min * 0.55
    hydro_times, hydro_values = build_hydrograph(peak_discharge, hydro_duration_min, n_points=max(n_steps, 40))

    node_times, node_hydrographs = route_hydrograph(segments, hydro_times, hydro_values, sim_duration_min)

    def discharge_at(node_idx, t_min):
        return interp_series(node_times, node_hydrographs[node_idx], t_min)

    def segment_for_node(node_idx):
        return segments[min(node_idx, len(segments) - 1)]

    arrival_threshold = max(2.0, 0.005 * peak_discharge)

    timesteps = []
    max_flood_width_km = 0.0
    dam_peak_depth_m, _ = node_depth_and_width(peak_discharge, segments[0])
    dt = sim_duration_min / (n_steps - 1)

    for i in range(n_steps):
        t_min = i * dt

        node_q = [discharge_at(j, t_min) for j in range(len(path))]

        # Flood front: furthest waypoint whose routed discharge has
        # crossed the arrival threshold, with a linear sub-segment
        # interpolation toward the next waypoint so the front moves
        # smoothly rather than jumping waypoint-to-waypoint.
        front_idx = 0
        for j in range(len(path)):
            if node_q[j] > arrival_threshold:
                front_idx = j
        frac_extra = 0.0
        if front_idx + 1 < len(path) and node_q[front_idx + 1] > 0:
            frac_extra = max(0.0, min(1.0, node_q[front_idx + 1] / arrival_threshold))

        if front_idx + 1 < len(path):
            flon = path[front_idx][0] + frac_extra * (path[front_idx + 1][0] - path[front_idx][0])
            flat = path[front_idx][1] + frac_extra * (path[front_idx + 1][1] - path[front_idx][1])
            local_distance_km = cum_km[front_idx] + frac_extra * (cum_km[front_idx + 1] - cum_km[front_idx])
            front_q = node_q[front_idx] + frac_extra * (node_q[front_idx + 1] - node_q[front_idx])
        else:
            flon, flat = path[front_idx][0], path[front_idx][1]
            local_distance_km = cum_km[front_idx]
            front_q = node_q[front_idx]

        frac_traveled = (local_distance_km / reach_length_km) if reach_length_km > 0 else 1.0
        front_depth_m, front_width_m = node_depth_and_width(front_q, segment_for_node(front_idx))

        # Variable-width flood polygon: each waypoint up to the front
        # gets its own depth-and-terrain-derived half-width, plus the
        # interpolated front point, so the ribbon narrows through gorges
        # and widens across floodplains instead of tracing one constant
        # width for the whole visible reach.
        sub_path = [path[j] for j in range(front_idx + 1)]
        half_widths_km = []
        seg_lengths_km = []
        area_km2 = 0.0
        for j in range(front_idx + 1):
            _, w_m = node_depth_and_width(node_q[j], segment_for_node(j))
            half_widths_km.append((w_m / 1000.0) / 2.0)
            max_flood_width_km = max(max_flood_width_km, w_m / 1000.0)
        if front_idx + 1 < len(path):
            sub_path = sub_path + [[flon, flat]]
            half_widths_km.append((front_width_m / 1000.0) / 2.0)
        max_flood_width_km = max(max_flood_width_km, front_width_m / 1000.0)

        for j in range(len(sub_path) - 1):
            seg_km = haversine_km(sub_path[j][0], sub_path[j][1], sub_path[j + 1][0], sub_path[j + 1][1])
            area_km2 += (half_widths_km[j] + half_widths_km[j + 1]) * seg_km  # (2*avg_half_width)*length = avg_width*length

        polygon = buffer_polygon_km(sub_path, half_widths_km) if len(sub_path) >= 2 else None

        timesteps.append({
            "t_min": round(t_min, 1),
            "discharge_m3s": round(front_q, 1),
            "polygon": polygon,
            "inundated_area_km2": round(area_km2, 3),
            "front_lon": round(flon, 6),
            "front_lat": round(flat, 6),
            "frac_traveled": round(frac_traveled, 4),
            "depth_m": round(front_depth_m, 2),
            "front_width_m": round(front_width_m, 1),
        })

    summary = {
        "peak_discharge_m3s": round(peak_discharge, 1),
        "volume_released_mcm": round(volume_mcm, 1),
        "reach_length_km": round(reach_length_km, 2),
        "peak_depth_m": round(dam_peak_depth_m, 2),
        "max_flood_width_km": round(max_flood_width_km, 3),
    }
    return timesteps, summary
