extends Node3D

const TransitLayout = preload("res://scripts/TransitLayout.gd")

const SignLayout = preload("res://scripts/StreetSignLayout.gd")
## Builds the corridor's streetscape: districts and landmarks, the shop rows
## along every road with their trading aprons and drains, filling stations,
## then the town (CityDistrictBuilder). Detailed mesh architecture and
## vegetation come from AccraStreetscape. Built once in _ready() with seeded
## RNG for deterministic placement.
##
## Placement across a road:
##   [Town] [Shops] [Apron] [Drain] [Footway] [Road] [Footway] [Drain] [Apron] [Shops] [Town]

const Streetscape = preload("res://scripts/AccraStreetscape.gd")
const SurfaceMaterials = preload("res://scripts/StreetscapeMaterials.gd")
const StreetLife = preload("res://scripts/AccraStreetLife.gd")
const FuelStation = preload("res://scripts/FuelStation.gd")
var _streetscape: Node3D
# Traders, hawkers, okadas and signboards on the aprons in front of the shops.
var _street_life: RefCounted
# Shop front to back of footway: the dusty trading apron every Accra road has.
var _frontage_setback: float = 7.0
# Width behind the footway kept for lamp columns, poles and the open drain.
var _frontage_service: float = StreetLife.DRAIN_OFFSET + StreetLife.DRAIN_WIDTH + 0.35

# Landmark materials that keep their own colours.
const ASPHALT           := Color(0.16, 0.16, 0.17)
const ROOF_DARK         := Color(0.22, 0.20, 0.18)
const CROSS_WHITE       := Color(0.95, 0.93, 0.90)

# ── Emissive materials for night-time glow (toggled via TimeOfDayManager) ───
var _mat_window_warm: StandardMaterial3D   # House / residential windows (full-night)
var _mat_window_cool: StandardMaterial3D   # Office / tower windows (full-night)
## "_early" variants turn on at dusk (16:30) instead of waiting for full dark.
## A fraction of window assignments use these so some buildings light up before
## sundown — mirrors real-world behaviour where some residents flip lights on
## as darkness approaches and others wait.
var _mat_window_warm_early: StandardMaterial3D
var _mat_window_cool_early: StandardMaterial3D
var _mat_sign_glow: StandardMaterial3D     # Mall signage, bright commercial
var _mat_stadium_cap: StandardMaterial3D   # Stadium light heads
var _mat_canopy_glow: StandardMaterial3D   # Petrol under-canopy
var _mat_fuel_fascia: StandardMaterial3D   # Filling-station fascia, backlit at night
var _mat_fuel_stripe: StandardMaterial3D   # Amber reveals, roundels and stripes, lit at night
var _mat_cross_white: StandardMaterial3D   # Church cross
var _mat_cross_red: StandardMaterial3D     # Clinic red cross
var _mat_sodium_glow: StandardMaterial3D   # Industrial yard floods (warm orange)

## Dusk-time emission intensity (dimmer than full-night so the transition
## reads as evolving toward darkness rather than popping on full-blast).
const DUSK_WINDOW_EMISSION: float = 1.2
## Full-night emission intensity (same as the pre-dusk value for _mat_window_warm).
const NIGHT_WINDOW_EMISSION: float = 2.2

var _is_dusk: bool = false
var _is_night: bool = false

# ── OmniLight3D instances toggled at night ──────────────────────────────────
var _stadium_lights: Array[OmniLight3D] = []
var _yard_lights: Array[OmniLight3D] = []   # Industrial yard floods
var _petrol_lights: Array[OmniLight3D] = []   # One under each filling-station canopy

# Added to every _compute_position result so building rows can be offset to each
# corridor junction.
var _placement_origin: Vector3 = Vector3.ZERO

# ── Exclusion zones (world-space rects: [x_min, z_min, x_max, z_max]) ───────
# Stations, billboards, streets and landmarks reserve their ground here first.

var _exclusion_zones: Array = []
# Reserved full plots, including shop aprons, keep frontage and districts separate.
var _occupied_plots: Array[Rect2] = []
var frontage_uses: Array[Dictionary] = []
# Ground taken by each metre-scale filling station (FuelStation.gd), for checks.
var fuel_station_plots: Array[Rect2] = []

# ── RNG ─────────────────────────────────────────────────────────────────────
var _rng: RandomNumberGenerator


# ═════════════════════════════════════════════════════════════════════════════
# LIFECYCLE
# ═════════════════════════════════════════════════════════════════════════════

func _ready() -> void:
	_rng = RandomNumberGenerator.new()
	_rng.seed = 42  # Deterministic placement

	# Create shared emissive materials BEFORE any buildings reference them
	_create_glow_materials()
	_streetscape = Streetscape.new()
	_streetscape.name = "DetailedStreetscape"
	add_child(_streetscape)
	_streetscape.configure(_mat_window_warm_early, _mat_window_cool_early)
	_street_life = StreetLife.new(_streetscape)
	_streetscape.clean_rects = preload("res://scripts/CityDistrictBuilder.gd").PAVED

	for stop in TransitLayout.stations():
		var reserved: Rect2 = TransitLayout.plot(stop)
		_add_exclusion_zone(reserved.position.x, reserved.position.y, reserved.end.x, reserved.end.y)
	for spec in SignLayout.billboards():
		var plot: Rect2 = SignLayout.plot(spec)
		_add_exclusion_zone(plot.position.x, plot.position.y, plot.end.x, plot.end.y)
	preload("res://scripts/CityDistrictBuilder.gd").reserve_streets(self)
	_build_metric_corridor()
	_station_traders()
	var city := preload("res://scripts/CityDistrictBuilder.gd").new()
	city.build(self)
	set_meta("city_parcels",city.parcels)
	set_meta("city_mix",city.counts)
	set_meta("city_footways",city.footway_surfaces)
	_streetscape.finish()

	# Hook into day/night cycle so emissive materials + OmniLights toggle correctly
	_wire_day_night()

	# Enable collision on all CSG geometry so the drone cannot fly through
	# buildings, tanks, goal posts and the like.
	_enable_collision_on_all_csg(self)

	print("[EnvironmentBuilder] Built detailed Accra streetscape and district lighting")


func _enable_collision_on_all_csg(node: Node) -> void:
	## Recursively turn on use_collision for every CSG primitive under `node`.
	## Building bodies, walls, tanks, lamp posts, poles, and goal frames all
	## become solid, so the drone's swept body stops against them.
	for child in node.get_children():
		if child is CSGBox3D:
			(child as CSGBox3D).use_collision = true
		elif child is CSGCylinder3D:
			(child as CSGCylinder3D).use_collision = true
		elif child is CSGSphere3D:
			(child as CSGSphere3D).use_collision = true
		if child.get_child_count() > 0:
			_enable_collision_on_all_csg(child)


# ═════════════════════════════════════════════════════════════════════════════
# LIGHTING SYSTEM (night-time glow)
# ═════════════════════════════════════════════════════════════════════════════

