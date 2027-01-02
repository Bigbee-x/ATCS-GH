extends RefCounted
## Metre-scale filling station for the project's own fuel brand, Sankofa.
## (No real retailer is shown.) Sized like an Accra roadside station: a 46 m
## frontage, a 30 m canopy over four pump islands with eight dispensers, a
## mart with an ATM, a car wash and lube bay, an LPG tank in its own fenced
## yard with a refill point and cylinder cage, vent stacks, fill points, a
## tall price pylon, feather flags, uniformed attendants and customers.
##
## Local frame: +Z faces the road, X runs along the frontage, the origin is
## the centre of the plot. Geometry goes through the streetscape kit's
## batches; the canopy deck, columns and buildings carry colliders for the
## drone. Night light comes from the scene's shared glow materials and the
## light positions returned by build().
const M = preload("res://scripts/StreetscapeMaterials.gd")
const G = preload("res://scripts/PropGeometry.gd")
const Fleet = preload("res://scripts/VehicleActor.gd")
const TEAL := Color("1f5a55")
const AMBER := Color("e9a93a")
const CREAM := Color("f4f1e6")
# Illustrative pump prices (GH₵ per litre; LPG per kg), not live market data.
const PRICES: Array = [["SUPER", "14.95"], ["DIESEL", "15.60"], ["LPG", "13.20"]]
static var _bold: SystemFont

var kit: Node3D
var life: RefCounted
var glow: Material
var fascia: Material
var stripe: Material
var _seed: int = 0

func _init(streetscape: Node3D, street_life: RefCounted, materials: Dictionary) -> void:
	kit = streetscape
	life = street_life
	glow = materials.glow
	fascia = materials.fascia
	stripe = materials.stripe

## Builds one station and returns {"plot": Rect2 in world x/z, "lights": Array[Vector3]}.
## `front` is the back of the footway at the middle of the frontage and
## `facing` points at the road. `driveways` are [from, to] ranges along local
## X; `keep_clear` lists local X positions of lamp columns and poles already
## standing in the front strip, which the pylon and flags avoid. `full` adds
## the car wash and lube bay; a compact station has a tyre shed instead.
func build(front: Vector3, facing: Vector3, length: float, depth: float, driveways: Array,
		keep_clear: Array, branch: String, full: bool) -> Dictionary:
	_seed = int(absf(front.x * 7.0 + front.z * 3.0))
	var centre: Vector3 = front - facing * depth * 0.5
	var f: Transform3D = kit._frame(centre, facing)
	var hl: float = length * 0.5
	var hd: float = depth * 0.5
	# Which way the near-side traffic runs (right-hand traffic) along local X:
	# its first driveway is the entry.
	var flow: Vector3 = Basis(Vector3.UP, -PI * 0.5) * facing
	var along: float = signf(flow.dot(f.basis.x))
	var ordered: Array = driveways.duplicate()
	ordered.sort_custom(func(a, b): return a[0] < b[0])
	var entry: Array = ordered[0] if along > 0.0 else ordered[-1]
	var exit: Array = ordered[-1] if along > 0.0 else ordered[0]

	_forecourt(f, hl, hd, ordered, entry, exit)
	var canopy: Dictionary = _canopy(f, hl, hd, branch)
	_mart(f, hl, hd)
	if full:
		_service_bays(f, hl, hd)
	else:
		_tyre_shed(f, hl, hd)
	_lpg_yard(f, hl, hd)
	_boundary(f, hl, hd)
	_utilities(f, hl, hd, canopy)
	# The pylon stands on the planter just inside the entry, clear of lamps.
	var inner: float = float(entry[1]) + 1.8 if along > 0.0 else float(entry[0]) - 1.8
	var pylon_x: float = _front_spot(inner, hl, ordered, keep_clear)
	_price_pylon(f, Vector3(pylon_x, 0, hd - 0.7), branch)
	_flags(f, hl, hd, ordered, keep_clear, pylon_x)
	_customers(f, canopy, along, hd, full)
	kit._building_count += 1
	var corners: Array[Vector3] = [f * Vector3(-hl, 0, -hd), f * Vector3(hl, 0, -hd), f * Vector3(hl, 0, hd), f * Vector3(-hl, 0, hd)]
	var low := Vector2(INF, INF)
	var high := Vector2(-INF, -INF)
	for corner in corners:
		low = low.min(Vector2(corner.x, corner.z))
		high = high.max(Vector2(corner.x, corner.z))
	var lights: Array[Vector3] = [
		f * Vector3(-canopy.width * 0.25, canopy.clear - 0.5, canopy.mid),
		f * Vector3(canopy.width * 0.25, canopy.clear - 0.5, canopy.mid),
		f * Vector3(-hl + 9.5, 3.4, -hd + 12.0)]
	return {"plot": Rect2(low, high - low), "lights": lights}

# ── Forecourt ────────────────────────────────────────────────────────────────

