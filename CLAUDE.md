# CLAUDE.md — TrafIQ project brief (authoritative current state)

Project branding is **TrafIQ** (renamed from ATCS-GH). The active checkout is
still `/Users/osborn/Developer/ATCS-GH`. Preserve existing versioned sensor
schema IDs and archived experiment/network files; their identifiers and hashes
are compatibility contracts, not display branding.

> Read this first. Active scope was updated **2026-11-18**: the single junction
> is gone from the repository (see below). The July history and benchmark
> sections below are retained reference; current corridor deployment reports
> and the active-scope section take precedence. Keep this brief and `README.md`
> in sync when scope or architecture changes. **Latest control work (26 Nov):**
> the "Corrected runtime, communication and coordinated control" section below
> and `docs/corridor-coordination.md` supersede older control findings
> (its section 12, later on 26 Nov: box-timer fix and the leading-interval study;
> section 13, 26-28 Nov: vehicles stranded in the junction box).

## Corrected runtime, communication and coordinated control (26 November 2026)

Full report: `docs/corridor-coordination.md`; working log:
`docs/corridor-coordination-progress.md`; evidence:
`logs/corridor-coordination-20261125/` (gitignored). Nothing committed or installed.

- **Root causes (traced, not the network):** morning 20261121 min-gap event =
  `CrossingSafety` cut a permissive right turn `g → r` when a walker entered its
  own WALK crossing (car 0.67 m from the line at 7.7 m/s); evening 20261121 =
  supervisor ageing rule (90 s) chops every green to minimum under saturation.
- **Runtime corrections, default for every controller** (`crossing_safety.py`):
  `mode="hold_release"` (an open link is never cut to red; walkers hold only the
  *release* of a conflicting movement; open turns yield as `g`), no phantom
  yellow (the env's yellow strings mark red through links yellow after a
  protected left; a link shows yellow only after green), and `box_clearance_s=3`
  (a release, including WALK, waits while a conflicting vehicle is in the box;
  conflict matrix from net.xml `<request foes>`, link 0 is the rightmost bit),
  counted **per release** (`box_timer="per_release"`, later 26 Nov: the check
  runs last and an interrupted release restarts its 3 s cap; `runtime_v3` had a
  stale count that let some later releases skip the check).
  Benchmark label for the current runtime: `runtime_v5`. Exact parity:
  `--box-timer legacy_stale` = `runtime_v3` (the label of the 26 Nov results);
  `--clearance-mode legacy_abrupt_red --box-clearance 0` = pre-25-Nov results.
- **Leading pedestrian interval** (`scripts/leading_interval.py`,
  `--leading-interval 4` = `runtime_v6`; selectable, **not default**): 13
  controllers × 49 seen cases, pedestrian collision events −39 %, but 5–18 %
  more stopped vehicles for every adaptive controller and two traced J1
  junction collisions (a westbound left-turner delayed by the head start is
  stranded in the box; the 3 s box cap then releases a conflicting movement into
  it). Failed declared criteria 3 and 4, so no holdout was opened.
- **Stranded vehicles** (section 13; selectable, **not default**):
  `--box-hold clearing` (`runtime_v7c`: after the 3 s cap a release keeps
  waiting, up to 12 s, while a conflicting vehicle is still inside, unless its
  exit is blocked) removed 99.8 % of releases into an occupied box and all 4
  junction collisions, with pedestrian collisions -6.8 %. It failed the declared
  gates: shipped DQN +3.8 % stopped under stress, and worst pedestrian waits
  +15-23 s, because its WALK test also waits for vehicles already past the
  crosswalk. `--protected-arrows` (`runtime_v7a`) cut shipped stopped vehicles
  by up to 24 % but raised pedestrian waiting 1.6-1.9×. No holdout was opened.
  Every report now has `box_releases_occupied` (measurement only).
  `--box-hold geometric` (`runtime_v7d`, section 14: hold only for vehicles not
  yet past the conflict zone, computed from net.xml) also removed all 4 junction
  collisions (pedestrian collisions -6.4 %), but failed the same gates (shipped
  DQN +3.9-5.9 %; worst pedestrian wait +17 %). It is selectable, not default.
  **Known perception gap (every runtime):** the guard sees vehicles only on
  internal lanes, so a vehicle whose front has left the junction while its rear
  is still over the exit crosswalk is invisible. `--exit-tails` (`runtime_v8`,
  section 15) closes it: releases onto an exiting vehicle -96 %. In SUMO it
  raised pedestrian collisions by 8 %, because WALK delays let same-phase
  turners get ahead of walkers. It failed the gates and is selectable, not
  default. Lesson: the leading interval (turners after walkers) cut pedestrian
  collisions; delaying walkers raised them. Control the walker/turner order
  explicitly in any further timing change.
- **1 s leading interval** (section 16): `runtime_v9` (exit tails + 1 s) and
  `runtime_v9n` (1 s alone) both cut pedestrian collisions about 30 %
  (2,281 → 1,602), and no turn ever opened before its walkers. Pressure TSH-1
  costs only +1-3 %, but the shipped DQN costs +4-9 %, so both failed C4. No
  holdout was opened. Every guard change so far fails on the shipped DQN
  (trained without the guard).
