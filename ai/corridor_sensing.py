"""Per-junction local sensing for the capacity-aware and coordinated controllers.

Each junction observes only its own four arms once per simulated second, as a
TSH-1 installation would: incoming lanes up to the head's range, receiving
lanes from the junction outwards, people at its corners and on its crossings,
and vehicles leaving its stop lines. It never reads a neighbour's internals.

Profiles
--------
``ideal``      Whole lanes, SUMO's planned movement (``getNextTLS``) and full
               receiving lanes. Quality ``simulator_only``: the information the
               shipped DQN was trained on. A research reference, not a sensor.
``tsh1_200m``  200 m of each incoming and receiving lane. Movement from the
               turn indicator within 35 m of the stop line (SUMO signals turns
               from about 50-75 m), otherwise from this lane's measured turning
               split. Seeded detection loss (2 %) and speed (0.3 m/s) and
               position (1 m) noise. These rates are assumptions, not measured
               TSH-1 accuracy. Pedestrian intent is split between the two
               crossings at a corner (no push-button model).

All randomness comes from one RNG seeded per run, consumed in a fixed order.
"""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
import random
from xml.etree import ElementTree as ET
from pathlib import Path

try:
    from .tsh1_corridor import CorridorMap
except ImportError:
    from tsh1_corridor import CorridorMap

HALT_SPEED = 0.1
BLINKER_RIGHT, BLINKER_LEFT = 1, 2
INDICATOR_RANGE_M = 35.0
SPLIT_WINDOW_S = 900.0
CAR_SPACING_M = 7.0        # car length 4.5 m + minGap 2.5 m (simulation/corridor_routes*.rou.xml)
TROTRO_SPACING_M = 10.0    # trotro 7.0 m + 3.0 m


@dataclass(frozen=True)
class SensingProfile:
    name: str
    range_m: float | None
    movement: str            # "simulator_route" | "indicator_or_split"
    exits: str               # "simulator_full_lane" | "segment"
    miss_probability: float = 0.0
    speed_sd: float = 0.0
    position_sd: float = 0.0
    pedestrian_intent: str = "simulator_only"   # or "corner_split"


PROFILES = {
    "ideal": SensingProfile("ideal", None, "simulator_route", "simulator_full_lane"),
    "tsh1_200m": SensingProfile("tsh1_200m", 200.0, "indicator_or_split", "segment", 0.02, 0.3, 1.0,
                                "corner_split"),
    # Restricted visibility (assumed rain/night degradation, not measured):
    # 120 m range, 10 % missed detections, doubled noise.
    "tsh1_degraded": SensingProfile("tsh1_degraded", 120.0, "indicator_or_split", "segment", 0.10, 0.6, 2.0,
                                    "corner_split"),
}


class CorridorTopology:
    """Mapped geometry and movements shared by sensing, messages and control."""

    def __init__(self, mapping: CorridorMap | None = None):
        self.map = mapping or CorridorMap()
        root = ET.parse(Path(__file__).resolve().parents[1] / "simulation/corridor.net.xml").getroot()
        self.via = {}          # internal lane -> (junction, link index)
        for c in root.findall("connection"):
            if c.get("tl") and c.get("via"):
                self.via[c.get("via")] = (c.get("tl"), int(c.get("linkIndex")))
        # Internal continuation lanes (after an internal junction) inherit their link.
        changed = True
        while changed:
            changed = False
            for c in root.findall("connection"):
                lane = f"{c.get('from')}_{c.get('fromLane')}"
                if lane in self.via and c.get("via") and c.get("via") not in self.via:
                    self.via[c.get("via")] = self.via[lane]
                    changed = True
        self.link_by_lanes = {}
        self.lane_movements = defaultdict(list)   # incoming lane -> [link index]
        for jid, links in self.map.topology.items():
            for index, link in links.items():
                self.link_by_lanes[(link["incoming"], link["outgoing"])] = (jid, index)
                self.lane_movements[link["incoming"]].append(index)
        # Each corridor link is seen from both ends; each head owns half of it.
        self.shared = {}   # edge -> {"upstream": jid, "downstream": jid, "length": m, "split": m}
        for jid, arms in self.map.arms.items():
            for arm, cfg in arms.items():
                for other, other_arms in self.map.arms.items():
                    if other != jid and any(a["edge"] == cfg["exit_edge"] for a in other_arms.values()):
                        length = self.map.lanes[cfg["exits"][0]]["length"]
                        self.shared[cfg["exit_edge"]] = {"upstream": jid, "downstream": other,
                                                         "length": length, "split": length / 2}
        self.crossing_of_corner = {}
        for jid, arms in self.map.arms.items():
            for index, arm in enumerate("NESW"):
                # Corner w_i sits between crossing c_i and c_{i-1} (net.xml order).
                self.crossing_of_corner[f":{jid}_w{index}"] = [f":{jid}_c{index}", f":{jid}_c{(index - 1) % 4}"]

    def movement_direction(self, jid, index):
        return self.map.topology[jid][index]["direction"]

    def lane_movement_by_direction(self, lane, direction):
        for index in self.lane_movements[lane]:
            jid = self.junction_of_lane(lane)
            if self.map.topology[jid][index]["direction"] == direction:
                return index
        return None

    def junction_of_lane(self, lane):
        for jid, arms in self.map.arms.items():
            if any(lane in cfg["lanes"] for cfg in arms.values()):
                return jid
        return None


