extends Node3D
## Roadside advertising at real scale, on the sites StreetSignLayout reserves:
##   • unipole and V boards: 12 × 4 m printed faces 7 m up on a steel column,
##     with catwalks, a ladder and floodlights that come on at dusk;
##   • a 10 × 5.6 m digital screen at J1 that cycles adverts and a live
##     traffic slide counted from the vehicles actually queued at each junction.
## Plus the green direction signs at the junction corners. Every brand here is
## invented for the simulation (Valiborn is the project's own); no real
## advertiser is shown. The artwork is painted procedurally at start-up.
const G = preload("res://scripts/PropGeometry.gd")
const Layout = preload("res://scripts/StreetSignLayout.gd")
const Net = preload("res://scripts/CorridorGeometry.gd")
const ADS: Array = [
	{"brand": "VALIBORN TECH", "headline": "Build Beyond.", "footer": "TrafIQ · adaptive traffic signals for Accra",
		"bg": Color("10233a"), "accent": Color("f59a50"), "accent2": Color("2f6f9f"), "ink": Color("f4f1e6"), "brand_ink": Color("f59a50"), "motif": "swoosh"},
	{"brand": "SANKOFA FUEL", "headline": "Fuel up.\nGo further.", "footer": "Super · Diesel · LPG · Mart · Car wash",
		"bg": Color("1f5a55"), "accent": Color("e9a93a"), "accent2": Color("2f8f84"), "ink": Color("f4f1e6"), "brand_ink": Color("e9a93a"), "motif": "roundel"},
	{"brand": "AKWAABA MARKETS", "headline": "Fresh every\nmorning.", "footer": "Provisions · Produce · Fabrics",
		"bg": Color("f2e6c8"), "accent": Color("c8371f"), "accent2": Color("2a7a3c"), "ink": Color("1f3a24"), "brand_ink": Color("c8371f"), "motif": "kente"},
	{"brand": "ACCRA CONNECT", "headline": "Your city.\nConnected.", "footer": "5G across Greater Accra",
		"bg": Color("2c1748"), "accent": Color("e8458a"), "accent2": Color("f2c318"), "ink": Color("f6f2e6"), "brand_ink": Color("f2c318"), "motif": "waves"},
	{"brand": "ADOM BANK", "headline": "Banking in\nyour pocket.", "footer": "MoMo · Savings · Loans",
		"bg": Color("7a1d1d"), "accent": Color("e3b23c"), "accent2": Color("f4e3b8"), "ink": Color("fbf5e6"), "brand_ink": Color("e3b23c"), "motif": "coins"},
	{"brand": "ROAD SAFETY", "headline": "Stop on red.\nEvery time.", "footer": "Slow down near schools and crossings",
		"bg": Color("f2c318"), "accent": Color("16181a"), "accent2": Color("c62f25"), "ink": Color("16181a"), "brand_ink": Color("c62f25"), "motif": "signal"}]
const LIVE_AD: Dictionary = {"bg": Color("0d1b26"), "accent": Color("f59a50"), "accent2": Color("1f5a55"), "ink": Color("f4f1e6"), "motif": "live"}
# Height of a printed face's lower edge. In town it must clear three- and
# four-storey roofs (about 12.5 m) to be seen from the road; out in the bush
# a lower board is enough. Sites may override it with "bottom".
const PANEL_BOTTOM := 13.0
const SLIDE_SECONDS := 7.0
@export var corridor_mode: bool = true
var _print_materials: Array[StandardMaterial3D] = []
var _floodlights: Array[SpotLight3D] = []
var _lettering: Array[Label3D] = []
var _direction_count: int = 0
var _screen: Dictionary = {}
var _slide_time: float = 0.0
static var _art_cache: Dictionary = {}
static var _bold: SystemFont

