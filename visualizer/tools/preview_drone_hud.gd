extends SceneTree
## Captures the drone HUD in flight, with the last recorded traffic packet.
## -- corridor|single /abs/out_dir name=px,py,pz@yaw_deg,pitch_deg[@help|jump|pause] ...
## yaw 180 faces north, 0 south, 90 east (the scene's X is mirrored). Flags:
## help toggles the controls card, jump presses J, pause frees the cursor.
func _initialize() -> void:
	call_deferred("_capture")

func _capture() -> void:
	var args := OS.get_cmdline_user_args()
	if args.size() < 3 or DisplayServer.get_name() == "headless":
		push_error("Use a rendering display: corridor|single /abs/out_dir name=px,py,pz@yaw,pitch ...")
		quit(1)
		return
	var corridor: bool = args[0] == "corridor"
	args = args.slice(1)
	var scene: Node3D = load("res://scenes/CorridorMain.tscn" if corridor else "res://scenes/Main.tscn").instantiate()
	scene.get_node("WebSocketClient").auto_connect = false
	root.add_child(scene)
	current_scene = scene
	root.size = Vector2i(1440, 900)
	root.gui_disable_input = true
	_disable_input(scene)
	scene.set_process(false)
	scene.get_node("TimeOfDayManager").set_time(13.0)
	await process_frame
	var replay_path := "/private/tmp/crossing-replay-%s.json" % ("corridor" if corridor else "single")
	if FileAccess.file_exists(replay_path):
		var replay: Array = JSON.parse_string(FileAccess.get_file_as_string(replay_path))
		scene.get_node("VehicleManager").update_vehicles(replay[-1])
	var drone: CharacterBody3D = scene.get_node("DroneController")
	drone.activate()
	drone.set_process_input(false)
	drone.set_physics_process(false)
	for i in range(1, args.size()):
		var spec: String = args[i]
		var view_name: String = spec.get_slice("=", 0)
		var body: String = spec.get_slice("=", 1)
		var p := body.get_slice("@", 0).split(",")
		var angles := body.get_slice("@", 1).split(",")
		drone.global_position = Vector3(float(p[0]), float(p[1]), float(p[2]))
		drone.set("_yaw", deg_to_rad(float(angles[0])))
		drone.set("_pitch", deg_to_rad(float(angles[1])))
		drone.call("_snap_camera")
		var flags: String = body.get_slice("@", 2) if body.get_slice_count("@") > 2 else ""
		drone.set_cursor_released(false)
		drone.set("_focus_lost", false)
		if "help" in flags:
			drone.get("_hud").toggle_help()
		if "jump" in flags:
			drone.next_junction()
		if "pause" in flags:
			drone.set_cursor_released(true)
		for f in range(50):
			if not "pause" in flags:
				drone.set_cursor_released(false)
				drone.set("_focus_lost", false)
			drone._process(1.0 / 60.0)
			await process_frame
		await RenderingServer.frame_post_draw
		root.get_texture().get_image().save_png(args[0].path_join(view_name + ".png"))
		print("HUD CAPTURE ", view_name, " ", drone.telemetry())
	drone.deactivate()
	scene.queue_free()
	await process_frame
	quit()

func _disable_input(node: Node) -> void:
	node.set_process_input(false)
	node.set_process_unhandled_input(false)
	node.set_process_unhandled_key_input(false)
	for child in node.get_children():
		_disable_input(child)