func _forecourt(f: Transform3D, hl: float, hd: float, driveways: Array, entry: Array, exit: Array) -> void:
	var slab := M.surface(9, Color("c6c2b6"))
	kit._box(f, Vector3(0, 0.06, 0), Vector3(hl * 2.0, 0.12, hd * 2.0), slab)
	# Expansion joints every five metres, and oil darkening under the pumps.
	kit._detail = true
	var joint := M.solid(Color("8e8a7f"), 0.0, 0.9)
	for i in range(1, int(hl * 2.0 / 5.0)):
		kit._box(f, Vector3(-hl + i * 5.0, 0.122, 0), Vector3(0.05, 0.004, hd * 2.0 - 0.4), joint)
	for i in range(1, int(hd * 2.0 / 5.0)):
		kit._box(f, Vector3(0, 0.122, -hd + i * 5.0), Vector3(hl * 2.0 - 0.4, 0.004, 0.05), joint)
	kit._detail = false
	# Front edge: kerbed planters between the driveways, crossovers over the
	# footway at each driveway, and the painted way in and way out.
	var kerb := M.surface(2, Color("a8a499"))
	var cursor: float = -hl
	for drive in driveways + [[hl, hl]]:
		var a: float = cursor
		var b: float = float(drive[0])
		if b - a > 0.6:
			kit._box(f, Vector3((a + b) * 0.5, 0.26, hd - 0.6), Vector3(b - a, 0.28, 1.1), kerb)
			kit._box(f, Vector3((a + b) * 0.5, 0.41, hd - 0.6), Vector3(b - a - 0.2, 0.03, 0.9), M.solid(Color("4a3f31"), 0.0, 0.95))
		cursor = float(drive[1])
	for drive in driveways:
		var mid: float = (float(drive[0]) + float(drive[1])) * 0.5
		var width: float = float(drive[1]) - float(drive[0])
		kit._box(f, Vector3(mid, 0.155, hd + 0.8), Vector3(width, 0.03, 1.6), kerb)
		kit._box(f * Transform3D(Basis(Vector3.RIGHT, -0.28), Vector3(mid, 0.1, hd + 1.72)), Vector3.ZERO, Vector3(width, 0.03, 0.42), kerb)
	_arrow(f, Vector3((float(entry[0]) + float(entry[1])) * 0.5, 0.125, hd - 4.0), -1.0, "IN")
	_arrow(f, Vector3((float(exit[0]) + float(exit[1])) * 0.5, 0.125, hd - 4.0), 1.0, "OUT")

func _arrow(f: Transform3D, at: Vector3, direction: float, word: String) -> void:
	## A painted arrow on the slab pointing along local Z, with its word beside it.
	var paint := M.solid(Color("f2efe4"), 0.0, 0.7)
	kit._detail = true
	kit._box(f, at + Vector3(0, 0, direction * -0.2), Vector3(0.35, 0.004, 2.2), paint)
	for side in [-1.0, 1.0]:
		var head := f * Transform3D(Basis(Vector3.UP, side * direction * PI * 0.25), at + Vector3(side * 0.35, 0, direction * 1.05))
		kit._box(head, Vector3.ZERO, Vector3(0.3, 0.004, 1.2), paint)
	kit._detail = false
	var label := _text(kit, word, Vector3.ZERO, 1.6, 0.7, Color("f2efe4"), false)
	label.transform = f * Transform3D(Basis(Vector3.RIGHT, -PI * 0.5) * Basis(Vector3.FORWARD, PI if direction > 0.0 else 0.0), at + Vector3(1.4, 0.006, 0))
	label.visibility_range_end = 70.0

# ── Canopy and pumps ─────────────────────────────────────────────────────────

func _canopy(f: Transform3D, hl: float, hd: float, branch: String) -> Dictionary:
	var depth: float = clampf(hd * 2.0 - 18.5, 10.0, 14.0)
	var width: float = minf(hl * 2.0 - 16.0, 30.0)
	var back: float = -hd + 13.5
	var mid: float = back + depth * 0.5
	var clear: float = 5.4
	var white := M.solid(Color("eeece6"), 0.15, 0.4)
	kit._box(f, Vector3(0, clear + 0.62, mid), Vector3(width, 0.44, depth), white, true)
	# Ribbed metal roof deck inside the raised fascia, and the brand painted on
	# it for the view from above: an amber roundel carrying the teal heart.
	var deck: float = clear + 0.88
	kit._box(f, Vector3(0, deck - 0.02, mid), Vector3(width - 0.3, 0.04, depth - 0.3), M.surface(4, Color("a9aeac")))
	var roundel: float = depth * 0.62
	var paint_amber := M.solid(AMBER, 0.1, 0.6)
	var paint_teal := M.solid(TEAL, 0.1, 0.6)
	kit._drum(f, Vector3(0, deck, mid), roundel, 0.02, paint_amber)
	# Heart: two lobes and a point, which faces the road.
	for side in [-1.0, 1.0]:
		kit._drum(f, Vector3(side * roundel * 0.13, deck + 0.01, mid - roundel * 0.07), roundel * 0.34, 0.02, paint_teal)
	kit._box(f * Transform3D(Basis(Vector3.UP, PI * 0.25), Vector3(0, deck + 0.02, mid + roundel * 0.06)), Vector3.ZERO,
		Vector3(roundel * 0.33, 0.02, roundel * 0.33), paint_teal)
	kit._box(f, Vector3(0, clear + 0.25, mid), Vector3(width - 0.2, 0.3, depth - 0.2), white)
	# Soffit: a grid of LED panels, lit with the scene's canopy glow at night.
	var cols: int = int(width / 3.0)
	var rows: int = maxi(2, int(depth / 3.2))
	for i in range(cols):
		for k in range(rows):
			var x: float = -width * 0.5 + (i + 0.5) * width / cols
			var z: float = back + (k + 0.5) * depth / rows
			kit._box(f, Vector3(x, clear + 0.09, z), Vector3(1.4, 0.03, 0.7), glow)
	# Fascia: deep teal band with an amber reveal below and a white cap above.
	var band: float = 1.35
	for side in [-1.0, 1.0]:
		kit._box(f, Vector3(0, clear + 0.68, mid + side * (depth * 0.5 + 0.08)), Vector3(width + 0.34, band, 0.16), fascia)
		kit._box(f, Vector3(side * (width * 0.5 + 0.08), clear + 0.68, mid), Vector3(0.16, band, depth + 0.34), fascia)
		kit._box(f, Vector3(0, clear + 0.06, mid + side * (depth * 0.5 + 0.1)), Vector3(width + 0.36, 0.16, 0.18), stripe)
		kit._box(f, Vector3(side * (width * 0.5 + 0.1), clear + 0.06, mid), Vector3(0.18, 0.16, depth + 0.36), stripe)
		kit._box(f, Vector3(0, clear + 1.38, mid + side * (depth * 0.5 + 0.09)), Vector3(width + 0.36, 0.07, 0.2), white)
		kit._box(f, Vector3(side * (width * 0.5 + 0.09), clear + 1.38, mid), Vector3(0.2, 0.07, depth + 0.36), white)
	_brand(f * Transform3D(Basis.IDENTITY, Vector3(0, clear + 0.68, mid + depth * 0.5 + 0.17)), 11.0, 1.05, "SANKOFA")
	_brand(f * Transform3D(Basis(Vector3.UP, PI), Vector3(0, clear + 0.68, mid - depth * 0.5 - 0.17)), 9.0, 1.0, "SANKOFA")
	for side in [-1.0, 1.0]:
		_brand(f * Transform3D(Basis(Vector3.UP, side * PI * 0.5), Vector3(side * (width * 0.5 + 0.17), clear + 0.68, mid)), 7.0, 0.95, "SANKOFA")
	# Four pump islands in two rows, a column through each, two dispensers apiece.
	var island_x: float = width * 0.25
	var row_gap: float = depth * 0.22
	var rows_z: Array[float] = [mid - row_gap, mid + row_gap]
	for z in rows_z:
		for side in [-1.0, 1.0]:
			_island(f, Vector3(side * island_x, 0.12, z), clear, white)
	return {"width": width, "depth": depth, "back": back, "mid": mid, "clear": clear, "rows": rows_z, "island_x": island_x}