func _ready() -> void:
	for spec in Layout.billboards(corridor_mode):
		match str(spec.get("kind", "unipole")):
			"vee":
				_vee(spec)
			"led":
				_led(spec)
			_:
				_unipole(spec)
	var centers: Array = [0.0, 300.0, 600.0] if corridor_mode else [0.0]
	var streets: Array = ["AGGREY ST", "ASYLUM DOWN", "NIMA ROAD"] if corridor_mode else ["AGGREY ST"]
	for i in range(centers.size()):
		var offset: float = 10.2
		_wayfinding(Vector3(offset, 0, centers[i] + 10.0), 0.0, streets[i], "NSAWAM RD")
		_wayfinding(Vector3(-offset, 0, centers[i] - 10.0), PI, "ACHIMOTA", "ACCRA")
	var clock: Node = get_parent().get_node_or_null("TimeOfDayManager")
	if clock:
		clock.time_changed.connect(_time_changed)
		_time_changed(clock.time_of_day)
	set_process(not _screen.is_empty())
	print("[StreetSigns] ", Layout.billboards(corridor_mode).size(), " billboards; ", centers.size() * 2, " direction signs")

func _process(delta: float) -> void:
	_slide_time += delta
	if _slide_time >= SLIDE_SECONDS:
		advance_screen()

# ── Structures ───────────────────────────────────────────────────────────────

func _root(spec: Dictionary, label: String) -> Node3D:
	var root := Node3D.new()
	root.name = "Billboard_%s_%d" % [label, get_child_count()]
	root.position = spec["position"]
	root.rotation.y = float(spec.get("yaw", 0.0))
	root.set_meta("reserved_plot", Layout.plot(spec))
	root.set_meta("kind", label)
	add_child(root)
	return root

func _unipole(spec: Dictionary) -> void:
	## Back-to-back faces on a single column: one face to each direction of traffic.
	var root := _root(spec, "unipole")
	var ads: Array = spec.get("ads", [0, 1])
	var panel: Vector2 = Layout.PANEL
	var bottom: float = float(spec.get("bottom", PANEL_BOTTOM))
	var centre_y: float = bottom + panel.y * 0.5
	_column(root, Vector3.ZERO, bottom - 0.1)
	var steel := G.solid(Color("4c5450"), 0.7, 0.45)
	# Head frame: a box girder along the faces and posts tying them together.
	G.box(root, Vector3(0, bottom - 0.25, 0), Vector3(panel.x - 0.6, 0.45, 0.5), steel, "HeadGirder")
	for x in [-panel.x * 0.33, panel.x * 0.33]:
		G.box(root, Vector3(x, centre_y, 0), Vector3(0.18, panel.y, 0.7), steel, "FramePost")
		G.segment(root, Vector3(0, bottom - 2.4, 0), Vector3(x, bottom - 0.4, 0), 0.07, steel, "Brace")
	for side in [1.0, -1.0]:
		var face := _face(root, Vector3(0, centre_y, side * 0.42), 0.0 if side > 0.0 else PI, int(ads[0 if side > 0.0 else 1]), panel)
		_catwalk(face, panel)
	_collider(root, [[Vector3(0, bottom * 0.5, 0), Vector3(0.9, bottom, 0.9)],
		[Vector3(0, centre_y, 0), Vector3(panel.x, panel.y, 1.2)]])

func _vee(spec: Dictionary) -> void:
	## Two faces splayed toward the road on local −X, each turned to the traffic
	## coming from one direction, on one column inside the V.
	var root := _root(spec, "vee")
	var ads: Array = spec.get("ads", [0, 1])
	var panel: Vector2 = Layout.PANEL
	var bottom: float = float(spec.get("bottom", PANEL_BOTTOM))
	var splay: float = Layout.SPLAY
	var centre_y: float = bottom + panel.y * 0.5
	_column(root, Vector3.ZERO, bottom - 0.1)
	var steel := G.solid(Color("4c5450"), 0.7, 0.45)
	var shapes: Array = [[Vector3(0, bottom * 0.5, 0), Vector3(0.9, bottom, 0.9)]]
	for side in [1.0, -1.0]:
		var normal := Vector3(-sin(splay), 0, side * cos(splay))
		var centre := Vector3(0, centre_y, side * panel.x * 0.5 * sin(splay))
		var yaw: float = atan2(normal.x, normal.z)
		var face := _face(root, centre, yaw, int(ads[0 if side > 0.0 else 1]), panel)
		_catwalk(face, panel)
		# Arm from the column head to the back of this face, and its knee brace.
		var back: Vector3 = centre - normal * 0.25
		G.segment(root, Vector3(0, bottom - 0.3, 0), Vector3(back.x, bottom - 0.3, back.z), 0.16, steel, "HeadArm")
		G.segment(root, Vector3(0, bottom - 2.6, 0), Vector3(back.x * 0.7, bottom - 0.4, back.z * 0.7), 0.08, steel, "Brace")
		shapes.append([centre, Vector3(panel.x, panel.y, 0.6), yaw])
	# Tie across the open back of the V.
	var far := Vector3(panel.x * 0.5 * cos(splay), bottom + 0.3, 0)
	G.segment(root, Vector3(far.x, far.y, panel.x * sin(splay) - 0.3), Vector3(far.x, far.y, -panel.x * sin(splay) + 0.3), 0.1, steel, "BackTie")
	_collider(root, shapes)

