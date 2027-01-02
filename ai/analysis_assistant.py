"""Optional, asynchronous, read-only run analysis through a local Ollama model.

The assistant summarises measured congestion, explains recorded controller
decisions and flags possible incidents for a person to investigate. It has no
signal authority: it receives copies of recorded data, never a controller,
environment or TraCI handle, and nothing in the control path waits for it.
If Ollama or the model is missing, slow or wrong, analysis is skipped.

Every result must reference the actual run and use the evidence identifiers
given in its context. Findings are either ``measured`` (each must cite at
least one evidence id that exists) or ``hypothesis`` (an explanation to check,
never presented as fact). Output that names an unknown junction, a time
outside the run or a missing evidence id is rejected, not repaired.
"""
from __future__ import annotations

import json
import queue
import threading
import time
import urllib.error
import urllib.request

DEFAULT_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "llama3.1:8b"
JUNCTIONS = ("J0", "J1", "J2")
KINDS = ("measured", "hypothesis")


class AnalysisRejected(ValueError):
    pass


def build_context(report: dict, decisions: list[dict] | None = None, max_decisions: int = 40) -> dict:
    """Compact, factual context from a diagnose_corridor report (and optional decisions).

    Each fact gets a stable evidence id the model must cite.
    """
    run_id = f"{report.get('route')}|seed={report.get('seed')}|controller={report.get('controller')}"
    evidence = {
        "run.mean_stopped_vehicles": report.get("mean_stopped_vehicles"),
        "run.arrived": report.get("arrived"),
        "run.unfinished_in_network": report.get("unfinished_in_network"),
        "run.not_yet_inserted": report.get("not_yet_inserted"),
        "run.pedestrian_collision_events": report.get("pedestrian_collision_events"),
        "run.vehicle_collision_events": report.get("vehicle_collision_events"),
        "run.max_pedestrian_wait_seconds": report.get("max_pedestrian_wait_seconds"),
    }
    for edge, seconds in (report.get("approach_stopped_seconds") or {}).items():
        evidence[f"approach.{edge}.mean_stopped"] = round(seconds / max(report.get("duration", 1), 1), 2)
    for edge, seconds in (report.get("spillback_seconds") or {}).items():
        evidence[f"link.{edge}.spillback_seconds"] = seconds
    for index, event in enumerate(report.get("collision_events") or []):
        evidence[f"event.{index}"] = {k: event.get(k) for k in ("time", "last_seen", "type", "lane", "collider", "victim")}
    for jid, reasons in (report.get("decision_reasons") or {}).items():
        evidence[f"reasons.{jid}"] = reasons
    for decision in (decisions or [])[:max_decisions]:
        evidence[f"decision.{decision['junction']}@{int(decision['time'])}"] = {
            k: decision.get(k) for k in ("reason", "requested_phase", "applied_action", "pressure")}
    return {"run_id": run_id, "duration_s": report.get("duration"), "junctions": list(JUNCTIONS),
            "settings": {k: report.get(k) for k in ("clearance_mode", "box_clearance_s", "supervisor",
                                                     "sensing_profile", "occupancy_feature")},
            "evidence": evidence}


PROMPT = """You analyse a recorded traffic simulation for an engineer. Use ONLY the JSON context.
Return one JSON object, nothing else, with keys:
  "run_id": the context's run_id, exactly;
  "summary": two sentences about measured congestion;
  "findings": list of {{"junction": one of {junctions} or "corridor", "time_s": number or null,
                        "kind": "measured" or "hypothesis", "statement": text,
                        "evidence": list of evidence ids from the context}};
  "incidents": list of {{"junction": ..., "time_s": number, "statement": text, "evidence": [ids]}}.
A "measured" finding must cite at least one evidence id. Explanations you cannot prove from the
evidence are "hypothesis". Never invent numbers, junctions, times or sensor values.
CONTEXT:
{context}"""


