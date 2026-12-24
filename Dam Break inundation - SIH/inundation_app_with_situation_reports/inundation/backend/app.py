"""
app.py — Flask API + static frontend server for the Inundation prototype.

Endpoints:
  GET  /api/dams                          list of available dam/river cases
  POST /api/simulate                      {dam_id, breach_fraction} -> run a
                                           scenario, return simulation_id +
                                           summary stats
  GET  /api/simulation/<id>                full per-timestep series
  GET  /api/simulation/<id>/export.geojson flood extent as a GeoJSON
                                           FeatureCollection
  GET  /api/simulation/<id>/situation_report
                                           structured situational report:
                                           scenario params, exposed
                                           downstream settlements + ETA,
                                           risk level (see
                                           situation_report.py)

Simulations are held in memory (a dict keyed by simulation_id) — fine for
a demo/prototype; swap for real storage if this needs to survive restarts
or run behind multiple workers.
"""

import json
import os
import uuid

from flask import Flask, jsonify, request, send_from_directory

import simulation
import situation_report

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.join(BASE_DIR, "..", "frontend")

app = Flask(__name__, static_folder=FRONTEND_DIR, static_url_path="")

with open(os.path.join(BASE_DIR, "dams_data.json")) as f:
    DAMS = {d["id"]: d for d in json.load(f)["dams"]}

SIMULATIONS = {}


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/api/dams")
def get_dams():
    return jsonify(list(DAMS.values()))


@app.route("/api/simulate", methods=["POST"])
def simulate():
    data = request.get_json(force=True, silent=True) or {}
    dam_id = data.get("dam_id")
    try:
        breach_fraction = float(data.get("breach_fraction", 0.5))
    except (TypeError, ValueError):
        return jsonify({"error": "breach_fraction must be a number"}), 400
    breach_fraction = max(0.05, min(1.0, breach_fraction))

    dam = DAMS.get(dam_id)
    if not dam:
        return jsonify({"error": f"Unknown dam_id '{dam_id}'"}), 404

    timesteps, summary = simulation.start_simulation(dam, breach_fraction)

    sim_id = str(uuid.uuid4())
    SIMULATIONS[sim_id] = {
        "simulation_id": sim_id,
        "dam_id": dam_id,
        "dam_name": dam["name"],
        "breach_fraction": breach_fraction,
        "timesteps": timesteps,
        "summary": summary,
    }

    return jsonify({
        "simulation_id": sim_id,
        "dam_id": dam_id,
        "dam_name": dam["name"],
        "breach_fraction": breach_fraction,
        "n_timesteps": len(timesteps),
        **summary,
    })


@app.route("/api/simulation/<sim_id>")
def get_simulation(sim_id):
    sim = SIMULATIONS.get(sim_id)
    if not sim:
        return jsonify({"error": "simulation not found"}), 404
    return jsonify(sim)


@app.route("/api/simulation/<sim_id>/export.geojson")
def export_geojson(sim_id):
    sim = SIMULATIONS.get(sim_id)
    if not sim:
        return jsonify({"error": "simulation not found"}), 404

    features = []
    for ts in sim["timesteps"]:
        if ts["polygon"]:
            features.append({
                "type": "Feature",
                "geometry": ts["polygon"],
                "properties": {
                    "t_min": ts["t_min"],
                    "discharge_m3s": ts["discharge_m3s"],
                    "inundated_area_km2": ts["inundated_area_km2"],
                },
            })

    feature_collection = {
        "type": "FeatureCollection",
        "properties": {
            "dam_id": sim["dam_id"],
            "dam_name": sim["dam_name"],
            "breach_fraction": sim["breach_fraction"],
        },
        "features": features,
    }
    return jsonify(feature_collection)


@app.route("/api/simulation/<sim_id>/situation_report")
def get_situation_report(sim_id):
    sim = SIMULATIONS.get(sim_id)
    if not sim:
        return jsonify({"error": "simulation not found"}), 404

    dam = DAMS.get(sim["dam_id"])
    if not dam:
        return jsonify({"error": f"Unknown dam_id '{sim['dam_id']}'"}), 404

    report = situation_report.build_situation_report(
        dam, sim["breach_fraction"], sim["summary"], sim["timesteps"]
    )
    return jsonify(report)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5050, debug=True)
