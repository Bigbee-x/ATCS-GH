#!/usr/bin/env python3
from __future__ import annotations
"""
TrafIQ Dashboard — Live Corridor Telemetry
══════════════════════════════════════════
Flask web app serving the live N6 corridor dashboard. It discovers the latest
running corridor server for this project and shows SUMO's measured traffic.
"""

import os
import sys
from pathlib import Path
from flask import Flask, jsonify, render_template

# ── Paths ────────────────────────────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
from live_dashboard import current_endpoint, TELEMETRY_SCHEMA

app = Flask(__name__)
SIM_WS_PORT = int(os.environ.get("TRAFIQ_WS_PORT", os.environ.get("ATCS_WS_PORT", "8765")))
SIM_WS_URL = f"ws://127.0.0.1:{SIM_WS_PORT}"


# ── API Endpoints ────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("live.html", simulation_ws_url=SIM_WS_URL)


@app.route("/api/live-config")
def api_live_config():
    """Discover the latest live server for this project, not a generic port."""
    endpoint = current_endpoint()
    response = jsonify({
        "available": endpoint is not None,
        "ws_url": f"ws://127.0.0.1:{endpoint['port']}" if endpoint else SIM_WS_URL,
        "session_id": endpoint["session_id"] if endpoint else None,
        "mode": endpoint["mode"] if endpoint else None,
        "telemetry_schema": endpoint["telemetry_schema"] if endpoint else TELEMETRY_SCHEMA,
        "source": "SUMO / TraCI",
        "metrics": {
            "current_mean_wait_seconds": "Sum of current SUMO vehicle waiting times divided by vehicles on all incoming edges; not completed-trip delay.",
            "current_stopped_vehicles": "Vehicles on incoming edges moving below 0.1 m/s, reported by SUMO.",
            "active_vehicles": "All active SUMO vehicles in the network, including junctions and parking bays.",
            "vehicles_completed": "Cumulative vehicles that reached their destination during this simulation run.",
        },
    })
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/sim-status")
def api_sim_status():
    """Compatibility endpoint; a random open TCP port is not a simulator."""
    endpoint = current_endpoint()
    return jsonify({"running": endpoint is not None,
                    "ws_url": f"ws://127.0.0.1:{endpoint['port']}" if endpoint else SIM_WS_URL})


# ── Entry Point ──────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n  TrafIQ Dashboard")
    # 127.0.0.1, not localhost: we bind IPv4 (0.0.0.0) and Safari resolves
    # "localhost" to IPv6 (::1) first, which then fails to connect.
    print(f"  http://127.0.0.1:5050\n")
    app.run(host="127.0.0.1", port=5050, debug=False)