func _create_glow_materials() -> void:
	## Build all shared emissive materials. Emission energy starts at 0.0 so the
	## materials look normal during the day; _on_night_mode_changed() bumps them.

	# Warm window (residential houses) — yellow-orange domestic glow.
	# VISUAL FIX (2026-06-07): albedo is now DARK GLASS, not warm cream. The old
	# cream albedo looked like a flat beige panel pasted on the wall in daylight
	# (emission is off during the day). A dark, slightly-reflective glass tone
	# reads as a real window pane when unlit; the warm emission still drives the
	# night glow (emission is additive and dominates once the multiplier ramps).
	_mat_window_warm = StandardMaterial3D.new()
	_mat_window_warm.albedo_color = Color(0.14, 0.17, 0.22)   # dark glass (day look)
	_mat_window_warm.roughness = 0.15                          # low = reflective glass
	_mat_window_warm.metallic = 0.35
	_mat_window_warm.emission_enabled = true
	_mat_window_warm.emission = Color(1.00, 0.82, 0.45)        # warm glow (night look)
	_mat_window_warm.emission_energy_multiplier = 0.0

	# Cool window (offices / towers / schools) — blue-white fluorescent.
	# Same day/night split: dark blue glass when unlit, cool glow at night.
	_mat_window_cool = StandardMaterial3D.new()
	_mat_window_cool.albedo_color = Color(0.13, 0.18, 0.26)   # dark blue glass (day look)
	_mat_window_cool.roughness = 0.12
	_mat_window_cool.metallic = 0.40
	_mat_window_cool.emission_enabled = true
	_mat_window_cool.emission = Color(0.82, 0.92, 1.00)       # cool glow (night look)
	_mat_window_cool.emission_energy_multiplier = 0.0

	# "_early" dusk-lit variants — same look as the full-night materials, but
	# their emission ramps up at DUSK (4:30 PM) instead of waiting for 6 PM.
	# Buildings that get these materials appear to have their occupants turn
	# on the lights before sundown.
	_mat_window_warm_early = StandardMaterial3D.new()
	_mat_window_warm_early.albedo_color = _mat_window_warm.albedo_color
	_mat_window_warm_early.roughness = _mat_window_warm.roughness
	_mat_window_warm_early.metallic = _mat_window_warm.metallic
	_mat_window_warm_early.emission_enabled = true
	_mat_window_warm_early.emission = _mat_window_warm.emission
	_mat_window_warm_early.emission_energy_multiplier = 0.0

	_mat_window_cool_early = StandardMaterial3D.new()
	_mat_window_cool_early.albedo_color = _mat_window_cool.albedo_color
	_mat_window_cool_early.roughness = _mat_window_cool.roughness
	_mat_window_cool_early.metallic = _mat_window_cool.metallic
	_mat_window_cool_early.emission_enabled = true
	_mat_window_cool_early.emission = _mat_window_cool.emission
	_mat_window_cool_early.emission_energy_multiplier = 0.0

	# Mall / commercial signage — bright orange-red
	_mat_sign_glow = StandardMaterial3D.new()
	_mat_sign_glow.albedo_color = Color(0.95, 0.42, 0.20)
	_mat_sign_glow.roughness = 0.3
	_mat_sign_glow.emission_enabled = true
	_mat_sign_glow.emission = Color(1.00, 0.58, 0.30)
	_mat_sign_glow.emission_energy_multiplier = 0.0

	# Stadium lamp head — bright white
	_mat_stadium_cap = StandardMaterial3D.new()
	_mat_stadium_cap.albedo_color = Color(0.95, 0.95, 0.88)
	_mat_stadium_cap.roughness = 0.2
	_mat_stadium_cap.emission_enabled = true
	_mat_stadium_cap.emission = Color(1.00, 0.98, 0.90)
	_mat_stadium_cap.emission_energy_multiplier = 0.0

	# Petrol station under-canopy glow panel
	_mat_fuel_fascia = StandardMaterial3D.new()
	_mat_fuel_fascia.albedo_color = Color("1f5a55")
	_mat_fuel_fascia.metallic = 0.25
	_mat_fuel_fascia.roughness = 0.42
	_mat_fuel_fascia.emission_enabled = true
	_mat_fuel_fascia.emission = Color("2f8f84")
	_mat_fuel_fascia.emission_energy_multiplier = 0.0
	_mat_fuel_stripe = StandardMaterial3D.new()
	_mat_fuel_stripe.albedo_color = Color("e9a93a")
	_mat_fuel_stripe.metallic = 0.1
	_mat_fuel_stripe.roughness = 0.5
	_mat_fuel_stripe.emission_enabled = true
	_mat_fuel_stripe.emission = Color("ffb84a")
	_mat_fuel_stripe.emission_energy_multiplier = 0.0
	_mat_canopy_glow = StandardMaterial3D.new()
	_mat_canopy_glow.albedo_color = Color(0.96, 0.94, 0.85)
	_mat_canopy_glow.roughness = 0.5
	_mat_canopy_glow.emission_enabled = true
	_mat_canopy_glow.emission = Color(1.00, 0.96, 0.80)
	_mat_canopy_glow.emission_energy_multiplier = 0.0

	# Church cross — warm white
	_mat_cross_white = StandardMaterial3D.new()
	_mat_cross_white.albedo_color = CROSS_WHITE
	_mat_cross_white.roughness = 0.4
	_mat_cross_white.emission_enabled = true
	_mat_cross_white.emission = Color(1.00, 0.95, 0.88)
	_mat_cross_white.emission_energy_multiplier = 0.0

	# Clinic red cross — saturated red beacon
	_mat_cross_red = StandardMaterial3D.new()
	_mat_cross_red.albedo_color = Color(0.95, 0.18, 0.15)
	_mat_cross_red.roughness = 0.4
	_mat_cross_red.emission_enabled = true
	_mat_cross_red.emission = Color(1.00, 0.22, 0.15)
	_mat_cross_red.emission_energy_multiplier = 0.0

	# Industrial sodium flood-light lamp heads (warm orange)
	_mat_sodium_glow = StandardMaterial3D.new()
	_mat_sodium_glow.albedo_color = Color(1.00, 0.85, 0.55)
	_mat_sodium_glow.roughness = 0.3
	_mat_sodium_glow.emission_enabled = true
	_mat_sodium_glow.emission = Color(1.00, 0.78, 0.40)
	_mat_sodium_glow.emission_energy_multiplier = 0.0


func _wire_day_night() -> void:
	## Connect to the sibling TimeOfDayManager so we flip emissive energy
	## and OmniLight visibility whenever day/night mode changes.
	var tod: Node = get_parent().get_node_or_null("TimeOfDayManager")
	if tod == null:
		# Running without day/night manager — leave materials in day state
		return
	if tod.has_signal("night_mode_changed"):
		tod.night_mode_changed.connect(_on_night_mode_changed)
	if tod.has_signal("dusk_mode_changed"):
		tod.dusk_mode_changed.connect(_on_dusk_mode_changed)
	# Apply current state immediately so nothing is "stuck dim" on load.
	# Call night first, then dusk — dusk-lit materials are driven by
	# _apply_window_emission() which reads both flags.
	if tod.has_method("is_night"):
		_is_night = tod.is_night()
	if tod.has_method("is_dusk"):
		_is_dusk = tod.is_dusk()
	_apply_light_state()


func _on_night_mode_changed(is_night: bool) -> void:
	_is_night = is_night
	_apply_light_state()


func _on_dusk_mode_changed(is_dusk: bool) -> void:
	_is_dusk = is_dusk
	_apply_light_state()


