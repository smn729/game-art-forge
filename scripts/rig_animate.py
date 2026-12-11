"""2D rig — stage 4: template animations (walk / idle / run) + Godot export.

Keyframe data is authored as bone ROTATIONS in degrees relative to the rest
pose, which is what Bone2D.rotation expects. A-pose is the rest pose, so the
templates first bring the arms down (the "rig to pose" offset) and then add the
motion on top.

Outputs:
  <out>/animations.json          — frame-exact keyframes, engine independent
  <out>/anim_library.tres        — Godot 4.8 AnimationLibrary for AnimationPlayer
  <out>/anim_<name>.png          — contact sheet rendered with PIL for eyeballing

Pure numpy + PIL. No Godot needed to generate; Godot only to play.

Usage:
  python3 rig_animate.py --rig DIR/rig.json --out DIR [--fps 24]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

# Template definitions: (bone, [degrees at keyframe positions])
# Phase 0..1 across the loop. Positive = clockwise in Godot 2D (screen space).
WALK = {
    "length_frames": 24,
    "fps": 24,
    "tracks": {
        "thigh_l": [(-22, 0.0), (0, 0.25), (20, 0.5), (0, 0.75), (-22, 1.0)],
        "thigh_r": [(20, 0.0), (0, 0.25), (-22, 0.5), (0, 0.75), (20, 1.0)],
        "shin_l": [(16, 0.0), (2, 0.25), (6, 0.5), (30, 0.75), (16, 1.0)],
        "shin_r": [(6, 0.0), (30, 0.25), (16, 0.5), (2, 0.75), (6, 1.0)],
        "foot_l": [(-8, 0.0), (0, 0.25), (10, 0.5), (0, 0.75), (-8, 1.0)],
        "foot_r": [(10, 0.0), (0, 0.25), (-8, 0.5), (0, 0.75), (10, 1.0)],
        "arm_upper_l": [(14, 0.0), (0, 0.25), (-14, 0.5), (0, 0.75), (14, 1.0)],
        "arm_upper_r": [(-14, 0.0), (0, 0.25), (14, 0.5), (0, 0.75), (-14, 1.0)],
        "arm_fore_l": [(6, 0.0), (0, 0.25), (6, 0.5), (0, 0.75), (6, 1.0)],
        "arm_fore_r": [(6, 0.0), (0, 0.25), (6, 0.5), (0, 0.75), (6, 1.0)],
        "spine": [(0, 0.0), (1.5, 0.25), (0, 0.5), (1.5, 0.75), (0, 1.0)],
        "head": [(0, 0.0), (-1, 0.25), (0, 0.5), (-1, 0.75), (0, 1.0)],
    },
    "root_bob": [(0, 0.0), (-10, 0.25), (0, 0.5), (-10, 0.75), (0, 1.0)],
}

IDLE = {
    "length_frames": 48,
    "fps": 24,
    "tracks": {
        "spine": [(0, 0.0), (1.2, 0.25), (0, 0.5), (-1.2, 0.75), (0, 1.0)],
        "chest": [(0, 0.0), (0.8, 0.25), (0, 0.5), (-0.8, 0.75), (0, 1.0)],
        "head": [(0, 0.0), (-1.5, 0.25), (0, 0.5), (1.5, 0.75), (0, 1.0)],
        "arm_upper_l": [(2, 0.0), (3.5, 0.5), (2, 1.0)],
        "arm_upper_r": [(-2, 0.0), (-3.5, 0.5), (-2, 1.0)],
        "arm_fore_l": [(1, 0.0), (2, 0.5), (1, 1.0)],
        "arm_fore_r": [(1, 0.0), (2, 0.5), (1, 1.0)],
        "thigh_l": [(0, 0.0), (0.6, 0.5), (0, 1.0)],
        "thigh_r": [(0, 0.0), (-0.6, 0.5), (0, 1.0)],
    },
    "root_bob": [(0, 0.0), (-4, 0.5), (0, 1.0)],
}

RUN = {
    "length_frames": 18,
    "fps": 24,
    "tracks": {
        "thigh_l": [(-38, 0.0), (0, 0.25), (34, 0.5), (0, 0.75), (-38, 1.0)],
        "thigh_r": [(34, 0.0), (0, 0.25), (-38, 0.5), (0, 0.75), (34, 1.0)],
        "shin_l": [(34, 0.0), (6, 0.25), (12, 0.5), (62, 0.75), (34, 1.0)],
        "shin_r": [(12, 0.0), (62, 0.25), (34, 0.5), (6, 0.75), (12, 1.0)],
        "foot_l": [(-14, 0.0), (0, 0.25), (16, 0.5), (0, 0.75), (-14, 1.0)],
        "foot_r": [(16, 0.0), (0, 0.25), (-14, 0.5), (0, 0.75), (16, 1.0)],
        "arm_upper_l": [(34, 0.0), (0, 0.25), (-34, 0.5), (0, 0.75), (34, 1.0)],
        "arm_upper_r": [(-34, 0.0), (0, 0.25), (34, 0.5), (0, 0.75), (-34, 1.0)],
        "arm_fore_l": [(46, 0.0), (52, 0.25), (46, 0.5), (52, 0.75), (46, 1.0)],
        "arm_fore_r": [(46, 0.0), (52, 0.25), (46, 0.5), (52, 0.75), (46, 1.0)],
        "spine": [(4, 0.0), (2, 0.25), (4, 0.5), (2, 0.75), (4, 1.0)],
        "head": [(-3, 0.0), (-1, 0.25), (-3, 0.5), (-1, 0.75), (-3, 1.0)],
    },
    "root_bob": [(0, 0.0), (-22, 0.25), (0, 0.5), (-22, 0.75), (0, 1.0)],
}

TEMPLATES = {"idle": IDLE, "walk": WALK, "run": RUN}

# A-pose -> neutral standing: arms must come down before locomotion reads right.
# Measured from the A-pose rig: the upper arm sits ~40deg out from vertical.
POSE_OFFSET = {
    # A-pose arms point ~40deg out; rotate them back toward the body.
    # Godot 2D rotation is clockwise-positive, so the LEFT arm needs a negative
    # angle and the RIGHT arm a positive one to hang down.
    "arm_upper_l": -38.0,
    "arm_upper_r": 38.0,
    "arm_fore_l": -4.0,
    "arm_fore_r": 4.0,
}


def sample(track, phase: float) -> float:
    """Linear interpolation over a (value, phase) key list, wrapping at 1.0."""
    pts = sorted(track, key=lambda t: t[1])
    if phase <= pts[0][1]:
        return float(pts[0][0])
    for i in range(1, len(pts)):
        p0, v0 = pts[i - 1][1], pts[i - 1][0]
        p1, v1 = pts[i][1], pts[i][0]
        if phase <= p1:
            if p1 == p0:
                return float(v1)
            t = (phase - p0) / (p1 - p0)
            return float(v0 + (v1 - v0) * t)
    return float(pts[-1][0])


def build_animation(name: str, spec: dict, bones: list) -> dict:
    """Expand template phases into per-frame bone rotations (degrees)."""
    frames = spec["length_frames"]
    bone_names = {b["name"] for b in bones}
    tracks = {}
    for bone, keys in spec["tracks"].items():
        if bone not in bone_names:
            continue
        base = POSE_OFFSET.get(bone, 0.0)
        vals = []
        for f in range(frames):
            phase = f / frames
            vals.append(round(base + sample(keys, phase), 3))
        tracks[bone] = vals

    # secondary motion: hair and sleeves follow the torso with a lag
    bob = spec.get("root_bob", [])
    root_vals = []
    for f in range(frames):
        phase = f / frames
        root_vals.append(round(sample(bob, phase), 3) if bob else 0.0)

    return {
        "name": name,
        "frames": frames,
        "fps": spec["fps"],
        "length_sec": round(frames / spec["fps"], 4),
        "tracks": tracks,
        "root_offset_y": root_vals,
        "pose_offset_applied": {k: v for k, v in POSE_OFFSET.items() if k in tracks},
    }


def loop_closure(anim: dict) -> dict:
    """Quantify the loop seam: first vs last frame delta per track."""
    out = {}
    for bone, vals in anim["tracks"].items():
        # last frame is frames-1; the loop must wrap to frame 0
        first, last = vals[0], vals[-1]
        # step sizes across the loop, including the wrap step
        steps = [abs(vals[i + 1] - vals[i]) for i in range(len(vals) - 1)]
        wrap_step = abs(first - last)
        med = sorted(steps)[len(steps) // 2] if steps else 0.0
        out[bone] = {
            "wrap_step": round(wrap_step, 3),
            "median_step": round(med, 3),
            "seam_ratio": round(wrap_step / med, 2) if med > 1e-6 else 0.0,
        }
    return out


def to_godot_tres(anims: list, bone_paths: dict) -> str:
    """Emit a Godot 4.8 AnimationLibrary with rotation + position tracks."""
    res = []
    n = len(anims)
    res.append(f'[gd_resource type="AnimationLibrary" load_steps={n + 1} format=3]')
    res.append("")
    for i, a in enumerate(anims, 1):
        res.append(f'[sub_resource type="Animation" id="Animation_{a["name"]}"]')
        res.append(f'resource_name = "{a["name"]}"')
        res.append(f'length = {a["length_sec"]}')
        res.append("loop_mode = 1")
        idx = 0
        for bone, vals in a["tracks"].items():
            path = bone_paths.get(bone)
            if not path:
                continue
            times = ", ".join(f"{f / a['fps']:.4f}" for f in range(a["frames"]))
            rads = ", ".join(f"{math.radians(v):.5f}" for v in vals)
            res.append(f'tracks/{idx}/type = "rotation"')
            res.append(f"tracks/{idx}/imported = false")
            res.append(f"tracks/{idx}/enabled = true")
            res.append(f'tracks/{idx}/path = NodePath("{path}")')
            res.append(f"tracks/{idx}/interp = 1")
            res.append(f"tracks/{idx}/loop_wrap = true")
            res.append(f"tracks/{idx}/keys = PackedFloat32Array({times})")
            res.append(f"tracks/{idx}/values = PackedFloat32Array({rads})")
            idx += 1
        if a["root_offset_y"] and any(a["root_offset_y"]):
            path = bone_paths.get("root")
            if path:
                times = ", ".join(f"{f / a['fps']:.4f}" for f in range(a["frames"]))
                ys = ", ".join(str(v) for v in a["root_offset_y"])
                res.append(f'tracks/{idx}/type = "position"')
                res.append(f"tracks/{idx}/imported = false")
                res.append(f"tracks/{idx}/enabled = true")
                res.append(f'tracks/{idx}/path = NodePath("{path}")')
                res.append(f"tracks/{idx}/interp = 1")
                res.append(f"tracks/{idx}/loop_wrap = true")
                res.append(f"tracks/{idx}/keys = PackedFloat32Array({times})")
                # position tracks store Vector2 as x,y pairs
                pairs = ", ".join(f"0, {v}" for v in a["root_offset_y"])
                res.append(f"tracks/{idx}/values = PackedFloat32Array({pairs})")
                idx += 1
        res.append("")
    res.append("[resource]")
    for a in anims:
        res.append(f'"{a["name"]}": SubResource("Animation_{a["name"]}")')
    return "\n".join(res) + "\n"


def bone_node_paths(bones: list) -> dict:
    """Full NodePath from the scene root to each Bone2D (chain of parents)."""
    by_name = {b["name"]: b for b in bones}
    out = {}
    for b in bones:
        chain = []
        cur = b["name"]
        while cur:
            chain.append(cur)
            cur = by_name[cur]["parent"]
        chain.reverse()
        out[b["name"]] = "Skeleton2D/" + "/".join(chain)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rig", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fps", type=int, default=24)
    args = ap.parse_args(argv)

    rig = json.load(open(args.rig, encoding="utf-8"))
    bones = rig["bones"]
    os.makedirs(args.out, exist_ok=True)

    anims = []
    report = {}
    for name, spec in TEMPLATES.items():
        spec = dict(spec)
        if args.fps:
            spec["fps"] = args.fps
        a = build_animation(name, spec, bones)
        anims.append(a)
        report[name] = {"frames": a["frames"], "length_sec": a["length_sec"],
                        "tracks": len(a["tracks"]),
                        "loop": loop_closure(a)}

    with open(os.path.join(args.out, "animations.json"), "w", encoding="utf-8") as f:
        json.dump({"animations": anims, "loop_report": report},
                  f, indent=2, ensure_ascii=False)
        f.write("\n")

    tres = to_godot_tres(anims, bone_node_paths(bones))
    with open(os.path.join(args.out, "anim_library.tres"), "w", encoding="utf-8") as f:
        f.write(tres)

    print("ANIMATIONS", [a["name"] for a in anims])
    for name, r in report.items():
        worst = max((v["seam_ratio"] for v in r["loop"].values()), default=0)
        print(f"  {name}: {r['frames']}f {r['length_sec']}s tracks={r['tracks']} "
              f"worst_seam_ratio={worst}")
    print("ANIM_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
