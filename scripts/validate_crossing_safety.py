"""Exercise pedestrian clearance against the real corridor geometry and traffic.
--output PREFIX writes PREFIX-corridor.json, the playback the Godot spatial checks read.
"""
import argparse
import json
import sys
from pathlib import Path
import sumo
sys.path.insert(0, str(Path(sumo.SUMO_HOME) / 'tools'))
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import traci
from ai.corridor_env import JUNCTIONS, NS_THROUGH, NS_LEFT, NS_YELLOW, EW_THROUGH, EW_LEFT, EW_YELLOW
from crossing_safety import CrossingSafety, BOX_HOLD_MAX_S, STOPPED_SPEED


def run(output, mode='hold_release', leading_interval_s=0.0, box_timer='per_release', strict=True,
        box_hold='cap', protected_arrows=False, strand=False, exit_tails=False, tail=False):
    """One 420 s replay. strand=True adds a westbound J1 left-turner (link 8, the
    movement of the 1736 s and 4343 s J1 collisions) and keeps it stopped inside
    the junction from its entry until 6 s into the next NS_THROUGH. tail=True stops a
    northbound J1 car with its front just past the junction, its rear over the north
    crosswalk c0, across the start of the next EW phase (when c0 shows WALK)."""
    guard = CrossingSafety(traci, ROOT / 'simulation/corridor.net.xml', mode=mode,
                           leading_interval_s=leading_interval_s, box_timer=box_timer, box_hold=box_hold,
                           protected_arrows=protected_arrows, exit_tails=exit_tails)
    previous = {}
    abrupt = 0
    box_conflicts = 0
    # Independent of the guard's own timer (which hid the 26 Nov stale-timer
    # defect): seconds in a row each link wanted to open, was red, and had a
    # conflicting vehicle in the box. A release with a vehicle in the box is
    # allowed only once that has lasted the full box-clearance cap.
    box_streak = {}
    walk_since = {}
    lpi_yield_releases = 0
    early_clearing = 0     # box_hold='clearing': releases into a vehicle still clearing before the long cap
    walk_overlap = 0       # box_hold='geometric': WALK released onto a left-over vehicle's body before the long cap
    strand_early = 0       # strand: a conflicting movement released into the stopped car before the long cap
    strand_state = {'stopped_at': None, 'release_at': None, 'done': False, 'held_foe_seconds': 0}
    tail_state = {'stopped_at': None, 'release_at': None, 'done': False, 'walk_held': 0, 'walk_at': None,
                  'turn_at': None}
    order_breaks = 0   # leading interval: a turn opened while a WALK it crosses was held or too fresh
    order_releases = 0
    order_checks = 0
    arrow_walk = 0         # protected arrows: seconds a green arrow shared WALK on a crossing it turns over
    arrow_seconds = 0

    def box_busy(jid, index):
        return any(traci.lane.getLastStepVehicleNumber(lane) for foe in guard.foes[jid].get(index, ())
                   for lane in guard.internal[jid].get(foe, ()))

    def on_crosswalk(vid, crossing):
        """Independent of the guard's geometry: front, middle or rear of the body within the crosswalk band."""
        import math
        x, y = traci.vehicle.getPosition(vid)
        heading = math.radians(traci.vehicle.getAngle(vid))   # SUMO: 0 = north, clockwise
        dx, dy = math.sin(heading), math.cos(heading)
        length = traci.vehicle.getLength(vid)
        (ax, ay), (bx, by) = crossing['start'], crossing['end']
        for back in (0.0, length / 2, length):
            px, py = x - dx * back, y - dy * back
            sx, sy = bx - ax, by - ay
            u = max(0.0, min(1.0, ((px - ax) * sx + (py - ay) * sy) / (sx * sx + sy * sy)))
            if math.hypot(px - ax - u * sx, py - ay - u * sy) <= crossing['width'] / 2:
                return True
        return False

    def not_blocked(vid):
        """Independent of CrossingSafety._blocked: moving, or not stopped behind a stopped vehicle beyond the box."""
        for _ in range(8):
            if traci.vehicle.getSpeed(vid) >= STOPPED_SPEED:
                return True
            leader = traci.vehicle.getLeader(vid, 3.0)
            if not leader or not leader[0] or leader[1] > 3.0:
                return True
            vid = leader[0]
            if not traci.vehicle.getRoadID(vid).startswith(':'):
                return traci.vehicle.getSpeed(vid) >= STOPPED_SPEED
        return False

    def wants_open(jid, index, request):
        link = guard.links[jid].get(index)
        if request[index] not in 'Gg':
            return False
        if link and link['dir'] == 'r':   # no right turn without its straight (CrossingSafety rule)
            return any(o['arm'] == link['arm'] and o['dir'] == 's' and request[i] in 'GgyY'
                       for i, o in guard.links[jid].items())
        return True
    traci.start([str(Path(sumo.SUMO_HOME) / 'bin/sumo'), '-c', str(ROOT/'simulation/corridor.sumocfg'),
                 '--no-step-log', '--no-warnings', '--seed', '42'])
    packets, tracks, finished = [], {}, set()
    holds = 0
    collisions = 0
    try:
        # Put a walker near each arm in both directions so every crossing is
        # exercised without waiting for a 1.5 km walk from the network boundary.
        for eid, crossing in guard.crossings.items():
            edges = sorted(crossing['edges'])
            for i, edge in enumerate(edges):
                other = edges[1-i]
                lane = edge + '_0'
                start = traci.lane.getShape(lane)[0]
                end = traci.lane.getShape(lane)[-1]
                cx, cy = guard.centres[crossing['junction']]
                incoming = (end[0]-cx)**2+(end[1]-cy)**2 < (start[0]-cx)**2+(start[1]-cy)**2
                pos = traci.lane.getLength(lane)-4 if incoming else 4
                pid = f'qa:{eid}:{i}'
                traci.person.add(pid, edge, pos, typeID='ped_fast')
                traci.person.appendWalkingStage(pid, [edge, other], arrivalPos=4 if incoming else traci.lane.getLength(other+'_0')-4)
        for t in range(420):
            # Includes through, protected left, yellow and green transitions.
            timeline = [(0, 22), (2, 3), (3, 22), (5, 3), (1, 14), (2, 3), (4, 14), (5, 3)]
            clock = t % sum(d for _, d in timeline)
            for phase, duration in timeline:
                if clock < duration: break
                clock -= duration
            requested = {jid: JUNCTIONS[jid].phase_signals[phase] for jid in guard.centres}
            if strand and t == 140:   # departs 30 m before J1's east stop line, in the left-turn lane
                traci.route.add('qa_strand', ['ASD_E2J1', 'ACH_J1toJ0'])
                traci.vehicle.add('qa:strand', 'qa_strand', typeID='car', departLane='2',
                                  departPos=str(traci.lane.getLength('ASD_E2J1_2') - 30), departSpeed='0')
            if strand and not strand_state['done'] and 'qa:strand' in traci.vehicle.getIDList():
                inside = traci.vehicle.getRoadID('qa:strand').startswith(':J1_')
                if strand_state['stopped_at'] is None and inside:
                    traci.vehicle.setSpeed('qa:strand', 0.0)
                    strand_state['stopped_at'] = t
                elif strand_state['stopped_at'] is not None and strand_state['release_at'] is None and phase == NS_THROUGH:
                    strand_state['release_at'] = t + 6
                if strand_state['release_at'] is not None and t >= strand_state['release_at']:
                    traci.vehicle.setSpeed('qa:strand', -1)
                    strand_state['done'] = True
            if tail and t == 80:   # northbound, 40 m before J1's south stop line
                traci.route.add('qa_tail', ['ACH_J0toJ1', 'ACH_J1toJ2'])
                traci.vehicle.add('qa:tail', 'qa_tail', typeID='car', departLane='1',
                                  departPos=str(traci.lane.getLength('ACH_J0toJ1_1') - 40), departSpeed='0')
            if tail and not tail_state['done'] and 'qa:tail' in traci.vehicle.getIDList():
                lane = traci.vehicle.getLaneID('qa:tail')
                if tail_state['stopped_at'] is None and lane.startswith(':J1_'):
                    traci.vehicle.setSpeed('qa:tail', 1.0)   # creep through, so it stops where told
                elif (tail_state['stopped_at'] is None and lane.startswith('ACH_J1toJ2_')
                        and traci.vehicle.getLanePosition('qa:tail') >= 0.3):
                    traci.vehicle.setSpeed('qa:tail', 0.0)   # front just out, rear over c0
                    tail_state['stopped_at'] = t
                elif tail_state['stopped_at'] is not None and tail_state['release_at'] is None and phase == EW_THROUGH:
                    tail_state['release_at'] = t + 6
                if tail_state['release_at'] is not None and t >= tail_state['release_at']:
                    traci.vehicle.setSpeed('qa:tail', -1)
                    tail_state['done'] = True
            occupied = {eid for eid in guard.crossings if traci.edge.getLastStepPersonIDs(eid)}
            guard.apply(requested)
            for lane in set(guard.exit_lane.values()):   # the exit-tail scan relies on this order
                positions = [traci.vehicle.getLanePosition(v) for v in traci.lane.getLastStepVehicleIDs(lane)]
                assert positions == sorted(positions), (t, lane, positions)
                order_checks += 1
            if tail and tail_state['stopped_at'] is not None and phase == EW_THROUGH and tail_state['turn_at'] is None:
                c0 = guard.states['J1'][len(guard.links['J1'])]
                if guard.states['J1'][5] in 'Gg':
                    tail_state['turn_at'] = t   # the east right turn, which crosses c0
                if c0 in 'Gg' and tail_state['walk_at'] is None:
                    tail_state['walk_at'] = t
                elif c0 not in 'Gg' and tail_state['walk_at'] is None:
                    tail_state['walk_held'] += 1
            for jid, state in guard.states.items():
                before = previous.get(jid)
                offset = len(state) - 4
                for c in range(4):   # when each crossing's shown WALK began (the validator's own record)
                    if state[offset + c] in 'Gg':
                        walk_since.setdefault((jid, c), t)
                    else:
                        walk_since.pop((jid, c), None)
                for index, link in guard.links[jid].items():
                    conflicts = [eid for eid in occupied if guard.crossings[eid]['junction']==jid and
                                 (link['from'] in guard.crossings[eid]['edges'] or link['to'] in guard.crossings[eid]['edges'])]
                    was_open = before is not None and before[index] in 'GgyY'
                    if conflicts:
                        # With a leading interval, a turn may open as a yield once
                        # the walkers' own WALK has run for the head start.
                        head_start_done = leading_interval_s > 0 and link['dir'] in 'lrt' and all(
                            t - walk_since.get((jid, guard.crossings[eid]['index']), t) >= leading_interval_s
                            and (jid, guard.crossings[eid]['index']) in walk_since for eid in conflicts)
                        if not was_open and head_start_done and state[index] != 'r':
                            assert state[index] == 'g', (t, jid, index, 'turn released with priority over walkers')
                            lpi_yield_releases += 1
                        elif mode == 'legacy_abrupt_red' or not was_open:
                            # Walkers on a crossing always hold the release of a conflicting movement.
                            assert state[index] == 'r', (t,jid,index,'occupied crossing has a newly released conflicting green')
                        else:
                            # An open movement yields to them; it never keeps priority.
                            assert state[index] in 'gyr' and state[index] != 'G', (t,jid,index,'open movement kept priority over walkers')
                        holds += requested[jid][index] in 'GgyY'
                    if mode == 'hold_release' and before is not None and before[index] in 'Gg' and state[index] == 'r':
                        abrupt += 1
                    # Independent order check: with a leading interval, a turn that opens
                    # this second must find every WALK it crosses requested-and-shown for
                    # at least the head start (or not requested at all).
                    if (leading_interval_s > 0 and before is not None and link['dir'] in 'lrt'
                            and before[index] not in 'GgyY' and state[index] in 'Gg'):
                        order_releases += 1
                        # A crossing held at DON'T WALK for a protected arrow has no WALK to wait for.
                        masked = ({c for i, l in guard.links[jid].items() if l['dir'] in 'lt' and requested[jid][i] == 'G'
                                   for c in guard.conflicts_of[jid][i]} if protected_arrows else set())
                        for c in guard.conflicts_of[jid][index]:
                            if c not in masked and requested[jid][offset + c] in 'Gg' and (
                                    (jid, c) not in walk_since or t - walk_since[(jid, c)] < leading_interval_s):
                                order_breaks += 1
                # Box clearance for every release, WALK included.
                for index in range(len(state)):
                    busy = guard.box_clearance_s > 0 and box_busy(jid, index)
                    released = before is not None and before[index] not in 'GgyY' and state[index] in 'Gg'
                    # Lane-based rule. box_hold='geometric' deliberately releases early when
                    # every vehicle inside has cleared the conflict zone, so there the
                    # physical checks below (no WALK onto a left-over vehicle's body, no
                    # release into the stranded car) take its place.
                    if (released and busy and box_hold != 'geometric'
                            and box_streak.get((jid, index), 0) < guard.box_clearance_s):
                        box_conflicts += 1
                    if (released and busy and box_hold == 'clearing' and box_streak.get((jid, index), 0) < BOX_HOLD_MAX_S
                            and any(not_blocked(v)
                                    for foe in guard.foes[jid].get(index, ()) for lane in guard.internal[jid].get(foe, ())
                                    for v in traci.lane.getLastStepVehicleIDs(lane))):
                        early_clearing += 1
                    if (released and busy and box_hold == 'geometric' and index >= offset
                            and box_streak.get((jid, index), 0) < BOX_HOLD_MAX_S):
                        crossing = next(x for x in guard.crossings.values()
                                        if x['junction'] == jid and x['index'] == index - offset)
                        left_over = [v for foe in guard.foes[jid].get(index, ()) if before[foe] not in 'Gg'
                                     for lane in guard.internal[jid].get(foe, ()) for v in traci.lane.getLastStepVehicleIDs(lane)]
                        walk_overlap += any(on_crosswalk(v, crossing) and not_blocked(v) for v in left_over)
                    if (strand and released and box_hold in ('clearing', 'geometric') and jid == 'J1'
                            and strand_state['stopped_at'] is not None and not strand_state['done']
                            and 8 in guard.foes['J1'].get(index, ()) and box_streak.get((jid, index), 0) < BOX_HOLD_MAX_S
                            and traci.vehicle.getRoadID('qa:strand').startswith(':J1_')):
                        strand_early += 1
                    if (strand and jid == 'J1' and strand_state['stopped_at'] is not None and not strand_state['done']
                            and 8 in guard.foes['J1'].get(index, ()) and wants_open(jid, index, requested[jid])
                            and state[index] not in 'GgyY'):
                        strand_state['held_foe_seconds'] += 1
                    waiting = busy and state[index] not in 'GgyY' and wants_open(jid, index, requested[jid])
                    box_streak[(jid, index)] = box_streak.get((jid, index), 0) + 1 if waiting else 0
                if protected_arrows:   # a green arrow never shares WALK on a crossing it turns over
                    for index, link in guard.links[jid].items():
                        if link['dir'] in 'lt' and requested[jid][index] == 'G':
                            arrow_seconds += 1
                            arrow_walk += any(state[offset + c] in 'Gg' for c in guard.conflicts_of[jid][index])
                previous[jid] = state
            if strict:
                assert early_clearing == 0, f'{early_clearing} releases into a box with a vehicle still clearing'
                assert order_breaks == 0, f'{order_breaks} turns opened before the walkers on a crossing they cross'
                assert walk_overlap == 0, f'{walk_overlap} WALK releases onto a left-over vehicle on the crosswalk'
                assert strand_early == 0, f'{strand_early} releases into the stranded car before the long cap'
                assert arrow_walk == 0, f'{arrow_walk} seconds of WALK beside a green arrow over that crossing'
            if strict:
                assert abrupt == 0, f'{abrupt} links went from green straight to red'
                assert box_conflicts == 0, f'{box_conflicts} releases while a conflicting vehicle was in the box'
            traci.simulationStep()
            collisions += traci.simulation.getCollidingVehiclesNumber()
            vehicles = []
            for vid in traci.vehicle.getIDList():
                x,y = traci.vehicle.getPosition(vid)
                vehicles.append(dict(id=vid,x=x,y=y,type=traci.vehicle.getTypeID(vid),angle=traci.vehicle.getAngle(vid),
                                     speed=traci.vehicle.getSpeed(vid),edge=traci.vehicle.getRoadID(vid),lane=traci.vehicle.getLaneID(vid),lane_position=traci.vehicle.getLanePosition(vid)))
            for vehicle in vehicles:
                vehicle.update(guard.vehicle_geometry(vehicle))
            pedestrians = []
            current = set()
            for pid in traci.person.getIDList():
                x,y = traci.person.getPosition(pid)
                ped = dict(id=pid,x=x,y=y,edge=traci.person.getRoadID(pid),angle=traci.person.getAngle(pid),speed=traci.person.getSpeed(pid))
                ped.update(guard.pedestrian_geometry(ped))
                pedestrians.append(ped)
                if ped['edge'] in guard.crossings:
                    current.add(pid)
                    if pid not in tracks: tracks[pid] = [t, t, ped['crossing_progress'], ped['crossing_progress']]
                    tracks[pid][1] = t
                    tracks[pid][3] = ped['crossing_progress']
                elif pid in tracks:
                    finished.add(pid)
            for pid in tracks.keys() - set(traci.person.getIDList()): finished.add(pid)
            junctions = {jid:{'phase':phase,**guard.snapshot(jid)} for jid in guard.centres}
            packets.append(dict(sim_time=t+1, mode='corridor', vehicles=vehicles, pedestrians=pedestrians, junctions=junctions))
        qa = [p for p in tracks if p.startswith('qa:')]
        assert len(qa) == len(guard.crossings)*2, ('Not all seeded pedestrians crossed', qa)
        assert all(p in finished for p in qa), ('Pedestrians stranded', set(qa)-finished)
        assert holds > 0, 'Did not exercise pedestrian clearance'
        assert not protected_arrows or arrow_seconds > 0, 'Did not exercise protected arrows'
        assert order_checks > 0
        if tail:
            assert tail_state['done'], ('the exiting car never stopped across the junction edge', tail_state)
            if exit_tails:
                assert tail_state['walk_held'] >= 1, ('c0 WALK did not wait for the car over it', tail_state)
                if leading_interval_s > 0:   # and the turn over c0 waited for that WALK plus the head start
                    assert tail_state['turn_at'] is not None and \
                        tail_state['turn_at'] >= tail_state['walk_at'] + leading_interval_s, tail_state
                assert guard.box_stats['tail_releases'] > 0, 'the 3 s cap should still release onto the stuck car'
            else:
                assert tail_state['walk_held'] == 0 and guard.box_stats['tail_releases'] > 0, (
                    'without exit tails c0 WALK should show at once over the car (the blind spot)', tail_state)
        if strand:
            assert strand_state['done'], ('the stranded left-turner never entered the box', strand_state)
            if box_hold in ('clearing', 'geometric'):
                assert guard.box_stats['extended_holds'] > 0, f'{box_hold} hold never extended for the stranded car'
            else:
                assert guard.box_stats['occupied_releases'] > 0, 'the plain cap should release into the stranded car'
        assert collisions == 0, f'{collisions} colliding vehicle observations'
        if output:
            Path(output + '-corridor.json').write_text(json.dumps(packets))
        print(f'CROSSING SAFETY corridor ({mode}, box timer {box_timer}, leading interval {leading_interval_s:g} s, '
              f'box hold {box_hold}, protected arrows {"on" if protected_arrows else "off"}): '
              f'{len(tracks)} crossing pedestrians, {len(finished)} completed, {holds} conflicting movements held, '
              f'{collisions} collisions, {abrupt} green-to-red cuts, {box_conflicts} early releases into an '
              f'occupied box, {guard.box_stats["occupied_releases"]} releases with a vehicle still inside'
              + (f', {lpi_yield_releases} turns opened as a yield after the head start, {order_releases} turn '
                 f'releases checked, {order_breaks} ahead of their walkers' if leading_interval_s > 0 else '')
              + (f', {guard.box_stats["extended_holds"]} extended holds, 0 releases into a vehicle still clearing'
                 if box_hold == 'clearing' else '')
              + (f', {guard.box_stats["extended_holds"]} extended holds, {guard.box_stats["conflict_releases"]} releases '
                 f'with a vehicle still in the way, 0 WALK releases onto a left-over vehicle'
                 if box_hold == 'geometric' else '')
              + (f', {arrow_seconds} arrow-seconds, none beside WALK' if protected_arrows else '')
              + (f'; stranded J1 left-turner stopped inside from t={strand_state["stopped_at"]} to '
                 f'{strand_state["release_at"]}, conflicting releases held {strand_state["held_foe_seconds"]} '
                 f'link-seconds meanwhile' if strand else '')
              + (f'; exit tails {"on" if exit_tails else "off"}: car stopped with its rear over J1 c0 from '
                 f't={tail_state["stopped_at"]} to {tail_state["release_at"]}, c0 WALK held '
                 f'{tail_state["walk_held"]} s then shown at t={tail_state["walk_at"]}, '
                 f'{guard.box_stats["tail_releases"]} releases onto an exiting vehicle' if tail else ''))
        return box_conflicts
    finally:
        traci.close()


