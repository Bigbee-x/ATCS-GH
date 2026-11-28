"""Visualizer crossing geometry and pedestrian priority, using the actual SUMO net.

Keeps the trained policy's requested phase; gates conflicting movements while
people finish crossing and makes turns yield to an enabled pedestrian crossing.
Training environments/checkpoints are not rewritten by this display service.

Clearance modes (25 Nov 2026, docs/corridor-coordination.md):

``hold_release`` (default)
    Walkers still on a crossing hold the *release* of a conflicting movement at
    red. A movement that is already open is never cut from green to red without
    yellow: it is demoted to permissive ``g`` so drivers yield to the people on
    the crossing. Yellow is kept to its end.
``legacy_abrupt_red``
    The pre-25-Nov behaviour, kept only to reproduce historical results. Any
    occupied conflicting crossing turned the link red at once, including a
    permissive turn during its own WALK. In morning seed 20261121 that cut a
    right turn from ``g`` to ``r`` 0.67 m before the stop line at 7.7 m/s and
    caused the recorded minimum-gap event.

Two further options (26 Nov 2026, section 13 of docs/corridor-coordination.md),
off by default: ``box_hold="clearing"`` keeps a release waiting past the box
cap while a vehicle that is still clearing is inside the junction, and
``protected_arrows`` gives no WALK on the crossings a green left arrow turns
over. ``box_stats`` counts, for every run, releases made while a vehicle on a
conflicting movement was inside the junction (measurement only).
"""
from __future__ import annotations

import math
from pathlib import Path
from xml.etree import ElementTree as ET

CLEARANCE_MODES = ("hold_release", "legacy_abrupt_red")
DEFAULT_CLEARANCE_MODE = "hold_release"
OPEN = "GgyY"
# Box clearance: after yellow there is no fixed all-red, so a movement about to
# be released waits (at most this long) while a vehicle on a conflicting
# movement is still inside the junction. 0 disables it. Default from 26 Nov
# 2026 after the J0 junction collision in evening seed 20261123: on the 22
# regression cases it removed the only vehicle-vehicle junction collision and
# cut pedestrian collisions 70 -> 58 (shipped) for ~1 % more stopped vehicles
# (docs/corridor-coordination.md).
DEFAULT_BOX_CLEARANCE_S = 3.0
# How the box-clearance cap is counted (26 Nov 2026 review, section 12 of
# docs/corridor-coordination.md):
# ``per_release`` (default) checks the box last, on the final release decision,
#     and counts the cap from the first second that release was held for a
#     vehicle in the box. A release interrupted by anything else (another rule
#     held it, its request ended) starts a fresh count next time.
# ``legacy_stale`` reproduces runtime_v3 exactly. Its count was never reset when
#     a release was interrupted, and the check ran before the right-turn rule, so
#     a right turn held through a protected-left phase, or a release held by
#     walkers until its phase ended, was later released without any check.
BOX_TIMERS = ("per_release", "legacy_stale")
DEFAULT_BOX_TIMER = "per_release"
# Leading pedestrian interval (scripts/leading_interval.py): turning movements
# wait this long after a conflicting crossing's WALK begins. 0 = off (default
# until it has been evaluated; the 26 Nov study uses 4 s as runtime_v6).
DEFAULT_LEADING_INTERVAL_S = 0.0
# Vehicles left inside the junction (26 Nov 2026; section 13 of
# docs/corridor-coordination.md). ``box_hold="cap"`` (default) releases after
# box_clearance_s whatever is still inside. ``"clearing"`` keeps holding past it
# while a vehicle on a conflicting movement is inside, up to BOX_HOLD_MAX_S from
# the first held second, unless every such vehicle is stopped behind a stopped
# vehicle beyond the junction (a blocked exit that no hold can clear; spillback
# must not lock the junction). In measured runtime_v5 runs 46 % of cap expiries
# released a movement or WALK with a vehicle still inside, 95 % of them moving
# or yielding to walkers.
BOX_HOLDS = ("cap", "clearing", "geometric")
DEFAULT_BOX_HOLD = "cap"
BOX_HOLD_MAX_S = 12.0
# ``"geometric"`` (28 Nov 2026, runtime_v7d): a vehicle inside holds a release only
# while it is in the way, i.e. its rear has not yet passed, by CLEAR_MARGIN_M, the
# furthest point of its path within reach of the released movement (a crosswalk:
# its half-width plus WALK_BAND_EXTRA_M; a vehicle path: VEHICLE_BAND_M). Vehicles
# that have cleared hold nothing, in the first box_clearance_s too. After that,
# only vehicles in the way on movements closed the second before (left over from
# a previous phase) extend the hold, up to BOX_HOLD_MAX_S, unless all of them are
# behind a blocked exit. Conflicting movements whose paths never come within
# reach (adjacent-lane merges SUMO still lists as foes) count as in the way while
# inside, as with "cap".
CLEAR_MARGIN_M = 1.0
WALK_BAND_EXTRA_M = 1.25   # half a trotro's width beyond the crosswalk's half-width
VEHICLE_BAND_M = 2.5       # two half trotro widths between movement centre lines
_GEOMETRY = {}             # network file -> movement geometry (computed once per process)
# Exiting vehicles (28 Nov 2026, runtime_v8, section 15 of
# docs/corridor-coordination.md). SUMO lists a vehicle on the lane its front is on,
# so one whose front has left the junction is on no internal lane although its rear
# can still be over the exit-side crosswalk. With exit_tails, a vehicle on a
# movement's exit lane at a position below its length + TAIL_MARGIN_M counts as
# inside on that movement (attributed by its previous route edge). Off by default
# until evaluated; counted in box_stats in every mode.
DEFAULT_EXIT_TAILS = False
TAIL_MARGIN_M = 0.5
MAX_TAIL_SCAN_M = 8.0      # beyond any corridor vehicle's length (trotro 7 m) + margin
STOPPED_SPEED = 0.5    # m/s
BLOCKED_GAP_M = 3.0    # a stopped leader this close beyond the junction blocks the exit
# Protected arrows: while a left or U-turn arrow is requested green, the
# crossings it turns over show DON'T WALK and the arrow stays protected ("G")
# instead of yielding to walkers inside the box. Off by default: the phase
# plans show WALK on the crossings every protected left leaves over.
DEFAULT_PROTECTED_ARROWS = False
OCCUPIED_RELEASE_LOG = 200   # release details kept per run (all are counted)

