# TrafIQ 3D Visualizer

Real-time 3D visualisation of the TrafIQ adaptive traffic control system, powered by **Valiborn Technologies**.

The visualizer shows one place: the **N6 three-junction corridor**, J0 Achimota → J1 Asylum Down → J2 Nima. The single-junction scene has been removed. The 3D world includes detailed architecture, weather, trotro pickups and a camera drone.

The signal agents operate on semantic traffic data independently of this artwork. See [the traffic observation contract](../docs/traffic-observation-contract.md).

## Corridor control interface

The monochrome/orange HUD keeps only essential metrics and compact J0/J1/J2
summaries visible. Click a junction to focus it. Open **Traffic** for measured
queues and history, **Scene** for appearance/visibility, or **Controls** for
server-confirmed mode changes and a clearly selected manual-request target.
Escape closes the inspector first. See [interface details and checks](../docs/corridor-interface.md).

## Road scale

The scene renders the SUMO corridor network at **one unit per metre**: 300 m
between junctions, 3.2 m motor lanes, and side roads with their actual 6.4 m or
12.8 m carriageway widths. Vehicles, pedestrian paths, crossings and stop bars
share that geometry, read from `assets/network/corridor.json` (exported from
`simulation/corridor.net.xml` by `scripts/export_corridor_geometry.py`).
Only a window of the 1.5 km approaches is drawn (`CorridorGeometry.VIEW`);
forest closes each end and vehicles fade at its edge. SUMO positions are not
changed. See [geometry and validation notes](../docs/streetscape.md).

## Corridor town

The developed town is concentrated in a 368 m × 1 km strip around the three
junctions, in four sections: a paved business quarter between J0 and J1, a
civic and shopping band to J2, homes and workshops north of J2, and the market
south of J0. Storey shops stand under verandahs behind a trading apron with
umbrella traders, table sellers and an open drain; lock-ups, container kiosks
and walled compounds fill the blocks. Landmarks include three Sankofa filling
stations, a footbridge, telecom masts, a lorry park, office towers, a football
ground and a two-stand airport beside the town. Local streets and buildings are
scenery; the metric SUMO network is unchanged.

## Live traffic startup

Use **F5** and select **Launch corridor**. The lobby offers a route schematic,
real session status, logs and an optional browser dashboard. Returning with
Escape offers **Resume corridor** if its session is still running. Direct
corridor scene play with **F6** also starts the corridor backend. Startup waits for real SUMO
state data before the launcher opens the scene. If startup fails, the launcher
keeps the error and server log visible instead of opening an empty town.

Each live run plays its first 300 simulated seconds unseen before streaming, so
the first packet already has traffic on the drawn roads (`--warmup 0` turns
this off).

Port 8765 is preferred. If another application occupies it, the launcher
selects a free local port and passes it to both the scene and dashboard;
other applications are not stopped. The scene's connection indicator should
read **CONNECTED** before traffic appears. For a manually managed server on
the default endpoint, disable `WebSocketClient.auto_start_server` in the scene;
custom non-default server URLs are also supported. Offline art previews set
`auto_connect = false` and intentionally contain no SUMO traffic.

For an end-to-end check with actual SUMO vehicles and changing signal bulbs:

```sh
godot --headless --path visualizer --script res://tools/validate_live_traffic.gd
```

## Architecture

```
SUMO Simulation ←─TraCI─→ Python Server ←─WebSocket─→ Godot 4 Client ─┐
                         (port 8765)                  (3D Renderer)  │
                              │                                       │
                              ▼                                       │
                     Flask Dashboard ◀──HTTP (port 5050)──────────────┘
                     (live telemetry + historical analytics)
```

`scripts/corridor_visualizer_server.py` runs the SUMO corridor with the trained DQN agents and their safety supervisor and broadcasts real-time state over WebSocket. The Godot client renders roads, buildings, vehicles, pedestrians, traffic lights and the HUD. The Flask dashboard runs alongside and is opened in a browser by the launcher.

## Prerequisites