func _column(root: Node3D, at: Vector3, top: float) -> void:
	## Tapered steel column on a bolted base plate and concrete pad, with a
	## caged access ladder on its side.
	var steel := G.solid(Color("7d8682"), 0.75, 0.38)
	var dark := G.solid(Color("3a403d"), 0.6, 0.5)
	G.box(root, at + Vector3(0, 0.25, 0), Vector3(2.6, 0.5, 2.6), G.solid(Color("9c978b")), "Foundation")
	G.box(root, at + Vector3(0, 0.53, 0), Vector3(1.5, 0.06, 1.5), dark, "BasePlate")
	for x in [-0.6, 0.6]:
		for z in [-0.6, 0.6]:
			G.segment(root, at + Vector3(x, 0.56, z), at + Vector3(x, 0.66, z), 0.035, dark, "AnchorBolt")
	G.segment(root, at + Vector3(0, 0.56, 0), at + Vector3(0, top, 0), 0.46, steel, "Column", 0.78)
	# Ladder up the column's back from 2.5 m, as on real unipoles.
	var ladder := at + Vector3(0.0, 0, 0.62)
	for x in [-0.22, 0.22]:
		G.segment(root, ladder + Vector3(x, 2.4, 0), ladder + Vector3(x, top - 0.2, 0), 0.03, dark, "LadderRail")
	var rungs := int((top - 2.6) / 0.35)
	for k in range(rungs):
		G.box(root, ladder + Vector3(0, 2.6 + k * 0.35, 0), Vector3(0.44, 0.03, 0.03), dark, "Rung")
	for k in range(int((top - 3.4) / 1.2)):
		var hoop := ladder + Vector3(0, 3.4 + k * 1.2, 0.3)
		G.box(root, hoop, Vector3(0.75, 0.04, 0.04), dark, "CageHoop")

func _face(parent: Node3D, at: Vector3, yaw: float, ad_index: int, panel: Vector2) -> Node3D:
	## One printed face: frame, artwork, lettering and two floodlights.
	var face := Node3D.new()
	face.name = "Face"
	face.position = at
	face.rotation.y = yaw
	parent.add_child(face)
	var frame := G.solid(Color("23272a"), 0.5, 0.5)
	G.box(face, Vector3(0, 0, -0.14), Vector3(panel.x + 0.34, panel.y + 0.34, 0.24), frame, "PanelFrame")
	var print_material := StandardMaterial3D.new()
	var texture: ImageTexture = art(ad_index, Vector2i(960, 320), false)
	print_material.albedo_texture = texture
	print_material.roughness = 0.82
	print_material.emission_enabled = true
	print_material.emission_texture = texture
	print_material.emission = Color.WHITE
	# Multiply, not the default add: with add, white + artwork would wash the
	# whole face out to white at night.
	print_material.emission_operator = BaseMaterial3D.EMISSION_OP_MULTIPLY
	print_material.emission_energy_multiplier = 0.0
	_print_materials.append(print_material)
	var quad := QuadMesh.new()
	quad.size = panel
	G.instance(face, quad, Vector3(0, 0, 0.0), print_material, "PrintedArtwork")
	_copy(face, ADS[ad_index], panel, 0.02, true)
	# Floodlights on arms below the face, aimed up at it.
	var dark := G.solid(Color("2b302d"), 0.5, 0.5)
	for x in [-panel.x * 0.27, panel.x * 0.27]:
		var lamp_at := Vector3(x, -panel.y * 0.5 - 0.55, 1.55)
		G.segment(face, Vector3(x, -panel.y * 0.5 - 0.3, 0.6), lamp_at, 0.05, dark, "FloodlightArm")
		var fixture := G.rounded_box(face, lamp_at, Vector3(0.55, 0.18, 0.32), 0.03, dark, "Floodlight")
		fixture.rotation.x = 0.9
		var light := SpotLight3D.new()
		light.name = "FaceLight"
		face.add_child(light)
		var target := Vector3(x * 0.5, 0.2, 0.0)
		light.transform = Transform3D(Basis.looking_at(target - lamp_at, Vector3.UP), lamp_at)
		light.spot_range = 8.0
		light.spot_angle = 58.0
		light.spot_attenuation = 1.0
		light.light_color = Color("fff0d6")
		light.light_energy = 0.0
		light.shadow_enabled = false
		light.distance_fade_enabled = true
		light.distance_fade_begin = 240.0
		light.distance_fade_length = 60.0
		_floodlights.append(light)
	return face