func _island(f: Transform3D, at: Vector3, clear: float, white: Material) -> void:
	var length: float = 7.4
	kit._box(f, at + Vector3(0, 0.11, 0), Vector3(length, 0.22, 1.3), M.surface(2, Color("d9d6cc")))
	kit._detail = true
	for end in [-1.0, 1.0]:
		for k in range(4):
			kit._box(f, at + Vector3(end * (length * 0.5 - 0.08 - k * 0.16), 0.115, 0), Vector3(0.15, 0.225, 1.31),
				M.solid(Color("e3b23c") if k % 2 == 0 else Color("23251f"), 0.1, 0.6))
	kit._detail = false
	for end in [-1.0, 1.0]:
		for lane in [-0.45, 0.45]:
			kit._beam(f, at + Vector3(end * (length * 0.5 + 0.35), 0.0, lane), at + Vector3(end * (length * 0.5 + 0.35), 1.0, lane), 0.16, M.solid(Color("e3b23c"), 0.2, 0.5))
	# Column: teal cladding at the base, amber band, aluminium shaft to the deck.
	kit._box(f, at + Vector3(0, 0.95, 0), Vector3(0.62, 1.5, 0.62), fascia, true)
	kit._box(f, at + Vector3(0, 1.74, 0), Vector3(0.64, 0.08, 0.64), stripe)
	kit._box(f, at + Vector3(0, (1.78 + clear) * 0.5 - 0.06, 0), Vector3(0.46, clear - 1.8, 0.46), M.solid(Color("b9bdb8"), 0.7, 0.3), true)
	for dx in [-2.25, 2.25]:
		_dispenser(f, at + Vector3(dx, 0.22, 0), white)
	# Waste bin, squeegee bucket and a fire extinguisher at the column.
	kit._detail = true
	kit._drum(f, at + Vector3(0.75, 0.22, 0.32), 0.42, 0.75, M.solid(TEAL, 0.2, 0.5))
	kit._drum(f, at + Vector3(-0.75, 0.22, -0.3), 0.3, 0.32, M.solid(Color("1c63a8"), 0.0, 0.5))
	kit._drum(f, at + Vector3(0.2, 0.22, -0.48), 0.18, 0.55, M.solid(Color("c62f25"), 0.2, 0.4))
	kit._detail = false

func _dispenser(f: Transform3D, base: Vector3, white: Material) -> void:
	## Double-sided multi-product dispenser: plinth, white cabinet, teal head
	## with the lit price display, three coloured nozzles and hoses a side.
	var steel := M.solid(Color("5b615f"), 0.6, 0.4)
	var hose := M.solid(Color("15181a"), 0.0, 0.6)
	kit._box(f, base + Vector3(0, 0.06, 0), Vector3(1.4, 0.12, 0.7), steel)
	kit._box(f, base + Vector3(0, 0.95, 0), Vector3(1.25, 1.66, 0.58), white, true)
	kit._box(f, base + Vector3(0, 1.98, 0), Vector3(1.32, 0.42, 0.64), fascia)
	kit._box(f, base + Vector3(0, 1.74, 0), Vector3(1.33, 0.06, 0.65), stripe)
	var nozzles: Array[Color] = [Color("1d2422"), Color("2f7d4f"), Color("d1a12f")]
	kit._detail = true
	for face in [-1.0, 1.0]:
		var fz: float = face * 0.295
		kit._box(f, base + Vector3(0, 1.38, fz), Vector3(0.84, 0.5, 0.012), M.solid(Color("17201f"), 0.4, 0.12))
		kit._box(f, base + Vector3(0, 0.72, fz + face * 0.04), Vector3(0.98, 0.07, 0.08), steel)
		for k in range(3):
			kit._box(f, base + Vector3(-0.32 + k * 0.32, 0.82, fz + face * 0.08), Vector3(0.12, 0.2, 0.09), M.solid(nozzles[k], 0.1, 0.5))
		kit._beam(f, base + Vector3(0.55, 1.7, fz), base + Vector3(0.66, 0.55, fz + face * 0.16), 0.045, hose)
		kit._beam(f, base + Vector3(0.66, 0.55, fz + face * 0.16), base + Vector3(0.32, 0.78, fz + face * 0.12), 0.045, hose)
	kit._detail = false
	for face in [-1.0, 1.0]:
		var screen := Node3D.new()
		screen.name = "PumpDisplay"
		screen.transform = Transform3D(f.basis * Basis(Vector3.UP, 0.0 if face > 0.0 else PI), f * (base + Vector3(0, 1.38, face * 0.303)))
		kit.add_child(screen)
		var digits := G.label(screen, "GH₵ 250.00\n16.72 L", Vector3.ZERO, 0.72, 0.4, Color("8dffb0"), "PumpDigits")
		digits.shaded = false
		digits.visibility_range_end = 40.0