func _apply_light_state() -> void:
	## Update emission multipliers from the current (dusk, night) pair,
	## and toggle scene-affecting OmniLights. Called whenever either state
	## changes.
	##
	## State matrix:
	##   neither     → everything dark (full daylight)
	##   dusk only   → _early window materials at partial intensity;
	##                 late-night materials stay dark; OmniLights off
	##   dusk + night → all window materials at full intensity;
	##                  OmniLights on, signage/stadium/canopy on
	##   night only  → shouldn't happen (dusk is a superset), but handle
	##                 defensively as "night" state
	var night: bool = _is_night
	var dusk_only: bool = _is_dusk and not _is_night

	# Window materials
	if _mat_window_warm:
		_mat_window_warm.emission_energy_multiplier = NIGHT_WINDOW_EMISSION if night else 0.0
	if _mat_window_cool:
		_mat_window_cool.emission_energy_multiplier = NIGHT_WINDOW_EMISSION if night else 0.0
	# Early-dusk variants: dimmer during dusk-only, full at night, off during day
	var early_e: float = 0.0
	if night:
		early_e = NIGHT_WINDOW_EMISSION
	elif dusk_only:
		early_e = DUSK_WINDOW_EMISSION
	if _mat_window_warm_early:
		_mat_window_warm_early.emission_energy_multiplier = early_e
	if _mat_window_cool_early:
		_mat_window_cool_early.emission_energy_multiplier = early_e

	# Signage, stadium, canopy, crosses, sodium — all still night-only
	# (sodium lights would actually come on at dusk via photocell in real
	# life, but that can be a follow-up tweak).
	var sign_e: float = 2.8 if night else 0.0
	var stadium_e: float = 3.5 if night else 0.0
	var canopy_e: float = 2.6 if night else 0.0
	var cross_e: float = 2.0 if night else 0.0
	var sodium_e: float = 3.0 if night else 0.0
	if _mat_sign_glow:
		_mat_sign_glow.emission_energy_multiplier = sign_e
	if _mat_stadium_cap:
		_mat_stadium_cap.emission_energy_multiplier = stadium_e
	if _mat_canopy_glow:
		_mat_canopy_glow.emission_energy_multiplier = canopy_e
	if _mat_fuel_fascia:
		_mat_fuel_fascia.emission_energy_multiplier = 0.55 if night else 0.0
	if _mat_fuel_stripe:
		_mat_fuel_stripe.emission_energy_multiplier = 1.6 if night else 0.0
	if _mat_cross_white:
		_mat_cross_white.emission_energy_multiplier = cross_e
	if _mat_cross_red:
		_mat_cross_red.emission_energy_multiplier = cross_e
	if _mat_sodium_glow:
		_mat_sodium_glow.emission_energy_multiplier = sodium_e

	# Scene-affecting OmniLights: only at full night
	for light in _stadium_lights:
		if light:
			light.visible = night
	for light in _yard_lights:
		if light:
			light.visible = night
	for light in _petrol_lights:
		if light:
			light.visible = night


# ── Dusk window material pickers ────────────────────────────────────────────
## Use these in place of direct `_mat_window_warm` / `_mat_window_cool`
## references when creating windows. Each call rolls the RNG and returns
## the "_early" variant ~DUSK_EARLY_WINDOW_FRAC of the time so some windows
## light up before sundown.


# ═════════════════════════════════════════════════════════════════════════════
# ROADSIDE FACADE DECORATION (doors + windows with interior light)
# ═════════════════════════════════════════════════════════════════════════════

func _add_exclusion_zone(x_min: float, z_min: float, x_max: float, z_max: float) -> void:
	## Register a world-space AABB. _scatter_trees skips any position inside any zone.
	_exclusion_zones.append([x_min, z_min, x_max, z_max])


func _in_exclusion_zone(x: float, z: float) -> bool:
	for zone in _exclusion_zones:
		if x >= zone[0] and x <= zone[2] and z >= zone[1] and z <= zone[3]:
			return true
	return false


# ═════════════════════════════════════════════════════════════════════════════
# ARM BUILDING GENERATION
# ═════════════════════════════════════════════════════════════════════════════

func _building_plot(center: Vector3, facing: Vector3, width: float, depth: float,
		apron: float = 1.3) -> Rect2:
	# Local +Z faces the road. Include roof edges and the usable front apron.
	var size := Vector2(width + 0.8, depth + 0.4 + apron)
	var at := center + facing * ((apron - 0.4) * 0.5)
	if absf(facing.x) > 0.5:
		size = Vector2(size.y, size.x)
	return Rect2(Vector2(at.x, at.z) - size * 0.5, size)


func _reserve_district_buildings() -> void:
	for use: Dictionary in _streetscape.land_uses:
		_occupied_plots.append(_building_plot(use.center, use.facing, use.width, use.depth))


func _plot_available(plot: Rect2) -> bool:
	for zone in _exclusion_zones:
		if plot.intersects(Rect2(zone[0], zone[1], zone[2] - zone[0], zone[3] - zone[1])):
			return false
	for occupied in _occupied_plots:
		if plot.intersects(occupied):
			return false
	return true


func _build_frontage_strip(axis: int, direction: float, start: float, end: float,
		face: float, side: float, district_id: int) -> void:
	# One anchor business per strip, followed by small independent shops/kiosks.
	# Homes are exclusively in the interior neighbourhoods.
	var anchors: Array[String] = ["supermarket", "mechanic", "mall", "police", "supermarket", "mechanic", "mall", "shop"]
	var local_uses: Array[String] = ["shop", "kiosk", "shop", "shop", "kiosk"]
	var cursor: float = start
	var index: int = 0
	while cursor < end:
		var kind: String = anchors[district_id % anchors.size()] if index == 0 else local_uses[(index + district_id) % local_uses.size()]
		# Metre-scale premises: an anchor store has a usable trading floor,
		# while smaller tenancies form a continuous, varied high street.
		var sizes := {"supermarket":Vector2(20,12),"mall":Vector2(27,15),
			"mechanic":Vector2(18,15),"police":Vector2(18,12),
			"shop":Vector2(7.5+(index%3)*1.5,8),"kiosk":Vector2(3.2,3)}
		var size: Vector2 = sizes[kind]
		if cursor + size.x > end:
			break
		var center := _compute_position(axis, direction, cursor + size.x * 0.5, face, side, size.y)
		var facing := Vector3(0, 0, -side) if axis == 0 else Vector3(-side, 0, 0)
		var plot := _building_plot(center, facing, size.x, size.y)
		if not _plot_available(plot):
			cursor += 1.0
			continue
		if kind == "shop" and index%3 != 0:
			_streetscape.building(center,facing,size.x,size.y,2+index%2,true)
		else:
			_streetscape.commercial(center, facing, size.x, size.y, kind)
		# Each entrance has its own slab over the drain, from the footway to the
		# trading apron; the apron itself is swept, compacted laterite.
		var access_width: float = size.x * 0.75 if kind == "mechanic" else 1.6
		var kerb: float = face - side * _frontage_setback
		var across := _compute_position(axis, direction, cursor + size.x * 0.5, kerb, side, _frontage_service)
		_streetscape._box(Transform3D(Basis.IDENTITY, across), Vector3(0, 0.16, 0),
			_orient_size(axis, access_width, 0.08, _frontage_service), SurfaceMaterials.surface(2, Color("aaa69a")))
		var kept: bool = preload("res://scripts/CityDistrictBuilder.gd").paved_at(center.x, center.z)
		_street_life.frontage(center + facing * (size.y * 0.5), facing, size.x, _frontage_setback, kind, _frontage_service, kept)
		_occupied_plots.append(plot)
		frontage_uses.append({"kind": kind, "center": center, "plot": plot})
		cursor += size.x + 1.25
		index += 1


func _open_drain(axis: int, direction: float, start: float, end: float, kerb: float) -> void:
	## Drain behind the footway from `start` to `end` along a road, broken
	## wherever a station, billboard plot or side-street mouth needs the ground.
	## Open in most of town; under cover slabs through the paved districts.
	var town = preload("res://scripts/CityDistrictBuilder.gd")
	var side: float = signf(kerb)
	var across: float = kerb + side * (StreetLife.DRAIN_OFFSET + StreetLife.DRAIN_WIDTH * 0.5)
	var run_start: float = start
	var open: bool = false
	var run_covered: bool = false
	var along: float = start
	while along <= end + 0.01:
		var at := _compute_position(axis, direction, along, across, side, 0.0)
		var clear: bool = not _in_exclusion_zone(at.x, at.z) and along < end
		var covered: bool = town.paved_at(at.x, at.z)
		if open and (not clear or covered != run_covered):
			open = false
			_street_life.drain(_compute_position(axis, direction, run_start, across, side, 0.0),
				_compute_position(axis, direction, along - 2.0, across, side, 0.0), [], run_covered)
		if clear and not open:
			run_start = along
			run_covered = covered
			open = true
		along += 2.0


