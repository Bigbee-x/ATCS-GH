extends CanvasLayer
## Flight overlay shared by both scenes.
##
##   • NAVIGATION MAP (bottom left). Heading-up: the way the drone faces is
##     always up. It draws the real roads, buildings and junctions around the
##     drone with live traffic (white moving, orange queued), the camera's view
##     cone and the home point. N E S W turn on a ring outside the disc, the
##     nearest junction off the edge in each direction gets a pointer with its
##     distance, and the range widens with height. It replaces the separate
##     heading tape and the 4 km north-up map, which showed nothing you could
##     act on.
##   • READOUTS beside it: where you are relative to the nearest junction and
##     which way you face, height, distance from home, speed, and preset /
##     camera / zoom.
##   • ALERTS only when something matters: hovering, obstacle, ceiling, edge.
##   • CONTROLS: a card on the first flight that folds into a "? Controls"
##     hint. DroneController forwards the ? key to toggle_help().
## No input is consumed here.

const T = preload("res://scripts/TrafIQTheme.gd")
const Net = preload("res://scripts/CorridorGeometry.gd")
const ORANGE := Color("f59a50")
const TEXT := Color("eeeeee")
const MUTED := Color("a4a4a4")
const MAP_DIAMETER := 216.0
const RING_MARGIN := 17.0
const HELP_SECONDS := 12.0
const DEFAULT_FOV := 64.0
const ALERT_HOLD_MS := 1200
const HELP: Array = [
	["W A S D", "Fly"], ["1  2  3", "Inspect · cruise · fast"],
	["Space · Ctrl", "Climb · descend"], ["J", "Next junction"],
	["Mouse · Q E", "Look · turn"], ["F", "Chase · gimbal camera"],
	["Shift", "Boost"], ["Wheel", "Zoom"],
	["X", "Brake"], ["R", "Return home"],
	["Tab", "Free the cursor"], ["M", "Sound on · off"],
	["H · Esc", "Leave the drone"], ["?", "Hide this card"]]

var _ui_root: Control
var _map: NavigationMap
var _map_group: Control
var _readouts: PanelContainer
var _place: Label
var _place_detail: Label
var _values: Dictionary = {}
var _mode: Label
var _alert: PanelContainer
var _alert_text: Label
var _alert_message: String = ""
var _alert_until_ms: int = 0
var _help_card: PanelContainer
var _help_hint: PanelContainer
var _help_open: bool = false
var _help_close_ms: int = 0
var _flight_panels: Array[Control] = []
var _paused: bool = false
var _corridor: bool = false
var _loaded: bool = false
var _junctions: Array = []
var _last_text_ms: int = -1000
var _last_frame_ms: int = -1

func _ready() -> void:
	layer = 15
	_ui_root = Control.new()
	_ui_root.name = "FlightOverlay"
	_ui_root.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	_ui_root.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_ui_root.theme = T.make_theme()
	add_child(_ui_root)
	_build_map()
	_build_readouts()
	_build_alert()
	_build_help()
	visible = false

## Called by DroneController when flight starts. The controls card opens by
## itself on the first flight only, then folds away after a few seconds.
func begin_flight(first: bool) -> void:
	if first:
		_help_open = true
		_help_close_ms = Time.get_ticks_msec() + int(HELP_SECONDS * 1000.0)
	_refresh_help()

func toggle_help() -> void:
	_help_open = not _help_open
	_help_close_ms = 0
	_refresh_help()