func _brand(at: Transform3D, width: float, height: float, word: String) -> void:
	## Backlit roundel and lettering on a fascia: an amber disc carrying a teal
	## Sankofa heart, then the name, drawn unshaded so it reads lit by day too.
	var root := Node3D.new()
	root.name = "FuelBrand"
	root.transform = at
	kit.add_child(root)
	var badge_x: float = -width * 0.5 + height * 0.55
	G.ellipsoid(root, Vector3(badge_x, 0, 0.02), Vector3(height * 1.05, height * 1.05, 0.05), stripe, "FuelBadge")
	_heart(root, Vector3(badge_x, 0.0, 0.05), height * 0.62)
	var name_tag := _text(root, word, Vector3(height * 0.55, 0.02, 0.04), width - height * 1.6, height * 0.7, CREAM, true)
	name_tag.visibility_range_end = 260.0

func _heart(parent: Node3D, at: Vector3, size: float) -> void:
	## A simplified Sankofa heart (the Adinkra "go back and fetch it" sign):
	## two lobes, a point, and the inward curls drawn as small discs.
	var teal := M.solid(TEAL, 0.1, 0.5)
	for side in [-1.0, 1.0]:
		G.ellipsoid(parent, at + Vector3(side * size * 0.22, size * 0.12, 0), Vector3(size * 0.5, size * 0.46, 0.02), teal, "HeartLobe")
		G.ellipsoid(parent, at + Vector3(side * size * 0.17, size * 0.08, 0.008), Vector3(size * 0.16, size * 0.16, 0.02), stripe, "HeartCurl")
	var point := SurfaceTool.new()
	point.begin(Mesh.PRIMITIVE_TRIANGLES)
	G.triangle(point, Vector3(-size * 0.46, size * 0.04, 0), Vector3(0, -size * 0.5, 0), Vector3(size * 0.46, size * 0.04, 0))
	G.instance(parent, point.commit(), at, teal, "HeartPoint")

# ── Buildings ────────────────────────────────────────────────────────────────

func _mart(f: Transform3D, hl: float, hd: float) -> void:
	## Sankofa Mart: glazed front to the forecourt, teal fascia, flat roof with
	## plant, an ATM on its end wall and a cooler and gas cage by the door.
	var w: float = 15.0
	var d: float = 8.6
	var h: float = 4.6
	var at := Vector3(-hl + 1.4 + w * 0.5, 0.12, -hd + 0.6 + d * 0.5)
	var s: Transform3D = f * Transform3D(Basis.IDENTITY, at)
	kit._record_use("fuel", f * at, f.basis.z, w, d, 1)
	kit._box(s, Vector3(0, h * 0.5, 0), Vector3(w, h, d), M.surface(0, Color("efebe1")), true)
	kit._box(s, Vector3(0, 0.45, 0), Vector3(w + 0.04, 0.9, d + 0.04), M.solid(TEAL.darkened(0.15), 0.1, 0.6))
	for i in range(4):
		var x: float = -w * 0.5 + (i + 0.5) * w / 4.0
		kit._glazed_shop_bay(s, Vector3(x, 1.55, d * 0.5 + 0.05), w / 4.0 - 0.35, 2.7, i == 1)
	kit._box(s, Vector3(0, 3.62, d * 0.5 + 0.12), Vector3(w + 0.3, 1.0, 0.2), fascia)
	kit._box(s, Vector3(0, 3.08, d * 0.5 + 0.13), Vector3(w + 0.3, 0.1, 0.22), stripe)
	_brand(s * Transform3D(Basis.IDENTITY, Vector3(0, 3.66, d * 0.5 + 0.23)), 9.5, 0.82, "SANKOFA MART")
	# Shade over the door and a bench under it.
	kit._box(s, Vector3(0, 3.0, d * 0.5 + 1.0), Vector3(w * 0.6, 0.12, 1.8), M.solid(Color("eeece6"), 0.15, 0.4))
	for x in [-w * 0.28, w * 0.28]:
		kit._beam(s, Vector3(x, 0.0, d * 0.5 + 1.8), Vector3(x, 3.0, d * 0.5 + 1.8), 0.1, M.solid(Color("b9bdb8"), 0.7, 0.3))
	kit._flat_roof(s, w, d, h, M.surface(2, Color("d6d3c8")))
	for x in [-4.0, 2.5]:
		kit._box(s, Vector3(x, h + 0.55, -1.5), Vector3(1.8, 0.9, 1.2), M.solid(Color("cfd2cf"), 0.4, 0.5))
	kit._water_tank(s, Vector3(5.6, h + 0.13, -2.4), 0.9)
	# ATM pod on the end wall facing the forecourt.
	var atm := s * Transform3D(Basis(Vector3.UP, PI * 0.5), Vector3(w * 0.5 + 0.35, 0, 1.6))
	kit._box(atm, Vector3(0, 1.15, 0), Vector3(1.1, 2.3, 0.7), M.solid(Color("7a1d1d"), 0.2, 0.5), true)
	kit._box(atm, Vector3(0, 1.35, 0.36), Vector3(0.5, 0.36, 0.02), kit._cool)
	kit._sign(atm, "ADOM BANK\nATM", Vector3(0, 2.05, 0.37), 1.0, 0.36, Color("7a1d1d"))
	# Chest cooler of soft drinks and the LPG cylinder cage.
	kit._box(s, Vector3(w * 0.36, 0.5, d * 0.5 + 0.7), Vector3(1.3, 0.75, 0.7), M.solid(Color("e9ebe6"), 0.2, 0.4))
	kit._box(s, Vector3(w * 0.36, 0.9, d * 0.5 + 0.7), Vector3(1.32, 0.06, 0.72), M.solid(Color("c62f25"), 0.1, 0.5))
	_cylinder_cage(s, Vector3(-w * 0.36, 0, d * 0.5 + 1.0))