func _station_traders() -> void:
	## A trotro stop draws its own market: traders, produce heaps and a container
	## kiosk in a row behind the bays. Scenery only; SUMO still owns the stop,
	## the queue and boarding, and nothing here stands inside the station plot.
	for stop in TransitLayout.stations():
		var plot: Rect2 = TransitLayout.plot(stop)
		var side: float = float(stop.side)
		var back: float = (plot.end.x if side > 0 else plot.position.x) + side * 2.4
		var yaw: float = atan2(-side, 0.0)
		for i in range(7):
			var at := Vector3(back, 0, plot.position.y + 4.0 + i * 7.0)
			var spot := Rect2(at.x - 1.9, at.z - 1.9, 3.8, 3.8)
			if not _plot_available(spot):
				continue
			_occupied_plots.append(spot)
			if i % 4 == 3:
				_streetscape.commercial(at, Vector3(-side, 0, 0), 3.2, 3.0, "kiosk")
			elif i % 4 == 1:
				_street_life.ground_heap(at, yaw)
			else:
				_street_life.vendor(at, yaw)


# ═════════════════════════════════════════════════════════════════════════════
# CORRIDOR DISTRICTS — composed from the district primitives below
# ═════════════════════════════════════════════════════════════════════════════


## ── Corridor districts — compose existing primitives at offsets from a block
##    centre (cx, cz). Offsets use cx+offset so the same formula works on the +X
##    and −X flanks (cx already carries the side's sign). ──────────────────────

func _corridor_offices(cx: float, cz: float) -> void:
	## Business quarter: three towers with real floor plates around an earth
	## parking yard, the nearest thing the corridor has to Airport City.
	_place_office_tower(Vector3(cx - 19, 0, cz - 2), 12, 15.0, 14.0)
	_place_office_tower(Vector3(cx + 1, 0, cz + 1), 10, 14.0, 13.0)
	_place_midrise_office(Vector3(cx + 20, 0, cz - 4), 8, 12.0, 12.0)
	_place_parking_lot(Vector3(cx + 1, 0, cz - 15.5), 30.0, 9.0, 9)
	_place_stadium_light(Vector3(cx + 11, 0, cz + 11))
	_add_exclusion_zone(cx - 28, cz - 21, cx + 28, cz + 14)


func _corridor_residential(cx: float, cz: float, cols: int, rows: int) -> void:
	## Homes — compound houses on a grid threaded by internal streets. The 3×3
	## south suburb's street grid (x=cx±7, z=cz±7.5) is matched by
	## ResidentialTrafficManager (corridor mode) so ambient cars drive it.
	for i in range(cols):
		for j in range(rows):
			var x: float = cx + (float(i) - (cols - 1) / 2.0) * 14.0
			var z: float = cz + (float(j) - (rows - 1) / 2.0) * 15.0
			var st: int = 1 if _rng.randf() < 0.4 else 2
			if j == rows - 1:
				# The row nearest the cross street is a service/commercial buffer.
				_streetscape.commercial(Vector3(x, 0, z), Vector3.BACK, 8.0, 5.0,
					["supermarket", "shop", "police"][i % 3])
			elif i == 1 and j == 1:
				_place_apartment(Vector3(x, 0, z), 9, 8.0, 8.0)
			else:
				_place_house_compound(Vector3(x, 0, z), 11.0, st)
	# Internal streets between the rows/columns of compounds.
	var ns_len: float = (float(rows) - 1.0) * 15.0 + 14.0
	if cols >= 2:
		for sx in [cx - 7.0, cx + 7.0]:
			_place_residential_street(Vector3(sx, 0, cz), ns_len, true)
	if rows >= 2:
		for sz in [cz - 7.5, cz + 7.5]:
			_place_residential_street(Vector3(cx, 0, sz), 40.0, false)
		for lx in [cx - 7.0, cx + 7.0]:
			for lz in [cz - 7.5, cz + 7.5]:
				_place_residential_lamp(Vector3(lx, 0, lz))
	else:
		_place_residential_lamp(Vector3(cx, 0, cz))


func _corridor_institutional(cx: float, cz: float) -> void:
	## A clean sports/school grounds: the football pitch + the two big buildings
	## (school + church), with the rest of the block deliberately left open as a
	## car park and trees.
	_place_football_pitch(Vector3(cx - 8, 0, cz), 28.0, 18.0, "ADINKRA PARK", 4)
	_place_school_building(Vector3(cx + 26, 0, cz + 6), 3, 15.0, 9.0)
	_place_church(Vector3(cx + 24, 0, cz - 17))

	# Car park west of the pitch (serves the school + stadium), clear of its fence.
	_place_parking_lot(Vector3(cx - 29, 0, cz), 8.0, 18.0, 6)

	# Trees dotted around the grounds (south edge and the gap between the pitch
	# and the school), clear of the fence, the stand and the buildings.
	for t in [Vector3(cx - 14, 0, cz - 17), Vector3(cx - 4, 0, cz - 17),
			Vector3(cx + 5, 0, cz - 17), Vector3(cx + 12, 0, cz + 15),
			Vector3(cx + 12, 0, cz)]:
		_place_tree(t)

	_place_residential_lamp(Vector3(cx + 13, 0, cz))


func _corridor_hospital(cx: float, cz: float) -> void:
	## A planned hospital campus on the −X flank: one H-block hospital with a
	## taller ward tower set back behind it, a patient car park, and trees.
	_place_clinic(Vector3(cx + 4, 0, cz + 2))                        # main hospital (H-block)
	_place_midrise_office(Vector3(cx - 6, 0, cz + 2), 5, 8.0, 8.0)   # ward tower, set back
	_place_parking_lot(Vector3(cx + 14, 0, cz + 4), 9.0, 10.0, 12)   # patient car park

	for t in [Vector3(cx - 8, 0, cz - 7), Vector3(cx - 9, 0, cz + 9),
			Vector3(cx + 6, 0, cz + 9), Vector3(cx - 2, 0, cz - 8),
			Vector3(cx + 24, 0, cz + 8)]:
		_place_tree(t)
	_place_residential_lamp(Vector3(cx + 24, 0, cz + 2))
	_place_residential_lamp(Vector3(cx + 1, 0, cz - 8))


func _corridor_industrial(cx: float, cz: float) -> void:
	## Industrial yard — factories, warehouse, tanks, container yard, trucks.
	_place_factory(Vector3(cx, 0, cz - 14), 20.0, 6.0, 12.0)
	_place_factory(Vector3(cx - 12, 0, cz + 14), 12.0, 4.5, 8.0)
	_place_warehouse(Vector3(cx + 14, 0, cz + 14), 12.0, 5.0, 9.0)
	_place_storage_tank(Vector3(cx + 14, 0, cz - 6), 2.4, 5.5)
	_place_storage_tank(Vector3(cx + 18, 0, cz - 1), 2.0, 4.8)
	_place_storage_tank(Vector3(cx + 13, 0, cz + 2), 1.8, 4.2)
	_place_container_yard(Vector3(cx - 2, 0, cz + 2))
	_place_tanker_truck(Vector3(cx - 16, 0, cz - 8))
	_place_flatbed_truck(Vector3(cx - 8, 0, cz - 4))
	_place_yard_light(Vector3(cx - 10, 0, cz + 6))
	_place_yard_light(Vector3(cx + 12, 0, cz + 18))
	_add_exclusion_zone(cx - 24, cz - 24, cx + 24, cz + 24)


func _corridor_market(cx: float, cz: float) -> void:
	## Market + transport: dense stalls, the lorry park, a small plaza.
	_place_dense_market_stalls(Vector3(cx - 6, 0, cz + 8), 4, 5)
	_place_dense_market_stalls(Vector3(cx + 12, 0, cz - 8), 3, 5)
	_lorry_park(Vector3(cx - 11, 0, cz - 11))
	_place_shopping_mall(Vector3(cx + 12, 0, cz + 12), 14.0, 5.0, 8.0)
	_place_stadium_light(Vector3(cx, 0, cz))


