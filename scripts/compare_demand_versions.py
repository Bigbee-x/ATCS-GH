#!/usr/bin/env python3
"""Matched demand_v1 vs demand_v2 comparison per controller (same seeds, same runtime).

    python scripts/compare_demand_versions.py V1_SUMMARY.json V2_SUMMARY.json [...pairs]

Prints, per controller: pedestrian collision events (v1 -> v2 totals), vehicle
collision events, mean stopped vehicles and the paired per-case ratio v2/v1
with a bootstrap 95 % interval, and the ranking of controllers under each.
"""
from __future__ import annotations

import json
from pathlib import Path
import random
import sys


def load(path):
    report = json.loads(Path(path).read_text())
    if len(report["cases"]) != 1:
        raise SystemExit(f"{path} holds runtimes {sorted(report['cases'])}; compare one runtime at a time")
    return report["suite"], next(iter(report["cases"].values()))


def paired(a, b, rounds=4000, seed=3):
    keys = sorted(set(a) & set(b))
    if not keys:
        return None
    r = [a[k]["mean_stopped_vehicles"] / max(b[k]["mean_stopped_vehicles"], 1e-9) for k in keys]
    rng = random.Random(seed)
    means = sorted(sum(rng.choice(r) for _ in r) / len(r) for _ in range(rounds))
    return sum(r) / len(r), means[int(0.025 * rounds)], means[int(0.975 * rounds)], len(r)


def main(paths):
    for v1_path, v2_path in zip(paths[::2], paths[1::2]):
        suite, v1 = load(v1_path)
        _, v2 = load(v2_path)
        print(f"\n### {suite}: demand_v1 vs demand_v2 (matched seeds)\n")
        print("| Controller | Pedestrian collision events v1 -> v2 | Vehicle collision events v1 -> v2 "
              "| Mean stopped v1 -> v2 | v2 / v1 per case [95 % CI] |")
        print("|---|---|---|---|---|")
        for name in v2:
            if name not in v1:
                continue
            # v1 case keys carry no demand prefix; v2 keys are identical scenario-seed names.
            a, b = v2[name], {k: v for k, v in v1[name].items()}
            ped = (sum(r.get("pedestrian_collision_events") or 0 for r in b.values()),
                   sum(r.get("pedestrian_collision_events") or 0 for r in a.values()))
            veh = (sum(r.get("vehicle_collision_events") or 0 for r in b.values()),
                   sum(r.get("vehicle_collision_events") or 0 for r in a.values()))
            stop = (sum(r["mean_stopped_vehicles"] for r in b.values()) / len(b),
                    sum(r["mean_stopped_vehicles"] for r in a.values()) / len(a))
            ratio = paired(a, b)
            shown = f"{ratio[0]:.3f} [{ratio[1]:.3f}, {ratio[2]:.3f}] ({ratio[3]} cases)" if ratio else "—"
            print(f"| {name} | {ped[0]} -> {ped[1]} | {veh[0]} -> {veh[1]} | {stop[0]:.2f} -> {stop[1]:.2f} | {shown} |")


if __name__ == "__main__":
    main(sys.argv[1:])
