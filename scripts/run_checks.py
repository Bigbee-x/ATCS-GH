#!/usr/bin/env python3
"""Run corridor checks as bounded subprocesses with one log per check.

Exit codes alone are not trusted: a failed Godot coroutine can leave the
process alive or exit 0. Every log is scanned and script/assertion errors are
reported separately from the two known benign macOS/Godot shutdown warnings.

    python scripts/run_checks.py --output logs/RUN/checks preflight
    python scripts/run_checks.py --output logs/RUN/checks python godot
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
PY = str(ROOT / ".venv/bin/python3") if (ROOT / ".venv/bin/python3").exists() else sys.executable
GODOT = os.environ.get("GODOT", "/Applications/Godot 4.6.3.app/Contents/MacOS/Godot")

PYTHON_CHECKS = {
    "geometry_export": ([PY, "scripts/export_corridor_geometry.py", "--check"], 120),
    "deployment_contracts": ([PY, "scripts/validate_deployment_contracts.py"], 600),
    "corridor_control": ([PY, "scripts/validate_corridor_control.py"], 600),
    "occupancy": ([PY, "scripts/validate_occupancy.py"], 600),
    "crossing_safety": ([PY, "scripts/validate_crossing_safety.py"], 1800),
    "trotro_service": ([PY, "scripts/validate_trotro_service.py"], 900),
    "neighbour_messages": ([PY, "scripts/validate_neighbour_messages.py"], 900),
    "coordinated_control": ([PY, "scripts/validate_coordinated_control.py"], 1800),
    "visual_independence": ([PY, "scripts/validate_visual_independence.py"], 1800),
    "analysis_assistant": ([PY, "scripts/validate_analysis_assistant.py"], 300),
}
GODOT_CHECKS = {name: (name, timeout) for name, timeout in (
    ("validate_metric_corridor", 240), ("validate_corridor_launcher", 180),
    ("validate_city_expansion", 300), ("validate_zoning", 300), ("validate_street_details", 300),
    ("validate_corridor_hud", 240), ("validate_transit", 300), ("validate_crossings", 300),
    ("validate_airport_weather", 300), ("validate_drone", 300), ("validate_live_traffic", 600))}
GROUPS = {
    "preflight": ["geometry_export", "deployment_contracts", "corridor_control", "occupancy",
                  "validate_metric_corridor", "validate_corridor_launcher", "validate_city_expansion",
                  "validate_zoning", "validate_street_details"],
    "python": list(PYTHON_CHECKS),
    "godot": list(GODOT_CHECKS),
}
# Seen on every macOS headless run; recorded, never counted as test failures.
BENIGN = (re.compile(r"get_system_ca_certificates"), re.compile(r'Condition "ret != noErr" is true'),
          re.compile(r"ObjectDB instances leaked at exit"), re.compile(r"^\s+at: (cleanup|get_system_ca)"))
FAILURE = re.compile(r"SCRIPT ERROR|Parse Error|Traceback \(most recent call last\)|AssertionError|"
                     r"^ERROR:|FAILED|Failed to load script|Invalid call|Invalid access")


def classify(text: str) -> dict:
    benign, failures = [], []
    lines = text.splitlines()
    for number, line in enumerate(lines):
        if any(p.search(line) for p in BENIGN):
            benign.append(line.strip())
            continue
        if FAILURE.search(line):
            context = [line.strip()] + [l.strip() for l in lines[number + 1:number + 3] if l.startswith("   at:")]
            failures.append(" | ".join(context))
    return {"benign_warnings": benign, "error_lines": failures}


def run_one(name: str, output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    log = output / f"{name}.log"
    if name in PYTHON_CHECKS:
        command, timeout = PYTHON_CHECKS[name]
        if not (ROOT / command[1]).exists():
            return {"name": name, "status": "missing", "command": command}
        env = {**os.environ, "OMP_NUM_THREADS": "1"}
    else:
        tool, timeout = GODOT_CHECKS[name]
        godot_log = Path("/private/tmp") / f"trafiq-{output.parent.name}-{name}-{int(time.time())}.log"
        command = [GODOT, "--headless", "--path", "visualizer", "--log-file", str(godot_log),
                   "--script", f"res://tools/{tool}.gd"]
        env = {**os.environ, "TMPDIR": "/private/tmp"}
    started = time.monotonic()
    with log.open("w") as handle:
        process = subprocess.Popen(command, cwd=ROOT, stdout=handle, stderr=subprocess.STDOUT,
                                   env=env, start_new_session=True)
        try:
            code = process.wait(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            code, timed_out = None, True
    text = log.read_text(errors="replace")
    result = {"name": name, "command": command, "exit_code": code, "timed_out": timed_out,
              "seconds": round(time.monotonic() - started, 1), "log": str(log.relative_to(ROOT)),
              **classify(text)}
    result["status"] = ("timeout" if timed_out else "fail" if code or result["error_lines"] else "pass")
    tail = [l for l in text.splitlines() if l.strip()][-3:]
    result["tail"] = tail
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True)
    parser.add_argument("checks", nargs="+", help="Check names or groups: " + ", ".join(GROUPS))
    args = parser.parse_args()
    names = []
    for item in args.checks:
        for name in GROUPS.get(item, [item]):
            if name not in PYTHON_CHECKS and name not in GODOT_CHECKS:
                parser.error(f"Unknown check {name}")
            if name not in names:
                names.append(name)
    output = Path(args.output).resolve()
    results = []
    for name in names:
        result = run_one(name, output)
        results.append(result)
        print(json.dumps({k: result.get(k) for k in ("name", "status", "exit_code", "seconds", "error_lines")}),
              flush=True)
    summary = {"checks": results, "passed": sum(r["status"] == "pass" for r in results),
               "failed": [r["name"] for r in results if r["status"] not in ("pass",)]}
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({"passed": summary["passed"], "failed": summary["failed"]}))
    sys.exit(1 if summary["failed"] else 0)


if __name__ == "__main__":
    main()