func _junction_corner_life() -> void:
	## Each junction corner is a trading spot: an umbrella seller, hawkers who
	## work the queues from the kerb, and riders or direction boards behind them.
	## Everything stands on the corner apron, clear of the footway, the crossing
	## landings and the signal hardware.
	for j in range(3):
		var widths := preload("res://scripts/CorridorGeometry.gd").widths(j)
		for sx in [-1.0, 1.0]:
			for sz in [-1.0, 1.0]:
				var cross: float = widths.y if sx < 0 else widths.z
				var corner := Vector3(sx * 13.2, 0, j * 300.0 + sz * (cross * 0.5 + 6.8))
				if _in_exclusion_zone(corner.x, corner.z):
					continue
				var yaw: float = atan2(-sx, -sz)
				_street_life.vendor(corner, yaw)
				_street_life.person(corner + Vector3(-sx * 2.6, 0, sz * 1.4), yaw + 0.5, false, 1)
				_street_life.person(corner + Vector3(sx * 1.6, 0, -sz * 2.8), yaw - 0.6, false, 1)
				if posmod(j + int(sx) + int(sz), 2) == 0:
					for i in range(2):
						_street_life.okada(corner + Vector3(sx * (3.2 + i), 0, sz * 3.4), yaw + PI * 0.5, i == 0)
				else:
					_street_life.sign_cluster(corner + Vector3(sx * 3.6, 0, sz * 3.6), yaw, 3)


func _corridor_footbridge(z: float) -> void:
	## Pedestrian footbridge across the main road. The piers and stairs stand on
	## the aprons behind the drain; the ground at each foot is kept open.
	var span: float = 24.6
	for side in [-1.0, 1.0]:
		_add_exclusion_zone(minf(side * 9.6, side * 17.0), z - 2.4, maxf(side * 9.6, side * 17.0), z + 14.2)
		_street_life.vendor(Vector3(side * 14.6, 0, z + 5.0), -side * PI * 0.5)
		_street_life.person(Vector3(side * 14.2, 0, z + 9.0), side * 0.6, false, 1)
	_streetscape.footbridge(Vector3(0, 0, z), span, 1.0, "VALIBORN TECH\nBuild Beyond.")
	for i in range(3):
		_street_life.person(Vector3(-6.0 + i * 5.0, 5.7, z + 0.5 - i * 0.4), PI * 0.5 if i != 1 else -PI * 0.5)


func _lorry_park(center: Vector3) -> void:
	## Trotro and taxi yard beside the market: minibuses loading in ranks, the
	## bookman's shed, traders and waiting passengers. Parked scenery only; the
	## simulated trotro stops are the SUMO stations on the main road.
	var w: float = 32.0
	var d: float = 24.0
	_add_exclusion_zone(center.x - w * 0.5 - 1.0, center.z - d * 0.5 - 1.0, center.x + w * 0.5 + 1.0, center.z + d * 0.5 + 1.0)
	var frame := Transform3D(Basis.IDENTITY, center)
	_streetscape._box(frame, Vector3(0, 0.02, 0), Vector3(w, 0.04, d), SurfaceMaterials.surface(9, Color("8a5c44")))
	var bus_size: Vector3 = preload("res://scripts/CorridorGeometry.gd").vehicle_size("trotro")
	for i in range(8):
		var bus: Node3D = _streetscape.FleetActor.new()
		bus.configure("trotro", 11 + i * 5)
		# Place first: assigning a transform would discard the metre-scale sizing.
		bus.transform = frame * Transform3D(Basis(Vector3.UP, (PI if i < 4 else 0.0) + sin(float(i) * 1.7) * 0.07),
			Vector3(-w * 0.5 + 5.0 + (i % 4) * 4.4, 0.05, -d * 0.5 + 5.5 + (i / 4) * 9.5))
		bus.set_metric_dimensions(bus_size)
		bus.name = "ParkedTrotro"
		_streetscape.add_child(bus)
		if i % 2 == 0:
			_street_life.person(frame * Vector3(-w * 0.5 + 7.2 + (i % 4) * 4.4, 0, -d * 0.5 + 6.0 + (i / 4) * 9.5), PI * 0.5, false, 1 if i % 4 == 0 else 0)
	for i in range(4):
		var taxi: Node3D = _streetscape.FleetActor.new()
		taxi.configure("car", 2 + i * 3)
		taxi.transform = frame * Transform3D(Basis(Vector3.UP, PI * 0.5 + sin(float(i) * 2.1) * 0.1), Vector3(w * 0.5 - 4.0, 0.05, -d * 0.5 + 4.0 + i * 3.2))
		taxi.set_metric_dimensions(Vector3(1.8, 1.5, 4.5))
		taxi.name = "ParkedTaxi"
		_streetscape.add_child(taxi)
	# Bookman's shed: zinc on timber posts, benches under it, the park's board above.
	var shed := frame * Transform3D(Basis.IDENTITY, Vector3(w * 0.5 - 7.0, 0, d * 0.5 - 3.6))
	_streetscape._hip_roof(shed, 11.0, 5.0, 3.0, 1.0, true)
	for x in [-5.0, 0.0, 5.0]:
		for z in [-2.1, 2.1]:
			_streetscape._beam(shed, Vector3(x, 0, z), Vector3(x, 3.0, z), 0.14, SurfaceMaterials.surface(6, Color("6a5638")))
	for x in [-3.0, 2.0]:
		_streetscape._box(shed, Vector3(x, 0.45, 0.8), Vector3(3.6, 0.08, 0.4), SurfaceMaterials.surface(6, Color("7c6746")))
		_street_life.person(shed * Vector3(x - 0.8, 0, 0.75), PI, true, 0, false)
		_street_life.person(shed * Vector3(x + 0.6, 0, 0.75), PI, true, 0, false)
	_streetscape._sign(shed, "ACHIMOTA LORRY PARK\nKumasi  •  Nsawam  •  Circle  •  Madina", Vector3(0, 4.6, -2.3), 9.0, 1.2, Color("f2c318"))
	for x in [-4.0, 4.0]:
		_streetscape._beam(shed, Vector3(x, 3.0, -2.3), Vector3(x, 4.2, -2.3), 0.1, SurfaceMaterials.solid(Color("4a4f50"), 0.5, 0.6))
	for i in range(5):
		_street_life.vendor(frame * Vector3(-w * 0.5 + 3.5 + i * 5.2, 0, d * 0.5 - 1.6), 0.0)
	_street_life.handcart(frame * Vector3(-w * 0.5 + 3.0, 0, 1.0), 0.3)
	_street_life.ground_heap(frame * Vector3(2.0, 0, -d * 0.5 + 1.6), PI)


func _place_airport(_cx: float, _cz: float) -> void:
	var layout = preload("res://scripts/AirportLayout.gd")
	var plot: Rect2 = layout.SITE
	_add_exclusion_zone(plot.position.x, plot.position.y, plot.end.x, plot.end.y)
	var access: Rect2 = layout.ACCESS
	_add_exclusion_zone(access.position.x, access.position.y, access.end.x, access.end.y)
	var airport = preload("res://scripts/AirportBuilder.gd").new()
	airport.name = "Airport"
	airport.scale = Vector3.ONE*layout.SCALE
	add_child(airport)
	_place_residential_street(Vector3(247.5,0,19.1),31.8,true,10.5,"AirportAccess")


# ═════════════════════════════════════════════════════════════════════════════
# BUILDING TYPES
# ═════════════════════════════════════════════════════════════════════════════


