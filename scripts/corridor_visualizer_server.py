#!/usr/bin/env python3
from __future__ import annotations
"""
TrafIQ | Corridor WebSocket Visualizer Server
════════════════════════════════════════════════
Runs the 3-junction corridor SUMO simulation with multi-agent DQN
and broadcasts real-time state to a Godot 4 3D visualizer over WebSocket.

Architecture:
    SUMO <--TraCI--> This Server <--WebSocket--> Godot 4 Client

Three independent DQN agents control J0, J1, J2.
State/vehicle/pedestrian data for ALL junctions is broadcast every sim-second.

Usage:
    python scripts/corridor_visualizer_server.py                     # AI mode
    python scripts/corridor_visualizer_server.py --demo              # Random actions
    python scripts/corridor_visualizer_server.py --speed 2.0         # 2x speed
    python scripts/corridor_visualizer_server.py --port 9000         # Custom port
"""

import os
import sys
import csv
import json
import time
import asyncio
import argparse
import random
from pathlib import Path
import numpy as np


# ── SUMO / TraCI bootstrapping ──────────────────────────────────────────────

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "ai"))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from corridor_env import (
    _bootstrap_sumo, CorridorEnv,
    JUNCTIONS, JUNCTION_IDS, NEIGHBORS, CORRIDOR_LINKS,
    PHASE_NAMES, GREEN_PHASES,
    NS_THROUGH, NS_LEFT, NS_YELLOW, EW_THROUGH, EW_LEFT, EW_YELLOW,
    NS_ALL, EW_ALL,
    ACTION_HOLD, ACTION_TO_PHASE, ACTION_NAMES, ACTION_SIZE,
    ACTION_NS_THROUGH, ACTION_NS_LEFT,
    ACTION_EW_THROUGH, ACTION_EW_LEFT,
    STATE_SIZE, DECISION_INTERVAL, SIM_DURATION,
    MIN_GREEN_THROUGH, MIN_GREEN_LEFT, YELLOW_DURATION,
)

SUMO_HOME = _bootstrap_sumo()

try:
    import traci
    import traci.exceptions
except ImportError as e:
    print(f"[ERROR] Cannot import TraCI: {e}")
    sys.exit(1)


from trotro_service import TrotroService
from crossing_safety import CrossingSafety
from corridor_runtime import CorridorRuntime
from corridor_bundle import settings as policy_settings
from live_dashboard import register_endpoint, unregister_endpoint, TELEMETRY_SCHEMA
from pressure_controller import CoordinationLayer

_transit_service = None
_runtime = None
# Optional experimental controllers (--controller pressure|coordinated). The
# default remains the shipped supervised DQN; nothing changes unless selected.
_layer = None


def _control_snapshot(jid: str) -> dict:
    """Decision telemetry for one junction, from whichever controller is active."""
    if _layer is not None:
        decision = _layer.controller.decisions.get(jid, {})
        compact = {k: v for k, v in decision.items() if k != "movements"}
        return {**compact, "decision_time": decision.get("sample_time"),
                "sensing_profile": _layer.sensing.profile.name,
                "comm_profile": _layer.broker.profile.name if _layer.broker else None}
    return _runtime.snapshot(jid) if _runtime else {}
_stream_metadata = {}
_crossing_safety = CrossingSafety(traci, PROJECT_ROOT / "simulation" / "corridor.net.xml")

# ── Scenario / baseline resolution (for the UI's "vs fixed timer" badge) ─────

_SCENARIO_BY_ROUTE = {
    "corridor_routes.rou.xml":         "corridor_morning",
    "corridor_routes_evening.rou.xml": "corridor_evening",
    "corridor_routes_offpeak.rou.xml": "corridor_offpeak",
}
_BASELINES_CSV = PROJECT_ROOT / "data" / "corridor_baselines.csv"


def resolve_scenario(route: str | None) -> tuple[str, float]:
    """(scenario_label, fixed-timer baseline corridor wait) for a route file.

    The label comes from the route filename (default = the morning route the
    env falls back to); the baseline wait from data/corridor_baselines.csv.
    Returns baseline 0.0 when unknown — the UI hides the badge then.
    """
    fname = Path(route).name if route else "corridor_routes.rou.xml"
    label = _SCENARIO_BY_ROUTE.get(fname, fname)
    baseline = 0.0
    try:
        with open(_BASELINES_CSV) as f:
            for row in csv.DictReader(f):
                if row.get("label") == label:
                    baseline = float(row["corridor_avg_wait_s"])
                    break
    except (OSError, ValueError, KeyError):
        pass
    return label, baseline