func update_flight(data: Dictionary) -> void:
	var now: int = Time.get_ticks_msec()
	var delta: float = 0.0 if _last_frame_ms < 0 else clampf((now - _last_frame_ms) / 1000.0, 0.0, 0.25)
	_last_frame_ms = now
	var corridor: bool = bool(data.get("corridor", false))
	if not _loaded or corridor != _corridor:
		_load(corridor)
	_paused = bool(data.get("paused", false))
	for panel in _flight_panels:
		panel.visible = not _paused
	if _help_close_ms > 0 and now >= _help_close_ms:
		_help_open = false
		_help_close_ms = 0
	_refresh_help()
	_map.update_flight(data, delta)
	_update_alert(data, now)
	# Text needs no more than ten updates a second; the map redraws every frame.
	if now - _last_text_ms < 100:
		return
	_last_text_ms = now
	var at: Vector3 = data.get("position", Vector3.ZERO)
	var heading: float = fposmod(float(data.get("heading", 0.0)), 360.0)
	var place: Array = place_text(at)
	_place.text = place[0]
	_place_detail.text = "%s   ·   facing %s %03d°" % [place[1], _compass_point(heading), posmod(roundi(heading), 360)]
	var climb: float = float(data.get("vertical_speed", 0.0))
	var arrow: String = " ↑" if climb > 0.4 else (" ↓" if climb < -0.4 else "")
	_values["height"].text = "%d m%s" % [roundi(float(data.get("altitude", 0.0))), arrow]
	_values["home"].text = _distance(float(data.get("home_distance", 0.0)))
	var speed: float = float(data.get("speed", 0.0))
	_values["speed"].text = ("%.1f m/s" % speed) if speed < 9.95 else ("%d m/s" % roundi(speed))
	var zoom: float = tan(deg_to_rad(DEFAULT_FOV) * 0.5) / tan(deg_to_rad(float(data.get("zoom", DEFAULT_FOV))) * 0.5)
	_mode.text = "%s%s   ·   %s camera   ·   %.1f×" % [str(data.get("mode", "CRUISE")),
		"  +  BOOST" if bool(data.get("boost", false)) else "",
		"Chase" if str(data.get("view", "CHASE")) == "CHASE" else "Gimbal", zoom]

## Where the drone is, relative to the nearest junction: [title, detail].
func place_text(at: Vector3) -> Array:
	if _junctions.is_empty():
		return ["", ""]
	var here := Vector2(at.x, at.z)
	var best: Dictionary = _junctions[0]
	var best_distance: float = INF
	for junction: Dictionary in _junctions:
		var d: float = here.distance_to(junction.at)
		if d < best_distance:
			best_distance = d
			best = junction
	if best_distance < 24.0:
		return ["Over %s" % best.id, best.name]
	var offset: Vector2 = here - best.at
	# Mirrored scene: east is -X, north is +Z.
	var bearing: float = fposmod(rad_to_deg(atan2(-offset.x, offset.y)), 360.0)
	return ["%s %s of %s" % [_distance(best_distance), _direction_word(bearing), best.id], best.name]

func _load(corridor: bool) -> void:
	_corridor = corridor
	_loaded = true
	var names: Array = preload("res://scripts/CorridorHUD.gd").NAMES if corridor else ["Achimota / Neoplan"]
	_junctions.clear()
	for j in range(names.size()):
		var centre: Vector3 = Net.center(j, corridor)
		_junctions.append({"id": "J%d" % j, "name": names[j], "at": Vector2(centre.x, centre.z)})
	var drone: Node = get_parent()
	_map.load_scene(drone.get_parent() if drone else null, corridor, _junctions)

func _update_alert(data: Dictionary, now: int) -> void:
	var message: String = ""
	if _paused:
		message = "Hovering   ·   press Tab to fly"
	elif str(data.get("limit", "")) == "ceiling":
		message = "Maximum height"
	elif str(data.get("limit", "")) == "edge":
		message = "Edge of the flying area"
	elif bool(data.get("obstacle", false)):
		message = "Obstacle   ·   steer clear"
	if not message.is_empty():
		_alert_message = message
		_alert_until_ms = now + (0 if _paused else ALERT_HOLD_MS)
	var showing: bool = _paused or now < _alert_until_ms
	_alert.visible = showing
	if showing:
		_alert_text.text = _alert_message
		# While hovering the dashboard is back; sit below its top bar.
		_alert.offset_top = 96.0 if _paused else 24.0
		_alert.offset_bottom = _alert.offset_top