func _compute_position(axis: int, dir_sign: float, along: float,
					   perp: float, side_sign: float, depth: float) -> Vector3:
	## Compute world position for a building.
	## axis=0: road runs along X, perp is Z
	## axis=1: road runs along Z, perp is X
	var perp_total: float = perp + side_sign * depth / 2.0
	if axis == 1:  # N/S road
		return Vector3(perp_total, 0, dir_sign * along) + _placement_origin
	else:  # E/W road
		return Vector3(dir_sign * along, 0, perp_total) + _placement_origin


func _orient_size(axis: int, width: float, height: float, depth: float) -> Vector3:
	## Orient a box size so 'width' runs along the road and 'depth' runs perpendicular.
	if axis == 1:  # N/S road: width along Z, depth along X
		return Vector3(depth, height, width)
	else:  # E/W road: width along X, depth along Z
		return Vector3(width, height, depth)


func _get_material(color: Color) -> Material:
	# Existing landmarks now share the same tactile surfaces as the new kit.
	var kind: int = 0
	if color.is_equal_approx(ASPHALT):
		kind = 1
	elif color.is_equal_approx(ROOF_DARK):
		kind = 4
	return SurfaceMaterials.surface(kind, color)


# ═════════════════════════════════════════════════════════════════════════════
# QUADRANT DISTRICTS
# ═════════════════════════════════════════════════════════════════════════════


# ─── NE: Commercial / Office district ───────────────────────────────────────


# ─── NW: Institutional district ─────────────────────────────────────────────


# ─── SW: Industrial yard district ───────────────────────────────────────────


# ─── SE: Residential compound district ──────────────────────────────────────


# ═════════════════════════════════════════════════════════════════════════════
# DISTRICT PRIMITIVES
# ═════════════════════════════════════════════════════════════════════════════

func _place_office_tower(center: Vector3, stories: int, base_w: float, base_d: float) -> void:
	_streetscape.office(center, stories, base_w, base_d)


func _place_midrise_office(center: Vector3, stories: int, w: float, d: float) -> void:
	_streetscape.office(center, stories, w, d)


func _place_apartment(center: Vector3, stories: int, w: float, d: float) -> void:
	_streetscape.apartment(center, Vector3.BACK, stories, w, d)


func _place_shopping_mall(center: Vector3, w: float, _h: float, d: float) -> void:
	_streetscape.commercial(center, Vector3.BACK, w, d, "mall")


func _place_parking_lot(center: Vector3, w: float, d: float, num_cars: int) -> void:
	_add_exclusion_zone(center.x - w * 0.5, center.z - d * 0.5, center.x + w * 0.5, center.z + d * 0.5)
	# Metre-scale cars on a compacted yard.
	_streetscape.yard_parking(center, w, d, num_cars)


func _place_school_building(center: Vector3, stories: int, w: float, d: float) -> void:
	_streetscape.building(center, Vector3.BACK, w, d, stories, false, true)


func _place_football_pitch(center: Vector3, w: float, d: float, ground_name: String, rows: int = 5) -> void:
	## A community football ground from the streetscape kit (see
	## AccraStreetscape.football_ground): w = length (X), d = width (Z). The stand
	## takes the touchline away from the junction; each floodlight mast gets a
	## night light, and the fence line plus the stand are kept clear.
	var stand_side: float = 1.0 if center.z >= 0.0 else -1.0
	for spot in _streetscape.football_ground(center, w, d, stand_side, rows, ground_name, _mat_stadium_cap):
		var light := OmniLight3D.new()
		light.name = "FloodLight"
		light.position = spot
		light.omni_range = 32.0
		light.light_energy = 2.8
		light.light_color = Color(1.0, 0.98, 0.90)
		light.shadow_enabled = false   # Perf: four floods per ground
		light.visible = false          # Off until night
		add_child(light)
		_stadium_lights.append(light)
	var near: float = d / 2.0 + 2.6
	var far: float = d / 2.0 + 1.5 + rows * 0.55 + 0.7
	_add_exclusion_zone(center.x - w / 2.0 - 2.7, center.z - (near if stand_side > 0.0 else far),
		center.x + w / 2.0 + 2.7, center.z + (far if stand_side > 0.0 else near))


func _place_stadium_light(base: Vector3) -> void:
	## Yard / car-park floodlight from the kit (AccraStreetscape.area_light), with a
	## real light that comes on at night.
	var light := OmniLight3D.new()
	light.name = "AreaLight"
	light.position = _streetscape.area_light(base, _mat_stadium_cap)
	light.omni_range = 32.0
	light.light_energy = 2.8
	light.light_color = Color(1.0, 0.98, 0.90)
	light.shadow_enabled = false  # Perf: several area lights per district
	light.visible = false         # Off until night
	add_child(light)
	_stadium_lights.append(light)


func _place_church(center: Vector3) -> void:
	_add_exclusion_zone(center.x - 4.4, center.z - 7.5, center.x + 4.4, center.z + 5.4)
	## Small chapel with a cross tower.
	var hall_w := 8.0
	var hall_h := 4.5
	var hall_d := 10.0
	var hall_col := Color(0.88, 0.85, 0.78)

	var hall := CSGBox3D.new()
	hall.size = Vector3(hall_w, hall_h, hall_d)
	hall.position = center + Vector3(0, hall_h / 2.0, 0)
	hall.material = _get_material(hall_col)
	hall.name = "ChurchHall"
	add_child(hall)

	# Pitched-roof approximation (wider parapet cap)
	var roof := CSGBox3D.new()
	roof.size = Vector3(hall_w + 0.3, 0.8, hall_d + 0.3)
	roof.position = center + Vector3(0, hall_h + 0.4, 0)
	roof.material = _get_material(Color(0.45, 0.22, 0.18))
	roof.name = "ChurchRoof"
	add_child(roof)

	# Cross tower (tall narrow shaft at front)
	var tower := CSGBox3D.new()
	var tower_h := 8.5
	tower.size = Vector3(2.2, tower_h, 2.2)
	tower.position = center + Vector3(0, tower_h / 2.0, -hall_d / 2.0 - 1.1)
	tower.material = _get_material(hall_col)
	tower.name = "ChurchTower"
	add_child(tower)

	# Cross at the top — emissive so it glows softly at night
	var cross_v := CSGBox3D.new()
	cross_v.size = Vector3(0.18, 1.4, 0.18)
	cross_v.position = center + Vector3(0, tower_h + 0.8, -hall_d / 2.0 - 1.1)
	cross_v.material = _mat_cross_white
	cross_v.name = "ChurchCrossV"
	add_child(cross_v)
	var cross_h := CSGBox3D.new()
	cross_h.size = Vector3(0.7, 0.18, 0.18)
	cross_h.position = center + Vector3(0, tower_h + 0.95, -hall_d / 2.0 - 1.1)
	cross_h.material = _mat_cross_white
	cross_h.name = "ChurchCrossH"
	add_child(cross_h)


func _place_clinic(center: Vector3) -> void:
	_streetscape.building(center, Vector3.BACK, 8.0, 5.5, 2, false, true, "COMMUNITY\nHEALTH CENTRE")


func _place_house_compound(center: Vector3, compound_size: float, stories: int) -> void:
	_streetscape.compound(center, compound_size, stories)


func _place_warehouse(center: Vector3, w: float, h: float, d: float) -> void:
	_streetscape.warehouse(center, w, h, d)


func _place_dense_market_stalls(center: Vector3, rows: int, cols: int) -> void:
	for row in range(rows):
		for col in range(cols):
			var pos := center + Vector3((col - (cols - 1) * 0.5) * 2.3, 0, (row - (rows - 1) * 0.5) * 2.8)
			_streetscape.market_stall(pos, Vector3.BACK, 1.8, 1.7)


func _place_factory(center: Vector3, w: float, h: float, d: float) -> void:
	_streetscape.factory(center, w, h, d)


