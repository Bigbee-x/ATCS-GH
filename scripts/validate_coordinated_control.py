#!/usr/bin/env python3
"""Capacity-aware pressure controller regressions on synthetic observations.

No SUMO is started: each test builds the same observation structure that
ai/corridor_sensing.py produces and checks one scoring or arbitration rule.
"""
from __future__ import annotations

import copy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ai"), str(ROOT / "scripts")]
from corridor_env import JUNCTIONS, JunctionState, MIN_GREEN_THROUGH, MIN_GREEN_LEFT  # noqa: E402
import pressure_controller as pc  # noqa: E402
from corridor_sensing import CorridorTopology  # noqa: E402
from neighbour_messages import NeighbourView, SCHEMA, MESSAGE_TTL_S, network_digest  # noqa: E402

TOPOLOGY = CorridorTopology()
MAP = network_digest()


class FakeEnv:
    def __init__(self, phase=pc.NS_THROUGH, timer=20):
        self._jstate = {j: JunctionState() for j in JUNCTIONS}
        for js in self._jstate.values():
            js.phase, js.phase_timer = phase, timer

    def _can_switch(self, jid):
        js = self._jstate[jid]
        if js.in_yellow:
            return False
        return js.phase_timer >= (MIN_GREEN_LEFT if js.phase in (1, 4) else MIN_GREEN_THROUGH)


def empty(jid, profile="ideal"):
    lanes, exits = {}, {}
    for arm, cfg in TOPOLOGY.map.arms[jid].items():
        for lane in cfg["lanes"]:
            length = TOPOLOGY.map.lanes[lane]["length"]
            lanes[lane] = {"arm": arm, "length_m": length, "coverage_m": length if profile == "ideal" else min(200.0, length),
                           "tracks": [], "halted": 0, "queue_at_range_edge": False}
        for lane in cfg["exits"]:
            length = TOPOLOGY.map.lanes[lane]["length"]
            exits[lane] = {"arm": arm, "edge": cfg["exit_edge"], "length_m": length,
                           "coverage_m": length if profile == "ideal" else min(200.0, length), "vehicles": 0,
                           "halted": 0, "occupied_m": 0.0, "positions_m": [], "tail_m": None, "tail_speed_ms": None,
                           "basis": "simulator_full_lane" if profile == "ideal" else "segment"}
    return {"junction": jid, "sample_time_s": 100.0, "profile": profile,
            "quality": "simulator_only" if profile == "ideal" else "measured", "lanes": lanes, "exits": exits,
            "departures": [], "corners": {cfg["corner"]: [] for cfg in TOPOLOGY.map.arms[jid].values()},
            "crossings_occupied": {}}


def link(jid, lane, direction):
    index = TOPOLOGY.lane_movement_by_direction(lane, direction)
    assert index is not None, (lane, direction)
    return index


def track(index, distance, speed=0.0, wait=30.0, vid="v"):
    return {"id": vid, "distance_m": distance, "speed_ms": speed, "wait_s": wait, "age_s": wait,
            "movement": index, "movement_basis": "simulator_route", "movement_probabilities": {index: 1.0},
            "class": "car"}


def queue(obs, lane, directions, start=1.0):
    jid = obs["junction"]
    obs["lanes"][lane]["tracks"] = [track(link(jid, lane, d), start + 7.0 * k, vid=f"{lane}:{k}")
                                    for k, d in enumerate(directions)]
    obs["lanes"][lane]["halted"] = len(directions)


def controller(coordinated=False, phase=pc.NS_THROUGH, timer=20):
    env = FakeEnv(phase, timer)
    return env, pc.PressureController(env, JUNCTIONS, TOPOLOGY, coordinated=coordinated)


