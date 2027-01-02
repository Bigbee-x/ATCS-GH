#!/usr/bin/env python3
"""Matched comparison of two guard runtimes per controller (same seeds, same demand).

    python scripts/compare_runtimes.py SUMMARY.json [...] --base runtime_v5 --test runtime_v6

Each SUMMARY is a scripts/benchmark_corridor.py report; the two runtimes may be
in one file or in separate files of the same suite. Prints, per suite and
controller: pedestrian and vehicle collision events (base -> test totals),
teleports, mean stopped vehicles with the paired per-case ratio test/base and a
bootstrap 95 % interval, arrivals, mean waiting pedestrians and the worst
pedestrian wait. Only cases present under both runtimes are compared.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import random


def paired(base, test, metric, rounds=4000, seed=3):
    keys = sorted(set(base) & set(test))
    ratios = [test[k][metric] / max(base[k][metric], 1e-9) for k in keys
              if base[k].get(metric) is not None and test[k].get(metric) is not None]
    if not ratios:
        return None
    rng = random.Random(seed)
    means = sorted(sum(rng.choice(ratios) for _ in ratios) / len(ratios) for _ in range(rounds))
    return sum(ratios) / len(ratios), means[int(0.025 * rounds)], means[int(0.975 * rounds)], max(ratios)


def total(rows, keys, metric):
    return sum(rows[k].get(metric) or 0 for k in keys)


def occupied(rows, keys):
    """Releases made with a conflicting vehicle inside the junction; '-' where not measured (before 26 Nov)."""
    if not keys or any(rows[k].get("box_releases_occupied") is None for k in keys):
        return "-"
    return total(rows, keys, "box_releases_occupied")


def mean(rows, keys, metric):
    values = [rows[k][metric] for k in keys if rows[k].get(metric) is not None]
    return sum(values) / len(values) if values else float("nan")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("summaries", nargs="+")
    parser.add_argument("--base", required=True)
    parser.add_argument("--test", required=True)
    parser.add_argument("--cases", action="store_true", help="Also list per-case pedestrian collision changes")
    args = parser.parse_args()
    suites = {}
    for path in args.summaries:
        report = json.loads(Path(path).read_text())
        key = (report["suite"], report.get("demand", "v1"))
        for runtime, controllers in report["cases"].items():
            for controller, cases in controllers.items():
                suites.setdefault(key, {}).setdefault(runtime, {}).setdefault(controller, {}).update(cases)
    for (suite, demand), runtimes in sorted(suites.items()):
        if args.base not in runtimes or args.test not in runtimes:
            continue
        base_all, test_all = runtimes[args.base], runtimes[args.test]
        controllers = [c for c in base_all if c in test_all]
        print(f"\n### {suite} (demand {demand}): {args.base} -> {args.test}\n")
        print("| Controller | Cases | Ped. collision events | Veh. collision events | Teleports "
              "| Releases into an occupied box | Mean stopped | Stopped test/base [95 % CI] (worst) "
              "| Arrivals test/base | Mean waiting peds | Worst ped. wait (s) |")
        print("|---|---|---|---|---|---|---|---|---|---|---|")
        for controller in controllers:
            base, test = base_all[controller], test_all[controller]
            keys = sorted(set(base) & set(test))
            if not keys:   # e.g. every job of this controller failed under one runtime
                print(f"| {controller} | 0 | - | - | - | - | - | - | - | - | - |")
                continue
            stopped = paired(base, test, "mean_stopped_vehicles")
            arrivals = paired(base, test, "arrived")
            ci = f"{stopped[0]:.3f} [{stopped[1]:.3f}, {stopped[2]:.3f}] ({stopped[3]:.3f})" if stopped else "-"
            arrivals = arrivals or (float("nan"),)
            print(f"| {controller} | {len(keys)} "
                  f"| {total(base, keys, 'pedestrian_collision_events')} -> {total(test, keys, 'pedestrian_collision_events')} "
                  f"| {total(base, keys, 'vehicle_collision_events')} -> {total(test, keys, 'vehicle_collision_events')} "
                  f"| {total(base, keys, 'teleports')} -> {total(test, keys, 'teleports')} "
                  f"| {occupied(base, keys)} -> {occupied(test, keys)} "
                  f"| {mean(base, keys, 'mean_stopped_vehicles'):.2f} -> {mean(test, keys, 'mean_stopped_vehicles'):.2f} "
                  f"| {ci} | {arrivals[0]:.4f} "
                  f"| {mean(base, keys, 'mean_waiting_pedestrians'):.2f} -> {mean(test, keys, 'mean_waiting_pedestrians'):.2f} "
                  f"| {max(base[k].get('max_pedestrian_wait_seconds') or 0 for k in keys):.0f} -> "
                  f"{max(test[k].get('max_pedestrian_wait_seconds') or 0 for k in keys):.0f} |")
        if args.cases:
            for controller in controllers:
                base, test = base_all[controller], test_all[controller]
                changed = [(k, base[k].get("pedestrian_collision_events"), test[k].get("pedestrian_collision_events"))
                           for k in sorted(set(base) & set(test))
                           if base[k].get("pedestrian_collision_events") != test[k].get("pedestrian_collision_events")]
                if changed:
                    print(f"\n{controller}: " + ", ".join(f"{k} {a}->{b}" for k, a, b in changed))


if __name__ == "__main__":
    main()