import websockets
from dqn_agent import DQNAgent


# ── Outgoing edges per junction ─────────────────────────────────────────────

OUTGOING_EDGES = {
    "J0": ["ACH_J0toJ1", "ACH_J0toS", "AGG_J0toE", "GUG_J0toW"],
    "J1": ["ACH_J1toJ0", "ACH_J1toJ2", "ASD_J1toE", "RNG_J1toW"],
    "J2": ["ACH_J2toJ1", "ACH_J2toN", "NMA_J2toE", "TSN_J2toW"],
}

# All edges (incoming + outgoing) for vehicle collection
ALL_EDGES = set()
for jid in JUNCTION_IDS:
    cfg = JUNCTIONS[jid]
    ALL_EDGES.update(cfg.incoming_edges)
    ALL_EDGES.update(OUTGOING_EDGES[jid])


# ── Simulation modes ────────────────────────────────────────────────────────

class SimMode:
    AI       = "ai"
    MANUAL   = "manual"
    DEMO     = "demo"
    BASELINE = "baseline"


# ── Fixed-timer baseline controller ──────────────────────────────────────

class BaselineTimer:
    """Fixed-cycle 4-phase traffic light timer for one junction (no AI).

    Proper 4-phase cycle with protected left turns:
      1. NS_THROUGH (40s) — N/S straight + right, left blocked
      2. NS_LEFT    (15s) — N/S protected left turn
      3. EW_THROUGH (25s) — E/W straight + right, left blocked
      4. EW_LEFT    (10s) — E/W protected left turn
    Total cycle: 90s

    Yellow transitions are handled automatically by CorridorEnv when we
    request a phase switch — we just output the target action each step.
    """
    PHASES = [
        (ACTION_NS_THROUGH, 40),
        (ACTION_NS_LEFT,    15),
        (ACTION_EW_THROUGH, 25),
        (ACTION_EW_LEFT,    10),
    ]
    CYCLE = sum(dur for _, dur in PHASES)  # 90s

    def __init__(self, offset: float = 0.0):
        self.offset = offset

    def get_action(self, sim_step: int) -> int:
        """Return proper 4-phase action based on cycle position."""
        adjusted = sim_step - self.offset
        if adjusted < 0:
            return ACTION_NS_THROUGH  # Default to NS through during offset
        cycle_pos = adjusted % self.CYCLE
        elapsed = 0
        for action, duration in self.PHASES:
            elapsed += duration
            if cycle_pos < elapsed:
                return action
        return self.PHASES[0][0]


# ── Global state ─────────────────────────────────────────────────────────────

connected_clients: set = set()
pending_override: dict | None = None
# Runtime control mode — can be switched mid-simulation via WebSocket
active_control_mode: str | None = None   # Set in simulation_loop; None = use startup mode
pending_mode_switch: str | None = None   # Queued by ws_handler, consumed by sim loop


# ── WebSocket handler ────────────────────────────────────────────────────────

async def ws_handler(websocket):
    """Handle a single WebSocket client connection."""
    global pending_override, pending_mode_switch, active_control_mode

    connected_clients.add(websocket)
    client_count = len(connected_clients)
    print(f"[WS] Client connected ({client_count} total)")

    # Send current control mode to newly connected client
    if active_control_mode:
        try:
            await websocket.send(json.dumps({
                "type": "mode_changed",
                "control_mode": active_control_mode,
            }))
        except Exception:
            pass

    try:
        async for message in websocket:
            try:
                data = json.loads(message)
                action = data.get("action", "")

                if action == "force_green":
                    approach = data.get("approach", "").lower()
                    junction = data.get("junction", "J0")
                    approach_to_phase = {
                        "north": NS_THROUGH,
                        "south": NS_THROUGH,
                        "east":  EW_THROUGH,
                        "west":  EW_THROUGH,
                    }
                    if approach in approach_to_phase:
                        pending_override = {
                            "junction": junction,
                            "target_phase": approach_to_phase[approach],
                            "approach": approach,
                        }
                        print(f"[WS] Override: {junction} force green for {approach}")
                    else:
                        print(f"[WS] Unknown approach: {approach}")

                elif action == "switch_mode":
                    target_mode = data.get("mode", "").lower()
                    if target_mode in (SimMode.AI, SimMode.BASELINE):
                        pending_mode_switch = target_mode
                        print(f"[WS] Mode switch requested: {target_mode.upper()}")
                    else:
                        print(f"[WS] Unknown mode: {target_mode}")

            except json.JSONDecodeError:
                print("[WS] Received invalid JSON, ignoring")

    except websockets.ConnectionClosed:
        pass
    finally:
        connected_clients.discard(websocket)
        remaining = len(connected_clients)
        print(f"[WS] Client disconnected ({remaining} remaining)")


