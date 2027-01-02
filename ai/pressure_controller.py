"""Capacity-aware max-pressure signal control, with optional neighbour coordination.

A transparent benchmark controller (docs/corridor-coordination.md). Each
junction chooses among its four protected phases from its own sensed view
(``corridor_sensing``) and, in coordinated mode, from neighbour messages that
have already been delivered (``neighbour_messages``). It never reads another
junction's internal state. The environment still enforces minimum green and
the full yellow, and ``CrossingSafety`` still applies pedestrian and box
clearance to whatever phase is chosen.

Scoring, per phase p and junction j (units: vehicle equivalents)
----------------------------------------------------------------
movement demand u_m
    Vehicles that phase p can actually discharge on movement m. Lanes are read
    from the stop line back: the run of vehicles stops at the first one whose
    movement p does not serve (it would block the lane), so a left-turner at
    the head of a shared lane gives that lane no through demand. Slow (<3 m/s)
    or stopped vehicles and those due within 10 s count 1; free-flowing ones
    fade to 0 over the next 30 s. A queue reaching the edge of a range-limited
    sensor adds RANGE_EDGE_BONUS (estimated).
shared-lane backlog
    Vehicles behind the discharging run of a shared lane are held until phase
    p moves the head, so they add BACKLOG_CREDIT each to p (without this, a
    single shared lane such as J0's west arm looks empty to every phase).
receiving lane o
    Blocked when >= 85 % full or the nearest vehicle is within 12 m of the
    junction and slower than 1 m/s (the supervisor's rule): w_m = 0.
    Otherwise w_m = min(u_m, free_o): demand capped by the space left on the
    receiving lane. The textbook "minus the downstream queue" term was tried
    first and removed: it starved the corridor whenever a few cars waited at
    the far stop line of a 280 m link that still had room (tuning seeds,
    docs/corridor-coordination.md). Unknown space is never assumed empty or
    unlimited.
pedestrians
    Each person waiting for a crossing that p walks adds 0.5 + min(wait, 90)/30
    (the supervisor's scale), weighted by the intent probability.
coordination (coordinated mode only, from fresh messages)
    + ARRIVAL_WEIGHT x vehicles the upstream neighbour forecasts to reach an
      arm p serves within the next ARRIVAL_HORIZON_S;
    downstream queue reduced by the discharge the downstream neighbour's
    tentative service window implies during the same horizon;
    the unseen part of a shared link taken from the neighbour's own segment.

Arbitration, once minimum green has passed (reason codes in telemetry)
----------------------------------------------------------------------
1. bounded_fairness: a phase whose oldest demand waited >= MAX_WAIT_S is
   served next, but pre-empts a still-discharging green only after that green
   had PROTECTED_SERVICE seconds.
2. maximum_green: the current green ends at MAX_GREEN if anything competes.
3. current_exhausted: the current phase can discharge nothing.
4. gap_out: the current phase has less than one queued vehicle left (actuated
   gap-out); serve the highest-pressure competitor.
5. pressure_override: a competitor's pressure exceeds PRESSURE_OVERRIDE x the
   current one plus SWITCH_LOSS (the discharge lost to yellow and start-up,
   5 s x 0.5 veh/s x 2 lanes); otherwise hold. An absolute margin alone was
   tried first: in light traffic it never fired and greens ran to fairness.
"""
from __future__ import annotations

from collections import defaultdict, deque
import math

try:
    from .neighbour_messages import (SCHEMA, MESSAGE_TTL_S, InProcessBroker, NeighbourView, PROFILES as COMM_PROFILES,
                                     network_digest)
    from .corridor_sensing import JunctionSensing, CorridorTopology, CAR_SPACING_M
except ImportError:
    from neighbour_messages import (SCHEMA, MESSAGE_TTL_S, InProcessBroker, NeighbourView, PROFILES as COMM_PROFILES,
                                    network_digest)
    from corridor_sensing import JunctionSensing, CorridorTopology, CAR_SPACING_M

