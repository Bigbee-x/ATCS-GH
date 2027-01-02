# TrafIQ

TrafIQ (formerly ATCS-GH) is Valiborn's adaptive traffic signal research for three junctions on Accra's N6 corridor, tested in simulation only. In our November 2026 tests, it averaged 37% fewer stopped vehicles than a fixed timer across 15 standard runs, though the slowest trips lost more time. Across 30 stress runs it did no better than the timer, and far worse in some with heavy pedestrian traffic. The older results below used an earlier setup and are kept for the record.

The existing checkout folder can remain `ATCS-GH`; the launcher resolves it
relative to the app. Versioned TSH-1 schema IDs, recorded experiment files and
simulation inputs retain their original identifiers to preserve compatibility
and validation hashes. New dashboard launches use `TRAFIQ_WS_PORT`;
`ATCS_WS_PORT` remains a supported fallback.
Restart the simulator and dashboard together after updating to the new branding.

> **Traffic intelligence for Accra.** TrafIQ now focuses on the three-junction
> N6 corridor. Double-DQN agents and a supervisor control SUMO traffic; Godot
> renders the city independently. The launcher opens this corridor only.
> See [current control findings](docs/corridor-coordination.md) (26 Nov 2026:
> corrected signal guard, neighbour messages, capacity-aware control and a frozen
> holdout benchmark; the shipped models remain active) and the
> [traffic observation contract](docs/traffic-observation-contract.md).
>
> *Valiborn Tech. Build Beyond.*

---

## Historical results (greedy policy, full 2-hour scenarios, 5 seeds)

These retained results predate the current deployment audit. They are not a claim
that today's supervised corridor passes every case.

The deployable models are evaluated frozen (ε = 0) against protected-left
fixed-timer baselines. **Mean ± std across 5 seeds — the AI beats the timer on
every scenario at every seed, including each scenario's worst seed.**
Reproduce with `python scripts/multi_seed_eval.py` (raw rows in
`data/multi_seed_eval.csv`).

### 3-junction corridor (`ai/checkpoints/corridor/best_J{0,1,2}.pth`)

| Scenario | AI wait (mean ± std) | Worst seed | Fixed timer | Improvement |
|---|---:|---:|---:|---:|
| corridor_morning | 13.0 ± 1.2 s | 14.4 s | 143.1 s | **−91%** |
| corridor_evening | 10.5 ± 0.5 s | 11.1 s | 134.8 s | **−92%** |
| corridor_offpeak | 3.4 ± 0.1 s | 3.4 s | 25.6 s | **−87%** |

Baselines are the recorded protected-left fixed-timer references in
`data/corridor_baselines.csv`. All results are **purely learned behaviour** — an
earlier hard-coded ambulance-preemption feature was removed so the numbers
reflect only what the agents learned.

The project started on a single junction (Achimota/Neoplan), where the same
method beat the fixed timer by 40–98% across five scenarios. It has been
removed so all work goes into the corridor; its code, models and raw results
are kept at the `single-junction-archive` git tag.

**Transferability (measured, not assumed):** checkpoints are junction-specific.
A swap test (`scripts/transfer_swap_test.py`, raw rows in
`data/transfer_swap_test.csv`) drops each corridor brain onto the other
junctions with zero retraining: every swapped configuration gridlocks
(~1,000× worse than the fixed timer) — partly out-of-distribution inputs
(different lane layouts), partly corridor coupling (one failing junction
spills back and collapses its neighbours). What transfers is the **platform**
— the env/reward design, training methodology, and calibration pipeline retune
a model for a new junction in hours on a laptop (full corridor training:
~2 h), warm-starting from existing weights.

---

## What it is

- **SUMO microsimulation** of the three-junction N6 corridor in Accra
  (J0 Achimota → J1 Asylum Down → J2 Nima/Tesano), with cars, trotros, and
  signal-respecting pedestrians.
- **Double-DQN control** (PyTorch): one agent per junction reads live per-lane
  queues/speeds/waits and picks the next signal phase every 5 s from a
  protected-left action set — `HOLD / NS_THROUGH / NS_LEFT / EW_THROUGH /
  EW_LEFT`. No all-green phases (permissive lefts deadlock the junction box).
- **Godot 4 visualiser**: a procedural 3D Accra corridor town — shops,
  traders, filling stations, billboards, airport, day/night + weather, street
  sound, a free-fly camera drone — fed live over WebSocket, with an in-scene
  corridor HUD and a Flask dashboard.

```
                               ┌─────────────────────────────────┐
                               │  Godot 4 visualiser (3D client) │
                               │  LauncherMenu → N6 corridor     │
                               └───────────────┬─────────────────┘
                                               │ WebSocket :8765
 SUMO microsim ◀──TraCI──▶ Python server ──────┤
 (corridor.sumocfg)        (corridor_visualizer_server.py)
                                               │
                               ┌───────────────▼─────────────────┐
                               │  Flask dashboard  :5050         │
                               └─────────────────────────────────┘
```

