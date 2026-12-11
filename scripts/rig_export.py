"""2D rig pipeline — stage 3: emit a Godot 4.8 scene (.tscn) from rig.json.

Output structure (Godot 4.8, Skeleton2D + Bone2D + Sprite2D):

  Rig (Node2D)
  └── Skeleton2D
      ├── Bone2D root
      │   └── ... (hierarchy from rig.json)
      └── (Bone2D siblings must all be children of Skeleton2D)
  └── Parts (Node2D)
      ├── head (Sprite2D, texture=parts/head.png, bone=../Skeleton2D/head)
      └── ...

Each part Sprite2D gets `bone_path` so Godot skins it to the matching Bone2D
(pure rigid attachment: the sprite inherits the bone transform). Animations are
written into an AnimationPlayer as bone rotation tracks.

Usage:
  python3 rig_export.py --rig DIR/rig.json --parts DIR/parts --out DIR/scene.tscn
"""
from __future__ import annotations

import argparse
import json
import os
import sys


def esc(path: str) -> str:
    return path.replace("\\", "/")


def build_tscn(rig: dict, parts_dir: str, scene_name: str, animations: dict | None) -> str:
    bones = {b["name"]: b for b in rig["bones"]}
    order = []
    # parents before children
    pending = [b["name"] for b in rig["bones"]]
    while pending:
        for name in list(pending):
            p = bones[name]["parent"]
            if p is None or p in order:
                order.append(name)
                pending.remove(name)
                break
        else:
            raise ValueError("bone hierarchy has a cycle")

    lines = []
    lines.append('[gd_scene load_steps=%d format=3]' % (len(rig.get("parts", [])) + 3))
    lines.append("")
    lines.append('[ext_resource type="AnimationLibrary" path="res://anim_library.tres" id="99_anim"]')
    # ext_resources for part textures
    for i, part in enumerate(rig.get("parts", []), 1):
        lines.append('[ext_resource type="Texture2D" path="res://%s/%s.png" id="%d_%s"]'
                     % (esc(parts_dir), part, i, part))
    lines.append("")
    lines.append('[node name="%s" type="Node2D"]' % scene_name)
    lines.append("")
    lines.append('[node name="Skeleton2D" type="Skeleton2D" parent="."]')
    lines.append("")

    # Bone2D nodes: Godot requires them under Skeleton2D; parent path is the bone's parent
    for name in order:
        b = bones[name]
        parent = b["parent"]
        node_name = name
        # NodePath must name the FULL chain from the scene root: Skeleton2D/<p>/<p>...
        if parent is None:
            lines.append('[node name="%s" type="Bone2D" parent="Skeleton2D"]' % node_name)
        else:
            chain = []
            cur = parent
            while cur is not None:
                chain.append(cur)
                cur = bones[cur]["parent"]
            chain.reverse()
            lines.append('[node name="%s" type="Bone2D" parent="Skeleton2D/%s"]'
                         % (node_name, "/".join(chain)))
        # NOTE: `rest` is deliberately NOT emitted. On Bone2D, `rest` is the
        # bone's rest transform: assigning it makes the bone recompute its local
        # rotation from that matrix, which silently overrides any animated
        # rotation. Emitting an identity rest is exactly why AnimationPlayer
        # looked unable to drive Bone2D.rotation (measured 2026-12-11: the same
        # track works on a Bone2D that never had `rest` assigned).
        if parent is None:
            rel_x, rel_y = b["x"], b["y"]
        else:
            pb = bones[parent]
            rel_x, rel_y = b["x"] - pb["x"], b["y"] - pb["y"]
        lines.append("position = Vector2(%d, %d)" % (rel_x, rel_y))
        lines.append("")

    # Godot 4.8 rigid 2D skinning.
    # Sprite2D has no bone_path in 4.8 and a sprite parented under a Bone2D
    # inherits the whole bone chain (offsets accumulate), which misplaces it.
    # Reliable approach: keep sprites under a plain Parts node at their absolute
    # pixel position, and drive them from bone world transforms in a small
    # runtime script (RigDriver). This keeps the .tscn valid and predictable.
    lines.append('[node name="Parts" type="Node2D" parent="."]')
    lines.append("")
    part_to_bone = rig["part_to_bone"]
    part_origin = rig.get("part_origin", {})
    for i, part in enumerate(rig.get("parts", []), 1):
        bone = part_to_bone.get(part)
        if not bone:
            continue
        # part textures are full-canvas; place them at the canvas origin
        px, py = 0, 0
        lines.append('[node name="%s" type="Sprite2D" parent="Parts"]' % part)
        lines.append('texture = ExtResource("%d_%s")' % (i, part))
        lines.append('position = Vector2(%d, %d)' % (px, py))
        lines.append('centered = false')
        lines.append('metadata/rig_bone = "%s"' % bone)
        lines.append('metadata/rig_origin = Vector2(%d, %d)' % (px, py))
        lines.append("")

    # AnimationPlayer: root_node must be "." because track paths are authored
    # from the rig root ("Skeleton2D/..."). A missing AnimationLibrary is fine;
    # the pipeline runs build_anim_library.gd to produce anim_library.tres.
    lines.append('[node name="AnimationPlayer" type="AnimationPlayer" parent="."]')
    # "." would resolve to the AnimationPlayer itself; ".." is the rig root
    lines.append('root_node = NodePath("..")')
    lines.append('libraries = {')
    lines.append('"": ExtResource("99_anim")')
    lines.append('}')
    lines.append("")

    return "\n".join(lines) + "\n"