func _cylinder_cage(f: Transform3D, at: Vector3) -> void:
	var steel := M.solid(Color("3d4240"), 0.6, 0.45)
	kit._box(f, at + Vector3(0, 0.05, 0), Vector3(2.4, 0.1, 1.2), M.surface(2, Color("9c978b")))
	kit._detail = true
	for x in [-1.2, 1.2]:
		for z in [-0.6, 0.6]:
			kit._beam(f, at + Vector3(x, 0, z), at + Vector3(x, 1.7, z), 0.05, steel)
	for k in range(13):
		var x: float = -1.2 + k * 0.2
		for z in [-0.6, 0.6]:
			kit._box(f, at + Vector3(x, 0.85, z), Vector3(0.02, 1.6, 0.02), steel)
	kit._box(f, at + Vector3(0, 1.72, 0), Vector3(2.5, 0.05, 1.3), steel)
	var colors: Array[Color] = [Color("2f5f93"), Color("b9bbb6"), Color("f2c318"), Color("2f5f93"), Color("c62f25")]
	for k in range(8):
		var c := at + Vector3(-0.85 + (k % 4) * 0.56, 0.1, -0.25 + (k / 4) * 0.5)
		var gas := M.solid(colors[k % colors.size()], 0.3, 0.45)
		kit._drum(f, c, 0.34, 0.62, gas)
		kit._ball(f, c + Vector3(0, 0.62, 0), Vector3(0.34, 0.24, 0.34), gas)
	kit._detail = false

func _service_bays(f: Transform3D, hl: float, hd: float) -> void:
	## Car wash and quick-lube bays open to the forecourt.
	var w: float = 15.0
	var d: float = 8.6
	var h: float = 4.8
	var at := Vector3(hl - 1.4 - w * 0.5, 0.12, -hd + 0.6 + d * 0.5)
	var s: Transform3D = f * Transform3D(Basis.IDENTITY, at)
	kit._record_use("fuel", f * at, f.basis.z, w, d, 1)
	var wall := M.surface(0, Color("e8e4d8"))
	kit._box(s, Vector3(0, h * 0.5, -d * 0.5 + 0.15), Vector3(w, h, 0.3), wall, true)
	for x in [-w * 0.5 + 0.15, 0.0, w * 0.5 - 0.15]:
		kit._box(s, Vector3(x, h * 0.5, 0), Vector3(0.3, h, d), wall, true)
	kit._box(s, Vector3(0, h + 0.15, 0), Vector3(w + 0.4, 0.3, d + 0.4), M.surface(2, Color("cfccc2")), true)
	kit._box(s, Vector3(0, h - 0.55, d * 0.5 + 0.12), Vector3(w + 0.4, 1.0, 0.2), fascia)
	kit._box(s, Vector3(0, h - 1.08, d * 0.5 + 0.13), Vector3(w + 0.4, 0.08, 0.22), stripe)
	kit._sign(s, "CAR WASH\nWash · Vacuum · Polish", Vector3(-w * 0.25, h - 0.55, d * 0.5 + 0.24), 6.2, 0.8, Color("1c63a8"))
	kit._sign(s, "QUICK LUBE\nOil · Tyres · Batteries", Vector3(w * 0.25, h - 0.55, d * 0.5 + 0.24), 6.2, 0.8, Color("f2c318"))
	# Wet, darker floor in the wash bay; a brush gantry and hose reels.
	kit._box(s, Vector3(-w * 0.25, 0.01, 0.3), Vector3(w * 0.5 - 0.4, 0.02, d - 0.6), M.solid(Color("5b5f5d"), 0.1, 0.25))
	var blue := M.solid(Color("1c63a8"), 0.3, 0.45)
	for x in [-w * 0.5 + 0.9, -0.9]:
		kit._box(s, Vector3(x, 1.6, 0.5), Vector3(0.25, 3.2, 0.25), blue)
	kit._box(s, Vector3(-w * 0.25, 3.2, 0.5), Vector3(w * 0.5 - 1.6, 0.3, 0.3), blue)
	kit._drum(s * Transform3D(Basis(Vector3.RIGHT, PI * 0.5), Vector3(-w * 0.25, 2.6, 0.5)), Vector3.ZERO, 1.0, 1.6, M.solid(Color("2f7fc8"), 0.0, 0.7))
	var wash := Fleet.new()
	wash.configure("car", _seed + 3)
	kit.add_child(wash)
	wash.transform = s * Transform3D(Basis.IDENTITY, Vector3(-w * 0.25, 0.04, 0.6))
	wash.set_metric_dimensions(Vector3(1.8, 1.5, 4.5))
	# Lube bay: drums, a tyre stack and a jack.
	for k in range(4):
		kit._drum(s, Vector3(w * 0.4, 0.0, -d * 0.5 + 0.8 + k * 0.7), 0.6, 0.9, M.solid([Color("2f5f93"), Color("8d3b2f"), Color("2e7352")][k % 3], 0.4, 0.6))
	for k in range(6):
		kit._drum(s, Vector3(w * 0.1 + (k / 3) * 0.75, 0.0 + (k % 3) * 0.22, -d * 0.5 + 1.0), 0.68, 0.2, M.solid(Color("161616"), 0.0, 0.9))
	kit._box(s, Vector3(w * 0.22, 0.35, 0.8), Vector3(0.5, 0.7, 1.4), M.solid(Color("c62f25"), 0.3, 0.5))