func _catwalk(face: Node3D, panel: Vector2) -> void:
	## Grated service walkway along the foot of a face, with a guard rail.
	var steel := G.solid(Color("5d6561"), 0.7, 0.45)
	var y: float = -panel.y * 0.5 - 0.32
	G.box(face, Vector3(0, y, 0.55), Vector3(panel.x + 0.2, 0.06, 1.0), steel, "Catwalk")
	for x in range(int(panel.x / 1.5) + 1):
		var px: float = -panel.x * 0.5 - 0.1 + x * (panel.x + 0.2) / int(panel.x / 1.5)
		G.box(face, Vector3(px, y + 0.5, 1.02), Vector3(0.04, 1.0, 0.04), steel, "RailPost")
	G.box(face, Vector3(0, y + 1.0, 1.02), Vector3(panel.x + 0.2, 0.05, 0.05), steel, "GuardRail")
	G.box(face, Vector3(0, y + 0.5, 1.02), Vector3(panel.x + 0.2, 0.04, 0.04), steel, "KneeRail")

func _led(spec: Dictionary) -> void:
	## Digital screen on two braced legs. It cycles its slides every few seconds.
	var root := _root(spec, "led")
	var size := Vector2(10.0, 5.625)
	var bottom: float = 6.6
	var centre_y: float = bottom + size.y * 0.5
	var steel := G.solid(Color("5d6561"), 0.7, 0.45)
	var dark := G.solid(Color("15181a"), 0.4, 0.5)
	G.box(root, Vector3(0, centre_y, -0.4), Vector3(size.x + 0.5, size.y + 0.5, 0.75), dark, "ScreenCabinet")
	G.box(root, Vector3(0, centre_y + size.y * 0.5 + 0.3, -0.4), Vector3(size.x + 0.6, 0.12, 0.85), steel, "CabinetCap")
	for x in [-3.3, 3.3]:
		G.box(root, Vector3(x, 0.3, -0.4), Vector3(1.2, 0.6, 1.2), G.solid(Color("9c978b")), "Plinth")
		for corner_x in [-0.24, 0.24]:
			for corner_z in [-0.64, -0.16]:
				G.segment(root, Vector3(x + corner_x, 0.6, corner_z), Vector3(x + corner_x, bottom + 0.2, corner_z), 0.07, steel, "LegChord")
		for k in range(int((bottom - 0.6) / 0.9)):
			var y: float = 0.6 + k * 0.9
			G.segment(root, Vector3(x - 0.24, y, -0.16), Vector3(x + 0.24, y + 0.9, -0.16), 0.03, steel, "Lacing")
			G.segment(root, Vector3(x - 0.24, y, -0.64), Vector3(x + 0.24, y + 0.9, -0.64), 0.03, steel, "Lacing")
	for y in [2.4, 4.6]:
		G.segment(root, Vector3(-3.06, y, -0.4), Vector3(3.06, y, -0.4), 0.06, steel, "CrossTie")
	var material := StandardMaterial3D.new()
	material.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	var quad := QuadMesh.new()
	quad.size = size
	G.instance(root, quad, Vector3(0, centre_y, 0.0), material, "Screen")
	var copy := Node3D.new()
	copy.name = "ScreenCopy"
	copy.position = Vector3(0, centre_y, 0)
	root.add_child(copy)
	_screen = {"root": root, "material": material, "copy": copy, "size": size, "slides": spec.get("ads", [0]), "index": -1}
	_collider(root, [[Vector3(0, centre_y, -0.4), Vector3(size.x + 0.5, size.y + 0.5, 0.75)],
		[Vector3(-3.3, bottom * 0.5, -0.4), Vector3(0.6, bottom, 0.6)], [Vector3(3.3, bottom * 0.5, -0.4), Vector3(0.6, bottom, 0.6)]])
	advance_screen()