| Component | Technology | Role |
|---|---|---|
| Traffic simulation | SUMO + TraCI | Vehicles, pedestrians, signals (1 s steps) |
| AI agents | PyTorch Double-DQN | 46-dim state per junction, 5 actions, plus a safety supervisor |
| Training | Python | Expert warm-start, ε-greedy, scenario rotation, maximin model selection |
| Bridge | Python asyncio websockets | Streams sim state to the 3D client every sim-second |
| Visualiser | Godot 4.6 (GDScript, procedural architecture) | 3D world, HUD, launcher, drone, audio |
| Dashboard | Flask + native SVG | Measured live telemetry at `http://127.0.0.1:5050` |

---

## Quick start

```bash
# 1. Install Python deps into a project-local virtualenv (Python 3.11 recommended;
#    SUMO comes with eclipse-sumo). The Godot launcher looks for .venv/ first.
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

# 2. Confirm the existing corridor network and routes are present in simulation/.
#    Preserve these calibrated inputs; do not regenerate them over an existing study.

# 3. Open visualizer/project.godot in Godot 4.6+ (Standard, NOT .NET) and press F5
#    → Launch corridor. It starts the traffic server and optionally opens
#    the live dashboard. Resume and session logs are available in the lobby.
```

Manual workflow (no launcher):

```bash
python scripts/corridor_visualizer_server.py   # corridor, AI control
python scripts/corridor_visualizer_server.py --route simulation/corridor_routes_evening.rou.xml
python dashboard/app.py                        # dashboard → http://127.0.0.1:5050
# for an externally managed server, run CorridorMain.tscn with F6,
# WebSocketClient.auto_start_server=false, and a matching server URL
```

In the 3D scene: drag the time-of-day slider (night = headlights, billboards,
runway lights), set weather, press **H** to fly the drone, **K** for sensor
sightlines.

### Training & evaluation

```bash
python scripts/train_corridor.py --output ai/checkpoints/corridor/my-run --seed 101 --episodes 18

python scripts/eval_corridor.py --compare         # official corridor eval
python scripts/validate_corridor_candidates.py --help  # current supervised evaluation tooling
```

Corridor training uses deterministic CPU runs, crossing clearance, boarding and
the live supervisor;
it writes isolated, resumable model bundles and never installs a candidate.
See [the corridor deployment audit](docs/corridor-deployment-validation.md) for
matched evaluation, model/input contracts and the optional fast libsumo backend.
Baselines: `run_corridor_baseline.py --route … --label …` (protected-left
fixed timer, writes `data/corridor_baselines.csv`).

---

## The corridor

**N6 corridor:** J0/J1/J2 spaced 300 m apart. Each junction has its own
independent agent — a 46-dim state adds neighbour queue/phase/link occupancy,
and any green-wave that emerges is *learned* coordination. Demand is
calibrated to solvable levels so the AI is graded against a fair target. Three
scenarios rotate in training: `corridor_morning` (S→N heavy), `corridor_evening` (the N→S flip),
`corridor_offpeak` (light, balanced) — built by
`scripts/build_corridor_scenarios.py`.

### Training methodology (what made the models robust)

1. **Bounded, clipped rewards** — queue/wait penalties normalised and clipped
   (±40) so saturated traffic can't produce a runaway "gridlock trap" signal.
2. **Expert warm-start** — during exploration, 70% of random actions follow a
   sustained-green heuristic so heavy scenarios keep flowing while ε decays.
3. **Scenario rotation** — one scenario per episode, round-robin across the
   three corridor scenarios.
4. **Maximin best-model selection** — the saved checkpoint is the one whose
   *worst junction*, measured as rolling wait relative to its own baseline, is
   best — gated to near-greedy ε ≤ 0.10 so selection reflects deployment
   behaviour.

---

## The visualiser

Procedural architecture, surface shaders and generated audio, with bundled vehicle models:

- **Roads that match SUMO metre for metre**: one scene unit is one metre, and
  stop bars, crossings, vehicles and pedestrians share the network's
  coordinates. The drawn window ends in forest at both ends of the corridor.
- **Accra corridor town**: a paved business quarter between J0 and J1, a civic
  band to J2, homes and workshops north of J2 and the market south of J0 —
  storey shops under verandahs, lock-ups, container kiosks, roadside traders,
  three Sankofa filling stations, a footbridge, telecom masts, a lorry park and
  a two-stand airport. Perspective overview with **P** for plan view. See
  [`docs/streetscape.md`](docs/streetscape.md).
- **Billboards** at six sites: unipoles that clear the rooftops, V-boards at
  both gateways and a digital screen at J1 with a live queue slide. Brands are
  invented, plus Valiborn's own; faces are lit at night.
- **Atmosphere**: day/night with lit roads and lamp pools, weather (clear,
  overcast, rain), drifting clouds, street lamps and power lines.
- **Smooth traffic**: vehicle motion is snapshot-interpolated against the
  packets' sim-time (`SnapClock.gd`) — 60 fps motion from 1 Hz data, no
  stutter; launcher runs the sim at 1.5× for a lively pace.
