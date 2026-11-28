#!/usr/bin/env python3
"""Train the M4 neighbour-aware cooperative DQN or its matched local control.

Arms (same learner, same runtime, same seeds; only neighbour features differ):
  coordinated  features include delivered neighbour messages (lossy transport)
  local        neighbour slots always masked

Runtime: the deployed CorridorRuntime (pedestrian and box clearance, boarding),
TSH-1 200 m sensing by default, 1 s sensing, 5 s decisions. Phase 1 imitates the
capacity-aware pressure controller (behaviour cloning); phase 2 fine-tunes with
Double-DQN anchored to the cloned policy. Reward per junction and 5 s block:

    r = -(own stopped + 0.5 x neighbours' stopped) / 20 - 0.5 x waiting people / 10
        - 2 x own outgoing corridor links >= 85 % full,   clipped at -10

so moving a queue into a neighbour is not rewarded. No snapshot is promoted
here: evaluate with benchmark_corridor.py. Training seeds are the declared
family seed*1009 + episode*137 (docs/corridor-seed-ledger.json).

    LIBSUMO_AS_TRACI=quiet .venv/bin/python3 scripts/train_cooperative.py \
        --output ai/checkpoints/corridor/_cooperative_20261126/coord-4041 --arm coordinated --seed 4041
"""
from __future__ import annotations

import argparse
import copy
from importlib.metadata import version
import json
from pathlib import Path
import random
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ai"), str(ROOT / "scripts")]
import numpy as np  # noqa: E402
import torch  # noqa: E402
import torch.nn.functional as F  # noqa: E402
from corridor_env import CorridorEnv, JUNCTIONS, JUNCTION_IDS, CORRIDOR_LINKS  # noqa: E402
from corridor_runtime import CorridorRuntime  # noqa: E402
from corridor_bundle import sha256  # noqa: E402
from dqn_agent import DQNAgent  # noqa: E402
from occupancy import LinkOccupancy  # noqa: E402
import pressure_controller as pc  # noqa: E402
import cooperative_policy as cp  # noqa: E402

ROUTES = ["corridor_routes.rou.xml", "corridor_routes_evening.rou.xml", "corridor_routes_offpeak.rou.xml"]
SEED_FAMILY = (4041, 5051, 6061, 7071, 8081, 9091)
CONTRACT_SOURCES = ["ai/cooperative_policy.py", "ai/pressure_controller.py", "ai/corridor_sensing.py",
                    "ai/neighbour_messages.py", "ai/corridor_env.py", "ai/dqn_agent.py", "ai/occupancy.py",
                    "ai/tsh1_corridor.py", "scripts/corridor_runtime.py", "scripts/crossing_safety.py",
                    "scripts/trotro_service.py", "scripts/train_cooperative.py", "simulation/corridor.net.xml",
                    "visualizer/assets/transit/stations.json"]


def contract():
    return {"sources": {p: sha256(ROOT / p) for p in CONTRACT_SOURCES},
            "routes": {r: sha256(ROOT / "simulation" / r) for r in ROUTES},
            "packages": {p: version(p) for p in ("eclipse-sumo", "torch", "numpy")}}