async def broadcast(packet: dict):
    """Send a JSON packet to all connected WebSocket clients."""
    if not connected_clients:
        return
    message = json.dumps({**_stream_metadata, "control_mode": active_control_mode, **packet})
    websockets.broadcast(connected_clients, message)


# ── Vehicle data collection (all junctions) ─────────────────────────────────

def _collect_vehicle_data() -> list[dict]:
    """
    Collect position, speed, angle, and type for every vehicle
    across all 3 junctions (incoming, outgoing, and internal edges).
    """
    vehicles: list[dict] = []
    seen: set[str] = set()

    # Scan all incoming + outgoing edges
    for edge in ALL_EDGES:
        try:
            for vid in traci.edge.getLastStepVehicleIDs(edge):
                if vid in seen:
                    continue
                seen.add(vid)
                x, y = traci.vehicle.getPosition(vid)
                vehicles.append({
                    "id":    vid,
                    "x":     round(x, 2),
                    "y":     round(y, 2),
                    "speed": round(traci.vehicle.getSpeed(vid), 2),
                    "angle": round(traci.vehicle.getAngle(vid), 1),
                    "type":  traci.vehicle.getTypeID(vid),
                    "lane": traci.vehicle.getLaneID(vid),
                    "lane_position": traci.vehicle.getLanePosition(vid),
                    "edge":  edge,
                })
        except traci.exceptions.TraCIException:
            pass

    # Also capture vehicles traversing junction internals (:J0_*, :J1_*, :J2_*)
    try:
        for vid in traci.vehicle.getIDList():
            if vid in seen:
                continue
            road = traci.vehicle.getRoadID(vid)
            if any(road.startswith(f":{jid}") for jid in JUNCTION_IDS) or (_transit_service is not None and vid in _transit_service.assignments):
                seen.add(vid)
                x, y = traci.vehicle.getPosition(vid)
                vehicles.append({
                    "id":    vid,
                    "x":     round(x, 2),
                    "y":     round(y, 2),
                    "speed": round(traci.vehicle.getSpeed(vid), 2),
                    "angle": round(traci.vehicle.getAngle(vid), 1),
                    "type":  traci.vehicle.getTypeID(vid),
                    "lane": traci.vehicle.getLaneID(vid),
                    "lane_position": traci.vehicle.getLanePosition(vid),
                    "edge":  road,
                })
    except traci.exceptions.TraCIException:
        pass

    if _transit_service is not None:
        for vehicle in vehicles:
            vehicle.update(_transit_service.vehicle_state(vehicle["id"]))

    for vehicle in vehicles:
        vehicle.update(_crossing_safety.vehicle_geometry(vehicle))
    return vehicles


# ── Pedestrian data collection (all junctions) ──────────────────────────────

def _collect_pedestrian_data() -> list[dict]:
    """Collect pedestrian positions across the entire corridor."""
    pedestrians: list[dict] = []
    try:
        for pid in traci.person.getIDList():
            if pid.startswith("station:"):
                continue
            x, y = traci.person.getPosition(pid)
            # Include pedestrians near any of the 3 junctions
            # J0 is at (0,0), J1 at (0,300), J2 at (0,600) in SUMO coords
            # offset by SUMO center (1500,1500)
            # So J0=(1500,1500), J1=(1500,1800), J2=(1500,2100)
            # Include if within ~200m of corridor axis (1300 < x < 1700)
            # and within corridor Y range (0 < y < 3600)
            if 1300 < x < 1700 and 0 < y < 3600:
                pedestrians.append({
                    "id":    pid,
                    "x":     round(x, 2),
                    "y":     round(y, 2),
                    "speed": round(traci.person.getSpeed(pid), 2),
                    "angle": round(traci.person.getAngle(pid), 1),
                    "edge":  traci.person.getRoadID(pid),
                })
    except traci.exceptions.TraCIException:
        pass
    for pedestrian in pedestrians:
        pedestrian.update(_crossing_safety.pedestrian_geometry(pedestrian))
    return pedestrians


# ── Per-junction state packet builder ────────────────────────────────────────

