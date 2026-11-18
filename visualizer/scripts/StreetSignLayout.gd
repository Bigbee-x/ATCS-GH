extends RefCounted
## Billboard sites, shared by the sign builder and the street builder so the
## advertising has reserved land before shops, trees and infill are placed.
## Kinds:
##   "unipole"  back-to-back 12 × 4 m faces on one column; faces on local ±Z
##   "vee"      two 12 × 4 m faces splayed toward the road on local −X, so each
##              reads to one direction of traffic
##   "led"      a 10 × 5.6 m digital screen on two legs; face on local +Z
## `ads` index BillboardBuilder.ADS (−1 is the live traffic slide).
const PANEL := Vector2(12.0, 4.0)
const SPLAY := 0.32

static func billboards(corridor: bool) -> Array[Dictionary]:
	if corridor:
		return [
			# South gateway, west side, in open bush before the town.
			{"kind": "vee", "position": Vector3(19, 0, -255), "yaw": 0.0, "ads": [0, 5], "bottom": 8.5},
			# J0–J1, east side, between the side streets at z 90 and z 210.
			{"kind": "unipole", "position": Vector3(-19, 0, 130), "yaw": 0.0, "ads": [3, 1]},
			# Digital screen on J1's south-west corner, turned to the junction.
			{"kind": "led", "position": Vector3(24, 0, 277), "yaw": -PI * 0.25, "ads": [0, 5, 1, -1, 3, 4, 2]},
			# Ring Road (J1 west arm), north side, read by cross-street traffic.
			{"kind": "unipole", "position": Vector3(140, 0, 319), "yaw": PI * 0.5, "ads": [4, 2]},
			# J1–J2, west side.
			{"kind": "unipole", "position": Vector3(19, 0, 545), "yaw": 0.0, "ads": [2, 0]},
			# North gateway, east side, short of the trotro station at z 927.
			{"kind": "vee", "position": Vector3(-19, 0, 870), "yaw": PI, "ads": [1, 3], "bottom": 8.5}]
	return [
		{"kind": "unipole", "position": Vector3(16, 0, 110), "yaw": 0.0, "ads": [0, 1], "bottom": 10.0},
		{"kind": "unipole", "position": Vector3(-16, 0, -110), "yaw": 0.0, "ads": [5, 2], "bottom": 10.0}]

## Ground the structure needs, as a world rectangle: its faces, catwalks and
## column, with a margin. Nothing else may be built on it.
static func plot(spec: Dictionary) -> Rect2:
	var corners: Array[Vector3] = []
	match str(spec.get("kind", "unipole")):
		"vee":
			var reach: float = PANEL.x * cos(SPLAY) * 0.5
			var spread: float = PANEL.x * sin(SPLAY)
			corners = [Vector3(-reach - 1.0, 0, -spread - 1.6), Vector3(reach + 1.0, 0, -spread - 1.6),
				Vector3(reach + 1.0, 0, spread + 1.6), Vector3(-reach - 1.0, 0, spread + 1.6)]
		"led":
			corners = [Vector3(-5.6, 0, -1.4), Vector3(5.6, 0, -1.4), Vector3(5.6, 0, 1.6), Vector3(-5.6, 0, 1.6)]
		_:
			corners = [Vector3(-PANEL.x * 0.5 - 0.6, 0, -2.0), Vector3(PANEL.x * 0.5 + 0.6, 0, -2.0),
				Vector3(PANEL.x * 0.5 + 0.6, 0, 2.0), Vector3(-PANEL.x * 0.5 - 0.6, 0, 2.0)]
	var basis := Basis(Vector3.UP, float(spec.get("yaw", 0.0)))
	var at: Vector3 = spec["position"]
	var low := Vector2(INF, INF)
	var high := Vector2(-INF, -INF)
	for corner in corners:
		var p: Vector3 = at + basis * corner
		low = low.min(Vector2(p.x, p.z))
		high = high.max(Vector2(p.x, p.z))
	return Rect2(low, high - low).grow(0.8)

## True where a tree or other tall planting would hide a billboard face from
## the traffic that reads it: the band in front of each face, out to 45 m.
static func blocks_view(at: Vector3, corridor: bool) -> bool:
	for spec in billboards(corridor):
		var local: Vector3 = Basis(Vector3.UP, float(spec.get("yaw", 0.0))).inverse() * (at - spec["position"])
		match str(spec.get("kind", "unipole")):
			"led":
				if absf(local.x) < 7.5 and local.z > -1.0 and local.z < 45.0:
					return true
			"vee":
				if local.x < 8.0 and local.x > -10.0 and absf(local.z) < 45.0:
					return true
			_:
				if absf(local.x) < 9.0 and absf(local.z) < 45.0:
					return true
	return false

static func frontage_conflict(center: Vector3, corridor: bool) -> bool:
	# Conservative footprint includes the largest shop's canopy and roof overhang.
	var footprint := Rect2(center.x - 3.6, center.z - 3.6, 7.2, 7.2)
	for spec in billboards(corridor):
		if footprint.intersects(plot(spec)):
			return true
	return false
