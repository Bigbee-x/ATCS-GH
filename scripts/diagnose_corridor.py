"""Reproducible corridor control audit, including the live service effects.

Compare controllers with identical routes/seeds. Actual stopped vehicle-seconds
and completed/unfinished trips are reported separately from legacy wait scores.
"""
from __future__ import annotations
import argparse
from collections import Counter
import contextlib
import json
import os
from pathlib import Path
import sys
import time
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'ai'), str(ROOT/'scripts')]
from corridor_env import CorridorEnv, JUNCTIONS, JUNCTION_IDS, STATE_SIZE, ACTION_SIZE, CORRIDOR_LINKS
from occupancy import LinkOccupancy
from dqn_agent import DQNAgent
from crossing_safety import CrossingSafety
from trotro_service import TrotroService
from corridor_runtime import CorridorRuntime
from corridor_bundle import settings, sha256
from crossing_safety import (CLEARANCE_MODES, DEFAULT_CLEARANCE_MODE, DEFAULT_BOX_CLEARANCE_S,
                             DEFAULT_LEADING_INTERVAL_S, BOX_TIMERS, DEFAULT_BOX_TIMER, BOX_HOLDS,
                             DEFAULT_BOX_HOLD, DEFAULT_PROTECTED_ARROWS, DEFAULT_EXIT_TAILS)
from pressure_controller import CoordinationLayer
from neighbour_messages import PROFILES as COMM_PROFILES
from corridor_sensing import PROFILES as SENSING_PROFILES
from corridor_controller import SUPERVISOR_MODES, DEFAULT_SUPERVISOR
import traci
import torch


def _with_junction_collision_checks():
    """Detection only: SUMO also reports vehicle-pedestrian collisions inside
    junctions. With collision.action=warn the traffic is unchanged (checked on
    morning seed 20261121: identical arrivals, stops, actions and series)."""
    real_start = traci.start
    def start(command, *a, **k):
        return real_start(list(command) + ['--collision.check-junctions', 'true'], *a, **k)
    traci.start = start
    return real_start


def run(args):
    torch.set_num_threads(1)
    restore_start = _with_junction_collision_checks() if getattr(args, 'check_junction_collisions', False) else None
    try:
        return _run(args)
    finally:
        if restore_start is not None:
            traci.start = restore_start


