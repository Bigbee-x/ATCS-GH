# Corridor diagnosis, neighbour communication and coordinated control — 26 November 2026

This report covers the work set out in `docs/corridor-next-session-prompt.md`:
diagnose the remaining corridor failures, add versioned junction-to-junction
communication, benchmark a transparent capacity-aware controller with and
without it, and run a focused cooperative-learning experiment. Evidence is in
`logs/corridor-coordination-20261125/` (gitignored, kept locally); the working
log is `docs/corridor-coordination-progress.md`. Nothing was committed, pushed
or installed, and the shipped checkpoints are unchanged (J0 `7b5132…`,
J1 `2b666e…`, J2 `82fc76…`).

All results here are simulator evidence (SUMO 1.27.1, ideal or emulated
sensing). They say nothing about physical sensing accuracy, conflict monitoring,
approved controller transitions or field behaviour.

## 1. Root causes of the two known failures

Both cases reproduced exactly on the current workspace (all reported fields,
including the 300 s series), using the handoff commands. A read-only per-step
tracer (`scripts/trace_corridor.py`) was verified to leave every reported
traffic metric identical (`--expect`).

### Morning seed 20261121: the minimum-gap event (3771–3782 s, ACH_J2toJ1_1)

A chain of three things, with the signal guard as the proximate cause:

1. A left-turner (`f_N2E1.39`) waited at the head of lane 2, which carries
   through, left and U-turn traffic but has a protected-only left. Through cars
   behind it cannot move during the N–S green.
2. At 3770 s through car `f_N2S.132` changed into lane 1, 2.83 m behind
   right-turner `f_N2W1.26`, which was 0.67 m from the stop line at 7.7 m/s on
   a fresh permissive green (`g`).
3. At 3771 s a pedestrian occupied crossing c3 **during its own WALK**, and
   `CrossingSafety.apply` turned the right turn from `g` straight to `r`. The
   right-turner stopped from 7.7 m/s in one step (−7.7 m/s², its comfortable
   limit is 4.5); the follower ended 0.69 m behind it. That is below SUMO's
   2.5 m minimum gap, not an overlap. Both lanes of the approach then discharged
   nothing for 11 s.

Counterfactual: the identical run, switched to the corrected guard only from
3770 s, has no event. The right-turner yields inside the box at ≤ 4.3 m/s²
and crosses once the walker is more than 5 m from its path. Across the three
traced runs, the old guard made ~1,000 green-to-red cuts per run, 14–26 of them
with a moving vehicle inside its comfortable stopping distance.

### Evening seed 20261121: more stopped vehicles than the fixed timer

The supervisor's ageing rule (`serve_waiting_approach`, 90 s) lets any phase
whose oldest vehicle waited 90 s pre-empt the current green as soon as minimum
green ends. Under saturation every phase qualifies, so greens are cut to the
minimum and all four phases rotate: at J0 the rule decided 409–448 times per
run against 15–42 plain DQN decisions, greens averaged 12–13 s (fixed timer:
32 s N–S through) and yellow took ~19 % of the time. The heavy southbound
movement got the same 12 s as a left turn with 3–7 cars, the 279 m J1→J0 link
filled from ~1800 s and spilled back into J1. Adaptive still completed 28 more
trips, because the fixed timer starves J0's long side streets (unfinished mean
age 728 s vs 397 s).

However, the old guard's cuts were also costing every controller capacity
(right-turners held behind each walker block lane 1). With the corrected guard
the shipped DQN beats the fixed timer on this case (60.3 vs 66.6 mean stopped
vehicles); the ageing behaviour remains and is visible in the decision reasons.
A `bounded_service` supervisor revision (ageing may pre-empt a discharging green
only after the fixed plan's window) helps on average but regresses several
morning cases, so the shipped supervisor stays the default.

## 2. Runtime corrections (apply to every controller)

| Correction | Defect | Evidence |
|---|---|---|
| `hold_release` clearance (default) | Old guard cut open turns green→red when a walker entered their concurrent WALK crossing | Morning 20261121 event; counterfactual; 22 regression cases: 0 lane min-gap events after |
| Box clearance, ≤3 s (default) | No all-red: a conflicting release could start while a vehicle that entered on yellow was still in the junction | J0 junction collision, evening 20261123 (left-turner yielding in the box) |
| No phantom yellow (part of `hold_release`) | The environment's yellow strings turn every link on the axis yellow, including red through movements after a protected left; a car that cannot stop may run them into opposing left-turners, and the release was invisible to the guard | All junction (through vs opposing left) collisions in the stress runs |
| Box timer counted per release (default from 26 Nov, later; section 12) | In `runtime_v3` the 3 s box-clearance count was never reset when a release was interrupted and ran before the right-turn rule, so a later release could skip the check | Fake-TraCI regressions; 27 of 637 seen-suite runs change |

`--clearance-mode legacy_abrupt_red --box-clearance 0` reproduces the
historical results exactly (checked on all three cases). The correction changes
every comparator's results, so all comparisons below were rerun on the corrected
runtime (`runtime_v3` in `scripts/benchmark_corridor.py`). The current default
is `runtime_v5`, which differs from `runtime_v3` only in the box timer;
`--box-timer legacy_stale` reproduces `runtime_v3` exactly (section 12).

SUMO's junction collision checks (`--check-junction-collisions`, detection only;
traffic verified identical) were not enabled in earlier audits. They show
vehicle–pedestrian "crossing" collisions under every controller and guard,
mostly permissive right-turners and walkers on WALK. They are measured for every
comparator with a non-regression gate. A four-case probe suggested the vehicle
type's `jmCrossingGap` (3 m) contributed; the matched `demand_v2` study
(section 11) refuted that: at 10 m the totals do not change materially. The
traced mechanism is a walker stepping off the corner onto the crossing into a
turning vehicle that is already over it (median 0.18 m past its in-junction
waiting point, 4.3 m/s): SUMO pedestrians with WALK do not check for committed
vehicles, so no vehicle-side yield distance can prevent it.

## 3. Neighbour message contract `trafiq/neighbour-junction/1`

Implementation: `ai/neighbour_messages.py`. One message per junction per
simulated second, to each neighbour (J0↔J1↔J2), over a transport abstraction
(`InProcessBroker` here; a network transport must keep the same semantics).

| Block | Fields (units in names) | Quality |
|---|---|---|
| identity | `schema`, `sender`, `session` (run + boot counter), `sequence`, `map_version` (sha256 of `corridor.net.xml`), `sample_time_s`, `expires_at_s` (= sample + 3.5 s), `sensing_profile` | — |
| `signal` | actual `phase`, `elapsed_s`, `earliest_change_s` (minimum green / yellow end), `intention` = tentative windows per phase `{start_s, end_s}` | measured; intention labelled `tentative`, never a promise |
| `approaches[]` | per own arm: `queue_vehicles`, `detected_vehicles`, `queue_beyond_coverage`, `oldest_wait_s`, `discharge_veh_per_h`, `inflow_veh_per_h`, `coverage_m` | measured (TSH-1) or simulator_only (ideal) |
| `link_segments[]` | the part of each shared link this junction **owns** (the half nearest its stop line): `from_m`, `to_m`, `vehicles`, `halted`, `occupied_m`, `vehicles_detail` [[position, speed, spacing]] | measured / unavailable (values None, never 0) |
| `departures[]` | vehicles that crossed its stop line towards a neighbour: `count`, first/last crossing time, mean speed | measured |
| `outbound_forecast[]` | vehicles it expects to release towards a neighbour: `count`, `arrival_window_s` from tentative intention × measured queue × mapped length at the limit ±30 % | estimated, `confidence` 0.5 |
| `disruptions[]` | `pedestrian_clearance` (links held now), `boarding` at a stop on its exits | measured / simulator_only |