func _tyre_shed(f: Transform3D, hl: float, hd: float) -> void:
	## Compact stations: an open vulcanizer shed under a zinc lean-to.
	var w: float = 9.0
	var d: float = 6.0
	var at := Vector3(hl - 1.4 - w * 0.5, 0.12, -hd + 0.6 + d * 0.5)
	var s: Transform3D = f * Transform3D(Basis.IDENTITY, at)
	kit._record_use("fuel", f * at, f.basis.z, w, d, 1)
	kit._box(s, Vector3(0, 1.4, -d * 0.5 + 0.12), Vector3(w, 2.8, 0.24), M.surface(11, Color("a09d94")), true)
	var roof := s * Transform3D(Basis(Vector3.RIGHT, 0.08), Vector3(0, 3.0, 0))
	kit._box(roof, Vector3.ZERO, Vector3(w + 0.4, 0.06, d + 0.4), M.surface(4, Color("a3a8a6")))
	for x in [-w * 0.5 + 0.2, w * 0.5 - 0.2]:
		kit._beam(s, Vector3(x, 0, d * 0.5 - 0.2), Vector3(x, 3.2, d * 0.5 - 0.2), 0.12, M.surface(6, Color("6a5638")))
	kit._sign(s, "VULCANIZER\nTyres · Wheel balancing", Vector3(0, 2.6, d * 0.5 - 0.1), 4.8, 0.7, Color("16181a"))
	for k in range(9):
		kit._drum(s, Vector3(-w * 0.3 + (k / 3) * 0.75, (k % 3) * 0.2, -d * 0.5 + 0.9), 0.68, 0.2, M.solid(Color("161616"), 0.0, 0.9))
	kit._box(s, Vector3(w * 0.25, 0.6, -0.5), Vector3(1.0, 1.2, 0.8), M.solid(Color("c62f25"), 0.3, 0.5))

func _lpg_yard(f: Transform3D, hl: float, hd: float) -> void:
	## Bulk LPG: a white bullet tank on concrete saddles inside a palisade,
	## with warning signs, a pipe to the LPG dispenser and its own island.
	var cx: float = -hl + 1.4 + 15.0 + (hl * 2.0 - 2.8 - 30.0) * 0.5
	var zc: float = -hd + 3.4
	var white := M.solid(Color("f2f2ee"), 0.35, 0.35)
	var steel := M.solid(Color("3d4240"), 0.6, 0.45)
	for x in [-2.0, 2.0]:
		kit._box(f, Vector3(cx + x, 0.55, zc), Vector3(0.6, 1.0, 1.7), M.surface(2, Color("9c978b")), true)
	kit._batch(kit._tube_mesh, white, f * Transform3D(Basis(Vector3.FORWARD, PI * 0.5) * Basis.from_scale(Vector3(2.0, 6.6, 2.0)), Vector3(cx, 1.95, zc)))
	for end in [-1.0, 1.0]:
		kit._ball(f, Vector3(cx + end * 3.3, 1.95, zc), Vector3(1.0, 2.0, 2.0), white)
	kit._box(f, Vector3(cx, 1.95, zc), Vector3(6.6, 2.0, 2.0), white, true)
	kit._detail = true
	kit._box(f, Vector3(cx, 2.4, zc + 1.0), Vector3(4.0, 0.3, 0.01), M.solid(Color("c62f25"), 0.1, 0.5))
	kit._beam(f, Vector3(cx + 1.0, 2.95, zc), Vector3(cx + 1.0, 3.6, zc), 0.12, steel)
	kit._beam(f, Vector3(cx - 1.0, 2.95, zc), Vector3(cx - 1.0, 3.3, zc), 0.08, M.solid(Color("f2c318"), 0.3, 0.5))
	kit._detail = false
	# Palisade: steel pickets all round, a gate to the front.
	var half := Vector2(4.4, 2.6)
	for k in range(int(half.x * 2.0 / 0.22) + 1):
		var x: float = -half.x + k * 0.22
		for z in [-half.y, half.y]:
			if z > 0.0 and absf(x) < 0.9:
				continue
			kit._detail = true
			kit._box(f, Vector3(cx + x, 1.0, zc + z), Vector3(0.04, 2.0, 0.04), steel)
			kit._detail = false
	for k in range(int(half.y * 2.0 / 0.22) + 1):
		var z: float = -half.y + k * 0.22
		for x in [-half.x, half.x]:
			kit._detail = true
			kit._box(f, Vector3(cx + x, 1.0, zc + z), Vector3(0.04, 2.0, 0.04), steel)
			kit._detail = false
	for y in [0.25, 1.85]:
		for z in [-half.y, half.y]:
			kit._box(f, Vector3(cx, y, zc + z), Vector3(half.x * 2.0, 0.06, 0.06), steel)
		for x in [-half.x, half.x]:
			kit._box(f, Vector3(cx + x, y, zc), Vector3(0.06, 0.06, half.y * 2.0), steel)
	var sign_frame := f * Transform3D(Basis.IDENTITY, Vector3(cx, 0, zc + half.y + 0.05))
	kit._sign(sign_frame, "DANGER · LPG\nNo smoking · Switch off phones", Vector3(2.5, 1.5, 0), 2.6, 0.7, Color("c62f25"))
	# LPG refill island in front of the yard.
	var island := Vector3(cx, 0.12, zc + half.y + 2.6)
	kit._box(f, island + Vector3(0, 0.11, 0), Vector3(3.2, 0.22, 1.2), M.surface(2, Color("d9d6cc")))
	kit._box(f, island + Vector3(0, 1.1, 0), Vector3(1.0, 1.75, 0.55), white, true)
	kit._box(f, island + Vector3(0, 2.1, 0), Vector3(1.05, 0.35, 0.6), M.solid(Color("c62f25"), 0.15, 0.5))
	var tag := _text(kit, "LPG", Vector3.ZERO, 0.8, 0.26, CREAM, true)
	tag.transform = f * Transform3D(Basis.IDENTITY, island + Vector3(0, 2.1, 0.31))
	kit._beam(f, Vector3(cx + 1.0, 0.6, zc + 0.6), island + Vector3(0, 0.3, 0), 0.08, steel)