def _build_junction_packet(env: CorridorEnv, jid: str, action: int,
                            reward: float) -> dict:
    """Build the state sub-packet for one junction."""
    cfg = JUNCTIONS[jid]
    js  = env._jstate[jid]

    edge_metrics = env._collect_edge_metrics(jid)
    lane_m = env._collect_lane_metrics(jid)

    # Per-approach names (N, E, S, W)
    approach_names = ["north", "east", "south", "west"]

    # Queues and waits per approach
    queues = {}
    wait_times = {}
    for i, edge in enumerate(cfg.incoming_edges):
        name = approach_names[i]
        queues[name]     = edge_metrics[edge]["queue"]
        wait_times[name] = round(traci.edge.getWaitingTime(edge) / max(traci.edge.getLastStepVehicleNumber(edge), 1), 1)

    # Per-lane sensor data
    lane_data = {}
    for lid in cfg.incoming_lanes:
        lm = lane_m[lid]
        lane_data[lid] = {
            "queue": int(lm["queue"]),
            "speed": round(lm["speed"], 2),
            "wait":  round(lm["wait"], 1),
        }

    # Crossing signals based on current phase
    sig = cfg.phase_signals.get(js.phase, "r" * 30)
    sig_len = len(sig)
    # Last 4 chars are crossings: c0, c1, c2, c3
    # c0=N crossing, c1=E crossing, c2=S crossing, c3=W crossing
    crossing_green = {
        "north": sig[sig_len - 4] in "Gg" if sig_len >= 4 else False,
        "east":  sig[sig_len - 3] in "Gg" if sig_len >= 3 else False,
        "south": sig[sig_len - 2] in "Gg" if sig_len >= 2 else False,
        "west":  sig[sig_len - 1] in "Gg" if sig_len >= 1 else False,
    }

    avg_wait = _runtime.current_wait.get(jid, {}).get("mean_seconds", 0.0) if _runtime else 0.0

    return {
        "junction_id": jid,
        "phase": js.phase,
        "phase_name": PHASE_NAMES.get(js.phase, "UNKNOWN"),
        "phase_timer": js.phase_timer,
        "in_yellow": js.in_yellow,
        "queues": queues,
        "wait_times": wait_times,
        "avg_wait": round(avg_wait, 1),
        "ai_decision": ACTION_NAMES[action] if action < len(ACTION_NAMES) else "UNKNOWN",
        "reward": round(reward, 1),
        "lane_data": lane_data,
        **(_runtime.junction_traffic(jid) if _runtime else {}),
        "crossing_green": crossing_green,
        **_crossing_safety.snapshot(jid),
        "control": _control_snapshot(jid) if _runtime and active_control_mode == SimMode.AI else {"kind": active_control_mode},
    }


# ── Warm-up ─────────────────────────────────────────────────────────────────

# The scene draws only ~400 m of each 0.9–1.5 km approach (the visualizer's
# CorridorGeometry.VIEW), and SUMO inserts every car at the far end. A fresh run
# therefore opens on empty roads: nothing reaches the drawn window for ~55 s or a
# stop line for ~77 s, and the 30 km/h cross streets take ~3 min to fill. Each
# live run plays this stretch unpaced and unbroadcast under the same control, so
# the picture opens on traffic already arriving from the road ends. The network,
# the demand and the agents' full-lane inputs are untouched.
WARMUP_SECONDS = 300


async def _warm_up(env, states, agents, baseline_timers, seconds):
    """Advance a fresh run by `seconds` sim-seconds under the active control, unseen."""
    end = env._sim_step + seconds
    while env._sim_step < end:
        actions = {}
        layer_actions = _layer.decide(env._sim_step) if (_layer and active_control_mode == SimMode.AI) else None
        for jid in JUNCTION_IDS:
            if layer_actions is not None:
                actions[jid] = layer_actions[jid]
            elif active_control_mode == SimMode.AI and agents[jid] is not None:
                actions[jid] = agents[jid].select_action(_runtime.policy_state(states[jid]))
            elif active_control_mode == SimMode.BASELINE:
                actions[jid] = baseline_timers[jid].get_action(env._sim_step)
            elif active_control_mode == SimMode.DEMO:
                actions[jid] = 0 if random.random() < 0.6 else random.randint(1, 4)
            else:
                actions[jid] = ACTION_HOLD
        if active_control_mode == SimMode.AI and _layer is None:
            actions = _runtime.select_actions(actions)
        env.apply_actions(actions)
        arrived = 0
        for _ in range(DECISION_INTERVAL):
            arrived += env.advance_one_second()
            if traci.simulation.getMinExpectedNumber() == 0:
                break
        states, _, done, _ = env.finish_decision(actions, arrived)
        if done:
            break
        await asyncio.sleep(0)  # keep the socket server answering while it runs
    return states


# ── Simulation loop ─────────────────────────────────────────────────────────