## Show the screen's next slide. Returns its ADS index (−1 for live traffic).
func advance_screen() -> int:
	if _screen.is_empty():
		return -2
	_slide_time = 0.0
	var slides: Array = _screen.slides
	_screen.index = (int(_screen.index) + 1) % slides.size()
	var ad_index: int = int(slides[_screen.index])
	var material: StandardMaterial3D = _screen.material
	material.albedo_texture = art(ad_index, Vector2i(640, 360), true)
	var copy: Node3D = _screen.copy
	for child in copy.get_children():
		child.queue_free()
		copy.remove_child(child)
	if ad_index < 0:
		_live_copy(copy, _screen.size)
	else:
		_copy(copy, ADS[ad_index], _screen.size, 0.03, false)
	return ad_index

func _live_copy(parent: Node3D, size: Vector2) -> void:
	## Queued vehicles near each junction, counted from the vehicles on screen.
	var counts: Array[int] = [0, 0, 0]
	var fleet: Node = get_parent().get_node_or_null("VehicleManager")
	if fleet:
		for info: Dictionary in fleet.get("_active").values():
			var node: Node3D = info.get("node")
			if node == null or not is_instance_valid(node) or float(info.get("speed", 0.0)) >= 0.5:
				continue
			for j in range(3):
				var centre: Vector3 = Net.center(j, true)
				var at: Vector3 = node.global_position
				if Vector2(at.x - centre.x, at.z - centre.z).length() < 140.0:
					counts[j] += 1
	var names: Array = ["J0  Achimota", "J1  Asylum Down", "J2  Nima / Tesano"]
	_text(parent, "LIVE TRAFFIC  ·  N6 CORRIDOR", Vector3(0, size.y * 0.36, 0.03), size.x * 0.8, 0.5, Color("f59a50"), false)
	for j in range(3):
		var y: float = size.y * 0.13 - j * 0.95
		_text(parent, names[j], Vector3(-size.x * 0.17, y, 0.03), size.x * 0.48, 0.55, Color("f4f1e6"), false)
		var waiting: String = "flowing" if counts[j] == 0 else "%d waiting" % counts[j]
		var tone: Color = Color("8dffb0") if counts[j] < 6 else (Color("ffd166") if counts[j] < 15 else Color("ff7a5c"))
		_text(parent, waiting, Vector3(size.x * 0.3, y, 0.03), size.x * 0.3, 0.55, tone, false)
	_text(parent, "TrafIQ adaptive signals  ·  Valiborn Tech", Vector3(0, -size.y * 0.4, 0.03), size.x * 0.7, 0.32, Color("9fb4c4"), false)

func _copy(parent: Node3D, ad: Dictionary, panel: Vector2, depth: float, shaded: bool) -> void:
	## Brand, headline and footer in the left two-thirds of a face.
	var cx: float = -panel.x * 0.17
	var width: float = panel.x * 0.58
	var brand := _text(parent, ad.brand, Vector3(cx, panel.y * 0.33, depth), width, panel.y * 0.13, ad.brand_ink, shaded)
	var headline := _text(parent, ad.headline, Vector3(cx, panel.y * 0.02, depth), width, panel.y * (0.4 if "\n" in ad.headline else 0.24), ad.ink, shaded)
	var footer := _text(parent, ad.footer, Vector3(cx, -panel.y * 0.36, depth), width, panel.y * 0.075, ad.ink.darkened(0.08), shaded)
	if shaded:
		_lettering.append_array([brand, headline, footer])