func _boundary(f: Transform3D, hl: float, hd: float) -> void:
	## Painted block wall along the back and sides; palms in kerbed planters.
	var wall := M.surface(0, Color("ece6d6"))
	var coping := M.solid(TEAL, 0.1, 0.6)
	kit._box(f, Vector3(0, 1.1, -hd + 0.15), Vector3(hl * 2.0, 2.2, 0.3), wall, true)
	kit._box(f, Vector3(0, 2.25, -hd + 0.15), Vector3(hl * 2.0 + 0.1, 0.1, 0.4), coping)
	for side in [-1.0, 1.0]:
		var run: float = hd * 2.0 - 3.0
		kit._box(f, Vector3(side * (hl - 0.15), 1.1, -hd + run * 0.5), Vector3(0.3, 2.2, run), wall, true)
		kit._box(f, Vector3(side * (hl - 0.15), 2.25, -hd + run * 0.5), Vector3(0.4, 0.1, run + 0.1), coping)
		var palm := Vector3(side * (hl - 1.6), 0.12, -hd + 12.0)
		kit._box(f, palm + Vector3(0, 0.25, 0), Vector3(1.8, 0.5, 1.8), M.surface(2, Color("a8a499")))
		kit.tree(f * palm, true, 6, 8, 1.1)

func _utilities(f: Transform3D, hl: float, hd: float, canopy: Dictionary) -> void:
	## Vent stacks at the back wall, tank fill points on the slab and an air &
	## water point, all things a real forecourt has and a model usually forgets.
	var steel := M.solid(Color("b9bdb8"), 0.7, 0.35)
	for k in range(3):
		var at := Vector3(hl - 2.2 - k * 0.45, 0.12, -hd + 0.55)
		kit._beam(f, at, at + Vector3(0, 5.6, 0), 0.1, steel)
		kit._drum(f, at + Vector3(0, 5.6, 0), 0.22, 0.18, M.solid(Color("23251f"), 0.2, 0.6))
	var caps: Array[Color] = [Color("2f7d4f"), Color("1d2422"), Color("d1a12f"), Color("c62f25")]
	for k in range(4):
		var at := Vector3(hl - 5.0 + (k % 2) * 1.6, 0.121, canopy.back - 1.6 - (k / 2) * 1.4)
		kit._drum(f, at, 0.75, 0.02, M.solid(Color("4a4f50"), 0.6, 0.4))
		kit._drum(f, at + Vector3(0, 0.02, 0), 0.4, 0.015, M.solid(caps[k], 0.2, 0.5))
	var air := Vector3(-hl + 2.0, 0.12, canopy.back - 0.8)
	kit._box(f, air + Vector3(0, 0.7, 0), Vector3(0.35, 1.4, 0.3), fascia)
	kit._box(f, air + Vector3(0, 1.42, 0), Vector3(0.38, 0.06, 0.33), stripe)
	kit._detail = true
	kit._beam(f, air + Vector3(0.18, 1.0, 0.1), air + Vector3(0.45, 0.2, 0.4), 0.03, M.solid(Color("15181a"), 0.0, 0.6))
	kit._detail = false

func _price_pylon(f: Transform3D, base: Vector3, branch: String) -> void:
	## Eight-metre double-sided totem, read by traffic both ways along the road:
	## the brand, the branch, lit prices and the services on offer.
	var white := M.solid(Color("eeece6"), 0.15, 0.4)
	var dark := M.solid(Color("17201f"), 0.4, 0.12)
	kit._box(f, base + Vector3(0, 0.3, 0), Vector3(0.9, 0.6, 2.9), M.surface(2, Color("a8a499")))
	kit._box(f, base + Vector3(0, 4.2, 0), Vector3(0.55, 7.2, 2.4), fascia, true)
	kit._box(f, base + Vector3(0, 7.86, 0), Vector3(0.6, 0.12, 2.46), white)
	for face in [-1.0, 1.0]:
		var fx: float = face * 0.285
		kit._box(f, base + Vector3(fx, 4.0, 0), Vector3(0.012, 2.7, 2.1), dark)
		kit._box(f, base + Vector3(fx, 5.6, 0), Vector3(0.014, 0.1, 2.1), stripe)
		kit._box(f, base + Vector3(fx, 1.7, 0), Vector3(0.012, 0.9, 2.1), white)
		var panel := Node3D.new()
		panel.name = "PricePylon"
		panel.add_to_group("fuel_pylon")
		panel.transform = Transform3D(f.basis * Basis(Vector3.UP, face * PI * 0.5), f * (base + Vector3(fx + face * 0.01, 0, 0)))
		kit.add_child(panel)
		G.ellipsoid(panel, Vector3(0, 6.85, 0.01), Vector3(1.5, 1.5, 0.04), stripe, "FuelBadge")
		_heart(panel, Vector3(0, 6.85, 0.035), 0.9)
		var title := _text(panel, "SANKOFA", Vector3(0, 6.0, 0.01), 2.0, 0.42, CREAM, true)
		title.visibility_range_end = 260.0
		var where := _text(panel, branch, Vector3(0, 5.75, 0.01), 2.0, 0.17, Color("cfe6e1"), true)
		where.visibility_range_end = 120.0
		for row in range(PRICES.size()):
			var y: float = 4.95 - row * 0.78
			var product := _text(panel, PRICES[row][0], Vector3(-0.52, y, 0.01), 0.9, 0.26, Color("e9e6da"), true)
			var price := _text(panel, PRICES[row][1], Vector3(0.48, y, 0.01), 0.95, 0.5, Color("ffb23a"), true)
			for item in [product, price, title, where]:
				item.shaded = false
			price.visibility_range_end = 220.0
			product.visibility_range_end = 120.0
		var unit := _text(panel, "GH₵ per litre · LPG per kg", Vector3(0, 2.82, 0.01), 1.9, 0.12, Color("b7c8c4"), true)
		unit.shaded = false
		unit.visibility_range_end = 60.0
		var services := _text(panel, "MART · ATM · LPG\nCAR WASH · LUBE", Vector3(0, 1.7, 0.01), 1.9, 0.62, TEAL, true)
		services.visibility_range_end = 90.0

