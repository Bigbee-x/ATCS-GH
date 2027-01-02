# Corridor coordination work — progress note (started 25 Nov 2026)

Working note for the diagnosis → communication → coordinated control → cooperative
training task (`docs/corridor-next-session-prompt.md`). Update it at every milestone
boundary so work can resume after a context limit. Evidence lives in
`logs/corridor-coordination-20261125/` (gitignored). Nothing is committed or pushed.

## M0 — baseline (done 25 Nov)

- Workspace: branch `feat/visualizer-junction-hardware`, HEAD `7f7ffad`, clean tree
  (all earlier work was committed on 21 Nov; the "uncommitted work" note in the
  handoff prompt no longer applies). No AGENTS.md. No other session running.
- Environment: Python 3.11.16, Torch 2.14.1, NumPy 2.4.6, eclipse-sumo and libsumo
  1.27.1, Godot 4.6.3 at `/Applications/Godot 4.6.3.app`. Apple M3, 8 cores, 8 GB.
  Ollama is **not installed**. An unrelated `python -m doorman` listens on
  127.0.0.1:8765 (the server's default port): use another port for live checks and
  never kill it.
- Manifest: `m0/manifest-before.json` (`scripts/workspace_manifest.py`, separate
  control/network/services/models/presentation digests). Shipped checkpoints match
  the handoff hashes (J0 7b5132…, J1 2b666e…, J2 82fc76…). Network, routes,
  stations and audited control sources match the 16 Nov review; `tsh1_interface.py`
  lost only its single-junction code (18 Nov).
- Preflight (`scripts/run_checks.py preflight`): 9/9 pass, including
  `validate_street_details.gd` — the ambient-walker test was already reconciled on
  17 Nov (`ea9e7ae`): it asserts no decorative walkers and checks SUMO-packet actors.
- Reproduction (`m0/reproduce/`, exact handoff commands): all three cases match the
  16 Nov review in every reported field, including the 300 s series. ~8 s per 2-hour
  libsumo run. Traced reruns (`scripts/trace_corridor.py`, read-only, `--expect`
  verified identical) are in `m0/trace/`.

## Root causes found (M0 traces)

1. **Morning 20261121 minimum-gap event (3771–3782 s, ACH_J2toJ1_1)** — a chain:
   left-turner `f_N2E1.39` waits at the head of shared lane 2 (through/left/U-turn,
   protected-left only) → through car `f_N2S.132` changes into lane 1 at 3770 s,
   2.83 m behind right-turner `f_N2W1.26` (0.67 m from the line, 7.7 m/s, fresh `g`)
   → at 3771 s a pedestrian occupies crossing c3 **during its own WALK** and
   `CrossingSafety.apply` switches the permissive right turn `g → r` with no yellow
   → the right-turner stops from 7.7 m/s in one step (−7.7 m/s², beyond its 4.5
   comfortable decel) → follower ends at 0.69 m bumper gap (< 2.5 m minGap, no
   overlap). Both lanes of J1's north approach discharge nothing for ~11 s.
   Across the three traces the guard makes ~1,000 abrupt `g → r` changes per run,
   14–26 with a moving vehicle inside its comfortable stopping distance.
2. **Evening 20261121 stopped-vehicle regression (98.87 vs fixed 91.17)** — the
   supervisor's `serve_waiting_approach` rule (`MAX_DEMAND_AGE = 90 s`) fires on
   every phase once demand saturates, pre-empting each green at the 10 s minimum.
   At J0 it is the reason for 409–448 decisions per run versus 15–42 DQN-chosen
   decisions; greens average ~12–13 s (fixed: 32 s N–S through), so yellow consumes
   ~19 % of the time and the heavy southbound movement (40–58 queued) receives the
   same 12 s as a left turn with 3–7 vehicles. The 279 m J1→J0 link fills from
   ~1800 s and spills back into J1 (J0 north approach 241k stopped veh-s vs 41k
   fixed; J1 north 152k vs 52k). Adaptive completes 28 more trips because the fixed
   timer starves J0's 1.2–1.5 km side streets (unfinished mean age 728 s vs 397 s).
3. Structural: shared through/left lanes with protected-only lefts block through
   traffic behind a waiting left-turner (lane 2 everywhere; single-lane side arms).
   This is network/phase design, not a runtime defect; controllers must account for
   head-of-lane movement (the supervisor already does via `serviceable`).

## Decisions

- Guard: correct as a runtime defect (like the 14 Nov right-turn yellow fix): an
  open link never goes green→red without yellow; occupied crossings still hold the
  *release* of conflicting greens; open turns are demoted to permissive `g`.
  Legacy behaviour stays selectable to reproduce historical evidence.
- Supervisor ageing: selectable revision, evaluated; default unchanged until gates.

## M1 — corrections (done 26 Nov)

- `crossing_safety.py`: `mode="hold_release"` (default; `legacy_abrupt_red` exact
  historical parity verified on all three cases) and `box_clearance_s=3.0`
  (default; conflict matrix from net.xml `<request foes>`, rightmost bit = link 0;
  a release, including WALK, waits ≤3 s while a conflicting vehicle is in the box).
- Counterfactual: legacy until 3770 s then hold_release → the morning min-gap event
  disappears; the right-turner yields inside the box at ≤4.3 m/s².
- `corridor_controller.py`: `supervisor="shipped"` (default) or `"bounded_service"`
  (ageing may pre-empt a discharging green only after PROTECTED_SERVICE =
  fixed plan 37/12/22/8 s). Mixed: better on average, regresses some morning cases.
- `diagnose_corridor.py`: `--clearance-mode`, `--box-clearance`, `--supervisor`,
  `--check-junction-collisions` (detection only; verified identical traffic), plus
  read-only outcome metrics (pedestrian waiting, time loss for completed and
  unfinished trips, spillback seconds, per-approach stops, collision types).
- New tools: `benchmark_corridor.py` (ledger suites, semantic-input cache, bootstrap
  CIs, gates incl. pedestrian non-regression, holdout freeze), `build_seed_ledger.py`
  + `docs/corridor-seed-ledger.json` (313 seen seeds + code families; reserved
  `tuning_20261125` 3/scenario and `holdout_20261125` 5/scenario), `trace_corridor.py`.
- Known 22 cases (`m1/bench`, `m1/bench-box`), mean stopped vehicles:
  legacy guard fixed 72.56 / shipped 52.33; corrected guard 56.19 / 39.73;
  + box clearance 56.84 / 40.03 (bounded 36.42). Lane min-gap events: 0 with the
  corrected guard. Junction collision: 1 (shipped, evening 20261123) → 0 with box.
  Pedestrian collisions (newly measured, pre-existing in every configuration):
  fixed ~104–109, shipped 58–73 per 22 runs; `jmCrossingGap=3.0` in the vType is a
  partial contributor (10 m halves some cases, not others). Not changed: demand
  version decision for the user.
- Morning is the weak case: shipped vs fixed 0.74–1.03 (fails in 2/22 with box).
  Per-case results move ±10–15 % with small runtime changes (chaotic dynamics).

## M2 — communication and coordinated control (done 26 Nov)

- `ai/neighbour_messages.py`: schema `trafiq/neighbour-junction/1`, `validate()`,
  `CommProfile` (ideal/delayed/lossy/outage; latency floor 1 s), deterministic
  `InProcessBroker`, `NeighbourView` (fresh/stale/unavailable; duplicates,
  reordering, restarts; expired data is never "current").
- `ai/corridor_sensing.py`: `ideal` (simulator oracle), `tsh1_200m`, `tsh1_degraded`
  (120 m, 10 % loss; assumptions). SUMO blinkers: right-turners 100 % lit within
  50 m, left ~100 % within 25 m → indicator within 35 m, else measured lane split.
- `ai/pressure_controller.py`: capacity-aware pressure + `CoordinationLayer`
  (sense → deliver → publish each second; decisions see only samples ≤ t−1).
  Design iterations on the tuning seeds (all recorded in `m2/bench-v1..v4`):
  v1 textbook (−downstream queue, absolute margin) 1.52× fixed; v2 fixed slow-queue
  undercount but still 2.0×; v3 gap-out arbitration 0.95× (off-peak solved);
  v4 shared-lane backlog credit 0.52× fixed / 0.88× shipped. The J0 west arm is a
  single shared lane: without backlog credit it looked empty to every phase.
- Guard correction 3 (26 Nov): phantom yellows. The env's yellow strings turn every
  link on the axis yellow, including red through movements after a protected left;
  the guard now shows yellow only on links that were green. This removed every
  junction (through vs opposing left) collision seen in the stress runs and the
  shipped tuning run. Runtime label `runtime_v3` = hold_release + phantom fix + box.
- Tests: `validate_neighbour_messages.py` (17, incl. SUMO outage/restart, causality
  ≥1 s, fallback, legal transitions), `validate_coordinated_control.py` (14),
  `validate_crossing_safety.py` (new contract + legacy parity + fake-TraCI unit),
  `validate_visual_independence.py` (replay of shipped DQN and coordinated, restyled
  copy identical, live socket-TraCI 50×/fast vs 8×/slow client identical).
- Findings (tuning + stress, runtime_v2): communication adds nothing measurable
  (±1 %) with ideal or 200 m sensing; faults (delay, 30 % loss, outage+restart) do
  not degrade it. Short links never spill back under the pressure family (0 s);
  the shipped DQN spills back (3292 link-s) and breaks down under heavy pedestrians.

## M4 plan — declared 26 Nov before any training run

- Question: can a learned policy on capacity-aware features use neighbour
  messages where the hand-written rule could not, under realistic sensing?
- Learner: `ai/cooperative_policy.py` (schema `trafiq_pressure_features_v1`, 53
  inputs incl. per-neighbour freshness masks; bundle `trafiq-cooperative-bundle/1`,
  not loadable as a 46-input shipped policy) + `scripts/train_cooperative.py`.
- Arms (matched): `coordinated` (neighbour features, lossy transport) vs `local`
  (slots masked); same seeds 4041 and 5051 for both arms; tsh1_200m sensing;
  runtime_v3 services. Warm start: behaviour cloning of the pressure controller
  (3 expert episodes, one per scenario, 30 epochs), then 24 Double-DQN episodes
  (lr 1e-4, anchor KL 0.5, ε 0.05 decaying ×0.9). Snapshots 000/006/012/018/024.
- Reward: −(own + 0.5·neighbours' stopped)/20 − 0.5·waiting people/10 − 2·spilled
  exits, clip −10 (no reward for pushing queues downstream, no offset bonus).
- Budget: 4 runs × 27 episodes ≈ 1–1.5 h on 4 processes. Resume parity verified
  (resumed = uninterrupted, identical model hashes).
- Screening (tuning suite, declared now): a snapshot proceeds only with zero
  vehicle collision events, mean stopped ≤ the frozen `pressure_tsh1` tuning mean,
  and a win over fixed in every tuning case. Stop a run early if every snapshot
  through episode 12 misses the mean criterion by >10 %. At most one candidate per
  arm goes to `holdout_m4_20261126`, frozen first, against fixed, shipped,
  pressure_tsh1 and coordinated_tsh1.

## M3 — pre-freeze (seen data) and freeze (26 Nov)

- Pedestrian-intent fix before freezing: with corner-split intent, a person still
  standing while one of the corner's crossings shows WALK wants the other one.
  It took tsh1 pedestrian waiting from 4.05 to 1.80 (tuning).
- `m3/prefreeze` (runtime_v3, 637 runs, digests verified unchanged), mean stopped:
  tuning fixed 55.10 / shipped 39.84 / pressure 32.19 / coordinated 31.22 /
  pressure_tsh1 29.91 / coordinated_tsh1 30.11; known(22) 56.39 / 39.87 / 32.80 /
  33.48 / 31.26 / 31.48; stress(18) 95.01 / 99.72 / 68.43 / 68.83 / 64.98 / 65.56.
  pressure_tsh1 passes every gate on tuning and known; on stress it fails the
  people gate (3.94 vs shipped 3.57 waiting) and pedestrian collisions (97 vs 93).
  Communication: no measurable benefit (±1 %). Shipped DQN worse than fixed on
  stress (1.024×; heavy pedestrians 139/152 vs fixed 92/124).
- Freeze: `m3/freeze-20261126.json` (31 semantic digests, 13 controllers,
  primary candidate `pressure_tsh1`, counterpart `coordinated_tsh1`). Holdout and
  holdout_stress launched against it; results not yet read.
- Gotcha: `validate_crossings.gd` needs `/private/tmp/crossing-replay-corridor.json`
  from `validate_crossing_safety.py --output /private/tmp/crossing-replay`; it now
  fails fast if missing (it used to hang for the full timeout).

## M4 status

- Seed 4041 runs done for both arms (BC accuracy 93–96 %; first RL episodes
  degrade sharply from compounding BC error, then recover by episode ~10).
  Seed 5051 runs started. `scripts/evaluate_cooperative.py` runs a bundle through
  the unchanged diagnostic; `benchmark_corridor.py --cooperative NAME=BUNDLE`.

## Final state (26 Nov) — all milestones closed

- M3 holdout (`m3/holdout`, 585 runs, inputs verified identical to the freeze):
  primary candidate pressure_tsh1 0.788× shipped [0.720, 0.847], beats shipped and
  fixed in all 15 cases, 0 vehicle collisions in 45 cases; fails declared gates
  (pedestrian collisions 36 vs 35; 4 morning heavy-pedestrian stress cases vs
  fixed). Communication: paired ratios 0.994–1.013, all CIs include 1.
  **Decision: shipped models retained.** Ledger: `holdout_20261125` opened.
- M4: 4 runs × 27 episodes; BC-only catastrophic (8–18×); 4/20 snapshots passed
  screening; frozen best per arm on `holdout_m4_20261126` (opened): learned
  neighbour-aware 1.111× the rule, local 1.065×, neighbour ÷ local 1.042×
  [1.013, 1.071]. Not promoted.
- M5: Ollama absent (mock-tested adapter, CLI skips cleanly); live acceptance
  passed (Godot live traffic, telemetry --live 431 packets exact, stream);
  `validate_live_dashboard.mjs` reconnect assertion fails identically on HEAD
  (pre-existing, checked in a temporary worktree, since removed).
- Final checks (`final-checks`, `final-checks-2`): 21/21 pass. Manifest after:
  network, demand, services, schemas and models unchanged; shipped hashes intact.
- Docs updated: `docs/corridor-coordination.md`, `CLAUDE.md`, `README.md`,
  `docs/tsh1-sensor-interface.md`, `docs/corridor-interface.md`.

## Open follow-ups

- A demand-version decision on the vehicle type's `jmCrossingGap` (pedestrian
  collisions under every controller), then rerun all comparators.
- An explicit demand horizon in the ideal-sensing pressure scorer (the 200 m view
  beat ideal sensing by capping long side-street queues).
- A new reserved holdout before any further promotion study (both are opened).
- The dashboard browser test's reconnect counter (pre-existing failure).

## Leading pedestrian interval study (26 Nov, later) — criteria declared before results

Written before any runtime_v6 benchmark result was read.

- Review of the first LPI draft (5 findings, all reproduced on a fake TraCI over
  the real network, then fixed with regressions in `validate_crossing_safety.py`):
  (1) a box-held WALK skipped the head start; (2) after the head start, walkers
  on that WALK held the turn until the crossing emptied; (3) the first second
  of a run could cut the initial green; (4) **pre-existing in runtime_v3**: the
  box-clearance timer was never reset when a release was interrupted, and ran
  before the right-turn rule, so a later release could skip the check (e.g. J0
  and J2 north right turns at NS_LEFT -> NS_THROUGH with a south left-turner
  still in the box); (5) holdout freezes did not pin runtime settings.
- Runtime labels: `runtime_v3` = 26 Nov guard with `box_timer=legacy_stale`
  (exact parity with its recorded results); `runtime_v5` = v3 with the
  per-release timer (new default); `runtime_v6` = v5 + 4 s LPI. `runtime_v4`
  (the first draft) was withdrawn before any benchmark ran.
- Plan: all 13 M3 controllers on tuning (9), known (22) and stress (18) under
  v5 and v6, demand v1. v3 -> v5 is compared against the recorded v3 summaries.
- **LPI "clearly helps" on the seen suites only if all hold (v6 vs v5):**
  1. shipped: total pedestrian collision events over the three suites fall by
     at least 20 %;
  2. no controller's three-suite total of pedestrian collision events rises;
  3. no controller gains a vehicle collision event or teleport in any suite;
  4. shipped and pressure_tsh1: paired stopped-vehicle ratio mean <= 1.03 and
     upper 95 % bound <= 1.05 in each suite, arrivals ratio >= 0.995;
  5. shipped and pressure_tsh1: mean waiting pedestrians ratio <= 1.05 per suite.
- If they hold: reserve a fresh holdout (5 never-used seeds per scenario),
  freeze with runtime settings and cases pinned, run fixed, shipped,
  pressure_tsh1 and coordinated_tsh1 under v5 and v6 on it and its stress
  variants. runtime_v6 becomes the default only if criteria 1-5 hold there too
  (standard and stress cases combined). pressure_tsh1 is judged for promotion by
  the unchanged M3 declared gates (`report_coordination.py`) under runtime_v6;
  shipped models stay unless they pass.
- If they fail: no holdout is opened; runtime_v5 is the default, the LPI stays
  selectable (`--leading-interval`), not default.

### Results (26 Nov, after the study) — criteria applied as declared

- Study: 1,274 runs (13 controllers × tuning 9 + known 22 + stress 18 × v5/v6),
  `logs/corridor-coordination-20261125/lpi/study/`; tables in
  `lpi/compare-v5-v6.md` (and `lpi/compare-v3-v5.md` for the timer fix).
- Independent audit (`lpi/forensics/tools/audit.py`, own arithmetic, 10,000
  bootstrap rounds): every run has the declared settings; within each of the
  637 pairs, code, route, model, seed and SUMO digests are identical and equal
  to the working tree; nothing was reused from cache; summaries equal the
  per-run reports. One harness labelling quirk, pre-existing and harmless for
  matched pairs: `evaluation_inputs.backend` says `traci` when the parent shell
  lacks `LIBSUMO_AS_TRACI`, although `run_job` defaults the subprocesses to
  libsumo (each report's `simulation_backend` says `libsumo`).
- Criterion 1 pass: shipped pedestrian collision events 174 → 95 (−45.4 %).
- Criterion 2 pass: every controller's total fell (−22 % to −50 %).
- **Criterion 3 fail**: stress vehicle collision events shipped_bounded 0 → 2,
  coordinated 0 → 1, coordinated_outage 0 → 1 (one shared event); teleports 0.
- **Criterion 4 fail**: shipped paired stopped ratio 1.082 [1.042, 1.127]
  tuning, 1.139 [1.089, 1.197] known, 1.176 [1.100, 1.265] stress, arrivals
  0.986 (stress); pressure_tsh1 1.080, 1.088, 1.082. Fails under every reading
  (arrivals as paired mean or ratio of totals).
- Criterion 5 pass: waiting pedestrians 0.97–1.01 for both.
- Forensics (`lpi/forensics/`): the J1 events at 1736 s (coordinated) and
  4343 s (shipped_bounded) disappear when the interval is switched off before
  the relevant hold (E3 at 1700 s; E2 at 4300 or 4325 s, the latter run with a
  different J1 junction event at 6143 s) and are identical when it is switched
  off after it (E3 at 1725 s, E2 at 4341 s):
  a westbound left-turner, delayed by the head start and then yielding to
  walkers on its exit crossing, is stranded in the box, and the 3 s box cap
  releases a conflicting movement into it. The same mechanism without the
  interval was traced in `runtime_v5` coordinated_lossy (same case, 2600 s):
  protected-left phases show WALK on their turners' exit crossings, so the
  arrow yields from its first second. The J0 lane gap event (5187 s) is
  identical with the interval switched off 15 s before, so it is not
  attributable to it. A no-switch control run reproduces the benchmark exactly.
- Decision, as declared: no holdout opened; `runtime_v5` is the default; the
  interval stays selectable (`--leading-interval`). `holdout_lpi_*` aliases were
  not added. After the study the harness was patched (not a semantic source) so
  future freezes also pin `benchmark_corridor.py`, `report_coordination.py` and
  `compare_runtimes.py`.
- Checks after the changes: `run_checks.py python` 10/10, `godot` 11/11.

## Vehicles stranded in the junction box (26 Nov, night) — design and criteria declared before results

Written before any result of the variants below was read.

- Problem (traced, section 12 of the report): every protected-left phase shows
  WALK on the crossings its left-turners leave over, so the guard makes the
  arrow yield; turners wait inside the box, the phase ends, and the 3 s
  box-clearance cap releases conflicting traffic into the last one.
- Baseline measurement (`logs/corridor-coordination-20261125/stranding/`, a
  measurement-only wrapper; all 108 runs identical to the recorded runtime_v5
  results): fixed, shipped, pressure_tsh1, coordinated_tsh1 on tuning + stress.
  1,495 cap expiries, 688 (46 %) released a movement (457 of them a WALK) while
  a vehicle on a conflicting movement was still inside; 609 of the 688 in
  stress cases. First vehicle inside: left-turner 67 %, through 20 %, right 12 %;
  95 % moving or yielding to walkers, 9 stopped behind a blocked exit.
  Pedestrian collision events (runtime_v5 study): 2,249 of 2,281 involve
  right-turners, 23 left-turners, so arrow protection is not a pedestrian fix.
- Variants (selectable `CrossingSafety` options; hold_release + per_release only):
  - `runtime_v7c`, `box_hold="clearing"`: after the 3 s cap, a release keeps
    waiting while a vehicle on a conflicting movement is still inside, up to
    12 s from the first held second (a walker who steps onto a 12.8 m crossing
    at the last second of WALK needs 9.2 s at 1.39 m/s; the turner then needs
    about 3 s), unless every such vehicle is stopped behind a stopped vehicle
    beyond the junction within 3 m (a blocked exit no hold can clear; spillback
    must not lock the junction).
  - `runtime_v7a`, `protected_arrows=True`: while a left or U-turn arrow is
    requested green, the crossings it turns over show DON'T WALK and the arrow
    stays protected (`G`), as for a protected arrow in the field. Walkers lose
    WALK during left phases.
  - `runtime_v7ac` (both) runs only if v7c and v7a both pass.
- Measurement added to every run (decisions unchanged): releases made with a
  vehicle on a conflicting movement inside the junction (`box_releases_occupied`).
  The instrumented runtime_v5 must reproduce the recorded runtime_v5 study
  exactly, or the study stops.
- Study: 13 controllers × tuning 9 + known 22 + stress 18, demand v1, runtime_v5
  vs each variant.
- **A variant "clearly helps" only if all hold (variant vs runtime_v5):**
  1. releases into an occupied box (all controllers, three suites) fall by
     at least 75 %;
  2. vehicle collision events: the all-controller total does not rise, and no
     event that appears under the variant in a case where runtime_v5 had none
     is caused by it (each is traced; caused = absent when the variant is
     switched off from 15 s before the event); no new teleports;
  3. pedestrian collision events: all-controller total up by at most 3 %, no
     controller's three-suite total up by more than 10 %;
  4. shipped and pressure_tsh1: paired stopped ratio mean <= 1.03 and upper
     95 % bound <= 1.05 per suite, arrivals >= 0.995; every controller's paired
     stopped ratio mean <= 1.05 per suite;
  5. shipped and pressure_tsh1: mean waiting pedestrians <= 1.05x per suite;
     every controller <= 1.10x.
- If more than one passes: the largest reduction in (1); within 5 points, the
  lower shipped stopped ratio averaged over the suites.
- If one passes: reserve a fresh holdout (5 never-used seeds per scenario) and
  its stress variants, freeze (runtime settings, cases, harness), run
  runtime_v5 and the chosen variant for all 13 controllers, and apply 1-5 to
  standard + stress combined. It becomes the default runtime (`runtime_v7`) only
  if they hold there; otherwise it stays selectable. If none passes, no holdout
  is opened.
- Pre-study changes after the code review (27 Nov, before any variant result
  was produced; the criteria above are unchanged):
  1. `benchmark_corridor.SEMANTIC_SOURCES` now pins `ai/corridor_sensing.py`
     (the TSH-1 sensing model). It used to name a non-existent
     `ai/corridor_estimator.py` instead. The sensing file was last changed at
     10:19 on 26 Nov, before every freeze and every recorded summary, so no
     earlier result is affected. `--write-freeze` now refuses while a benchmark
     run loads any repository module that nothing pins.
  2. Releases into an occupied box are counted in a post-pass over the
     releases that actually take effect. The first version also counted, under
     `legacy_stale`, right turns that a later rule kept red, and counted nothing
     with box clearance 0. runtime_v5 counts are unchanged (3, 18, 25 on three
     full spot runs that also reproduce the recorded runtime_v5 reports exactly).
  3. The validator strands a J1 westbound left-turner inside the box on real
     SUMO: the plain cap releases conflicting movements into it (5), the clearing
     hold does not (0; 35 extended holds). The independent check now also covers
     stopped vehicles that are not behind a blocked exit.
  4. `compare_runtimes.py` handles a controller with no common cases;
     `trace_corridor.py` refuses a `--switch-clearance-at legacy_abrupt_red`
     combined with the new options or a leading interval.
- **Amendments, declared 28 Nov 01:15 after the study finished but before any of
  its results was read** (from the design review; both the original and the
  amended verdicts are reported; the amended set decides; no threshold loosened):
  1. C1 is a mechanism check. It must hold but is not evidence of safety:
     under `clearing` an occupied release can only follow a blocked exit or
     12 s, so C1 largely restates the rule. It is also reported per release
     moment (run, second, junction), per suite and per controller family. The
     tie-break between variants becomes the lower paired stopped ratio of
     shipped and pressure_tsh1 averaged over the suites.
  2. C2 attribution is bracketed. The 15 s rule fails on the leading-interval
     precedent: switching off 15 s before the 1736 s event leaves it unchanged,
     although the head start caused it. Every vehicle collision event under a
     variant with no match in the same runtime_v5 case (same junction and
     movement pair within 60 s) is rerun three ways: with no switch (must
     reproduce it); with the variant switched off before the start of the green
     in which the involved vehicles entered the junction; and with it switched
     off just after the variant's last action on them. Holds running at the
     switch finish under the variant. The event is not caused only if both
     switched runs reproduce it; any other outcome counts as caused. C2 fails if
     any event is caused or the all-controller total rises.
  3. Lock check, added to C2 (teleports are still reported): per controller and
     suite, the worst vehicle wait (maximum over cases) rises by at most 20 %
     and vehicles unfinished at the end by at most 5 %.
  4. Added to C5: for shipped and pressure_tsh1 per suite, the worst pedestrian
     wait rises by at most 10 %.
  5. Added to C4: for shipped and pressure_tsh1 per suite, stopped
     vehicle-seconds on the six side-street approaches (GUG_W2J0, AGG_E2J0,
     ASD_E2J1, RNG_W2J1, NMA_E2J2, TSN_W2J2) have a paired mean ratio <= 1.10.
  6. The evaluation intersects case keys and stops on any parity failure.
  7. Declared readings: (i) v7a's traffic effect includes restoring arrow time
     that walkers already waste in runtime_v5 (in sampled stress runs, 14-17 %
     of protected-left phases never showed at least one requested arrow; walkers
     on its exit crossing, which shows WALK in that phase, hold its release); (ii)
     this study cannot show a collision reduction (about 4 events per runtime);
     (iii) v7c's WALK hold also waits for vehicles already past the crosswalk,
     and the same phase's right-turners can keep it going (review finding). So
     whatever this study shows, promoting v7c would first need that test
     restricted, then a seen-suite run of the restricted version under these
     criteria, before any holdout.

### Results (28 Nov) — criteria applied as declared and as amended

- Study: 1,911 runs (13 controllers × 49 cases × runtime_v5 / v7c / v7a) in
  `logs/corridor-coordination-20261125/stranding/study/`; evaluation
  `stranding/criteria-v7c-v7a.txt` (`stranding/tools/criteria.py`). The new
  runtime_v5 runs reproduce the recorded runtime_v5 study on 13 fields in
  637/637 runs, so the measurement changed no decision.
- **runtime_v7c (clearing hold): fails.**
  - C1 (mechanism) holds: releases into an occupied box 3,311 → 6 (-99.8 %),
    release moments 2,049 → 2. Extra holding is small: on average 8.8 held
    link-seconds per run, median 4.
  - C2: vehicle collision events 4 → 0, with no new event to trace; teleports
    0 → 0.
  - The amended lock check fails: the worst vehicle wait rose by more than
    20 % for coordinated_degraded (known), coordinated_outage (stress) and
    pressure_degraded (stress). Unfinished vehicles did not rise. For context,
    the leading-interval runtime tripped the same check in 4 of 39
    controller-suites.
  - C3 holds: pedestrian collision events 2,281 → 2,127 (-6.8 %), with no
    family up.
  - **C4 fails**: shipped stress paired stopped ratio 1.038 [1.002, 1.084],
    worst case 1.315. pressure_tsh1 is 1.006 / 0.999 / 1.015, side streets
    within bounds.
  - **C5 as amended fails**: pressure_tsh1 worst pedestrian wait 81 → 104 s
    (tuning) and 91 → 106 s (stress). Mean waiting pedestrians are 0.98-1.00.
  - Under the original criteria it fails C4 only.
  - Two runs still have an occupied release: one at the 12 s maximum with a
    J1 southbound left-turner stopped inside (shipped, evening heavy
    pedestrians, 5176 s), and one under the blocked-exit rule at J2.
- **runtime_v7a (protected arrows): fails.**
  - C1 holds: 3,311 → 816 (-75.4 %).
  - C2 total 4 → 4. Four unmatched events (three are one J0 event shared by
    the coordinated variants) were not traced, because the verdict does not
    depend on them.
  - **C3 fails**: pedestrian collision events +17.8 % (2,281 → 2,688).
  - **C4 fails** on the all-controller bound (coordinated 1.051 known,
    coordinated_outage 1.052 tuning), although shipped improves strongly:
    stopped vehicles 0.931 / 0.947 / 0.758 by suite.
  - **C5 fails** badly: mean waiting pedestrians 1.57-1.94× for every
    controller.
  - As declared in reading 7(i), the vehicle gain largely restores arrow time
    that walkers waste under runtime_v5; the walkers pay for it.
- Decision, as declared: no holdout opened; runtime_v5 stays the default;
  `--box-hold clearing` and `--protected-arrows` stay selectable, not default.

## Refined hold: conflict-zone geometry (28 Nov) — design and criteria declared before results

Written before any result of `runtime_v7d` existed.

- Why: runtime_v7c removed the hazard (3,311 → 6 releases into an occupied box,
  4 → 0 junction collisions) but failed C4 (shipped stress +3.8 %) and the
  amended C5 (pressure_tsh1 worst pedestrian wait +15-23 s). The review traced
  the pedestrian cost to the box test, which treats any vehicle on any internal
  lane of a conflicting movement as a conflict, including vehicles already past
  the crosswalk or conflict point, and to the same phase's turners keeping the
  extension alive.
- Design, `box_hold="geometric"` (`runtime_v7d`; v7c stays as it was):
  - Each signalised movement's path is its internal lanes in driving order. For
    every release and every conflicting movement, the conflict zone is where
    that movement's path passes within reach of the released movement:
    - for a WALK, within 2 m + 1.25 m of the crosswalk centre line;
    - for a vehicle movement, within 2.5 m of its path.
    The zone's exit is the furthest such point along the conflicting path. All
    of this is computed once from `corridor.net.xml`.
  - A vehicle inside is in the way of a release until its rear (front position
    along its path minus its length) is 1 m past that exit. Vehicles that have
    cleared it hold nothing, in the first 3 s too. That is less holding than
    runtime_v5 for cars already past.
  - In the way and within 3 s: hold, as in runtime_v5. After 3 s, keep holding
    (to 12 s at most) only for vehicles in the way on movements that were not
    open the second before (left over from a previous phase), unless all of them
    are behind a blocked exit (v7c's rule).
- Measurement: as well as `box_releases_occupied` (lane-based, unchanged), every
  run reports `box_releases_in_conflict`: releases made while a vehicle on a
  conflicting movement had not yet cleared that release's conflict zone,
  computed the same way in every mode.
- Study: runtime_v5 (rerun, must reproduce the recorded runtime_v5 study
  exactly) and runtime_v7d; 13 controllers × 49 seen cases.
- **Criteria: the amended set of the stranding study, unchanged**, with one
  substitution: C1 uses `box_releases_in_conflict`, because v7d is meant to
  release with cleared vehicles inside.
  - C1 (mechanism) falls >= 75 %.
  - C2: the total does not rise; bracketed attribution of unmatched events; the
    lock check (worst vehicle wait +20 %, unfinished +5 %).
  - C3: pedestrian collisions +3 % overall, +10 % per controller at most.
  - C4: shipped and pressure_tsh1 paired stopped ratio mean <= 1.03 with upper
    bound <= 1.05 per suite, arrivals >= 0.995, side streets <= 1.10; every
    controller <= 1.05.
  - C5: shipped and pressure_tsh1 mean waiting pedestrians <= 1.05x and worst
    pedestrian wait +10 % at most per suite; every controller <= 1.10x.
- If it passes: reserve a fresh holdout (5 never-used seeds per scenario) and
  its stress variants, freeze (runtime settings, cases, harness), run
  runtime_v5 and runtime_v7d for all 13 controllers, and apply the same
  criteria to standard + stress combined. runtime_v7d becomes the default
  (`runtime_v7`) only if they hold there. Otherwise it stays selectable, and no
  holdout is opened if the seen suites fail.

### Results (28 Nov) — runtime_v7d, criteria applied as declared

- Study: 1,274 runs (13 controllers × 49 cases × runtime_v5 / v7d) in
  `logs/corridor-coordination-20261125/stranding/study-v7d/`; evaluation
  `stranding/criteria-v7d.txt` (C1 on `box_releases_in_conflict`, as declared).
  The new runtime_v5 runs reproduce the recorded study on 13 fields in 637/637.
- **runtime_v7d fails.**
  - C1 (mechanism) holds: releases with a vehicle still in the way 2,286 →
    531 (-76.8 %). The lane-based count rises (3,311 → 22,447), because v7d
    releases with cleared vehicles inside by design.
  - C2 total: 4 → 0 vehicle collision events, nothing new to trace, teleports
    0. The lock check fails in 7 of 39 controller-suites (worst vehicle wait
    > +20 %).
  - C3 holds: pedestrian collision events 2,281 → 2,135 (-6.4 %).
  - **C4 fails**: shipped tuning 1.059 [1.004, 1.130] (also above the 1.05
    all-controller bound) and shipped stress 1.039 [0.967, 1.137];
    pressure_tsh1 stress 1.016 [0.986, 1.054] (upper bound 0.004 over).
  - **C5 as amended fails**: pressure_tsh1 worst pedestrian wait 81 → 95 s
    in tuning. Mean waiting pedestrians are 0.97-1.00×.
  - Compared with v7c, the geometry roughly halves the extra worst pedestrian
    wait but does not reduce the shipped DQN's cost.
- Decision, as declared: no holdout opened; runtime_v5 stays the default;
  `--box-hold geometric` stays selectable, not default.
- Review of the geometric hold (two reviewers; the skeptic votes failed on a
  usage limit, so these are reviewer claims checked against the code and the
  reviewers' evidence, not independently re-verified):
  - **Pre-existing, every mode (runtime_v5 included): a vehicle disappears
    from the guard's view once its front leaves the junction, although its
    rear can still be over the exit-side crosswalk.** In two stress runs, 54
    and 85 WALK releases had such a body on the crosswalk (rear up to 6.9 m
    inside the junction). SUMO walkers waited at the kerb. For most exit-side
    pairs, v7d's rear rule can therefore never apply.
  - As declared, the same phase's turners do not extend a hold after 3 s.
    So, as under runtime_v5, a WALK can be released onto a turner on the
    crosswalk; SUMO recorded two pedestrian collisions one second after such a
    release.
  - Minor: pairs whose paths never come within reach (None) also extend holds
    to 12 s, contrary to the code comment. `occupied_release_events` reports
    `held_s` 0 for geometric releases that followed a hold. The geometry cache
    is per process, so a changed network needs a restart. The real-SUMO
    validator exercises the geometric path only through the stranded-car
    replay.
  - Fixed: `trace_corridor.py` now refuses `--switch-clearance-at
    legacy_abrupt_red` with `--box-hold geometric` too.

## Exiting vehicles: closing the guard's blind spot (28 Nov) — design and criteria declared before results

Written before any result of `runtime_v8` existed.

- Gap (geometric-hold review): the guard lists vehicles only on internal
  lanes. SUMO puts a vehicle on the lane its front is on, so a vehicle whose
  front has left the junction disappears from view, even though its rear (up to
  4.5 m for a car, 7 m for a trotro) can still be over the exit-side crosswalk
  or in another movement's conflict zone. In two stress runs, 54 and 85 WALK
  releases came with such a body on the crosswalk.
- Design, `exit_tails=True` (`runtime_v8` = runtime_v5 + exit tails;
  hold_release + per_release only):
  - Tail rule: a vehicle on a signalised movement's exit lane whose lane
    position is below its length + 0.5 m is still partly inside the junction on
    that movement. Its previous route edge attributes it to the movement from
    that edge onto that lane. SUMO lists lane vehicles by ascending position,
    which the validator asserts on real runs.
  - Every release conflicting with that movement treats the vehicle as inside
    the box, under the same per-release 3 s cap as any other occupant. Under
    `clearing` and `geometric` their own rules apply; for `geometric` the
    tail's rear is placed at path length + position - length.
  - Default unchanged until evaluated.
- Measurement in every mode (decisions untouched): `box_releases_onto_tail`,
  i.e. releases made while such an exiting vehicle was on a conflicting movement.
- Study: runtime_v5 (rerun; must reproduce the recorded runtime_v5 study
  exactly) and runtime_v8, 13 controllers × 49 seen cases.
- **Criteria: the amended set used for v7c/v7d, unchanged**, with C1 on
  `box_releases_onto_tail`:
  - C1 (mechanism) falls >= 75 %;
  - C2: the vehicle collision total does not rise; bracketed attribution of
    unmatched events; the lock check (worst vehicle wait +20 %, unfinished
    +5 % at most per controller-suite);
  - C3: pedestrian collisions +3 % overall, +10 % per controller at most;
  - C4: shipped and pressure_tsh1 stopped ratio mean <= 1.03, upper bound
    <= 1.05, arrivals >= 0.995 and side streets <= 1.10 per suite; every
    controller <= 1.05;
  - C5: shipped and pressure_tsh1 waiting pedestrians <= 1.05x and worst
    pedestrian wait +10 % at most per suite; every controller <= 1.10x.
- If it passes: reserve a fresh holdout (5 never-used seeds per scenario) and
  its stress variants, freeze (runtime settings, cases, harness), run
  runtime_v5 and runtime_v8 for all 13 controllers, and apply the same
  criteria to standard + stress combined. runtime_v8 becomes the default only
  if they hold there.
- If the seen suites fail: no holdout; the option stays selectable.

### Results (28 Nov) — runtime_v8 (exit tails), criteria applied as declared

- Study: 1,274 runs (13 controllers × 49 cases × runtime_v5 / v8) in
  `logs/corridor-coordination-20261125/stranding/study-v8/`; evaluation
  `stranding/criteria-v8.txt` (C1 on `box_releases_onto_tail`). The new
  runtime_v5 runs reproduce the recorded study on 13 fields in 637/637.
- **runtime_v8 fails.**
  - C1 (mechanism) holds: releases onto an exiting vehicle 135,736 → 5,911
    (-95.6 %).
  - **C2 fails**: vehicle collision events 4 → 5, all five new. Every one is a
    J1 junction conflict of the stranded-turner kind (section 13), four with a
    westbound left-turner as victim. They were not traced, because the verdict
    does not depend on them. The lock check also fails in 3 controller-suites.
  - **C3 fails**: pedestrian collision events 2,281 → 2,465 (+8.1 %);
    shipped_bounded 157 → 210.
  - **C4 fails**: shipped stopped ratio 1.069 [1.007, 1.138] (tuning), 1.038
    [1.014, 1.066] (known), 1.027 [0.964, 1.102] (stress); shipped_bounded
    stress 1.067. pressure_tsh1 is 1.009-1.012.
  - **C5 as amended fails**: pressure_tsh1 worst pedestrian wait 81 → 91 s
    (tuning).
  - Reading, not measured separately: holding WALK for exiting vehicles lets
    the same phase's right-turners get ahead of the walkers. More walkers then
    step into a turner already on the crosswalk, the dominant collision
    mechanism. The leading interval moved the same timing the other way and cut
    collisions.
- Decision, as declared: no holdout opened; runtime_v5 stays the default;
  `--exit-tails` stays selectable, not default.
- Review of the exit-tail change (one reviewer, two skeptics per important
  finding, all completed):
  - Important, fixed before the study ended: the deployment-contract test's
    fake TraCI lacked `lane.getLastStepVehicleIDs`, which the always-on tail
    measurement now calls.
  - The reviewer confirmed: defaults decide identically to the earlier guard
    in every mode (fuzz, and one real run matching on 62 fields); every exit
    lane starts at the far edge of its crosswalk; SUMO's lane order held.
  - Minor:
    - Under the plain cap a tail also holds releases it has already cleared
      (60 % of the logged tail releases in one run).
    - A tail that changes lane just after the junction stays invisible (1-3
      per run).
    - The default-mode event log filled with tail entries; fixed after the
      study with a separate `box_tail_release_events` log.
    - The geometric margin for tails is now 1 m, like vehicles inside; fixed
      after the study.
    - `exit_tails` with box clearance 0 is now refused.
    - Test gaps; closed with margin, order, geometric, clearing and refusal
      tests.
  - None of the post-study fixes changes a runtime_v8 or runtime_v5 decision;
    rechecked on full runs.

## Exit tails with turners held behind walkers (28 Nov) — design and criteria declared before results

Written before any result of `runtime_v9` or `runtime_v9n` existed.

- Why: runtime_v8 (exit tails) closed the blind spot (releases onto an
  exiting vehicle -96 %) but raised pedestrian collisions 8 %. Delaying a WALK
  for an exiting vehicle lets the same phase's right-turners start before the
  walkers. The 4 s leading interval moved the order the other way and cut
  pedestrian collisions 39 %, at a large traffic cost.
- Design: the existing leading-interval rule (`scripts/leading_interval.py`)
  already keeps the order. A turn that crosses a crosswalk whose WALK is
  requested but held (now also by an exiting vehicle) stays red. Once the WALK
  shows, the turn waits `S` more seconds, then opens as a yield. With 1 s steps,
  `S` = 1 s is the shortest head start.
  - `runtime_v9` = runtime_v5 + exit tails + leading interval 1 s: the
    candidate.
  - `runtime_v9n` = runtime_v5 + leading interval 1 s, without exit tails: a
    reference arm, to attribute effects. It is not a promotion candidate in this
    study; if it alone passes, that is reported for a separate declared study.
- Baseline: the runtime_v5 runs of the runtime_v8 study, reused. The
  post-study fixes did not change a runtime_v5 decision or its tail
  measurement (checked on three full runs); the comparison is matched by case.
- Criteria for runtime_v9: the amended set, unchanged, with C1 on
  `box_releases_onto_tail`:
  - C1 (mechanism) falls >= 75 %;
  - C2: the vehicle collision total does not rise; bracketed attribution; the
    lock check;
  - C3: pedestrian collisions +3 % overall, +10 % per controller at most;
  - C4: shipped and pressure_tsh1 stopped ratio mean <= 1.03, upper bound
    <= 1.05, arrivals >= 0.995 and side streets <= 1.10 per suite; every
    controller <= 1.05;
  - C5: shipped and pressure_tsh1 waiting pedestrians <= 1.05x and worst
    pedestrian wait +10 % at most per suite; every controller <= 1.10x.
  runtime_v9n is evaluated on C2-C5 and reported.
- If runtime_v9 passes: reserve a fresh holdout (5 never-used seeds per
  scenario) and its stress variants, freeze (runtime settings, cases, harness),
  run runtime_v5 and runtime_v9 for all 13 controllers, and apply the same
  criteria to standard + stress combined. It becomes the default only if they
  hold there. Otherwise no holdout, and it stays selectable.

### Results (28 Nov) — runtime_v9 and runtime_v9n, criteria applied as declared

- Study: 1,274 runs in `logs/corridor-coordination-20261125/stranding/study-v9/`
  against the reused runtime_v5 runs (study-v8; parity 637/637); evaluation
  `stranding/criteria-v9.txt`.
- **runtime_v9 (exit tails + 1 s leading interval) fails.**
  - C1 holds: releases onto an exiting vehicle 135,736 → 3,539 (-97.4 %).
  - C2: the total holds (4 → 4 vehicle collision events; four unmatched,
    three distinct, not traced because the verdict does not depend on them).
    The lock check fails in 4 controller-suites.
  - **C3 holds by a wide margin**: pedestrian collision events 2,281 → 1,602
    (-29.8 %), every family down.
  - **C4 fails**:
    - shipped stopped ratio 1.082 [1.024, 1.149] (tuning), 1.042 (known),
      1.064 (stress);
    - pressure_tsh1 1.032 [1.007, 1.060] (tuning), 1.026 (known), 1.017
      (stress);
    - coordinated 1.054 (tuning), above the all-controller bound.
  - **C5 as amended fails**: pressure_tsh1 worst pedestrian wait 81 → 91 s
    (tuning). Mean waiting pedestrians are 0.98-1.00×.
- **runtime_v9n (1 s leading interval alone), reference arm:**
  - pedestrian collision events -29.7 % (2,281 → 1,603), the same as v9;
  - vehicle collision events 4 → 2;
  - pressure_tsh1 stopped 1.012 [0.992, 1.033], 1.024 [1.007, 1.041], 1.018
    [1.002, 1.036], within C4;
  - shipped 1.035, 1.056 [1.023, 1.090], 1.086 [1.011, 1.177], failing C4.
  - It also fails the worst-pedestrian-wait addition: shipped stress 210 → 243
    s, pressure_tsh1 tuning 81 → 91 s.
- Readings:
  - The pedestrian benefit comes from the 1 s head start; exit tails add none
    on top.
  - Keeping turners behind walkers removes exit tails' side effect: +8.1 %
    under v8, -29.8 % under v9.
  - Compared with the 4 s interval (v6: -39 %, pressure_tsh1 +8 %, shipped
    +8-18 %), the 1 s interval keeps three quarters of the pedestrian benefit
    at a quarter or less of the pressure controller's cost.
  - In every guard study so far, the shipped DQN is the controller that
    exceeds the traffic bound.
- Decision, as declared: no holdout opened; runtime_v5 stays the default;
  `--leading-interval 1` with or without `--exit-tails` stays selectable.
- Interplay review (one reviewer; all findings minor, so no skeptic stage):
  - The order held: no turn opened before its walkers in about 12,000 fuzzed
    releases or in two full real runs, against 768 of 6,144 under runtime_v5
    in the fuzz.
  - The 1 s interval and the 3 s box cap add up, so one stuck vehicle can
    hold a turn for 7 s.
  - A cleared tail can still hold far-side WALKs, and through the interval,
    unrelated turns (57-93 turn-seconds per run).
  - Fixed in the validator: its order check now ignores crossings held for a
    protected arrow; it reports breaks rather than claiming none; the stuck-car
    replay asserts that the crossing turn waits for its WALK plus the head
    start; and a 1 s regression covers an ordinary box-held WALK.

## Promotion study: pressure TSH-1 with the 1 s leading interval (28 Nov) — declared before results

Written before any holdout result, and before computing the gates below on any
suite.

- Candidate (one, declared): `pressure_tsh1` (capacity-aware pressure
  controller, TSH-1 200 m sensing) under `runtime_v9n` (runtime_v5 + 1 s
  leading interval).
- Incumbent: `shipped` (supervised DQN) and `fixed` under `runtime_v5`, the
  deployed runtime.
- Gates: the M3 promotion gates of `scripts/report_coordination.py`, declared
  26 Nov 2026, unchanged in content. They are applied as a system comparison:
  the candidate's cases against shipped@runtime_v5 and fixed@runtime_v5,
  matched by case.
  - Core:
    - zero vehicle collision events and teleports in every case;
    - stopped vehicles <= shipped in every case;
    - arrivals >= 99.5 % of shipped in every case;
    - stopped vehicles < fixed in every case;
    - pedestrian collision events (suite total) <= shipped and <= fixed.
  - Fairness: mean p95 completed-trip time loss <= 1.10 × shipped.
  - People: mean waiting pedestrians <= 1.10 × shipped.
  - As in M3, the holdout standard suite and the holdout stress suite are each
    judged on all gates.
- Decision set: a fresh holdout `holdout_promotion_20261128` (5 never-used
  seeds per scenario, 15 standard cases) and its stress variants (30 cases),
  reserved and frozen (runtime settings, controllers, cases, harness, sources)
  before any run on it. The candidate replaces the default only if it passes
  every gate on both. Otherwise the shipped models and runtime_v5 stay.
- Reported for context, not gating: the same gates on the seen suites
  (screening, computed after this declaration); pressure_tsh1@runtime_v5 (the
  M3 candidate on fresh seeds, separating controller from interval);
  shipped@runtime_v9n; fixed@runtime_v9n.

### Results (28 Nov) — promotion holdout, gates applied as declared

- Screening on the seen suites (computed after the declaration): the
  candidate passed every M3 gate on tuning, known and stress.
  - Stopped vehicles 0.818 / 0.826 / 0.680 × shipped.
  - Pedestrian collision events 10 / 37 / 56 against shipped 23 / 56 / 95 and
    fixed 41 / 108 / 124.
- Holdout `holdout_promotion_20261128` (reserved and frozen before any run;
  marked opened when its results were first read): 270 runs in
  `logs/corridor-coordination-20261125/promotion/holdout/`; gates in
  `promotion/gates-holdout.txt` (`promotion/tools/gates.py`).
- **Standard holdout (15 cases): every gate passes.**
  - Stopped vehicles 0.863 [0.820, 0.902] × shipped, worst 0.999, and
    0.492 × fixed.
  - Pedestrian collision events 24, against shipped 43 and fixed 77.
  - Vehicle collision events 0; arrivals 50,940 against 50,412.
  - p95 trip time loss 360 s against 372 s; waiting pedestrians 1.79 against
    1.78.
- **Stress holdout (30 cases): five failures across three gates.**
  - morning boarding seed 65957792: stopped vehicles 1.113 × shipped;
  - three morning heavy-pedestrian cases (seeds 1037258818, 1738920519,
    638290433) do not beat the fixed timer (1.010×, 1.070×, 1.028×);
  - waiting pedestrians 3.9334 against 1.10 × 3.5690 = 3.9259 (ratio 1.1021,
    over by 0.0074).
  - Otherwise strong: 0.688 [0.603, 0.767] × shipped; pedestrian collision
    events 102 against shipped 165 and fixed 216; vehicle collision events 0;
    p95 trip time loss 572 s against 979 s; arrivals +4 %.
- **Verdict as declared: FAIL.** The candidate does not replace the default;
  the shipped models and runtime_v5 stay.
- Context:
  - pressure_tsh1@runtime_v5 (the M3 candidate, without the interval) passes
    the standard holdout here (0.844 ×, pedestrian collision events 29). It
    fails the stress holdout on the same three fixed-timer cases, and on the
    boarding case by 1.000 × shipped.
  - So the decisive failures belong to the controller, not to the interval.
    The interval cut its pedestrian collision events (29 → 24 standard,
    124 → 102 stress) and tipped the waiting-pedestrian gate (ratio 1.1021).
- Independent audit (one agent, own code, all 270 reports):
  - It reproduces every gate result. The means and worst cases match exactly;
    its bootstrap intervals are within 0.003.
  - Integrity: every run has the declared settings; the shipped model hashes
    and all 20 semantic source digests equal the freeze; the cases are exactly
    the frozen holdout lists and the ledger seeds; no run came from cache and
    none failed.
  - Corrections, applied here: the waiting-pedestrian gate's exact figures;
    "five failures across three gates", not five gates.
  - The pre-existing `evaluation_inputs.backend` label quirk appears again.
  - The gate script (`promotion/tools/gates.py`) is not pinned by the freeze.
    It was written after the freeze and before any candidate result, and
    reproduces its output byte for byte.
  - These progress notes and the ledger are untracked files written again
    after the results. The verifiable anchor for what was fixed in advance is
    the freeze file (15:47:45): settings, controllers, holdout cases and
    digests.
  - The audit found no reasonable reading that flips the verdict:
    - The waiting gate is a knife edge (1.102).
    - Clearing the fixed-timer failures (1.011, 1.028, 1.070) would need a 7 %
      per-case tolerance, or a suite-mean reading, which was not declared.
    - The boarding case needs an 11 % tolerance; the incumbent's value on that
      seed is its family's lowest.
    - Against same-runtime references (shipped and fixed at runtime_v9n) the
      candidate fails as well.
  - Context: shipped@runtime_v5 itself loses to the fixed timer in all 10
    heavy-pedestrian stress cases (1.24-2.03×).

- **Decision (28 Nov, by the user): keep the M3 gates unchanged**, including the
  per-case "beat the fixed timer" gate. Any future promotion study uses them as
  they are, on a newly reserved holdout.
