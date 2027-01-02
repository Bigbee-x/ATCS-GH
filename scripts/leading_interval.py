"""Leading pedestrian interval (LPI) for CrossingSafety (26 Nov 2026).

When a crossing's WALK begins, turning movements that cross it are held at
red for ``lpi_s`` seconds, so walkers are already on the crossing (and visible
to drivers) before turning traffic is released. It is a standard field
countermeasure for the conflict this simulation shows most: in the traced runs
54 % of vehicle-pedestrian collisions happened within 3 s of a green start,
when walkers and turning cars set off together and the walker stepped into a
car already over the crossing (docs/corridor-coordination.md).

Rules, so it can never create a new hazard:
* It only delays a *release*: a movement that is already open is never cut.
  The first application of a run has no known previous state and holds nothing.
* It applies to turns (``l``, ``r``, ``t``) that conflict with a crossing whose
  WALK is requested but not yet showing (a box-clearance hold), or whose WALK
  began less than ``lpi_s`` seconds ago; through movements run parallel to their
  WALK crossings and are unaffected.
* The WALK start time is the moment the crossing's applied state turned green,
  so the head start is always real.
* After the head start the turn is released as permissive ``g`` even if walkers
  are on that WALK crossing: drivers yield to people already crossing.
  CrossingSafety stops treating a *walking* crossing's occupancy as a reason to
  hold the release when the interval is on (it still holds for walkers left on
  a crossing whose WALK has ended).

The 26 Nov review found the first version skipped the head start whenever the
WALK itself was box-held, held turns until the crossing emptied, and could cut
the reset's initial green; all three are covered by validate_crossing_safety.py.
"""
from __future__ import annotations

TURNS = ("l", "r", "t")


def update_walk_starts(walk_started: dict, jid: str, state: list, before: str | None,
                       pedestrian_offset: int, crossing_indices, now: float) -> None:
    """Record when each crossing's applied WALK began; forget it when WALK ends."""
    for c in crossing_indices:
        index = pedestrian_offset + c
        green = state[index] in "Gg"
        was_green = before is not None and before[index] in "Gg"
        if green and not was_green:
            walk_started[(jid, c)] = now
        elif not green:
            walk_started.pop((jid, c), None)


def hold_turns(state: list, before: str | None, jid: str, links: dict, conflicts_of: dict,
               walk_started: dict, now: float, lpi_s: float, open_states: str = "GgyY",
               requested: str | None = None, pedestrian_offset: int | None = None,
               deferred: dict | None = None) -> list[int]:
    """Keep not-yet-released turns red during a conflicting crossing's head start.

    ``conflicts_of[index]`` lists the crossing indices a vehicle link crosses.
    ``requested`` is the phase string asked for this second: a crossing whose
    WALK is requested but not applied yet (box-held) also holds its turns.
    ``deferred[(jid, index)]`` collects the crossings each held turn waited for;
    CrossingSafety uses it to release the turn as a yield after the head start.
    Returns the link indices held.
    """
    if lpi_s <= 0 or before is None:
        return []
    held = []
    for index, link in links.items():
        if link["dir"] not in TURNS or state[index] not in "Gg":
            continue
        if before[index] in open_states:
            continue  # already open: never cut a released movement
        waiting = []
        for c in conflicts_of.get(index, ()):
            started = walk_started.get((jid, c))
            pending = (started is None and requested is not None and pedestrian_offset is not None
                       and requested[pedestrian_offset + c] in "Gg")
            if pending or (started is not None and now - started < lpi_s):
                waiting.append(c)
        if waiting:
            state[index] = "r"
            held.append(index)
            if deferred is not None:
                deferred.setdefault((jid, index), set()).update(waiting)
    return held