func _place_storage_tank(center: Vector3, radius: float, height: float) -> void:
	## Cylindrical industrial tank with slightly domed cap and vertical ladder.
	var body_col := Color(0.78, 0.78, 0.76)

	var body := CSGCylinder3D.new()
	body.radius = radius
	body.height = height
	body.position = center + Vector3(0, height / 2.0, 0)
	body.material = _get_material(body_col)
	body.name = "TankBody"
	add_child(body)

	# Dome cap (short wider cap)
	var cap := CSGCylinder3D.new()
	cap.radius = radius + 0.15
	cap.height = 0.25
	cap.position = center + Vector3(0, height + 0.125, 0)
	cap.material = _get_material(body_col * 0.85)
	cap.name = "TankCap"
	add_child(cap)

	# Vertical ladder (thin strip on one side)
	var ladder := CSGBox3D.new()
	ladder.size = Vector3(0.08, height * 0.95, 0.25)
	ladder.position = center + Vector3(radius + 0.04, height * 0.475, 0)
	ladder.material = _get_material(Color(0.35, 0.35, 0.38))
	ladder.name = "TankLadder"
	add_child(ladder)

	# Horizontal hoop ring (structural detail at 2/3 height)
	var hoop := CSGCylinder3D.new()
	hoop.radius = radius + 0.05
	hoop.height = 0.12
	hoop.position = center + Vector3(0, height * 0.66, 0)
	hoop.material = _get_material(body_col * 0.7)
	hoop.name = "TankHoop"
	add_child(hoop)


func _place_container_yard(center: Vector3) -> void:
	## Grid of shipping containers, some double-stacked. ISO 20ft = ~2.4 x 2.6 x 6.1.
	var container_colors: Array = [
		Color(0.80, 0.25, 0.20),   # Red
		Color(0.20, 0.40, 0.70),   # Blue
		Color(0.85, 0.55, 0.15),   # Orange
		Color(0.55, 0.35, 0.22),   # Rust
		Color(0.20, 0.55, 0.35),   # Green
		Color(0.55, 0.55, 0.58),   # Gray
	]
	var c_w := 2.4
	var c_h := 2.6
	var c_d := 6.1
	var gap := 0.4
	var rows := 3
	var cols := 3
	var total_w: float = cols * c_w + (cols - 1) * gap
	var total_d: float = rows * c_d + (rows - 1) * gap

	for r in range(rows):
		for c in range(cols):
			var cx: float = -total_w / 2.0 + c_w / 2.0 + c * (c_w + gap)
			var cz: float = -total_d / 2.0 + c_d / 2.0 + r * (c_d + gap)
			var col: Color = container_colors[_rng.randi() % container_colors.size()]

			var box := CSGBox3D.new()
			box.size = Vector3(c_w, c_h, c_d)
			box.position = center + Vector3(cx, c_h / 2.0, cz)
			box.material = _get_material(col)
			box.name = "Container"
			add_child(box)

			# ~35% chance of a stacked container
			if _rng.randf() < 0.35:
				var top_col: Color = container_colors[_rng.randi() % container_colors.size()]
				var stacked := CSGBox3D.new()
				stacked.size = Vector3(c_w, c_h, c_d)
				stacked.position = center + Vector3(cx, c_h * 1.5 + 0.05, cz)
				stacked.material = _get_material(top_col)
				stacked.name = "ContainerStacked"
				add_child(stacked)


func _place_residential_street(center: Vector3, length: float, is_ns: bool,
							   width: float = 3.0, street_name: String = "ResidentialStreet") -> void:
	## Flat asphalt slab for an internal neighborhood street. Sits just above
	## the ground plane; buildings and lamps placed on top render correctly.
	var slab := CSGBox3D.new()
	if is_ns:
		slab.size = Vector3(width, 0.08, length)
	else:
		slab.size = Vector3(length, 0.08, width)
	_add_exclusion_zone(center.x - slab.size.x * 0.5 - 0.25, center.z - slab.size.z * 0.5 - 0.25,
		center.x + slab.size.x * 0.5 + 0.25, center.z + slab.size.z * 0.5 + 0.25)
	slab.position = center + Vector3(0, 0.04, 0)
	slab.material = _get_material(ASPHALT)
	slab.name = street_name
	add_child(slab)


func _place_residential_lamp(base: Vector3) -> void:
	## Small residential street lamp — 4m pole with a warm sodium head.
	## OmniLight is appended to _yard_lights so it toggles with the night cycle.
	var pole_h := 4.0
	var pole := CSGCylinder3D.new()
	pole.radius = 0.07
	pole.height = pole_h
	pole.position = base + Vector3(0, pole_h / 2.0, 0)
	pole.material = _get_material(Color(0.30, 0.30, 0.32))
	pole.name = "ResLampPole"
	add_child(pole)

	# Small lamp head — shares the sodium glow material (emissive at night).
	var head := CSGBox3D.new()
	head.size = Vector3(0.28, 0.12, 0.28)
	head.position = base + Vector3(0, pole_h + 0.06, 0)
	head.material = _mat_sodium_glow
	head.name = "ResLampHead"
	add_child(head)

	# Real scene light — bright enough to actually illuminate nearby houses.
	var light := OmniLight3D.new()
	light.position = base + Vector3(0, pole_h + 0.15, 0)
	light.omni_range = 22.0
	light.light_energy = 3.5
	light.light_color = Color(1.0, 0.85, 0.55)
	light.shadow_enabled = false
	light.visible = false
	add_child(light)
	_yard_lights.append(light)


func _place_yard_light(base: Vector3) -> void:
	## Industrial floodlight — tall pole + sodium lamp head + OmniLight3D.
	var pole_h := 9.5
	var pole := CSGCylinder3D.new()
	pole.radius = 0.14
	pole.height = pole_h
	pole.position = base + Vector3(0, pole_h / 2.0, 0)
	pole.material = _get_material(Color(0.30, 0.30, 0.32))
	pole.name = "YardPole"
	add_child(pole)

	# Angled lamp head (emissive, sodium orange)
	var head := CSGBox3D.new()
	head.size = Vector3(0.65, 0.3, 0.85)
	head.position = base + Vector3(0, pole_h + 0.15, 0.25)
	head.material = _mat_sodium_glow
	head.name = "YardLampHead"
	add_child(head)

	# Scene light
	var light := OmniLight3D.new()
	light.position = base + Vector3(0, pole_h + 0.3, 0.1)
	light.omni_range = 28.0
	light.light_energy = 2.5
	light.light_color = Color(1.0, 0.82, 0.55)
	light.shadow_enabled = false
	light.visible = false
	add_child(light)
	_yard_lights.append(light)


func _place_tanker_truck(center: Vector3) -> void:
	## Cab + cylindrical tank trailer (parked). Simple silhouette.
	# Cab
	var cab := CSGBox3D.new()
	cab.size = Vector3(1.8, 1.6, 2.4)
	cab.position = center + Vector3(0, 0.95, -2.8)
	cab.material = _get_material(Color(0.25, 0.40, 0.70))
	cab.name = "TankerCab"
	add_child(cab)

	# Cab windshield
	var wind := CSGBox3D.new()
	wind.size = Vector3(1.7, 0.6, 0.06)
	wind.position = center + Vector3(0, 1.5, -2.8 - 1.24)
	wind.material = _get_material(Color(0.18, 0.22, 0.30))
	wind.name = "TankerWindshield"
	add_child(wind)

	# Tank trailer (cylinder lying on its side — rotate on X)
	var tank := CSGCylinder3D.new()
	tank.radius = 1.0
	tank.height = 5.5
	tank.rotation_degrees = Vector3(90, 0, 0)
	tank.position = center + Vector3(0, 1.25, 1.2)
	tank.material = _get_material(Color(0.85, 0.85, 0.88))
	tank.name = "TankerTank"
	add_child(tank)

	# Undercarriage chassis
	var chassis := CSGBox3D.new()
	chassis.size = Vector3(1.6, 0.2, 7.5)
	chassis.position = center + Vector3(0, 0.15, -0.5)
	chassis.material = _get_material(Color(0.15, 0.15, 0.17))
	chassis.name = "TankerChassis"
	add_child(chassis)