NS_THROUGH, NS_LEFT, NS_YELLOW, EW_THROUGH, EW_LEFT, EW_YELLOW = 0, 1, 2, 3, 4, 5
PHASES = (NS_THROUGH, NS_LEFT, EW_THROUGH, EW_LEFT)
PHASE_NAMES = {0: "NS_THROUGH", 1: "NS_LEFT", 2: "NS_YELLOW", 3: "EW_THROUGH", 4: "EW_LEFT", 5: "EW_YELLOW"}
ACTION_OF_PHASE = {NS_THROUGH: 1, NS_LEFT: 2, EW_THROUGH: 3, EW_LEFT: 4}
HOLD = 0
YELLOW_S = 3.0
MIN_GREEN = {NS_THROUGH: 10.0, NS_LEFT: 8.0, EW_THROUGH: 10.0, EW_LEFT: 8.0}
MAX_GREEN = {NS_THROUGH: 90.0, NS_LEFT: 25.0, EW_THROUGH: 90.0, EW_LEFT: 25.0}
# Matched fixed-timer windows less the yellow (as the bounded_service supervisor).
PROTECTED_SERVICE = {NS_THROUGH: 37.0, NS_LEFT: 12.0, EW_THROUGH: 22.0, EW_LEFT: 8.0}
MAX_WAIT_S = 90.0             # the supervisor's MAX_DEMAND_AGE, but never below PROTECTED_SERVICE
SATURATION_FLOW = 0.5          # veh/s per lane, a conventional 1800 veh/h
LOST_TIME_S = 5.0              # 3 s yellow + ~2 s start-up loss
SWITCH_LOSS = LOST_TIME_S * SATURATION_FLOW * 2
PRESSURE_OVERRIDE = 2.0        # end a still-discharging green only for a clearly larger backlog
GAP_S = 3.0                    # a vehicle due within this counts as still queued
APPROACH_WINDOW_S = 30.0
ARRIVAL_SOON_S = 10.0
QUEUE_SPEED_MS = 3.0
BACKLOG_CREDIT = 1.0           # vehicles held behind a shared-lane head count for the head's phase
RANGE_EDGE_BONUS = 10.0
BLOCKED_FULLNESS = 0.85
ARRIVAL_WEIGHT = 0.5
ARRIVAL_HORIZON_S = 15.0
FORECAST_HORIZON_S = 30.0
PEDESTRIAN_SCALE = 30.0


def _phase_tables(junctions):
    """served[jid][phase] = link indices that the phase actually releases, and
    walk[jid][phase] = crossing edges in WALK. Right turns are not released
    during protected-left phases (CrossingSafety: no right-on-red)."""
    served, walk = {}, {}
    for jid, cfg in junctions.items():
        served[jid], walk[jid] = {}, {}
        for phase in PHASES:
            signal = cfg.phase_signals[phase]
            vehicle_links = len(signal) - 4
            served[jid][phase] = set()
            for index in range(vehicle_links):
                if signal[index] in "Gg":
                    served[jid][phase].add(index)
            walk[jid][phase] = {f":{jid}_c{i}" for i in range(4) if signal[vehicle_links + i] in "Gg"}
    return served, walk


