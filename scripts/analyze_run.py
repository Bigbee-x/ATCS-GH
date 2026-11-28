#!/usr/bin/env python3
"""Optional Ollama analysis of a recorded corridor run (read-only, advisory).

    .venv/bin/python3 scripts/analyze_run.py --report RUN.json [--trace RUN.trace.jsonl] \
        [--model llama3.1:8b] [--url http://127.0.0.1:11434] [--timeout 60]

Writes RUN.analysis.json next to the report. If Ollama or the model is not
available, it says so and exits 0 without analysis: nothing else depends on it.
The output distinguishes measured findings (each citing evidence ids from the
run) from hypotheses; it never feeds back into signal control.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ai"))
from analysis_assistant import AnalysisAssistant, DEFAULT_MODEL, DEFAULT_URL, build_context  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--report", required=True)
    parser.add_argument("--trace", help="trace_corridor.py JSONL; decisions are added as evidence")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--timeout", type=float, default=60.0)
    args = parser.parse_args()
    report = json.loads(Path(args.report).read_text())
    decisions = []
    if args.trace:
        for line in Path(args.trace).read_text().splitlines():
            row = json.loads(line)
            if row.get("kind") == "decision" and row.get("decisions"):
                for jid, d in row["decisions"].items():
                    if d.get("reason") not in ("minimum_green",):
                        decisions.append({"junction": jid, "time": row["t"], **d})
    assistant = AnalysisAssistant(args.url, args.model, timeout_s=args.timeout)
    if not assistant.available():
        print(json.dumps({"analysis": "skipped", "reason": f"Ollama model {args.model} not reachable at {args.url}"}))
        return
    context = build_context(report, decisions)
    assistant.submit(context)
    deadline = time.monotonic() + args.timeout + 5
    while time.monotonic() < deadline and not (assistant.results or assistant.errors):
        time.sleep(0.2)
    assistant.close()
    out = Path(args.report).with_suffix(".analysis.json")
    payload = {"context_run_id": context["run_id"], "results": assistant.results, "errors": assistant.errors,
               "note": "Advisory analysis; measured findings cite evidence ids, hypotheses are unverified."}
    out.write_text(json.dumps(payload, indent=2) + "\n")
    print(json.dumps({"written": str(out), "accepted": len(assistant.results), "rejected": assistant.errors}))


if __name__ == "__main__":
    main()