func _collider(root: Node3D, shapes: Array) -> void:
	## Solid volumes so the drone and the walking camera cannot pass through.
	var body := StaticBody3D.new()
	body.name = "BillboardCollision"
	root.add_child(body)
	for spec in shapes:
		var shape := CollisionShape3D.new()
		var box := BoxShape3D.new()
		box.size = spec[1]
		shape.shape = box
		shape.position = spec[0]
		if spec.size() > 2:
			shape.rotation.y = float(spec[2])
		body.add_child(shape)

# ── Artwork ──────────────────────────────────────────────────────────────────

## Painted artwork for an advert: background, a motif on the right third and,
## for screens, a fine LED pixel grid. Cached per advert and size.
static func art(index: int, size: Vector2i, screen: bool) -> ImageTexture:
	var key := "%d:%s:%s" % [index, size, screen]
	if _art_cache.has(key):
		return _art_cache[key]
	var ad: Dictionary = ADS[index] if index >= 0 else LIVE_AD
	var w: int = size.x
	var h: int = size.y
	var img := Image.create(w, h, false, Image.FORMAT_RGBA8)
	var bg: Color = ad.bg
	for y in range(h):
		img.fill_rect(Rect2i(0, y, w, 1), bg.lightened(0.09 * (1.0 - float(y) / h)))
	var accent: Color = ad.accent
	var accent2: Color = ad.accent2
	match str(ad.motif):
		"swoosh":
			_band(img, int(w * 0.62), 0.55, int(w * 0.09), accent)
			_band(img, int(w * 0.75), 0.55, int(w * 0.035), accent2)
			for gx in range(6):
				for gy in range(4):
					if (gx * 3 + gy) % 4 != 0:
						img.fill_rect(Rect2i(int(w * 0.82) + gx * int(w * 0.028), int(h * 0.18) + gy * int(h * 0.12), int(h * 0.035), int(h * 0.035)), accent2.lightened(0.2))
		"roundel":
			_disc(img, Vector2(w * 0.81, h * 0.5), h * 0.38, accent)
			_disc(img, Vector2(w * 0.81, h * 0.5), h * 0.29, bg)
			_heart(img, Vector2(w * 0.81, h * 0.5), h * 0.22, accent)
			img.fill_rect(Rect2i(0, int(h * 0.9), w, int(h * 0.04)), accent2)
			for k in range(10):
				img.fill_rect(Rect2i(k * int(w * 0.1) + int(w * 0.02), int(h * 0.915), int(w * 0.05), int(h * 0.012)), accent)
		"kente":
			var colours: Array[Color] = [Color("e3b23c"), accent2, accent, Color("16181a")]
			var block: int = maxi(8, int(w * 0.035))
			for band_y in [0, int(h * 0.88)]:
				for k in range(w / block + 1):
					img.fill_rect(Rect2i(k * block, band_y, block, int(h * 0.12)), colours[k % 4])
					img.fill_rect(Rect2i(k * block + block / 3, band_y + int(h * 0.03), block / 3, int(h * 0.06)), colours[(k + 2) % 4])
			for gx in range(5):
				for gy in range(5):
					img.fill_rect(Rect2i(int(w * 0.73) + gx * int(w * 0.045), int(h * 0.2) + gy * int(h * 0.12), int(w * 0.04), int(h * 0.1)), colours[(gx + gy) % 4])
		"waves":
			for k in range(6):
				var r: float = h * (0.14 + k * 0.1)
				_ring(img, Vector2(w * 0.87, h * 0.82), r, r + h * 0.04, accent if k % 2 == 0 else accent2)
			_disc(img, Vector2(w * 0.87, h * 0.82), h * 0.07, accent2)
		"coins":
			for k in range(3):
				var c := Vector2(w * (0.7 + k * 0.045), h * (0.62 - k * 0.12))
				_disc(img, c, h * 0.17, accent.darkened(0.25))
				_disc(img, c, h * 0.14, accent)
			img.fill_rect(Rect2i(int(w * 0.82), int(h * 0.14), int(w * 0.12), int(h * 0.74)), Color("1b1b1d"))
			img.fill_rect(Rect2i(int(w * 0.83), int(h * 0.2), int(w * 0.1), int(h * 0.58)), accent2)
			img.fill_rect(Rect2i(int(w * 0.845), int(h * 0.3), int(w * 0.07), int(h * 0.08)), bg)
		"signal":
			img.fill_rect(Rect2i(int(w * 0.78), int(h * 0.08), int(w * 0.13), int(h * 0.76)), accent)
			var lamps: Array[Color] = [accent2.lightened(0.25), Color("4a3a12"), Color("123a1f")]
			for k in range(3):
				_disc(img, Vector2(w * 0.845, h * (0.21 + k * 0.25)), h * 0.1, lamps[k])
			for k in range(w / 30 + 2):
				_band(img, k * 30 - 10, 1.0, 14, accent, int(h * 0.88), h)
		"live":
			img.fill_rect(Rect2i(0, 0, w, int(h * 0.2)), accent2)
			for k in range(1, 4):
				img.fill_rect(Rect2i(int(w * 0.06), int(h * (0.25 + k * 0.17)), int(w * 0.88), 2), Color(1, 1, 1, 0.12))
	if screen:
		# The fine dark grid between LED pixels.
		var grid := Image.create(w, h, false, Image.FORMAT_RGBA8)
		grid.fill(Color(0, 0, 0, 0))
		for x in range(0, w, 3):
			grid.fill_rect(Rect2i(x, 0, 1, h), Color(0, 0, 0, 0.32))
		for y in range(0, h, 3):
			grid.fill_rect(Rect2i(0, y, w, 1), Color(0, 0, 0, 0.32))
		img.blend_rect(grid, Rect2i(0, 0, w, h), Vector2i.ZERO)
	img.generate_mipmaps()
	var texture := ImageTexture.create_from_image(img)
	_art_cache[key] = texture
	return texture

