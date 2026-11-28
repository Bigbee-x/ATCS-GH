#!/usr/bin/env python3
"""Per-step forensic trace of an audited corridor run. Read-only.

Runs ``scripts/diagnose_corridor.run()`` unchanged, so the controller, services,
seed and report are the audited ones. Extra TraCI *reads* after every step
record what the 300-second summary series cannot show:

* signal aspects requested by the controller versus applied after the crossing
  guard, and every green-to-red change that skipped yellow;
* vehicles braking harder than their comfortable deceleration, with the signal,
  leader gap and crossing occupancy at that moment;
* SUMO collision events with the physical bumper gap (a SUMO "collision" is a
  gap below minGap, not necessarily an overlap);
* per-junction queues, crossing occupancy, controller proposals and overrides;
* detailed vehicle state on chosen lanes inside chosen time windows.

The report JSON must match an untraced run exactly; compare it before using
the trace (see --expect).

    LIBSUMO_AS_TRACI=quiet .venv/bin/python3 scripts/trace_corridor.py \
        --controller adaptive --route corridor_routes.rou.xml --seed 20261121 \
        --clearance --transit --occupancy-feature legacy --no-graded-exit-capacity \
        --window 3700:3800 --lanes ACH_J2toJ1 --output RUN/adaptive-morning.json \
        --trace RUN/adaptive-morning.trace.jsonl
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ai"), str(ROOT / "scripts")]
import diagnose_corridor as dc  # noqa: E402  (bootstraps SUMO paths)
import traci  # noqa: E402
from corridor_env import JUNCTIONS, JUNCTION_IDS  # noqa: E402

COMFORT_DECEL = {"car": 4.5, "trotro": 3.5}
APPROACHES = ("N", "E", "S", "W")


class Recorder:
    def __init__(self, path: Path, windows, lanes):
        self.handle = path.open("w")
        self.windows = windows
        self.lane_prefixes = tuple(lanes)
        self.env = None
        self.runtime = None
        self.previous = {}
        self.previous_requested = {}
        self.min_gap = {}
        self.decel = {}
        self.boarding = {}

    def write(self, row):
        self.handle.write(json.dumps(row, separators=(",", ":")) + "\n")

    def in_window(self, now):
        return any(start <= now <= end for start, end in self.windows)

    def vehicle_static(self, vid):
        if vid not in self.min_gap:
            self.min_gap[vid] = traci.vehicle.getMinGap(vid)
            self.decel[vid] = (traci.vehicle.getDecel(vid), traci.vehicle.getEmergencyDecel(vid))
        return self.min_gap[vid], self.decel[vid]

    def link_context(self, vid):
        tls = traci.vehicle.getNextTLS(vid)
        if not tls:
            return None
        jid, index, distance, state = tls[0]
        return {"junction": jid, "link": index, "distance": round(distance, 2), "state": state}

    def leader(self, vid):
        found = traci.vehicle.getLeader(vid, 60.0)
        if not found or not found[0]:
            return None
        min_gap, _ = self.vehicle_static(vid)
        # getLeader excludes the follower's minGap; add it back for bumper distance.
        return {"id": found[0], "gap_after_min_gap": round(found[1], 3),
                "bumper_gap": round(found[1] + min_gap, 3), "speed": round(traci.vehicle.getSpeed(found[0]), 3)}

    def crossing_occupancy(self, jid):
        return [len(traci.edge.getLastStepPersonIDs(f":{jid}_c{i}")) for i in range(4)]

    def step(self):
        env, runtime = self.env, self.runtime
        if env is None:
            return
        now = traci.simulation.getTime()
        row = {"t": now, "kind": "step", "junctions": {}}
        changes = []
        for jid in JUNCTION_IDS:
            js = env._jstate[jid]
            cfg = JUNCTIONS[jid]
            requested = cfg.phase_signals[js.phase]
            actual = traci.trafficlight.getRedYellowGreenState(jid)
            prior = self.previous.get(jid)
            halting = [traci.edge.getLastStepHaltingNumber(e) for e in cfg.incoming_edges]
            waiting = [round(traci.edge.getWaitingTime(e), 1) for e in cfg.incoming_edges]
            row["junctions"][jid] = {
                "phase": js.phase, "timer": js.phase_timer, "yellow": js.in_yellow,
                "requested": requested, "actual": actual, "halting": halting, "waiting": waiting,
                "crossings": self.crossing_occupancy(jid),
            }
            if prior is not None:
                for index, (old, new) in enumerate(zip(prior, actual)):
                    if old in "Gg" and new in "rs":
                        changes.append({"junction": jid, "link": index, "from": old, "to": new,
                                        "requested": requested[index],
                                        "requested_before": self.previous_requested[jid][index]})
            self.previous[jid] = actual
            self.previous_requested[jid] = requested
        if changes:
            approaching = {}
            for vid in traci.vehicle.getIDList():
                context = self.link_context(vid)
                if context is None or context["distance"] > 120:
                    continue
                approaching.setdefault((context["junction"], context["link"]), []).append(
                    {"id": vid, "distance": context["distance"], "speed": round(traci.vehicle.getSpeed(vid), 3),
                     "type": traci.vehicle.getTypeID(vid)})
            for change in changes:
                change["approaching"] = approaching.get((change["junction"], change["link"]), [])
            self.write({"t": now, "kind": "abrupt_red", "changes": changes})
        hard = []
        for vid in traci.vehicle.getIDList():
            accel = traci.vehicle.getAcceleration(vid)
            vtype = traci.vehicle.getTypeID(vid)
            if accel > -COMFORT_DECEL.get(vtype, 4.5) - 1e-6:
                continue
            hard.append({"id": vid, "type": vtype, "accel": round(accel, 3),
                         "speed": round(traci.vehicle.getSpeed(vid), 3), "lane": traci.vehicle.getLaneID(vid),
                         "pos": round(traci.vehicle.getLanePosition(vid), 2), "next_tls": self.link_context(vid),
                         "leader": self.leader(vid), "stop_state": traci.vehicle.getStopState(vid)})
        if hard:
            self.write({"t": now, "kind": "hard_brake", "vehicles": hard})
        collisions = traci.simulation.getCollisions()
        if collisions:
            rows = []
            for c in collisions:
                detail = {k: getattr(c, k) for k in ("collider", "victim", "colliderType", "victimType",
                                                     "colliderSpeed", "victimSpeed", "type", "lane", "pos")}
                try:
                    detail["collider_leader"] = self.leader(c.collider)
                    detail["collider_pos"] = traci.vehicle.getLanePosition(c.collider)
                    detail["victim_pos"] = traci.vehicle.getLanePosition(c.victim)
                    detail["victim_length"] = traci.vehicle.getLength(c.victim)
                    detail["collider_min_gap"] = traci.vehicle.getMinGap(c.collider)
                except traci.exceptions.TraCIException:
                    pass
                rows.append(detail)
            self.write({"t": now, "kind": "collision", "events": rows})
        if runtime is not None:
            transit = runtime.transit
            current = {vid: a["station"]["id"] for vid, a in transit.assignments.items()}
            for vid, station in current.items():
                state = transit.vehicle_state(vid)
                key = (vid, state.get("boarding"))
                if self.boarding.get(vid) != key:
                    self.boarding[vid] = key
                    self.write({"t": now, "kind": "boarding", "vehicle": vid, "station": station, **state})
            if runtime.controller is not None and runtime.controller.time == now:
                receiving = {}
                for jid, obs in runtime.controller.observations.items():
                    receiving[jid] = {lane: {"fullness": round(d["fullness"], 3), "blocked": d["blocked"]}
                                      for lane, d in obs["receiving"].items() if d["blocked"] or d["fullness"] > 0.5}
                row["receiving"] = receiving
        # Vehicle-pedestrian proximity inside the junctions: front-bumper centre
        # of each vehicle on a junction internal lane versus each walker on a
        # crossing of the same junction. Diagnostic exposure, not SUMO's check.
        walkers = {}
        for pid in traci.person.getIDList():
            edge = traci.person.getRoadID(pid)
            if edge.startswith(":J") and "_c" in edge:
                walkers.setdefault(edge.split("_")[0][1:], []).append((pid, traci.person.getPosition(pid)))
        if walkers:
            close = []
            for vid in traci.vehicle.getIDList():
                lane = traci.vehicle.getLaneID(vid)
                if not lane.startswith(":J"):
                    continue
                jid = lane.split("_")[0][1:]
                if jid not in walkers:
                    continue
                x, y = traci.vehicle.getPosition(vid)
                speed = traci.vehicle.getSpeed(vid)
                for pid, (px, py) in walkers[jid]:
                    distance = ((x - px) ** 2 + (y - py) ** 2) ** 0.5
                    if distance < 3.0:
                        close.append({"vehicle": vid, "person": pid, "distance": round(distance, 2),
                                      "speed": round(speed, 2), "lane": lane})
            if close:
                self.write({"t": now, "kind": "pedestrian_proximity", "pairs": close})
        if self.in_window(now):
            detail = []
            for vid in traci.vehicle.getIDList():
                lane = traci.vehicle.getLaneID(vid)
                if not lane.startswith(self.lane_prefixes):
                    continue
                min_gap, (decel, emergency) = self.vehicle_static(vid)
                detail.append({"id": vid, "type": traci.vehicle.getTypeID(vid), "lane": lane,
                               "pos": round(traci.vehicle.getLanePosition(vid), 3),
                               "speed": round(traci.vehicle.getSpeed(vid), 3),
                               "accel": round(traci.vehicle.getAcceleration(vid), 3),
                               "wait": traci.vehicle.getWaitingTime(vid), "min_gap": min_gap,
                               "decel": decel, "emergency_decel": emergency,
                               "route_next": traci.vehicle.getRoute(vid)[traci.vehicle.getRouteIndex(vid) + 1:][:1],
                               "next_tls": self.link_context(vid), "leader": self.leader(vid),
                               "lane_change": traci.vehicle.getLaneChangeState(vid, -1)[1] if traci.vehicle.getLaneIndex(vid) > 0 else None})
            persons = []
            for pid in traci.person.getIDList():
                edge = traci.person.getRoadID(pid)
                if edge.startswith(":J"):
                    persons.append({"id": pid, "edge": edge, "pos": round(traci.person.getLanePosition(pid), 2),
                                    "speed": round(traci.person.getSpeed(pid), 2),
                                    "next": traci.person.getNextEdge(pid)})
            row["vehicles"] = detail
            row["persons"] = persons
            row["full"] = True
        self.write(row)

    def decision(self, now, proposals, actions, decisions):
        self.write({"t": now, "kind": "decision", "proposals": proposals, "actions": actions,
                    "decisions": decisions})

    def close(self):
        self.handle.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--controller", choices=["dqn", "fixed", "expert", "adaptive", "pressure", "coordinated"],
                        default="adaptive")
    parser.add_argument("--sensing", choices=sorted(dc.SENSING_PROFILES))
    parser.add_argument("--comm-profile", choices=sorted(dc.COMM_PROFILES))
    parser.add_argument("--box-clearance", type=float)
    parser.add_argument("--box-timer", choices=dc.BOX_TIMERS)
    parser.add_argument("--leading-interval", type=float)
    parser.add_argument("--box-hold", choices=dc.BOX_HOLDS)
    parser.add_argument("--protected-arrows", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--exit-tails", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--check-junction-collisions", action="store_true")
    parser.add_argument("--route", default="corridor_routes.rou.xml")
    parser.add_argument("--duration", type=int, default=7200)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--clearance", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--transit", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--stations")
    parser.add_argument("--output", required=True)
    parser.add_argument("--model-dir")
    parser.add_argument("--occupancy-feature", choices=["legacy", "fullness"])
    parser.add_argument("--graded-exit-capacity", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--clearance-mode", choices=dc.CLEARANCE_MODES)
    parser.add_argument("--supervisor", choices=dc.SUPERVISOR_MODES)
    parser.add_argument("--switch-clearance-at", nargs=2, metavar=("SIM_STEP", "MODE"),
                        help="Counterfactual: change the guard mode before simulating step SIM_STEP+1")
    parser.add_argument("--trace", required=True, help="JSONL trace output")
    parser.add_argument("--window", action="append", default=[], help="START:END sim seconds for full vehicle detail")
    parser.add_argument("--lanes", action="append", default=[], help="Lane/edge prefix for window detail")
    parser.add_argument("--expect", help="Untraced report whose traffic metrics must match exactly")
    parser.add_argument("--sumo-option", action="append", default=[],
                        help="Extra SUMO option for diagnosis, e.g. --sumo-option=--collision.check-junctions")
    args = parser.parse_args()
    if args.sumo_option:
        real_start = traci.start

        def start(command, *a, **k):
            return real_start(list(command) + [x for item in args.sumo_option for x in item.split("=", 1)], *a, **k)

        traci.start = start
    windows = [tuple(float(x) for x in item.split(":")) for item in args.window]
    recorder = Recorder(Path(args.trace), windows, args.lanes or [""])

    class TracedEnv(dc.CorridorEnv):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            recorder.env = self

        def apply_actions(self, actions):
            if recorder.runtime is None or recorder.runtime.controller is None:
                recorder.decision(self._sim_step, None, dict(actions), None)
            return super().apply_actions(actions)

    switch = None
    if args.switch_clearance_at:
        if args.switch_clearance_at[1] not in dc.CLEARANCE_MODES:
            parser.error("Unknown clearance mode")
        switch = (int(args.switch_clearance_at[0]), args.switch_clearance_at[1])
        if switch[1] == "legacy_abrupt_red" and (args.box_hold in ("clearing", "geometric") or args.protected_arrows
                                                 or args.exit_tails
                                                 or (args.leading_interval or 0) > 0):
            parser.error("--switch-clearance-at legacy_abrupt_red cannot be combined with --box-hold clearing/geometric, --exit-tails, "
                         "--protected-arrows or a leading interval (CrossingSafety refuses that combination)")

    class TracedRuntime(dc.CorridorRuntime):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            recorder.runtime = self

        def before_step(self):
            if switch and self.env._sim_step >= switch[0] and self.clearance.mode != switch[1]:
                recorder.write({"t": self.env._sim_step, "kind": "counterfactual", "clearance_mode": switch[1]})
                self.clearance.mode = switch[1]
            return super().before_step()

        def select_actions(self, proposals, locked=()):
            actions = super().select_actions(proposals, locked)
            recorder.decision(self.env._sim_step, dict(proposals), dict(actions),
                              json.loads(json.dumps(self.controller.decisions)) if self.controller else None)
            return actions

    dc.CorridorEnv = TracedEnv
    dc.CorridorRuntime = TracedRuntime
    real_step = traci.simulationStep

    def traced_step(*a, **k):
        result = real_step(*a, **k)
        recorder.step()
        return result

    traci.simulationStep = traced_step
    try:
        report = dc.run(args)
    finally:
        traci.simulationStep = real_step
        recorder.close()
    if args.expect:
        expected = json.loads(Path(args.expect).read_text())
        keys = ("duration", "stopped_vehicle_seconds", "mean_stopped_vehicles", "arrived", "departed",
                "active_at_end", "remaining_expected", "collisions", "collision_events", "teleports", "boarded",
                "completed_mean_trip_seconds", "completed_p95_trip_seconds", "unfinished_mean_age_seconds",
                "max_green_seconds", "actions", "decision_reasons")
        mismatched = [k for k in keys if k in expected and json.loads(json.dumps(report.get(k))) != expected[k]]
        print(json.dumps({"expected": args.expect, "mismatched": mismatched}), flush=True)
        if mismatched:
            sys.exit(2)


if __name__ == "__main__":
    main()