- **Promotion study** (section 17): pressure TSH-1 + 1 s interval against
  shipped/fixed on runtime_v5, using the M3 gates and a fresh frozen holdout
  (`holdout_promotion_20261128`, now **opened**).
  - It passes every gate on the 15 standard cases: 0.863× shipped, pedestrian
    collisions 24 vs 43.
  - It fails stress: 3 morning heavy-pedestrian cases are above the fixed
    timer, 1 boarding case is above shipped, and waiting pedestrians are
    1.102× shipped. An independent audit confirms the verdict; shipped itself
    loses to fixed in all 10 heavy-pedestrian stress cases.
  - **The user decided (28 Nov) to keep the M3 gates unchanged**, including the
    per-case fixed-timer gate. Do not propose loosening them. A replacement
    must win those cases, on a newly reserved holdout.
  - **Shipped models retained.** The heavy-pedestrian failure belongs to the
    controller: it is the same without the interval.
- **Supervisor:** `supervisor="shipped"` stays default; `"bounded_service"` is an
  experimental revision (mixed: better on average, regresses some cases).
- **New controllers (selectable, not default):** `ai/pressure_controller.py`
  (capacity-aware pressure with shared-lane backlog credit, gap-out, bounded
  fairness) and `CoordinationLayer` with `ai/neighbour_messages.py` (schema
  `trafiq/neighbour-junction/1`, 1 Hz, latency floor 1 s, deterministic broker,
  fault profiles ideal/delayed/lossy/outage) and `ai/corridor_sensing.py`
  (`ideal` oracle, `tsh1_200m`, `tsh1_degraded`; assumed noise). Use
  `diagnose_corridor.py --controller pressure|coordinated --sensing --comm-profile`
  or the live server's `--controller`. The HUD labels their reasons and shows
  neighbour freshness.
- **Results (frozen, untouched holdouts):** pressure with TSH-1 200 m sensing beat
  shipped in all 15 holdout cases (0.788× [0.720, 0.847]) and fixed (0.482×), but
  failed declared gates (pedestrian collision events 36 vs 35; 4 morning
  heavy-pedestrian stress cases not beating fixed; on the second holdout one case
  1.039× shipped). **Communication made no measurable difference** (paired ratios
  0.994–1.013, all CIs include 1); faults did no harm. **Shipped models retained.**
- **M4 cooperative learning** (`ai/cooperative_policy.py`,
  `scripts/train_cooperative.py`, bundles in
  `ai/checkpoints/corridor/_cooperative_20261126/`): behaviour cloning alone was
  catastrophic in closed loop; fine-tuned policies were worse than the rule they
  imitated (1.07–1.11×) and the neighbour-aware arm was worse than its matched
  local control (1.042× [1.013, 1.071]). Not promoted.
- **Evaluation tools:** `scripts/benchmark_corridor.py` (ledger suites,
  semantic-input cache, bootstrap CIs, gates, holdout freeze),
  `scripts/report_coordination.py` (tables + declared gates),
  `scripts/build_seed_ledger.py` + `docs/corridor-seed-ledger.json` (every
  reserved holdout is now **opened**; reserve a new set before any promotion
  study; freezes pin runtime settings, holdout cases and the harness scripts, and
  refuse while a run loads an unpinned repository module),
  `scripts/compare_runtimes.py` (matched per-controller runtime comparison),
  `scripts/trace_corridor.py` (read-only per-step forensics, `--expect` parity,
  counterfactual `--switch-clearance-at`), `scripts/run_checks.py` (bounded
  checks, error lines vs benign warnings), `scripts/workspace_manifest.py`,
  `scripts/build_stress_scenarios.py` (`simulation/stress/`, test-only demand).
- **Gotchas:** never edit a semantic source while a benchmark runs (subprocesses
  load it at run time); `--check-junction-collisions` is detection only and reveals
  pre-existing vehicle–pedestrian "crossing" collisions under every controller
  (walkers stepping into turning vehicles already over the crossing; the
  `demand_v2` study showed `jmCrossingGap` 3 → 10 m does not change them);
  `validate_crossings.gd` needs
  `/private/tmp/crossing-replay-corridor.json` from `validate_crossing_safety.py
  --output /private/tmp/crossing-replay`; an unrelated `python -m doorman`
  listens on 127.0.0.1:8765, so use other ports and never kill it;
  `validate_live_dashboard.mjs` fails its reconnect counter on HEAD too
  (pre-existing). Ollama is not installed; `scripts/analyze_run.py` skips cleanly.

## Active scope — 16 November 2026

Interface branding is **monochrome with an orange accent**, not green. The
corridor scene uses `CorridorHUD.gd` with collapsible Traffic/Scene/Controls
inspectors; see `docs/corridor-interface.md`. Preserve its measured-data and
selected-junction command contracts. The old single-junction `UI.gd` is gone.

**N6 corridor only:** J0 Achimota → J1 Asylum Down → J2 Nima. The launcher has
one corridor launch/resume action. **The single junction was removed on
18 Nov 2026**, at the user's request, so all work goes into the corridor:
- Visualizer: `Main.tscn`/`Main.gd`, `Intersection.gd`, `UI.gd`, `MetricsChart.gd`,
  `PlayerController.gd` (V walking), `assets/network/single.json`,
  `scripts/visualizer_server.py`, `validate_metric_single.gd` and every
  single-only branch in scripts and tools. Preview tools take no scene argument.