def validate_result(result: dict, context: dict) -> dict:
    if not isinstance(result, dict) or result.get("run_id") != context["run_id"]:
        raise AnalysisRejected("Result does not reference this run")
    if not isinstance(result.get("summary"), str) or not result["summary"].strip():
        raise AnalysisRejected("Missing summary")
    duration = context.get("duration_s") or 0
    known = set(context["evidence"])
    for group in ("findings", "incidents"):
        items = result.get(group, [])
        if not isinstance(items, list):
            raise AnalysisRejected(f"{group} must be a list")
        for item in items:
            if not isinstance(item, dict) or item.get("junction") not in (*JUNCTIONS, "corridor"):
                raise AnalysisRejected(f"{group}: unknown junction")
            moment = item.get("time_s")
            if moment is not None and (isinstance(moment, bool) or not isinstance(moment, (int, float))
                                       or not 0 <= moment <= duration):
                raise AnalysisRejected(f"{group}: time outside the run")
            cited = item.get("evidence", [])
            if not isinstance(cited, list) or any(e not in known for e in cited):
                raise AnalysisRejected(f"{group}: cites evidence that is not in the context")
            if group == "findings" and item.get("kind") not in KINDS:
                raise AnalysisRejected("Finding must be measured or hypothesis")
            if (group == "incidents" or item.get("kind") == "measured") and not cited:
                raise AnalysisRejected(f"{group}: measured statements need evidence")
            if not isinstance(item.get("statement"), str):
                raise AnalysisRejected(f"{group}: statement missing")
    return result


class AnalysisAssistant:
    """Background worker; ``submit`` never blocks the caller."""

    def __init__(self, url: str = DEFAULT_URL, model: str = DEFAULT_MODEL, timeout_s: float = 30.0):
        self.url, self.model, self.timeout_s = url.rstrip("/"), model, float(timeout_s)
        self.jobs: queue.Queue = queue.Queue(maxsize=8)
        self.results: list[dict] = []
        self.errors: list[str] = []
        self._worker = threading.Thread(target=self._run, name="trafiq-analysis", daemon=True)
        self._worker.start()

    def available(self, timeout_s: float = 2.0) -> bool:
        try:
            with urllib.request.urlopen(f"{self.url}/api/tags", timeout=timeout_s) as response:
                tags = json.loads(response.read().decode())
            return any(m.get("name", "").split(":")[0] == self.model.split(":")[0] for m in tags.get("models", []))
        except (OSError, ValueError, urllib.error.URLError):
            return False

    def submit(self, context: dict) -> bool:
        """Queue a copy of the context; drop it (returning False) if the queue is full."""
        try:
            self.jobs.put_nowait(json.loads(json.dumps(context)))
            return True
        except queue.Full:
            self.errors.append("analysis queue full; context dropped")
            return False

    def _run(self):
        while True:
            context = self.jobs.get()
            if context is None:
                return
            started = time.monotonic()
            try:
                body = json.dumps({"model": self.model, "stream": False, "format": "json",
                                   "options": {"temperature": 0},
                                   "prompt": PROMPT.format(junctions=list(JUNCTIONS),
                                                           context=json.dumps(context, sort_keys=True))}).encode()
                request = urllib.request.Request(f"{self.url}/api/generate", data=body,
                                                 headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                    raw = json.loads(response.read().decode())
                result = validate_result(json.loads(raw.get("response", "")), context)
                self.results.append({"run_id": context["run_id"], "latency_s": round(time.monotonic() - started, 2),
                                     "model": self.model, "result": result})
            except (OSError, ValueError, urllib.error.URLError, AnalysisRejected) as error:
                self.errors.append(f"{type(error).__name__}: {error}")

    def close(self, wait_s: float = 0.0):
        try:
            self.jobs.put_nowait(None)
        except queue.Full:
            pass
        if wait_s:
            self._worker.join(wait_s)