static func _disc(img: Image, c: Vector2, r: float, color: Color) -> void:
	for y in range(int(c.y - r), int(c.y + r) + 1):
		var dy: float = y - c.y
		if absf(dy) > r:
			continue
		var half: float = sqrt(r * r - dy * dy)
		img.fill_rect(Rect2i(int(c.x - half), y, int(half * 2.0), 1).intersection(Rect2i(0, 0, img.get_width(), img.get_height())), color)

static func _ring(img: Image, c: Vector2, r0: float, r1: float, color: Color) -> void:
	for y in range(int(c.y - r1), int(c.y + r1) + 1):
		var dy: float = y - c.y
		if absf(dy) > r1:
			continue
		var outer: float = sqrt(r1 * r1 - dy * dy)
		var inner: float = sqrt(maxf(r0 * r0 - dy * dy, 0.0))
		var bounds := Rect2i(0, 0, img.get_width(), img.get_height())
		img.fill_rect(Rect2i(int(c.x - outer), y, int(outer - inner), 1).intersection(bounds), color)
		img.fill_rect(Rect2i(int(c.x + inner), y, int(outer - inner), 1).intersection(bounds), color)

static func _band(img: Image, x0: int, slope: float, width: int, color: Color, top: int = 0, bottom: int = -1) -> void:
	## A slanted stripe: one pixel row at a time, leaning right as it rises.
	var h: int = img.get_height() if bottom < 0 else bottom
	var bounds := Rect2i(0, 0, img.get_width(), img.get_height())
	for y in range(top, h):
		var x: int = x0 + int(slope * (h - y))
		img.fill_rect(Rect2i(x, y, width, 1).intersection(bounds), color)

static func _heart(img: Image, c: Vector2, size: float, color: Color) -> void:
	## A plain Sankofa heart: two lobes and a point.
	for side in [-1.0, 1.0]:
		_disc(img, c + Vector2(side * size * 0.45, -size * 0.2), size * 0.52, color)
	for k in range(int(size * 1.05)):
		var y: float = c.y + k
		var half: float = size * 0.97 * (1.0 - float(k) / (size * 1.05))
		img.fill_rect(Rect2i(int(c.x - half), int(y), int(half * 2.0), 1), color)

