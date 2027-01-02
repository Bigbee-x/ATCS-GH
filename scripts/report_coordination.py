#!/usr/bin/env python3
"""Markdown tables and gate checks from benchmark_corridor.py summaries.

    python scripts/report_coordination.py SUMMARY.json [SUMMARY.json ...] > tables.md

Gates (declared 26 Nov 2026 before the holdout was opened):
  core      zero vehicle collision events and teleports; no stopped-vehicle
            regression against shipped in any case; arrivals >= 99.5 % of
            shipped in every case; beats the matched fixed timer in every case;
            pedestrian collision events not above shipped or fixed (suite total)
  fairness  mean per-case p95 completed-trip time loss <= 1.10 x shipped
  people    mean waiting pedestrians <= 1.10 x shipped
  faults    each coordinated fault variant: mean stopped within 5 % of its
            local counterpart, and no vehicle collision events
A controller that fails any gate is not eligible to replace the shipped one.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

FAULT_PAIRS = {"coordinated_lossy": "pressure", "coordinated_outage": "pressure", "coordinated_delayed": "pressure",
               "coordinated_tsh1_lossy": "pressure_tsh1", "coordinated_tsh1_outage": "pressure_tsh1",
               "coordinated_tsh1_delayed": "pressure_tsh1"}


def fmt(x, digits=2):
    return "—" if x is None else f"{x:.{digits}f}"


def ratio(row, key):
    r = row.get(key)
    return "—" if not r else f"{r['mean']:.3f} [{r['low']:.3f}, {r['high']:.3f}], worst {r['worst']:.3f}"


def gates(summary, name):
    row, rows = summary[name], summary
    failures = list(row["gate_violations"])
    shipped = rows.get("shipped")
    if shipped and name != "shipped":
        loss, ref = row.get("completed_p95_time_loss_seconds"), shipped.get("completed_p95_time_loss_seconds")
        if loss and ref and loss["mean"] > 1.10 * ref["mean"]:
            failures.append(f"fairness: p95 time loss {loss['mean']:.0f} s > 1.10 x shipped {ref['mean']:.0f} s")
        wait, ref = row.get("mean_waiting_pedestrians"), shipped.get("mean_waiting_pedestrians")
        if wait and ref and wait["mean"] > 1.10 * ref["mean"]:
            failures.append(f"people: waiting pedestrians {wait['mean']:.2f} > 1.10 x shipped {ref['mean']:.2f}")
    if name in FAULT_PAIRS and FAULT_PAIRS[name] in rows:
        local = rows[FAULT_PAIRS[name]]["mean_stopped_vehicles"]["mean"]
        mine = row["mean_stopped_vehicles"]["mean"]
        if mine > 1.05 * local:
            failures.append(f"faults: {mine:.2f} stopped > 1.05 x {FAULT_PAIRS[name]} {local:.2f}")
    return failures


def table(path):
    report = json.loads(Path(path).read_text())
    out = []
    for runtime, summary in report["summary"].items():
        out.append(f"### {report['suite']} ({runtime}, {next(iter(summary.values()))['cases']} cases)\n")
        out.append("| Controller | Mean stopped (worst case) | vs fixed: mean [95 % CI], worst | vs shipped: mean [95 % CI], worst "
                   "| Arrivals | p95 delay s | Max delay s | Vehicle / pedestrian collision events | Waiting people | Gates |")
        out.append("|---|---|---|---|---|---|---|---|---|---|")
        for name, row in summary.items():
            failures = gates(summary, name)
            verdict = "reference" if name in ("fixed", "shipped") else ("pass" if not failures else f"fail ({len(failures)})")
            out.append(f"| {name} | {fmt(row['mean_stopped_vehicles']['mean'])} ({fmt(row['mean_stopped_vehicles']['max'])}) "
                       f"| {ratio(row, 'stopped_ratio_to_fixed')} | {ratio(row, 'stopped_ratio_to_shipped')} "
                       f"| {row['arrived']['total']:.0f} | {fmt(row['completed_p95_time_loss_seconds']['mean'], 0)} "
                       f"| {fmt(row['completed_max_time_loss_seconds']['max'], 0)} "
                       f"| {row['vehicle_collision_events']['total']:.0f} / {row['pedestrian_collision_events']['total']:.0f} "
                       f"| {fmt(row['mean_waiting_pedestrians']['mean'])} | {verdict} |")
        out.append("")
        for name in summary:
            failures = gates(summary, name)
            if failures and name not in ("fixed", "shipped"):
                shown = "; ".join(failures[:4]) + (f"; ... {len(failures) - 4} more" if len(failures) > 4 else "")
                out.append(f"- `{name}` gate failures: {shown}")
        out.append("")
    return "\n".join(out)


if __name__ == "__main__":
    print("\n".join(table(p) for p in sys.argv[1:]))
