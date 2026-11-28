#!/usr/bin/env python3
"""Ollama analysis adapter checks against a local mock server (no model needed).

Covers: validated output, rejection of invented junctions/times/evidence,
timeouts, malformed replies, an absent server, and no effect on a simulation
that submits contexts while it runs.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "ai"), str(ROOT / "scripts")]
from analysis_assistant import AnalysisAssistant, AnalysisRejected, build_context, validate_result  # noqa: E402

REPORT = {"route": "corridor_routes.rou.xml", "seed": 20261121, "controller": "adaptive", "duration": 7201,
          "mean_stopped_vehicles": 87.4, "arrived": 3916, "unfinished_in_network": 400, "not_yet_inserted": 90,
          "pedestrian_collision_events": 2, "vehicle_collision_events": 0, "max_pedestrian_wait_seconds": 150,
          "approach_stopped_seconds": {"ACH_S2J0": 400000}, "spillback_seconds": {"ACH_J1toJ0": 0},
          "collision_events": [{"time": 2203.0, "last_seen": 2203.0, "type": "crossing", "lane": ":J0_22_0",
                                "collider": "f_E0N.1", "victim": "ped.1"}],
          "decision_reasons": {"J0": {"serve_waiting_approach": 400}}}
CONTEXT = build_context(REPORT)


def good_reply(context):
    return {"run_id": context["run_id"], "summary": "J0's south approach holds most stopped vehicles. No spillback.",
            "findings": [{"junction": "J0", "time_s": None, "kind": "measured",
                          "statement": "The south approach averages most of the stopped vehicles.",
                          "evidence": ["approach.ACH_S2J0.mean_stopped"]},
                         {"junction": "J0", "time_s": None, "kind": "hypothesis",
                          "statement": "Frequent ageing pre-emption may shorten greens.", "evidence": ["reasons.J0"]}],
            "incidents": [{"junction": "J0", "time_s": 2203.0, "statement": "Vehicle-pedestrian crossing event.",
                           "evidence": ["event.0"]}]}


class Mock(BaseHTTPRequestHandler):
    mode = "good"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"models": [{"name": "llama3.1:8b"}]}).encode())

    def do_POST(self):
        length = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.read(length))
        context = json.loads(body["prompt"].split("CONTEXT:\n", 1)[1])
        if Mock.mode == "slow":
            time.sleep(3)
        reply = good_reply(context)
        if Mock.mode == "invented":
            reply["findings"][0]["junction"] = "J7"
        elif Mock.mode == "badref":
            reply["findings"][0]["evidence"] = ["sensor.J0.radar_speed"]
        elif Mock.mode == "late":
            reply["incidents"][0]["time_s"] = 99999
        text = "not json" if Mock.mode == "garbage" else json.dumps(reply)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"response": text}).encode())


class Assistant(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def wait(self, assistant, seconds=5):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and not (assistant.results or assistant.errors):
            time.sleep(0.05)

    def run_mode(self, mode, timeout_s=2.0):
        Mock.mode = mode
        assistant = AnalysisAssistant(self.url, timeout_s=timeout_s)
        self.assertTrue(assistant.submit(CONTEXT))
        self.wait(assistant)
        assistant.close()
        return assistant

    def test_valid_reply_is_accepted_with_provenance(self):
        a = self.run_mode("good")
        self.assertEqual(len(a.results), 1, a.errors)
        self.assertEqual(a.results[0]["run_id"], CONTEXT["run_id"])

    def test_invented_junction_time_or_evidence_rejected(self):
        for mode in ("invented", "badref", "late", "garbage"):
            a = self.run_mode(mode)
            self.assertEqual(a.results, [], mode)
            self.assertTrue(a.errors, mode)

    def test_timeout_is_an_error_not_a_wait(self):
        started = time.monotonic()
        Mock.mode = "slow"
        assistant = AnalysisAssistant(self.url, timeout_s=0.5)
        assistant.submit(CONTEXT)
        self.assertLess(time.monotonic() - started, 0.2, "submit must not block")
        self.wait(assistant, 4)
        self.assertEqual(assistant.results, [])
        self.assertTrue(any("timed out" in e.lower() or "timeout" in e.lower() for e in assistant.errors), assistant.errors)

    def test_absent_server_is_unavailable(self):
        assistant = AnalysisAssistant("http://127.0.0.1:9", timeout_s=0.5)
        self.assertFalse(assistant.available(timeout_s=0.5))

    def test_measured_findings_need_evidence(self):
        reply = good_reply(CONTEXT)
        reply["findings"][0]["evidence"] = []
        with self.assertRaises(AnalysisRejected):
            validate_result(reply, CONTEXT)

    def test_simulation_unaffected_by_a_slow_assistant(self):
        os.environ.setdefault("LIBSUMO_AS_TRACI", "quiet")
        import argparse
        import contextlib
        import io
        import diagnose_corridor as dc
        Mock.mode = "slow"
        reports = []
        for attach in (False, True):
            assistant = AnalysisAssistant(self.url, timeout_s=0.5) if attach else None
            real_step = dc.traci.simulationStep if attach else None
            if attach:
                count = {"n": 0}

                def step(*a, **k):
                    result = real_step(*a, **k)
                    count["n"] += 1
                    if count["n"] % 300 == 0:
                        assistant.submit({**CONTEXT, "partial_time": count["n"]})
                    return result
                dc.traci.simulationStep = step
            args = argparse.Namespace(controller="pressure", route="corridor_routes.rou.xml", seed=11, duration=900,
                                      clearance=True, transit=True, stations=None, output=None, model_dir=None,
                                      occupancy_feature="legacy", graded_exit_capacity=False, clearance_mode=None,
                                      supervisor=None, check_junction_collisions=False, box_clearance=None,
                                      sensing=None, comm_profile=None)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    reports.append(dc.run(args))
            finally:
                if attach:
                    dc.traci.simulationStep = real_step
                    assistant.close()
        keys = ("stopped_vehicle_seconds", "arrived", "actions", "decision_reasons", "phase_seconds")
        self.assertEqual([reports[0][k] for k in keys], [reports[1][k] for k in keys])


if __name__ == "__main__":
    unittest.main(verbosity=2)