class Fake:
    """Just enough TraCI for CrossingSafety: clock, crossing walkers, box occupancy.

    ``box`` maps an internal lane to a count of moving vehicles (2 m/s, no
    leader) or to a list of vehicles {'id', 'speed', 'leader': (id, gap) or
    None}; ``others`` holds vehicles outside the box, e.g. a stopped leader.
    """
    def __init__(self):
        self.time, self.people, self.box, self.set, self.others = 0.0, {}, {}, {}, {}
        outer = self
        self.simulation = type('S', (), {'getTime': staticmethod(lambda: outer.time)})
        self.edge = type('E', (), {'getLastStepPersonIDs': staticmethod(lambda e: outer.people.get(e, []))})
        self.lane = type('L', (), {'getLastStepVehicleNumber': staticmethod(lambda l: len(outer.vehicles(l))),
                                   'getLastStepVehicleIDs': staticmethod(lambda l: [v['id'] for v in outer.vehicles(l)])})
        self.vehicle = type('V', (), {'getSpeed': staticmethod(lambda v: outer.find(v).get('speed', 2.0)),
                                      'getLeader': staticmethod(lambda v, dist=0.0: outer.find(v).get('leader')),
                                      'getLaneID': staticmethod(lambda v: outer.find(v).get('lane', '')),
                                      'getLanePosition': staticmethod(lambda v: outer.find(v).get('pos', 0.0)),
                                      'getLength': staticmethod(lambda v: outer.find(v).get('length', 4.5)),
                                      'getRoute': staticmethod(lambda v: outer.find(v).get('route', ())),
                                      'getRouteIndex': staticmethod(lambda v: outer.find(v).get('route_index', 0))})
        self.trafficlight = type('T', (), {'setRedYellowGreenState': staticmethod(lambda j, s: outer.set.__setitem__(j, s))})

    def vehicles(self, lane):
        value = self.box.get(lane, 0)
        if isinstance(value, int):
            return [{'id': f'{lane}#{k}', 'speed': 2.0, 'lane': lane} for k in range(value)]
        return [{'lane': lane, **v} for v in value]

    def find(self, vid):
        for lane in self.box:
            for v in self.vehicles(lane):
                if v['id'] == vid:
                    return v
        return self.others.get(vid, {})