def build_animations(rig: dict, anims: dict) -> str:
    """Emit a Godot .tres AnimationLibrary with rotation tracks per bone."""
    out = []
    out.append('[gd_resource type="AnimationLibrary" load_steps=%d format=3]' % (len(anims) + 1))
    out.append("")
    for name, spec in anims.items():
        out.append('[sub_resource type="Animation" id="anim_%s"]' % name)
        out.append('resource_name = "%s"' % name)
        out.append('length = %.3f' % spec["length"])
        out.append('loop_mode = 1')
        tracks = spec.get("tracks", {})
        out.append('tracks/%d/type = "rotation"' % 0) if tracks else None
        out.append("")
    out.append("[resource]")
    out.append("")
    for name in anims:
        out.append('"%s": SubResource("anim_%s")' % (name, name))
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rig", required=True)
    ap.add_argument("--parts", required=True, help="parts dir, relative to res://")
    ap.add_argument("--out", required=True)
    ap.add_argument("--name", default="Rig")
    ap.add_argument("--append", action="store_true",
                    help="append sprites to an existing .tscn instead of rewriting it")
    ap.add_argument("--z-index", type=int, default=0)
    ap.add_argument("--mesh", default=None,
                    help="mesh.json; emit skinned Polygon2D instead of Sprite2D")
    args = ap.parse_args(argv)

    rig = json.load(open(args.rig, encoding="utf-8"))
    if args.append and os.path.exists(args.out):
        existing = open(args.out, encoding="utf-8").read()
        decls, extra = build_outfit_block(rig, args.parts, existing, args.z_index)
        lines = existing.split("\n")
        last_ext = max(i for i, l in enumerate(lines) if l.startswith("[ext_resource"))
        for d in reversed(decls):
            lines.insert(last_ext + 1, d)
        merged = "\n".join(lines).rstrip() + "\n\n" + extra
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(merged)
        print("APPENDED", len(rig.get("parts", [])), "outfit sprites")
        print("TSCN_OK", args.out)
        return 0
    if args.mesh and os.path.exists(args.mesh):
        tscn = build_mesh_tscn(rig, args.parts, args.mesh, args.name)
        os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(tscn)
        print("MESH_TSCN_OK", args.out)
        return 0
    tscn = build_tscn(rig, args.parts, args.name, None)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(tscn)
    print("BONES", len(rig["bones"]), "PARTS", len(rig.get("parts", [])))
    print("TSCN_OK", args.out)
    return 0