async def simulation_loop(mode: str, model_dir: Path, speed: float,
                          route: str | None = None, transit_enabled: bool = True,
                          warmup: int = WARMUP_SECONDS, controller: str = "dqn",
                          sensing: str = "ideal", comm: str = "ideal", leading_interval: float = 0.0,
                          box_hold: str | None = None, protected_arrows: bool | None = None,
                          exit_tails: bool | None = None):
    """
    Main simulation loop: run corridor SUMO, make decisions, broadcast state.

    Uses CorridorEnv for SUMO management. After each step, we broadcast
    per-junction state + vehicle positions to all connected Godot clients.

    Supports runtime switching between AI and BASELINE modes via WebSocket.
    """
    global pending_override, active_control_mode, pending_mode_switch

    # ── Load agents ──────────────────────────────────────────────────────
    agents: dict[str, DQNAgent | None] = {jid: None for jid in JUNCTION_IDS}

    all_loaded = True
    try:
        policy_config = policy_settings(model_dir)
    except (OSError, ValueError, KeyError, TypeError) as error:
        all_loaded = False
        policy_config = {'occupancy_feature':'legacy', 'graded_exit_capacity':False}
        print(f"[WARN] Policy contract rejected: {error}")
    for jid in JUNCTION_IDS:
        model_path = model_dir / f"best_{jid}.pth"
        try:
            if not model_path.is_file():
                raise FileNotFoundError(model_path)
            agent = DQNAgent(state_size=STATE_SIZE, action_size=ACTION_SIZE, device="cpu")
            agent.load(str(model_path))
            agent.set_eval_mode()
            agents[jid] = agent
            print(f"[SIM] {jid}: Loaded model {model_path.name}")
        except (OSError, RuntimeError, KeyError, ValueError) as error:
            all_loaded = False
            print(f"[WARN] {jid}: AI unavailable: {error}")
    if controller != "dqn":
        all_loaded = True   # the pressure controllers need no trained models
    if mode == SimMode.AI and not all_loaded:
        print("[WARN] AI unavailable — using the fixed-timer baseline")
        mode = SimMode.BASELINE
    print(f"[SIM] Starting {mode.upper()} control")

    # Baseline timers (always created — used when switching to baseline at runtime)
    # Green-wave offset ~22s for 300m spacing at 50 km/h
    baseline_offset = 22.0
    baseline_timers: dict[str, BaselineTimer] = {
        "J0": BaselineTimer(offset=0.0),
        "J1": BaselineTimer(offset=baseline_offset),
        "J2": BaselineTimer(offset=baseline_offset * 2),
    }

    # Set the active control mode (can be changed at runtime via WebSocket)
    active_control_mode = mode

    # ── Initialise SUMO environment ──────────────────────────────────────
    env = CorridorEnv(gui=False, verbose=False, route_file=route,
                      occupancy_feature=policy_config['occupancy_feature'])
    scenario_label, _historical_baseline_wait = resolve_scenario(route)
    baseline_wait = 0.0
    run_count = 0

    try:
        while True:
            seed = 42 + run_count * 137
            states = env.reset(seed=seed)
            global _transit_service, _crossing_safety, _runtime, _layer
            _runtime = CorridorRuntime(env, transit_enabled=transit_enabled,
                                       graded_exit_capacity=policy_config['graded_exit_capacity'],
                                       supervise=controller == "dqn", leading_interval_s=leading_interval,
                                       box_hold=box_hold, protected_arrows=protected_arrows, exit_tails=exit_tails)
            _transit_service = _runtime.transit
            _crossing_safety = _runtime.clearance
            run_count += 1
            _stream_metadata.update(run=run_count, seed=seed, controller=controller,
                                    run_id=f"{_stream_metadata.get('session_id', 'local')}:{run_count}")
            _layer = None
            if controller != "dqn":
                _layer = CoordinationLayer(env, JUNCTIONS, coordinated=controller == "coordinated",
                                           sensing=sensing, comm=comm, seed=seed,
                                           session=_stream_metadata["run_id"],
                                           clearance=_runtime.clearance, transit=_runtime.transit)
                _runtime.tick_hooks.append(lambda: _layer.tick(traci, traci.simulation.getTime()))
                _layer.tick(traci, traci.simulation.getTime())
            print(f"\n[SIM] Run #{run_count} started (seed={seed})")
            if warmup > 0:
                # Clients keep the last picture until the filled run is ready.
                started = time.time()
                states = await _warm_up(env, states, agents, baseline_timers, warmup)
                print(f"[SIM] Warm-up: first {env._sim_step}s run unseen "
                      f"in {time.time() - started:.1f}s")

            await broadcast({
                "type": "sim_restart",
                "run": run_count,
                "seed": seed,
                "mode": "corridor",
                "junctions": JUNCTION_IDS,
            })

            done = False
            step_count = 0

            # Track per-step actions/rewards for broadcast
            last_actions = {jid: ACTION_HOLD for jid in JUNCTION_IDS}
            last_rewards = {jid: 0.0 for jid in JUNCTION_IDS}

            while not done:
                decision_start = time.time()

                # ── Check for runtime mode switch ─────────────────────────
                if pending_mode_switch is not None:
                    new_mode = pending_mode_switch
                    pending_mode_switch = None
                    if new_mode == SimMode.AI and not all_loaded:
                        print("[WARN] Cannot enter AI mode: compatible trained models are missing")
                        await broadcast({"type":"mode_changed", "control_mode":active_control_mode,
                                         "message":"AI unavailable: compatible trained models are missing"})
                        new_mode = active_control_mode
                    if new_mode != active_control_mode:
                        active_control_mode = new_mode
                        print(f"[SIM] Control mode switched to: "
                              f"{active_control_mode.upper()}")
                        # Broadcast mode change to all clients
                        await broadcast({
                            "type": "mode_changed",
                            "control_mode": active_control_mode,
                        })

                # ── Determine actions ──────────────────────────────────────
                actions = {}
                manual_junctions = set()
                layer_actions = (_layer.decide(env._sim_step)
                                 if _layer is not None and active_control_mode == SimMode.AI else None)

                for jid in JUNCTION_IDS:
                    if (pending_override is not None
                            and pending_override.get("junction") == jid):
                        override = pending_override
                        pending_override = None
                        target = override["target_phase"]
                        action = ACTION_HOLD
                        for act_idx, phase in ACTION_TO_PHASE.items():
                            if phase == target:
                                action = act_idx
                                break
                        actions[jid] = action
                        manual_junctions.add(jid)
                        print(f"[SIM] {jid} override: {override['approach']} "
                              f"-> {ACTION_NAMES[action]}")
                    elif layer_actions is not None:
                        actions[jid] = layer_actions[jid]
                    elif active_control_mode == SimMode.AI and agents[jid] is not None:
                        # Protected-left action space — no sanitizing needed.
                        actions[jid] = agents[jid].select_action(_runtime.policy_state(states[jid]))
                    elif active_control_mode == SimMode.BASELINE:
                        actions[jid] = baseline_timers[jid].get_action(
                            env._sim_step)
                    elif active_control_mode == SimMode.DEMO:
                        # Random over the 4 protected phase actions.
                        actions[jid] = (0 if random.random() < 0.6
                                        else random.randint(1, 4))
                    else:
                        actions[jid] = ACTION_HOLD

                if active_control_mode == SimMode.AI and _layer is None:
                    actions = _runtime.select_actions(actions, locked=manual_junctions)
                elif _layer is not None:
                    for jid in manual_junctions:
                        _layer.controller.decisions[jid]["reason"] = "manual_override"
                        _layer.controller.decisions[jid]["applied_action"] = actions[jid]
                env.apply_actions(actions)

                # ── Step SUMO one second at a time, broadcasting ───────────
                block_arrived = 0
                sub_step_done = False

                for sub in range(DECISION_INTERVAL):
                    sub_start = time.time()

                    block_arrived += env.advance_one_second()

                    # Broadcast vehicle + pedestrian positions every sim-second
                    vehicle_data = _collect_vehicle_data()
                    ped_data = _collect_pedestrian_data()
                    await broadcast({
                        "type": "vehicle_update",
                        "junctions": {jid: {
                            "junction_id": jid,
                            "phase": env._jstate[jid].phase,
                            "phase_name": PHASE_NAMES.get(env._jstate[jid].phase, "UNKNOWN"),
                            "phase_timer": env._jstate[jid].phase_timer,
                            "in_yellow": env._jstate[jid].in_yellow,
                            **_runtime.junction_traffic(jid),
                            **_crossing_safety.snapshot(jid),
                            "control": _control_snapshot(jid) if active_control_mode == SimMode.AI else {"kind": active_control_mode},
                        } for jid in JUNCTION_IDS},
                        "transit": _transit_service.snapshot(),
                        "traffic_metrics": _runtime.traffic_metrics(env.total_arrived + block_arrived),
                        "vehicles_completed": env.total_arrived + block_arrived,
                        "scenario": scenario_label,
                        "vehicles": vehicle_data,
                        "pedestrians": ped_data,
                        "sim_time": env._sim_step,
                        "mode": "corridor",
                    })

                    if traci.simulation.getMinExpectedNumber() == 0:
                        sub_step_done = True
                        break

                    # Pacing: 1 sim-second of real time divided by speed
                    sub_elapsed = time.time() - sub_start
                    sub_sleep = max(0.005, (1.0 / speed) - sub_elapsed)
                    await asyncio.sleep(sub_sleep)

                next_states, last_rewards, done, _ = env.finish_decision(actions, block_arrived)
                last_actions = actions
                done = done or sub_step_done

                # ── Build and broadcast full state packet ──────────────────
                junction_states = {}
                for jid in JUNCTION_IDS:
                    junction_states[jid] = _build_junction_packet(
                        env, jid, last_actions[jid], last_rewards[jid]
                    )

                corridor_avg_wait = _runtime.traffic_metrics()["current_mean_wait_seconds"]
                corridor_total_reward = env.corridor_total_reward()

                packet = {
                    "type": "state_update",
                    "transit": _transit_service.snapshot(),
                    "traffic_metrics": _runtime.traffic_metrics(),
                    "mode": "corridor",
                    "control_mode": active_control_mode,

                    # Global timing
                    "step": env._sim_step,
                    "sim_time": env._sim_step,

                    # Per-junction state
                    "junctions": junction_states,

                    # Also broadcast J0 state at top level for backwards compat
                    "phase": env._jstate["J0"].phase,
                    "phase_name": PHASE_NAMES.get(env._jstate["J0"].phase, "UNKNOWN"),
                    "phase_timer": env._jstate["J0"].phase_timer,
                    "in_yellow": env._jstate["J0"].in_yellow,

                    # Corridor aggregate stats
                    "vehicles_completed": env.total_arrived,
                    "corridor_avg_wait": round(corridor_avg_wait, 1),
                    "avg_wait": round(corridor_avg_wait, 1),
                    "total_reward": round(corridor_total_reward, 1),

                    # Scenario + its fixed-timer baseline (UI "vs timer" badge)
                    "scenario": scenario_label,
                    "baseline_wait": 0.0 if transit_enabled else baseline_wait,

                    # Per-vehicle positions (all junctions)
                    "vehicles": _collect_vehicle_data(),

                    # Pedestrians (all junctions)
                    "pedestrians": _collect_pedestrian_data(),

                    # J0 mirrored at the top level for flat readers (AudioManager reads queues)
                    "queues": junction_states["J0"]["queues"],
                    "wait_times": junction_states["J0"]["wait_times"],
                    "ai_decision": junction_states["J0"]["ai_decision"],
                    "reward": junction_states["J0"]["reward"],
                    "crossing_green": junction_states["J0"]["crossing_green"],
                    "lane_data": junction_states["J0"]["lane_data"],

                    "done": done,
                }

                await broadcast(packet)
                states = next_states
                step_count += 1

            # ── Simulation complete ──────────────────────────────────────
            print(f"[SIM] Run #{run_count} complete -- "
                  f"{env.total_arrived} vehicles, "
                  f"mean stopped vehicles {_runtime.traffic_metrics()['mean_stopped_vehicles']:.1f}")

            await broadcast({
                "type": "sim_complete",
                "mode": "corridor",
                "sim_time": env._sim_step,
                "traffic_metrics": _runtime.traffic_metrics(),
                "vehicles_completed": env.total_arrived,
                "total_arrived": env.total_arrived,
                "corridor_avg_wait": round(_runtime.traffic_metrics()["current_mean_wait_seconds"], 1),
                "avg_wait": round(_runtime.traffic_metrics()["current_mean_wait_seconds"], 1),
                "total_reward": round(env.corridor_total_reward(), 1),
            })

            print("[SIM] Restarting in 5 seconds...")
            await asyncio.sleep(5.0)

    except asyncio.CancelledError:
        print("\n[SIM] Simulation cancelled")
    except KeyboardInterrupt:
        print("\n[SIM] Interrupted by user")
    finally:
        env.close()
        print("[SIM] SUMO connection closed")


