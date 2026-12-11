extends Node2D
## RigDriver — drives 2D part sprites from a Skeleton2D bone hierarchy.
##
## Animation is played by a real Godot AnimationPlayer (see Rig.tscn), which
## drives Bone2D.rotation tracks from anim_library.tres. This script's only job
## is to re-project each part sprite from its bone's world transform every frame,
## because Godot 4.8's Sprite2D has no bone_path and a sprite parented under a
## Bone2D inherits the whole chain (offsets accumulate, so parts land in the
## wrong place).
##
## Per frame:
##   sprite.global_transform = bone.global_transform * rest_offset
## where rest_offset is captured once at bind time, so the rest pose is exact.

@export var skeleton_path: NodePath = ^"Skeleton2D"
@export var parts_path: NodePath = ^"Parts"
@export var autoplay: String = "walk"
## Outfit layer: extra part set bound to the same bones.
@export var outfit_dir: String = ""
@export var outfit_visible: bool = false

var _skeleton: Skeleton2D
var _bindings: Array[Dictionary] = []
var _bones: Dictionary = {}
var _outfit_map: Dictionary = {}
var _player: AnimationPlayer


func _ready() -> void:
	_skeleton = get_node_or_null(skeleton_path) as Skeleton2D
	if _skeleton == null:
		push_error("RigDriver: Skeleton2D not found at %s" % skeleton_path)
		return
	var parts := get_node_or_null(parts_path)
	if parts == null:
		push_error("RigDriver: Parts not found at %s" % parts_path)
		return
	_collect_bones(_skeleton)
	_load_outfit_map()
	for child in parts.get_children():
		var sprite := child as Sprite2D
		if sprite == null or not sprite.has_meta("rig_bone"):
			continue
		_bind(sprite, String(sprite.get_meta("rig_bone")))
	if not outfit_dir.is_empty() and outfit_visible:
		_bind_outfit(outfit_dir)
	print("RIGDRIVER bound ", _bindings.size(), " sprites, bones=", _bones.size())
	_player = get_node_or_null("AnimationPlayer") as AnimationPlayer
	if _player == null:
		push_warning("RigDriver: no AnimationPlayer; the rig will stay in rest pose")
	elif not autoplay.is_empty():
		_player.play(autoplay)
		print("RIGDRIVER playing ", autoplay)


func _collect_bones(node: Node) -> void:
	for child in node.get_children():
		var bone := child as Bone2D
		if bone != null:
			_bones[String(bone.name)] = bone
		_collect_bones(child)


func _bind(sprite: Sprite2D, bone_name: String) -> void:
	var bone: Bone2D = _bones.get(bone_name)
	if bone == null:
		push_warning("RigDriver: bone %s missing for part %s" % [bone_name, sprite.name])
		return
	var rest := bone.global_transform.affine_inverse() * sprite.global_transform
	_bindings.append({"sprite": sprite, "bone": bone, "rest": rest})


func _bind_outfit(dir: String) -> void:
	var added := 0
	for piece in _outfit_map.keys():
		var path := "res://%s/%s.png" % [dir, piece]
		if not ResourceLoader.exists(path):
			continue
		var bone: Bone2D = _bones.get(String(_outfit_map[piece]))
		if bone == null:
			continue
		var sprite := Sprite2D.new()
		sprite.name = "outfit_" + String(piece)
		sprite.texture = load(path)
		sprite.centered = false
		sprite.position = Vector2.ZERO
		sprite.z_index = 10
		add_child(sprite)
		_bind(sprite, String(_outfit_map[piece]))
		added += 1
	print("RIGDRIVER outfit bound ", added, " pieces")


func _load_outfit_map() -> void:
	if not FileAccess.file_exists("res://assets/rig.json"):
		return
	var f := FileAccess.open("res://assets/rig.json", FileAccess.READ)
	var d = JSON.parse_string(f.get_as_text())
	if typeof(d) != TYPE_DICTIONARY or not d.has("outfits"):
		return
	for name in d["outfits"]:
		_outfit_map = d["outfits"][name].get("part_to_bone", {})
		print("RIGDRIVER outfit map ", name, " pieces=", _outfit_map.size())
		break


func play(name: String) -> void:
	if _player != null:
		_player.play(name)


func _process(_delta: float) -> void:
	for b in _bindings:
		var bone: Bone2D = b["bone"]
		var sprite: Sprite2D = b["sprite"]
		sprite.global_transform = bone.global_transform * (b["rest"] as Transform2D)