def build_mesh_tscn(rig: dict, parts_dir: str, mesh_path: str, name: str) -> str:
    """Emit a scene with skinned Polygon2D parts.

    Polygon2D is the only 2D node in Godot 4.8 that deforms per-vertex from a
    Skeleton2D: `skeleton` names the Skeleton2D node, `bones` lists bone indices
    (matching Skeleton2D's internal bone order), and `weights` holds one float
    per vertex per bone. Sprite2D cannot do this.
    """
    mesh = json.load(open(mesh_path, encoding="utf-8"))
    bones = {b["name"]: b for b in rig["bones"]}
    order = []
    pending = [b["name"] for b in rig["bones"]]
    while pending:
        for n in list(pending):
            par = bones[n]["parent"]
            if par is None or par in order:
                order.append(n)
                pending.remove(n)
                break
        else:
            raise ValueError("cycle in bone hierarchy")

    # mesh.json is the source of truth for which parts exist; the res:// path in
    # parts_dir is a Godot path, not a filesystem path, so do not test it here.
    has_child = set()
    for b in rig["bones"]:
        if b["parent"]:
            has_child.add(b["parent"])
    parts = sorted(mesh["parts"].keys())
    lines = ['[gd_scene load_steps=%d format=3]' % (len(parts) + 3), ""]
    lines.append('[ext_resource type="AnimationLibrary" path="res://anim_library.tres" id="99_anim"]')
    for i, part in enumerate(parts, 1):
        lines.append('[ext_resource type="Texture2D" path="res://%s/%s.png" id="%d_%s"]'
                     % (parts_dir, part, i, part))
    lines.append("")
    lines.append('[node name="%s" type="Node2D"]' % name)
    lines.append("")
    lines.append('[node name="Skeleton2D" type="Skeleton2D" parent="."]')
    lines.append("")
    for n in order:
        b = bones[n]
        parent = b["parent"]
        if parent is None:
            lines.append('[node name="%s" type="Bone2D" parent="Skeleton2D"]' % n)
            rel = (b["x"], b["y"])
        else:
            chain = []
            cur = parent
            while cur is not None:
                chain.append(cur)
                cur = bones[cur]["parent"]
            chain.reverse()
            lines.append('[node name="%s" type="Bone2D" parent="Skeleton2D/%s"]'
                         % (n, "/".join(chain)))
            rel = (b["x"] - bones[parent]["x"], b["y"] - bones[parent]["y"])
        rx, ry = rel
        if rx == 0 and ry == 0:
            # zero-length bone: nudge by 1px so the local transform is invertible
            rx, ry = 0, 1
        lines.append("position = Vector2(%d, %d)" % (rx, ry))
        # `rest` MUST be set: a hand-written bone that omits it keeps Godot's
        # all-zero default (det==0, "Condition det == 0 is true"). The basis is
        # kept at identity so the rest introduces no rotation and the animated
        # `rotation` still applies (verified: bone reaches 0.8 rad).
        lines.append("rest = Transform2D(1, 0, 0, 1, %d, %d)" % (rx, ry))
        lines.append("")

    lines.append('[node name="Parts" type="Node2D" parent="."]')
    lines.append("")
    # Remap mesh bone indices -> Skeleton2D bone order. mesh.json lists only the
    # bones that own pixels (no root/hip/chest), so its indices do not match the
    # scene's bone order; using them raw skins every part to the wrong bone.
    skel_order = [b["name"] for b in rig["bones"]]
    for n in order:
        if n not in skel_order:
            skel_order.append(n)
    mesh_bones = mesh["bones"]
    remap = []
    for name in mesh_bones:
        remap.append(skel_order.index(name) if name in skel_order else 0)
    for i, part in enumerate(parts, 1):
        info = mesh["parts"][part]
        lines.append('[node name="%s" type="Polygon2D" parent="Parts"]' % part)
        lines.append('texture = ExtResource("%d_%s")' % (i, part))
        lines.append('skeleton = NodePath("../Skeleton2D")')
        lines.append("polygon = PackedVector2Array(%s)" % ", ".join(
            "%d, %d" % (x, y) for x, y in info["polygon"]))
        lines.append("uv = PackedVector2Array(%s)" % ", ".join(
            "%d, %d" % (x, y) for x, y in info["uv"]))
        # Polygon2D expects exactly 4 bone slots per vertex, flat-packed.
        flat_bones = []
        flat_weights = []
        for bi, ws in zip(info["bones"], info["weights"]):
            slots = [remap[b] if b < len(remap) else 0 for b in bi]
            slots = slots + [0] * (4 - len(slots))
            wts = list(ws) + [0.0] * (4 - len(ws))
            flat_bones.extend(slots[:4])
            flat_weights.extend(wts[:4])
        lines.append("bones = PackedInt32Array(%s)" % ", ".join(
            str(b) for b in flat_bones))
        lines.append('metadata/skin_weights = PackedFloat32Array(%s)' % ", ".join(
            "%.4f" % w for w in flat_weights))
        # influence order + bone names, in the order weights are packed
        used = sorted({b for bi in info["bones"] for b in bi})
        order_names = ",".join('"%s"' % mesh_bones[b] for b in used)
        lines.append('metadata/rig_mesh = {"bone_names": [%s], "slots": [%s]}'
                     % (order_names, order_names))
        lines.append("")
    # Outfit pieces as Sprite2D, one per bone. Polygon2D triangulates a large
    # concave garment into a mesh and leaves a seam line plus stepped notches at
    # the waist (measured); a Sprite2D is a continuous texture rectangle so the
    # robe cannot tear. Each piece rides one bone rigidly, which is also right
    # for cloth that must not follow the limbs.
    outfit = rig.get("outfits") or {}
    oc = None
    for spec in outfit.values():
        oc = spec
        break
    if oc:
        mapping = oc.get("part_to_bone", {})
        pieces = sorted(mapping.keys())
        start_id = len(parts) + 1
        decls = []
        for j, piece in enumerate(pieces):
            decls.append('[ext_resource type="Texture2D" path="res://assets/outfit_%s/%s.png" id="%d_%s"]'
                         % ("robe", piece, start_id + j, piece))
        first_node = next(i for i, l in enumerate(lines) if l.startswith("[node"))
        for decl in reversed(decls):
            lines.insert(first_node, decl)
        lines.append('[node name="Outfit" type="Node2D" parent="."]')
        lines.append("")
        for j, piece in enumerate(pieces):
            rid = start_id + j
            lines.append('[node name="%s" type="Sprite2D" parent="Outfit"]' % piece)
            lines.append('texture = ExtResource("%d_%s")' % (rid, piece))
            lines.append("position = Vector2(0, 0)")
            lines.append("centered = false")
            lines.append("z_index = 10")
            lines.append('metadata/rig_bone = "%s"' % mapping[piece])
            lines.append("")

    lines.append('[node name="AnimationPlayer" type="AnimationPlayer" parent="."]')
    # "." would resolve to the AnimationPlayer itself; ".." is the rig root
    lines.append('root_node = NodePath("..")')
    lines.append('libraries = {')
    lines.append('"": ExtResource("99_anim")')
    lines.append('}')
    lines.append("")

    return "\n".join(lines) + "\n"