class PressureController:
    """Per-junction capacity-aware max pressure; decisions are independent."""

    def __init__(self, env, junctions, topology: CorridorTopology, coordinated=False):
        self.env = env
        self.topology = topology
        self.coordinated = coordinated
        self.served, self.walk = _phase_tables(junctions)
        for jid in self.served:
            for phase in (NS_LEFT, EW_LEFT):
                self.served[jid][phase] = {i for i in self.served[jid][phase]
                                           if topology.movement_direction(jid, i) != "r"}
        self.arm_of_lane = {lane: (jid, arm) for jid, arms in topology.map.arms.items()
                            for arm, cfg in arms.items() for lane in cfg["lanes"]}
        self.arms_of_phase = {jid: {p: {self.arm_of_lane[topology.map.topology[jid][i]["incoming"]][1]
                                         for i in self.served[jid][p]} for p in PHASES} for jid in self.served}
        self.decisions = {}
        self.intentions = {}

    # ── observation helpers ────────────────────────────────────────────────
    def _receiving(self, jid, lane, obs, view, now):
        """(blocked, free vehicle spaces, queue, basis) for one receiving lane."""
        exit_obs = obs["exits"].get(lane)
        if exit_obs is None:
            return False, math.inf, 0.0, "unmapped"
        length, coverage = exit_obs["length_m"], exit_obs["coverage_m"]
        occupied, halted, basis = exit_obs["occupied_m"], exit_obs["halted"], exit_obs["basis"]
        shared = self.topology.shared.get(exit_obs["edge"])
        tail_close = exit_obs["tail_m"] is not None and exit_obs["tail_m"] < 12 and exit_obs["tail_speed_ms"] < 1.0
        if coverage < length - 0.01:
            unseen = length - coverage
            remote = None
            if shared and view is not None:
                message = view.current(shared["downstream"], now)
                if message is not None:
                    for segment in message.get("link_segments", []):
                        if segment.get("lane") == lane and segment["quality"] != "unavailable":
                            remote = segment
            if remote is not None:
                # The neighbour owns [split, length] and reports each vehicle's
                # position; add only those beyond our own coverage (no double count).
                for position, speed, spacing in remote["vehicles_detail"]:
                    if position > coverage:
                        occupied += spacing
                        halted += speed < 0.1
                basis = "fused"
            elif shared:
                # Unknown far end of a short link: assume half full, never empty.
                occupied += 0.5 * unseen
                halted += 0.5 * unseen / CAR_SPACING_M
                basis = "assumed_half_full"
            else:
                basis = "segment_plus_open_road"   # a 1.2-1.5 km boundary exit
        fullness = occupied / max(length, 1e-6)
        blocked = fullness >= BLOCKED_FULLNESS or tail_close
        free = max(0.0, (BLOCKED_FULLNESS * length - occupied) / CAR_SPACING_M)
        queue = halted
        if self.coordinated and shared and view is not None:
            message = view.current(shared["downstream"], now)
            if message is not None:
                drain = 0.0
                for phase, window in (message["signal"].get("intention") or {}).get("windows", {}).items():
                    overlap = max(0.0, min(window["end_s"], now + ARRIVAL_HORIZON_S) - max(window["start_s"], now))
                    if phase in ("NS_THROUGH", "EW_THROUGH") and self._serves_lane_downstream(shared, phase):
                        drain += overlap * SATURATION_FLOW
                queue = max(0.0, queue - drain)
        return blocked, free, queue, basis

    @staticmethod
    def _serves_lane_downstream(shared, phase):
        # The corridor links are N-S roads: their stop lines are released by NS phases.
        return phase.startswith("NS")

    def _arrivals(self, jid, view, now):
        """Forecast vehicles reaching each of this junction's arms within the horizon."""
        totals = defaultdict(float)
        if not self.coordinated or view is None:
            return totals
        for neighbour in view.state:
            message = view.current(neighbour, now)
            if message is None:
                continue
            for forecast in message.get("outbound_forecast", []):
                if forecast.get("towards") != jid:
                    continue
                start, end = forecast["arrival_window_s"]
                overlap = max(0.0, min(end, now + ARRIVAL_HORIZON_S) - max(start, now))
                width = max(end - start, 1.0)
                totals[forecast["arm"]] += forecast["count"] * overlap / width * forecast.get("confidence", 0.5)
        return totals

    # ── scoring ────────────────────────────────────────────────────────────
    def score(self, jid, obs, view, now):
        movements = {p: defaultdict(float) for p in PHASES}
        queued = {p: 0.0 for p in PHASES}
        backlog = {p: 0.0 for p in PHASES}
        oldest = {p: 0.0 for p in PHASES}
        lanes_blocked = {p: [] for p in PHASES}
        for lane, data in obs["lanes"].items():
            tracks = data["tracks"]
            if not tracks:
                continue
            for phase in PHASES:
                served = self.served[jid][phase]
                count = 0
                for k, track in enumerate(tracks):
                    probabilities = track["movement_probabilities"] or {}
                    p_served = sum(pr for index, pr in probabilities.items() if index in served)
                    if p_served < 0.5:
                        if k == 0:
                            lanes_blocked[phase].append(lane)
                        elif count:
                            # Shared lane: everyone behind the discharging run is
                            # held until this phase moves the head, so the phase
                            # serving the head carries their backlog too.
                            for rest in tracks[k:]:
                                rest_eta = rest["distance_m"] / max(rest["speed_ms"], 1.0)
                                if rest["speed_ms"] < QUEUE_SPEED_MS or rest_eta <= ARRIVAL_SOON_S:
                                    backlog[phase] += BACKLOG_CREDIT
                                else:
                                    backlog[phase] += BACKLOG_CREDIT * max(
                                        0.0, 1.0 - (rest_eta - ARRIVAL_SOON_S) / APPROACH_WINDOW_S)
                        break
                    movement = max((i for i in probabilities if i in served), key=probabilities.get)
                    eta = track["distance_m"] / max(track["speed_ms"], 1.0)
                    # Slow or stopped vehicles are the queue; free-flowing ones
                    # count fully if due within ARRIVAL_SOON_S, fading to zero
                    # over the next APPROACH_WINDOW_S.
                    if track["speed_ms"] < QUEUE_SPEED_MS or eta <= ARRIVAL_SOON_S:
                        weight = 1.0
                    else:
                        weight = max(0.0, 1.0 - (eta - ARRIVAL_SOON_S) / APPROACH_WINDOW_S)
                    movements[phase][movement] += weight * p_served
                    if track["speed_ms"] < QUEUE_SPEED_MS or eta <= GAP_S:
                        queued[phase] += p_served
                    count += 1
                    if k == 0:
                        # Continuous stopped time of the head vehicle: what a
                        # camera can time at the stop line. Detection age would
                        # include free-flow travel on an ideal 1.5 km lane.
                        oldest[phase] = max(oldest[phase], track["wait_s"])
                if count and count == len(tracks) and data["queue_at_range_edge"]:
                    movements[phase][movement] += RANGE_EDGE_BONUS
        arrivals = self._arrivals(jid, view, now)
        # Without push-button data a person at a corner is split between its two
        # crossings. Someone still standing while one of them shows WALK must
        # be waiting for the other one, so move their weight there.
        current = self.env._jstate[jid].phase
        walking_now = self.walk[jid].get(current, set()) if current in PHASES else set()
        corners = {}
        for area, people in obs["corners"].items():
            adjusted = []
            for person in people:
                crossings = person["crossings"]
                if len(crossings) > 1 and any(c in walking_now for c in crossings):
                    others = {c: p for c, p in crossings.items() if c not in walking_now}
                    if others:
                        total_p = sum(others.values())
                        crossings = {c: p / total_p for c, p in others.items()}
                adjusted.append({**person, "crossings": crossings})
            corners[area] = adjusted
        result, blocked_exits = {}, set()
        for phase in PHASES:
            vehicle, details = 0.0, []
            for index, demand in movements[phase].items():
                outgoing = self.topology.map.topology[jid][index]["outgoing"]
                blocked, free, queue, basis = self._receiving(jid, outgoing, obs, view, now)
                if blocked:
                    blocked_exits.add(outgoing)
                    weight = 0.0
                else:
                    # Storage, not the far-end queue, limits a short link:
                    # discharge is capped by the space the receiving lane has.
                    weight = min(demand, free)
                vehicle += weight
                details.append({"link": index, "demand": round(demand, 2), "receiving": outgoing,
                                "blocked": blocked, "free": round(free, 1) if math.isfinite(free) else None,
                                "downstream_queue": round(queue, 1), "basis": basis, "weight": round(weight, 2)})
            pedestrians, ped_count = 0.0, 0.0
            for area, people in corners.items():
                for person in people:
                    for crossing, probability in person["crossings"].items():
                        if crossing in self.walk[jid][phase]:
                            pedestrians += probability * (0.5 + min(person["wait_s"], 90.0) / PEDESTRIAN_SCALE)
                            ped_count += probability
                            oldest[phase] = max(oldest[phase], person["wait_s"] * (probability >= 0.5))
            arrival = ARRIVAL_WEIGHT * sum(arrivals.get(arm, 0.0) for arm in self.arms_of_phase[jid][phase])
            unblock = backlog[phase] if vehicle > 0 else 0.0
            total = vehicle + unblock + pedestrians + arrival
            # Queue still to discharge now (gap-out test): served queued vehicles
            # whose exit is open, plus waiting people for the phase's crossings.
            open_queue = queued[phase] if vehicle > 0 else 0.0
            result[phase] = {"total": total, "vehicle": vehicle, "unblock": unblock, "pedestrian": pedestrians,
                             "arrival": arrival, "queued": open_queue + ped_count, "pedestrians_waiting": ped_count,
                             "oldest_s": oldest[phase],
                             "lanes_blocked_by_head": lanes_blocked[phase], "movements": details}
        return result, sorted(blocked_exits)

    # ── decision ───────────────────────────────────────────────────────────
    def decide(self, observations, views, now):
        actions = {}
        for jid, obs in observations.items():
            js = self.env._jstate[jid]
            view = views.get(jid) if views else None
            scores, blocked = self.score(jid, obs, view, now)
            current = js.phase
            chosen, reason = current, "minimum_green"
            if self.env._can_switch(jid):
                total = {p: scores[p]["total"] for p in PHASES}
                available = [p for p in PHASES if total[p] > 0]
                timer = js.phase_timer
                if not available:
                    reason = "no_demand"
                else:
                    best = max(available, key=lambda p: (total[p], p == current))
                    starving = [p for p in available if p != current and scores[p]["oldest_s"] >= MAX_WAIT_S]
                    protected = current in available and timer < PROTECTED_SERVICE[current]
                    others = [p for p in available if p != current]
                    best_other = max(others, key=lambda p: total[p]) if others else None
                    if starving and not protected:
                        chosen = max(starving, key=lambda p: (scores[p]["oldest_s"], total[p]))
                        reason = "bounded_fairness"
                    elif timer >= MAX_GREEN[current] and others:
                        chosen, reason = best_other, "maximum_green"
                    elif current not in available:
                        chosen, reason = best, "current_exhausted"
                    elif scores[current]["queued"] < 1.0 and best_other is not None:
                        # Its standing queue has cleared: give the time to the
                        # highest capacity-aware pressure (actuated gap-out).
                        chosen, reason = best_other, "gap_out"
                    elif (best_other is not None and
                          total[best_other] > PRESSURE_OVERRIDE * total[current] + SWITCH_LOSS):
                        chosen, reason = best_other, "pressure_override"
                    else:
                        reason = "hold_pressure" if not starving else "protected_service"
            action = ACTION_OF_PHASE[chosen] if chosen != current else HOLD
            actions[jid] = action
            self.intentions[jid] = self._intention(jid, js, chosen, scores, now)
            neighbour = view.summary(now) if view is not None else None
            self.decisions[jid] = {
                "kind": "coordinated_pressure" if self.coordinated else "pressure",
                "applied_action": action, "reason": reason,
                "requested_phase": PHASE_NAMES.get(chosen, "YELLOW"), "sample_time": now,
                "pressure": {PHASE_NAMES[p]: {k: (round(v, 2) if isinstance(v, float) else v)
                                              for k, v in s.items() if k != "movements"} for p, s in scores.items()},
                "movements": {PHASE_NAMES[p]: s["movements"] for p, s in scores.items()},
                "blocked_exits": blocked, "neighbours": neighbour,
                "fallback_local": bool(self.coordinated and view is not None and
                                       any(v["status"] != "fresh" for v in neighbour.values())),
            }
        return actions

    def _intention(self, jid, js, chosen, scores, now):
        """Tentative service windows published to neighbours; not a promise."""
        windows = {}
        if js.in_yellow:
            start = now + max(0, js.yellow_countdown) + 1
            windows[PHASE_NAMES[js.next_green]] = {"start_s": start, "end_s": start + PROTECTED_SERVICE[js.next_green]}
            return {"basis": "tentative", "windows": windows}
        current = js.phase
        if chosen == current:
            remaining = max(MIN_GREEN[current] - js.phase_timer, 5.0)
            end = now + min(remaining + 10.0, max(MAX_GREEN[current] - js.phase_timer, remaining))
            windows[PHASE_NAMES[current]] = {"start_s": now, "end_s": end}
            ranked = sorted((p for p in PHASES if p != current), key=lambda p: -scores[p]["total"])
            nxt = ranked[0]
            windows[PHASE_NAMES[nxt]] = {"start_s": end + YELLOW_S, "end_s": end + YELLOW_S + PROTECTED_SERVICE[nxt]}
        else:
            start = now + YELLOW_S + 1
            windows[PHASE_NAMES[chosen]] = {"start_s": start, "end_s": start + PROTECTED_SERVICE[chosen]}
        return {"basis": "tentative", "windows": windows}


