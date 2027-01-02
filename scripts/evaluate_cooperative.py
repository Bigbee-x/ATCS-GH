#!/usr/bin/env python3
"""Run a cooperative-policy bundle through the audited diagnose_corridor.py path.

The diagnostic itself is not modified: its coordination layer is swapped for
one whose decisions come from the learned policy, so physics, services,
clearance, metrics and the report format are exactly those of every other
comparator. Arguments are diagnose_corridor.py's, plus --bundle.

    LIBSUMO_AS_TRACI=quiet .venv/bin/python3 scripts/evaluate_cooperative.py --bundle DIR \
        --route corridor_routes.rou.xml --seed 42 --output out.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ai"), str(ROOT / "scripts")]
import diagnose_corridor as dc  # noqa: E402
import cooperative_policy as cp  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bundle", required=True)
    parser.add_argument("--route", default="corridor_routes.rou.xml")
    parser.add_argument("--duration", type=int, default=7200)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", required=True)
    parser.add_argument("--clearance-mode", choices=dc.CLEARANCE_MODES)
    parser.add_argument("--box-clearance", type=float)
    parser.add_argument("--leading-interval", type=float)
    parser.add_argument("--box-timer", choices=dc.BOX_TIMERS)
    parser.add_argument("--box-hold", choices=dc.BOX_HOLDS)
    parser.add_argument("--protected-arrows", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--exit-tails", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--check-junction-collisions", action="store_true")
    parser.add_argument("--comm-profile", help="Override the bundle's training transport (coordinated arm only)")
    args, _unknown = parser.parse_known_args()
    manifest, agents = cp.load_bundle(args.bundle)
    uses = bool(manifest["uses_neighbour_messages"])

    class CooperativeLayer(dc.CoordinationLayer):
        def __init__(self, env, junctions, **kw):
            super().__init__(env, junctions, **kw)
            self.policy = cp.CooperativeController(env, self, agents, uses)

        def decide(self, now):
            actions = self.policy.decide(now, greedy=True)
            self.controller.decisions = self.policy.decisions
            return actions

    dc.CoordinationLayer = CooperativeLayer
    run = argparse.Namespace(controller="coordinated" if uses else "pressure", route=args.route,
                             duration=args.duration, seed=args.seed, clearance=True, transit=True, stations=None,
                             output=args.output, model_dir=None, occupancy_feature="legacy",
                             graded_exit_capacity=False, clearance_mode=args.clearance_mode,
                             supervisor=None, check_junction_collisions=args.check_junction_collisions,
                             box_clearance=args.box_clearance, leading_interval=args.leading_interval,
                             box_timer=args.box_timer, box_hold=args.box_hold,
                             protected_arrows=args.protected_arrows, exit_tails=args.exit_tails,
                             sensing=manifest["sensing"],
                             comm_profile=args.comm_profile or manifest.get("comm") or "ideal")
    report = dc.run(run)
    report["cooperative_bundle"] = {"path": str(Path(args.bundle).resolve()), "models": manifest["models"],
                                    "arm": manifest["arm"], "uses_neighbour_messages": uses,
                                    "training_seed": manifest["training_seed"], "rl_episodes": manifest.get("rl_episodes")}
    Path(args.output).write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