# ── Text and signs ───────────────────────────────────────────────────────────

static func _font() -> Font:
	if _bold == null:
		_bold = SystemFont.new()
		_bold.font_names = PackedStringArray(["Avenir Next", "Helvetica Neue", "Arial", "DejaVu Sans"])
		_bold.font_weight = 700
	return _bold

func _text(parent: Node3D, text: String, at: Vector3, width: float, height: float, color: Color, shaded: bool) -> Label3D:
	var font: Font = _font()
	var lines: PackedStringArray = text.split("\n")
	var widest: float = 1.0
	for line in lines:
		widest = maxf(widest, font.get_string_size(line, HORIZONTAL_ALIGNMENT_LEFT, -1, 96).x)
	var label := Label3D.new()
	label.text = text
	label.font = font
	label.font_size = 96
	label.outline_size = 0
	label.line_spacing = -6.0
	label.pixel_size = minf(width / widest, height / (font.get_height(96) * lines.size()))
	label.position = at
	label.modulate = color
	label.shaded = shaded
	label.double_sided = false
	label.alpha_cut = Label3D.ALPHA_CUT_OPAQUE_PREPASS
	label.visibility_range_end = 520.0
	label.name = "Lettering"
	parent.add_child(label)
	return label

func _wayfinding(at: Vector3, yaw: float, street: String, through: String) -> void:
	var root := Node3D.new()
	root.position = at
	root.rotation.y = yaw
	root.name = "DirectionSign_%d" % _direction_count
	_direction_count += 1
	add_child(root)
	var steel := G.solid(Color("8b9388"), 0.7, 0.4)
	var green := G.solid(Color("214b3f"), 0.1, 0.7)
	var white := G.solid(Color("e4e2cf"), 0.15, 0.64)
	G.segment(root, Vector3(0, 0, 0), Vector3(0, 2.72, 0), 0.043, steel, "Signpost")
	G.rounded_box(root, Vector3(0, 2.17, 0.025), Vector3(2.15, 0.89, 0.07), 0.065, white, "ReflectiveBorder")
	G.rounded_box(root, Vector3(0, 2.17, 0.068), Vector3(2.08, 0.82, 0.025), 0.05, green, "DirectionPanel")
	G.label(root, "←", Vector3(-0.78, 2.37, 0.088), 0.32, 0.25, Color("efefdb"))
	G.label(root, street, Vector3(0.16, 2.37, 0.088), 1.43, 0.19, Color("efefdb"))
	G.label(root, "↑", Vector3(-0.78, 1.99, 0.088), 0.27, 0.27, Color("efefdb"))
	G.label(root, through, Vector3(0.16, 1.99, 0.088), 1.43, 0.19, Color("efefdb"))
	G.box(root, Vector3(0, 2.18, 0.09), Vector3(1.9, 0.009, 0.005), white)
	# Street-name blade sits above, physically attached rather than floating over lanes.
	G.rounded_box(root, Vector3(0, 2.83, 0), Vector3(1.6, 0.22, 0.05), 0.025, green, "StreetBlade")
	G.label(root, "ACHIMOTA · ACCRA", Vector3(0, 2.83, 0.032), 1.46, 0.12, Color("efefdb"))
	for y in [1.92, 2.45, 2.82]:
		G.segment(root, Vector3(-0.09, y, -0.035), Vector3(0.09, y, -0.035), 0.015, steel, "RearClamp")

func _time_changed(hour: float) -> void:
	## Floodlights and a faint print glow from dusk; lettering reads as lit at night.
	var strength: float = smoothstep(17.3, 19.0, hour) if hour >= 12.0 else 1.0 - smoothstep(5.7, 7.0, hour)
	for material in _print_materials:
		material.emission_energy_multiplier = strength * 0.45
	for light in _floodlights:
		light.light_energy = strength * 1.3
	for label in _lettering:
		label.shaded = strength < 0.5