class CoordinationLayer:
    """Per-second sensing, message exchange and decisions for the pressure modes.

    Order inside one simulated second t (after SUMO step t):
      1. every junction samples its own sensors (time t);
      2. messages due by t are delivered (all were sampled at <= t - 1);
      3. every junction publishes its sample-t message.
    Decisions at t use steps 1-2 only, so no junction can react to another's
    decision made at the same instant.
    """

    def __init__(self, env, junctions, *, coordinated, sensing="ideal", comm="ideal", seed=0, session="local",
                 clearance=None, transit=None):
        self.env = env
        self.topology = CorridorTopology()
        self.sensing = JunctionSensing(sensing, seed=seed, topology=self.topology)
        self.controller = PressureController(env, junctions, self.topology, coordinated=coordinated)
        self.coordinated = coordinated
        self.map_version = network_digest()
        self.broker = InProcessBroker(comm, seed=seed) if coordinated else None
        self.views = {j: NeighbourView(j, self.map_version) for j in junctions} if coordinated else {}
        self.session_root = session
        self.boot = {j: 0 for j in junctions}
        self.sequence = {j: 0 for j in junctions}
        self.departures = {j: deque() for j in junctions}
        self.clearance, self.transit = clearance, transit
        self.restarts = sorted(self.broker.profile.restarts, key=lambda r: r[1]) if self.broker else []
        self.time = None

    def tick(self, api, now):
        if self.time is not None and now <= self.time:
            return
        self.time = now
        observations = self.sensing.sample(api, now)
        for jid, obs in observations.items():
            log = self.departures[jid]
            log.extend(obs["departures"])
            while log and log[0]["time_s"] < now - 60.0:
                log.popleft()
        if not self.coordinated:
            return
        for jid, view in self.views.items():
            view.accept(self.broker.deliver(jid, now), now)
        while self.restarts and self.restarts[0][1] <= now:
            jid, _ = self.restarts.pop(0)
            self.boot[jid] += 1          # a restarted junction starts a new session
            self.sequence[jid] = 0
            self.views[jid] = NeighbourView(jid, self.map_version)   # and forgets its neighbours
        for jid, obs in observations.items():
            self.broker.publish(self.message(jid, obs, now), now)
            self.sequence[jid] += 1

    def decide(self, now):
        return self.controller.decide(self.sensing.observations, self.views, now)

    # ── outgoing message ───────────────────────────────────────────────────
    def message(self, jid, obs, now):
        js = self.env._jstate[jid]
        quality = obs["quality"]
        if js.in_yellow:
            earliest = now + max(0, js.yellow_countdown) + 1
        else:
            earliest = now + max(0.0, MIN_GREEN.get(js.phase, 10.0) - js.phase_timer)
        approaches = []
        for arm, cfg in self.topology.map.arms[jid].items():
            lanes = [obs["lanes"][l] for l in cfg["lanes"]]
            tracks = [t for l in lanes for t in l["tracks"]]
            discharged = sum(1 for d in self.departures[jid] if d["lane"] in cfg["lanes"])
            approaches.append({
                "arm": arm, "edge": cfg["edge"], "quality": quality,
                "coverage_m": min(l["coverage_m"] for l in lanes),
                "queue_vehicles": float(sum(l["halted"] for l in lanes)),
                "detected_vehicles": float(len(tracks)),
                "queue_beyond_coverage": any(l["queue_at_range_edge"] for l in lanes),
                "oldest_wait_s": float(max((t["wait_s"] for t in tracks), default=0.0)),
                "discharge_veh_per_h": discharged * 60.0,
                "inflow_veh_per_h": float(sum(1 for t in tracks if t["age_s"] < 60.0)) * 60.0,
            })
        segments = []
        for edge, link in self.topology.shared.items():
            if link["downstream"] == jid:
                # My approach lanes: own the half nearest my stop line.
                for lane in next(cfg["lanes"] for cfg in self.topology.map.arms[jid].values() if cfg["edge"] == edge):
                    data = obs["lanes"][lane]
                    span = link["length"] - link["split"]
                    owned = [t for t in data["tracks"] if t["distance_m"] <= span]
                    visible = data["coverage_m"] >= span
                    detail = [[round(link["length"] - t["distance_m"], 2), round(t["speed_ms"], 2),
                               10.0 if t["class"] == "trotro" else CAR_SPACING_M] for t in owned]
                    segments.append({"edge": edge, "lane": lane, "owner": jid, "from_m": link["split"],
                                     "to_m": link["length"], "quality": quality if visible else "unavailable",
                                     "vehicles": float(len(owned)) if visible else None,
                                     "halted": float(sum(t["speed_ms"] < 0.1 for t in owned)) if visible else None,
                                     "occupied_m": float(sum(d[2] for d in detail)) if visible else None,
                                     "vehicles_detail": detail if visible else [],
                                     "tail_from_start_m": min(d[0] for d in detail) if detail and visible else None})
        departures = []
        by_target = defaultdict(list)
        for d in obs["departures"]:
            edge = d["outgoing"].rsplit("_", 1)[0]
            link = self.topology.shared.get(edge)
            if link and link["upstream"] == jid:
                by_target[(link["downstream"], edge)].append(d)
        for (target, edge), group in sorted(by_target.items()):
            departures.append({"towards": target, "edge": edge, "count": float(len(group)), "quality": quality,
                               "first_crossed_s": min(d["time_s"] for d in group),
                               "last_crossed_s": max(d["time_s"] for d in group),
                               "mean_speed_ms": sum(d["speed_ms"] for d in group) / len(group)})
        forecasts = self._forecast(jid, obs, now)
        disruptions = []
        if self.clearance is not None:
            held = self.clearance.actions.get(jid, {}).get("held", [])
            if held:
                disruptions.append({"kind": "pedestrian_clearance", "quality": "measured", "links_held": held})
        if self.transit is not None:
            for vid, assignment in self.transit.assignments.items():
                station = assignment["station"]
                if station["edge"] in {cfg["exit_edge"] for cfg in self.topology.map.arms[jid].values()}:
                    state = self.transit.vehicle_state(vid)
                    if state.get("boarding"):
                        disruptions.append({"kind": "boarding", "quality": "simulator_only",
                                            "edge": station["edge"], "position_m": station["pos"],
                                            "offroad": state.get("offroad")})
        return {
            "schema": SCHEMA, "sender": jid, "session": f"{self.session_root}:{jid}:{self.boot[jid]}",
            "sequence": self.sequence[jid], "map_version": self.map_version,
            "sample_time_s": float(now), "expires_at_s": float(now) + MESSAGE_TTL_S,
            "sensing_profile": obs["profile"],
            "signal": {"phase": PHASE_NAMES[js.phase], "elapsed_s": float(js.phase_timer),
                       "earliest_change_s": float(earliest), "quality": "measured",
                       "intention": self.controller.intentions.get(jid)},
            "approaches": approaches, "link_segments": segments, "departures": departures,
            "outbound_forecast": forecasts, "disruptions": disruptions,
        }

    def _forecast(self, jid, obs, now):
        """Vehicles this junction expects to release towards each neighbour.

        Estimated from its own queued vehicles, its tentative windows and the
        mapped link length at the lane speed limit, with +/-30 % travel spread.
        """
        intention = self.controller.intentions.get(jid) or {}
        windows = intention.get("windows", {})
        totals = defaultdict(lambda: {"count": 0.0, "start": math.inf, "end": -math.inf})
        served = self.controller.served[jid]
        for lane, data in obs["lanes"].items():
            for name, window in windows.items():
                phase = next(p for p, n in PHASE_NAMES.items() if n == name)
                if phase not in served:
                    continue
                start = max(window["start_s"], now)
                end = min(window["end_s"], now + FORECAST_HORIZON_S)
                if end <= start:
                    continue
                capacity = (end - start) * SATURATION_FLOW
                released = 0.0
                for track in data["tracks"]:
                    probabilities = track["movement_probabilities"] or {}
                    index = max(probabilities, key=probabilities.get) if probabilities else None
                    if index is None or index not in served[phase]:
                        break
                    outgoing = self.topology.map.topology[jid][index]["outgoing"]
                    edge = outgoing.rsplit("_", 1)[0]
                    link = self.topology.shared.get(edge)
                    if released >= capacity:
                        break
                    released += 1
                    if not link or link["upstream"] != jid:
                        continue
                    speed = self.topology.map.lanes[outgoing]["limit"]
                    travel = link["length"] / speed
                    key = (link["downstream"], edge)
                    totals[key]["count"] += probabilities[index]
                    totals[key]["start"] = min(totals[key]["start"], start + 0.7 * travel)
                    totals[key]["end"] = max(totals[key]["end"], end + 1.3 * travel)
        out = []
        for (target, edge), t in sorted(totals.items()):
            arm = next(a for a, cfg in self.topology.map.arms[target].items() if cfg["edge"] == edge)
            out.append({"towards": target, "edge": edge, "arm": arm, "count": t["count"],
                        "arrival_window_s": [t["start"], t["end"]], "quality": "estimated",
                        "confidence": 0.5, "basis": "tentative intention x measured queue x mapped length"})
        return out