func _flags(f: Transform3D, hl: float, hd: float, driveways: Array, keep_clear: Array, pylon_x: float) -> void:
	## Teal and amber feather flags along the front planters.
	var taken: Array = keep_clear.duplicate()
	taken.append(pylon_x)
	var placed: int = 0
	var x: float = -hl + 1.5
	while x < hl - 1.5 and placed < 4:
		var free: bool = true
		for drive in driveways:
			if x > float(drive[0]) - 0.8 and x < float(drive[1]) + 0.8:
				free = false
		for other in taken:
			if absf(x - float(other)) < 2.2:
				free = false
		if free:
			var at := Vector3(x, 0.42, hd - 0.6)
			kit._beam(f, at, at + Vector3(0, 4.6, 0), 0.05, M.solid(Color("b9bdb8"), 0.6, 0.4))
			var color: Color = TEAL if placed % 2 == 0 else AMBER
			var sail := f * Transform3D(Basis(Vector3.UP, 0.35), at + Vector3(0.45, 3.0, 0))
			kit._box(sail, Vector3.ZERO, Vector3(0.9, 3.0, 0.03), M.solid(color, 0.0, 0.8))
			kit._box(sail, Vector3(0, 1.35, 0), Vector3(0.9, 0.3, 0.035), M.solid(CREAM if color == TEAL else TEAL, 0.0, 0.8))
			taken.append(x)
			placed += 1
			x += 5.0
		else:
			x += 0.8

func _customers(f: Transform3D, canopy: Dictionary, along: float, hd: float, full: bool) -> void:
	## Cars and a trotro at the pumps, and attendants in Sankofa teal.
	var heading: float = -PI * 0.5 * along
	var rows: Array = canopy.rows
	var spots: Array = [
		{"kind": "car", "at": Vector3(-canopy.island_x, 0.13, (rows[0] + rows[1]) * 0.5 - 1.2)},
		{"kind": "trotro" if full else "car", "at": Vector3(canopy.island_x, 0.13, (rows[0] + rows[1]) * 0.5 + 0.9)},
		{"kind": "car", "at": Vector3(canopy.island_x, 0.13, rows[0] - 1.8)},
		{"kind": "car", "at": Vector3(-canopy.island_x, 0.13, rows[1] + 1.9)}]
	var size_of := {"car": Vector3(1.8, 1.5, 4.5), "trotro": preload("res://scripts/CorridorGeometry.gd").vehicle_size("trotro")}
	for i in range(spots.size()):
		var spot: Dictionary = spots[i]
		var vehicle := Fleet.new()
		vehicle.configure(spot.kind, _seed + i * 5)
		kit.add_child(vehicle)
		vehicle.transform = f * Transform3D(Basis(Vector3.UP, heading), spot.at)
		vehicle.set_metric_dimensions(size_of[spot.kind])
		vehicle.name = "FuelCustomer"
	if life == null:
		return
	var uniform: Color = TEAL
	for i in range(3):
		var spot: Vector3 = spots[i].at
		var island_z: float = rows[0] if spot.z < (rows[0] + rows[1]) * 0.5 else rows[1]
		var at := Vector3(spot.x + (1.4 if i % 2 == 0 else -1.4), 0.12, island_z + (0.95 if spot.z > island_z else -0.95))
		life.person(f * at, atan2(f.basis.z.x, f.basis.z.z) + PI * 0.5 * (1.0 if i % 2 == 0 else -1.0), false, 0, true, uniform)
	life.person(f * Vector3(-canopy.width * 0.5 + 1.0, 0.12, canopy.back - 3.2), atan2(f.basis.z.x, f.basis.z.z), false, 1)

# ── Helpers ──────────────────────────────────────────────────────────────────

func _front_spot(x: float, hl: float, driveways: Array, keep_clear: Array) -> float:
	## The nearest place to `x` on the front planters that is off the driveways
	## and at least 2.2 m from every lamp column and pole.
	for k in range(60):
		for sign_value in [1.0, -1.0]:
			var candidate: float = x + sign_value * k * 0.4
			if absf(candidate) > hl - 1.0:
				continue
			var free: bool = true
			for drive in driveways:
				if candidate > float(drive[0]) - 1.0 and candidate < float(drive[1]) + 1.0:
					free = false
			for other in keep_clear:
				if absf(candidate - float(other)) < 2.2:
					free = false
			if free:
				return candidate
	return x

static func _font() -> Font:
	if _bold == null:
		_bold = SystemFont.new()
		_bold.font_names = PackedStringArray(["Avenir Next", "Helvetica Neue", "Arial", "DejaVu Sans"])
		_bold.font_weight = 700
	return _bold

func _text(parent: Node3D, text: String, at: Vector3, width: float, height: float, color: Color, shaded: bool) -> Label3D:
	## Bold lettering fitted inside width × height metres.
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
	label.pixel_size = minf(width / widest, height / (font.get_height(96) * lines.size()))
	label.position = at
	label.modulate = color
	label.shaded = shaded
	label.double_sided = false
	label.alpha_cut = Label3D.ALPHA_CUT_OPAQUE_PREPASS
	label.visibility_range_end = 160.0
	label.name = "Lettering"
	parent.add_child(label)
	return label