class Episode:
    """One simulation with the coordination layer and per-junction rewards."""

    def __init__(self, args, route, sumo_seed):
        self.env = CorridorEnv(route_file=str(ROOT / "simulation" / route))
        self.env.reset(seed=sumo_seed)
        import traci
        self.traci = traci
        self.runtime = CorridorRuntime(self.env, supervise=False)
        coordinated = args.arm == "coordinated"
        self.layer = pc.CoordinationLayer(self.env, JUNCTIONS, coordinated=coordinated, sensing=args.sensing,
                                          comm=args.comm, seed=sumo_seed, session=f"train-{sumo_seed}",
                                          clearance=self.runtime.clearance, transit=self.runtime.transit)
        self.links = LinkOccupancy()
        self.outgoing = {j: [e for (a, b), pair in CORRIDOR_LINKS.items() for e in pair
                             if self.layer.topology.shared.get(e, {}).get("upstream") == j] for j in JUNCTION_IDS}
        self.block = {j: [0.0, 0.0, 0] for j in JUNCTION_IDS}
        self.runtime.tick_hooks.append(self.tick)
        self.layer.tick(traci, traci.simulation.getTime())

    def tick(self):
        now = self.traci.simulation.getTime()
        self.layer.tick(self.traci, now)
        for jid, cfg in JUNCTIONS.items():
            stopped = sum(self.traci.edge.getLastStepHaltingNumber(e) for e in cfg.incoming_edges)
            people = sum(1 for a in cfg.walking_areas for p in self.traci.edge.getLastStepPersonIDs(a)
                         if not p.startswith("station:") and self.traci.person.getSpeed(p) < 0.1)
            self.block[jid][0] += stopped
            self.block[jid][1] += people
            self.block[jid][2] += 1

    def rewards(self):
        stopped = {j: b[0] / max(b[2], 1) for j, b in self.block.items()}
        people = {j: b[1] / max(b[2], 1) for j, b in self.block.items()}
        out = {}
        for jid in JUNCTION_IDS:
            neighbours = [n for n in cp.NEIGHBOUR_SLOTS[jid] if n]
            spill = sum(self.links.fullness(self.traci, e) >= 0.85 for e in self.outgoing[jid])
            r = -(stopped[jid] + 0.5 * sum(stopped[n] for n in neighbours)) / 20 - 0.5 * people[jid] / 10 - 2 * spill
            out[jid] = max(-10.0, r)
        self.block = {j: [0.0, 0.0, 0] for j in JUNCTION_IDS}
        return out

    def step(self, actions):
        _, _, done, _ = self.env.step(actions)
        return done or self.env._sim_step >= SIM_LIMIT[0]

    def close(self):
        self.env.close()


SIM_LIMIT = [7200]


def anchored_learn(agent, anchor, weight):
    if len(agent.memory) < agent.MIN_BUFFER_SIZE:
        return None
    states, actions, rewards, next_states, dones = agent.memory.sample(agent.BATCH_SIZE)
    s, ns = torch.as_tensor(states), torch.as_tensor(next_states)
    a, r, d = torch.as_tensor(actions).long(), torch.as_tensor(rewards), torch.as_tensor(dones)
    q = agent.policy_net(s)
    with torch.no_grad():
        best = agent.policy_net(ns).argmax(1)
        target = r + agent.GAMMA * agent.target_net(ns).gather(1, best[:, None]).squeeze(1) * (1 - d)
        teacher = F.softmax(anchor(s), dim=1)
    loss = F.smooth_l1_loss(q.gather(1, a[:, None]).squeeze(1), target) + \
        weight * F.kl_div(F.log_softmax(q, dim=1), teacher, reduction="batchmean")
    agent.optimiser.zero_grad()
    loss.backward()
    torch.nn.utils.clip_grad_norm_(agent.policy_net.parameters(), 1.0)
    agent.optimiser.step()
    agent.step_count += 1
    if agent.step_count % agent.TARGET_UPDATE_FREQ == 0:
        agent._sync_target()
    return float(loss.item())


def behaviour_clone(agents, dataset, epochs, rng):
    losses = {}
    for jid, agent in agents.items():
        x = torch.as_tensor(np.array([s for s, _ in dataset[jid]], dtype=np.float32))
        y = torch.as_tensor(np.array([a for _, a in dataset[jid]], dtype=np.int64))
        optimiser = torch.optim.Adam(agent.policy_net.parameters(), lr=1e-3)
        order = list(range(len(y)))
        for _ in range(epochs):
            rng.shuffle(order)
            for start in range(0, len(order), 256):
                batch = torch.as_tensor(order[start:start + 256])
                loss = F.cross_entropy(agent.policy_net(x[batch]), y[batch])
                optimiser.zero_grad()
                loss.backward()
                optimiser.step()
        with torch.no_grad():
            accuracy = float((agent.policy_net(x).argmax(1) == y).float().mean())
        agent._sync_target()
        losses[jid] = {"samples": len(y), "train_accuracy": round(accuracy, 4)}
    return losses


