"""Neighbour-aware DQN on capacity-aware pressure features (M4 experiment).

Observation schema ``trafiq_pressure_features_v1`` (53 values per junction),
built only from that junction's own sensing (``corridor_sensing``), its own
signal state and delivered neighbour messages (``neighbour_messages``):

  0-27  per phase (NS_THROUGH, NS_LEFT, EW_THROUGH, EW_LEFT) x 7: vehicle,
        unblock, pedestrian and arrival pressure (/20, clipped to 3), queued
        (/20), oldest wait (/120, clipped to 1), blocked movements (/4)
  28-33 own phase one-hot over the six phases (incl. yellows)
  34    time in phase (/96, clipped)      35 can switch      36 in yellow
  37-44 south neighbour, 45-52 north neighbour: fresh mask, age (/3.5, 1 if
        missing), neighbour green one-hot (4), forecast vehicles reaching me
        within 15 s (/20), neighbour's queue on the link towards it (/60)

Missing or stale neighbour data gives mask 0 and zeros elsewhere in the slot:
the mask, not a fabricated zero queue, tells the network it is unknown. The
"local" arm always masks both slots. This bundle is not loadable as a shipped
46-input corridor policy, and vice versa.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

try:
    from . import pressure_controller as pc
except ImportError:
    import pressure_controller as pc

SCHEMA = "trafiq_pressure_features_v1"
BUNDLE_SCHEMA = "trafiq-cooperative-bundle/1"
STATE_SIZE = 53
ACTION_SIZE = 5
NEIGHBOUR_SLOTS = {"J0": (None, "J1"), "J1": ("J0", "J2"), "J2": ("J1", None)}
ROOT = Path(__file__).resolve().parents[1]


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def features(controller: "pc.PressureController", jid, scores, js, can_switch, view, now, use_neighbours):
    values = np.zeros(STATE_SIZE, dtype=np.float32)
    for k, phase in enumerate(pc.PHASES):
        s = scores[phase]
        blocked = sum(1 for m in s["movements"] if m["blocked"])
        base = 7 * k
        values[base:base + 7] = [min(s["vehicle"] / 20, 3), min(s["unblock"] / 20, 3), min(s["pedestrian"] / 20, 3),
                                 min(s["arrival"] / 20, 3), min(s["queued"] / 20, 3), min(s["oldest_s"] / 120, 1),
                                 min(blocked / 4, 1)]
    if 0 <= js.phase < 6:
        values[28 + js.phase] = 1.0
    values[34] = min(js.phase_timer / 96.0, 1.0)
    values[35] = float(can_switch)
    values[36] = float(js.in_yellow)
    for slot, neighbour in enumerate(NEIGHBOUR_SLOTS[jid]):
        base = 37 + 8 * slot
        message = view.current(neighbour, now) if (use_neighbours and neighbour and view is not None) else None
        if message is None:
            values[base + 1] = 1.0
            continue
        values[base] = 1.0
        values[base + 1] = min((now - message["sample_time_s"]) / 3.5, 1.0)
        phase = message["signal"]["phase"]
        for k, name in enumerate(("NS_THROUGH", "NS_LEFT", "EW_THROUGH", "EW_LEFT")):
            values[base + 2 + k] = float(phase == name)
        arrivals = 0.0
        for forecast in message.get("outbound_forecast", []):
            if forecast.get("towards") == jid:
                start, end = forecast["arrival_window_s"]
                overlap = max(0.0, min(end, now + 15) - max(start, now))
                arrivals += forecast["count"] * overlap / max(end - start, 1.0)
        values[base + 6] = min(arrivals / 20, 3)
        towards = [a for a in message.get("approaches", [])
                   if controller.topology.shared.get(a["edge"], {}).get("upstream") == jid]
        values[base + 7] = min(sum(a["queue_vehicles"] or 0 for a in towards) / 60, 3)
    return values


class CooperativeController:
    """Learned phase choice inside the same envelope as every controller.

    Minimum green and yellow are the environment's; pedestrian and box
    clearance are CrossingSafety's. The network only proposes.
    """

    def __init__(self, env, layer, agents, use_neighbours):
        self.env, self.layer, self.agents, self.use_neighbours = env, layer, agents, use_neighbours
        self.decisions, self.last_features = {}, {}

    def observe(self, now):
        out = {}
        controller = self.layer.controller
        for jid, obs in self.layer.sensing.observations.items():
            view = self.layer.views.get(jid) if self.layer.views else None
            scores, blocked = controller.score(jid, obs, view, now)
            js = self.env._jstate[jid]
            out[jid] = (features(controller, jid, scores, js, self.env._can_switch(jid), view, now,
                                 self.use_neighbours), scores, blocked)
        return out

    def decide(self, now, greedy=True):
        actions = {}
        observed = self.observe(now)
        for jid, (state, scores, blocked) in observed.items():
            agent = self.agents[jid]
            action = agent.greedy_action(state) if greedy else agent.select_action(state)
            actions[jid] = action
            self.last_features[jid] = state
            view = self.layer.views.get(jid) if self.layer.views else None
            self.decisions[jid] = {"kind": "cooperative_dqn", "proposed_action": int(action),
                                   "applied_action": int(action), "reason": "policy",
                                   "requested_phase": pc.PHASE_NAMES.get(pc.PHASES[action - 1], "HOLD")
                                   if action else "HOLD", "sample_time": now, "blocked_exits": blocked,
                                   "pressure": {pc.PHASE_NAMES[p]: round(s["total"], 2) for p, s in scores.items()},
                                   "neighbours": view.summary(now) if view is not None else None,
                                   "fallback_local": bool(self.use_neighbours and view is not None and
                                                          any(v["status"] != "fresh" for v in view.summary(now).values()))}
        # Publish a tentative intention consistent with the proposal (the
        # environment may still refuse it before minimum green).
        for jid, action in actions.items():
            js = self.env._jstate[jid]
            chosen = js.phase if action == pc.HOLD or not self.env._can_switch(jid) else pc.PHASES[action - 1]
            self.layer.controller.intentions[jid] = self.layer.controller._intention(
                jid, js, chosen, observed[jid][1], now)
        return actions


def write_bundle(directory, agents, **metadata):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    for jid, agent in agents.items():
        agent.save(directory / f"policy_{jid}.pth")
    manifest = {**metadata, "bundle_schema": BUNDLE_SCHEMA, "observation_schema": SCHEMA,
                "state_size": STATE_SIZE, "action_size": ACTION_SIZE,
                "network_sha256": _sha256(ROOT / "simulation/corridor.net.xml"),
                "models": {jid: _sha256(directory / f"policy_{jid}.pth") for jid in agents}}
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def load_bundle(directory):
    from dqn_agent import DQNAgent
    directory = Path(directory)
    manifest = json.loads((directory / "manifest.json").read_text())
    if manifest.get("bundle_schema") != BUNDLE_SCHEMA or manifest.get("observation_schema") != SCHEMA:
        raise ValueError("Not a trafiq_pressure_features_v1 cooperative bundle")
    if manifest.get("state_size") != STATE_SIZE or manifest.get("action_size") != ACTION_SIZE:
        raise ValueError("Cooperative bundle dimensions do not match this runtime")
    if manifest.get("network_sha256") != _sha256(ROOT / "simulation/corridor.net.xml"):
        raise ValueError("Cooperative bundle was trained on a different network")
    agents = {}
    for jid, digest in manifest["models"].items():
        path = directory / f"policy_{jid}.pth"
        if _sha256(path) != digest:
            raise ValueError(f"{jid} policy does not match its manifest")
        agent = DQNAgent(STATE_SIZE, ACTION_SIZE, device="cpu")
        agent.load(path)
        agent.set_eval_mode()
        agents[jid] = agent
    return manifest, agents
