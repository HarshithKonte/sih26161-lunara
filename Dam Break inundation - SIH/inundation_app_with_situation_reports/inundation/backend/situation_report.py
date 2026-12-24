"""
situation_report.py — builds a structured Situational Report from a
completed simulation run.

The report packages what the dashboard already computes (scenario
parameters, peak hydraulics from `simulation.start_simulation()`) with
one new piece of analysis: which downstream settlements the flood
front reaches within the simulated window, roughly when, and a simple
risk-priority label — the shape a HADR team would actually want on a
single printable page, per the deck's "Export & Reporting" claim.

# REPLACE / honest scope note: `downstream_assets` in dams_data.json
# are hand-placed at real town locations along the modelled reach
# (matched to real town coordinates where the path waypoints already
# sit on them -- see each dam's own `notes` field) with rounded,
# order-of-magnitude population figures for scenario prioritization
# only, not sourced from a census or exposure GIS layer. "Exposed"
# here means "the routed flood front's along-reach position has
# reached this waypoint's chainage" -- a 1D corridor proxy consistent
# with the rest of this prototype's routing model, not a real
# intersection against the flood polygon's cross-reach extent or a
# terrain-aware inundation-depth-at-structure calculation. A
# production version would ingest a real settlements/roads layer
# (e.g. Bhuvan / OpenStreetMap administrative + road-network data) and
# intersect it against the actual flood polygon instead of this
# waypoint-based proxy. Wiring in real exposure data does not require
# touching this module's shape -- only how `dam["downstream_assets"]`
# gets populated.

The single entry point other code should call is
`build_situation_report()`, which returns one JSON-serializable dict.
"""

import datetime

from simulation import build_segments, waypoint_cum_km

# Peak-discharge bands used only to prioritize attention across
# scenarios/dams at a glance -- a simple heuristic keyed off this
# prototype's own Froehlich-regression peak discharge, not a
# validated dam-safety hazard classification (no official Indian
# hazard-potential scheme is being represented here).
RISK_BANDS = (
    (20000.0, "Extreme"),
    (5000.0, "High"),
    (1000.0, "Moderate"),
    (0.0, "Low"),
)


def _risk_band(peak_discharge_m3s):
    for threshold, label in RISK_BANDS:
        if peak_discharge_m3s >= threshold:
            return label
    return "Low"


def _fmt_hms(t_min):
    total_s = round(t_min * 60)
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def build_situation_report(dam, breach_fraction, summary, timesteps):
    """
    dam        — a dams_data.json entry (dict)
    breach_fraction — the scenario's breach_fraction (0-1)
    summary    — the summary dict from simulation.start_simulation()
                 (peak_discharge_m3s, volume_released_mcm,
                 reach_length_km, peak_depth_m, max_flood_width_km)
    timesteps  — the per-timestep list from simulation.start_simulation()

    Returns a JSON-serializable dict; see module docstring for the
    exposure-modelling caveat.
    """
    segments = build_segments(dam)
    cum_km = waypoint_cum_km(segments)
    reach_length_km = summary.get("reach_length_km") or (cum_km[-1] if cum_km else 0.0)

    assets = dam.get("downstream_assets", [])
    exposed, not_reached = [], []

    for asset in assets:
        idx = min(asset["waypoint_index"], len(cum_km) - 1)
        distance_km = cum_km[idx]
        target_frac = (distance_km / reach_length_km) if reach_length_km > 0 else 1.0

        arrival_ts = next((ts for ts in timesteps if ts["frac_traveled"] >= target_frac), None)

        record = {
            "name": asset["name"],
            "type": asset.get("type", "settlement"),
            "distance_from_dam_km": round(distance_km, 1),
            "population_estimate": asset.get("population_estimate"),
            "has_river_crossing": bool(asset.get("has_river_crossing", False)),
        }

        if arrival_ts:
            record.update({
                "status": "reached",
                "estimated_arrival_min": arrival_ts["t_min"],
                "estimated_arrival_hms": _fmt_hms(arrival_ts["t_min"]),
                "discharge_at_arrival_m3s": arrival_ts["discharge_m3s"],
                "depth_at_arrival_m": arrival_ts["depth_m"],
            })
            exposed.append(record)
        else:
            record["status"] = "not reached within simulated window"
            not_reached.append(record)

    exposed.sort(key=lambda r: r["estimated_arrival_min"])
    river_crossings_at_risk = sum(1 for r in exposed if r["has_river_crossing"])

    risk_level = _risk_band(summary.get("peak_discharge_m3s", 0.0))
    if assets and not exposed:
        risk_note = (
            "peak discharge alone puts this scenario in the "
            f"{risk_level.lower()} band, but no modelled downstream settlement "
            "is reached within the simulated window"
        )
    elif assets:
        risk_note = f"{len(exposed)} of {len(assets)} modelled downstream settlement(s) reached"
    else:
        risk_note = "no downstream settlements are modelled for this dam yet"

    return {
        "generated_at_utc": datetime.datetime.now(datetime.timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z"),
        "dam": {
            "id": dam["id"],
            "name": dam["name"],
            "river": dam["river"],
            "state": dam["state"],
            "lat": dam["lat"],
            "lon": dam["lon"],
        },
        "scenario": {
            "breach_fraction": breach_fraction,
            "peak_discharge_m3s": summary.get("peak_discharge_m3s"),
            "volume_released_mcm": summary.get("volume_released_mcm"),
            "reach_length_km": summary.get("reach_length_km"),
            "peak_depth_m": summary.get("peak_depth_m"),
            "max_flood_width_km": summary.get("max_flood_width_km"),
        },
        "risk_level": risk_level,
        "risk_note": risk_note,
        "exposed_settlements": exposed,
        "settlements_not_reached": not_reached,
        "river_crossings_at_risk": river_crossings_at_risk,
        "data_caveat": (
            "Downstream settlements are hand-placed at real town locations "
            "along the modelled reach, with rounded population figures for "
            "scenario prioritization only -- not sourced from a census or "
            "GIS exposure layer. “Reached” means the routed flood "
            "front's along-reach position has passed this town's chainage "
            "within the simulated window, not an intersection with the "
            "actual flood polygon or a validated inundation-depth-at-"
            "structure calculation. This report is a prototype scenario-"
            "comparison aid, not a substitute for a validated hydraulic "
            "study or an official hazard classification."
        ),
    }