Quality labels: `measured`, `estimated`, `fused`, `unavailable`,
`simulator_only`. `validate()` rejects unknown schemas or maps, missing identity,
non-finite values, intentions not labelled tentative, unavailable values that
are not None, segment detail that disagrees with its count or leaves its owned
segment, and forecasts not labelled estimated.

**Ownership and double counting.** Two heads see each 280 m link from both
ends. Each owns the half nearest its own stop line; the upstream junction adds
only the reported vehicles beyond its own coverage, by position. Unknown far
ends are treated as half full, never empty or unlimited.

**Clocks and causality.** Sensing, publishing, expiry and decisions use
simulation time. Each simulated second: (1) every junction samples its own
sensors; (2) messages due by now are delivered (all sampled at ≤ t−1: the
broker's latency floor is one second); (3) every junction publishes its
sample. Decisions at t therefore never see a neighbour's decision at t. Wall
clock is recorded only as delivery latency for live telemetry. A paused
simulation publishes nothing and ages nothing; a new run creates a new
coordination layer and session; a restarted junction starts a new session
(sequence 0) and forgets its neighbour view, and receivers accept the new
session only if its samples are not older than the last accepted.

**Faults.** `CommProfile`: `ideal` (1 s), `delayed` (2–4 s, reorders),
`lossy` (30 % loss, 10 % duplicates, 0–2 s jitter), `outage` (each junction
silent for a long window, J1 restarts once). Stale or missing data means the
coordinated terms are dropped and the junction runs its local controller
(`fallback_local` in telemetry); the simulation and signal transitions are
never blocked.

## 4. The capacity-aware pressure controller

`ai/pressure_controller.py` documents the scoring and arbitration in full.
In short: per phase, the vehicles it can actually discharge (lanes read from
the stop line, stopping at the first vehicle the phase does not serve), plus
the queue held behind a shared-lane head it would release, capped by the space
on each receiving lane (zero if the exit is blocked), plus waiting people for
its crossings; in coordinated mode also forecast arrivals and the downstream
neighbour's tentative discharge. Arbitration: minimum green (environment) →
bounded fairness (90 s, after protected service) → maximum green → current
phase exhausted → actuated gap-out → switch only for a clearly larger backlog.
Every decision records its reason and per-phase components.

Design iterations, all on the tuning seeds (`m2/bench-v1..v4`): the textbook
form (minus downstream queue, absolute switching margin) was 1.52× the fixed
timer; adding gap-out fixed light traffic; crediting the backlog behind a
shared-lane head fixed J0's single-lane west arm, which had looked empty to
every phase. Ordinary max-pressure theory assumes unlimited buffers and no
switching loss; nothing here proves safety or optimality on short links.

## 5. Results

Method: `scripts/benchmark_corridor.py`, runtime `runtime_v3` (corrected guard,
box clearance, junction collision detection; its stale box timer, found later,
changes 27 of the 637 seen-suite runs when corrected, 25 of them stress runs:
section 12; the holdouts below were not rerun), every controller on identical
routes, seeds, physics, boarding and clearance. Cases come from the seed ledger
(`docs/corridor-seed-ledger.json`). Ratios are means of per-case ratios with a
paired bootstrap 95 % interval over cases. Completed-trip delay (SUMO time loss)
and unfinished vehicles are reported separately. Gates are listed in
`scripts/report_coordination.py` and were declared before the holdout was
opened (`m3/freeze-20261126.json`: 31 semantic digests, 13 controllers).

### 5.1 Untouched holdout — 15 cases (`holdout_20261125`, 5 seeds per scenario)

| Controller | Mean stopped (worst) | vs fixed [95 % CI], worst | vs shipped [95 % CI], worst | p95 trip delay s | Vehicle / pedestrian collision events | Waiting people |
|---|---|---|---|---|---|---|
| Fixed timer | 55.26 (96.07) | — | 1.785 [1.498, 2.057], 2.392 | 324 | 0 / 83 | 2.58 |
| Shipped supervised DQN | 40.19 (89.84) | 0.631 [0.521, 0.756], 1.093 | — | 438 | 0 / 35 | 1.79 |
| Pressure, ideal sensing (comparator 3) | 31.61 (66.71) | 0.515 [0.442, 0.595], 0.817 | 0.842 [0.778, 0.899], 1.021 | 390 | 0 / 37 | 1.86 |
| Coordinated, ideal sensing (comparator 4) | 31.50 (65.53) | 0.515 [0.445, 0.593], 0.802 | 0.847 [0.771, 0.913], 1.037 | 383 | 0 / 38 | 1.84 |
| **Pressure, TSH-1 200 m (primary candidate)** | **29.73 (62.39)** | **0.482 [0.413, 0.559], 0.756** | **0.788 [0.720, 0.847], 0.964** | 355 | 0 / 36 | 1.74 |
| Coordinated, TSH-1 200 m | 29.19 (60.89) | 0.480 [0.418, 0.551], 0.703 | 0.790 [0.723, 0.849], 0.938 | 354 | 0 / 39 | 1.74 |
| Coordinated, TSH-1, 30 % loss | 29.54 (59.75) | 0.482 [0.417, 0.556], 0.745 | 0.791 [0.726, 0.847], 0.922 | 352 | 0 / 42 | 1.76 |
| Coordinated, TSH-1, outages + restart | 29.31 (61.29) | 0.477 [0.412, 0.554], 0.729 | 0.780 [0.721, 0.832], 0.890 | 353 | 0 / 44 | 1.75 |
| Pressure, degraded 120 m | 29.93 (61.07) | 0.482 [0.416, 0.555], 0.726 | 0.787 [0.732, 0.834], 0.920 | 303 | 0 / 49 | 1.62 |
| Shipped DQN, bounded_service | 36.03 (79.21) | 0.573 [0.474, 0.692], 0.921 | 0.917 [0.841, 0.990], 1.223 | 403 | 0 / 37 | 1.72 |

Arrivals: fixed 49,981, shipped 50,342, primary candidate 50,967.

### 5.2 Holdout stress — 30 cases (spillback, heavy pedestrians, boarding × 5 holdout seeds)

| Controller | Mean stopped (worst) | vs fixed, worst | vs shipped, worst | Vehicle / pedestrian collision events | Waiting people |
|---|---|---|---|---|---|
| Fixed timer | 94.59 (124.32) | — | 1.151, 1.954 | 0 / 230 | 5.04 |
| Shipped supervised DQN | 98.22 (200.15) | 1.002, 2.234 | — | 2 / 168 | 3.60 |
| Pressure, ideal | 68.29 (130.69) | 0.684, 1.110 | 0.730, 1.050 | 0 / 128 | 4.01 |
| Coordinated, ideal | 69.21 (137.24) | 0.692, 1.123 | 0.740, 1.138 | 1 / 150 | 4.03 |
| **Pressure, TSH-1 200 m** | **66.31 (128.58)** | **0.662, 1.093** | **0.705, 0.994** | **0 / 141** | 3.94 |
| Coordinated, TSH-1 200 m | 65.36 (126.35) | 0.655, 1.047 | 0.698, 0.997 | 1 / 156 | 3.92 |

The shipped DQN is no better than the fixed timer under stress and breaks down
under heavy pedestrian demand (up to 2.2× fixed). Every adaptive controller,
including the candidate, fails to beat the fixed timer in some morning
heavy-pedestrian cases.

### 5.3 What communication contributes

Paired per-case ratios, coordinated ÷ the same controller without messages:

| Suite | Ideal sensing | TSH-1 200 m | Degraded 120 m |
|---|---|---|---|
| Holdout (15) | 1.003 [0.981, 1.022] | 1.004 [0.981, 1.024] | 1.006 [0.989, 1.021] |
| Holdout stress (30) | 1.012 [0.990, 1.034] | 0.994 [0.975, 1.013] | 1.013 [0.989, 1.042] |

Fault ÷ ideal transport: lossy 0.993–1.003, outage with restart 0.990–1.007.
**Communication made no measurable difference** in this design and these
scenarios, and its faults did no harm. Each junction already sees most of its
280 m receiving links, the short links never filled under the pressure
controllers, and the corridor's limits are junction capacity and shared-lane
blocking rather than platoon progression. This does not show communication
cannot help: other uses (offsets in unsaturated flow, incident detection,
sensor cross-checks) were not tested.

Sensing realism, TSH-1 200 m ÷ ideal: 0.934 [0.912, 0.959] (holdout, better in
13/15) and 0.970 [0.951, 0.987] (stress). The range-limited controller is
better because the bounded view caps how much a 1.5 km side-street queue weighs
against the corridor, not because it knows less. An explicit demand horizon in
the ideal scorer would be the matching design change.

### 5.4 Decision

**No replacement. The shipped supervised DQN remains the default controller.**
The primary candidate beats the shipped controller in every one of the 15
holdout cases (worst 0.964×) and the fixed timer in every one (worst 0.756×),
with more arrivals, lower 95th-percentile trip delay and no vehicle collision
events in any of the 45 holdout cases. It fails two declared gates:

1. Pedestrian collision events on the 15-case holdout: 36 vs shipped 35 (fixed 83).
   One event is well within count noise, but the gate was declared as a
   non-regression and is not relaxed after the fact.
2. It does not beat the matched fixed timer in 4 of the 5 morning
   heavy-pedestrian stress cases (worst 1.093×).

The coordinated variants share the second failure and add stress-case vehicle
collision events (one junction conflict with a 7 m trotro, two 4 cm minimum-gap
infringements after low-speed lane changes out of a blocked shared lane).
`--controller pressure --sensing tsh1_200m` remains selectable in
`diagnose_corridor.py` and the live server for further study.

A second untouched set (`holdout_m4_20261126`, below) re-tests the candidate
independently: 0.823× shipped on average [0.760, 0.882], but one morning case at
1.039× shipped and 43 vs 35 pedestrian collision events, so it fails the same
two kinds of gate there too.

### 5.5 Cooperative learning experiment (M4)

Choice and rationale. The evidence before training was that a transparent
capacity-aware rule already beat the shipped DQN and that hand-written use of
neighbour messages added nothing. The question worth the budget was therefore
whether a learner could extract value from neighbour information that the rule
could not, under realistic (TSH-1 200 m, lossy transport) inputs. With three
junctions and five actions, joint-action methods (QMIX-style centralised
training) add little expressiveness over independent learners with neighbour
inputs and a neighbour-weighted reward (the MA2C idea of spatially discounted
rewards; PressLight/CoLight-style pressure inputs), while costing more samples;
graph attention over two neighbours reduces to a learned weighting of two
slots. A partial, unverified literature pass is kept in
`logs/corridor-coordination-20261125/research/`; the full review workflow failed
on a usage limit, so these citations were not independently verified here.

Design (`ai/cooperative_policy.py`, `scripts/train_cooperative.py`): Double-DQN
per junction on schema `trafiq_pressure_features_v1` (53 inputs: per-phase
pressure components, own signal state, and per-neighbour freshness mask, age,
phase, forecast arrivals and queue towards it). Matched control: identical, with
neighbour slots masked. Warm start by cloning the pressure controller (3 expert
episodes), then 24 Double-DQN episodes anchored to the clone, in the deployed
runtime. Reward: own plus half of each neighbour's stopped vehicles, waiting
people and spilled exits (no reward for moving queues downstream, no offset
bonus). Two seeds per arm, 108 two-hour episodes in all. Bundles are
`trafiq-cooperative-bundle/1` and cannot be loaded as 46-input shipped policies.
Resume is exact (resumed = uninterrupted, identical model hashes).

Screening (tuning seeds, criteria declared before training): cloned-only
policies were catastrophic (8–18× the rule's stopped vehicles: imitation errors
compound in closed loop); fine-tuning recovered most snapshots to within ±5 % of
the rule, but not monotonically (one relapsed to 1.9×, one recorded a vehicle
collision event). Four of 20 snapshots passed; the best per arm were frozen
(`m4/freeze-m4-20261126.json`).

Untouched M4 holdout (15 cases, reserved before training):

| Controller | Mean stopped (worst) | vs shipped [95 % CI], worst | Vehicle / pedestrian collision events |
|---|---|---|---|
| Fixed timer | 55.62 (90.65) | 1.846, 2.395 | 0 / 68 |
| Shipped supervised DQN | 37.00 (83.38) | — | 0 / 35 |
| Pressure rule, TSH-1 200 m | 29.56 (61.89) | 0.823 [0.760, 0.882], 1.039 | 0 / 43 |
| Learned, local-only | 29.28 (56.72) | 0.876 [0.796, 0.954], 1.118 | 1 / 43 |
| Learned, neighbour-aware | 30.41 (62.67) | 0.918 [0.822, 1.015], 1.189 | 0 / 40 |

Paired: neighbour-aware ÷ rule 1.111 [1.047, 1.179]; local-only ÷ rule 1.065
[1.012, 1.122]; neighbour-aware ÷ local-only 1.042 [1.013, 1.071]. **The learned
policies were worse than the rule they started from, and adding neighbour
features made the learned policy measurably worse.** Both fail the gates
(off-peak regressions up to 1.19× shipped; a vehicle collision event for the
local arm). Nothing is promoted. A larger budget, a different reward or
on-policy methods might change this; this experiment does not show that.

## 6. Optional Ollama analysis

`ai/analysis_assistant.py` and `scripts/analyze_run.py`. A background worker
(stdlib HTTP, timeouts, bounded queue) sends a compact context of one recorded
run (run identity, measured outcomes, collision events, decision counts or
selected decisions, each with an evidence id) to a local Ollama model and
accepts only JSON that names this run, cites existing evidence ids for every
measured statement, labels explanations as hypotheses, and uses known junctions
and times inside the run. It never receives a controller, environment or TraCI
handle and nothing waits for it. **Ollama is not installed on this machine**,
so the adapter is tested only against a mock server (valid output accepted;
invented junctions, times, evidence and malformed output rejected; timeouts do
not block; a run with a slow assistant attached is identical to one without).
`analyze_run.py` reports "skipped" and exits 0 without Ollama. Any later LLM
controller experiment would belong in shadow mode under the same benchmark.

## 7. Live acceptance (actual socket TraCI)

- `validate_live_traffic.gd` (Godot headless, real server on port 8879; the
  unrelated listener on 8765 untouched): 86 rendered vehicles, 73 moving, phases
  observed, 0 failures.
- `validate_dashboard_telemetry.py --live`: 431 packets exactly match SUMO.
- `validate_websocket_stream.py`: reconnect and production client pass.
- `validate_visual_independence.py` live case: identical per-second decisions at
  50× with a fast client and 8× with a slow client.
- Live server `--controller coordinated --sensing tsh1_200m --comm-profile lossy`
  streams `coordinated_pressure` decisions with neighbour freshness.
- `validate_live_dashboard.mjs` (Playwright + Chrome) fails "Reconnect creates a
  fresh data connection", identically on the committed HEAD in a clean worktree:
  pre-existing. The server logs two client connections; the page-side counter in
  the test does not register the second one under Chrome's offline emulation.
- Not done: a rendered (non-headless) capture of the HUD in coordinated mode;
  headless checks are not image inspection.

## 8. Limits and what this does not show

- Simulator only: ideal or emulated sensing with assumed noise; no hardware,
  no conflict monitor, no approved controller transitions, no field data.
- Vehicle–pedestrian collisions are pre-existing in the SUMO model for every
  controller; not caused by the vehicle yield distance (`demand_v2` study) but by
  walkers stepping into turning vehicles already over the crossing. Fixing it
  needs either a pedestrian-model change or signal-side protection of turns
  during WALK. A 4 s leading pedestrian interval (section 12) cut these events
  by 39 % but cost 5–18 % more stopped vehicles under every adaptive controller
  and caused two junction collisions; it is selectable, not default.
- Shared through/left lanes with protected-only lefts remain the dominant
  structural constraint; a network change (dedicated left bays) is out of scope.
- The protected-left phases show WALK on the crossings their left-turners leave
  over, so those arrows yield from their first second; turners can be stranded
  in the box when the phase ends, and the 3 s box cap then releases conflicting
  traffic into them (traced at J1 under `runtime_v5` and `runtime_v6`, section
  12). Removing it needs a phase-plan or box-rule change with matched reruns.
- The per-case gates are strict relative to run-to-run sensitivity (single cases
  move ±10–15 % with small runtime changes); they were kept as declared.
- TSH-1 movement intent uses SUMO turn indicators and a measured split; real
  indicator usage and detection rates in Accra are unknown.
- Communication was evaluated for capacity, arrival and intention sharing only.

## 9. Reproduce

```sh
.venv/bin/python3 scripts/workspace_manifest.py --output RUN/manifest.json
.venv/bin/python3 scripts/run_checks.py --output RUN/checks python godot
LIBSUMO_AS_TRACI=quiet .venv/bin/python3 scripts/benchmark_corridor.py --output RUN/bench \
  --suite known --controllers fixed shipped pressure coordinated pressure_tsh1 coordinated_tsh1 --workers 4
.venv/bin/python3 scripts/report_coordination.py RUN/bench/summary-known-runtime_v5.json
LIBSUMO_AS_TRACI=quiet .venv/bin/python3 scripts/benchmark_corridor.py --output RUN/lpi \
  --suite known --controllers fixed shipped pressure_tsh1 --runtimes runtime_v5 runtime_v6 --workers 4
.venv/bin/python3 scripts/compare_runtimes.py RUN/lpi/summary-known-runtime_v5-runtime_v6.json \
  --base runtime_v5 --test runtime_v6 --cases
LIBSUMO_AS_TRACI=quiet .venv/bin/python3 scripts/diagnose_corridor.py --controller pressure \
  --sensing tsh1_200m --route corridor_routes.rou.xml --seed 42 --check-junction-collisions --output RUN/p.json
# runtime_v3 parity: --box-timer legacy_stale; older parity: --clearance-mode legacy_abrupt_red --box-clearance 0
# leading pedestrian interval (selectable, not default): --leading-interval 4
# stranded vehicles (selectable, not default): --box-hold clearing, --protected-arrows
LIBSUMO_AS_TRACI=quiet .venv/bin/python3 scripts/train_cooperative.py --output ai/checkpoints/corridor/NEW \
  --arm coordinated --seed 4041
```

The reserved holdouts in the ledger are now opened; a future promotion study
needs a new reserved set (`build_seed_ledger.py --write` adds none
automatically; add a reservation before running anything on it).

## 10. Tests

All run through `scripts/run_checks.py` (bounded subprocesses, one log each,
script errors listed separately from the known macOS/Godot shutdown warnings).

| Check | What it covers |
|---|---|
| `validate_neighbour_messages.py` (17) | schema, broker determinism, latency floor, delay/loss/duplicates/reordering/staleness/restart/wrong map, SUMO integration with outage + restart (causality ≥ 1 s, fallback, legal transitions) |
| `validate_coordinated_control.py` (14) | head-of-lane blocking and backlog credit, blocked exits, half-full unknown, fused segments without double counting, pedestrians, minimum green, gap-out, hold, override, fairness after protected service, maximum green, stale fallback, determinism |
| `validate_crossing_safety.py` | clearance contract on real geometry in every mode (119/119 walkers, no green-to-red cut, no release into an occupied box before 3 consecutive busy seconds, leading-interval yields only after the head start, clearing hold and protected arrows, a J1 left-turner stranded in the box: released into under the plain cap, waited for under the clearing hold), legacy parity, fake-TraCI regressions for the five review findings of section 12, the stranded-vehicle rules of section 13 and the refused option combinations |
| `validate_visual_independence.py` (5) | decision replay of the shipped DQN and the coordinated controller without SUMO/Godot; restyled presentation copy gives identical traffic; cache excludes presentation; live socket-TraCI at 50× with a fast client and 8× with a slow client gives identical per-second decisions and signals |
| `validate_analysis_assistant.py` (6) | Ollama adapter against a mock server |

## 11. Demand version 2: vehicle yield distance 10 m (26 November)

Approved by the user as a separate demand version: `simulation/demand_v2/`
(`scripts/build_demand_version.py`, manifest with source and output hashes) sets
the car and trotro `jmCrossingGap` from 3 m to SUMO's default 10 m; nothing else
changes and the original route files remain `demand_v1`. Stress variants were
regenerated from it (`build_stress_scenarios.py --demand-dir simulation/demand_v2`).
`benchmark_corridor.py --demand v2` runs it. A fresh holdout
(`holdout_demand_v2_20261126`) was reserved before any v2 run and evaluated under
a v2 freeze (`v2/freeze-demand-v2-20261126.json`; 900 runs, inputs identical to
the freeze).

**The yield distance is not what causes the pedestrian collisions.** Matched
per case (same seeds, all 15 comparators, 64 seen cases), totals moved within
noise in both directions — fixed timer 108 → 105 (22 regression cases) and
83 → 79 (first holdout); 200 m pressure 54 → 61 and 36 → 43 — and traffic was
unchanged (paired stopped-vehicle ratios 0.98–1.02), except the shipped DQN on
the tuning seeds (1.079× [1.001, 1.187]). The earlier four-case probe that
suggested halving was noise. About 2,700 events per version share one mechanism:
the vehicle is a median 0.18 m past its in-junction waiting point at 4.3 m/s
when a walker steps off the corner onto the crossing; in the traced runs 54 % of
them happen within 3 s of a green starting and 76 % within 8 s. SUMO walkers with
WALK do not check for vehicles already committed to the crossing.

Fresh v2 holdout (15 standard + 30 stress cases):

| Controller | Standard: vs shipped [95 % CI], worst | Gates | Stress: vs shipped, worst | Gates |
|---|---|---|---|---|
| Pressure, TSH-1 200 m (declared primary) | 0.781 [0.724, 0.838], 0.957 | pass | 0.657, 0.975 | fail: 2 morning heavy-pedestrian cases vs fixed, 1 vehicle collision event |
| Coordinated, TSH-1 200 m | 0.787 [0.727, 0.846], 0.967 | pass | 0.649, 0.957 | pass |
| Coordinated, TSH-1, 30 % loss | 0.785, 0.967 | pass | 0.657, 0.971 | fail (incl. 1 vehicle collision event) |
| Shipped supervised DQN | — | — | 1.038× fixed | 2 vehicle collision events |

The coordinated variant clearing every per-controller gate on this set is not
treated as a winner: 15 controllers were evaluated, it is indistinguishable from
the local version (paired ratios ≈ 1.00), its fault variant failed the declared
communication-failure requirement, and on demand_v1 it failed gates on both
earlier holdouts. **Decision unchanged: shipped models retained; demand_v1 stays
the default.** demand_v2 is kept as a versioned alternative.

## 12. Box-timer correction and a leading pedestrian interval (26 November, later)

**Review.** A first leading-pedestrian-interval draft (`runtime_v4`) was
reviewed before any benchmark ran. Five findings were reproduced on a fake TraCI
over the real network and fixed, each with a regression in
`validate_crossing_safety.py`; `runtime_v4` was withdrawn.

1. A WALK held by box clearance skipped the head start.
2. After the head start, walkers on that WALK held the turn until the crossing
   emptied (in heavy foot traffic, a whole phase) instead of making it yield.
3. The first second of a run could cut the initial green.
4. **Pre-existing in `runtime_v3`:** the 3 s box-clearance count was never reset
   when a release was interrupted, and the check ran before the right-turn rule.
   A right turn held through a protected-left phase, or a release held by
   walkers until its phase ended, could later open with no box check, e.g. the
   J0 or J2 north right turn at NS_LEFT → NS_THROUGH with a south left-turner
   still in the box.
5. Holdout freezes did not pin runtime settings.

**Corrections.** `box_timer="per_release"` (`crossing_safety.BOX_TIMERS`,
default, runtime label `runtime_v5`) checks the box last, on the final release
decision, and counts the 3 s cap from the first second that release was held
by the box; any interruption restarts it. `--box-timer legacy_stale` reproduces
`runtime_v3` exactly (36 tuning runs of fixed, shipped, pressure_tsh1 and
coordinated_tsh1 identical to both recorded summaries). Freezes now pin each
runtime's settings, every holdout's case list and the sha256 of
`benchmark_corridor.py`, `report_coordination.py` and `compare_runtimes.py`; a
holdout run refuses any change, and older freezes are refused. On the seen
suites (13 controllers, 637 runs) the timer correction changed 27 runs (0 of 117
tuning, 2 of 286 known, 25 of 234 stress): pedestrian collision events
2,300 → 2,281, vehicle collision events 4 → 4, paired stopped-vehicle ratios
0.998–1.010. Sections 5 and 11 were measured on `runtime_v3`; the opened
holdouts were not rerun.

**The leading pedestrian interval** (`scripts/leading_interval.py`,
`--leading-interval S`; `runtime_v6` = `runtime_v5` + 4 s). A turn (`l`, `r`,
`t`) not yet released that crosses a crossing whose WALK is requested but
box-held, or began less than S seconds ago, stays red. After the head start it
opens as a permissive `g`, yielding to the walkers already on that WALK. Walkers
left on a crossing whose WALK has ended still hold it, and an open movement is
never cut. It is accepted only with `hold_release` and `per_release`.

**Criteria, declared before any result** (progress log): v6 against v5 on the
tuning, known and stress suites — (1) shipped pedestrian collision events fall
≥ 20 %; (2) no controller's total rises; (3) no controller gains a vehicle
collision event or teleport in any suite; (4) shipped and pressure_tsh1: paired
stopped ratio ≤ 1.03 with upper 95 % bound ≤ 1.05 per suite, arrivals ≥ 0.995;
(5) the same two: waiting pedestrians ≤ 1.05.

**Results.** 13 controllers × 49 cases × 2 runtimes, 1,274 runs. An
independent recomputation and audit (`logs/…/lpi/forensics/tools/audit.py`)
confirmed the settings of every run, identical code, route, model and seed
digests within each pair, no cached reuse, and the summary numbers.

| Controller | Pedestrian collision events (49 cases) | Vehicle collision events | Stopped v6 ÷ v5: tuning | known | stress | Arrivals v6 ÷ v5 (worst suite) |
|---|---|---|---|---|---|---|
| Fixed timer | 273 → 154 (−44 %) | 0 → 0 | 1.009 [0.987, 1.026] | 1.030 [1.016, 1.047] | 0.994 [0.975, 1.012] | 0.999 |
| Shipped supervised DQN | 174 → 95 (−45 %) | 0 → 0 | 1.082 [1.042, 1.127] | 1.139 [1.089, 1.197] | 1.176 [1.100, 1.265] | 0.986 |
| Shipped DQN, bounded_service | 157 → 79 (−50 %) | 1 → 2 | 1.098 [1.048, 1.162] | 1.080 [1.050, 1.111] | 1.126 [1.074, 1.179] | 0.992 |
| Pressure, ideal | 165 → 109 (−34 %) | 0 → 0 | 1.070 [1.031, 1.112] | 1.076 [1.051, 1.104] | 1.087 [1.052, 1.123] | 0.997 |
| Coordinated, ideal | 168 → 102 (−39 %) | 0 → 1 | 1.119 [1.072, 1.170] | 1.079 [1.053, 1.107] | 1.106 [1.061, 1.158] | 0.994 |
| Coordinated, ideal, 30 % loss | 151 → 118 (−22 %) | 1 → 0 | 1.068 [1.018, 1.125] | 1.076 [1.056, 1.100] | 1.071 [1.042, 1.098] | 0.998 |
| Coordinated, ideal, outages | 176 → 111 (−37 %) | 0 → 1 | 1.115 [1.054, 1.185] | 1.085 [1.058, 1.112] | 1.096 [1.046, 1.148] | 0.996 |
| Pressure, TSH-1 200 m | 172 → 111 (−35 %) | 0 → 0 | 1.080 [1.043, 1.122] | 1.088 [1.070, 1.107] | 1.082 [1.053, 1.112] | 0.997 |
| Coordinated, TSH-1 200 m | 165 → 97 (−41 %) | 0 → 0 | 1.072 [1.043, 1.105] | 1.068 [1.052, 1.085] | 1.089 [1.053, 1.127] | 0.997 |
| Coordinated, TSH-1, 30 % loss | 168 → 105 (−38 %) | 0 → 0 | 1.072 [1.054, 1.091] | 1.087 [1.064, 1.112] | 1.087 [1.055, 1.124] | 0.997 |
| Coordinated, TSH-1, outages | 153 → 97 (−37 %) | 0 → 0 | 1.079 [1.045, 1.112] | 1.077 [1.064, 1.091] | 1.072 [1.044, 1.098] | 0.998 |
| Pressure, degraded 120 m | 173 → 103 (−40 %) | 2 → 0 | 1.088 [1.056, 1.121] | 1.077 [1.050, 1.104] | 1.090 [1.053, 1.127] | 0.996 |
| Coordinated, degraded 120 m | 186 → 108 (−42 %) | 0 → 0 | 1.078 [1.043, 1.117] | 1.078 [1.052, 1.105] | 1.054 [1.018, 1.091] | 0.997 |

Over all controllers pedestrian collision events fell 2,281 → 1,389 (−39 %);
mean waiting pedestrians moved 0.97–1.03× (shipped and pressure_tsh1 0.97–1.01). Criteria 1, 2 and 5 pass.
**Criteria 3 and 4 fail.** Every adaptive controller stopped 5–18 % more
vehicles (the fixed timer, with long greens, 1.03× at most), and three
controllers gained stress-suite vehicle collision events. The likely cost
mechanism (not measured separately): the head start removes 4 s of turning
capacity at the start of short adaptive greens, and a turn held at the head of
a shared lane also stops the through traffic behind it. The shipped DQN, which
never saw a head start in training, loses most on the known and stress suites.

**The vehicle collisions under the head start, traced.** Four events, three
distinct (coordinated and coordinated_outage share one). Each was reproduced
exactly (`trace_corridor.py --expect`) and rerun with the interval switched off
from a chosen second (`forensics/tools/lpi_off_at.py`; with no switch it
reproduces the benchmark exactly).

- *J1, evening heavy-pedestrian stress, coordinated, 1736 s.* The protected
  westbound left arrow was held for the first 4 s of a 12 s phase, then ran as
  a permissive yield behind walkers whose WALK on its exit crossing had started
  with it. A left-turner was still in the box when the phase ended; box
  clearance held the opposing through for its 3 s maximum and then released it
  into the turner. Interval off from 15 s before that phase: no collision; off
  after the hold: the identical collision. **Caused by the head start.**
- *J1, morning heavy-pedestrian stress, shipped_bounded, 4343 s.* The same
  stranded westbound left-turner. The conflicting southbound left was held 3 s
  for its box-held WALK, 4 s by the head start and 3 s by box clearance, then
  released as the stranded car moved off. Interval off before the earlier phase
  or before this release: no collision (the second run had a different J1
  junction event at 6143 s); off just after the release: the identical
  collision. **Caused by the head start.**
- *J0, evening spillback stress, shipped_bounded, 5187 s.* A gap 2 mm below
  SUMO's 2.5 m minimum after a through car changed lanes behind a right-turner
  that braked for yellow at the stop line. Interval off from 15 s before: the
  identical event, so the head start did not act on these vehicles; the run had
  diverged earlier. Not attributable to it.

The same mechanism occurs without the head start (traced: `runtime_v5`
coordinated_lossy, same case, 2600 s). Every protected-left phase shows WALK on
the crossings its left-turners leave over (NS_LEFT: c1 and c3; EW left: c0 and
c2), so the guard makes the arrow yield from its first second. At J1 the
westbound turners queued in the box behind the walkers, the 12 s phase ended,
and the 3 s box cap released the opposing through into the last one. The head
start made this more likely: it took 4 s off the arrow and put the walkers
ahead of the turners.

**Decision.** Under the declared criteria the leading interval does not clearly
help, so no holdout was opened. `runtime_v5` is the default for every
controller; `--leading-interval` stays selectable, not default; the shipped
models are unchanged. Untested ideas for a better design: exempt protected
arrows or extend them by the head start; do not release a movement into a
vehicle stopped in the box; tune or retrain the adaptive controllers with the
interval in the loop. Any variant needs its own declared criteria and a fresh
holdout, because these 49 cases have now informed the design. Evidence:
`logs/corridor-coordination-20261125/lpi/` (study, comparisons, parity,
forensics, checks).

## 13. Vehicles stranded in the junction box (26–28 November)

**Problem.** Section 12 traced the J1 junction collisions to one mechanism,
present with or without the head start. Every protected-left phase shows WALK
on the crossings its left-turners leave over, so the guard makes the arrow
yield. The turners wait inside the box, the phase ends, and the 3 s
box-clearance cap releases conflicting traffic into the last one.

**Measurement** (measurement-only wrapper, 108 runtime_v5 runs, each identical
to its recorded result):
- 46 % of cap expiries (688 of 1,495) released a movement or WALK while a
  vehicle on a conflicting movement was still inside; 609 of the 688 were in
  stress cases.
- The first vehicle inside was a left-turner 67 % of the time, through traffic
  20 % and a right-turner 12 %. 95 % of them were moving.
- 2,249 of 2,281 runtime_v5 pedestrian collision events involve right-turners;
  only 23 involve left-turners.

Every run now reports `box_releases_occupied`: the releases that take effect
while a conflicting vehicle is inside, counted after all decisions, in every
mode.

**Two selectable options** (`CrossingSafety`, hold_release + per_release only):

- `box_hold="clearing"` (`runtime_v7c`, `--box-hold clearing`). After the 3 s
  cap, a release keeps waiting while a conflicting vehicle is still inside, up
  to 12 s from the first held second. The exception is a blocked exit: if every
  such vehicle is stopped behind a stopped vehicle beyond the junction within
  3 m, the plain cap applies, so spillback cannot lock the junction.
- `protected_arrows=True` (`runtime_v7a`, `--protected-arrows`). While a left
  arrow is requested, the crossings it turns over show DON'T WALK, and the
  arrow stays protected.

Validation:
- Deterministic fake-TraCI regressions cover a moving occupant, a stopped one
  with no leader, a blocked exit, a stopped chain, the 12 s maximum, the 1736 s
  pattern, arrows with a straggler, the interaction with the leading interval,
  and refused option combinations.
- On real SUMO the validator strands a J1 westbound left-turner inside the box.
  With the plain cap, conflicting movements are released into it 5 times; with
  the clearing hold, never (35 extended holds). An independent check found no
  early release.
- An adversarial review found six issues, all fixed before the study. Two
  mattered most: the benchmark's semantic-source list named a non-existent file
  and missed `ai/corridor_sensing.py` (no earlier result was affected), and the
  first measurement counted phantom releases under the runtime_v3 timer.
- A design review led to amended criteria, declared before any result was
  read. Both the original and the amended verdicts are given.

**Results** (13 controllers × 49 seen cases × 3 runtimes = 1,911 runs; the new
runtime_v5 runs reproduce the recorded ones exactly):

| | runtime_v7c (clearing hold) | runtime_v7a (protected arrows) |
|---|---|---|
| Releases into an occupied box (mechanism check) | 3,311 → 6 (−99.8 %) | 3,311 → 816 (−75 %) |
| Vehicle collision events (all controllers) | 4 → 0, none new | 4 → 4 |
| Pedestrian collision events | 2,281 → 2,127 (−6.8 %) | 2,281 → 2,688 (+17.8 %) |
| Shipped DQN stopped vehicles: tuning / known / stress | 0.996 / 1.010 / **1.038** [1.002, 1.084] | 0.931 / 0.947 / 0.758 |
| Pressure, TSH-1 200 m, stopped vehicles: tuning / known / stress | 1.006 / 0.999 / 1.015 | 0.980 / 0.987 / 0.893 |
| Mean waiting pedestrians | 0.98–1.00× | **1.57–1.94×** |
| Worst pedestrian wait, pressure TSH-1 (tuning, stress) | 81 → **104** s, 91 → **106** s | 81 → 121 s, 91 → 125 s |
| Declared criteria | fails C4 (shipped stress); amended set also fails the lock check (3 of 39 controller-suites) and the worst pedestrian wait | fails C3, C4 (all-controller bound), C5 |

The clearing hold does what it was designed to do, and cheaply: on average
8.8 extra held link-seconds per two-hour run. All four runtime_v5 junction
collisions disappeared, and pedestrian collisions fell. Its costs fall outside
the declared bounds:
- the shipped DQN stops 3.8 % more vehicles under stress, where it is already
  unstable;
- the 200 m pressure controller's worst pedestrian waits grow by 15–23 s.

The review explains the pedestrian cost. The WALK side of the hold also waits
for vehicles that have already crossed that crosswalk, and the same phase's
right-turners, released while the WALK is held, can keep the hold going.

Two occupied releases remain:
- one at the 12 s maximum, with a J1 southbound left-turner still stopped
  inside;
- one under the blocked-exit rule.

Protected arrows remove the waste the plan already has: under runtime_v5,
walkers on an arrow's exit crossing often keep the arrow from showing at all.
So they cut stopped vehicles for the shipped DQN by up to 24 %, but walkers pay
for it: up to 1.9× the waiting and 18 % more pedestrian collisions.

**Decision.** Neither variant clearly helps under the declared criteria, so no
holdout was opened. runtime_v5 stays the default. Both options stay
selectable; the shipped models are unchanged.

A promotion candidate would be the clearing hold with its WALK test
restricted, measured again on the seen suites before any holdout:
- for a crossing on a vehicle's entry arm, count only vehicles still on their
  first internal lane;
- do not let vehicles on movements open this second extend a hold.

This study cannot show a collision reduction (about four events per runtime).
The evidence is that the mechanism is removed and no measurable harm results.

Evidence: `logs/corridor-coordination-20261125/stranding/`. That folder holds
`measure/` (baseline), `study/`, `criteria-v7c-v7a.txt`, the parity spot runs,
and `tools/`, which has the wrappers, the evaluation and the switch-off driver
`variant_off_at.py`.

## 14. Refined hold: conflict-zone geometry (28 November)

`box_hold="geometric"` (`runtime_v7d`, `--box-hold geometric`) refines the
clearing hold. Each movement's path through the junction, and every conflict
zone, are computed once from `corridor.net.xml`; an independent check
reproduced the zones to within 0.24 m. A vehicle inside holds a release only
until its rear is 1 m past the zone where its path meets the released movement
or crosswalk. After 3 s, only vehicles left over from a previous phase keep the
hold going, for up to 12 s. Every run now also reports
`box_releases_in_conflict`: releases made while a vehicle had not yet cleared
the conflict zone. Under runtime_v5, 40–56 % of the lane-based "releases into
an occupied box" in the sampled stress runs had only cleared vehicles inside.

Results (1,274 runs; criteria declared before the run, C1 on the conflict
count; runtime_v5 parity 637/637):

| | runtime_v7c (clearing) | runtime_v7d (geometric) |
|---|---|---|
| Releases with a vehicle still in the way | — | 2,286 → 531 (−77 %) |
| Vehicle collision events | 4 → 0 | 4 → 0 |
| Pedestrian collision events | −6.8 % | −6.4 % |
| Shipped DQN stopped vehicles: tuning / known / stress | 0.996 / 1.010 / 1.038 | 1.059 / 1.015 / 1.039 |
| Pressure TSH-1 stopped vehicles: tuning / known / stress | 1.006 / 0.999 / 1.015 | 1.000 / 0.994 / 1.016 |
| Pressure TSH-1 worst pedestrian wait, tuning | 81 → 104 s | 81 → 95 s |
| Verdict | fails C4, lock check, C5 worst wait | fails C4, lock check, C5 worst wait |

**Decision: no holdout; runtime_v5 stays the default.**

The geometry halves the pedestrian-wait cost but not the shipped DQN's. That
policy reacts to changes in release timing it never saw in training: its
time-in-phase input overstates the service a held release gives.

The review of the geometric hold found a pre-existing perception gap in every
runtime. The guard sees vehicles only on internal lanes, so a vehicle whose
front has left the junction while its rear is still over the exit-side
crosswalk is invisible. In two stress runs, 54 and 85 WALK releases came with
such a body on the crosswalk (SUMO's walkers waited).

Before any further box-hold study, the guard should see these exiting
vehicles: those on an outgoing edge with lane position below their length. A
policy that observes held releases would also need training with the guard in
the loop. Details and the minor findings: progress log, 28 Nov.

## 15. Exiting vehicles: the guard's blind spot (28 November)

The guard lists vehicles only on internal lanes, and SUMO puts a vehicle on the
lane its front is on. So a vehicle whose front has left the junction is
invisible while its rear (up to 4.5 m for a car, 7 m for a trotro) is still
inside, often over the exit-side crosswalk. Every exit lane starts exactly at
the far edge of its crosswalk.

The new option `exit_tails` (`runtime_v8`, `--exit-tails`) counts a vehicle on a
movement's exit lane, at a position below its length + 0.5 m, as still inside
on that movement. It is attributed by the edge it came from, and it holds
conflicting releases under the same per-release 3 s cap as any other occupant.
SUMO lists a lane's vehicles by ascending position, so the scan is cheap. The
validator asserts that order on every exit lane, every second of its real
replays. In a validator replay, a car stuck with its rear over J1's north
crosswalk got WALK at once without the option, and only after the 3 s cap with
it.

Measured in every run as `box_releases_onto_tail`: under runtime_v5, 135,736
releases on the 637 seen runs were made while an exiting vehicle of a
conflicting movement was still partly inside. With the option, 5,911 (−96 %).

Results (1,274 runs, criteria declared before the run, runtime_v5 parity
637/637):

| Measure | runtime_v5 → runtime_v8 |
|---|---|
| Releases onto an exiting vehicle | 135,736 → 5,911 (−96 %) |
| Pedestrian collision events | 2,281 → **2,465 (+8.1 %)** |
| Vehicle collision events | 4 → **5** (all new: stranded J1 turners, section 13) |
| Shipped DQN stopped vehicles: tuning / known / stress | **1.069 / 1.038 / 1.027** |
| Pressure TSH-1 stopped vehicles | 1.009–1.012 |
| Verdict | fails C2, C3, C4, C5 |

**Decision: no holdout; runtime_v5 stays the default; `--exit-tails` stays
selectable.** The fix closes the blind spot, but in this simulator that costs
pedestrian safety: SUMO's walkers never stepped onto an exiting car, they
waited at the kerb.

Delaying WALK lets the same phase's right-turners get ahead of the walkers, and
more walkers then step into a turner already on the crosswalk, the dominant
collision mechanism of section 2. Sections 12–15 together show the same
sensitivity in both directions:
- delaying turners relative to WALK (the leading interval) cut pedestrian
  collisions by 39 %;
- delaying WALK relative to turners (exit tails) raised them by 8 %.

Any further change to release timing should therefore control the order of
walkers and turners explicitly, not only box occupancy. A tail should also hold
only the releases it is still in the way of: 60 % of the tail holds in one
reviewed run were for crosswalks the vehicle had already passed. The shipped
DQN reacts to every such timing change (+3–7 % stopped vehicles), because it
never saw the guard in training.

## 16. Exit tails with turners held behind walkers (28 November)

runtime_v8 showed that delaying a WALK lets the same phase's turners start
before the walkers. The leading interval already keeps that order: a turn
crossing a crosswalk whose WALK is held stays red, and once the WALK shows it
waits a further head start. 1 s is the shortest head start in SUMO's 1 s steps.

`runtime_v9` is exit tails + a 1 s interval; `runtime_v9n` is the 1 s interval
alone, a reference arm. Results: 1,274 runs against the matched runtime_v5
runs, criteria declared before the run.

| | runtime_v9 | runtime_v9n |
|---|---|---|
| Pedestrian collision events | 2,281 → 1,602 (**−29.8 %**) | 2,281 → 1,603 (**−29.7 %**) |
| Vehicle collision events | 4 → 4 | 4 → 2 |
| Releases onto an exiting vehicle | −97 % | −14 % |
| Pressure TSH-1 stopped vehicles: tuning / known / stress | 1.032 / 1.026 / 1.017 | 1.012 / 1.024 / 1.018 |
| Shipped DQN stopped vehicles: tuning / known / stress | 1.082 / 1.042 / 1.064 | 1.035 / 1.056 / 1.086 |
| Verdict | fails C4, lock check, C5 worst wait | reference: would fail C4 and C5 worst wait |

**Decision: no holdout; runtime_v5 stays the default.** `--leading-interval 1`
(with or without `--exit-tails`) stays selectable.

The order rule held everywhere: on real SUMO, in the validator and in a
reviewer's fuzz, no turn opened before its walkers. Under runtime_v5, 768 of
6,144 fuzzed turn releases came while their WALK was still held.

**What sections 12–16 add up to:**

- **Pedestrian safety in this simulator is governed by the order of walkers
  and turners at the start of WALK:**

  | Change in order | Pedestrian collisions |
  |---|---|
  | Turners 4 s behind walkers (v6) | −39 % |
  | Turners 1 s behind (v9n) | −30 % |
  | Walkers delayed behind turners (v8) | +8 % |

  Box occupancy matters less: the clearing and geometric holds gave −6 %.
- **The 1 s interval is the best trade found.** It keeps three quarters of the
  4 s benefit. It costs the 200 m pressure controller 1–2 %, within the
  declared traffic bounds, against 8 % at 4 s.
- **Every guard change failed on the shipped supervised DQN's traffic:**
  - the 4 s interval cost it +8–18 % stopped vehicles;
  - the clearing hold +4 % under stress;
  - the geometric hold +4–6 %;
  - exit tails +3–7 %;
  - the 1 s interval +4–9 %.

  That policy was trained without the guard. Its inputs (time in phase,
  queues) do not see held releases.

The gates were declared for shipped and pressure_tsh1 together, so the shipped
DQN's sensitivity blocks guard changes that the pressure controller tolerates.
Two ways forward, each a separate declared study with a fresh holdout:

- train or fine-tune a policy with the guard in the loop;
- evaluate the M3 primary candidate (pressure, TSH-1 200 m) together with the
  1 s interval against the shipped DQN on runtime_v5. On the first holdout that
  candidate failed promotion by one pedestrian collision event (36 vs 35).

## 17. Promotion study: pressure TSH-1 with the 1 s leading interval (28 November)

**Setup** (declared in the progress log before any computation):
- Candidate: the capacity-aware pressure controller with TSH-1 200 m sensing,
  under `runtime_v9n` (runtime_v5 + 1 s leading interval).
- Incumbent: the shipped supervised DQN and the fixed timer, under runtime_v5.
- Gates: the M3 gates (section 5.4, `report_coordination.py`), unchanged,
  applied as a system comparison matched by case.
- Decision set: a fresh holdout (`holdout_promotion_20261128`, 15 standard + 30
  stress cases), reserved and frozen before any run.

The seen-suite screening passed every gate. The holdout:

| | Standard (15 cases) | Stress (30 cases) |
|---|---|---|
| Stopped vehicles vs shipped [95 % CI], worst | 0.863 [0.820, 0.902], 0.999 | 0.688 [0.603, 0.767], **1.113** |
| Stopped vehicles vs fixed, worst | 0.492, 0.785 | 0.655, **1.070** |
| Pedestrian collision events: candidate / shipped / fixed | 24 / 43 / 77 | 102 / 165 / 216 |
| Vehicle collision events | 0 | 0 |
| p95 completed-trip time loss: candidate / shipped | 360 / 372 s | 572 / 979 s |
| Waiting pedestrians: candidate / shipped | 1.79 / 1.78 | **3.93 / 3.57 (1.102×)** |
| M3 gates | pass | fail (five failures across three gates): 3 morning heavy-pedestrian cases above the fixed timer, 1 boarding case above shipped, waiting pedestrians 1.102 × shipped |

**Decision: no replacement.** The shipped supervised DQN and runtime_v5 stay the
default; both pressure TSH-1 and `--leading-interval 1` stay selectable.

On the standard holdout the candidate clears every gate. It beats the shipped
controller in all 15 cases, with 44 % fewer pedestrian collision events. Under
stress, too, it is far better on average: stopped vehicles −31 %, pedestrian
collision events −38 %, 95th-percentile trip delay −42 %.

But the declared gates are per case. The candidate still loses to the fixed
timer in the morning heavy-pedestrian cases. That failure was found in M3 on the
first holdout, and the same controller without the interval shows it again on
these fresh seeds, so it belongs to the controller, not to the interval.

An independent audit recomputed every gate from the 270 raw reports and checked
each run's settings, models and digests against the freeze. It confirms the
verdict and found no reasonable reading of the gates that flips it.

For context: the shipped DQN itself loses to the fixed timer in all 10
heavy-pedestrian stress cases (1.24–2.03×), where the candidate loses by 1–7 %.

Replacing the default therefore needs a controller change that wins those
cases. On 28 November the user decided to keep the M3 gates unchanged,
including the per-case fixed-timer gate; future promotion studies use them as
they are, on a newly reserved holdout.