func _refresh_help() -> void:
	if not is_instance_valid(_help_card):
		return
	_help_card.visible = _help_open and not _paused
	_help_hint.visible = not _help_open and not _paused

# ── Layout ──────────────────────────────────────────────────────────────────

func _panel(parent: Control, padding: int = 12, fill: Color = Color(0.06, 0.06, 0.06, 0.86)) -> PanelContainer:
	var panel := PanelContainer.new()
	panel.mouse_filter = Control.MOUSE_FILTER_IGNORE
	var style := T.surface(fill, Color(0.32, 0.32, 0.32, 0.6), padding)
	panel.add_theme_stylebox_override("panel", style)
	parent.add_child(panel)
	return panel

func _label(text: String, font_size: int, color: Color = TEXT) -> Label:
	var label := T.label(text, font_size, color)
	label.mouse_filter = Control.MOUSE_FILTER_IGNORE
	return label

func _anchor(control: Control, x: float, y: float, grow_x: int, grow_y: int, offset: Vector2) -> void:
	control.anchor_left = x
	control.anchor_right = x
	control.anchor_top = y
	control.anchor_bottom = y
	control.offset_left = offset.x
	control.offset_right = offset.x
	control.offset_top = offset.y
	control.offset_bottom = offset.y
	control.grow_horizontal = grow_x
	control.grow_vertical = grow_y

func _build_map() -> void:
	# A frame a little larger than the disc: the compass ring sits outside the
	# map, so its letters never cover a road, a junction or a pointer.
	var frame := Control.new()
	frame.name = "FlightNavigation"
	frame.mouse_filter = Control.MOUSE_FILTER_IGNORE
	frame.custom_minimum_size = Vector2.ONE * (MAP_DIAMETER + RING_MARGIN * 2.0)
	_anchor(frame, 0.0, 1.0, Control.GROW_DIRECTION_END, Control.GROW_DIRECTION_BEGIN, Vector2(16, -14))
	_ui_root.add_child(frame)
	_map_group = frame
	_flight_panels.append(frame)
	# The mask draws a disc that clips the map to a circle.
	var mask := MapMask.new()
	mask.name = "MapMask"
	mask.mouse_filter = Control.MOUSE_FILTER_IGNORE
	mask.clip_children = CanvasItem.CLIP_CHILDREN_ONLY
	mask.position = Vector2.ONE * RING_MARGIN
	mask.size = Vector2.ONE * MAP_DIAMETER
	frame.add_child(mask)
	_map = NavigationMap.new()
	_map.name = "NavigationMap"
	_map.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_map.position = Vector2.ZERO
	_map.size = Vector2.ONE * MAP_DIAMETER
	mask.add_child(_map)
	var ring := CompassRing.new()
	ring.name = "CompassRing"
	ring.mouse_filter = Control.MOUSE_FILTER_IGNORE
	ring.map = _map
	ring.size = frame.custom_minimum_size
	frame.add_child(ring)
	_map.ring = ring

func _build_readouts() -> void:
	_readouts = _panel(_ui_root, 14)
	_readouts.name = "FlightReadouts"
	_anchor(_readouts, 0.0, 1.0, Control.GROW_DIRECTION_END, Control.GROW_DIRECTION_BEGIN, Vector2(16 + MAP_DIAMETER + RING_MARGIN * 2.0 + 10, -30))
	_flight_panels.append(_readouts)
	var rows := VBoxContainer.new()
	rows.mouse_filter = Control.MOUSE_FILTER_IGNORE
	rows.add_theme_constant_override("separation", 4)
	_readouts.add_child(rows)
	_place = _label("Over J1", 16)
	rows.add_child(_place)
	_place_detail = _label("", 12, MUTED)
	rows.add_child(_place_detail)
	var gap := Control.new()
	gap.custom_minimum_size.y = 6
	gap.mouse_filter = Control.MOUSE_FILTER_IGNORE
	rows.add_child(gap)
	var grid := GridContainer.new()
	grid.columns = 3
	grid.mouse_filter = Control.MOUSE_FILTER_IGNORE
	grid.add_theme_constant_override("h_separation", 26)
	grid.add_theme_constant_override("v_separation", 0)
	rows.add_child(grid)
	for caption in ["HEIGHT", "FROM HOME", "SPEED"]:
		grid.add_child(_label(caption, 10, MUTED))
	for key in ["height", "home", "speed"]:
		var value := _label("0 m", 21)
		value.custom_minimum_size.x = 86
		grid.add_child(value)
		_values[key] = value
	var gap2 := Control.new()
	gap2.custom_minimum_size.y = 4
	gap2.mouse_filter = Control.MOUSE_FILTER_IGNORE
	rows.add_child(gap2)
	_mode = _label("CRUISE", 11, ORANGE)
	rows.add_child(_mode)