def replay(timeline, jid='J1', links=(0,), crossing=None, people=lambda t: {}, box=lambda t: {},
           others=lambda t: {}, **options):
    """Apply [(phase, seconds), ...] from t=1 on a fake TraCI; return {t: (link states, crossing state)}.

    The guard of the last replay is kept as ``replay.guard`` (for its box_stats).
    """
    fake = Fake()
    guard = replay.guard = CrossingSafety(fake, ROOT / 'simulation/corridor.net.xml', **options)
    rows, t = {}, 1
    for phase, seconds in timeline:
        for _ in range(seconds):
            fake.time, fake.people, fake.box, fake.others = float(t), people(t), box(t), others(t)
            guard.apply({j: JUNCTIONS[j].phase_signals[phase] for j in guard.centres})
            state = guard.states[jid]
            rows[t] = (''.join(state[i] for i in links), state[crossing] if crossing is not None else None)
            t += 1
    return rows


def span(rows, first, last, part=0):
    return ''.join(rows[t][part] for t in range(first, last + 1))


def unit_checks():
    """Deterministic regressions on the real network with a fake TraCI."""
    # 25 Nov correction: an open permissive turn is not cut to red.
    results = {}
    for mode in ('hold_release', 'legacy_abrupt_red'):
        fake = Fake()
        guard = CrossingSafety(fake, ROOT / 'simulation/corridor.net.xml', mode=mode)
        requested = {jid: JUNCTIONS[jid].phase_signals[NS_THROUGH] for jid in guard.centres}
        guard.apply(requested)                                   # right turn N->W released as 'g'
        assert guard.states['J1'][0] == 'g', guard.states['J1']
        fake.time, fake.people = 1.0, {':J1_c3': ['walker']}     # a walker steps onto its WALK crossing
        guard.apply(requested)
        results[mode] = guard.states['J1'][0]
    assert results == {'hold_release': 'g', 'legacy_abrupt_red': 'r'}, results
    print('CROSSING SAFETY unit: open permissive turn yields (hold_release) / legacy cut to red reproduced')

    # Leading pedestrian interval: J1's north right turn (link 0) crosses the
    # west crossing c3, whose WALK starts with NS_THROUGH.
    for lpi in (0.0, 4.0):
        fake = Fake()
        guard = CrossingSafety(fake, ROOT / 'simulation/corridor.net.xml', leading_interval_s=lpi)
        ew = {jid: JUNCTIONS[jid].phase_signals[EW_THROUGH] for jid in guard.centres}   # c3 red
        ns = {jid: JUNCTIONS[jid].phase_signals[NS_THROUGH] for jid in guard.centres}   # c3 WALK
        guard.apply(ew)
        seen = []
        for second in range(1, 7):
            fake.time = float(second)
            guard.apply(ns)
            seen.append((guard.states['J1'][0], guard.states['J1'][1], guard.states['J1'][-1]))
        turn, through, walk = zip(*seen)
        assert all(w == 'G' for w in walk), walk
        assert all(t == 'G' for t in through), 'through traffic must not wait for the head start'
        expected = ['g'] * 6 if lpi == 0 else ['r'] * 4 + ['g'] * 2
        assert list(turn) == expected, (lpi, turn)
        # An open turn is never cut when a crossing's WALK begins later.
        fake.time = 7.0
        guard.apply(ns)
        assert guard.states['J1'][0] == 'g'
    print('CROSSING SAFETY unit: 4 s leading pedestrian interval holds only the turn, then releases it as yield')

    # 26 Nov review finding 1: the WALK itself is box-held (a W->E car, J1 link
    # 16, still in the box over c3 at t=14-15). The turn must wait for the head
    # start counted from the WALK actually shown (t=16), not skip it.
    plan = [(EW_THROUGH, 10), (EW_YELLOW, 3), (NS_THROUGH, 10)]        # NS_THROUGH from t=14
    car = lambda t: {':J1_16_0': 1} if t in (14, 15) else {}
    off = replay(plan, crossing=23, box=car)
    on = replay(plan, crossing=23, box=car, leading_interval_s=4.0)
    assert span(off, 14, 23, 1) == span(on, 14, 23, 1) == 'rr' + 'G' * 8, (span(off, 14, 23, 1), span(on, 14, 23, 1))
    assert span(off, 14, 23) == 'g' * 10, span(off, 14, 23)
    assert span(on, 14, 23) == 'r' * 6 + 'g' * 4, span(on, 14, 23)
    # Finding 2: walkers who set off on that WALK make the turn yield after the
    # head start; they must not hold it until the crossing is empty.
    plan = [(EW_THROUGH, 10), (NS_THROUGH, 14)]                       # NS_THROUGH from t=11
    walker = lambda t: {':J1_c3': ['w']} if 12 <= t <= 20 else {}
    assert span(replay(plan, people=walker), 11, 24) == 'g' * 14
    assert span(replay(plan, people=walker, leading_interval_s=4.0), 11, 24) == 'r' * 4 + 'g' * 10
    # ... but a straggler on a crossing whose WALK has ended (c0, red now)
    # still holds the release, with or without the interval.
    straggler = lambda t: {':J1_c0': ['w']} if 11 <= t <= 17 else {}
    for lpi in (0.0, 4.0):
        assert span(replay(plan, people=straggler, leading_interval_s=lpi), 11, 24) == 'r' * 7 + 'g' * 7, lpi
    # Finding 3: the first application of a run has no previous state; the
    # interval must not cut the initial green.
    for lpi in (0.0, 4.0):
        assert span(replay([(NS_THROUGH, 6)], leading_interval_s=lpi), 1, 6) == 'g' * 6, lpi
    # After the head start the release still gets a fresh box check (an E->W car
    # stuck in the box at t=15-16 delays it to t=17).
    stuck = lambda t: {':J1_6_0': 1} if t in (15, 16) else {}
    assert span(replay(plan, box=stuck, leading_interval_s=4.0), 11, 24) == 'r' * 6 + 'g' * 8
    print('CROSSING SAFETY unit: head start counts from the WALK shown, turns then yield, stragglers still hold, '
          'no cut on the first second, box checked after the head start')

    # Finding 4 (pre-existing in runtime_v3): a stale box-clearance timer. J1
    # link 0 is box-held at t=11 (E->W car), then held by a walker for the rest
    # of NS_THROUGH, so it is never released; the next NS_THROUGH at t=44 finds
    # another car in the box and must wait (t=44-46) instead of reusing t=11.
    plan = [(EW_THROUGH, 10), (NS_THROUGH, 23), (NS_YELLOW, 3), (EW_THROUGH, 7), (NS_THROUGH, 6)]
    walker = lambda t: {':J1_c3': ['w']} if 12 <= t <= 33 else {}
    cars = lambda t: {':J1_6_0': 1} if 11 <= t <= 14 or 44 <= t <= 46 else {}
    assert span(replay(plan, people=walker, box=cars), 44, 47) == 'rrrg'
    assert span(replay(plan, people=walker, box=cars, box_timer='legacy_stale'), 44, 47) == 'gggg'
    # The common path: J0's north right turn (link 0) is requested during
    # NS_LEFT but held by the no-right-without-straight rule while south
    # left-turners (link 12) fill the box. At NS_THROUGH (t=25) one is still in
    # the box: the right turn must wait for it.
    plan = [(EW_THROUGH, 10), (EW_YELLOW, 3), (NS_LEFT, 8), (NS_YELLOW, 3), (NS_THROUGH, 6)]
    lefts = lambda t: {':J0_12_0': 1} if 15 <= t <= 26 else {}
    assert span(replay(plan, jid='J0', box=lefts), 25, 30) == 'rrgggg'
    assert span(replay(plan, jid='J0', box=lefts, box_timer='legacy_stale'), 25, 30) == 'gggggg'
    print('CROSSING SAFETY unit: box-clearance timer resets per release (runtime_v3 stale timer reproduced only '
          'with box_timer=legacy_stale)')

    # 26 Nov (night), stranded vehicles. box_hold='clearing': J1's c3 WALK
    # (index 23) at NS_THROUGH (t=14) waits for a W->E car still in the box on
    # :J1_16_0. With the plain cap it is released at t=17 with the car inside,
    # and so are the other six movements that car conflicts with (c1 WALK, north
    # through 1-2, south right 10, south through 11-12): seven counted releases.
    plan = [(EW_THROUGH, 10), (EW_YELLOW, 3), (NS_THROUGH, 16)]
    moving = lambda last: (lambda t: {':J1_16_0': 1} if 14 <= t <= last else {})
    assert span(replay(plan, crossing=23, box=moving(21)), 14, 25, 1) == 'rrr' + 'G' * 9
    occupied = lambda: (replay.guard.box_stats['occupied_releases'], replay.guard.box_stats['occupied_walk_releases'])
    assert occupied() == (7, 2), occupied()
    assert span(replay(plan, crossing=23, box=moving(21), box_hold='clearing'), 14, 25, 1) == 'r' * 8 + 'G' * 4
    assert occupied() == (0, 0), occupied()
    # A vehicle that never leaves is waited for 12 s at most (t=14-25), then counted.
    assert span(replay(plan, crossing=23, box=moving(40), box_hold='clearing'), 14, 29, 1) == 'r' * 12 + 'G' * 4
    assert occupied() == (7, 2) and all(e['time'] == 26 for e in replay.guard.occupied_release_events), occupied()
    # Stopped with no leader (waiting inside, as in the 4343 s J1 collision): waited for.
    stopped = lambda t: {':J1_16_0': [{'id': 'v1', 'speed': 0.0, 'leader': None}]} if 14 <= t <= 21 else {}
    assert span(replay(plan, crossing=23, box=stopped, box_hold='clearing'), 14, 25, 1) == 'r' * 8 + 'G' * 4
    # Stopped behind a stopped vehicle beyond the junction, directly or through a
    # stopped chain inside it: a blocked exit gets the plain 3 s cap.
    blocked = lambda t: {':J1_16_0': [{'id': 'v1', 'speed': 0.0, 'leader': ('v9', 1.0)}]} if 14 <= t <= 40 else {}
    exit_queue = lambda t: {'v9': {'speed': 0.0, 'lane': 'ASD_J1toE_1'}}
    assert span(replay(plan, crossing=23, box=blocked, others=exit_queue, box_hold='clearing'), 14, 25, 1) == 'rrr' + 'G' * 9
    chain = lambda t: {'v0': {'speed': 0.0, 'lane': ':J1_17_0', 'leader': ('v9', 0.5)},
                       'v9': {'speed': 0.0, 'lane': 'ASD_J1toE_1'}}
    behind = lambda t: {':J1_16_0': [{'id': 'v1', 'speed': 0.0, 'leader': ('v0', 1.0)}]} if 14 <= t <= 40 else {}
    assert span(replay(plan, crossing=23, box=behind, others=chain, box_hold='clearing'), 14, 25, 1) == 'rrr' + 'G' * 9
    # The 1736 s J1 collision: EW_LEFT ends with a westbound left-turner still in
    # the box (:J1_8_0, a foe of the eastbound through, link 16, from t=16).
    plan = [(EW_LEFT, 12), (EW_YELLOW, 3), (EW_THROUGH, 14)]
    turner = lambda t: {':J1_8_0': [{'id': 'turner', 'speed': 1.5, 'leader': None}]} if 13 <= t <= 21 else {}
    assert span(replay(plan, links=(16,), box=turner), 16, 25) == 'rrr' + 'G' * 7
    assert span(replay(plan, links=(16,), box=turner, box_hold='clearing'), 16, 25) == 'r' * 6 + 'G' * 4
    print('CROSSING SAFETY unit: box_hold=clearing waits for vehicles still clearing (12 s at most), not for a '
          'blocked exit; releases into an occupied box are counted')

    # Protected arrows: J1 north left arrow (link 3) turns over c1 (index 21),
    # which the plan shows WALK during NS_LEFT (t=14-23).
    plan = [(EW_THROUGH, 10), (EW_YELLOW, 3), (NS_LEFT, 10), (NS_YELLOW, 3), (NS_THROUGH, 6)]
    off = replay(plan, links=(3,), crossing=21)
    on = replay(plan, links=(3,), crossing=21, protected_arrows=True)
    assert span(off, 14, 23) == 'g' * 10 and span(off, 14, 23, 1) == 'G' * 10, (span(off, 14, 23), span(off, 14, 23, 1))
    assert span(on, 14, 23) == 'G' * 10 and span(on, 14, 23, 1) == 'r' * 10, (span(on, 14, 23), span(on, 14, 23, 1))
    assert span(on, 27, 32, 1) == 'G' * 6 and span(on, 27, 32) == 'r' * 6
    # A straggler from an earlier WALK still holds the arrow's release.
    straggler = lambda t: {':J1_c1': ['w']} if 14 <= t <= 16 else {}
    assert span(replay(plan, links=(3,), people=straggler, protected_arrows=True), 14, 23) == 'rrr' + 'G' * 7
    # With a leading interval the arrow is not taken for a turn waiting on a pending WALK.
    assert span(replay(plan, links=(3,), protected_arrows=True, leading_interval_s=4.0), 14, 23) == 'G' * 10
    print('CROSSING SAFETY unit: protected arrows show DON\'T WALK on the crossings they turn over and stay G')

    # 28 Nov: box_hold='geometric'. J1 c3 (index 23) is the entry crosswalk of the
    # W->E through (link 16): its conflict zone ends about 5 m along that path.
    plan = [(EW_THROUGH, 10), (EW_YELLOW, 3), (NS_THROUGH, 16)]
    at = lambda pos: (lambda t: {':J1_16_0': [{'id': 'w', 'speed': 2.0, 'leader': None, 'pos': pos}]} if 14 <= t <= 21 else {})
    assert span(replay(plan, crossing=23, box=at(2.0), box_hold='geometric'), 14, 25, 1) == 'r' * 8 + 'G' * 4
    # A car already past the crosswalk (rear 10.5 m along its path) holds nothing, from the first second.
    assert span(replay(plan, crossing=23, box=at(15.0), box_hold='geometric'), 14, 25, 1) == 'G' * 12
    assert span(replay(plan, crossing=23, box=at(15.0)), 14, 25, 1) == 'rrr' + 'G' * 9      # the plain cap waits 3 s
    # Measured under the plain cap: the c3 WALK is released with a cleared car inside
    # (occupied, not in conflict); its exit crosswalk c1 is still ahead of it (in conflict).
    conflict = {e['released']: e['in_conflict'] for e in replay.guard.occupied_release_events}
    assert conflict['walk c3'] is False and conflict['walk c1'] is True, conflict
    # The 1736 s pattern: a westbound left-turner stopped near the start of its path
    # (:J1_8_0) is in the way of the eastbound through (link 16) and is waited for.
    plan = [(EW_LEFT, 12), (EW_YELLOW, 3), (EW_THROUGH, 14)]
    turner = lambda t: {':J1_8_0': [{'id': 'turner', 'speed': 0.0, 'leader': None, 'pos': 1.0}]} if 13 <= t <= 21 else {}
    assert span(replay(plan, links=(16,), box=turner, box_hold='geometric'), 16, 25) == 'r' * 6 + 'G' * 4
    # The same phase's right-turners (J1 link 0, released at t=14) crossing the red c3
    # hold its WALK only within the 3 s cap; they do not keep the hold going.
    plan = [(EW_THROUGH, 10), (EW_YELLOW, 3), (NS_THROUGH, 16)]
    right = replay.guard.internal['J1'][0][0]
    stream = lambda t: {**({':J1_16_0': [{'id': 'w', 'speed': 2.0, 'leader': None, 'pos': 2.0}]} if t in (14, 15) else {}),
                        **({right: [{'id': f'r{t}', 'speed': 3.0, 'leader': None, 'pos': 2.0}]} if 15 <= t <= 30 else {})}
    assert span(replay(plan, crossing=23, box=stream, box_hold='clearing'), 14, 29, 1) == 'r' * 12 + 'G' * 4
    assert span(replay(plan, crossing=23, box=stream, box_hold='geometric'), 14, 29, 1) == 'rrr' + 'G' * 13
    print('CROSSING SAFETY unit: box_hold=geometric waits only for vehicles still in the way (cleared ones hold '
          'nothing), waits for stranded left-overs, and is not kept going by the same phase\'s turners')

    # 28 Nov: exit tails. J1 c0 (index 20) is the north (exit-side) crosswalk of the
    # northbound through (link 11). A car with its front 0.6 m onto link 11's exit
    # lane still has 3.9 m of its body inside, over c0, when EW_THROUGH (t=14) asks for WALK.
    plan = [(NS_THROUGH, 10), (NS_YELLOW, 3), (EW_THROUGH, 10)]
    exit_lane = CrossingSafety(Fake(), ROOT / 'simulation/corridor.net.xml').exit_lane[('J1', 11)]
    car = lambda pos, last: (lambda t: {exit_lane: [{'id': 'n', 'speed': 1.0, 'pos': pos, 'length': 4.5, 'leader': None,
                                                     'route': ('ACH_J0toJ1', 'ACH_J1toJ2'), 'route_index': 1}]}
                             if 14 <= t <= last else {})
    tails = lambda: replay.guard.box_stats['tail_releases']
    assert span(replay(plan, crossing=20, box=car(0.6, 15)), 14, 19, 1) == 'G' * 6 and tails() >= 1   # the blind spot
    assert span(replay(plan, crossing=20, box=car(0.6, 15), exit_tails=True), 14, 19, 1) == 'rr' + 'G' * 4 and tails() == 0
    # Stuck: the same 3 s cap then releases c0 and the EW movements crossing its path onto it (counted).
    assert span(replay(plan, crossing=20, box=car(0.6, 30), exit_tails=True), 14, 19, 1) == 'rrr' + 'G' * 3 and tails() >= 1
    # Fully out (rear 1.5 m past the junction): no hold.
    assert span(replay(plan, crossing=20, box=car(6.0, 30), exit_tails=True), 14, 19, 1) == 'G' * 6
    # A vehicle on that lane with no matching approach (here one that departed there) is no movement's.
    other = lambda t: {exit_lane: [{'id': 'x', 'speed': 1.0, 'pos': 0.6, 'length': 4.5, 'leader': None,
                                    'route': ('ACH_J1toJ2',), 'route_index': 0}]} if 14 <= t <= 15 else {}
    assert span(replay(plan, crossing=20, box=other, exit_tails=True), 14, 19, 1) == 'G' * 6
    # The 0.5 m margin: rear 0.4 m past the junction edge still counts, 0.6 m does not.
    assert span(replay(plan, crossing=20, box=car(4.9, 15), exit_tails=True), 14, 19, 1) == 'rr' + 'G' * 4
    assert span(replay(plan, crossing=20, box=car(5.1, 15), exit_tails=True), 14, 19, 1) == 'G' * 6
    # The scan relies on SUMO listing a lane's vehicles by ascending position.
    queue = lambda t: {exit_lane: [{'id': 'n', 'speed': 1.0, 'pos': 0.6, 'length': 4.5, 'leader': None,
                                    'route': ('ACH_J0toJ1', 'ACH_J1toJ2'), 'route_index': 1},
                                   {'id': 'far', 'speed': 9.0, 'pos': 50.0, 'length': 4.5, 'leader': None,
                                    'route': ('ACH_J0toJ1', 'ACH_J1toJ2'), 'route_index': 1}]} if 14 <= t <= 15 else {}
    assert span(replay(plan, crossing=20, box=queue, exit_tails=True), 14, 19, 1) == 'rr' + 'G' * 4
    # The south crosswalk c2 (index 22) is that car's entry side, long cleared: the plain
    # cap still holds it (declared rule), the geometric rear placement does not.
    assert span(replay(plan, crossing=22, box=car(0.6, 15), exit_tails=True), 14, 19, 1) == 'rr' + 'G' * 4
    assert span(replay(plan, crossing=22, box=car(0.6, 15), exit_tails=True, box_hold='geometric'), 14, 19, 1) == 'G' * 6
    # Clearing: a stuck exiting car with a free road ahead is waited for (12 s at most);
    # one stopped behind a stopped queue on its exit lane is a blocked exit (3 s).
    long_plan = [(NS_THROUGH, 10), (NS_YELLOW, 3), (EW_THROUGH, 16)]
    assert span(replay(long_plan, crossing=20, box=car(0.6, 40), exit_tails=True, box_hold='clearing'), 14, 29, 1) \
        == 'r' * 12 + 'G' * 4
    queued = lambda t: {exit_lane: [{'id': 'n', 'speed': 0.0, 'pos': 0.6, 'length': 4.5, 'leader': ('q', 1.0),
                                     'route': ('ACH_J0toJ1', 'ACH_J1toJ2'), 'route_index': 1}]} if 14 <= t <= 40 else {}
    stopped_queue = lambda t: {'q': {'speed': 0.0, 'lane': exit_lane}}
    assert span(replay(long_plan, crossing=20, box=queued, others=stopped_queue, exit_tails=True, box_hold='clearing'),
                14, 29, 1) == 'rrr' + 'G' * 13
    # Geometric: the rear is placed on the path; the crosswalk zone ends at the path end.
    assert span(replay(plan, crossing=20, box=car(0.6, 15), exit_tails=True, box_hold='geometric'), 14, 19, 1) == 'rr' + 'G' * 4
    assert span(replay(plan, crossing=20, box=car(6.0, 30), exit_tails=True, box_hold='geometric'), 14, 19, 1) == 'G' * 6
    # Rear 0.7 m past the edge: still in the way by the geometric 1 m rule, not by the cap's 0.5 m tail rule.
    assert span(replay(plan, crossing=20, box=car(5.2, 15), exit_tails=True, box_hold='geometric'), 14, 19, 1) == 'rr' + 'G' * 4
    assert span(replay(plan, crossing=20, box=car(5.2, 15), exit_tails=True), 14, 19, 1) == 'G' * 6
    print('CROSSING SAFETY unit: exit tails see a vehicle whose front has left but whose rear is still over the '
          'crosswalk (attributed by its approach), within the same 3 s cap')

    # 28 Nov: exit tails with turners held behind walkers (1 s leading interval). J1's east
    # right turn (link 5) crosses c0 (index 20): it must not open before c0 has shown WALK
    # for 1 s, whether c0 starts at once (no tail) or waits 2 s for the exiting car.
    for tails_on, walk_from in ((False, 14), (True, 16)):
        rows = replay(plan, links=(5,), crossing=20, box=car(0.6, 15), exit_tails=tails_on, leading_interval_s=1.0)
        walk = next(t for t in range(14, 24) if rows[t][1] in 'Gg')
        opened = next(t for t in range(14, 24) if rows[t][0] in 'Gg')
        assert walk == walk_from and opened >= walk + 1 and rows[opened][0] == 'g', (tails_on, walk, opened, rows[opened])
    # The same with a WALK held by ordinary box clearance: J1's c3 waits for a W->E car on
    # :J1_16_0 (t=14-15) and shows at 16; the north right turn (link 0) crossing it opens at 17.
    box_plan = [(EW_THROUGH, 10), (EW_YELLOW, 3), (NS_THROUGH, 10)]
    held = replay(box_plan, links=(0,), crossing=23, box=lambda t: {':J1_16_0': 1} if t in (14, 15) else {},
                  leading_interval_s=1.0)
    assert span(held, 14, 18, 1) == 'rrGGG' and span(held, 14, 18) == 'rrrgg', (span(held, 14, 18, 1), span(held, 14, 18))
    # One second is the shortest head start in 1 s steps: the turn opens the second after WALK.
    rows = replay(plan, links=(5,), crossing=20, leading_interval_s=1.0)
    assert span(rows, 14, 17) == 'rggg' and span(rows, 14, 17, 1) == 'GGGG', (span(rows, 14, 17), span(rows, 14, 17, 1))
    print('CROSSING SAFETY unit: a 1 s leading interval keeps turns behind their walkers, also while an exiting '
          'vehicle holds the WALK')

    for options in ({'mode': 'legacy_abrupt_red', 'leading_interval_s': 4.0},
                    {'box_timer': 'legacy_stale', 'leading_interval_s': 4.0}, {'leading_interval_s': -1.0},
                    {'box_timer': 'unknown'}, {'box_hold': 'sometimes'},
                    {'box_hold': 'clearing', 'box_timer': 'legacy_stale'},
                    {'box_hold': 'clearing', 'mode': 'legacy_abrupt_red'},
                    {'box_hold': 'clearing', 'box_clearance_s': 0.0},
                    {'protected_arrows': True, 'mode': 'legacy_abrupt_red'},
                    {'box_hold': 'geometric', 'box_timer': 'legacy_stale'},
                    {'exit_tails': True, 'mode': 'legacy_abrupt_red'}, {'exit_tails': True, 'box_timer': 'legacy_stale'},
                    {'exit_tails': True, 'box_clearance_s': 0.0},
                    {'box_hold': 'geometric', 'box_clearance_s': 0.0},
                    {'protected_arrows': True, 'box_timer': 'legacy_stale'}):
        try:
            CrossingSafety(Fake(), ROOT / 'simulation/corridor.net.xml', **options)
        except ValueError:
            continue
        raise AssertionError(f'{options} should be refused')
    print('CROSSING SAFETY unit: unsupported combinations refused')


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--output')
    parser.add_argument('--mode', choices=['hold_release', 'legacy_abrupt_red', 'both'], default='both')
    args=parser.parse_args()
    unit_checks()
    for mode in (['hold_release', 'legacy_abrupt_red'] if args.mode == 'both' else [args.mode]):
        run(args.output if mode == 'hold_release' else None, mode)
    if args.mode in ('both', 'hold_release'):
        run(None, 'hold_release', leading_interval_s=4.0)
        run(None, 'hold_release', box_hold='clearing')
        run(None, 'hold_release', protected_arrows=True)
        # A vehicle deliberately stranded in the box: the plain cap releases into
        # it after 3 s; the clearing hold waits until it leaves.
        run(None, 'hold_release', strand=True)
        run(None, 'hold_release', box_hold='clearing', strand=True)
        run(None, 'hold_release', box_hold='geometric')
        run(None, 'hold_release', box_hold='geometric', strand=True)
        # A car stuck with its rear over the crosswalk: without exit tails the WALK
        # shows over it at once (the blind spot); with them it waits (3 s cap).
        run(None, 'hold_release', tail=True)
        run(None, 'hold_release', exit_tails=True, tail=True)
        # ... and with turners held behind walkers (runtime_v9).
        run(None, 'hold_release', exit_tails=True, tail=True, leading_interval_s=1.0)
        # runtime_v3's timer, for the record. This short replay rarely reaches
        # the stale path; the deterministic unit regressions above always do.
        stale = run(None, 'hold_release', box_timer='legacy_stale', strict=False)
        print(f'CROSSING SAFETY corridor: legacy_stale timer (runtime_v3) released {stale} times into an occupied box '
              f'on this replay' + (' (path not reached here; covered by the unit regressions)' if not stale else ''))