- AI and data: `ai/traffic_env.py`, `best_model.pth`, `best_model_v1_38dim.pth`,
  `trained_model.pth`, `train_agent.py`, `run_ai.py`, `run_baseline.py`,
  `_eval_best.py`, `_per_scenario_baselines.py`, `eval_scenarios.py`,
  `eval_multi_seed.py`, `metrics_logger.py`, the scenario builders,
  `simulation/intersection.*`, `nodes/edges/connections`, `routes.rou.xml`,
  `simulation/scenarios/`, the single-junction CSVs in `data/`, the dashboard's
  `/analytics` page, `docs/phase1_notes.md`, and the single-junction TSH-1
  adapter (`emulate_arm_frames`, `state_from_frames`, `TSH1Receiver`,
  `validate_tsh1_interface.py`, `eval_tsh1_sensor_range.py`).
- Everything is kept at the local annotated tag **`single-junction-archive`**
  (commit `b46dacd`). Do not revive the single junction as a development target.

Files hashed into the corridor training-resume contract
(`train_corridor_deployment.py`) and audit fingerprints
(`validate_corridor_candidates.py`): on 25–26 Nov `crossing_safety.py`,
`corridor_runtime.py`, `corridor_controller.py` and `diagnose_corridor.py` were
changed for the confirmed guard defects and new selectable modes, and
`scripts/leading_interval.py` was added to both source lists (the only change
to `train_corridor_deployment.py`), so older paused deployment runs cannot
resume and cached audits re-run (by design).
Still untouched: `corridor_env.py`, `occupancy.py`, `dqn_agent.py`,
`trotro_service.py`, `corridor.net.xml` and
`visualizer/assets/transit/stations.json`. They keep historical comments about
`traffic_env`, the unused `single` key in `stations.json` and
`TrotroService(corridor=False)`. Tidy those only alongside a real change.

The policy/runtime is Python + SUMO (`ai/corridor_env.py`,
`ai/corridor_controller.py`, `scripts/corridor_runtime.py`); the three shipped
policies use 46 observations and five actions. Godot is the presentation client.
Read `docs/traffic-observation-contract.md`: artwork, cameras, lighting and
render rate must not influence semantic traffic observations or decisions.
Physical roads, vehicles, pedestrians, signal state and qualified sensor
measurements remain relevant. Real occlusion belongs in the perception model,
not an implicit dependency on a cosmetic scene edit.

For new intelligence work, start from `docs/corridor-coordination.md` (26 Nov:
corrected runtime, communication, benchmark and decision), then
`docs/corridor-next-session-prompt.md` for the original brief. Historical
results below were measured on the pre-26-Nov guard and do not supersede the
current runtime. Launcher checks:
`visualizer/tools/validate_corridor_launcher.gd`; preview:
`visualizer/tools/preview_launcher.gd`. Launch waits for actual traffic data,
keeps failures visible, supports retry/resume, and offers an optional dashboard.

## What this is
TrafIQ is an adaptive traffic-control simulator for the **three-junction N6
Nsawam Road corridor, Accra**. Double-DQN agents and a safety supervisor control
SUMO traffic; Godot 4 renders the corridor over WebSocket.
Founder: Osborn Dogbe (Valiborn Technologies). Motto: "Valiborn Tech. Build Beyond."
The earlier motto, "Relax, it works.", is retired.