class TurningSplit:
    """Measured departures per incoming lane over a sliding window."""

    def __init__(self, topology: CorridorTopology):
        self.topology = topology
        self.events = defaultdict(deque)   # lane -> deque[(time, index)]

    def record(self, lane, index, now):
        self.events[lane].append((now, index))
        while self.events[lane] and self.events[lane][0][0] < now - SPLIT_WINDOW_S:
            self.events[lane].popleft()

    def probabilities(self, lane):
        movements = self.topology.lane_movements[lane]
        counts = {m: 1.0 for m in movements}   # Laplace prior over permitted movements
        for _, index in self.events[lane]:
            if index in counts:
                counts[index] += 1
        total = sum(counts.values())
        return {m: c / total for m, c in counts.items()}


class JunctionSensing:
    """Samples every junction's local view once per simulated second."""

    def __init__(self, profile: str | SensingProfile = "ideal", seed: int = 0, topology: CorridorTopology | None = None):
        self.profile = PROFILES[profile] if isinstance(profile, str) else profile
        self.topology = topology or CorridorTopology()
        self.rng = random.Random(f"sensing:{self.profile.name}:{seed}")
        self.first_seen = {}
        self.previous_lane = {}      # vid -> (junction, incoming lane) while approaching a stop line
        self.split = TurningSplit(self.topology)
        self.time = None
        self.observations = {}

    def _quality(self):
        return "simulator_only" if self.profile.name == "ideal" else "measured"

    def sample(self, api, now=None):
        now = api.simulation.getTime() if now is None else now
        if self.time is not None and now <= self.time:
            return self.observations
        self.time = now
        topo, prof = self.topology, self.profile
        seen = set()
        observations = {}
        current_lane = {}
        for jid, arms in topo.map.arms.items():
            lanes, exits, departures = {}, {}, []
            for arm, cfg in arms.items():
                for lane in cfg["lanes"]:
                    length = topo.map.lanes[lane]["length"]
                    coverage = length if prof.range_m is None else min(prof.range_m, length)
                    tracks = []
                    for vid in api.lane.getLastStepVehicleIDs(lane):
                        distance = length - api.vehicle.getLanePosition(vid)
                        current_lane[vid] = (jid, lane)
                        if distance > coverage:
                            continue
                        if prof.miss_probability and self.rng.random() < prof.miss_probability:
                            continue
                        speed = api.vehicle.getSpeed(vid)
                        if prof.speed_sd:
                            speed = max(0.0, speed + self.rng.gauss(0.0, prof.speed_sd))
                        if prof.position_sd:
                            distance = min(coverage, max(0.0, distance + self.rng.gauss(0.0, prof.position_sd)))
                        seen.add(vid)
                        self.first_seen.setdefault(vid, now)
                        movement, basis, probabilities = self._movement(api, vid, jid, lane, distance)
                        tracks.append({"id": vid, "distance_m": distance, "speed_ms": speed,
                                       "wait_s": api.vehicle.getWaitingTime(vid),
                                       "age_s": now - self.first_seen[vid], "movement": movement,
                                       "movement_basis": basis, "movement_probabilities": probabilities,
                                       "class": api.vehicle.getTypeID(vid)})
                    tracks.sort(key=lambda t: t["distance_m"])
                    halted = [t for t in tracks if t["speed_ms"] < HALT_SPEED]
                    lanes[lane] = {"arm": arm, "length_m": length, "coverage_m": coverage, "tracks": tracks,
                                   "halted": len(halted),
                                   "queue_at_range_edge": prof.range_m is not None and coverage < length
                                   and any(t["distance_m"] >= coverage - 14 for t in halted)}
                for lane in cfg["exits"]:
                    length = topo.map.lanes[lane]["length"]
                    coverage = length if prof.exits == "simulator_full_lane" else min(prof.range_m, length)
                    seen_here = []
                    for vid in api.lane.getLastStepVehicleIDs(lane):
                        position = api.vehicle.getLanePosition(vid)
                        if position > coverage:
                            continue
                        if prof.miss_probability and self.rng.random() < prof.miss_probability:
                            continue
                        speed = api.vehicle.getSpeed(vid)
                        if prof.speed_sd:
                            speed = max(0.0, speed + self.rng.gauss(0.0, prof.speed_sd))
                        if prof.position_sd:
                            position = min(coverage, max(0.0, position + self.rng.gauss(0.0, prof.position_sd)))
                        spacing = TROTRO_SPACING_M if api.vehicle.getTypeID(vid) == "trotro" else CAR_SPACING_M
                        seen_here.append((position, speed, spacing))
                    seen_here.sort()
                    exits[lane] = {"arm": arm, "edge": cfg["exit_edge"], "length_m": length, "coverage_m": coverage,
                                   "vehicles": len(seen_here), "halted": sum(s < HALT_SPEED for _, s, _ in seen_here),
                                   "occupied_m": sum(sp for _, _, sp in seen_here),
                                   "positions_m": [round(p, 2) for p, _, _ in seen_here],
                                   "tail_m": seen_here[0][0] if seen_here else None,
                                   "tail_speed_ms": seen_here[0][1] if seen_here else None,
                                   "basis": "simulator_full_lane" if prof.exits == "simulator_full_lane" else "segment"}
            # Stop-line crossings: vehicles that left one of this junction's
            # incoming lanes since the last sample, now in its box or beyond.
            for vid, (pjid, plane) in list(self.previous_lane.items()):
                if pjid != jid or vid in current_lane and current_lane[vid] == (pjid, plane):
                    continue
                try:
                    road_lane = api.vehicle.getLaneID(vid)
                except Exception:
                    road_lane = ""
                link = topo.via.get(road_lane) or topo.link_by_lanes.get((plane, road_lane))
                if link and link[0] == jid:
                    index = link[1]
                    outgoing = topo.map.topology[jid][index]["outgoing"]
                    speed = api.vehicle.getSpeed(vid)
                    departures.append({"id": vid, "lane": plane, "movement": index, "outgoing": outgoing,
                                       "speed_ms": speed, "time_s": now})
                    self.split.record(plane, index, now)
            corners = {}
            for arm, cfg in arms.items():
                area = cfg["corner"]
                people = []
                for pid in api.edge.getLastStepPersonIDs(area):
                    if pid.startswith("station:"):
                        continue
                    if api.person.getSpeed(pid) >= HALT_SPEED:
                        continue
                    wait = api.person.getWaitingTime(pid)
                    if prof.pedestrian_intent == "simulator_only":
                        crossing = api.person.getNextEdge(pid)
                        people.append({"crossings": {crossing: 1.0}, "wait_s": wait})
                    else:
                        options = topo.crossing_of_corner[area]
                        people.append({"crossings": {c: 1.0 / len(options) for c in options}, "wait_s": wait})
                corners[area] = people
            crossings = {f":{jid}_c{i}": len(api.edge.getLastStepPersonIDs(f":{jid}_c{i}")) for i in range(4)}
            observations[jid] = {"junction": jid, "sample_time_s": now, "profile": prof.name,
                                 "quality": self._quality(), "lanes": lanes, "exits": exits,
                                 "departures": departures, "corners": corners, "crossings_occupied": crossings}
        # Remember who is approaching a stop line, to see them cross next second.
        self.previous_lane = {vid: where for vid, where in current_lane.items()}
        self.first_seen = {v: t for v, t in self.first_seen.items() if v in seen}
        self.observations = observations
        return observations

    def _movement(self, api, vid, jid, lane, distance):
        prof, topo = self.profile, self.topology
        if prof.movement == "simulator_route":
            tls = api.vehicle.getNextTLS(vid)
            if tls and tls[0][0] == jid and tls[0][1] in topo.map.topology[jid]:
                return tls[0][1], "simulator_route", {tls[0][1]: 1.0}
            return None, "unavailable", {}
        movements = topo.lane_movements[lane]
        if len(movements) == 1:
            return movements[0], "lane_assignment", {movements[0]: 1.0}
        if distance <= INDICATOR_RANGE_M:
            signals = api.vehicle.getSignals(vid)
            direction = "r" if signals & BLINKER_RIGHT else "l" if signals & BLINKER_LEFT else "s"
            index = topo.lane_movement_by_direction(lane, direction)
            if index is None and direction == "l":
                index = topo.lane_movement_by_direction(lane, "t")
            if index is not None:
                return index, "indicator", {index: 1.0}
        probabilities = self.split.probabilities(lane)
        best = max(probabilities, key=probabilities.get)
        return best, "lane_split", probabilities