| Component | Version | Installation |
|-----------|---------|--------------|
| **Python** | 3.10+ | [python.org](https://www.python.org/downloads/) |
| **SUMO** | 1.18+ | `pip install eclipse-sumo` or `brew install sumo` |
| **Godot** | **4.6+ (Standard)** | [godotengine.org/download](https://godotengine.org/download/) |
| **Python deps** | see `requirements.txt` | `pip install -r requirements.txt` |

> **Note:** Download the **Standard** version of Godot 4, not the .NET version. GDScript only — no C# required.

## Quick Start — Godot Launcher (recommended)

The launcher selects a free traffic port, starts the corridor WebSocket server, opens the Flask dashboard when port 5050 is available, and connects the 3D client. Applications already using those ports remain running.

1. Open **Godot 4.6+** → Import → `visualizer/project.godot`
2. Press **F5**
3. Choose whether to open the live dashboard, then select **Launch corridor**
4. Wait for live traffic readiness; the 3D scene then opens. Failure stays in the lobby with a log and retry action.

### What the launcher does behind the scenes

| Step | What happens | File |
|------|--------------|------|
| 1 | Select a free traffic port starting at 8765; preserve existing port owners | `ServerManager.gd` |
| 2 | Spawn `corridor_visualizer_server.py` | `ServerManager.gd` |
| 3 | Start `dashboard/app.py` (Flask) if port 5050 is available | `ServerManager.gd` |
| 4 | Open `http://127.0.0.1:5050?tab=live` in an available Chromium/Firefox browser, falling back to the default | `ServerManager.gd` |
| 5 | Load the corridor scene and connect via WebSocket | `CorridorMain.gd` |
| 6 | Clean shutdown: stop only the traffic and dashboard processes started by this launcher | `ServerManager.gd` |

## Manual Workflow (terminal)

If you prefer running the Python side by hand:

```bash
# 3-junction corridor
python scripts/corridor_visualizer_server.py

# Dashboard (optional)
python dashboard/app.py                           # http://127.0.0.1:5050
```

For an externally managed server, open `CorridorMain.tscn`, set `WebSocketClient.auto_start_server = false` and its matching server URL, then use **F6**. The normal F5 launcher owns its own server session.

## Controls

| Input | Action |
|-------|--------|
| **Mouse Scroll** | Zoom in/out |
| **Middle Mouse Drag** | Orbit the camera |
| **Right Mouse Drag** | Pan the camera |
| **R / Home** | Reset the overview camera |
| **Arrow Keys / WASD** | Nudge camera |
| **P** | Perspective / orthographic plan view |
| **1 / 2 / 3** | Focus J0 / J1 / J2 |
| **0** | Show all three junctions |
| **4** | Frame the airport |
| **5 / 6 / 7 / 8** | Frame the business quarter, civic band, northern neighbourhood and market |
| **K** | Sensor coverage and the cable runs to each signal cabinet |
| **M** | Mute or unmute all sound |
| **H** | Fly the drone |

Time of day, clock mode, weather and pedestrian visibility are in the HUD's
**Scene** inspector; mode changes and manual phase requests are in **Controls**.

### Drone navigation

Press **H**. Flight accelerates smoothly, settles into a hover when movement
keys are released, and slides along building collisions. The chase camera
retracts near walls; **F** switches to an unobstructed stabilised gimbal view.
A heading-up map (bottom left) shows the real roads, buildings and live traffic
around the drone, with queued vehicles in orange. Flight stays within the drawn
corridor, plus a margin.

| While flying | Action |
| --- | --- |
| **Mouse / Arrow Keys** | Look and turn |
| **Q / E** | Turn left / right |
| **WASD** | Fly horizontally |
| **Space / Ctrl or C** | Ascend / descend |
| **1 / 2 / 3** | Inspect / Cruise / Fast speed |
| **Shift** | Temporary speed boost |
| **X** | Brake immediately |
| **F** | Chase / stabilised gimbal camera |
| **Wheel / trackpad pinch** | Lens zoom |
| **J** | Fly to the next junction |
| **R** | Return to the launch point |
| **? / F1** | Show or fold the controls card |
| **Tab** | Hover and release the cursor for dashboard controls; press again to fly |
| **K** | Toggle sensor coverage and the cable runs to the signal cabinet |
| **H / Esc** | Exit and restore the overview |

The drone remembers its position, view and speed between toggles until the
scene reloads. Losing window focus engages hover and releases the cursor;
press **Tab** to resume. Simulation traffic keeps running while you use the
dashboard. Height and speed are reported in metres and m/s.

## Modes

### AI Mode (default)
Trained Double-DQN agents select from HOLD and four protected through/left phases, under the safety supervisor. The environment enforces phase transitions; the visuals change presentation only.

### Baseline Mode (`--baseline`)
Fixed timer with protected turns and 22-second junction offsets, for side-by-side comparison with the AI.

### Manual Mode (`--manual`)
No AI. Use the HUD's **Controls** inspector to request phases at a selected junction.

### Demo Mode (`--demo`)
Random actions (60% HOLD, 40% random protected phase). No trained model required — good for testing the visualiser without training first.

Other server flags: `--route` picks the scenario (default morning; for example `simulation/corridor_routes_evening.rou.xml`), `--speed` the simulation speed, `--port` the WebSocket port, `--no-transit` disables the trotro stops and riders, and `--warmup` sets the unseen warm-up.

## 3D Scene Features

- **Detailed vehicles** — curved car bodies, fitted glass, mirrors, wheel arches, alloy wheels, multiple paint colours and taxi trim. Wheels rotate with travel and front wheels steer into turns. Headlights cast a glow and a pool on the road at night; tail lights brighten when braking.
- **Trotros and stations** — dedicated minibuses with destination boards, stripes, roof racks and sliding doors; two corridor stations (Achimota and Tesano) with shelters, benches, route desks, waiting passengers and off-road loading bays. Existing SUMO trotros stop, board actual passengers and depart after a dwell. Use `--no-transit` to disable this service; training and benchmark routes are unchanged.
- **Day/night cycle** — interpolated keyframes for sun, sky, ambient light and fog across 24 hours, with moonlight at night. Street lamps light the road with wide cones and lamp pools, and building windows, vehicle lamps and station lighting follow the clock.
- **Weather** — Clear, Overcast and Rain share continuous cloud layers and wind. Rain slants with gusts, follows the active camera, stops at rooftops, and leaves reflective puddles that dry gradually.
- **Pedestrians** — only actual SUMO pedestrians, on sidewalks and crossings, obeying the walk signals. Varied procedural characters with planted feet, bending knees and counter-swinging arms.
- **Filling stations** — three Sankofa stations (the project's own fuel brand): a 30 m canopy over four pump islands, a mart with an ATM, a car wash and quick-lube bay, a fenced LPG yard, a price pylon at the entry, flags, parked cars and attendants. Prices are illustrative.
- **Traffic lights and sensors** — galvanized mast arms, hooded LED lenses, protected-left arrows and roadside repeaters, a far-side through head and left arrow for every approach, and two pedestrian heads on each corner pole (WALK on green, a flashing hand while people are still crossing, steady hand otherwise). A TSH-1 sensor head rides each mast arm; its cable drops to a pull box and runs under the road to the junction's one signal cabinet. **K** toggles sensor coverage and the cable runs.
- **Billboards** — six sites: in-town unipoles with 12 × 4 m faces that clear the roofs, V-boards at both gateways and a 10 × 5.6 m digital screen on J1's south-west corner that cycles adverts and a live queue slide. Brands are invented, plus Valiborn's own; faces are lit at night.
- **Street lights and power lines** — lamps on both sides of the corridor; spun-concrete poles down one curb with cross-arms, sagging medium-voltage phases, a bundled low-voltage cable and a transformer on every third pole.
- **Street sound** — occasional horns near the camera, night crickets and day birds. There is no continuous engine or traffic loop. **M** mutes.

## WebSocket Protocol

Every packet carries `sim_time`, `mode: "corridor"`, `control_mode` and run metadata. The server sends:

- `vehicle_update` every simulated second: per-junction phase, timers, measured traffic, crossing state and controller explanation under `junctions.J0/J1/J2`, plus `vehicles`, `pedestrians`, `transit` and `traffic_metrics`.
- `state_update` at each decision: the same per-junction state with the applied action and reward, corridor totals (`vehicles_completed`, `corridor_avg_wait`, `total_reward`), `scenario` and `baseline_wait`. J0's fields are also mirrored at the top level for flat readers.
- `sim_restart`, `sim_complete` and `mode_changed` events.

```json
{
  "type": "state_update",
  "mode": "corridor",
  "sim_time": 720,
  "junctions": {
    "J0": { "phase_name": "NS_THROUGH", "queues": {"north": 4, "east": 1, "south": 6, "west": 2}, "ai_decision": "HOLD", "control": {"kind": "dqn_supervised"} },
    "J1": { "...": "..." },
    "J2": { "...": "..." }
  },
  "traffic_metrics": { "current_mean_wait_seconds": 9.4, "current_stopped_vehicles": 13 },
  "vehicles": [],
  "pedestrians": []
}
```

### Godot → Python commands
```json
{"action": "force_green", "junction": "J1", "approach": "east"}
{"action": "switch_mode", "mode": "baseline"}
```

## Troubleshooting

| Problem | Cause / Fix |
|---------|-------------|
| Sim keeps connecting/reconnecting | Check the Godot output for the WebSocket close code. Code **1009, "Message too big"** occurred when dense traffic exceeded the old 64 KiB receive buffer. The client and startup probe now use a **16 MiB** receive buffer; stop and restart the running viewer to load the fix. If the issue persists, inspect the Launcher Log panel or `/tmp/trafiq_server.log`. |
| No live traffic / connection pending | Check the Launcher Log panel or `/tmp/trafiq_server.log` for startup errors. The launcher selects a free traffic port starting at **8765** and preserves other applications using those ports. For an externally started server, ensure the client URL matches its port. |
| "SUMO not found" in server log | Set `SUMO_HOME` or install: `pip install eclipse-sumo` |
| "Model not found" | Use `--demo` mode, or check `ai/checkpoints/corridor/` for the `best_J0/J1/J2.pth` models and their manifest. |
| Dashboard doesn't open | Check `/tmp/trafiq_dashboard.log` and the Godot output. If port **5050** is occupied, the launcher skips opening its dashboard and leaves the existing application running; traffic simulation continues. Close that application yourself only if you want to free the dashboard port. |
| Godot can't import project | Ensure you're using Godot **4.6+ (Standard, not .NET)**. |
| Vehicles invisible / scene black | Press **R** to reset the camera — it may have drifted out of view. |
| Traffic lights not updating | Usually a runtime error in `CorridorBuilder.gd` or `SignalPlayback.gd`. Check the Errors panel in the Godot debugger. |

## Project Structure

```
visualizer/
├── project.godot                   # Godot 4 project config (main scene: LauncherMenu.tscn)
├── scenes/
│   ├── LauncherMenu.tscn           # Entry scene — corridor lobby + session log
│   └── CorridorMain.tscn           # 3-junction corridor 3D world
├── scripts/
│   ├── ServerManager.gd            # Autoload — Python server + dashboard lifecycle
│   ├── LauncherMenu.gd             # Launcher UI and server-log viewer
│   ├── CorridorMain.gd             # Scene orchestrator — wires everything together
│   ├── WebSocketClient.gd          # Connects to the Python server, parses packets
│   ├── CorridorGeometry.gd         # Metric network geometry from corridor.json
│   ├── MetricRoadBuilder.gd        # Roads, footways, stop bars and crossings
│   ├── CorridorBuilder.gd          # Signals, sensors, cabinets, lamps and poles
│   ├── EnvironmentBuilder.gd       # Corridor landmarks, frontage and scenery
│   ├── CityDistrictBuilder.gd      # The four town sections and local streets
│   ├── VehicleManager.gd           # Pooled vehicles with snapshot interpolation
│   ├── PedestrianManager.gd        # SUMO pedestrians on sidewalks and crossings
│   ├── CorridorHUD.gd              # Status bar, junction strip and inspectors
│   ├── DroneController.gd / DroneHUD.gd   # Camera drone and its navigation map
│   ├── TimeOfDayManager.gd         # Day/night cycle (sun, moon, sky, fog)
│   ├── WeatherManager.gd           # Clear / Overcast / Rain
│   ├── TrafficAudio.gd             # Horns, crickets and birds; M mutes
│   └── *.uid                       # Godot-generated, committed for stable refs
├── tools/                          # Headless validators and offline previews
└── README.md                       # This file
```

## Screenshots

The corridor launcher, street view at noon, overview, and night-time scene with street lights / headlights are all worth capturing. Contributions welcome — add under `docs/screenshots/`.

---

*Built for the TrafIQ project by Valiborn Technologies.*