def _run(args):
    model_dir = Path(getattr(args, 'model_dir', None) or ROOT/'ai/checkpoints/corridor')
    config = settings(model_dir) if args.controller in ('dqn', 'adaptive') else {}
    feature = getattr(args, 'occupancy_feature', None) or config.get('occupancy_feature', 'legacy')
    graded = getattr(args, 'graded_exit_capacity', None)
    if graded is None: graded = config.get('graded_exit_capacity', False)
    agents = {}
    if args.controller in ('dqn', 'adaptive'):
        for jid in JUNCTION_IDS:
            agent = DQNAgent(STATE_SIZE, ACTION_SIZE, device='cpu')
            agent.load(model_dir/f'best_{jid}.pth')
            agent.set_eval_mode()
            agents[jid] = agent
    env = CorridorEnv(route_file=str(ROOT/'simulation'/args.route), occupancy_feature=feature)
    states = env.reset(seed=args.seed)
    stations = json.loads(Path(args.stations).read_text())['corridor'] if args.stations else None
    clearance_mode = getattr(args, 'clearance_mode', None) or DEFAULT_CLEARANCE_MODE
    supervisor = getattr(args, 'supervisor', None) or DEFAULT_SUPERVISOR
    box_clearance = getattr(args, 'box_clearance', None)
    box_clearance = DEFAULT_BOX_CLEARANCE_S if box_clearance is None else box_clearance
    leading = getattr(args, 'leading_interval', None)
    leading = DEFAULT_LEADING_INTERVAL_S if leading is None else leading
    box_timer = getattr(args, 'box_timer', None) or DEFAULT_BOX_TIMER
    box_hold = getattr(args, 'box_hold', None) or DEFAULT_BOX_HOLD
    protected_arrows = getattr(args, 'protected_arrows', None)
    protected_arrows = DEFAULT_PROTECTED_ARROWS if protected_arrows is None else protected_arrows
    exit_tails = getattr(args, 'exit_tails', None)
    exit_tails = DEFAULT_EXIT_TAILS if exit_tails is None else exit_tails
    runtime = CorridorRuntime(env, transit_enabled=args.transit, clearance_enabled=args.clearance,
        supervise=args.controller == 'adaptive', stations=stations, graded_exit_capacity=graded,
        clearance_mode=clearance_mode, supervisor=supervisor, box_clearance_s=box_clearance,
        leading_interval_s=leading, box_timer=box_timer, box_hold=box_hold, protected_arrows=protected_arrows,
        exit_tails=exit_tails)
    guard, transit, controller = runtime.clearance, runtime.transit, runtime.controller
    layer = None
    if args.controller in ('pressure', 'coordinated'):
        layer = CoordinationLayer(env, JUNCTIONS, coordinated=args.controller == 'coordinated',
                                  sensing=getattr(args, 'sensing', None) or 'ideal',
                                  comm=getattr(args, 'comm_profile', None) or 'ideal',
                                  seed=args.seed, session=f'diagnose-{args.seed}', clearance=guard, transit=transit)
        runtime.tick_hooks.append(lambda: layer.tick(traci, traci.simulation.getTime()))
        layer.tick(traci, traci.simulation.getTime())   # the reset step's sample
    edges = sorted({e for cfg in JUNCTIONS.values() for e in cfg.incoming_edges})
    totals = dict(stopped_vehicle_seconds=0, collisions=0, teleports=0, departed=0, arrived=0)
    # Read-only outcome measures (25 Nov 2026): pedestrian waiting at the corners,
    # worst individual vehicle wait, short-link spillback and per-approach stops.
    walking_areas = [a for cfg in JUNCTIONS.values() for a in cfg.walking_areas]
    link_edges = sorted({e for pair in CORRIDOR_LINKS.values() for e in pair})
    links = LinkOccupancy()
    outcome = {'pedestrian_waiting_seconds':0, 'max_pedestrian_wait_seconds':0.0,
               'max_vehicle_wait_seconds':0.0, 'spillback_seconds':{e:0 for e in link_edges},
               'approach_stopped_seconds':{e:0 for e in edges}}
    collision_events = []
    collision_keys = {}
    max_phase = {j:0 for j in JUNCTION_IDS}
    actions_count = {j:Counter() for j in JUNCTION_IDS}
    phases_count = {j:Counter() for j in JUNCTION_IDS}
    reasons = {j:Counter() for j in JUNCTION_IDS}
    fallback_decisions = Counter()
    departs, trip_durations = {}, []
    time_loss, completed_loss = {}, []
    series = []
    state_peak = np.zeros(STATE_SIZE)
    original_step = traci.simulationStep
    start = time.monotonic()

    def tick(*a, **kw):
        result = original_step(*a, **kw)
        now = traci.simulation.getTime()
        halting = {e:traci.edge.getLastStepHaltingNumber(e) for e in edges}
        totals['stopped_vehicle_seconds'] += sum(halting.values())
        for e, n in halting.items(): outcome['approach_stopped_seconds'][e] += n
        for area in walking_areas:
            for pid in traci.edge.getLastStepPersonIDs(area):
                if pid.startswith('station:') or traci.person.getSpeed(pid) >= 0.1: continue
                outcome['pedestrian_waiting_seconds'] += 1
                outcome['max_pedestrian_wait_seconds'] = max(outcome['max_pedestrian_wait_seconds'],
                                                             traci.person.getWaitingTime(pid))
        for e in edges:
            if halting[e]:
                for vid in traci.edge.getLastStepVehicleIDs(e):
                    outcome['max_vehicle_wait_seconds'] = max(outcome['max_vehicle_wait_seconds'],
                                                              traci.vehicle.getWaitingTime(vid))
        for e in link_edges:
            if links.fullness(traci, e) >= 0.85: outcome['spillback_seconds'][e] += 1
        # SUMO time loss (delay against free flow since departure), kept per
        # vehicle so a completed trip's final delay survives its arrival.
        for vid in traci.vehicle.getIDList(): time_loss[vid] = traci.vehicle.getTimeLoss(vid)
        totals['collisions'] += traci.simulation.getCollidingVehiclesNumber()
        for collision in traci.simulation.getCollisions():
            key = (collision.collider, collision.victim, collision.lane)
            if key in collision_keys and now-collision_keys[key]['last_seen'] <= 1:
                collision_keys[key]['last_seen'] = now
            else:
                event = {'time':now, 'last_seen':now, **{k:getattr(collision,k) for k in
                    ('collider','victim','colliderSpeed','victimSpeed','type','lane','pos')}}
                collision_events.append(event)
                collision_keys[key] = event
        totals['teleports'] += traci.simulation.getStartingTeleportNumber()
        for v in traci.simulation.getDepartedIDList(): departs[v] = now
        totals['departed'] += traci.simulation.getDepartedNumber()
        totals['arrived'] += traci.simulation.getArrivedNumber()
        for v in traci.simulation.getArrivedIDList():
            if v in departs: trip_durations.append(now-departs.pop(v))
            if v in time_loss: completed_loss.append(time_loss.pop(v))
        for j in JUNCTION_IDS:
            js = env._jstate[j]
            if not js.in_yellow: max_phase[j] = max(max_phase[j], js.phase_timer)
            phases_count[j][js.phase] += 1
        return result

    traci.simulationStep = tick
    try:
        while env._sim_step < args.duration:
            if args.controller == 'dqn': actions = {j:agents[j].greedy_action(states[j]) for j in JUNCTION_IDS}
            elif args.controller == 'expert': actions = {j:env.expert_action(j) for j in JUNCTION_IDS}
            elif args.controller == 'adaptive':
                actions = runtime.select_actions({j:agents[j].greedy_action(runtime.policy_state(states[j])) for j in JUNCTION_IDS})
            elif layer is not None:
                actions = layer.decide(traci.simulation.getTime())
                for j in JUNCTION_IDS:
                    reasons[j][layer.controller.decisions[j]['reason']] += 1
                    if layer.controller.decisions[j]['fallback_local']: fallback_decisions[j] += 1
            else:
                def fixed(j):
                    t = max(0,env._sim_step-JUNCTION_IDS.index(j)*22)%90
                    return 1 if t<40 else 2 if t<55 else 3 if t<80 else 4
                actions = {j:fixed(j) for j in JUNCTION_IDS}
            if controller:
                for j in JUNCTION_IDS: reasons[j][controller.decisions[j]["reason"]] += 1
            for j in JUNCTION_IDS:
                actions_count[j][actions[j]] += 1
                state_peak = np.maximum(state_peak, states[j])
            states, rewards, done, infos = env.step(actions)
            if env._sim_step % 300 == 1:
                print(f'AUDIT {args.controller} t={env._sim_step} arrived={env.total_arrived}',flush=True)
                series.append({'time':env._sim_step, 'arrived':env.total_arrived,
                    'queues':{j:sum(infos[j]['queues']) for j in JUNCTION_IDS},
                    'phases':{j:env._jstate[j].phase for j in JUNCTION_IDS}})
            if done: break
        report = {'controller':args.controller,'seed':args.seed,'route':args.route,
            'occupancy_feature':feature, 'graded_exit_capacity':graded,
            'clearance_mode':clearance_mode if args.clearance else None,
            'box_clearance_s':box_clearance if args.clearance else None,
            'leading_interval_s':runtime.clearance.leading_interval_s if args.clearance else None,
            'box_timer':runtime.clearance.box_timer if args.clearance else None,
            'box_hold':runtime.clearance.box_hold if args.clearance else None,
            'protected_arrows':runtime.clearance.protected_arrows if args.clearance else None,
            'exit_tails':runtime.clearance.exit_tails if args.clearance else None,
            # ... and releases made while a vehicle whose front had left was still partly inside.
            'box_releases_onto_tail':runtime.clearance.box_stats['tail_releases'] if args.clearance else None,
            # Measurement only: releases made while a vehicle on a conflicting
            # movement was still inside the junction (crossing_safety.box_stats).
            'box_releases_occupied':runtime.clearance.box_stats['occupied_releases'] if args.clearance else None,
            # ... of which a vehicle had not yet cleared that release's conflict zone (geometric).
            'box_releases_in_conflict':runtime.clearance.box_stats['conflict_releases'] if args.clearance else None,
            'box_clearance_stats':dict(runtime.clearance.box_stats) if args.clearance else None,
            'box_occupied_release_events':runtime.clearance.occupied_release_events if args.clearance else None,
            'box_tail_release_events':runtime.clearance.tail_release_events if args.clearance else None,
            'supervisor':supervisor if controller else None,
            'sumo_version':list(traci.getVersion()),
            'simulation_backend':'libsumo' if os.environ.get('LIBSUMO_AS_TRACI') else 'traci',
            'model_dir':str(model_dir) if agents else None,
            'model_hashes':{j:sha256(model_dir/f'best_{j}.pth') for j in agents},
            'clearance':args.clearance,'transit':args.transit,'stations':args.stations or 'current',
            'duration':env._sim_step,**totals,'active_at_end':traci.vehicle.getIDCount(),
            'collision_events':collision_events,
            'junction_collision_checks':bool(getattr(args, 'check_junction_collisions', False)),
            # SUMO "collision" events between vehicles are gaps below minGap,
            # not necessarily overlaps; "crossing"/"walkingarea"/"sharedLane"
            # involve a pedestrian and are only detected with junction checks.
            'vehicle_collision_events':sum(1 for e in collision_events if e['type'] in ('collision','frontal','junction')),
            'pedestrian_collision_events':sum(1 for e in collision_events if e['type'] in ('crossing','walkingarea','sharedLane')),
            'remaining_expected':traci.simulation.getMinExpectedNumber(),
            'mean_stopped_vehicles':totals['stopped_vehicle_seconds']/env._sim_step,
            'completed_mean_trip_seconds':float(np.mean(trip_durations)) if trip_durations else None,
            'completed_p95_trip_seconds':float(np.percentile(trip_durations,95)) if trip_durations else None,
            'unfinished_mean_age_seconds':float(np.mean([env._sim_step-t for t in departs.values()])) if departs else 0,
            **outcome,
            'mean_waiting_pedestrians':outcome['pedestrian_waiting_seconds']/env._sim_step,
            # Delay per completed trip and for vehicles still in the network at
            # the end; kept separate so unfinished demand is never averaged in.
            'completed_trips':len(completed_loss),
            'completed_mean_time_loss_seconds':float(np.mean(completed_loss)) if completed_loss else None,
            'completed_p95_time_loss_seconds':float(np.percentile(completed_loss,95)) if completed_loss else None,
            'completed_max_time_loss_seconds':float(max(completed_loss)) if completed_loss else None,
            'unfinished_in_network':len(time_loss),
            'unfinished_mean_time_loss_seconds':float(np.mean(list(time_loss.values()))) if time_loss else 0.0,
            'unfinished_max_time_loss_seconds':float(max(time_loss.values())) if time_loss else 0.0,
            'not_yet_inserted':traci.simulation.getMinExpectedNumber()-traci.vehicle.getIDCount(),
            'legacy_wait_score':env.corridor_avg_wait(),
            'junction_wait_score':{j:float(np.mean(env.episode_waits[j])) for j in JUNCTION_IDS},
            'max_green_seconds':max_phase,'actions':actions_count,'phase_seconds':phases_count,
            'decision_reasons':reasons,'state_peak':state_peak.tolist(),'boarded':transit.boarded_total,'series':series,
            'sensing_profile':layer.sensing.profile.name if layer else ('simulator_full_lane' if agents else None),
            'communication':({'profile':layer.broker.profile.name,
                              **{k:v for k,v in layer.broker.stats.items() if k != 'wall_latency_ms'},
                              'wall_latency_ms_p50':float(np.percentile(layer.broker.stats['wall_latency_ms'],50)) if layer.broker.stats['wall_latency_ms'] else None,
                              'wall_latency_ms_p99':float(np.percentile(layer.broker.stats['wall_latency_ms'],99)) if layer.broker.stats['wall_latency_ms'] else None,
                              'fallback_decisions':dict(fallback_decisions),
                              'views':{j:v.summary(env._sim_step) for j,v in layer.views.items()},
                              'rejected_examples':{j:v.errors[:5] for j,v in layer.views.items()}}
                             if layer and layer.broker else None),
            'max_sensor_ms':runtime.max_sensor_ms,
            'wall_seconds':round(time.monotonic()-start,2)}
        if args.output:
            Path(args.output).parent.mkdir(parents=True,exist_ok=True)
            Path(args.output).write_text(json.dumps(report,indent=2))
        print(json.dumps({k:v for k,v in report.items() if k not in ('series','state_peak','phase_seconds')},indent=2))
        return report
    finally:
        traci.simulationStep = original_step
        env.close()