try:
    from leading_interval import update_walk_starts, hold_turns
except ImportError:  # imported as scripts.crossing_safety
    from scripts.leading_interval import update_walk_starts, hold_turns


class CrossingSafety:
    def __init__(self, traci, network: Path, mode: str = DEFAULT_CLEARANCE_MODE,
                 box_clearance_s: float = DEFAULT_BOX_CLEARANCE_S,
                 leading_interval_s: float = DEFAULT_LEADING_INTERVAL_S,
                 box_timer: str = DEFAULT_BOX_TIMER, box_hold: str = DEFAULT_BOX_HOLD,
                 protected_arrows: bool = DEFAULT_PROTECTED_ARROWS, exit_tails: bool = DEFAULT_EXIT_TAILS):
        if mode not in CLEARANCE_MODES:
            raise ValueError(f"Unknown clearance mode {mode!r}")
        if box_timer not in BOX_TIMERS:
            raise ValueError(f"Unknown box timer {box_timer!r}")
        if float(leading_interval_s) < 0:
            raise ValueError("leading_interval_s must be >= 0")
        if float(leading_interval_s) > 0 and (mode != "hold_release" or box_timer != "per_release"):
            raise ValueError("A leading pedestrian interval needs mode hold_release and box timer per_release")
        if box_hold not in BOX_HOLDS:
            raise ValueError(f"Unknown box hold {box_hold!r}")
        if (box_hold != "cap" or protected_arrows or exit_tails) and (mode != "hold_release" or box_timer != "per_release"):
            raise ValueError("box_hold clearing/geometric, protected arrows and exit tails need mode hold_release "
                             "and box timer per_release")
        if box_hold in ("clearing", "geometric") and float(box_clearance_s) <= 0:
            raise ValueError(f"box_hold={box_hold!r} needs a box clearance above 0")
        if exit_tails and float(box_clearance_s) <= 0:
            raise ValueError("exit_tails needs a box clearance above 0")
        self.traci = traci
        self.mode = mode
        self.box_clearance_s = float(box_clearance_s)
        self.box_timer = box_timer
        self.leading_interval_s = float(leading_interval_s)
        self.box_hold = box_hold
        self.protected_arrows = bool(protected_arrows)
        self.exit_tails = bool(exit_tails)
        self._tail_cache, self._came = {}, {}   # per apply(): exit-lane tails, previous route edges
        # Measurement only, never read by a decision: releases made while a
        # vehicle on a conflicting movement was still inside the junction.
        self.box_stats = {"occupied_releases": 0, "occupied_walk_releases": 0,
                          "conflict_releases": 0, "conflict_walk_releases": 0,
                          "tail_releases": 0, "tail_walk_releases": 0,
                          "extended_holds": 0, "arrow_walk_holds": 0}
        self.occupied_release_events = []
        self.tail_release_events = []   # releases onto an exiting vehicle (own log and cap)
        self.walk_started = {}       # (junction, crossing index) -> when its applied WALK began
        # (junction, link) -> crossings whose new WALK the leading interval made
        # this not-yet-released turn wait for (scripts/leading_interval.py).
        self.deferred = {}
        self._box_checked = set()    # links whose release the box clearance examined this step
        # Last applied state per junction: decides whether a link is already open.
        self.applied = {}
        # Per-junction link indices held at red / demoted to yield in the last step.
        self.actions = {}
        self.release_started = {}   # (junction, link) -> time its release was first held
        root = ET.parse(network).getroot()
        # Conflict matrix: SUMO writes each foes bitstring with link 0 rightmost.
        self.foes = {}
        for junction in root.findall("junction"):
            if junction.get("type") != "traffic_light":
                continue
            self.foes[junction.get("id")] = {
                int(r.get("index")): {i for i, bit in enumerate(reversed(r.get("foes"))) if bit == "1"}
                for r in junction.findall("request")}
        # Internal lanes (including continuations after an internal junction)
        # belonging to each signalised link, to see who is still in the box.
        self.internal = {}
        lane_link = {}
        connections = root.findall("connection")
        for c in connections:
            if c.get("tl") and c.get("via"):
                lane_link[c.get("via")] = (c.get("tl"), int(c.get("linkIndex")))
        grown = True
        while grown:
            grown = False
            for c in connections:
                source = f"{c.get('from')}_{c.get('fromLane')}"
                if source in lane_link and c.get("via") and c.get("via") not in lane_link:
                    lane_link[c.get("via")] = lane_link[source]
                    grown = True
        for lane, (jid, index) in lane_link.items():
            self.internal.setdefault(jid, {}).setdefault(index, []).append(lane)
        self.centres = {j.get("id"): (float(j.get("x")), float(j.get("y")))
                        for j in root.findall("junction") if j.get("type") == "traffic_light"}
        self.crossings = {}
        self.links = {jid: {} for jid in self.centres}
        self.states = {}
        self.signal_time = 0.0
        edges = {e.get("id"): e for e in root.findall("edge")}
        self.edge_junctions = {eid: {"approach_junction": edge.get("to"), "from_junction": edge.get("from", "")}
                               for eid, edge in edges.items() if not eid.startswith(":")}
        for edge_id, edge in edges.items():
            if edge.get("function") != "crossing" or not edge_id.startswith(":J"):
                continue
            lane = edge.find("lane")
            points = [tuple(map(float, point.split(","))) for point in lane.get("shape").split()]
            jid, number = edge_id[1:].split("_c")
            self.crossings[edge_id] = {
                "junction": jid, "index": int(number), "start": points[0], "end": points[-1],
                "width": float(lane.get("width")), "edges": set(edge.get("crossingEdges").split()),
            }
        for connection in root.findall("connection"):
            jid = connection.get("tl")
            incoming = connection.get("from", "")
            if jid not in self.links or incoming.startswith(":"):
                continue
            edge = edges[incoming]
            lane = next(l for l in edge.findall("lane") if l.get("index") == connection.get("fromLane"))
            x, y = map(float, lane.get("shape").split()[-1].split(","))
            cx, cy = self.centres[jid]
            arm = "north" if y > cy else "south"
            if abs(x - cx) > abs(y - cy):
                arm = "east" if x > cx else "west"
            self.links[jid][int(connection.get("linkIndex"))] = {
                "arm": arm, "dir": connection.get("dir"), "from": incoming, "to": connection.get("to")}
        # Crossings each vehicle link crosses (its incoming or outgoing arm).
        self.conflicts_of = {jid: {index: [c["index"] for c in self.crossings.values() if c["junction"] == jid
                                           and (link["from"] in c["edges"] or link["to"] in c["edges"])]
                                   for index, link in links.items()} for jid, links in self.links.items()}
        self.lane_link = {lane: index for jid, by_link in self.internal.items()
                          for index, lanes in by_link.items() for lane in lanes}
        # The lane each signalised movement leaves the junction onto.
        self.exit_lane = {(c.get("tl"), int(c.get("linkIndex"))): f"{c.get('to')}_{c.get('toLane')}"
                          for c in connections if c.get("tl") in self.links and c.get("via")
                          and not c.get("from", "").startswith(":")}
        key = str(Path(network).resolve())
        if key not in _GEOMETRY:
            _GEOMETRY[key] = self._movement_geometry(root)
        self.lane_offset, self.zone_exit, self.path_length = _GEOMETRY[key]

    def _movement_geometry(self, root):
        """Each movement's path (internal lanes in driving order) and, for every release and
        conflicting movement, the furthest point along that movement's path within reach."""
        shapes = {}
        for edge in root.findall("edge"):
            if edge.get("function") == "internal":
                for lane in edge.findall("lane"):
                    shapes[lane.get("id")] = (float(lane.get("length")),
                                              [tuple(map(float, p.split(","))) for p in lane.get("shape").split()])
        first, nxt = {}, {}
        for c in root.findall("connection"):
            if c.get("tl") and c.get("via"):
                first[(c.get("tl"), int(c.get("linkIndex")))] = c.get("via")
            if c.get("from", "").startswith(":") and c.get("via"):
                nxt[f"{c.get('from')}_{c.get('fromLane')}"] = c.get("via")
        offset, paths, path_length = {}, {}, {}
        for (jid, index), lane in first.items():
            seq, at = [], 0.0
            while lane in shapes and lane not in seq:
                seq.append(lane)
                offset[lane] = at
                at += shapes[lane][0]
                lane = nxt.get(lane)
            paths[(jid, index)] = seq
            path_length[(jid, index)] = at

        def sample(seq, step):
            points = []
            for lane in seq:
                length, shape = shapes[lane]
                segs = [(shape[i], shape[i + 1], math.dist(shape[i], shape[i + 1])) for i in range(len(shape) - 1)]
                total = sum(d for _, _, d in segs) or 1.0
                n = max(int(length / step), 1)
                for k in range(n + 1):
                    target, acc = k / n * total, 0.0
                    for i, (a, b, d) in enumerate(segs):
                        if acc + d >= target or i == len(segs) - 1:
                            t = 0.0 if d == 0 else min(max((target - acc) / d, 0.0), 1.0)
                            points.append((offset[lane] + k / n * length,
                                           (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))))
                            break
                        acc += d
            return points

        def seg_dist(p, a, b):
            dx, dy = b[0] - a[0], b[1] - a[1]
            norm = dx * dx + dy * dy
            t = 0.0 if norm == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / norm))
            return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)

        zone_exit = {}
        for jid, links in self.links.items():
            polylines = {i: [pt for _, pt in sample(paths.get((jid, i), []), 1.0)] for i in links}
            for index in range(len(links) + 4):
                for foe in self.foes.get(jid, {}).get(index, ()):
                    if foe not in links or not paths.get((jid, foe)):
                        continue
                    points = sample(paths[(jid, foe)], 0.25)
                    if index >= len(links):
                        c = next(x for x in self.crossings.values()
                                 if x["junction"] == jid and x["index"] == index - len(links))
                        reach = c["width"] / 2 + WALK_BAND_EXTRA_M
                        near = [s for s, pt in points if seg_dist(pt, c["start"], c["end"]) <= reach]
                    else:
                        line = polylines.get(index) or []
                        near = [s for s, pt in points if len(line) > 1 and min(
                            seg_dist(pt, line[i], line[i + 1]) for i in range(len(line) - 1)) <= VEHICLE_BAND_M]
                    zone_exit[(jid, index, foe)] = max(near) if near else None
        return offset, zone_exit, path_length

    def _in_way(self, jid, index, lane, vid) -> bool:
        """A vehicle inside is in the way of a release until its rear has cleared the conflict zone."""
        exit_s = self.zone_exit.get((jid, index, self.lane_link.get(lane)))
        if exit_s is None:
            return True   # no geometric zone (merge into an adjacent lane): in the way while inside
        front = self.lane_offset.get(lane, 0.0) + self.traci.vehicle.getLanePosition(vid)
        return front - self.traci.vehicle.getLength(vid) <= exit_s + CLEAR_MARGIN_M

    def _tails(self, lane) -> list:
        """Vehicles on an exit lane whose rear is still inside the junction: [(id, position, length)]."""
        found = self._tail_cache.get(lane)
        if found is None:
            found = []
            for vid in self.traci.lane.getLastStepVehicleIDs(lane):   # SUMO lists by ascending position
                pos = self.traci.vehicle.getLanePosition(vid)
                if pos >= MAX_TAIL_SCAN_M:
                    break
                length = self.traci.vehicle.getLength(vid)
                if pos < length + max(TAIL_MARGIN_M, CLEAR_MARGIN_M):
                    found.append((vid, pos, length))
            self._tail_cache[lane] = found
        return found

    def _previous_edge(self, vid) -> str:
        edge = self._came.get(vid)
        if edge is None:
            route, at = self.traci.vehicle.getRoute(vid), self.traci.vehicle.getRouteIndex(vid)
            edge = self._came[vid] = route[at - 1] if at > 0 else ""
        return edge

    def _box_tails(self, jid, index) -> list:
        """Exiting vehicles still partly inside on movements conflicting with this release:
        [(movement, id, position, length)], each attributed by the edge it came from."""
        found = []
        for foe in self.foes.get(jid, {}).get(index, ()):
            lane = self.exit_lane.get((jid, foe))
            if lane is None:
                continue
            for vid, pos, length in self._tails(lane):
                if self._previous_edge(vid) == self.links[jid][foe]["from"]:
                    found.append((foe, vid, pos, length))
        return found

    def _cap_tails(self, tails) -> list:
        """The plain tail rule (cap, clearing and the measurement): rear within TAIL_MARGIN_M of the edge."""
        return [t for t in tails if t[2] < t[3] + TAIL_MARGIN_M]

    def _tail_in_way(self, jid, index, foe, pos, length) -> bool:
        """An exiting vehicle's rear, placed on its movement's path, against the release's conflict zone."""
        exit_s = self.zone_exit.get((jid, index, foe))
        if exit_s is None:
            return True
        return self.path_length.get((jid, foe), 0.0) + pos - length <= exit_s + CLEAR_MARGIN_M

    def vehicle_geometry(self, packet: dict) -> dict:
        return self.edge_junctions.get(packet["edge"], {})

    def pedestrian_geometry(self, packet: dict) -> dict:
        crossing = self.crossings.get(packet["edge"])
        if crossing is None:
            return {}
        ax, ay = crossing["start"]
        bx, by = crossing["end"]
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy)
        px, py = packet["x"] - ax, packet["y"] - ay
        return {
            "crossing_index": crossing["index"],
            "crossing_progress": max(0.0, min(1.0, (px * dx + py * dy) / (length * length))),
            "crossing_lateral": (px * -dy + py * dx) / length / (crossing["width"] * 0.5),
        }

    def apply(self, requested: dict[str, str]) -> None:
        now = self.traci.simulation.getTime()
        legacy_timer = self.box_timer == "legacy_stale"
        self._tail_cache, self._came = {}, {}
        if now < self.signal_time:  # a new run in the same process
            self.applied.clear()
            self.walk_started.clear()
            self.deferred.clear()
            if not legacy_timer:
                self.release_started.clear()
            self.box_stats = dict.fromkeys(self.box_stats, 0)
            self.occupied_release_events = []
            self.tail_release_events = []
        self.signal_time = now
        occupied = {edge: bool(self.traci.edge.getLastStepPersonIDs(edge)) for edge in self.crossings}
        for jid, requested_state in requested.items():
            state = list(requested_state)
            pedestrian_offset = len(state) - 4
            before = self.applied.get(jid)
            held, yielded = [], []
            self._box_checked = set()
            # Protected arrows: the crossings a requested left/U-turn arrow turns
            # over get no WALK while it is requested, so they neither make the
            # arrow yield nor count as a pending WALK for the leading interval.
            arrow_walk = ({c for index, link in self.links[jid].items()
                           if link["dir"] in ("l", "t") and requested_state[index] == "G"
                           for c in self.conflicts_of[jid][index]} if self.protected_arrows else set())
            walk_requested = "".join("r" if i >= pedestrian_offset and i - pedestrian_offset in arrow_walk else ch
                                     for i, ch in enumerate(requested_state))
            if self.mode == "hold_release" and before is not None:
                # The environment's yellow strings mark every link on the axis
                # yellow, including movements that were red (e.g. through
                # traffic after a protected left). Such a "phantom" yellow lets
                # a car that cannot stop enter while the opposing left-turners
                # are still turning, and hides the next green's release. A link
                # shows yellow only after it was green.
                for index in range(pedestrian_offset):
                    if state[index] in "yY" and before[index] not in OPEN:
                        state[index] = "r"
            for index, link in self.links[jid].items():
                if state[index] not in OPEN:
                    self.deferred.pop((jid, index), None)
                    continue
                already_open = before is not None and before[index] in OPEN
                if already_open:
                    self.deferred.pop((jid, index), None)
                conflicts = [c for c in self.crossings.values() if c["junction"] == jid
                             and (link["from"] in c["edges"] or link["to"] in c["edges"])]
                # A turn the leading interval made wait for a new WALK is, after
                # the head start, released as it would have been at the WALK
                # start without it: the walkers who set off on that WALK make it
                # yield, they do not hold it until the crossing is empty.
                walking = {c for c in self.deferred.get((jid, index), ())
                           if (jid, c) in self.walk_started and walk_requested[pedestrian_offset + c] in "Gg"}
                # Existing walkers retain clearance even when their WALK ends.
                if any(occupied[f':{jid}_c{c["index"]}'] for c in conflicts if c["index"] not in walking):
                    if self.mode == "legacy_abrupt_red" or not already_open:
                        state[index] = "r"  # hold the release until the crossing clears
                        held.append(index)
                    elif state[index] in "Gg":
                        state[index] = "g"  # open movement yields; no green-to-red cut
                        yielded.append(index)
                elif link["dir"] in ("l", "r", "t") and any(
                        walk_requested[pedestrian_offset + c["index"]] in "Gg" for c in conflicts):
                    state[index] = "g"  # permissive: yield to pedestrians
                if legacy_timer and state[index] in "Gg" and self._box_occupied(jid, index, before, now):
                    state[index] = "r"
                    held.append(index)
                # No right-on-red during a protected left-only phase. The
                # physical head has a left arrow, not a right-turn arrow.
                # Preserve right-turn yellow when through traffic is clearing;
                # cutting it directly to red forces last-moment emergency stops.
                if link["dir"] == "r" and not any(
                        other["arm"] == link["arm"] and other["dir"] == "s"
                        and requested_state[other_index] in "GgyY"
                        for other_index, other in self.links[jid].items()):
                    state[index] = "r"
            # Pedestrian WALK is a release too: hold it while a conflicting
            # vehicle from the previous phase is still crossing the crosswalk.
            for c in self.crossings.values():
                if c["junction"] != jid:
                    continue
                index = pedestrian_offset + c["index"]
                if state[index] in "Gg" and c["index"] in arrow_walk:
                    state[index] = "r"   # DON'T WALK while an arrow turns over this crossing
                    held.append(index)
                    self.box_stats["arrow_walk_holds"] += 1
                    continue
                if state[index] in "Gg" and self._box_occupied(jid, index, before, now):
                    state[index] = "r"
                    held.append(index)
            # Leading pedestrian interval: once WALK states are final, turns that
            # cross a WALK that is box-held or began less than leading_interval_s
            # ago are not released yet.
            update_walk_starts(self.walk_started, jid, state, before, pedestrian_offset, range(4), now)
            held += hold_turns(state, before, jid, self.links[jid], self.conflicts_of[jid], self.walk_started,
                               now, self.leading_interval_s, OPEN, requested=walk_requested,
                               pedestrian_offset=pedestrian_offset, deferred=self.deferred)
            if not legacy_timer:
                # Box clearance last, on the final release decision, so its cap
                # only counts seconds in which the box itself held the release.
                for index in self.links[jid]:
                    if state[index] in "Gg" and self._box_occupied(jid, index, before, now):
                        state[index] = "r"
                        held.append(index)
                for key in [k for k in self.release_started if k[0] == jid and k not in self._box_checked]:
                    del self.release_started[key]  # that release was interrupted; the next one starts afresh
            # Measurement only (TraCI reads, after every decision): each release
            # this second, vehicle movement or WALK, made while a vehicle on a
            # conflicting movement is still inside. Any timer, any cap, cap 0 too.
            if before is not None:
                for index, signal in enumerate(state):
                    if signal in "Gg" and before[index] not in OPEN:
                        lanes, tails = self._box_lanes(jid, index), self._cap_tails(self._box_tails(jid, index))
                        if lanes or tails:
                            self._record_occupied_release(jid, index, self.release_started.get((jid, index), now),
                                                          now, lanes, tails)
            self.states[jid] = "".join(state)
            self.applied[jid] = self.states[jid]
            self.actions[jid] = {"held": held, "yielded": yielded}
            self.traci.trafficlight.setRedYellowGreenState(jid, self.states[jid])

    def _box_occupied(self, jid, index, before, now) -> bool:
        """Hold a release while a conflicting vehicle is still in the junction."""
        self._box_checked.add((jid, index))
        if self.box_clearance_s <= 0 or before is None or before[index] in OPEN:
            self.release_started.pop((jid, index), None)
            return False
        started = self.release_started.setdefault((jid, index), now)
        if self.box_timer == "legacy_stale":   # runtime_v3, decision for decision
            if now - started >= self.box_clearance_s:
                return False
            if self._box_lanes(jid, index):
                return True
            self.release_started.pop((jid, index), None)
            return False
        lanes = self._box_lanes(jid, index)
        tails = self._box_tails(jid, index) if self.exit_tails else []
        if self.box_hold != "geometric":
            tails = self._cap_tails(tails)
        if self.box_hold == "geometric":
            in_way = [(self.lane_link[lane], vid) for lane in lanes for vid in self.traci.lane.getLastStepVehicleIDs(lane)
                      if self._in_way(jid, index, lane, vid)]
            in_way += [(foe, vid) for foe, vid, pos, length in tails if self._tail_in_way(jid, index, foe, pos, length)]
            if not in_way:
                self.release_started.pop((jid, index), None)
                return False
            if now - started < self.box_clearance_s:
                return True
            # Released this phase = green the second before; a yellow link is still clearing.
            left_over = [vid for foe, vid in in_way if before[foe] not in "Gg"]
            if left_over and now - started < BOX_HOLD_MAX_S and not all(self._blocked(v) for v in left_over):
                self.box_stats["extended_holds"] += 1
                return True
            return False
        if not lanes and not tails:
            self.release_started.pop((jid, index), None)
            return False
        if now - started < self.box_clearance_s:
            return True
        inside = [vid for lane in lanes for vid in self.traci.lane.getLastStepVehicleIDs(lane)] + [t[1] for t in tails]
        if (self.box_hold == "clearing" and now - started < BOX_HOLD_MAX_S
                and not all(self._blocked(vid) for vid in inside)):
            self.box_stats["extended_holds"] += 1
            return True
        return False

    def _box_lanes(self, jid, index) -> list:
        """Internal lanes of movements conflicting with this release that hold a vehicle now."""
        return [lane for foe in self.foes.get(jid, {}).get(index, ())
                for lane in self.internal.get(jid, {}).get(foe, ())
                if self.traci.lane.getLastStepVehicleNumber(lane)]

    def _blocked(self, vid) -> bool:
        """Stopped behind a stopped vehicle beyond the junction (following a stopped chain inside it)."""
        for _ in range(8):
            if self.traci.vehicle.getSpeed(vid) >= STOPPED_SPEED:
                return False
            leader = self.traci.vehicle.getLeader(vid, BLOCKED_GAP_M)
            if not leader or not leader[0] or leader[1] > BLOCKED_GAP_M:
                return False
            vid = leader[0]
            if not self.traci.vehicle.getLaneID(vid).startswith(":"):
                return self.traci.vehicle.getSpeed(vid) < STOPPED_SPEED
        return True

    def _record_occupied_release(self, jid, index, started, now, lanes, tails=()) -> None:
        """Measurement only: a release made while a conflicting vehicle is still (partly) inside."""
        walk = index >= len(self.links[jid])
        vehicles = [{"id": vid, "lane": lane, "speed": round(self.traci.vehicle.getSpeed(vid), 2),
                     "in_way": self._in_way(jid, index, lane, vid)}
                    for lane in lanes for vid in self.traci.lane.getLastStepVehicleIDs(lane)]
        exiting = [{"id": vid, "lane": self.exit_lane[(jid, foe)], "position": round(pos, 2), "length": length,
                    "in_way": self._tail_in_way(jid, index, foe, pos, length)} for foe, vid, pos, length in tails]
        conflict = any(v["in_way"] for v in vehicles)
        if lanes:
            self.box_stats["occupied_releases"] += 1
            self.box_stats["occupied_walk_releases"] += walk
            self.box_stats["conflict_releases"] += conflict
            self.box_stats["conflict_walk_releases"] += conflict and walk
        if tails:
            self.box_stats["tail_releases"] += 1
            self.box_stats["tail_walk_releases"] += walk
        event = {"time": now, "junction": jid, "held_s": now - started, "in_conflict": conflict,
                 "released": f"walk c{index - len(self.links[jid])}" if walk else index, "vehicles": vehicles}
        if lanes and len(self.occupied_release_events) < OCCUPIED_RELEASE_LOG:
            self.occupied_release_events.append(event)
        if tails and len(self.tail_release_events) < OCCUPIED_RELEASE_LOG:
            self.tail_release_events.append({**event, "exiting": exiting})

    def snapshot(self, jid: str) -> dict:
        state = self.states.get(jid) or self.traci.trafficlight.getRedYellowGreenState(jid)
        signals = {}
        for arm in ("north", "east", "south", "west"):
            straight = [state[i] for i, link in self.links[jid].items() if link["arm"] == arm and link["dir"] == "s"]
            left = [state[i] for i, link in self.links[jid].items() if link["arm"] == arm and link["dir"] in ("l", "t")]
            signals[arm] = {"main": "green" if any(s in "Gg" for s in straight)
                            else ("yellow" if any(s in "yY" for s in straight) else "red"),
                            "arrow": any(s in "Gg" for s in left)}
        actions = self.actions.get(jid, {})
        return {"signal_state": state, "signal_time": self.signal_time, "signals": signals,
                "crossing_green": {arm: state[-4 + i] in "Gg"
                                   for i, arm in enumerate(("north", "east", "south", "west"))},
                "clearance": {"mode": self.mode, "leading_interval_s": self.leading_interval_s,
                              "box_timer": self.box_timer, "box_hold": self.box_hold,
                              "protected_arrows": self.protected_arrows, "exit_tails": self.exit_tails,
                              "held_links": actions.get("held", []),
                              "yielding_links": actions.get("yielded", [])}}
