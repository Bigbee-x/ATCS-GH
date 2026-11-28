#!/usr/bin/env python3
"""Neighbour-message contract, broker fault and causality regressions.

Unit tests need no SUMO. The integration test runs a short coordinated
simulation with an outage and a restart and checks causality, fallback and
legal signal transitions end to end.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ai"), str(ROOT / "scripts")]
from neighbour_messages import (SCHEMA, MIN_LATENCY_S, MESSAGE_TTL_S, CommProfile, InProcessBroker, MessageError,
                                NeighbourView, network_digest, validate)

MAP = network_digest()


def message(sender="J1", sequence=0, sample=10.0, session="test:J1:0", **changes):
    base = {
        "schema": SCHEMA, "sender": sender, "session": session, "sequence": sequence, "map_version": MAP,
        "sample_time_s": sample, "expires_at_s": sample + MESSAGE_TTL_S, "sensing_profile": "ideal",
        "signal": {"phase": "NS_THROUGH", "elapsed_s": 12.0, "earliest_change_s": sample, "quality": "measured",
                   "intention": {"basis": "tentative", "windows": {"NS_THROUGH": {"start_s": sample, "end_s": sample + 20}}}},
        "approaches": [{"arm": "N", "edge": "ACH_J2toJ1", "quality": "simulator_only", "coverage_m": 282.4,
                        "queue_vehicles": 4.0, "detected_vehicles": 6.0, "queue_beyond_coverage": False,
                        "oldest_wait_s": 20.0, "discharge_veh_per_h": 600.0, "inflow_veh_per_h": 540.0}],
        "link_segments": [{"edge": "ACH_J0toJ1", "lane": "ACH_J0toJ1_1", "owner": "J1", "from_m": 139.6,
                           "to_m": 279.2, "quality": "measured", "vehicles": 2.0, "halted": 1.0, "occupied_m": 14.0,
                           "vehicles_detail": [[200.0, 0.0, 7.0], [260.0, 5.0, 7.0]], "tail_from_start_m": 200.0}],
        "departures": [{"towards": "J0", "edge": "ACH_J1toJ0", "count": 2.0, "quality": "measured",
                        "first_crossed_s": sample, "last_crossed_s": sample, "mean_speed_ms": 6.0}],
        "outbound_forecast": [{"towards": "J0", "edge": "ACH_J1toJ0", "arm": "N", "count": 5.0,
                               "arrival_window_s": [sample + 14, sample + 40], "quality": "estimated",
                               "confidence": 0.5, "basis": "test"}],
        "disruptions": [],
    }
    for key, value in changes.items():
        base[key] = value
    return base


class Contract(unittest.TestCase):
    def test_valid_message_passes(self):
        validate(message(), map_version=MAP)

    def test_rejects_missing_identity_and_quality(self):
        for broken in (message(session=""), message(sequence=-1), message(map_version="0" * 64),
                       message(schema="other")):
            with self.assertRaises(MessageError):
                validate(broken, map_version=MAP)
        m = message()
        m["approaches"][0]["quality"] = "guessed"
        with self.assertRaises(MessageError):
            validate(m, map_version=MAP)

    def test_intention_must_be_tentative(self):
        m = message()
        m["signal"]["intention"]["basis"] = "guaranteed"
        with self.assertRaises(MessageError):
            validate(m, map_version=MAP)

    def test_unavailable_values_are_none_not_zero(self):
        m = message()
        segment = m["link_segments"][0]
        segment.update(quality="unavailable", vehicles=None, halted=None, occupied_m=None, vehicles_detail=[])
        validate(m, map_version=MAP)
        segment["vehicles_detail"] = [[200.0, 0.0, 7.0]]
        with self.assertRaises(MessageError):
            validate(m, map_version=MAP)

    def test_segment_detail_must_match_count_and_bounds(self):
        m = message()
        m["link_segments"][0]["vehicles"] = 3.0
        with self.assertRaises(MessageError):
            validate(m, map_version=MAP)
        m = message()
        m["link_segments"][0]["vehicles_detail"][0][0] = 20.0   # outside the owned segment
        with self.assertRaises(MessageError):
            validate(m, map_version=MAP)

    def test_forecast_is_an_estimate(self):
        m = message()
        m["outbound_forecast"][0]["quality"] = "measured"
        with self.assertRaises(MessageError):
            validate(m, map_version=MAP)

    def test_nonfinite_values_rejected(self):
        m = message()
        m["approaches"][0]["queue_vehicles"] = float("nan")
        with self.assertRaises(MessageError):
            validate(m, map_version=MAP)


class Broker(unittest.TestCase):
    def publish_all(self, broker, order, now):
        for sender in order:
            broker.publish(message(sender=sender, sequence=int(now), sample=now, session=f"s:{sender}"), now)

    def test_latency_floor(self):
        with self.assertRaises(ValueError):
            CommProfile("too-fast", latency_s=0.5)
        broker = InProcessBroker("ideal")
        broker.publish(message(sample=10.0), 10.0)
        self.assertEqual(broker.deliver("J0", 10.0), [], "a sample must never be visible in its own tick")
        delivered = broker.deliver("J0", 10.0 + MIN_LATENCY_S)
        self.assertEqual([m["sample_time_s"] for m in delivered], [10.0])

    def test_delivery_order_is_independent_of_publish_order(self):
        a, b = InProcessBroker("lossy", seed=3), InProcessBroker("lossy", seed=3)
        for t in range(50):
            self.publish_all(a, ["J0", "J1", "J2"], float(t))
            self.publish_all(b, ["J2", "J0", "J1"], float(t))
        for receiver in ("J0", "J1", "J2"):
            self.assertEqual(a.deliver(receiver, 100.0), b.deliver(receiver, 100.0))

    def test_same_seed_same_faults(self):
        runs = []
        for _ in range(2):
            broker = InProcessBroker("lossy", seed=11)
            for t in range(200):
                self.publish_all(broker, ["J0", "J1", "J2"], float(t))
            runs.append((broker.stats["dropped"], broker.stats["duplicated"],
                         [m["sequence"] for m in broker.deliver("J1", 300.0)]))
        self.assertEqual(runs[0], runs[1])
        self.assertGreater(runs[0][0], 0)
        self.assertGreater(runs[0][1], 0)

    def test_outage_drops_everything_from_that_sender(self):
        profile = CommProfile("test-outage", outages=[("J1", 5.0, 10.0)])
        broker = InProcessBroker(profile)
        for t in range(15):
            broker.publish(message(sequence=t, sample=float(t)), float(t))
        samples = sorted({m["sample_time_s"] for m in broker.deliver("J0", 30.0)})
        self.assertEqual(samples, [0, 1, 2, 3, 4, 10, 11, 12, 13, 14])


class View(unittest.TestCase):
    def view(self):
        return NeighbourView("J0", MAP)

    def test_fresh_then_stale_then_none(self):
        view = self.view()
        view.accept([message(sample=10.0)], 11.0)
        self.assertEqual(view.status("J1", 11.0), "fresh")
        self.assertIsNotNone(view.current("J1", 13.0))
        self.assertEqual(view.status("J1", 10.0 + MESSAGE_TTL_S + 0.5), "stale")
        self.assertIsNone(view.current("J1", 10.0 + MESSAGE_TTL_S + 0.5),
                          "expired data must not stand in for a current queue or free space")

    def test_unavailable_before_any_message(self):
        view = self.view()
        self.assertEqual(view.status("J1", 5.0), "unavailable")
        self.assertIsNone(view.current("J1", 5.0))

    def test_duplicates_and_reordering(self):
        view = self.view()
        view.accept([message(sequence=5, sample=15.0), message(sequence=5, sample=15.0),
                     message(sequence=4, sample=14.0)], 16.0)
        state = view.state["J1"]
        self.assertEqual((state.sequence, state.duplicates, state.out_of_order), (5, 1, 1))
        self.assertEqual(view.current("J1", 16.0)["sample_time_s"], 15.0)

    def test_restart_starts_a_new_session(self):
        view = self.view()
        view.accept([message(sequence=40, sample=40.0, session="s:J1:0")], 41.0)
        view.accept([message(sequence=0, sample=42.0, session="s:J1:1")], 43.0)
        state = view.state["J1"]
        self.assertEqual((state.session, state.sequence, state.restarts), ("s:J1:1", 0, 1))
        # A late message from the superseded session cannot roll it back.
        view.accept([message(sequence=41, sample=41.0, session="s:J1:0")], 43.0)
        self.assertEqual(view.state["J1"].session, "s:J1:1")

    def test_future_and_foreign_messages_rejected(self):
        view = self.view()
        view.accept([message(sample=20.0)], 15.0)
        self.assertEqual(view.status("J1", 15.0), "unavailable")
        view.accept([message(sender="J2", session="s:J2")], 15.0)   # J2 is not J0's neighbour
        self.assertEqual(set(view.state), {"J1"})
        view.accept([message(map_version="f" * 64)], 15.0)
        self.assertEqual(view.state["J1"].rejected, 2)


class Integration(unittest.TestCase):
    """Short SUMO run: outage + restart, causality, fallback and legal transitions."""

    def test_coordinated_run_survives_faults(self):
        os.environ.setdefault("LIBSUMO_AS_TRACI", "quiet")
        from corridor_env import CorridorEnv, JUNCTIONS, JUNCTION_IDS, MIN_GREEN_THROUGH, MIN_GREEN_LEFT
        import traci   # importable once corridor_env has located SUMO
        from corridor_runtime import CorridorRuntime
        import pressure_controller as pc
        import neighbour_messages as nm
        nm.PROFILES["test_faults"] = nm.CommProfile("test_faults", latency_s=1.0, jitter_s=2.0, drop_probability=0.2,
                                                    duplicate_probability=0.1, outages=[("J1", 200.0, 320.0)],
                                                    restarts=[("J1", 320.0)])
        env = CorridorEnv(route_file=str(ROOT / "simulation/corridor_routes.rou.xml"))
        env.reset(seed=7)
        runtime = CorridorRuntime(env, supervise=False)
        layer = pc.CoordinationLayer(env, JUNCTIONS, coordinated=True, comm="test_faults", seed=7, session="it",
                                     clearance=runtime.clearance, transit=runtime.transit)
        delays = []
        real_deliver = layer.broker.deliver

        def deliver(receiver, now):
            out = real_deliver(receiver, now)
            delays.extend(now - m["sample_time_s"] for m in out)
            return out
        layer.broker.deliver = deliver
        runtime.tick_hooks.append(lambda: layer.tick(traci, traci.simulation.getTime()))
        fallback_during_outage, history = 0, []
        try:
            while env._sim_step < 600:
                now = traci.simulation.getTime()
                actions = layer.decide(now)
                if 205 <= now <= 320:
                    fallback_during_outage += layer.controller.decisions["J0"]["fallback_local"]
                env.apply_actions(actions)
                for _ in range(5):
                    before = {j: (env._jstate[j].phase, env._jstate[j].phase_timer) for j in JUNCTION_IDS}
                    env.advance_one_second()
                    history.append((before, {j: env._jstate[j].phase for j in JUNCTION_IDS}))
                env.finish_decision(actions, 0)
        finally:
            env.close()
        self.assertTrue(delays and min(delays) >= nm.MIN_LATENCY_S, "a message arrived in its own sample tick")
        self.assertGreater(fallback_during_outage, 0, "J0 never fell back while J1 was silent")
        self.assertGreaterEqual(layer.views["J0"].state["J1"].restarts, 1)
        self.assertEqual(layer.views["J0"].status("J1", 600.0), "fresh")
        greens = {0, 1, 3, 4}
        for before, after in history:
            for jid in JUNCTION_IDS:
                (phase, timer), new = before[jid], after[jid]
                if phase in greens and new != phase:
                    self.assertIn(new, (2, 5), "a green ended without yellow")
                    minimum = MIN_GREEN_LEFT if phase in (1, 4) else MIN_GREEN_THROUGH
                    self.assertGreaterEqual(timer, minimum, "a green ended before minimum green")


if __name__ == "__main__":
    unittest.main(verbosity=2)