func _build_alert() -> void:
	_alert = _panel(_ui_root, 0, Color(0.09, 0.07, 0.05, 0.9))
	_alert.name = "DroneHoverNotice"
	var style: StyleBoxFlat = _alert.get_theme_stylebox("panel")
	style.border_color = Color(0.96, 0.6, 0.31, 0.55)
	style.content_margin_left = 18
	style.content_margin_right = 18
	style.content_margin_top = 7
	style.content_margin_bottom = 7
	style.set_corner_radius_all(16)
	_anchor(_alert, 0.5, 0.0, Control.GROW_DIRECTION_BOTH, Control.GROW_DIRECTION_END, Vector2(0, 24))
	_alert_text = _label("", 13, ORANGE)
	_alert_text.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	_alert.add_child(_alert_text)
	_alert.visible = false

func _build_help() -> void:
	_help_card = _panel(_ui_root, 16)
	_help_card.name = "DroneControls"
	_anchor(_help_card, 1.0, 1.0, Control.GROW_DIRECTION_BEGIN, Control.GROW_DIRECTION_BEGIN, Vector2(-24, -22))
	var rows := VBoxContainer.new()
	rows.mouse_filter = Control.MOUSE_FILTER_IGNORE
	rows.add_theme_constant_override("separation", 10)
	_help_card.add_child(rows)
	var title := HBoxContainer.new()
	title.mouse_filter = Control.MOUSE_FILTER_IGNORE
	rows.add_child(title)
	var heading := _label("Drone controls", 14)
	heading.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	title.add_child(heading)
	title.add_child(_label("? to hide", 11, MUTED))
	var grid := GridContainer.new()
	grid.columns = 4
	grid.mouse_filter = Control.MOUSE_FILTER_IGNORE
	grid.add_theme_constant_override("h_separation", 10)
	grid.add_theme_constant_override("v_separation", 6)
	rows.add_child(grid)
	for i in range(HELP.size()):
		grid.add_child(_keycap(HELP[i][0]))
		var action := _label(HELP[i][1], 12, MUTED)
		action.custom_minimum_size.x = 150 if i % 2 == 0 else 0
		grid.add_child(action)
	# What the map's marks mean.
	var legend := HBoxContainer.new()
	legend.mouse_filter = Control.MOUSE_FILTER_IGNORE
	legend.add_theme_constant_override("separation", 6)
	rows.add_child(legend)
	legend.add_child(_label("Map", 11, TEXT))
	for item in [["▲", ORANGE, "you"], ["●", NavigationMap.MOVING, "moving"], ["●", NavigationMap.QUEUED, "queued"],
			["J1", ORANGE, "junction"], ["H", TEXT, "home"]]:
		legend.add_child(_label("   " + item[0], 11, item[1]))
		legend.add_child(_label(item[2], 11, MUTED))
	_help_hint = _panel(_ui_root, 0)
	_help_hint.name = "DroneControlsHint"
	var hint_style: StyleBoxFlat = _help_hint.get_theme_stylebox("panel")
	hint_style.content_margin_left = 10
	hint_style.content_margin_right = 12
	hint_style.content_margin_top = 5
	hint_style.content_margin_bottom = 5
	hint_style.set_corner_radius_all(14)
	_anchor(_help_hint, 1.0, 1.0, Control.GROW_DIRECTION_BEGIN, Control.GROW_DIRECTION_BEGIN, Vector2(-24, -22))
	var hint := HBoxContainer.new()
	hint.mouse_filter = Control.MOUSE_FILTER_IGNORE
	hint.add_theme_constant_override("separation", 8)
	_help_hint.add_child(hint)
	hint.add_child(_keycap("?"))
	hint.add_child(_label("Controls", 12, MUTED))
	hint.add_child(_keycap("H"))
	hint.add_child(_label("Leave", 12, MUTED))
	_help_card.visible = false
	_help_hint.visible = false

