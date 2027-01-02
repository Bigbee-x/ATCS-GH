#!/usr/bin/env python3
"""Matched, cached, multi-process corridor controller benchmark.

Every controller receives the same route file, SUMO seed, duration, vehicle
physics, clearance guard, boarding service and detection settings. Cases come
from docs/corridor-seed-ledger.json. Results are cached per case under a
fingerprint of the *semantic* inputs only (control code, network, demand,
stations, models and run settings); presentation files cannot invalidate them.

    python scripts/benchmark_corridor.py --output logs/RUN/bench --suite known \
        --controllers fixed shipped shipped_bounded --workers 4

The reserved holdout runs only with --freeze FILE, a JSON written by
--write-freeze before it is opened; the current semantic digests must match it.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import random
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ai"))
LEDGER = ROOT / "docs/corridor-seed-ledger.json"
ROUTES = {"morning": "corridor_routes.rou.xml", "evening": "corridor_routes_evening.rou.xml",
          "offpeak": "corridor_routes_offpeak.rou.xml"}
# Demand versions: route folders under simulation/ (docs/corridor-coordination.md).
# v1 = the original files; v2 = car/trotro jmCrossingGap 10 m (build_demand_version.py).
DEMANDS = {"v1": {"routes": "", "stress": "stress"}, "v2": {"routes": "demand_v2", "stress": "demand_v2/stress"}}
# Everything that can change a control decision or a traffic outcome.
SEMANTIC_SOURCES = [
    "ai/corridor_env.py", "ai/corridor_controller.py", "ai/occupancy.py", "ai/dqn_agent.py",
    "ai/corridor_bundle.py", "ai/neighbour_messages.py", "ai/corridor_sensing.py",
    "ai/pressure_controller.py", "ai/tsh1_corridor.py", "ai/tsh1_interface.py", "ai/tsh1_schema.py",
    "scripts/corridor_runtime.py", "scripts/crossing_safety.py", "scripts/leading_interval.py",
    "scripts/trotro_service.py",
    "scripts/diagnose_corridor.py", "scripts/live_dashboard.py",
    "simulation/corridor.net.xml", "simulation/corridor.sumocfg",
    "visualizer/assets/transit/stations.json",
]
MODEL_DIR = ROOT / "ai/checkpoints/corridor"
# Evaluation code pinned by a holdout freeze: the gates and report tables.
HARNESS = ["scripts/benchmark_corridor.py", "scripts/report_coordination.py", "scripts/compare_runtimes.py"]

# Named controller configurations. "runtime" settings apply to every controller.
CONTROLLERS = {
    "fixed": {"controller": "fixed"},
    "shipped": {"controller": "adaptive", "supervisor": "shipped", "model_dir": str(MODEL_DIR)},
    "shipped_bounded": {"controller": "adaptive", "supervisor": "bounded_service", "model_dir": str(MODEL_DIR)},
    "raw_dqn": {"controller": "dqn", "model_dir": str(MODEL_DIR)},
    "pressure": {"controller": "pressure"},
    "coordinated": {"controller": "coordinated", "comm_profile": "ideal"},
    "coordinated_delayed": {"controller": "coordinated", "comm_profile": "delayed"},
    "coordinated_lossy": {"controller": "coordinated", "comm_profile": "lossy"},
    "coordinated_outage": {"controller": "coordinated", "comm_profile": "outage"},
    # Range-limited TSH-1 sensing (200 m, indicator/split movements, assumed noise).
    "pressure_tsh1": {"controller": "pressure", "sensing": "tsh1_200m"},
    "coordinated_tsh1": {"controller": "coordinated", "comm_profile": "ideal", "sensing": "tsh1_200m"},
    "coordinated_tsh1_delayed": {"controller": "coordinated", "comm_profile": "delayed", "sensing": "tsh1_200m"},
    "coordinated_tsh1_lossy": {"controller": "coordinated", "comm_profile": "lossy", "sensing": "tsh1_200m"},
    "coordinated_tsh1_outage": {"controller": "coordinated", "comm_profile": "outage", "sensing": "tsh1_200m"},
    "pressure_degraded": {"controller": "pressure", "sensing": "tsh1_degraded"},
    "coordinated_degraded": {"controller": "coordinated", "comm_profile": "ideal", "sensing": "tsh1_degraded"},
}
RUNTIMES = {
    # Default runtime from 26 Nov 2026 (later): runtime_v3 with the box-clearance cap
    # counted per release and checked last (crossing_safety.BOX_TIMERS; section
    # 12 of docs/corridor-coordination.md).
    "runtime_v5": {"clearance_mode": "hold_release", "box_clearance_s": 3.0, "box_timer": "per_release",
                   "leading_interval_s": 0.0, "box_hold": "cap", "protected_arrows": False, "exit_tails": False,
                   "check_junction_collisions": True},
    # 26 Nov 2026 study: runtime_v5 plus a 4 s leading pedestrian interval.
    "runtime_v6": {"clearance_mode": "hold_release", "box_clearance_s": 3.0, "box_timer": "per_release",
                   "leading_interval_s": 4.0, "box_hold": "cap", "protected_arrows": False, "exit_tails": False,
                   "check_junction_collisions": True},
    # 26 Nov 2026 runtime: corrected guard (no green-to-red cut, no phantom
    # yellow) plus box clearance, with the stale box timer found later that day.
    # Kept for exact parity with its recorded results. "runtime_v4" (the first
    # leading-interval draft) was withdrawn before any benchmark ran.
    "runtime_v3": {"clearance_mode": "hold_release", "box_clearance_s": 3.0, "box_timer": "legacy_stale",
                   "leading_interval_s": 0.0, "box_hold": "cap", "protected_arrows": False, "exit_tails": False,
                   "check_junction_collisions": True},
    # Older labels. "runtime_v2" result folders predate the phantom-yellow
    # correction; their fingerprints record the code used. With box clearance 0
    # the box timer has no effect.
    "runtime_v2": {"clearance_mode": "hold_release", "box_clearance_s": 3.0, "box_timer": "legacy_stale",
                   "leading_interval_s": 0.0, "box_hold": "cap", "protected_arrows": False, "exit_tails": False,
                   "check_junction_collisions": True},
    "hold_only": {"clearance_mode": "hold_release", "box_clearance_s": 0.0, "box_timer": "legacy_stale",
                  "leading_interval_s": 0.0, "box_hold": "cap", "protected_arrows": False, "exit_tails": False,
                   "check_junction_collisions": True},
    "legacy": {"clearance_mode": "legacy_abrupt_red", "box_clearance_s": 0.0, "box_timer": "legacy_stale",
               "leading_interval_s": 0.0, "box_hold": "cap", "protected_arrows": False, "exit_tails": False,
                   "check_junction_collisions": True},
    "legacy_audit": {"clearance_mode": "legacy_abrupt_red", "box_clearance_s": 0.0, "box_timer": "legacy_stale",
                     "leading_interval_s": 0.0, "box_hold": "cap", "protected_arrows": False, "exit_tails": False,
                   "check_junction_collisions": False},
    # 26 Nov 2026 (night) stranded-vehicle study, section 13 of
    # docs/corridor-coordination.md: runtime_v5 plus a box hold that waits for a
    # vehicle still clearing the junction (v7c), plus no WALK on the crossings a
    # green left arrow turns over (v7a), or both (v7ac).
    "runtime_v7c": {"clearance_mode": "hold_release", "box_clearance_s": 3.0, "box_timer": "per_release",
                    "leading_interval_s": 0.0, "box_hold": "clearing", "protected_arrows": False, "exit_tails": False,
                    "check_junction_collisions": True},
    "runtime_v7a": {"clearance_mode": "hold_release", "box_clearance_s": 3.0, "box_timer": "per_release",
                    "leading_interval_s": 0.0, "box_hold": "cap", "protected_arrows": True, "exit_tails": False,
                    "check_junction_collisions": True},
    "runtime_v7ac": {"clearance_mode": "hold_release", "box_clearance_s": 3.0, "box_timer": "per_release",
                     "leading_interval_s": 0.0, "box_hold": "clearing", "protected_arrows": True, "exit_tails": False,
                     "check_junction_collisions": True},
    # 28 Nov 2026: the clearing hold refined with conflict-zone geometry
    # (crossing_safety box_hold="geometric", section 14).
    "runtime_v7d": {"clearance_mode": "hold_release", "box_clearance_s": 3.0, "box_timer": "per_release",
                    "leading_interval_s": 0.0, "box_hold": "geometric", "protected_arrows": False, "exit_tails": False,
                    "check_junction_collisions": True},
    # 28 Nov 2026: runtime_v5 that also sees vehicles whose front has left the
    # junction while their rear is still inside (crossing_safety exit_tails,
    # section 15).
    "runtime_v8": {"clearance_mode": "hold_release", "box_clearance_s": 3.0, "box_timer": "per_release",
                   "leading_interval_s": 0.0, "box_hold": "cap", "protected_arrows": False, "exit_tails": True,
                   "check_junction_collisions": True},
    # 28 Nov 2026: exit tails with turners held behind walkers - a 1 s leading
    # interval keeps a turn red while the WALK it crosses is held (now also by an
    # exiting vehicle) and for 1 s after it shows (section 16). v9n: the same
    # interval without exit tails, a reference arm.
    "runtime_v9": {"clearance_mode": "hold_release", "box_clearance_s": 3.0, "box_timer": "per_release",
                   "leading_interval_s": 1.0, "box_hold": "cap", "protected_arrows": False, "exit_tails": True,
                   "check_junction_collisions": True},
    "runtime_v9n": {"clearance_mode": "hold_release", "box_clearance_s": 3.0, "box_timer": "per_release",
                    "leading_interval_s": 1.0, "box_hold": "cap", "protected_arrows": False, "exit_tails": False,
                    "check_junction_collisions": True},
}
DEFAULT_RUNTIME = "runtime_v5"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "missing"


def ledger_suites(demand: str = "v1") -> dict:
    """Suite name -> [[scenario, seed], ...] from the ledger (stress variants as scenario@file)."""
    stress_dir = DEMANDS[demand]["stress"]
    ledger = json.loads(LEDGER.read_text())
    suites = dict(ledger["suites"])
    suites["known"] = suites["audit"] + suites["regression_a"] + suites["regression_b"]
    for name, entry in ledger["reserved"].items():
        suites[name] = [[scenario, seed] for scenario, seeds in entry["seeds"].items() for seed in seeds]
    suites["tuning"] = suites.get("tuning_20261125", [])
    suites["holdout"] = suites.get("holdout_20261125", [])
    suites["holdout_v2"] = suites.get("holdout_demand_v2_20261126", [])
    suites["holdout_promotion"] = suites.get("holdout_promotion_20261128", [])
    for path in sorted((ROOT / "simulation" / stress_dir).glob("*.rou.xml")):
        # Stress variants run on the tuning seeds ("stress") and, once frozen,
        # on reserved holdout seeds ("holdout_stress", "holdout_v2_stress").
        scenario = path.name.split("__")[0]
        for suite_name, base in (("stress", "tuning"), ("holdout_stress", "holdout"),
                                 ("holdout_v2_stress", "holdout_v2"), ("holdout_promotion_stress", "holdout_promotion")):
            suites.setdefault(suite_name, []).extend([[f"{scenario}@{path.name}", s] for _, s in
                                                      [c for c in suites[base] if c[0] == scenario]])
    return suites


def ledger_cases(suite: str, demand: str = "v1") -> list[tuple[str, int, str]]:
    """(scenario, seed, route file relative to simulation/) for a ledger suite."""
    routes_dir, stress_dir = DEMANDS[demand]["routes"], DEMANDS[demand]["stress"]
    suites = ledger_suites(demand)
    if suite not in suites:
        raise SystemExit(f"Unknown suite {suite}; choose from {sorted(suites)}")
    cases = []
    for scenario, seed in suites[suite]:
        if "@" in scenario:
            base, route = scenario.split("@")
            cases.append((scenario, int(seed), f"{stress_dir}/{route}"))
        else:
            cases.append((scenario, int(seed), f"{routes_dir}/{ROUTES[scenario]}" if routes_dir else ROUTES[scenario]))
    return cases


def unpinned_modules() -> list[str]:
    """Repository modules a benchmark run loads that neither SEMANTIC_SOURCES nor HARNESS pins.

    Until 27 Nov 2026 the list named a non-existent ai/corridor_estimator.py and
    missed ai/corridor_sensing.py (the TSH-1 sensing model; unchanged after
    10:19 on 26 Nov, so no earlier freeze or cache was affected). A freeze is
    refused while this is not empty. Cooperative-bundle code is pinned per job.
    """
    probe = ("import json, sys; from pathlib import Path; root = Path(sys.argv[1]).resolve(); "
             "sys.path[:0] = [str(root / 'scripts'), str(root / 'ai')]; "
             "import diagnose_corridor, evaluate_cooperative; files = set()\n"
             "for m in list(sys.modules.values()):\n"
             "    f = getattr(m, '__file__', None)\n"
             "    if f and Path(f).is_absolute():\n"
             "        f = Path(f).resolve()\n"
             "        if f.is_relative_to(root) and '.venv' not in f.parts and f.suffix == '.py':\n"
             "            files.add(str(f.relative_to(root)))\n"
             "print(json.dumps(sorted(files)))")
    loaded = json.loads(subprocess.run([sys.executable, "-c", probe, str(ROOT)], capture_output=True, text=True,
                                       check=True, cwd=ROOT).stdout.strip().splitlines()[-1])
    pinned = set(SEMANTIC_SOURCES) | set(HARNESS) | {"scripts/evaluate_cooperative.py", "ai/cooperative_policy.py"}
    return [f for f in loaded if f not in pinned]


def semantic_digests() -> dict:
    digests = {p: sha256(ROOT / p) for p in SEMANTIC_SOURCES}
    digests.update({f"simulation/{r}": sha256(ROOT / "simulation" / r) for r in ROUTES.values()})
    for version in DEMANDS.values():
        for folder in (version["routes"], version["stress"]):
            if not folder:
                continue
            for path in sorted((ROOT / "simulation" / folder).glob("*.rou.xml")):
                digests[str(path.relative_to(ROOT))] = sha256(path)
    digests.update({f"models/{j}": sha256(MODEL_DIR / f"best_{j}.pth") for j in ("J0", "J1", "J2")})
    return digests


def job_signature(name, spec, runtime_name, runtime, scenario, seed, route, duration, digests):
    model_dir = spec.get("model_dir")
    models = {j: sha256(Path(model_dir) / f"best_{j}.pth") for j in ("J0", "J1", "J2")} if model_dir else {}
    if spec.get("bundle"):
        manifest = json.loads((Path(spec["bundle"]) / "manifest.json").read_text())
        models = {**manifest["models"], "manifest": sha256(Path(spec["bundle"]) / "manifest.json"),
                  "cooperative_policy.py": sha256(ROOT / "ai/cooperative_policy.py"),
                  "evaluate_cooperative.py": sha256(ROOT / "scripts/evaluate_cooperative.py")}
    return {"controller": name, "spec": spec, "runtime": runtime_name, "runtime_settings": runtime,
            "scenario": scenario, "seed": seed, "route": route, "route_sha256": sha256(ROOT / "simulation" / route),
            "duration": duration, "sources": {p: digests[p] for p in SEMANTIC_SOURCES}, "models": models,
            "sumo": version("eclipse-sumo"), "backend": "libsumo" if os.environ.get("LIBSUMO_AS_TRACI") else "traci"}


def run_job(job):
    name, spec, runtime_name, runtime, scenario, seed, route, duration, output, digests = job
    signature = job_signature(name, spec, runtime_name, runtime, scenario, seed, route, duration, digests)
    fingerprint = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
    safe = scenario.replace("@", "__").replace("/", "_")
    demand_folder = next((d for d, v in DEMANDS.items() if v["routes"] and route.startswith(v["routes"] + "/")), None)
    destination = output / runtime_name / name / (f"{demand_folder}-{safe}-{seed}.json" if demand_folder
                                                  else f"{safe}-{seed}.json")
    if destination.exists():
        cached = json.loads(destination.read_text())
        if cached.get("fingerprint") == fingerprint:
            return name, runtime_name, scenario, seed, cached, True
    destination.parent.mkdir(parents=True, exist_ok=True)
    if spec.get("bundle"):
        command = [sys.executable, str(ROOT / "scripts/evaluate_cooperative.py"), "--bundle", spec["bundle"],
                   "--route", route, "--seed", str(seed), "--duration", str(duration), "--output", str(destination),
                   "--clearance-mode", runtime["clearance_mode"]]
    else:
        command = [sys.executable, str(ROOT / "scripts/diagnose_corridor.py"), "--controller", spec["controller"],
                   "--route", route, "--seed", str(seed), "--duration", str(duration), "--output", str(destination),
                   "--clearance", "--transit", "--occupancy-feature", "legacy", "--no-graded-exit-capacity",
                   "--clearance-mode", runtime["clearance_mode"]]
    if runtime.get("check_junction_collisions"):
        command.append("--check-junction-collisions")
    # Every guard setting is explicit, so a label never inherits a changed default.
    command += ["--box-clearance", str(runtime["box_clearance_s"]), "--box-timer", runtime["box_timer"],
                "--leading-interval", str(runtime["leading_interval_s"]), "--box-hold", runtime["box_hold"],
                "--protected-arrows" if runtime["protected_arrows"] else "--no-protected-arrows",
                "--exit-tails" if runtime["exit_tails"] else "--no-exit-tails"]
    for key in (("supervisor", "model_dir", "comm_profile", "sensing") if not spec.get("bundle") else ()):
        if spec.get(key):
            command += [f"--{key.replace('_', '-')}", str(spec[key])]
    for key, value in spec.get("extra", {}).items():
        command += [f"--{key}", str(value)]
    env = {**os.environ, "OMP_NUM_THREADS": "1", "LIBSUMO_AS_TRACI": os.environ.get("LIBSUMO_AS_TRACI", "quiet")}
    with destination.with_suffix(".log").open("w") as log:
        process = subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=env)
    if process.returncode:
        raise RuntimeError(f"{runtime_name}/{name}/{scenario}-{seed} failed; see {destination.with_suffix('.log')}")
    result = json.loads(destination.read_text())
    result["fingerprint"], result["evaluation_inputs"] = fingerprint, signature
    destination.write_text(json.dumps(result, indent=2) + "\n")
    return name, runtime_name, scenario, seed, result, False


METRICS = ("mean_stopped_vehicles", "arrived", "completed_mean_time_loss_seconds", "completed_p95_time_loss_seconds",
           "completed_max_time_loss_seconds", "unfinished_in_network", "unfinished_mean_time_loss_seconds",
           "not_yet_inserted", "vehicle_collision_events", "pedestrian_collision_events", "teleports",
           "mean_waiting_pedestrians", "max_pedestrian_wait_seconds", "boarded", "collisions",
           "box_releases_occupied", "box_releases_in_conflict", "box_releases_onto_tail")


def bootstrap_ratio(pairs, rounds=2000, seed=7):
    """Mean of per-case ratios with a paired bootstrap 95 % interval over cases."""
    if not pairs:
        return None
    ratios = [a / max(b, 1e-9) for a, b in pairs]
    rng = random.Random(seed)
    means = sorted(sum(rng.choice(ratios) for _ in ratios) / len(ratios) for _ in range(rounds))
    return {"mean": sum(ratios) / len(ratios), "low": means[int(0.025 * rounds)], "high": means[int(0.975 * rounds)],
            "worst": max(ratios), "best": min(ratios), "cases": len(ratios)}


def summarize(results):
    """results[runtime][controller][case] -> per-controller aggregates and gate checks."""
    summary = {}
    for runtime_name, controllers in results.items():
        fixed, shipped = controllers.get("fixed", {}), controllers.get("shipped", {})
        for name, cases in controllers.items():
            row = {"cases": len(cases)}
            for metric in METRICS:
                values = [r.get(metric) for r in cases.values() if r.get(metric) is not None]
                if values:
                    row[metric] = {"mean": sum(values) / len(values), "max": max(values), "min": min(values),
                                   "total": sum(values)}
            for ref_name, ref in (("fixed", fixed), ("shipped", shipped)):
                pairs = [(cases[c]["mean_stopped_vehicles"], ref[c]["mean_stopped_vehicles"]) for c in cases if c in ref]
                row[f"stopped_ratio_to_{ref_name}"] = bootstrap_ratio(pairs)
                arrivals = [(cases[c]["arrived"], ref[c]["arrived"]) for c in cases if c in ref]
                row[f"arrival_ratio_to_{ref_name}"] = bootstrap_ratio(arrivals)
            violations = []
            for case, result in sorted(cases.items()):
                if result.get("vehicle_collision_events") or result.get("teleports"):
                    violations.append(f"{case}: {result.get('vehicle_collision_events')} vehicle collision events, "
                                      f"{result.get('teleports')} teleports")
                if case in shipped and name != "shipped":
                    if result["mean_stopped_vehicles"] > shipped[case]["mean_stopped_vehicles"] * 1.000001:
                        violations.append(f"{case}: stopped {result['mean_stopped_vehicles'] / shipped[case]['mean_stopped_vehicles']:.3f}x shipped")
                    if result["arrived"] < shipped[case]["arrived"] * 0.995:
                        violations.append(f"{case}: arrivals {result['arrived'] / shipped[case]['arrived']:.4f}x shipped")
                if case in fixed and name != "fixed" and result["mean_stopped_vehicles"] >= fixed[case]["mean_stopped_vehicles"]:
                    violations.append(f"{case}: does not beat matched fixed timer")
            for ref_name, ref in (("fixed", fixed), ("shipped", shipped)):
                if name != ref_name and ref and set(ref) >= set(cases):
                    mine = sum(cases[c].get("pedestrian_collision_events") or 0 for c in cases)
                    theirs = sum(ref[c].get("pedestrian_collision_events") or 0 for c in cases)
                    if mine > theirs:
                        violations.append(f"pedestrian collision events {mine} > {ref_name} {theirs}")
            row["gate_violations"] = violations
            summary.setdefault(runtime_name, {})[name] = row
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True)
    parser.add_argument("--suite", default="known")
    parser.add_argument("--controllers", nargs="+", default=["fixed", "shipped"])
    parser.add_argument("--runtimes", nargs="+", default=[DEFAULT_RUNTIME], choices=sorted(RUNTIMES))
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--duration", type=int, default=7200)
    parser.add_argument("--freeze", help="Freeze file required for the holdout suite")
    parser.add_argument("--write-freeze", help="Record current semantic digests and controller specs, then exit")
    parser.add_argument("--cooperative", action="append", default=[], metavar="NAME=BUNDLE",
                        help="Add a cooperative-policy bundle (scripts/evaluate_cooperative.py) as a controller")
    parser.add_argument("--demand", choices=sorted(DEMANDS), default="v1",
                        help="Demand version: v1 original routes, v2 jmCrossingGap 10 m (simulation/demand_v2)")
    args = parser.parse_args()
    for item in args.cooperative:
        name, bundle = item.split("=", 1)
        if name in CONTROLLERS:
            parser.error(f"Duplicate controller name {name}")
        CONTROLLERS[name] = {"controller": "cooperative", "bundle": str(Path(bundle).resolve())}
        args.controllers.append(name)
    if not 1 <= args.workers <= 4:
        parser.error("Use 1-4 workers to bound CPU and RAM on this machine")
    unknown = [c for c in args.controllers if c not in CONTROLLERS]
    if unknown:
        parser.error(f"Unknown controllers {unknown}")
    digests = semantic_digests()
    if args.write_freeze:
        unpinned = unpinned_modules()
        if unpinned:
            raise SystemExit(f"Freeze refused: loaded but not pinned by SEMANTIC_SOURCES: {unpinned}")
        # Pins code and data digests, demand, controller specs, the runtime
        # *settings* (not just their labels) and every holdout suite's cases.
        holdouts = sorted(s for s in ledger_suites(args.demand) if s.startswith("holdout"))
        freeze = {"written": time.strftime("%Y-%m-%dT%H:%M:%S"), "digests": digests, "demand": args.demand,
                  "controllers": {c: CONTROLLERS[c] for c in args.controllers},
                  "runtimes": {r: RUNTIMES[r] for r in args.runtimes},
                  "suites": {s: [list(c) for c in ledger_cases(s, args.demand)] for s in holdouts},
                  "harness": {h: sha256(ROOT / h) for h in HARNESS}}
        Path(args.write_freeze).write_text(json.dumps(freeze, indent=2) + "\n")
        print(f"Freeze written to {args.write_freeze}")
        return
    if args.suite.startswith("holdout"):
        if not args.freeze:
            parser.error("The holdout suite needs --freeze FILE written before it was opened")
        freeze = json.loads(Path(args.freeze).read_text())
        if not isinstance(freeze.get("runtimes"), dict) or "suites" not in freeze:
            raise SystemExit("Holdout refused: this freeze predates runtime and case pinning (26 Nov 2026)")
        changed = [p for p, d in digests.items() if p in freeze["digests"] and freeze["digests"][p] != d]
        changed += [p for p in freeze["digests"] if p not in digests]
        changed += [f"runtime {r}" for r in args.runtimes if freeze["runtimes"].get(r) != RUNTIMES[r]]
        changed += [h for h in HARNESS if freeze.get("harness", {}).get(h) != sha256(ROOT / h)]
        changed += [f"controller {c}" for c in args.controllers if freeze["controllers"].get(c) != CONTROLLERS[c]]
        frozen_cases = freeze["suites"].get(args.suite)
        if frozen_cases != [list(c) for c in ledger_cases(args.suite, args.demand)]:
            changed.append(f"cases of {args.suite}")
        if freeze.get("demand", "v1") != args.demand:
            changed.append(f"demand {freeze.get('demand', 'v1')} -> {args.demand}")
        if changed:
            raise SystemExit(f"Holdout refused: changed since the freeze: {changed}")
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    cases = ledger_cases(args.suite, args.demand)
    jobs = [(name, CONTROLLERS[name], runtime, RUNTIMES[runtime], scenario, seed, route, args.duration, output, digests)
            for runtime in args.runtimes for name in args.controllers for scenario, seed, route in cases]
    results = {runtime: {name: {} for name in args.controllers} for runtime in args.runtimes}
    started = time.monotonic()
    failures = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_job, job): job for job in jobs}
        for done, future in enumerate(as_completed(futures), 1):
            try:
                name, runtime, scenario, seed, result, cached = future.result()
            except RuntimeError as error:
                failures.append(str(error))
                print(json.dumps({"failed": str(error)}), flush=True)
                continue
            results[runtime][name][f"{scenario}-{seed}"] = result
            print(json.dumps({"done": done, "total": len(jobs), "runtime": runtime, "controller": name,
                              "case": f"{scenario}-{seed}", "stopped": round(result["mean_stopped_vehicles"], 2),
                              "arrived": result["arrived"], "veh_coll": result.get("vehicle_collision_events"),
                              "ped_coll": result.get("pedestrian_collision_events"), "cached": cached}), flush=True)
    report = {"suite": args.suite, "demand": args.demand, "duration": args.duration,
              "wall_seconds": round(time.monotonic() - started, 1),
              "controllers": {c: CONTROLLERS[c] for c in args.controllers},
              "runtimes": {r: RUNTIMES[r] for r in args.runtimes}, "failures": failures,
              "gates": ("Zero vehicle collision events and teleports; no stopped-vehicle regression against "
                        "shipped in any case; arrivals >= 99.5% of shipped; beat matched fixed timer in every "
                        "case; pedestrian collision events not above shipped or fixed over the suite."),
              "summary": summarize(results),
              "cases": {r: {n: {c: {m: v.get(m) for m in METRICS} for c, v in rows.items()}
                            for n, rows in ctrl.items()} for r, ctrl in results.items()}}
    suffix = "" if args.demand == "v1" else f"-demand_{args.demand}"
    path = output / f"summary-{args.suite}-{'-'.join(args.runtimes)}{suffix}.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    print(f"BENCHMARK COMPLETE {path}", flush=True)


if __name__ == "__main__":
    main()