func _place_flatbed_truck(center: Vector3) -> void:
	## Cab + flat cargo bed — optionally with a crate on top.
	var cab := CSGBox3D.new()
	cab.size = Vector3(1.8, 1.6, 2.2)
	cab.position = center + Vector3(0, 0.95, -2.2)
	cab.material = _get_material(Color(0.70, 0.25, 0.20))
	cab.name = "FlatbedCab"
	add_child(cab)

	# Flat bed
	var bed := CSGBox3D.new()
	bed.size = Vector3(1.9, 0.35, 4.0)
	bed.position = center + Vector3(0, 0.85, 1.0)
	bed.material = _get_material(Color(0.30, 0.28, 0.25))
	bed.name = "FlatbedBed"
	add_child(bed)

	# Crate on bed
	var crate := CSGBox3D.new()
	crate.size = Vector3(1.7, 1.4, 2.6)
	crate.position = center + Vector3(0, 0.85 + 0.175 + 0.7, 0.8)
	crate.material = _get_material(Color(0.55, 0.38, 0.22))
	crate.name = "FlatbedCrate"
	add_child(crate)

	# Chassis
	var chassis := CSGBox3D.new()
	chassis.size = Vector3(1.6, 0.2, 6.5)
	chassis.position = center + Vector3(0, 0.15, -0.2)
	chassis.material = _get_material(Color(0.15, 0.15, 0.17))
	chassis.name = "FlatbedChassis"
	add_child(chassis)


func _place_tree(center: Vector3) -> void:
	_streetscape.tree(center, _rng.randf() < 0.18)


func _place_fuel_station(front: Vector3, facing: Vector3, length: float, depth: float, driveways: Array,
		keep_clear: Array, branch: String, full: bool) -> void:
	## A metre-scale Sankofa station (FuelStation.gd). `front` is the back of the
	## footway at the middle of the frontage. The whole plot is reserved, so the
	## shop rows, trees, drains and infill all keep off it; canopy and mart
	## lights come on at night with the other forecourt lights.
	var station := FuelStation.new(_streetscape, _street_life,
		{"glow": _mat_canopy_glow, "fascia": _mat_fuel_fascia, "stripe": _mat_fuel_stripe})
	var result: Dictionary = station.build(front, facing, length, depth, driveways, keep_clear, branch, full)
	var plot: Rect2 = result.plot
	_add_exclusion_zone(plot.position.x, plot.position.y, plot.end.x, plot.end.y)
	_occupied_plots.append(plot)
	fuel_station_plots.append(plot)
	for spot: Vector3 in result.lights:
		var light := OmniLight3D.new()
		light.name = "ForecourtLight"
		light.position = spot
		light.omni_range = 19.0
		light.omni_attenuation = 0.8
		light.light_energy = 2.4
		light.light_color = Color(1.0, 0.97, 0.9)
		light.shadow_enabled = false
		light.distance_fade_enabled = true
		light.distance_fade_begin = 260.0
		light.distance_fade_length = 60.0
		light.visible = false
		add_child(light)
		_petrol_lights.append(light)


func _build_metric_corridor() -> void:
	# Use existing detailed premises at metre-scale road setbacks. Reserve the
	# airport/stations before placing frontage; keep corners open for sightlines.
	_place_airport(38, 96)
	_corridor_residential(58, -95, 3, 3)
	_corridor_offices(-65, 145)
	_corridor_institutional(65, 445)
	_corridor_hospital(-65, 445)
	_corridor_industrial(-70, 720)
	_corridor_market(-55, -95)
	# Roadside landmarks claim their ground before the shop rows are laid: three
	# Sankofa filling stations, the footbridge between the school and the clinic,
	# and three telecom masts. Each station's driveways fall between the street
	# lamps and utility poles already standing at the back of its footway;
	# `keep_clear` lists those (local X) so the pylon and flags avoid them.
	_place_fuel_station(Vector3(7.9, 0, 169.6), Vector3.LEFT, 46.0, 32.0, [[-21.5, -13.5], [13.5, 21.5]], [0.0],
		"ASYLUM DOWN", true)
	_place_fuel_station(Vector3(-7.9, 0, 672.0), Vector3.RIGHT, 46.0, 32.0, [[-21.5, -13.5], [13.5, 21.5]], [8.8, 10.0],
		"NIMA", true)
	_place_fuel_station(Vector3(60.0, 0, 307.9), Vector3.FORWARD, 46.0, 28.0, [[-21.5, -13.5], [13.5, 21.5]], [-6.4],
		"RING ROAD", false)
	_corridor_footbridge(462.0)
	for mast in [Vector3(128, 0, 346), Vector3(-100, 0, 622), Vector3(96, 0, -52)]:
		_add_exclusion_zone(mast.x - 6.4, mast.z - 6.4, mast.x + 6.4, mast.z + 6.4)
		_streetscape.telecom_mast(mast, 44.0 if mast.x > 0 else 38.0)
	for j in range(3):
		for side in [-1.0, 1.0]:
			# J0's eastern apartment stays clear of the airport access street.
			var flats := Vector3(side*52, 0, j*300.0+(40 if j == 0 and side > 0 else 65))
			if _plot_available(_building_plot(flats, Vector3.BACK, 16, 12)):
				_place_apartment(flats, 8+j*2, 16, 12)
			for end in [-1.0,1.0]:
				# Modest corner blocks define the junction without filling its
				# sightlines or turning it into a cluster of identical towers.
				# A billboard site (J1's screen) takes the place of its block.
				var corner := Vector3(side*25,0,j*300.0+end*25)
				if not _plot_available(_building_plot(corner, Vector3(0,0,-end), 14, 12)):
					continue
				_streetscape.building(corner, Vector3(0,0,-end),14,12,3+posmod(j+int(side),2),true)
	_reserve_district_buildings()
	for j in range(3):
		_placement_origin = Vector3(0, 0, j*300.0)
		var widths := preload("res://scripts/CorridorGeometry.gd").widths(j)
		for direction in [-1.0, 1.0]:
			var road_width: float = widths.y if direction < 0 else widths.z
			for side in [-1.0, 1.0]:
				var face: float = side*(road_width*0.5+1.5+_frontage_setback)
				_build_frontage_strip(0,direction,30,145,face,side,j*2+int(side>0))
				_open_drain(0,direction,22,150,side*(road_width*0.5+1.5))
	_placement_origin = Vector3.ZERO
	_junction_corner_life()
	for side in [-1.0, 1.0]:
		var face: float = side*(6.4+1.5+_frontage_setback)
		for stretch in [Vector2(-140,-30),Vector2(30,270),Vector2(330,570),Vector2(630,820)]:
			_build_frontage_strip(1,1,stretch.x,stretch.y,face,side,int(absf(stretch.x)/100)+int(side>0))
			_open_drain(1,1,stretch.x-8,stretch.y+8,side*(6.4+1.5))
		# Shade trees stand on the trading apron behind the drain, never in the
		# footway: neem and mango every thirty-odd metres, traders beneath them.
		var along: float = -134.0
		while along < 816.0:
			var z: float = along + sin(along * 0.37 + side) * 5.0
			var near_junction: bool = false
			for j in range(3):
				if absf(z - j * 300.0) < 36.0: near_junction = true
			var at := Vector3(side * 11.8, 0, z)
			if not near_junction and not _in_exclusion_zone(at.x, at.z) and not SignLayout.blocks_view(at):
				_streetscape.tree(at, false, 8, 12, 1.45)
			along += 34.0