func _keycap(text: String) -> PanelContainer:
	var cap := PanelContainer.new()
	cap.mouse_filter = Control.MOUSE_FILTER_IGNORE
	var style := StyleBoxFlat.new()
	style.bg_color = Color("262626")
	style.border_color = Color("4a4a4a")
	style.set_border_width_all(1)
	style.border_width_bottom = 2
	style.set_corner_radius_all(5)
	style.content_margin_left = 7
	style.content_margin_right = 7
	style.content_margin_top = 1
	style.content_margin_bottom = 1
	cap.add_theme_stylebox_override("panel", style)
	var label := _label(text, 11, TEXT)
	label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	cap.add_child(label)
	cap.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
	return cap

static func _compass_point(degrees: float) -> String:
	return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][posmod(roundi(degrees / 45.0), 8)]

static func _direction_word(degrees: float) -> String:
	return ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"][posmod(roundi(degrees / 45.0), 8)]

static func _distance(metres: float) -> String:
	if metres >= 995.0:
		return "%.1f km" % (metres / 1000.0)
	if metres >= 100.0:
		return "%d m" % (roundi(metres / 10.0) * 10)
	return "%d m" % roundi(metres)


## Disc whose pixels clip the map drawn inside it.
class MapMask extends Control:
	func _draw() -> void:
		draw_circle(size * 0.5, minf(size.x, size.y) * 0.5, Color.WHITE)


