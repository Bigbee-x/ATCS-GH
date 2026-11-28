#!/usr/bin/env python3
"""Write a versioned demand set derived from the standard corridor routes.

demand_v2 (26 Nov 2026, approved by the user): the car and trotro vehicle types
use SUMO's default ``jmCrossingGap`` of 10 m instead of 3 m. A vehicle on a
permissive movement then yields to a pedestrian walking towards its conflict
point from up to 10 m away, not 3 m. Under demand_v1 (the original files, still
in simulation/) every controller recorded vehicle-pedestrian "crossing"
collisions in SUMO's junction checks, mostly permissive right turns.

Nothing else changes: flows, routes, vehicle dynamics, pedestrians, the network
and the stops are identical. The original route files are never modified.

    .venv/bin/python3 scripts/build_demand_version.py          # writes simulation/demand_v2/
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ("corridor_routes.rou.xml", "corridor_routes_evening.rou.xml", "corridor_routes_offpeak.rou.xml")
OUT = ROOT / "simulation/demand_v2"
OLD, NEW = 'jmCrossingGap="3.0"', 'jmCrossingGap="10.0"'


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {"version": "demand_v2", "change": "car and trotro jmCrossingGap 3.0 -> 10.0 m (SUMO default)",
                "files": {}}
    for name in SOURCES:
        source = (ROOT / "simulation" / name).read_text()
        count = source.count(OLD)
        if count != 2:
            raise SystemExit(f"{name}: expected the car and trotro jmCrossingGap only, found {count}")
        body = source.replace(OLD, NEW)
        header = (f"<!-- TrafIQ demand_v2: derived from simulation/{name} (sha256 {sha256(source)[:16]}) by "
                  f"scripts/build_demand_version.py. Only change: car and trotro jmCrossingGap 3.0 -> 10.0 m. -->\n")
        body = re.sub(r"<routes>", header + "<routes>", body, count=1)
        (OUT / name).write_text(body)
        manifest["files"][name] = {"source_sha256": sha256(source), "sha256": sha256(body), "replacements": count}
    (OUT / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