- **Street sound**: occasional horns near the camera, night crickets and day
  birds. There is no engine loop; **M** mutes everything.
- **Camera drone**: press **H** — smooth assisted flight, three speed presets,
  building collisions, chase/gimbal views, lens zoom and a heading-up map with
  live traffic. **J** jumps to the next junction and **?** shows the controls.
  **Tab** hovers for dashboard access; flight position resumes across toggles.
- **Corridor HUD**: a status bar and J0/J1/J2 strip, with Traffic, Scene and
  Controls inspectors for phases, decisions, queues, waits and crossings. See
  [`docs/corridor-interface.md`](docs/corridor-interface.md).

See [`visualizer/README.md`](visualizer/README.md) for controls and protocol.

---

## Repository map

```
TrafIQ/
├── ai/                     # env + agent + controller + deployable models
│   ├── corridor_env.py        # corridor (46-dim/junction, 5 actions)
│   ├── corridor_controller.py # safety supervisor
│   ├── dqn_agent.py           # Double-DQN
│   ├── tsh1_corridor.py       # TSH-1 sensor contract for the corridor
│   └── checkpoints/corridor/best_J{0,1,2}.pth   # deployable corridor models
├── simulation/             # SUMO network + demand
│   ├── corridor.*             # corridor net/config + node/edge sources
│   └── corridor_routes*.rou.xml   # corridor scenarios (morning/evening/offpeak)
├── scripts/                # training / baselines / eval / servers / builders
├── visualizer/             # Godot 4 project (open + F5)
├── dashboard/              # Flask live dashboard (127.0.0.1:5050)
├── data/                   # baselines + eval CSVs (incl. multi_seed_eval.csv)
└── requirements.txt
```

`CLAUDE.md` is the working engineering brief and always reflects the current
state. The retired single junction lives at the `single-junction-archive` git tag.

---

## Requirements & notes

- **Python 3.11+**, deps via `requirements.txt` (`eclipse-sumo` bundles SUMO +
  TraCI — the corridor env bootstraps `SUMO_HOME` automatically).
- **PyTorch** uses MPS on Apple Silicon automatically (CUDA/CPU elsewhere).
- **Godot 4.6+ Standard** (not .NET) for the visualiser.
- macOS/Linux. The launcher auto-detects the Python interpreter; it opens the
  dashboard in Chrome/Brave/Edge/Firefox because Safari's HTTPS-Only mode
  refuses local HTTP servers.


## Corridor control validation (November 2026)

The corridor deployment combines its trained DQN policies with live movement detectors, queue-pressure and starvation checks, downstream-capacity checks, and pedestrian clearance. Trotro boarding now uses off-road bays beyond the short inter-junction links. The live server and current evaluation share the same control runtime. See the [corridor control audit](docs/corridor-control-audit.md) for measured comparisons, limitations, and reproduction commands.

### Corrected runtime, communication and coordinated control (26 November 2026)

Two confirmed signal-guard defects were corrected for every controller: a permissive turn could be cut from green straight to red when a walker entered its own WALK crossing (the cause of the recorded minimum-gap event), and phantom yellows plus no all-red let conflicting movements start while the junction was still occupied. An experimental capacity-aware pressure controller and versioned neighbour messages (`trafiq/neighbour-junction/1`, with delay, loss and outage fault models) are selectable with `--controller pressure|coordinated`. On untouched holdout seeds the pressure controller with realistic 200 m sensing beat the shipped controller in every standard case but failed declared pedestrian and stress gates; communication made no measurable difference; a cooperative learning experiment did not beat the rule it started from. A later review corrected the box-clearance timer (it is now counted per release) and tested a 4-second leading pedestrian interval: it cut simulated vehicle–pedestrian collisions by 39 % but stopped 5–18 % more vehicles under every adaptive controller and caused two junction collisions, so it is selectable (`--leading-interval`) but not the default. A box hold that waits for vehicles still clearing the junction (`--box-hold clearing`) removed every recorded junction collision with little extra holding, but it exceeded the declared limits on the shipped controller's delay under stress and on worst pedestrian waits; it is selectable too, as is a geometric refinement (`--box-hold geometric`) that failed the same limits. Making the guard see vehicles whose rear is still inside the junction (`--exit-tails`) closed a blind spot, but in the simulator it raised pedestrian collisions by 8 %, so it is selectable rather than the default. A 1-second leading pedestrian interval (`--leading-interval 1`) cut simulated pedestrian collisions by about 30 % at a small cost for the pressure controller, but it slowed the shipped controller beyond the declared limits, so it is selectable too. A promotion study of the pressure controller with that interval passed every gate on a fresh standard holdout (44 % fewer pedestrian collisions than the shipped controller) but still lost to the fixed timer in some heavy-pedestrian stress cases, so the shipped models stay active. Details, evidence and reproduction: [corridor coordination report](docs/corridor-coordination.md).

The redesigned live dashboard includes junction signals, measured approach queues, current vehicle waits, AI decision explanations, and CSV export. See [live dashboard data definitions and validation](docs/live-dashboard.md) for exact metric scopes and checks against SUMO.
