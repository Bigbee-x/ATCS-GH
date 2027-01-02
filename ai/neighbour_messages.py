"""Versioned junction-to-junction messages and a deterministic in-process broker.

Schema ``trafiq/neighbour-junction/1`` (docs/corridor-coordination.md). One
message per junction per simulated second. Every value carries its unit in the
field name and every group carries a quality label:

    measured        observed directly by this junction's own sensors
    estimated       derived from measurements plus mapped geometry
    fused           combined from more than one sensor/junction
    unavailable     not observed; the value is None, never a fabricated zero
    simulator_only  read from SUMO state a field sensor cannot provide (oracle)

Clocks: ``sample_time_s`` and ``expires_at_s`` are simulation seconds, the only
clock control may use. ``wall_sent`` is recorded for live latency telemetry and
never affects delivery, expiry or decisions.

Causality: the broker delivers a message no earlier than one simulated second
after its sample, and every junction decides from the messages delivered before
its decision instant. A neighbour's decision at time t is therefore visible no
earlier than t + 1 s (in the ``signal`` block of its next message), so the
junctions' simultaneous decisions never depend on one another.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
import random
import time

SCHEMA = "trafiq/neighbour-junction/1"
QUALITY = ("measured", "estimated", "fused", "unavailable", "simulator_only")
JUNCTION_IDS = ("J0", "J1", "J2")
NEIGHBOURS = {"J0": ("J1",), "J1": ("J0", "J2"), "J2": ("J1",)}
PUBLISH_PERIOD_S = 1.0
MESSAGE_TTL_S = 3.5          # a 1 Hz stream may lose two messages before it expires
MIN_LATENCY_S = 1.0          # causal floor: never deliverable in the tick it was sampled
PHASES = ("NS_THROUGH", "NS_LEFT", "NS_YELLOW", "EW_THROUGH", "EW_LEFT", "EW_YELLOW")


class MessageError(ValueError):
    """A message that must not be used for control."""


def network_digest(path: Path | None = None) -> str:
    path = path or Path(__file__).resolve().parents[1] / "simulation/corridor.net.xml"
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _finite(value, name, low=0.0, high=math.inf, allow_none=False):
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise MessageError(f"{name} must be a finite number")
    if not low <= value <= high:
        raise MessageError(f"{name}={value} outside [{low}, {high}]")
    return float(value)


def _quality(block, name):
    quality = block.get("quality")
    if quality not in QUALITY:
        raise MessageError(f"{name} has no valid quality label")
    return quality


def validate(message: dict, *, map_version: str) -> dict:
    """Structural and semantic checks; returns the message or raises MessageError."""
    if not isinstance(message, dict) or message.get("schema") != SCHEMA:
        raise MessageError("Unknown message schema")
    if message.get("map_version") != map_version:
        raise MessageError("Message map version does not match this junction's network")
    sender = message.get("sender")
    if sender not in JUNCTION_IDS:
        raise MessageError("Unknown sender")
    if not isinstance(message.get("session"), str) or not message["session"]:
        raise MessageError("Missing session identity")
    if type(message.get("sequence")) is not int or message["sequence"] < 0:
        raise MessageError("Missing sequence number")
    sample = _finite(message.get("sample_time_s"), "sample_time_s")
    expires = _finite(message.get("expires_at_s"), "expires_at_s")
    if expires <= sample or expires - sample > 60:
        raise MessageError("Invalid expiry")
    signal = message.get("signal")
    if not isinstance(signal, dict) or signal.get("phase") not in PHASES:
        raise MessageError("Missing actual signal phase")
    _finite(signal.get("elapsed_s"), "signal.elapsed_s")
    _finite(signal.get("earliest_change_s"), "signal.earliest_change_s")
    if signal.get("quality") != "measured":
        raise MessageError("Signal state must be the controller's own measurement")
    intention = signal.get("intention")
    if intention is not None:
        if not isinstance(intention, dict) or intention.get("basis") != "tentative":
            raise MessageError("A service intention must be labelled tentative")
        for phase, window in intention.get("windows", {}).items():
            if phase not in PHASES:
                raise MessageError("Unknown intention phase")
            start = _finite(window.get("start_s"), "intention start")
            end = _finite(window.get("end_s"), "intention end")
            if end < start:
                raise MessageError("Intention window ends before it starts")
    for arm in message.get("approaches", []):
        _quality(arm, "approach")
        for key in ("queue_vehicles", "detected_vehicles", "oldest_wait_s", "discharge_veh_per_h",
                    "inflow_veh_per_h", "coverage_m"):
            _finite(arm.get(key), f"approach.{key}", allow_none=arm["quality"] == "unavailable")
        if not isinstance(arm.get("edge"), str):
            raise MessageError("Approach edge missing")
    for segment in message.get("link_segments", []):
        _quality(segment, "link segment")
        if not isinstance(segment.get("edge"), str):
            raise MessageError("Segment edge missing")
        start = _finite(segment.get("from_m"), "segment.from_m")
        end = _finite(segment.get("to_m"), "segment.to_m")
        if end <= start:
            raise MessageError("Empty or reversed segment")
        unavailable = segment["quality"] == "unavailable"
        for key in ("vehicles", "halted", "occupied_m"):
            _finite(segment.get(key), f"segment.{key}", allow_none=unavailable)
        _finite(segment.get("tail_from_start_m"), "segment.tail_from_start_m", allow_none=True)
        detail = segment.get("vehicles_detail", [])
        if not isinstance(detail, list) or (unavailable and detail):
            raise MessageError("Segment vehicle detail must be a list, empty when unavailable")
        for row in detail:
            if not isinstance(row, list) or len(row) != 3:
                raise MessageError("Segment vehicle detail rows are [position_m, speed_ms, spacing_m]")
            if not start - 0.01 <= _finite(row[0], "detail.position") <= end + 0.01:
                raise MessageError("Segment vehicle outside the owned segment")
            _finite(row[1], "detail.speed", high=40)
            _finite(row[2], "detail.spacing", high=30)
        if not unavailable and len(detail) != segment["vehicles"]:
            raise MessageError("Segment vehicle count and detail disagree")
    for forecast in message.get("outbound_forecast", []):
        if forecast.get("quality") != "estimated" or forecast.get("towards") not in JUNCTION_IDS:
            raise MessageError("A forecast must be an estimate for a known junction")
        window = forecast.get("arrival_window_s")
        if not isinstance(window, list) or len(window) != 2 or _finite(window[1], "forecast end") < _finite(window[0], "forecast start"):
            raise MessageError("Forecast arrival window is invalid")
        _finite(forecast.get("count"), "forecast.count", high=500)
        _finite(forecast.get("confidence"), "forecast.confidence", high=1.0)
    for group in message.get("departures", []):
        _quality(group, "departure group")
        if group.get("towards") not in JUNCTION_IDS or not isinstance(group.get("edge"), str):
            raise MessageError("Departure group needs a destination junction and edge")
        _finite(group.get("count"), "departure.count", high=200)
        first = _finite(group.get("first_crossed_s"), "departure.first_crossed_s")
        last = _finite(group.get("last_crossed_s"), "departure.last_crossed_s")
        if last < first:
            raise MessageError("Departure window reversed")
        _finite(group.get("mean_speed_ms"), "departure.mean_speed_ms", high=40)
    for disruption in message.get("disruptions", []):
        _quality(disruption, "disruption")
        if disruption.get("kind") not in ("pedestrian_clearance", "boarding"):
            raise MessageError("Unknown disruption kind")
    return message


def encode(message: dict) -> str:
    return json.dumps(message, sort_keys=True, separators=(",", ":"))


def decode(text: str) -> dict:
    try:
        return json.loads(text)
    except (TypeError, ValueError) as error:
        raise MessageError("Undecodable message") from error


@dataclass
class CommProfile:
    """Deterministic link behaviour. Latency and expiry use simulation seconds."""
    name: str = "ideal"
    latency_s: float = MIN_LATENCY_S
    jitter_s: float = 0.0
    drop_probability: float = 0.0
    duplicate_probability: float = 0.0
    outages: list = field(default_factory=list)   # [(sender|None, start_s, end_s)]
    restarts: list = field(default_factory=list)  # [(sender, time_s)] session changes

    def __post_init__(self):
        if self.latency_s < MIN_LATENCY_S:
            raise ValueError("Latency below one simulated second would let a junction see a same-tick sample")
        for p in (self.drop_probability, self.duplicate_probability):
            if not 0 <= p <= 1:
                raise ValueError("Probabilities must be within [0, 1]")


PROFILES = {
    "ideal": CommProfile("ideal"),
    # Late but complete: two to four seconds, so messages are often reordered.
    "delayed": CommProfile("delayed", latency_s=2.0, jitter_s=2.0),
    # 30 % loss, 10 % duplicates and 0-2 s jitter.
    "lossy": CommProfile("lossy", latency_s=1.0, jitter_s=2.0, drop_probability=0.3, duplicate_probability=0.1),
    # Each link loses all messages for long windows, and J1 restarts once.
    "outage": CommProfile("outage", outages=[("J1", 1800.0, 2400.0), ("J0", 3600.0, 3900.0),
                                              ("J2", 5000.0, 5600.0)], restarts=[("J1", 2400.0)]),
}


class InProcessBroker:
    """Deterministic simulated transport between neighbouring junctions.

    Delivery order is (delivery time, sender, sequence, copy), independent of
    publish order or wall-clock timing. Random loss/jitter/duplication use one
    seeded RNG per directed link, so adding a link never perturbs another.
    """
    def __init__(self, profile: CommProfile | str = "ideal", seed: int = 0):
        self.profile = PROFILES[profile] if isinstance(profile, str) else profile
        self.rng = {(a, b): random.Random(f"{seed}:{self.profile.name}:{a}->{b}")
                    for a, targets in NEIGHBOURS.items() for b in targets}
        self.queue = []
        self.stats = {"published": 0, "dropped": 0, "duplicated": 0, "delivered": 0, "wall_latency_ms": []}

    def _in_outage(self, sender, now):
        return any((who is None or who == sender) and start <= now < end
                   for who, start, end in self.profile.outages)

    def publish(self, message: dict, now: float) -> None:
        sender = message["sender"]
        self.stats["published"] += 1
        text = encode(message)
        for target in NEIGHBOURS[sender]:
            rng = self.rng[(sender, target)]
            # Draw every random number on every publish, so outcomes on one
            # link do not depend on whether earlier messages were dropped.
            drop, duplicate = rng.random(), rng.random()
            jitter = [rng.random() for _ in range(2)]
            if self._in_outage(sender, now) or drop < self.profile.drop_probability:
                self.stats["dropped"] += 1
                continue
            copies = 2 if duplicate < self.profile.duplicate_probability else 1
            self.stats["duplicated"] += copies - 1
            for copy in range(copies):
                delay = self.profile.latency_s + self.profile.jitter_s * jitter[copy]
                due = now + max(MIN_LATENCY_S, math.ceil(delay))
                self.queue.append((due, sender, message["sequence"], copy, target, text, time.perf_counter()))

    def deliver(self, receiver: str, now: float) -> list[dict]:
        ready = sorted(m for m in self.queue if m[4] == receiver and m[0] <= now)
        self.queue = [m for m in self.queue if not (m[4] == receiver and m[0] <= now)]
        out = []
        for _due, _sender, _seq, _copy, _target, text, wall in ready:
            self.stats["delivered"] += 1
            self.stats["wall_latency_ms"].append((time.perf_counter() - wall) * 1000)
            out.append(decode(text))
        return out


@dataclass
class NeighbourState:
    message: dict | None = None
    session: str | None = None
    sequence: int = -1
    rejected: int = 0
    duplicates: int = 0
    out_of_order: int = 0
    restarts: int = 0


class NeighbourView:
    """What one junction knows about its neighbours, from delivered messages only.

    Accepts the newest valid message per neighbour. A new session (restart)
    replaces the old one only if its sample is not older than the last accepted
    sample. Status is ``fresh`` until expiry, then ``stale`` (kept for audit,
    never used as current), or ``unavailable`` if nothing valid arrived.
    """
    def __init__(self, owner: str, map_version: str):
        self.owner = owner
        self.map_version = map_version
        self.state = {n: NeighbourState() for n in NEIGHBOURS[owner]}
        self.errors: list[str] = []

    def accept(self, messages: list[dict], now: float) -> None:
        for message in messages:
            try:
                validate(message, map_version=self.map_version)
            except MessageError as error:
                self.errors.append(str(error))
                sender = message.get("sender") if isinstance(message, dict) else None
                if sender in self.state:
                    self.state[sender].rejected += 1
                continue
            sender = message["sender"]
            if sender not in self.state:
                self.errors.append(f"{sender} is not a neighbour of {self.owner}")
                continue
            entry = self.state[sender]
            if message["sample_time_s"] > now:
                entry.rejected += 1
                self.errors.append("Message sampled in the future")
                continue
            if message["session"] != entry.session:
                last = entry.message["sample_time_s"] if entry.message else -math.inf
                if message["sample_time_s"] < last:
                    entry.out_of_order += 1  # a late message from a superseded session
                    continue
                entry.restarts += entry.session is not None
                entry.session, entry.sequence, entry.message = message["session"], message["sequence"], message
                continue
            if message["sequence"] == entry.sequence:
                entry.duplicates += 1
            elif message["sequence"] < entry.sequence:
                entry.out_of_order += 1
            else:
                entry.sequence, entry.message = message["sequence"], message

    def status(self, neighbour: str, now: float) -> str:
        message = self.state[neighbour].message
        if message is None:
            return "unavailable"
        return "fresh" if now <= message["expires_at_s"] else "stale"

    def current(self, neighbour: str, now: float) -> dict | None:
        """The neighbour's latest message if it has not expired, else None."""
        return self.state[neighbour].message if self.status(neighbour, now) == "fresh" else None

    def age(self, neighbour: str, now: float) -> float | None:
        message = self.state[neighbour].message
        return None if message is None else now - message["sample_time_s"]

    def summary(self, now: float) -> dict:
        return {n: {"status": self.status(n, now), "age_s": self.age(n, now), "session": s.session,
                    "sequence": s.sequence, "rejected": s.rejected, "duplicates": s.duplicates,
                    "out_of_order": s.out_of_order, "restarts": s.restarts}
                for n, s in self.state.items()}