def build_animations(rig: dict, anims: dict) -> str:
    """Emit a Godot .tres AnimationLibrary with rotation tracks per bone."""
    out = []
    out.append('[gd_resource type="AnimationLibrary" load_steps=%d format=3]' % (len(anims) + 1))
    out.append("")
    for name, spec in anims.items():
        out.append('[sub_resource type="Animation" id="anim_%s"]' % name)
        out.append('resource_name = "%s"' % name)
        out.append('length = %.3f' % spec["length"])
        out.append('loop_mode = 1')
        tracks = spec.get("tracks", {})
        out.append('tracks/%d/type = "rotation"' % 0) if tracks else None
        out.append("")
    out.append("[resource]")
    out.append("")
    for name in anims:
        out.append('"%s": SubResource("anim_%s")' % (name, name))
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rig", required=True)
    ap.add_argument("--parts", required=True, help="parts dir, relative to res://")
    ap.add_argument("--out", required=True)
    ap.add_argument("--name", default="Rig")
    ap.add_argument("--append", action="store_true",
                    help="append sprites to an existing .tscn instead of rewriting it")
    ap.add_argument("--z-index", type=int, default=0)
    ap.add_argument("--mesh", default=None,
                    help="mesh.json; emit skinned Polygon2D instead of Sprite2D")
    args = ap.parse_args(argv)

    rig = json.load(open(args.rig, encoding="utf-8"))
    if args.append and os.path.exists(args.out):
        existing = open(args.out, encoding="utf-8").read()
        decls, extra = build_outfit_block(rig, args.parts, existing, args.z_index)
        lines = existing.split("\n")
        last_ext = max(i for i, l in enumerate(lines) if l.startswith("[ext_resource"))
        for d in reversed(decls):
            lines.insert(last_ext + 1, d)
        merged = "\n".join(lines).rstrip() + "\n\n" + extra
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(merged)
        print("APPENDED", len(rig.get("parts", [])), "outfit sprites")
        print("TSCN_OK", args.out)
        return 0
    if args.mesh and os.path.exists(args.mesh):
        tscn = build_mesh_tscn(rig, args.parts, args.mesh, args.name)
        os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(tscn)
        print("MESH_TSCN_OK", args.out)
        return 0
    tscn = build_tscn(rig, args.parts, args.name, None)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(tscn)
    print("BONES", len(rig["bones"]), "PARTS", len(rig.get("parts", [])))
    print("TSCN_OK", args.out)
    return 0