if __name__ == '__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--controller',choices=['dqn','fixed','expert','adaptive','pressure','coordinated'],default='dqn')
    p.add_argument('--sensing', choices=sorted(SENSING_PROFILES),
                   help='Local sensing for pressure/coordinated (default ideal: simulator full lanes)')
    p.add_argument('--comm-profile', choices=sorted(COMM_PROFILES),
                   help='Neighbour message transport for coordinated (default ideal: 1 s latency, no loss)')
    p.add_argument('--route',default='corridor_routes.rou.xml')
    p.add_argument('--duration',type=int,default=7200)
    p.add_argument('--seed',type=int,default=42)
    p.add_argument('--clearance',action=argparse.BooleanOptionalAction,default=True)
    p.add_argument('--transit',action=argparse.BooleanOptionalAction,default=True)
    p.add_argument('--stations')
    p.add_argument('--output')
    p.add_argument('--model-dir', help='Immutable candidate bundle or legacy shipped checkpoints')
    p.add_argument('--occupancy-feature', choices=['legacy','fullness'], help='Explicit ablation override; otherwise read the model manifest')
    p.add_argument('--graded-exit-capacity', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--clearance-mode', choices=CLEARANCE_MODES,
                   help=f'Pedestrian clearance guard (default {DEFAULT_CLEARANCE_MODE}); legacy_abrupt_red reproduces pre-25-Nov results')
    p.add_argument('--supervisor', choices=SUPERVISOR_MODES,
                   help=f'DQN supervisor revision for --controller adaptive (default {DEFAULT_SUPERVISOR})')
    p.add_argument('--leading-interval', type=float,
                   help=f'Leading pedestrian interval: turns wait this long after a conflicting WALK begins (default {DEFAULT_LEADING_INTERVAL_S})')
    p.add_argument('--box-clearance', type=float,
                   help=f'Hold a release up to this long while a conflicting vehicle is in the junction (default {DEFAULT_BOX_CLEARANCE_S})')
    p.add_argument('--box-timer', choices=BOX_TIMERS,
                   help=f'Box-clearance cap counting (default {DEFAULT_BOX_TIMER}); legacy_stale reproduces runtime_v3')
    p.add_argument('--box-hold', choices=BOX_HOLDS,
                   help=f'After the box cap (default {DEFAULT_BOX_HOLD}): clearing keeps a release waiting while a '
                        'vehicle still clearing is inside the junction, up to 12 s; geometric counts only vehicles '
                        'that have not yet cleared the conflict zone, and only left-over ones extend the hold')
    p.add_argument('--exit-tails', action=argparse.BooleanOptionalAction, default=None,
                   help=f'Count a vehicle whose front has left the junction but whose rear is still inside '
                        f'(default {DEFAULT_EXIT_TAILS})')
    p.add_argument('--protected-arrows', action=argparse.BooleanOptionalAction, default=None,
                   help=f'No WALK on the crossings a green left arrow turns over (default {DEFAULT_PROTECTED_ARROWS})')
    p.add_argument('--check-junction-collisions', action='store_true',
                   help='Also detect vehicle-pedestrian collisions in junctions (detection only)')
    run(p.parse_args())