class Scoring(unittest.TestCase):
    def test_left_turner_at_head_blocks_through_and_credits_left(self):
        env, c = controller()
        obs = empty("J1")
        queue(obs, "ACH_J0toJ1_2", ["l"] + ["s"] * 9)    # shared through/left lane
        scores, _ = c.score("J1", obs, None, 100.0)
        self.assertIn("ACH_J0toJ1_2", scores[pc.NS_THROUGH]["lanes_blocked_by_head"])
        self.assertEqual(scores[pc.NS_THROUGH]["vehicle"], 0.0)
        left = scores[pc.NS_LEFT]
        self.assertAlmostEqual(left["vehicle"], 1.0)
        self.assertAlmostEqual(left["unblock"], 9.0 * pc.BACKLOG_CREDIT,
                               msg="the through queue behind the left-turner must count for the left phase")

    def test_blocked_exit_has_no_weight(self):
        env, c = controller()
        obs = empty("J1")
        queue(obs, "ACH_J0toJ1_1", ["s"] * 5)
        exit_lane = TOPOLOGY.map.topology["J1"][link("J1", "ACH_J0toJ1_1", "s")]["outgoing"]
        obs["exits"][exit_lane].update(tail_m=4.0, tail_speed_ms=0.0, vehicles=1, occupied_m=7.0)
        scores, blocked = c.score("J1", obs, None, 100.0)
        self.assertIn(exit_lane, blocked)
        through = [m for m in scores[pc.NS_THROUGH]["movements"] if m["receiving"] == exit_lane]
        self.assertTrue(through and all(m["weight"] == 0.0 for m in through))

    def test_unknown_far_end_is_half_full_not_empty(self):
        env, c = controller()
        obs = empty("J0", profile="tsh1_200m")
        exit_lane = "ACH_J0toJ1_1"
        blocked, free, queue_count, basis = c._receiving("J0", exit_lane, obs, None, 100.0)
        length = TOPOLOGY.map.lanes[exit_lane]["length"]
        full_free = pc.BLOCKED_FULLNESS * length / pc.CAR_SPACING_M
        self.assertEqual(basis, "assumed_half_full")
        self.assertLess(free, full_free)
        self.assertGreater(free, 0.0)

    def test_neighbour_segment_fills_only_the_unseen_part(self):
        env, c = controller(coordinated=True)
        obs = empty("J0", profile="tsh1_200m")
        exit_lane = "ACH_J0toJ1_1"
        obs["exits"][exit_lane].update(vehicles=1, halted=1, occupied_m=7.0, positions_m=[150.0], tail_m=150.0,
                                       tail_speed_ms=0.0)
        view = NeighbourView("J0", MAP)
        length = TOPOLOGY.map.lanes[exit_lane]["length"]
        segment = {"edge": "ACH_J0toJ1", "lane": exit_lane, "owner": "J1", "from_m": length / 2, "to_m": length,
                   "quality": "measured", "vehicles": 2.0, "halted": 2.0, "occupied_m": 14.0,
                   "vehicles_detail": [[150.0, 0.0, 7.0], [250.0, 0.0, 7.0]], "tail_from_start_m": 150.0}
        view.accept([{"schema": SCHEMA, "sender": "J1", "session": "t", "sequence": 1, "map_version": MAP,
                      "sample_time_s": 99.0, "expires_at_s": 99.0 + MESSAGE_TTL_S,
                      "signal": {"phase": "EW_THROUGH", "elapsed_s": 5.0, "earliest_change_s": 104.0,
                                 "quality": "measured", "intention": None},
                      "link_segments": [segment]}], 100.0)
        blocked, free, queue_count, basis = c._receiving("J0", exit_lane, obs, view, 100.0)
        self.assertEqual(basis, "fused")
        # The vehicle at 150 m is inside our own 200 m view: counted once, not twice.
        expected_free = (pc.BLOCKED_FULLNESS * length - 14.0) / pc.CAR_SPACING_M
        self.assertAlmostEqual(free, expected_free, places=6)
        self.assertEqual(queue_count, 1 + 1)

    def test_pedestrians_add_pressure_to_their_walk_phases(self):
        env, c = controller()
        obs = empty("J1")
        corner = TOPOLOGY.map.arms["J1"]["N"]["corner"]
        crossing = next(iter(c.walk["J1"][pc.EW_THROUGH]))
        obs["corners"][corner] = [{"crossings": {crossing: 1.0}, "wait_s": 60.0}]
        scores, _ = c.score("J1", obs, None, 100.0)
        self.assertAlmostEqual(scores[pc.EW_THROUGH]["pedestrian"], 0.5 + 60.0 / pc.PEDESTRIAN_SCALE)
        self.assertEqual(scores[pc.NS_THROUGH]["pedestrian"], 0.0)