## The one-paragraph story (how we got here)
The single junction shipped a working model, then we discovered three real
problems and fixed each: (1) the AI had **all-green phases** that greened the
left arrow against oncoming through traffic → junction-box deadlock; removed →
**protected-left only**. (2) Heavy scenarios were **over capacity** (graded the
AI against an impossible target) → recalibrated to solvable demand. (3) The
reward was **unbounded** (gridlock-trap) → bounded + clipped. Then we built a
**continuous "day"** training profile (realistic ramps + the N→S directional
flip) and **removed the ambulance-priority feature** entirely (it was a
hard-coded override, not learned — removing it makes the AI's results honest).

## Architecture notes and visualizer history
- `ai/dqn_agent.py` — Double-DQN (46→256→256→5 per corridor junction),
  `greedy_action()`, ε-greedy. The live bridge is
  `scripts/corridor_visualizer_server.py`.
- Launcher gotcha (PR #21–#22): the Flask dashboard is local **HTTP**; Osborn's
  default browser is Safari with **HTTPS-Only on**, which refuses http:// URLs
  (and resolves localhost→::1 while Flask binds IPv4). So `ServerManager.gd`
  opens `http://127.0.0.1:5050?tab=live` via `open -a` (Chrome first, then
  Brave/Edge/Chromium/Firefox), not the default browser. Keep local web UIs on
  127.0.0.1 + a non-Safari browser.
- `visualizer/` — Godot 4.6.3 project (open + F5; binary at
  `/Applications/Godot 4.6.3.app/Contents/MacOS/Godot`). Kenney Car Kit vehicles,
  dual signal heads (horizontal overhead + 2-light pole head), township with
  setbacks + gutters. The corridor scene (`CorridorMain`) now
  matches the single junction: dual signal heads + stretched/widened junctions
  (PR #8), day/night + weather + clouds (PR #10), street lights + utility poles +
  pole sensors (PR #11), lengthened road arms (PR #12), and a **zoned township**
  (PR #13) — then `EnvironmentBuilder._build_corridor` (since replaced by
  `CityDistrictBuilder`) laid themed districts across the flanking blocks, with
  `ResidentialTrafficManager` ambient cars on the south suburb's street grid. A free-fly **drone** (press **H**: mouse-look + WASD + Space/Ctrl
  + Shift boost — a small **DJI-style quadcopter** via `DroneController`),
  roadside concrete gutters, and utility poles were added (PR #14; the drone was
  reworked from a helicopter to the small quad in PR #15; sensors mount on the
  actual mast-arm side in PR #17; cars cast real headlight beams in PR #18).
  **Nov 2026**: the pole camera + separate radar are replaced by the **TSH-1 sensor
  head** (radar, wide/tele cameras, thermal) on a band-clamp saddle above the mast arm
  (`SensorBuilder.gd`). `Sensor_CCTV` / `Sensor_Radar` remain as anchors on the head
  so `tools/validate_street_details.gd` and `preview_street_details.gd` still work.
  Each junction has ONE NEMA TS2 signal cabinet (`SignalCabinet_<jid>`: battery backup + 5G
  antenna, beside the south pole on the SE corner, door facing away from the junction) in place of
  the old box at every pole; each pole has a `PullBox`, and **K** also draws the duct runs to the
  cabinet in magenta. Every approach also has a far-side through head + left arrow
  (`SignalHardware.far_side`, `_lights[approach]["far"]`) on the pole at its far-left corner, lit with
  the approach's own state. Each corner pole also carries two ITE pedestrian heads (hand /
  walking person; `shaders/ped_lens.gdshader`), one per crossing at that corner, run by
  `PedestrianSignals.gd`: WALK while SUMO's crossing is green, a flashing hand while walkers are
  still on a crossing after WALK ends (crossing_safety.py holds traffic for them), steady hand
  otherwise. `validate_street_details.gd` checks all of this.
  Filling stations carry the project's own "Sankofa" fuel brand, not a real retailer. The
  corridor's three are metre-scale `FuelStation.gd` stations (see "Filling stations and
  billboards" below). Stations sit so street lamps land on kerb strips, not driveways.
  The football grounds come from `AccraStreetscape.football_ground` (stand on the side away
  from the junction; masts register night lights in `_stadium_lights`), and the utility
  poles from `PowerLines.gd`. (The raster infill `_infill_lots` and the backdrop went with
  the single-junction scene; the corridor town is laid out by `CityDistrictBuilder`.) Ground
  shader kinds 7 (mown turf) and 8 (bare laterite) were added for the pitch, tracks and farms.
  **K** now paints each sensor's road footprint (wide camera, thermal, tele, radar) from
  its true field of view, head height and 10° tilt; ranges are shortened to the scene
  (`COVERAGE` in `SensorBuilder.gd`). The drone airframe (`DroneAirframe.gd`) is now a
  compact folding consumer quad: slate fuselage, top battery, staggered front/rear arms,
  short feet and a single-sided 3-axis gimbal. The `animate_flight` API is unchanged, and the
  `RotorBlur` name stays because `validate_drone.gd` skips it in the envelope check.
  **PR #23** (in `UI.gd`, since replaced by `CorridorHUD.gd` and removed): the corridor overview panel showed per-approach N/E/S/W
  queue mini-bars per junction (severity-colored, wait tooltips) — fed from the
  per-approach `queues`/`wait_times` the server always sent. **PR #24** added a
  green-wave strip (J0—J1—J2 phase dots; links glow when adjacent greens align),
  a live "vs fixed timer" badge (server tags `scenario` + `baseline_wait` in the
  packet; `corridor_visualizer_server.py` gained `--route` for evening/off-peak),
  per-junction phase hold timers, and a rolling veh/min throughput readout.
  **PR #25**: smooth vehicle/ped motion via **snapshot interpolation**
  (`SnapClock.gd` — adaptive playback clock keyed to the packets' authoritative
  `sim_time`, rendering ~1.5 sim-secs behind newest; entities lerp between KNOWN
  snapshots, never extrapolate). This supersedes the reverted April attempt
  (165df1c) which failed by using client *arrival* times — don't retry that.
  Launcher now defaults to **1.5× sim speed** (`ServerManager.DEFAULT_SIM_SPEED`;
  real-time reads slow on the compressed roads); SnapClock auto-adapts to any
  `--speed`. **PR #26** (engine loops later removed; see Sound below): procedural
  **traffic soundscape** (`TrafficAudio.gd`, auto-attached by VehicleManager — 10 doppler-tracked engine
  emitters pitch-following SUMO speeds w/ petrol + trotro-diesel voices,
  congestion-driven stochastic horns, moving-traffic wash bed; drone buzz
  lowered to −16 dB beneath it).
  **PR #19** (boards and brands since replaced; see "Filling stations and billboards") added brand **billboards** (`BillboardBuilder` — Ghanaian brands +
  Valiborn, emissive/night-glow, road-facing; a sign near a junction sits on the
  cross-street, so place them between junctions), **rebuilt the airport** (KOTOKA
  terminal + tower/beacon + hangar + jets, all clear of the runway), **rebuilt
  the football pitch** (mown stripes + full markings), gave the institutional +
  hospital blocks **keep-clear zones** (generic corridor frontage now skips any
  registered exclusion zone — see `_place_corridor_building`) so they hold a car
  park + trees / a hospital campus + GOIL gas station instead of clutter, and put
  **utility poles on ONE curb** only. **Gotchas:** (1) junction anchors and road
  geometry now come only from `CorridorGeometry.gd`/`TrafficLayout.gd` (the old
  triplicated constants are gone); (2) the south-suburb street grid is duplicated in
  `EnvironmentBuilder._corridor_residential` and `ResidentialTrafficManager.NODES`
  (`GRID_OFFSET`) — keep their coords matched or cars drive off the asphalt.
  (No Godot automation here — parse-check with `Godot --headless --check-only
  --script` + a headless scene-load, then verify visually.)

## Metric renderers (15 Nov 2026)

This supersedes the historical compressed-corridor geometry notes above.
`CorridorGeometry.gd` reads `visualizer/assets/network/corridor.json`, exported
read-only from `simulation/corridor.net.xml` by `scripts/export_corridor_geometry.py`.
One scene unit is one metre; junction Z anchors are 0/300/600. Roads, stop bars,
crossings, vehicles and pedestrians share those coordinates. Do not reintroduce
the old 0/30/60 mapping or truncate queues to fit it. `MetricRoadBuilder.gd`
builds network surfaces; `EnvironmentBuilder._build_metric_corridor` sets scenery.
Decorative neighbourhood/airport layouts remain separate. `--check` detects a
stale export.

Run exporter `--check`, `validate_metric_corridor.gd`, `validate_zoning.gd`,
`validate_transit.gd`, `validate_crossings.gd` and `validate_live_traffic.gd` for
related changes. Generate crossing replays with `validate_crossing_safety.py`.
On restricted macOS runs, give Godot a writable `--log-file` under `/private/tmp`.
Keys 1/2/3 focus junctions, 0 overview, H drone; flight retains its speed keys.
No SUMO network, route, observation or checkpoint changes were made for this
migration. Full details and limitations: `docs/streetscape.md`.

## Scenarios
`simulation/corridor_routes.rou.xml` (morning, S→N heavy, recalibrated ×0.65 to
2164 veh/h by `scripts/recalibrate_corridor.py`), `corridor_routes_evening.rou.xml`
(the N→S flip) and `corridor_routes_offpeak.rou.xml` (light); the last two are
generated from the morning template by `scripts/build_corridor_scenarios.py`.
Fixed-timer baselines: `data/corridor_baselines.csv` (`run_corridor_baseline.py
--route … --label …`).

## Key facts / gotchas (don't re-learn these the hard way)
- **All-green phases deadlock the box** — never reintroduce them.
- **Reward must stay bounded/clipped** or heavy traffic hits the gridlock trap.
- **SUMO occupancy is already 0–1** (checked on 1.27.1): `getLastStepOccupancy` is vehicle
  lengths ÷ lane length, gaps excluded, and an edge's value also averages its sidewalk lane.
  Read it through `ai/occupancy.py` (`fullness`: vehicle lanes only, 1.0 = bumper to bumper),
  never ÷100. Corridor state slot 45 stays on the old ÷100 scale (`LINK_OCCUPANCY_FEATURE =
  "legacy"`) because the shipped corridor checkpoints were trained on it; switch to
  `"fullness"` only together with retrained checkpoints. See `docs/corridor-occupancy-fix.md`.
- **The shipped corridor checkpoints are a strong draw**: three fresh 240-episode retrains
  (Nov 2026, including a faithful re-run of their own setup) didn't reproduce them on the
  audited cases. Never swap corridor models on one training run; train several and choose by
  the supervised audited cases + seeded runs.
- **TSH-1 sensor interface** (Nov 2026): `docs/tsh1-sensor-interface.md` has the arm-frame
  schema and the single-junction study behind it. `ai/tsh1_interface.py` now holds only the
  shared frame checks (`validate_frames`) and `LaneSpeedBlend`; `ai/tsh1_schema.py` the corridor
  scales, which `scripts/validate_deployment_contracts.py` checks against `corridor_env.py`.
  `ai/tsh1_corridor.py` provides the 46-slot corridor receiver, ideal emulator
  and wire-only supervisor API; `scripts/validate_tsh1_corridor.py` checks every
  second. Simulator exit occupancy/turn intent are labelled oracles and rejected
  by physical-input defaults. Exact simulator round trips do not prove hardware
  accuracy; range saturation, turn intent, link fusion and physical interlocks
  still need validation.
- **Corridor deployment training (14 Nov):** the `train_corridor.py` CLI now uses
  `train_corridor_deployment.py`, requiring an isolated `--output`. Use immutable
  model manifests, complete-episode resume and matched `validate_corridor_candidates.py`
  audits. Never install a model from training reward alone. Optional version-matched
  `libsumo==1.27.1` runs experiments much faster (`LIBSUMO_AS_TRACI=quiet`); use
  separate processes and keep the live viewer on normal TraCI. Details/results:
  `docs/corridor-deployment-validation.md`.
  Results: six warm-start runs / 72 full episodes / 24 screened snapshots;
  none passed the replacement gate. Calibrated fullness weights reproduce
  shipped traffic outcomes on all 22 cases, but are not promoted. Keep shipped
  weights, legacy slot 45 and graded capacity off. Fresh holdouts exposed a
  minimum-gap event on morning seed 20261121 and worse-than-fixed stopped
  vehicles on evening 20261121; both are now regression cases, not unseen
  promotion evidence. Exact per-case results/model hashes are retained in
  `docs/corridor-deployment-results.json`.
- **Right-turn yellow clearance:** `CrossingSafety` must retain right-turn yellow
  while the straight movement is yellow. Testing only `Gg` there cut right turns
  straight to red and caused emergency braking/minimum-gap collisions. Pedestrian
  occupancy still overrides conflicting movements; protected-left right turns
  remain red.
- **No emergency/ambulance feature anywhere** (removed 2026-06-13).
- **Don't rebuild `simulation/corridor.net.xml` casually.** `build_network.py` now needs an
  explicit `--corridor`; model bundles and the TSH-1 lane map pin the file's sha256.
- The Godot launcher (`ServerManager.gd`) uses `<repo>/.venv/bin/python3` when it exists, then
  the pyenv/Homebrew/system Pythons.
- Deployable models are `ai/checkpoints/corridor/best_J{0,1,2}.pth` (force-tracked, with a
  manifest); other checkpoints and logs are gitignored.

## Corridor (3-junction, `ai/corridor_env.py`) — TRAINED + ROTATION-HARDENED (PR #9, #20)
Brought in line 2026-06-13 (protected-left 5 actions, emergency removed,
STATE_SIZE 46, per-junction `expert_action`). **Now TRAINED (PR #9).**
**Phase 0–3 done (2026-06-21, PR #4–#7):** (0) local reward ported to the
bounded/normalised + clipped form (MAX_QUEUE 150/lane 75/wait 1200, REWARD_CLIP
±40); (1) `run_corridor_baseline.py` → protected-left (NS 40/15, EW 25/10,
offset-capable); (2) morning demand recalibrated ×0.65 → 2164 veh/hr (baseline
corridor 143s, J0 276s / J1 77s / J2 76s in `data/corridor_baselines.csv`;
pristine in git history + gitignored `simulation/_pre_recal_corridor/`); (3)
`train_corridor.py` ported to the v4 methodology — per-junction `expert_action`
warm-start (EXPERT_FRAC 0.70), maximin best-model selection over JUNCTIONS
(worst-junction rolling wait ÷ baseline, floored 60s, ε-gated ≤0.10), scenario
rotation. **Phase 4 (2026-06-23, PR #9):** trained on the morning scenario only
→ greedy eval corridor 13.6s vs 143.1s (−90.5%). **ROTATION-HARDENED
(2026-07-01, PR #20):** retrained FRESH on a 3-scenario rotation — morning (S→N
heavy) + evening (N→S flip) + off_peak (light) — generated by
`scripts/build_corridor_scenarios.py` from the morning template, baselined via
`run_corridor_baseline.py --route … --label …` (now writes the CSV: evening
134.8s, off_peak 25.6s). Best saved ep 120 (worst junction 0.07×). Official
greedy eval (`eval_corridor.py` now takes `--route`) beats the protected timer on
all three: **morning 14.0s (−90%), evening 11.1s (−92%), off_peak 3.4s (−87%)** —
more robust than the morning-only model (16.4s evening / 4.7s off_peak).
Deployable models force-tracked at `ai/checkpoints/corridor/best_J{0,1,2}.pth`
(morning-only backup in `_v1_morning_only/`; re-eval per scenario with
`eval_corridor.py --route <scenario>.rou.xml`). (At the time the single junction
was the flagship; the corridor is now the only product.)

## Git
Default branch `main`; flagship merged via PR #1 (`5eff94f`); v4 (emergency
removal + continuous-day + corridor modernization) merged via PR #2 (`dc5e72a`).
Commit messages end with `Co-Authored-By: Claude ...`. Don't commit model
`.pth` files mid-retrain (training writes checkpoints live). The local tag
`single-junction-archive` holds the removed single junction; push it with
`git push origin single-junction-archive` to keep it on GitHub.

## Queued / TODO
- Corridor full revival — **DONE** (Phases 0–4 + visualizer): trained, official
  greedy eval corridor 13.6s vs 143.1s baseline (−90.5%), models shipped (PR #9).
  Optional follow-ups: evening/off-peak corridor scenarios for richer rotation.

## Compact corridor town (16 November 2026)
`CityDistrictBuilder.gd` fills a 368 × 1000 m developed strip around the three
metric junctions. The previous metropolitan sprawl has been replaced with
larger high-street premises, mixed-height corner blocks, shared paved courts,
interior compounds and connected local streets. Reserve those streets before
building the frontage; clip their footways at main and local junctions.
The later section-by-section pass removes the uniform square-lot infill and
town-wide laterite slab. CityDistrictBuilder.sections() describes four bands:
J0–J1 commercial, J1–J2 civic, north of J2 residential/workshops, south of J0
market. UrbanBlockKit composes asymmetric building wings, service canopies,
solar panels, courtyard parking and covered market aisles. Keys 5–8 focus these
sections outside drone mode. Surface kinds 9/10 use non-periodic urban/natural
ground; do not reintroduce a repeated small ground photo over the whole town.
`AirportBuilder.gd` is the active detailed two-stand airport, uniformly scaled
by 1.5. AirportLayout reserves a 144 × 213 m site at (135,50) plus its J0 access
road. The airfield is compressed scenery. Key 4 frames it. Use
validate_city_expansion.gd, validate_airport_weather.gd, validate_zoning.gd and
validate_metric_corridor.gd for current placement checks. Roads still match
SUMO metre for metre; scenery changes do not alter the network or checkpoints.

## Accra street character (16 November 2026)
The earlier scenery read as a tidy temperate suburb (brick-brown blocks, grey
paved courts, lawns, nobody on the roadside). This pass gives the shared kit
and, above all, the **corridor** an Accra look. Roads, lanes, crossings,
footways, signals, stations, vehicles, networks, routes and checkpoints are
untouched. Full notes: the last section of `docs/streetscape.md`.

- **Kit (`AccraStreetscape.gd`)**: painted sandcrete over a darker dado; storey
  buildings with shops under a verandah; lock-up stores with steel doors, stock
  and a signboard each; long-span roofs in oxide red/blue/green/zinc or a flat
  slab with polytank, dish and starter bars; container kiosks; `uncompleted()`,
  `walled_plot()`, `telecom_mast()`, `footbridge()`, `tank_stand()`,
  `banana()`, `yard_parking()`. Trees are mango/neem/almond/flamboyant; palms
  are batched crowns. Shop, church and school names are invented in the style
  of Accra signboards. Keep to invented names and the project's own Sankofa /
  Valiborn brands; no real retailer, telecom or fuel brand.
- **Street life (`AccraStreetLife.gd`)**: umbrella traders, table sellers,
  produce heaps, hawkers with head pans, okadas, hand carts, direction boards,
  the open drain. Batched scenery only, never on a carriageway or footway,
  never counted as SUMO pedestrians or vehicles.
- **Trading apron**: shop fronts stand `_frontage_setback` behind the footway
  (7 m). Lamps and poles keep the first strip, then the
  corridor's drain, then swept earth with traders. `CityDistrictBuilder.
  _reserved()` keeps infill 8.9 m off the arterials for that reason; pass
  `roadside = true` only for boards, riders and shade trees.
- **Corridor landmarks** claim exclusion zones in `_build_metric_corridor`
  before the shop rows: two Sankofa filling stations, a footbridge at z 462
  (piers solid, deck has no collider because it crosses the road), three
  telecom masts, the lorry park beside the market, three metre-scale office
  towers and 16 × 12 m apartment blocks.
- **Ground**: GREEN, by the user's choice on 17 Nov 2026 (asked between the
  red-brown rework and the green ground of PR #29). Kind 10 (corridor plane,
  tint `4f6a33`) is green savanna; kind 3 was the removed single scene's grass
  and is unused. Inside the
  `town_rect` uniform (frayed edge) it is still mostly grass, worn to swept
  laterite in broad patches. Red earth stays in the roadside aprons, shoulders,
  yards and tracks, and the paved districts stay paved. Do not turn the open
  ground back to red-brown or straw. Kind 11 is blockwork. Kind 0 has a wall
  branch and an upward-face branch: the carriageway mesh uses kind 0, so leave
  the upward branch alone.
- **Gotchas**: (1) `StreetscapeMaterials.solid()` and coloured `surface()`
  materials carry `paint`/`shared` metadata; `_batch()` draws through the
  shared white material with the colour per instance. Do not mutate such a
  material afterwards to restyle batched geometry. (2) Trim emitted between
  `_detail = true/false` casts no shadow and hides beyond 140 m. (3) Earth
  plates thinner than about 2 cm above the ground plane shade dark at a
  distance; the corridor ground no longer casts shadows and shoulders are laid
  in 120 m lengths. (4) Call `set_metric_dimensions()` on a `VehicleActor`
  after assigning its transform, or the scale is lost and the car is toy-sized.
  (5) The decorative ambient walkers the metric migration disabled were removed
  on 17 Nov 2026 with the old compressed-mapping constants; PedestrianManager
  draws only SUMO pedestrians and `validate_street_details.gd` checks that.
- `tools/preview_views.gd` renders named camera views of the corridor in one
  launch: `-- /abs/out 13 0 "name=px,py,pz>lx,ly,lz@fov" ...`.

## Night, paved districts, lamps and sound (16 November 2026, later pass)
Details in the last section of `docs/streetscape.md`.
- **Night**: `TimeOfDayManager` owns a shadowless `MoonLight` and a brighter
  night ambient; `StreetLamp` has a wide 24 m cone; `LampPools.gd` (corridor)
  is one MultiMesh of additive quads that takes over as lamp spot lights fade
  with distance. Do not lower these back toward black: the user found night,
  and the road above all, too dark.
- **Vehicle lamps**: shared lens materials (off / on / brake), additive halo and
  road-pool meshes via `shaders/vehicle_glow.gdshader`, per-instance `boost`
  for braking. `validate_transit.gd` reads `_lamps` / `_brakes`.
- **Paved districts**: `CityDistrictBuilder.PAVED` (business quarter J0–J1 and
  the mall/bank frontage north of J1) are block-paved and clean; the rest of
  town keeps laterite aprons and worn patches on green ground (see Ground).
  `paved_at()` drives aprons, covered drains, kerbed side streets, tidy courts
  and frontages, and the kit's `clean_rects`. The user wants both kinds of
  Accra visible, not red earth everywhere.
- **Sound**: NO continuous engine, traffic-roar or murmur layer. Two synthesised
  attempts were both heard by the user as a fake engine noise that starts with
  the sim and never stops; do not add one back without real recordings and the
  user's go-ahead. `TrafficAudio.gd` plays only occasional horn taps, night
  crickets and day birds (quiet), owns the `AudioListener3D` and the master
  limiter, and **M** mutes everything. `scripts/build_soundscape.py` writes the
  six WAVs in `visualizer/assets/audio/` (`.gdignore`d, read with
  `AudioStreamWAV.load_from_file`). `AudioManager`'s 110 Hz hum is retired.
- **Drawn window**: `CorridorGeometry.VIEW` (x ±380, z −430…1030) is all the
  corridor scene draws of its 1.5 km approaches; roads, lamps, poles and
  shoulders are clipped to it, forest closes each end
  (`CityDistrictBuilder._road_ends`) and `VehicleManager._get_boundary_fade`
  fades vehicles at its edge. SUMO positions and all counts are untouched. The
  user asked for this because the long roads into nothing looked fake; a queue
  longer than a visible approach continues out of sight by design.
  SUMO still inserts every car 0.9–1.5 km out, so a fresh run used to show empty
  roads for ~1 min (first car in the window at 55 s, at a stop line at 77 s);
  the user saw cars "still coming from afar". Each live run now plays its first
  300 sim-s unpaced and unbroadcast under the same control
  (`corridor_visualizer_server.py` `WARMUP_SECONDS`; `--warmup 0` turns it off),
  so the first packet already has ~90 cars on the drawn roads. Do not shorten the
  SUMO approaches or move insertion to the window edge instead: the agents read
  whole 1.5 km lanes (`sumo_full_lane_bounded_v1`, lane mean speed especially),
  and versioned bundles pin `network_sha256` of `simulation/corridor.net.xml`.
- **Weather** is Clear / Overcast / Rain (indices 0 / 1 / 2). Harmattan was
  removed at the user's request; do not bring it back.



## Drone HUD and controls (17 November 2026)
The user found the old compass tape and 4 km north-up map useless. `DroneHUD.gd`
now has one heading-up navigation map (real roads clipped to
`CorridorGeometry.VIEW`, building footprints, live traffic with queued vehicles
in orange, view cone, junction rings, off-map pointers, compass letters on a
ring outside the disc), compact readouts (place relative to the nearest
junction, facing, height, distance home, speed), alerts only when needed, and a
controls card that folds into a "? Controls" hint. New keys in flight: **Q/E**
turn, **J** next junction, **?**/F1 controls card. 1/2/3 stay speed presets in
flight (a documented decision). Corridor flight is held to `VIEW` grown by
260 m. The rotor buzz is quiet at hover and silent while paused. Details:
last section of `docs/streetscape.md`; checks in `validate_drone.gd`; captures
with `tools/preview_drone_hud.gd`.

## Filling stations and billboards (17 November 2026)
The user reported both gone: the old corridor stations were 12 m models at the
compressed scale (dwarfed after the metric migration) and the old 4.8 × 2.25 m
boards stood 3–5 m up, hidden behind three-storey frontage. Replaced:
- **`FuelStation.gd`**: three Sankofa stations placed in
  `EnvironmentBuilder._build_metric_corridor` via `_place_fuel_station`: Asylum
  Down (+X side, z 147–193), Nima (−X side, z 649–695) and Ring Road (north of
  J1's west arm). Each has a 46 m frontage, a 30 m canopy with four pump islands and
  eight dispensers, a mart with an ATM, a car wash and quick-lube bay (Ring
  Road: a vulcanizer shed), a fenced LPG yard, an 8 m price pylon at the
  entry, flags, cars and attendants, and the brand painted on the canopy roof.
  Driveways fall between the lamp columns and poles already at the back of
  the footway; `keep_clear` lists those so the pylon and flags avoid them. The
  entry is the driveway the near-side (right-hand) traffic reaches first.
  Prices are illustrative. Plots are in `fuel_station_plots`.
- **`BillboardBuilder.gd` + `StreetSignLayout.gd`**: six corridor sites. In-town
  unipoles have 12 × 4 m faces 13 m up so they clear the roofs; V boards sit at
  both gateways (8.5 m up); a 10 × 5.6 m digital screen on J1's south-west
  corner cycles adverts and a live slide counting queued vehicles per
  junction. Artwork is painted procedurally (no image files); brands are
  invented, plus Valiborn's own ("Build Beyond."). `blocks_view()` keeps street
  trees out of each face's sightline. Print emission must stay
  `EMISSION_OP_MULTIPLY`: the default add washes faces to white at night.
- Checks: `validate_city_expansion.gd` (three stations, pylons, lights, no
  overlap with roads, footways, streets or billboard sites) and
  `validate_street_details.gd` (six boards, all three kinds, screen cycling,
  face height, night lighting).

