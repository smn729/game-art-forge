extends Node2D
## RigDriver — drives 2D part sprites from a Skeleton2D bone hierarchy.
##
## Why this exists: Godot 4.8's Sprite2D has no `bone_path` property and a
## sprite parented under a Bone2D inherits the whole bone chain, which
## misplaces it. So parts stay under `Parts/` at canvas coordinates and this
## script re-projects them every frame from the bone world transforms.
##
## Bind once (rest pose), then each frame:
##   sprite.global_transform = bone.global_transform * rest_offset
## where rest_offset is captured at bind time, so the rest pose is exact.

@export var skeleton_path: NodePath = ^"Skeleton2D"
@export var parts_path: NodePath = ^"Parts"

var _skeleton: Skeleton2D
var _bindings: Array[Dictionary] = []


func _ready() -> void:
	_skeleton = get_node_or_null(skeleton_path) as Skeleton2D
	if _skeleton == null:
		push_error("RigDriver: Skeleton2D not found at %s" % skeleton_path)
		return
	var names: Array[String] = []
	var st: Array[Node] = []
	st.append_array(_skeleton.get_children())
	while not st.is_empty():
		var nd: Node = st.pop_back()
		names.append(String(nd.name))
		st.append_array(nd.get_children())
	print("RIGDRIVER bone names: ", names)

	var parts := get_node_or_null(parts_path)
	if parts == null:
		push_error("RigDriver: Parts not found at %s" % parts_path)
		return
	for child in parts.get_children():
		var sprite := child as Sprite2D
		if sprite == null:
			continue
		if not sprite.has_meta("rig_bone"):
			continue
		var bone_name := String(sprite.get_meta("rig_bone"))
		if bone_name.is_empty():
			continue
		var bone := _find_bone(bone_name)
		if bone == null:
			push_warning("RigDriver: bone %s missing for part %s" % [bone_name, sprite.name])
			continue
		# rest offset: sprite transform expressed in the bone's local space
		var rest := bone.global_transform.affine_inverse() * sprite.global_transform
		_bindings.append({"sprite": sprite, "bone": bone, "rest": rest})
	print("RIGDRIVER bound ", _bindings.size(), " parts")
	if OS.get_environment("RIG_SELFTEST") == "1":
		_selftest()


func _find_bone(name: String) -> Bone2D:
	# bones are nested (Bone2D under Bone2D under Skeleton2D): walk recursively
	var stack: Array[Node] = []
	stack.append_array(_skeleton.get_children())
	while not stack.is_empty():
		var node: Node = stack.pop_back()
		var bone := node as Bone2D
		if bone != null and String(bone.name) == name:
			return bone
		stack.append_array(node.get_children())
	return null


func _process(_delta: float) -> void:
	for b in _bindings:
		var bone: Bone2D = b["bone"]
		var sprite: Sprite2D = b["sprite"]
		sprite.global_transform = bone.global_transform * (b["rest"] as Transform2D)


func _selftest() -> void:
	await get_tree().process_frame
	await get_tree().process_frame
	_snap("/tmp/rigproj/pose_rest.png")
	var thigh := _find_bone("thigh_l")
	var shin := _find_bone("shin_l")
	var arm := _find_bone("arm_upper_l")
	if thigh: thigh.rotation = deg_to_rad(-25)
	if shin: shin.rotation = deg_to_rad(20)
	if arm: arm.rotation = deg_to_rad(15)
	await get_tree().process_frame
	await get_tree().process_frame
	_snap("/tmp/rigproj/pose_stride.png")
	if thigh: thigh.rotation = 0
	if shin: shin.rotation = 0
	if arm: arm.rotation = 0
	await get_tree().process_frame
	_snap("/tmp/rigproj/pose_rest2.png")
	print("ANIM_CHECK_DONE")
	get_tree().quit(0)


func _snap(path: String) -> void:
	var img: Image = get_viewport().get_texture().get_image()
	img.save_png(path)
	print("SNAP ", path)
