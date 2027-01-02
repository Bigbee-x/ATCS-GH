#!/usr/bin/env python3
"""Visual-independence and decision-replay regression (traffic-observation contract).

A. Replay: record the ordered semantic inputs of a run (observations, delivered
   neighbour messages, simulation time, the junction's own signal state) for
   the shipped supervised DQN and the coordinated pressure controller, then
   replay them through fresh controller objects with no SUMO and no Godot.
   Actions, reasons and score breakdowns must be identical.
B. Restyle: the control path never reads presentation files. A copy of the
   control tree with a deliberately restyled Godot script yields exactly the
   same traffic outcome, and the benchmark cache excludes presentation files.
C. Live path: the real socket-TraCI visualizer server, run at two playback
   speeds with a fast and a deliberately slow WebSocket client, produces the
   same per-second decisions and signal states (render rate and stream timing
   cannot change policy cadence).

    .venv/bin/python3 scripts/validate_visual_independence.py [--skip-live]
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ai"), str(ROOT / "scripts")]
os.environ.setdefault("LIBSUMO_AS_TRACI", "quiet")
DURATION = 1200
SKIP_LIVE = False


class FakeEnv:
    """Only the junction state a controller is allowed to read about itself."""
    def __init__(self, states):
        from corridor_env import JunctionState
        self._jstate = {}
        for jid, s in states.items():
            js = JunctionState()
            js.phase, js.phase_timer, js.in_yellow = s["phase"], s["timer"], s["in_yellow"]
            js.yellow_countdown, js.next_green = s["yellow_countdown"], s["next_green"]
            self._jstate[jid] = js

    def _can_switch(self, jid):
        from corridor_env import GREEN_PHASES, NS_LEFT, EW_LEFT, MIN_GREEN_LEFT, MIN_GREEN_THROUGH
        js = self._jstate[jid]
        if js.in_yellow or js.phase not in GREEN_PHASES:
            return False
        return js.phase_timer >= (MIN_GREEN_LEFT if js.phase in (NS_LEFT, EW_LEFT) else MIN_GREEN_THROUGH)


def junction_states(env):
    return {j: {"phase": s.phase, "timer": s.phase_timer, "in_yellow": s.in_yellow,
                "yellow_countdown": s.yellow_countdown, "next_green": s.next_green} for j, s in env._jstate.items()}


def record_shipped():
    from corridor_env import CorridorEnv, JUNCTION_IDS, STATE_SIZE, ACTION_SIZE
    from corridor_runtime import CorridorRuntime
    from dqn_agent import DQNAgent
    import torch
    torch.set_num_threads(1)
    agents = {}
    for jid in JUNCTION_IDS:
        agents[jid] = DQNAgent(STATE_SIZE, ACTION_SIZE, device="cpu")
        agents[jid].load(ROOT / f"ai/checkpoints/corridor/best_{jid}.pth")
        agents[jid].set_eval_mode()
    env = CorridorEnv(route_file=str(ROOT / "simulation/corridor_routes_evening.rou.xml"))
    states = env.reset(seed=20261121)
    runtime = CorridorRuntime(env)
    log = []
    try:
        while env._sim_step < DURATION:
            policy = {j: runtime.policy_state(states[j]) for j in JUNCTION_IDS}
            jstate = junction_states(env)
            proposals = {j: agents[j].greedy_action(policy[j]) for j in JUNCTION_IDS}
            actions = runtime.select_actions(proposals)
            log.append({"policy_states": {j: policy[j].tolist() for j in JUNCTION_IDS}, "junctions": jstate,
                        "observations": copy.deepcopy(runtime.controller.observations),
                        "time": runtime.controller.time, "proposals": proposals, "actions": actions,
                        "decisions": copy.deepcopy(runtime.controller.decisions)})
            states, _, done, _ = env.step(actions)
            if done:
                break
    finally:
        env.close()
    return log


def replay_shipped(log):
    import numpy as np
    from corridor_env import JUNCTION_IDS, STATE_SIZE, ACTION_SIZE
    from corridor_controller import CorridorController
    from dqn_agent import DQNAgent
    agents = {}
    for jid in JUNCTION_IDS:
        agents[jid] = DQNAgent(STATE_SIZE, ACTION_SIZE, device="cpu")
        agents[jid].load(ROOT / f"ai/checkpoints/corridor/best_{jid}.pth")
        agents[jid].set_eval_mode()
    mismatches = 0
    for step in log:
        env = FakeEnv(step["junctions"])
        controller = CorridorController(env, None, api=object())
        controller.observations, controller.time = step["observations"], step["time"]
        controller.observe = lambda: controller.observations
        proposals = {j: agents[j].greedy_action(np.asarray(step["policy_states"][j], dtype=np.float32))
                     for j in JUNCTION_IDS}
        actions = controller.decide(proposals)
        mismatches += (proposals != step["proposals"] or actions != step["actions"]
                       or json.loads(json.dumps(controller.decisions)) != json.loads(json.dumps(step["decisions"])))
    return mismatches


def record_coordinated():
    from corridor_env import CorridorEnv, JUNCTIONS
    from corridor_runtime import CorridorRuntime
    import pressure_controller as pc
    import traci
    env = CorridorEnv(route_file=str(ROOT / "simulation/corridor_routes.rou.xml"))
    env.reset(seed=1385971971)
    runtime = CorridorRuntime(env, supervise=False)
    layer = pc.CoordinationLayer(env, JUNCTIONS, coordinated=True, sensing="tsh1_200m", comm="lossy", seed=5,
                                 session="replay", clearance=runtime.clearance, transit=runtime.transit)
    ticks = {}
    real_deliver = layer.broker.deliver

    def deliver(receiver, now):
        out = real_deliver(receiver, now)
        ticks.setdefault(now, {"delivered": {}})["delivered"][receiver] = copy.deepcopy(out)
        return out
    layer.broker.deliver = deliver

    def tick():
        now = traci.simulation.getTime()
        layer.tick(traci, now)
        ticks.setdefault(now, {"delivered": {}})["observations"] = copy.deepcopy(layer.sensing.observations)
    runtime.tick_hooks.append(tick)
    tick()
    decisions = []
    try:
        while env._sim_step < DURATION:
            now = traci.simulation.getTime()
            jstate = junction_states(env)
            actions = layer.decide(now)
            decisions.append({"time": now, "junctions": jstate, "actions": actions,
                              "decisions": copy.deepcopy(layer.controller.decisions)})
            _, _, done, _ = env.step(actions)
            if done:
                break
    finally:
        env.close()
    return ticks, decisions


def replay_coordinated(ticks, decisions):
    from corridor_env import JUNCTIONS
    import pressure_controller as pc
    from neighbour_messages import NeighbourView, network_digest
    from corridor_sensing import CorridorTopology
    topology = CorridorTopology()
    views = {j: NeighbourView(j, network_digest()) for j in JUNCTIONS}
    by_time = {d["time"]: d for d in decisions}
    mismatches, compared = 0, 0
    for now in sorted(ticks):
        for jid, messages in ticks[now]["delivered"].items():
            views[jid].accept(messages, now)
        if now in by_time:
            step = by_time[now]
            controller = pc.PressureController(FakeEnv(step["junctions"]), JUNCTIONS, topology, coordinated=True)
            actions = controller.decide(ticks[now]["observations"], views, now)
            compared += 1
            mismatches += (actions != step["actions"] or json.loads(json.dumps(controller.decisions))
                           != json.loads(json.dumps(step["decisions"])))
    return mismatches, compared


class Replay(unittest.TestCase):
    def test_shipped_supervised_dqn_replays_exactly(self):
        log = record_shipped()
        self.assertGreater(len(log), 200)
        self.assertEqual(replay_shipped(log), 0)

    def test_coordinated_controller_replays_exactly(self):
        ticks, decisions = record_coordinated()
        mismatches, compared = replay_coordinated(ticks, decisions)
        self.assertGreater(compared, 200)
        self.assertEqual(mismatches, 0)


class Restyle(unittest.TestCase):
    def test_semantic_sources_exclude_presentation(self):
        import benchmark_corridor as bench
        presentation = [p for p in bench.SEMANTIC_SOURCES if p.startswith("visualizer/")
                        and p != "visualizer/assets/transit/stations.json"]
        self.assertEqual(presentation, [])
        for path in bench.SEMANTIC_SOURCES:
            if path.endswith(".py") and (ROOT / path).exists():
                text = (ROOT / path).read_text()
                for marker in ("visualizer/scripts", "visualizer/tools", ".tscn", ".gdshader", "visualizer/scenes"):
                    self.assertNotIn(marker, text, f"{path} references presentation file {marker}")

    def test_restyled_copy_gives_identical_traffic(self):
        with tempfile.TemporaryDirectory(prefix="trafiq-restyle-") as tmp:
            copy_root = Path(tmp) / "project"
            for part in ("ai", "scripts", "simulation", "visualizer/assets/transit", "visualizer/assets/network",
                         "visualizer/scripts", "docs/corridor-seed-ledger.json"):
                source = ROOT / part
                target = copy_root / part
                if source.is_dir():
                    shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                elif source.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
            shutil.copytree(ROOT / "ai/checkpoints/corridor", copy_root / "ai/checkpoints/corridor",
                            ignore=shutil.ignore_patterns("_*"), dirs_exist_ok=True)
            # A purely cosmetic restyle: recolour a material and drop a building module.
            materials = copy_root / "visualizer/scripts/StreetscapeMaterials.gd"
            materials.write_text(materials.read_text() + "\n# restyle test: every colour changed\n")
            (copy_root / "visualizer/scripts/UrbanBlockKit.gd").unlink()
            results = []
            for root in (ROOT, copy_root):
                out = Path(tmp) / f"run-{len(results)}.json"
                subprocess.run([sys.executable, str(root / "scripts/diagnose_corridor.py"), "--controller", "adaptive",
                                "--route", "corridor_routes.rou.xml", "--seed", "42", "--duration", str(DURATION),
                                "--output", str(out)], cwd=root, check=True, capture_output=True,
                               env={**os.environ, "OMP_NUM_THREADS": "1"})
                results.append(json.loads(out.read_text()))
            keys = ("stopped_vehicle_seconds", "arrived", "actions", "decision_reasons", "phase_seconds",
                    "collision_events", "boarded", "series", "max_green_seconds")
            self.assertEqual([results[0][k] for k in keys], [results[1][k] for k in keys])


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def collect(port, seconds, slow):
    import websockets
    frames = {}
    deadline = time.monotonic() + 240
    async with websockets.connect(f"ws://localhost:{port}", max_size=2 ** 26) as ws:
        while time.monotonic() < deadline:
            packet = json.loads(await ws.recv())
            if packet.get("type") != "vehicle_update":
                continue
            t = packet["sim_time"]
            frames[t] = {j: {"signal": d.get("signal_state"), "phase": d.get("phase"),
                             "control": {k: d.get("control", {}).get(k) for k in
                                         ("applied_action", "reason", "requested_phase", "decision_time")}}
                         for j, d in packet["junctions"].items()}
            if slow:
                await asyncio.sleep(0.05)   # a 20 fps renderer that falls behind
            if t >= seconds:
                break
    return frames


def live_run(speed, slow, seconds=120):
    port = free_port()
    env = {k: v for k, v in os.environ.items() if k != "LIBSUMO_AS_TRACI"}   # actual socket TraCI
    log = Path(tempfile.gettempdir()) / f"trafiq-live-indep-{port}.log"
    with log.open("w") as handle:
        server = subprocess.Popen([sys.executable, str(ROOT / "scripts/corridor_visualizer_server.py"), "--port",
                                   str(port), "--speed", str(speed), "--warmup", "0"], cwd=ROOT, stdout=handle,
                                  stderr=subprocess.STDOUT, env=env, start_new_session=True)
    try:
        for _ in range(100):
            time.sleep(0.2)
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    break
            except OSError:
                continue
        return asyncio.run(collect(port, seconds, slow))
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()


class Live(unittest.TestCase):
    def test_playback_speed_and_client_rate_do_not_change_decisions(self):
        if SKIP_LIVE:
            self.skipTest("--skip-live")
        fast = live_run(speed=50.0, slow=False)
        slow = live_run(speed=8.0, slow=True)
        common = sorted(set(fast) & set(slow))
        self.assertGreater(len(common), 60, "too few shared seconds to compare")
        self.assertEqual([fast[t] for t in common], [slow[t] for t in common])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--skip-live", action="store_true")
    args, rest = parser.parse_known_args()
    SKIP_LIVE = args.skip_live
    unittest.main(argv=[sys.argv[0], *rest], verbosity=2)