class Arbitration(unittest.TestCase):
    def decide(self, c, env, obs_by_junction, views=None, now=100.0):
        observations = {j: obs_by_junction.get(j, empty(j)) for j in JUNCTIONS}
        return c.decide(observations, views, now)

    def test_minimum_green_is_never_cut(self):
        env, c = controller(phase=pc.NS_THROUGH, timer=5)
        obs = empty("J1")
        queue(obs, "RNG_W2J1_1", ["s"] * 30)
        actions = self.decide(c, env, {"J1": obs})
        self.assertEqual(actions["J1"], pc.HOLD)
        self.assertEqual(c.decisions["J1"]["reason"], "minimum_green")

    def test_gap_out_serves_the_waiting_phase(self):
        env, c = controller(phase=pc.NS_THROUGH, timer=15)
        obs = empty("J1")
        # The green still has an approaching car (pressure > 0) but no queue.
        obs["lanes"]["ACH_J0toJ1_1"]["tracks"] = [track(link("J1", "ACH_J0toJ1_1", "s"), 150.0, speed=13.0, wait=0.0)]
        queue(obs, "RNG_W2J1_1", ["s"] * 3)
        actions = self.decide(c, env, {"J1": obs})
        self.assertGreater(c.decisions["J1"]["pressure"]["NS_THROUGH"]["total"], 0.0)
        self.assertEqual(c.decisions["J1"]["reason"], "gap_out")
        self.assertEqual(actions["J1"], pc.ACTION_OF_PHASE[pc.EW_THROUGH])

    def test_exhausted_green_ends(self):
        env, c = controller(phase=pc.NS_THROUGH, timer=15)
        obs = empty("J1")
        queue(obs, "RNG_W2J1_1", ["s"] * 3)
        actions = self.decide(c, env, {"J1": obs})
        self.assertEqual(c.decisions["J1"]["reason"], "current_exhausted")
        self.assertEqual(actions["J1"], pc.ACTION_OF_PHASE[pc.EW_THROUGH])

    def test_discharging_green_is_held_against_a_small_competitor(self):
        env, c = controller(phase=pc.NS_THROUGH, timer=15)
        obs = empty("J1")
        queue(obs, "ACH_J0toJ1_1", ["s"] * 8)
        queue(obs, "RNG_W2J1_1", ["s"] * 6)
        actions = self.decide(c, env, {"J1": obs})
        self.assertEqual(actions["J1"], pc.HOLD)
        self.assertEqual(c.decisions["J1"]["reason"], "hold_pressure")

    def test_much_larger_backlog_overrides(self):
        env, c = controller(phase=pc.NS_THROUGH, timer=15)
        obs = empty("J1")
        queue(obs, "ACH_J0toJ1_1", ["s"] * 2)
        queue(obs, "RNG_W2J1_1", ["s"] * 25)
        queue(obs, "ASD_E2J1_1", ["s"] * 25)
        actions = self.decide(c, env, {"J1": obs})
        self.assertEqual(c.decisions["J1"]["reason"], "pressure_override")

    def test_fairness_waits_for_protected_service_then_preempts(self):
        obs = empty("J1")
        queue(obs, "ACH_J0toJ1_1", ["s"] * 20)
        obs["lanes"]["RNG_W2J1_1"]["tracks"] = [track(link("J1", "RNG_W2J1_1", "s"), 1.0, wait=pc.MAX_WAIT_S + 5)]
        env, c = controller(phase=pc.NS_THROUGH, timer=pc.PROTECTED_SERVICE[pc.NS_THROUGH] - 5)
        self.decide(c, env, {"J1": obs})
        self.assertEqual(c.decisions["J1"]["reason"], "protected_service")
        env, c = controller(phase=pc.NS_THROUGH, timer=pc.PROTECTED_SERVICE[pc.NS_THROUGH] + 1)
        actions = self.decide(c, env, {"J1": obs})
        self.assertEqual(c.decisions["J1"]["reason"], "bounded_fairness")
        self.assertEqual(actions["J1"], pc.ACTION_OF_PHASE[pc.EW_THROUGH])

    def test_maximum_green(self):
        env, c = controller(phase=pc.NS_THROUGH, timer=pc.MAX_GREEN[pc.NS_THROUGH])
        obs = empty("J1")
        queue(obs, "ACH_J0toJ1_1", ["s"] * 30)
        queue(obs, "RNG_W2J1_1", ["s"] * 2)
        self.decide(c, env, {"J1": obs})
        self.assertEqual(c.decisions["J1"]["reason"], "maximum_green")

    def test_stale_neighbour_means_local_fallback(self):
        env, c = controller(coordinated=True, phase=pc.NS_THROUGH, timer=15)
        view = NeighbourView("J0", MAP)
        view.accept([{"schema": SCHEMA, "sender": "J1", "session": "t", "sequence": 1, "map_version": MAP,
                      "sample_time_s": 50.0, "expires_at_s": 50.0 + MESSAGE_TTL_S,
                      "signal": {"phase": "NS_THROUGH", "elapsed_s": 5.0, "earliest_change_s": 55.0,
                                 "quality": "measured", "intention": None},
                      "outbound_forecast": [{"towards": "J0", "edge": "ACH_J1toJ0", "arm": "N", "count": 50.0,
                                             "arrival_window_s": [100.0, 110.0], "quality": "estimated",
                                             "confidence": 1.0, "basis": "test"}]}], 51.0)
        obs = empty("J0")
        self.decide(c, env, {"J0": obs}, views={"J0": view}, now=100.0)
        decision = c.decisions["J0"]
        self.assertTrue(decision["fallback_local"])
        self.assertTrue(all(p["arrival"] == 0.0 for p in decision["pressure"].values()),
                        "an expired forecast must not add arrivals")

    def test_decisions_are_deterministic(self):
        obs = empty("J1")
        queue(obs, "ACH_J0toJ1_2", ["l", "s", "s"])
        queue(obs, "RNG_W2J1_1", ["s"] * 7)
        results = []
        for _ in range(2):
            env, c = controller(phase=pc.NS_THROUGH, timer=30)
            actions = self.decide(c, env, {"J1": copy.deepcopy(obs)})
            results.append((actions, c.decisions["J1"]["reason"], c.decisions["J1"]["pressure"]))
        self.assertEqual(results[0], results[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