# ── Main entry point ─────────────────────────────────────────────────────────

async def main(args):
    """Start WebSocket server and corridor simulation loop concurrently."""
    if args.baseline:
        mode = SimMode.BASELINE
    elif args.demo:
        mode = SimMode.DEMO
    elif args.manual:
        mode = SimMode.MANUAL
    else:
        mode = SimMode.AI

    model_dir = Path(args.model_dir)
    scenario_label, baseline_wait = resolve_scenario(args.route)

    print()
    print("=" * 62)
    print("  TrafIQ  |  Corridor 3D Visualizer Server")
    print("=" * 62)
    print(f"  Mode       : {mode.upper()}")
    print(f"  Scenario   : {scenario_label} (historical wait score "
          f"{baseline_wait:.1f}; not a live comparison)" if baseline_wait > 0 else
          f"  Scenario   : {scenario_label} (no baseline recorded)")
    print(f"  Junctions  : {', '.join(JUNCTION_IDS)}")
    print(f"  Model dir  : {model_dir}")
    print(f"  Speed      : {args.speed}x")
    print(f"  Warm-up    : {args.warmup}s per run, unseen")
    print(f"  WebSocket  : ws://localhost:{args.port}")
    print(f"  Sim length : {SIM_DURATION}s ({SIM_DURATION/3600:.1f} hours)")
    print("=" * 62)
    print()
    print("  Waiting for Godot clients to connect...")
    print("  Open the Godot project in visualizer/ and press F5.")
    print()

    async with websockets.serve(ws_handler, "localhost", args.port):
        endpoint = register_endpoint(args.port, "corridor")
        _stream_metadata.update(session_id=endpoint["session_id"], telemetry_schema=TELEMETRY_SCHEMA,
                                source="SUMO / TraCI", simulation_speed=args.speed)
        try:
            await simulation_loop(mode, model_dir, args.speed, args.route, not args.no_transit,
                                  max(args.warmup, 0), args.controller, args.sensing, args.comm_profile,
                                  max(args.leading_interval, 0.0), args.box_hold, args.protected_arrows,
                                  args.exit_tails)
        finally:
            unregister_endpoint(endpoint)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="TrafIQ Corridor WebSocket Visualizer Server -- "
                    "bridges SUMO corridor + multi-agent DQN to Godot 4 client"
    )
    parser.add_argument(
        "--model-dir", type=str,
        default=str(PROJECT_ROOT / "ai" / "checkpoints" / "corridor"),
        help="Directory with corridor DQN models (default: ai/checkpoints/corridor/)"
    )
    parser.add_argument(
        "--manual", action="store_true",
        help="Manual override mode"
    )
    parser.add_argument(
        "--demo", action="store_true",
        help="Demo mode -- random actions, no trained model needed"
    )
    parser.add_argument(
        "--baseline", action="store_true",
        help="Fixed-timer baseline with protected turns and 22-second junction offsets"
    )
    parser.add_argument(
        "--speed", type=float, default=1.0,
        help="Simulation speed multiplier (default: 1.0 = real-time)"
    )
    parser.add_argument(
        "--port", type=int, default=8765,
        help="WebSocket server port (default: 8765)"
    )
    parser.add_argument(
        "--route", type=str, default=None,
        help="Scenario route file (default: the morning route; e.g. "
             "simulation/corridor_routes_evening.rou.xml)"
    )

    parser.add_argument("--no-transit", action="store_true", help="Disable visualizer trotro stops and riders for benchmark-equivalent demand")
    parser.add_argument("--controller", choices=["dqn", "pressure", "coordinated"], default="dqn",
                        help="AI-mode controller: shipped supervised DQN (default) or the experimental "
                             "capacity-aware pressure controller, without or with neighbour messages")
    parser.add_argument("--sensing", choices=["ideal", "tsh1_200m", "tsh1_degraded"], default="ideal",
                        help="Local sensing profile for --controller pressure|coordinated")
    parser.add_argument("--comm-profile", choices=["ideal", "delayed", "lossy", "outage"], default="ideal",
                        help="Neighbour message transport for --controller coordinated")
    parser.add_argument("--leading-interval", type=float, default=0.0,
                        help="Experimental leading pedestrian interval in seconds (default 0 = off)")
    parser.add_argument("--box-hold", choices=["cap", "clearing", "geometric"], default=None,
                        help="Experimental: 'clearing' keeps a release waiting while a vehicle still clearing "
                             "is inside the junction (default cap)")
    parser.add_argument("--protected-arrows", action=argparse.BooleanOptionalAction, default=None,
                        help="Experimental: no WALK on the crossings a green left arrow turns over (default off)")
    parser.add_argument("--exit-tails", action=argparse.BooleanOptionalAction, default=None,
                        help="Experimental: also count vehicles whose front has left the junction but whose rear "
                             "is still inside (default off)")
    parser.add_argument(
        "--warmup", type=int, default=WARMUP_SECONDS,
        help=f"Sim-seconds each run plays unseen before streaming, so traffic has "
             f"reached the drawn roads (default: {WARMUP_SECONDS}; 0 = off)"
    )

    args = parser.parse_args()
    try:
        asyncio.run(main(args))
    except KeyboardInterrupt:
        print("\n[SERVER] Stopped.")