## Heading-up map around the drone. Static geometry is drawn in world metres
## through one canvas transform; markers and text are placed in screen space.
class NavigationMap extends Control:
	const BACKGROUND := Color(0.055, 0.055, 0.055, 0.9)
	const ROAD := Color("6c6c6c")
	const STREET := Color("474747")
	const EARTH_LANE := Color("5c4334")
	const BUILDING := Color("2f2f2f")
	const MOVING := Color("ececec")
	const QUEUED := Color("ff7a45")
	const RIM := Color("3c3c3c")
	const ORANGE := Color("f59a50")
	const TEXT := Color("eeeeee")
	const MUTED := Color("a4a4a4")
	var flight := Vector3.ZERO
	var home := Vector3.ZERO
	var heading: float = 0.0
	var half_fov: float = 45.0
	var range_m: float = 200.0
	var _target_range: float = 200.0
	var _roads: Array = []
	var _junction_shapes: Array[PackedVector2Array] = []
	var _streets: Array = []
	var _buildings: Array[Rect2] = []
	var _areas: Array = []
	var _junctions: Array = []
	var _fleet: Node
	var _xf := Transform2D.IDENTITY
	var ring: Control

	func road_count() -> int:
		return _roads.size()

	func building_count() -> int:
		return _buildings.size()

	func load_scene(scene: Node, corridor: bool, junctions: Array) -> void:
		_junctions = junctions
		_roads.clear()
		_junction_shapes.clear()
		_streets.clear()
		_buildings.clear()
		_areas.clear()
		var data: Dictionary = Net.data(corridor)
		for edge in data.edges:
			if edge.kind != "road":
				continue
			for lane in edge.lanes:
				if lane.pedestrian:
					continue
				# Only the drawn window of each approach, as in the 3D scene.
				var shape: Array = Net.clip_shape(lane.shape, corridor)
				if shape.size() < 2:
					continue
				var points := PackedVector2Array()
				for p in shape:
					points.append(Vector2(p[0], p[1]))
				_roads.append({"points": points, "width": float(lane.width)})
		for junction in data.junctions.values():
			var polygon := PackedVector2Array()
			for p in junction.shape:
				polygon.append(Vector2(p[0], p[1]))
			if polygon.size() >= 3:
				_junction_shapes.append(polygon)
		if scene:
			_fleet = scene.get_node_or_null("VehicleManager")
			var kit: Node = scene.get_node_or_null("EnvironmentBuilder/DetailedStreetscape")
			if kit:
				for use: Dictionary in kit.get("land_uses"):
					_buildings.append(_footprint(use))
		if corridor:
			var town = preload("res://scripts/CityDistrictBuilder.gd")
			for street in town.streets():
				var a: Vector3 = street.a
				var b: Vector3 = street.b
				var earth: bool = absf(b.x - a.x) > 1.0 and a.z in town.LATERITE_LANES
				_streets.append({"a": Vector2(a.x, a.z), "b": Vector2(b.x, b.z),
					"width": 5.2 if earth else 6.0, "color": EARTH_LANE if earth else STREET})
			_areas.append({"rect": preload("res://scripts/AirportLayout.gd").SITE, "color": Color("1d2a21"), "label": "Airport"})

	static func _footprint(use: Dictionary) -> Rect2:
		var facing: Vector3 = use.facing
		var basis := Basis(Vector3.UP, atan2(facing.x, facing.z))
		var half: Vector3 = (basis.x.abs() * float(use.width) + basis.z.abs() * float(use.depth)) * 0.5
		var at: Vector3 = use.center
		return Rect2(at.x - half.x, at.z - half.z, half.x * 2.0, half.z * 2.0)

	func update_flight(data: Dictionary, delta: float) -> void:
		flight = data.get("position", Vector3.ZERO)
		home = data.get("home", Vector3.ZERO)
		heading = fposmod(float(data.get("heading", 0.0)), 360.0)
		half_fov = clampf(float(data.get("half_fov", 45.0)), 5.0, 80.0)
		# Wider map with height: low over a junction, the street; high up, the town.
		_target_range = clampf(90.0 + float(data.get("altitude", 30.0)) * 2.6, 120.0, 420.0)
		range_m = _target_range if delta <= 0.0 else lerpf(range_m, _target_range, 1.0 - exp(-delta * 3.0))
		queue_redraw()

	func to_screen(world: Vector2) -> Vector2:
		return _xf * world

	## World (x, z) → map pixels: centre + R·s·(drone − world). With heading 0
	## north is up and east (−X) right; the turn then puts the heading up.
	func view_transform() -> Transform2D:
		var radius: float = minf(size.x, size.y) * 0.5
		var scale: float = (radius - 2.0) / range_m
		var turn: float = -deg_to_rad(heading)
		return Transform2D(turn, Vector2(-scale, -scale), 0.0, size * 0.5 + Vector2(flight.x, flight.z).rotated(turn) * scale)

	func _draw() -> void:
		var radius: float = minf(size.x, size.y) * 0.5
		var centre: Vector2 = size * 0.5
		var font: Font = get_theme_default_font()
		draw_circle(centre, radius, BACKGROUND)
		var scale: float = (radius - 2.0) / range_m
		var here := Vector2(flight.x, flight.z)
		_xf = view_transform()
		var reach: float = range_m * 1.45
		draw_set_transform_matrix(_xf)
		for area: Dictionary in _areas:
			draw_rect(area.rect, area.color)
		for footprint in _buildings:
			if footprint.get_center().distance_to(here) < reach:
				draw_rect(footprint, BUILDING)
		for street: Dictionary in _streets:
			draw_line(street.a, street.b, street.color, maxf(float(street.width), 1.2 / scale))
		for polygon in _junction_shapes:
			draw_colored_polygon(polygon, ROAD)
		for road: Dictionary in _roads:
			draw_polyline(road.points, ROAD, maxf(float(road.width), 1.3 / scale))
		draw_set_transform_matrix(Transform2D.IDENTITY)

		# Range ring at half the radius, with its distance.
		draw_arc(centre, radius * 0.5, 0, TAU, 64, Color(1, 1, 1, 0.09), 1.0, true)
		var ring_label: String = "%d m" % (roundi(range_m * 0.5 / 10.0) * 10)
		draw_string(font, centre + Vector2(radius * 0.36, radius * 0.36 + 10), ring_label, HORIZONTAL_ALIGNMENT_LEFT, -1, 10, Color(1, 1, 1, 0.35))
		for area: Dictionary in _areas:
			var at: Vector2 = to_screen(area.rect.get_center())
			if at.distance_to(centre) < radius - 24.0:
				_text(font, at, area.label, 10, Color(0.65, 0.78, 0.68, 0.7))

		# Live traffic: white while moving, orange while held in a queue.
		if is_instance_valid(_fleet):
			var active: Dictionary = _fleet.get("_active")
			for info: Dictionary in active.values():
				if info.get("despawning", false):
					continue
				var node: Node3D = info.get("node")
				if node == null or not is_instance_valid(node) or not node.visible:
					continue
				var at3: Vector3 = node.global_position
				var at: Vector2 = to_screen(Vector2(at3.x, at3.z))
				if at.distance_to(centre) > radius - 1.5:
					continue
				var bus: bool = str(info.get("type", "car")) == "trotro"
				draw_circle(at, 2.7 if bus else 2.1, QUEUED if float(info.get("speed", 0.0)) < 0.5 else MOVING)

		# The camera's view, from the drone at the centre.
		var cone := PackedVector2Array([centre])
		var half: float = deg_to_rad(half_fov)
		for k in range(13):
			cone.append(centre + Vector2(0, -radius).rotated(-half + 2.0 * half * k / 12.0))
		draw_colored_polygon(cone, Color(ORANGE.r, ORANGE.g, ORANGE.b, 0.08))
		for edge in [-half, half]:
			draw_line(centre, centre + Vector2(0, -radius).rotated(edge), Color(ORANGE.r, ORANGE.g, ORANGE.b, 0.3), 1.0, true)

		# Junctions inside the disc get a ring and their id; beyond the edge, the
		# nearest one in each direction gets a pointer with its distance.
		var pointers: Array = []
		for junction: Dictionary in _junctions:
			var at: Vector2 = to_screen(junction.at)
			if at.distance_to(centre) <= radius - 22.0:
				draw_circle(at, 5.0, Color(0.1, 0.1, 0.1, 0.85))
				draw_arc(at, 5.0, 0, TAU, 20, ORANGE, 1.6, true)
				_tag(font, at + Vector2(9, 4), junction.id, 11, ORANGE, false)
			else:
				pointers.append({"at": at, "distance": here.distance_to(junction.at),
					"label": "%s  %s" % [junction.id, _short_distance(here.distance_to(junction.at))], "color": ORANGE})
		var home_at: Vector2 = to_screen(Vector2(home.x, home.z))
		if home_at.distance_to(centre) <= radius - 22.0:
			draw_circle(home_at, 7.0, Color(0.1, 0.1, 0.1, 0.9))
			draw_arc(home_at, 7.0, 0, TAU, 20, TEXT, 1.3, true)
			_text(font, home_at + Vector2(0, 4), "H", 10, TEXT)
		else:
			pointers.append({"at": home_at, "distance": here.distance_to(Vector2(home.x, home.z)), "label": "H", "color": MUTED})
		pointers.sort_custom(func(a, b): return a.distance < b.distance)
		var placed: Array[Vector2] = []
		for pointer: Dictionary in pointers:
			var rim: Vector2 = centre + (pointer.at - centre).normalized() * (radius - 9.0)
			var crowded: bool = false
			for other in placed:
				if other.distance_to(rim) < 34.0:
					crowded = true
			if crowded:
				continue
			placed.append(rim)
			_pointer(font, centre, radius, pointer.at, pointer.label, pointer.color)

		# The drone, always pointing up.
		var arrow := PackedVector2Array([centre + Vector2(0, -9), centre + Vector2(6.5, 7), centre + Vector2(0, 3.5), centre + Vector2(-6.5, 7)])
		draw_colored_polygon(arrow, ORANGE)
		arrow.append(arrow[0])
		draw_polyline(arrow, Color(0.08, 0.08, 0.08, 0.9), 1.2, true)
		draw_arc(centre, radius - 0.8, 0, TAU, 96, RIM, 1.6, true)
		if is_instance_valid(ring):
			ring.queue_redraw()

	func _pointer(font: Font, centre: Vector2, radius: float, target: Vector2, label: String, color: Color) -> void:
		## Something beyond the edge: a chevron on the rim and its label inside it.
		var direction: Vector2 = (target - centre).normalized()
		var side := Vector2(-direction.y, direction.x)
		var at: Vector2 = centre + direction * (radius - 9.0)
		draw_colored_polygon(PackedVector2Array([at + direction * 5.5, at - direction * 3.5 + side * 5.0, at - direction * 3.5 - side * 5.0]), color)
		_tag(font, at - direction * 21.0 + Vector2(0, 4), label, 11, color, true)

	func _tag(font: Font, at: Vector2, text: String, font_size: int, color: Color, centred: bool) -> void:
		## Text on a small dark plate, readable over roads and traffic.
		var width: float = font.get_string_size(text, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size).x
		var left: float = at.x - (width * 0.5 if centred else 0.0)
		draw_rect(Rect2(left - 4.0, at.y - font_size + 1.0, width + 8.0, font_size + 4.0), Color(0.06, 0.06, 0.06, 0.82))
		draw_string(font, Vector2(left, at.y), text, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size, color)

	func _text(font: Font, at: Vector2, text: String, font_size: int, color: Color) -> void:
		var width: float = font.get_string_size(text, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size).x
		draw_string(font, at - Vector2(width * 0.5, 0), text, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size, color)

	static func _short_distance(metres: float) -> String:
		if metres >= 995.0:
			return "%.1f km" % (metres / 1000.0)
		return "%d m" % (roundi(metres / 10.0) * 10)


