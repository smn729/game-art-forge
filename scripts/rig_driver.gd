extends Node2D
## RigDriver — 2D part rig driven by template keyframes.
##
## Why not AnimationPlayer: in Godot 4.8 a Bone2D's `rotation` is not a value
## track target (its Node2D rotation is rebuilt from the bone rest matrix), so
## AnimationPlayer tracks silently do nothing on a Bone2D chain. Rather than
## fight that, this driver reads animations.json and evaluates the keyframes
## itself, which is deterministic and version independent.
##
## Per frame:
##   1. sample each bone's rotation track at the current phase
##   2. write it to the Bone2D
##   3. re-project every part sprite from its bone's world transform

@export var skeleton_path: NodePath = ^"Skeleton2D"
@export var parts_path: NodePath = ^"Parts"
@export var anims_path: String = "res://assets/animations.json"
@export var autoplay: String = "walk"

var _skeleton: Skeleton2D
var _bindings: Array[Dictionary] = []
var _anims: Dictionary = {}
var _current: Dictionary = {}
var _bones: Dictionary = {}
var _phase: float = 0.0
var _playing: bool = true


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
	_load_anims()
	for child in parts.get_children():
		var sprite := child as Sprite2D
		if sprite == null:
			continue
		if not sprite.has_meta("rig_bone"):
			continue
		var bone_name := String(sprite.get_meta("rig_bone"))
		var bone: Bone2D = _bones.get(bone_name)
		if bone == null:
			push_warning("RigDriver: bone %s missing for part %s" % [bone_name, sprite.name])
			continue
		var rest := bone.global_transform.affine_inverse() * sprite.global_transform
		_bindings.append({"sprite": sprite, "bone": bone, "rest": rest})
	print("RIGDRIVER bound ", _bindings.size(), " parts, anims=", _anims.keys())
	if not autoplay.is_empty():
		play(autoplay)


func _collect_bones(node: Node) -> void:
	for child in node.get_children():
		var bone := child as Bone2D
		if bone != null:
			_bones[String(bone.name)] = bone
		_collect_bones(child)


func _load_anims() -> void:
	if not FileAccess.file_exists(anims_path):
		push_warning("RigDriver: no animations at %s" % anims_path)
		return
	var f := FileAccess.open(anims_path, FileAccess.READ)
	var data = JSON.parse_string(f.get_as_text())
	if typeof(data) != TYPE_DICTIONARY or not data.has("animations"):
		return
	for a in data["animations"]:
		_anims[String(a["name"])] = a


func play(name: String) -> void:
	if not _anims.has(name):
		push_warning("RigDriver: unknown animation %s" % name)
		return
	_current = _anims[name]
	_phase = 0.0
	_playing = true
	print("RIGDRIVER playing ", name, " frames=", _current.get("frames", 0))


func seek(phase: float) -> void:
	_phase = fmod(phase, 1.0)
	_apply()


func _process(delta: float) -> void:
	if not _playing or _current.is_empty():
		return
	var fps: float = float(_current.get("fps", 24))
	var frames: int = int(_current.get("frames", 1))
	_phase = fmod(_phase + delta * fps / float(frames), 1.0)
	_apply()


func _apply() -> void:
	var tracks: Dictionary = _current.get("tracks", {})
	var frames: int = int(_current.get("frames", 1))
	var idx := int(_phase * frames) % frames
	for bone_name in tracks:
		var bone: Bone2D = _bones.get(bone_name)
		if bone == null:
			continue
		var vals: Array = tracks[bone_name]
		if vals.is_empty():
			continue
		var deg: float = float(vals[idx % vals.size()])
		bone.rotation = deg_to_rad(deg)
	for b in _bindings:
		var bone: Bone2D = b["bone"]
		var sprite: Sprite2D = b["sprite"]
		sprite.global_transform = bone.global_transform * (b["rest"] as Transform2D)