def snapshot(agents, output, name, args, **extra):
    return cp.write_bundle(output / name, agents, arm=args.arm, training_seed=args.seed, sensing=args.sensing,
                           comm=args.comm if args.arm == "coordinated" else None,
                           uses_neighbour_messages=args.arm == "coordinated", **extra)


def run(args):
    torch.set_num_threads(1)
    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    rng = random.Random(args.seed)
    SIM_LIMIT[0] = args.duration
    output = Path(args.output).resolve()
    if output == (ROOT / "ai/checkpoints/corridor").resolve() or output.exists() and not args.resume:
        raise SystemExit(f"Use a new isolated output directory (or --resume): {output}")
    output.mkdir(parents=True, exist_ok=True)
    agents = {j: DQNAgent(cp.STATE_SIZE, cp.ACTION_SIZE, device="cpu") for j in JUNCTION_IDS}
    terms = contract()
    start = 0
    if args.resume:
        state = torch.load(output / "resume.pth", map_location="cpu", weights_only=False)
        # Only the episode limit may grow on resume; everything else must match.
        fixed = {k: v for k, v in vars(args).items() if k not in ("resume", "episodes")}
        saved = {k: v for k, v in state["config"].items() if k not in ("resume", "episodes")}
        if state["contract"] != terms or fixed != saved or args.episodes < state["episode"]:
            raise SystemExit("Resume refused: sources, data, packages or configuration changed")
        for j, agent in agents.items():
            saved = state["agents"][j]
            agent.policy_net.load_state_dict(saved["policy"])
            agent.target_net.load_state_dict(saved["target"])
            agent.optimiser = torch.optim.Adam(agent.policy_net.parameters(), lr=args.learning_rate)
            agent.optimiser.load_state_dict(saved["optimizer"])
            agent.memory.buffer = saved["replay"]
            agent.epsilon, agent.step_count = saved["epsilon"], saved["steps"]
        anchors = {j: copy.deepcopy(agents[j].policy_net).eval() for j in agents}
        for j in anchors:
            anchors[j].load_state_dict(state["anchors"][j])
        random.setstate(state["random"]); np.random.set_state(state["numpy"]); torch.set_rng_state(state["torch"])
        rng.setstate(state["rng"])
        start = state["episode"]
    else:
        (output / "config.json").write_text(json.dumps(vars(args), indent=2) + "\n")
        (output / "training-contract.json").write_text(json.dumps(terms, indent=2) + "\n")
        dataset = {j: [] for j in JUNCTION_IDS}
        for episode in range(1, args.bc_episodes + 1):
            route = ROUTES[(episode - 1) % len(ROUTES)]
            ep = Episode(args, route, args.seed * 1009 + episode * 137)
            coop = cp.CooperativeController(ep.env, ep.layer, agents, args.arm == "coordinated")
            try:
                done = False
                while not done:
                    now = ep.traci.simulation.getTime()
                    observed = coop.observe(now)
                    actions = ep.layer.decide(now)       # the pressure controller acts (expert)
                    for j in JUNCTION_IDS:
                        dataset[j].append((observed[j][0], actions[j]))
                    done = ep.step(actions)
            finally:
                ep.close()
            print(f"BC-DATA episode={episode} route={route} samples={len(dataset['J0'])}", flush=True)
        clone = behaviour_clone(agents, dataset, args.bc_epochs, rng)
        anchors = {j: copy.deepcopy(agents[j].policy_net).eval() for j in agents}
        for j, agent in agents.items():
            agent.optimiser = torch.optim.Adam(agent.policy_net.parameters(), lr=args.learning_rate)
            agent.epsilon = args.epsilon
        snapshot(agents, output, "episode-000", args, behaviour_cloning=clone, rl_episodes=0)
        print("BC " + json.dumps(clone), flush=True)
    for anchor in anchors.values():
        for p in anchor.parameters():
            p.requires_grad_(False)
    for episode in range(start + 1, args.episodes + 1):
        started = time.monotonic()
        index = args.bc_episodes + episode
        route = ROUTES[(index - 1) % len(ROUTES)]
        ep = Episode(args, route, args.seed * 1009 + index * 137)
        coop = cp.CooperativeController(ep.env, ep.layer, agents, args.arm == "coordinated")
        losses, total_reward = [], 0.0
        try:
            now = ep.traci.simulation.getTime()
            actions = coop.decide(now, greedy=False)      # updates the published intentions too
            states = dict(coop.last_features)
            while True:
                done = ep.step(actions)
                rewards = ep.rewards()
                now = ep.traci.simulation.getTime()
                if done:
                    next_states, next_actions = {j: v[0] for j, v in coop.observe(now).items()}, None
                else:
                    next_actions = coop.decide(now, greedy=False)
                    next_states = dict(coop.last_features)
                for j, agent in agents.items():
                    agent.remember(states[j], actions[j], rewards[j], next_states[j], done)
                    loss = anchored_learn(agent, anchors[j], args.anchor_weight)
                    if loss is not None:
                        losses.append(loss)
                    total_reward += rewards[j]
                if done:
                    break
                states, actions = next_states, next_actions
            metrics = ep.runtime.traffic_metrics()
            row = {"episode": episode, "route": route, "sumo_seed": args.seed * 1009 + index * 137,
                   "mean_stopped_vehicles": metrics["mean_stopped_vehicles"], "arrived": ep.env.total_arrived,
                   "reward": total_reward, "loss": float(np.mean(losses)) if losses else None,
                   "epsilon": agents["J0"].epsilon, "wall_seconds": round(time.monotonic() - started, 1)}
        finally:
            ep.close()
        for agent in agents.values():
            agent.epsilon = max(0.01, agent.epsilon * 0.9)
        state = {"episode": episode, "config": vars(args), "contract": terms, "random": random.getstate(),
                 "numpy": np.random.get_state(), "torch": torch.get_rng_state(), "rng": rng.getstate(),
                 "anchors": {j: a.state_dict() for j, a in anchors.items()},
                 "agents": {j: {"policy": a.policy_net.state_dict(), "target": a.target_net.state_dict(),
                                "optimizer": a.optimiser.state_dict(), "replay": a.memory.buffer,
                                "epsilon": a.epsilon, "steps": a.step_count} for j, a in agents.items()}}
        torch.save(state, output / "resume.tmp")
        (output / "resume.tmp").replace(output / "resume.pth")
        if episode % args.checkpoint_every == 0 or episode == args.episodes:
            snapshot(agents, output, f"episode-{episode:03d}", args, rl_episodes=episode)
        with (output / "training.jsonl").open("a") as handle:
            handle.write(json.dumps(row) + "\n")
        print("TRAIN " + json.dumps(row), flush=True)
    print(f"TRAIN COMPLETE {output}; evaluate snapshots before any use", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True)
    parser.add_argument("--arm", choices=["coordinated", "local"], required=True)
    parser.add_argument("--seed", type=int, choices=SEED_FAMILY, required=True)
    parser.add_argument("--bc-episodes", type=int, default=3)
    parser.add_argument("--bc-epochs", type=int, default=30)
    parser.add_argument("--episodes", type=int, default=24)
    parser.add_argument("--duration", type=int, default=7200)
    parser.add_argument("--checkpoint-every", type=int, default=6)
    parser.add_argument("--sensing", default="tsh1_200m")
    parser.add_argument("--comm", default="lossy")
    parser.add_argument("--learning-rate", type=float, default=1e-4)
    parser.add_argument("--anchor-weight", type=float, default=0.5)
    parser.add_argument("--epsilon", type=float, default=0.05)
    parser.add_argument("--resume", action="store_true")
    run(parser.parse_args())


if __name__ == "__main__":
    main()
