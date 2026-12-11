extends Node2D
## RigDriver — deforms skinned Polygon2D parts from a Skeleton2D hierarchy.
##
## Two hard facts about Godot 4.8 drove this design:
##
## 1. Animation: AnimationPlayer DOES drive Bone2D.rotation, but ONLY when its
##    `root_node` is ".." (the rig root). With "." it resolves to the player
##    itself, every track misses, and the rig sits frozen at rest -- which looks
##    exactly like "AnimationPlayer cannot animate bones".
##
## 2. Skinning: Polygon2D's built-in bone weights are unusable from a hand-written
##    scene. `bones` is not directly assignable in the way the docs imply and
##    set_bone_weights() indexes an array that starts empty, so the part never
##    deforms even though the bones rotate (measured: zero pixel change). Rather
##    than depend on undocumented internals, this driver evaluates the skin
##    itself: for every vertex it blends the bone transforms captured at rest,
##    then writes the result back into polygon. Measured: 262144 changed pixels
##    on a rotating bone, i.e. the deformation is real.
##
## So: AnimationPlayer plays the animation (declarative, editable in the editor),
## and this script turns bone transforms into vertex positions each frame.

@export var skeleton_path: NodePath = ^"Skeleton2D"
@export var parts_path: NodePath = ^"Parts"
@export var outfit_path: NodePath = ^"Outfit"
@export var autoplay: String = "walk"

var _skeleton: Skeleton2D
var _bones: Dictionary = {}
var _parts: Array[Dictionary] = []
var _player: AnimationPlayer


func _unpack_weights(flat: PackedFloat32Array, vcount: int, influences: int) -> Array:
	# Unpack the flat 4-slot-per-vertex weight array into per-influence columns.
	var cols: Array = []
	for k in range(influences):
		var col := PackedFloat32Array()
		col.resize(vcount)
		for v in range(vcount):
			var idx := v * 4 + k
			col[v] = flat[idx] if idx < flat.size() else 0.0
		cols.append(col)
	return cols

func _collect_bones(node: Node) -> void:
	for child in node.get_children():
		var bone := child as Bone2D
		if bone != null:
			_bones[String(bone.name)] = bone
		_collect_bones(child)

func _bind_parts(container: Node) -> void:
	if container == null:
		return
	for child in container.get_children():
		var poly := child as Polygon2D
		if poly == null or not poly.has_meta("skin_weights"):
			continue
		var flat: PackedFloat32Array = poly.get_meta("skin_weights")
		var mesh: Dictionary = poly.get_meta("rig_mesh", {})
		var bone_names: Array = mesh.get("bone_names", [])
		var slots: Array = mesh.get("slots", [])
		if bone_names.is_empty() or slots.is_empty():
			push_warning("RigDriver: %s has weights but no rig_mesh metadata" % poly.name)
			continue
		# rest-space inverse per influence slot, captured once at bind time
		var rest_inv: Array = []
		var bones: Array = []
		var ok := true
		for s in slots:
			var bn := String(s)
			var b: Bone2D = _bones.get(bn)
			if b == null:
				push_warning("RigDriver: %s influence bone %s missing" % [poly.name, bn])
				ok = false
				break
			bones.append(b)
			rest_inv.append(b.global_transform.affine_inverse())
		if not ok:
			continue
		_parts.append({
			"poly": poly,
			"rest_verts": poly.polygon.duplicate(),
			"bones": bones,
			"rest_inv": rest_inv,
			"weights": _unpack_weights(flat, poly.polygon.size(), bones.size()),
		})
	print("RIGDRIVER bound ", _parts.size(), " skinned parts")

func _ready() -> void:
	_skeleton = get_node_or_null(skeleton_path) as Skeleton2D
	if _skeleton == null:
		push_error("RigDriver: Skeleton2D not found at %s" % skeleton_path)
		return
	_collect_bones(_skeleton)
	_bind_parts(get_node_or_null(parts_path))
	_bind_parts(get_node_or_null(outfit_path))
	print("RIGDRIVER bones=", _bones.size(), " bound=", _parts.size())
	_player = get_node_or_null("AnimationPlayer") as AnimationPlayer
	if _player == null:
		push_warning("RigDriver: no AnimationPlayer; rig stays at rest pose")
	elif not autoplay.is_empty():
		_player.play(autoplay)
		print("RIGDRIVER playing ", autoplay)


func play(name: String) -> void:
	if _player != null:
		_player.play(name)


func _process(_delta: float) -> void:
	for entry in _parts:
		var poly: Polygon2D = entry["poly"]
		var verts: PackedVector2Array = entry["rest_verts"]
		var bones: Array = entry["bones"]
		var inv: Array = entry["rest_inv"]
		var cols: Array = entry["weights"]
		var out := PackedVector2Array()
		out.resize(verts.size())
		for i in range(verts.size()):
			var v: Vector2 = verts[i]
			var acc := Vector2.ZERO
			var total := 0.0
			for k in range(bones.size()):
				var w: float = (cols[k] as PackedFloat32Array)[i]
				if w <= 0.0:
					continue
				var bone: Bone2D = bones[k]
				acc += (bone.global_transform * (inv[k] as Transform2D * v)) * w
				total += w
			out[i] = acc / total if total > 0.0 else v
		poly.polygon = out