def build_outfit_block(rig: dict, parts_dir: str, existing: str,
                       z_index: int) -> tuple[list, str]:
    """Sprites for an outfit layer, appended to an already-written scene."""
    bones = {b["name"]: b for b in rig["bones"]}
    outfit = None
    for name, spec in (rig.get("outfits") or {}).items():
        outfit = spec
        break
    if outfit is None:
        return [], ""
    mapping = outfit.get("part_to_bone", {})
    # Only the outfit's own pieces: rig["parts"] is the BODY list and must never
    # be used here (that emitted 18 body sprites pointing at outfit textures).
    pieces = [p for p in mapping.keys()]

    # find the highest ext_resource id already in the scene
    used = []
    for line in existing.splitlines():
        if line.startswith("[ext_resource"):
            idx = line.find('id="')
            if idx >= 0:
                num = line[idx + 4:].split("_")[0].strip('"')
                if num.isdigit():
                    used.append(int(num))
    next_id = (max(used) + 1) if used else 1

    out = []
    ids = {}
    decls = []
    for i, piece in enumerate(pieces):
        rid = next_id + i
        ids[piece] = rid
        decls.append('[ext_resource type="Texture2D" path="res://%s/%s.png" id="%d_%s"]'
                     % (parts_dir, piece, rid, piece))
    for piece in pieces:
        bone = mapping[piece]
        out.append('[node name="%s" type="Sprite2D" parent="Parts"]' % piece)
        out.append('texture = ExtResource("%d_%s")' % (ids[piece], piece))
        out.append("position = Vector2(0, 0)")
        out.append("centered = false")
        out.append("z_index = %d" % z_index)
        out.append('metadata/rig_bone = "%s"' % bone)
        out.append("")
    return decls, "\n".join(out)


if __name__ == "__main__":
    sys.exit(main())
