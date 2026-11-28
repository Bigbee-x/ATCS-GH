#!/usr/bin/env python3
"""Write versioned stress demand for controller evaluation (test-only).

Each file is a deliberate demand change derived from one of the three standard
route files, written to simulation/stress/<scenario>__<variant>.rou.xml. They
never replace the standard demand; every comparator is rerun on them with the
same seeds. The network, vehicle types and stops are unchanged.

    spillback   corridor flows (both directions, cars and trotros) x1.25, so the
                280 m links between junctions fill and block
    pedestrians every pedestrian flow x3
    boarding    trotro flows x2: twice the stops at the boundary stations
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "simulation/stress"
SOURCES = {"morning": "corridor_routes.rou.xml", "evening": "corridor_routes_evening.rou.xml"}
CORRIDOR_FLOWS = ("f_S2N", "f_S2N_t", "f_N2S", "f_N2S_t")
VARIANTS = {
    "spillback": lambda fid, kind: 1.25 if fid in CORRIDOR_FLOWS else 1.0,
    "pedestrians": lambda fid, kind: 3.0 if kind == "person" else 1.0,
    "boarding": lambda fid, kind: 2.0 if fid.endswith("_t") else 1.0,
}


def scaled(text: str, factor) -> str:
    def flow(match):
        block = match.group(0)
        fid = re.search(r'id="([^"]+)"', block).group(1)
        kind = "person" if block.startswith("<personFlow") else "vehicle"
        scale = factor(fid, kind)
        if scale == 1.0:
            return block
        key = "perHour" if kind == "person" else "vehsPerHour"
        return re.sub(rf'{key}="([\d.]+)"', lambda m: f'{key}="{float(m.group(1)) * scale:.2f}"', block, count=1)
    return re.sub(r"<(?:personFlow|flow)\b[^>]*>", flow, text)


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demand-dir", default="simulation",
                        help="Folder holding the source route files (simulation/demand_v2 for demand_v2)")
    args = parser.parse_args()
    source_dir = ROOT / args.demand_dir
    out = OUT if args.demand_dir == "simulation" else source_dir / "stress"
    out.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for variant, factor in VARIANTS.items():
        for scenario, source in SOURCES.items():
            text = (source_dir / source).read_text()
            body = scaled(text, factor)
            header = (f"<!-- TrafIQ stress demand '{variant}' derived from {source} "
                      f"(sha256 {hashlib.sha256(text.encode()).hexdigest()[:16]}) by "
                      f"scripts/build_stress_scenarios.py. Test-only; not a standard scenario. -->\n")
            body = body.replace("<routes>", header + "<routes>", 1)
            path = out / f"{scenario}__{variant}.rou.xml"
            path.write_text(body)
            manifest[path.name] = {"source": str((source_dir / source).relative_to(ROOT)) if out != OUT else source,
                                   "variant": variant, "sha256": hashlib.sha256(body.encode()).hexdigest()}
    (out / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