## N E S W and 30° ticks on a ring just outside the map disc, turning with
## the heading. Drawn over the map's frame, never over the map itself.
class CompassRing extends Control:
	const ORANGE := Color("f59a50")
	const MUTED := Color("a4a4a4")
	var map: Control

	func _draw() -> void:
		if not is_instance_valid(map):
			return
		var centre: Vector2 = size * 0.5
		var radius: float = map.size.x * 0.5
		var turn: float = -deg_to_rad(float(map.get("heading")))
		var font: Font = get_theme_default_font()
		for tick in range(12):
			if tick % 3 == 0:
				continue
			var direction := Vector2(0, -1).rotated(deg_to_rad(tick * 30.0) + turn)
			draw_line(centre + direction * (radius + 3.0), centre + direction * (radius + 7.0), Color(1, 1, 1, 0.4), 1.2, true)
		for point in [["N", 0.0], ["E", 90.0], ["S", 180.0], ["W", 270.0]]:
			var direction := Vector2(0, -1).rotated(deg_to_rad(point[1]) + turn)
			var at: Vector2 = centre + direction * (radius + 9.0)
			draw_circle(at, 8.5, Color(0.06, 0.06, 0.06, 0.9))
			var label: String = point[0]
			var width: float = font.get_string_size(label, HORIZONTAL_ALIGNMENT_LEFT, -1, 12).x
			draw_string(font, at + Vector2(-width * 0.5, 4.5), label, HORIZONTAL_ALIGNMENT_LEFT, -1, 12, ORANGE if label == "N" else MUTED)

