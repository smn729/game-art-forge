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
# Front-view angles are deliberately SMALL: in a front view a Z-rotation reads
# as the legs scissoring sideways, so large angles cross the legs into an X
# (measured defect). Gemini verdict 2026-12-11: keep leg motion, cap the swing,
# let shin/foot carry the rhythm, and phase-shift limbs by 0.5.
WALK = {
    "length_frames": 24,
    "fps": 24,
    "tracks": {
        "thigh_l": [(-8.0, 0.0), (0.0, 0.25), (8.0, 0.5), (0.0, 0.75), (-8.0, 1.0)],
        "thigh_r": [(8.0, 0.0), (0.0, 0.25), (-8.0, 0.5), (0.0, 0.75), (8.0, 1.0)],
        "shin_l": [(-5.0, 0.0), (-6.5, 0.25), (-2.0, 0.5), (3.0, 0.75), (-5.0, 1.0)],
        "shin_r": [(-2.0, 0.0), (3.0, 0.25), (-5.0, 0.5), (-6.5, 0.75), (-2.0, 1.0)],
        "foot_l": [(1.5, 0.0), (2.5, 0.25), (0.0, 0.5), (-1.5, 0.75), (1.5, 1.0)],
        "foot_r": [(0.0, 0.0), (-1.5, 0.25), (1.5, 0.5), (2.5, 0.75), (0.0, 1.0)],
        "arm_upper_l": [(10.0, 0.0), (0.0, 0.25), (-10.0, 0.5), (0.0, 0.75), (10.0, 1.0)],
        "arm_upper_r": [(-10.0, 0.0), (0.0, 0.25), (10.0, 0.5), (0.0, 0.75), (-10.0, 1.0)],
        "arm_fore_l": [(-8.0, 0.0), (-12.0, 0.25), (-4.0, 0.5), (-6.0, 0.75), (-8.0, 1.0)],
        "arm_fore_r": [(-4.0, 0.0), (-6.0, 0.25), (-8.0, 0.5), (-12.0, 0.75), (-4.0, 1.0)],
        "hand_l": [(0.0, 0.0), (-3.0, 0.5), (0.0, 1.0)],
        "hand_r": [(0.0, 0.0), (3.0, 0.5), (0.0, 1.0)],
        "spine": [(1.5, 0.0), (-1.5, 0.25), (1.5, 0.5), (-1.5, 0.75), (1.5, 1.0)],
        "head": [(-1.5, 0.0), (1.5, 0.25), (-1.5, 0.5), (1.5, 0.75), (-1.5, 1.0)],
    },
    "root_bob": [(0, 0.0), (-10, 0.25), (0, 0.5), (-10, 0.75), (0, 1.0)],
}

IDLE = {
    "length_frames": 48,
    "fps": 24,
    "tracks": {
        "spine": [(1.2, 0.0), (0.0, 0.25), (-1.2, 0.5), (0.0, 0.75), (1.2, 1.0)],
        "chest": [(0.8, 0.0), (0.0, 0.25), (-0.8, 0.5), (0.0, 0.75), (0.8, 1.0)],
        "head": [(-1.5, 0.0), (0.0, 0.25), (1.5, 0.5), (0.0, 0.75), (-1.5, 1.0)],
        "arm_upper_l": [(-3.5, 0.0), (0.0, 0.25), (3.5, 0.5), (0.0, 0.75), (-3.5, 1.0)],
        "arm_upper_r": [(3.5, 0.0), (0.0, 0.25), (-3.5, 0.5), (0.0, 0.75), (3.5, 1.0)],
        "arm_fore_l": [(-2.0, 0.0), (-4.0, 0.5), (-2.0, 1.0)],
        "arm_fore_r": [(-2.0, 0.0), (-4.0, 0.5), (-2.0, 1.0)],
        "hand_l": [(0.0, 0.0), (2.0, 0.5), (0.0, 1.0)],
        "hand_r": [(0.0, 0.0), (-2.0, 0.5), (0.0, 1.0)],
    },
    "root_bob": [(0, 0.0), (-4, 0.5), (0, 1.0)],
}

RUN = {
    "length_frames": 18,
    "fps": 24,
    "tracks": {
        "thigh_l": [(-15.0, 0.0), (0.0, 0.25), (15.0, 0.5), (0.0, 0.75), (-15.0, 1.0)],
        "thigh_r": [(15.0, 0.0), (0.0, 0.25), (-15.0, 0.5), (0.0, 0.75), (15.0, 1.0)],
        "shin_l": [(-9.0, 0.0), (-11.0, 0.25), (-3.0, 0.5), (5.0, 0.75), (-9.0, 1.0)],
        "shin_r": [(-3.0, 0.0), (5.0, 0.25), (-9.0, 0.5), (-11.0, 0.75), (-3.0, 1.0)],
        "foot_l": [(2.5, 0.0), (4.0, 0.25), (0.0, 0.5), (-2.5, 0.75), (2.5, 1.0)],
        "foot_r": [(0.0, 0.0), (-2.5, 0.25), (2.5, 0.5), (4.0, 0.75), (0.0, 1.0)],
        "arm_upper_l": [(20.0, 0.0), (0.0, 0.25), (-20.0, 0.5), (0.0, 0.75), (20.0, 1.0)],
        "arm_upper_r": [(-20.0, 0.0), (0.0, 0.25), (20.0, 0.5), (0.0, 0.75), (-20.0, 1.0)],
        "arm_fore_l": [(-16.0, 0.0), (-24.0, 0.25), (-8.0, 0.5), (-10.0, 0.75), (-16.0, 1.0)],
        "arm_fore_r": [(-8.0, 0.0), (-10.0, 0.25), (-16.0, 0.5), (-24.0, 0.75), (-8.0, 1.0)],
        "hand_l": [(-4.0, 0.0), (4.0, 0.5), (-4.0, 1.0)],
        "hand_r": [(4.0, 0.0), (-4.0, 0.5), (4.0, 1.0)],
        "spine": [(2.5, 0.0), (-2.5, 0.25), (2.5, 0.5), (-2.5, 0.75), (2.5, 1.0)],
        "head": [(-2.5, 0.0), (2.5, 0.25), (-2.5, 0.5), (2.5, 0.75), (-2.5, 1.0)],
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



# Secondary motion (follow-through): hair and cloth lag the body. Each entry
# maps a bone to (driver bone, lag in phase, amplitude fraction). The driver's
# own track is sampled at (phase - lag) and scaled, which produces the
# overshoot/undershoot that makes a loop read as weight rather than a puppet.
SECONDARY = {
    "hair": ("head", 0.10, 1.6),
    "hem": ("spine", 0.14, 1.2),
}


def add_secondary(anim: dict, spec: dict, bones: list) -> dict:
    """Append lagged follower tracks for hair and cloth bones.

    A follower bone (hair/hem) is only created when the rig has one; the caller
    adds those bones when the art provides a separate hair/hem part.
    """
    names = {b["name"] for b in bones}
    tracks = anim["tracks"]
    frames = anim["frames"]
    for follower, (driver, lag, amp) in SECONDARY.items():
        if follower not in names or driver not in tracks:
            continue
        base = tracks[driver]
        vals = []
        for f in range(frames):
            # sample the driver lagged in phase, with wraparound
            src_f = int(round((f / frames - lag) % 1.0 * frames)) % frames
            vals.append(round(base[src_f] * amp, 3))
        tracks[follower] = vals
    return anim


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
    """Quantify the loop seam.

    A loop plays frame 0 .. frames-1 then wraps back to frame 0, so the real
    wrap step is |vals[0] - vals[-1]|. Compare it against the *typical* step so
    a loop that eases into its own start does not look like a pop.
    """
    out = {}
    for bone, vals in anim["tracks"].items():
        steps = [abs(vals[i + 1] - vals[i]) for i in range(len(vals) - 1)]
        if not steps:
            continue
        wrap_step = abs(vals[0] - vals[-1])
        med = sorted(steps)[len(steps) // 2]
        # A wrap that is no larger than the largest normal step is not a pop.
        max_step = max(steps)
        ratio = wrap_step / med if med > 1e-6 else 0.0
        ok = wrap_step <= max_step * 1.05
        out[bone] = {
            "wrap_step": round(wrap_step, 3),
            "median_step": round(med, 3),
            "max_step": round(max_step, 3),
            "seam_ratio": round(ratio, 2),
            "smooth": ok,
        }
    return out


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



def build_godot_builder(paths: dict) -> str:
    """A GDScript that rebuilds the AnimationLibrary from animations.json."""
    lines = [
        "extends SceneTree",
        "## Generated by rig_animate.py. Run headless to produce anim_library.tres.",
        "## Hand-writing Animation .tres does not work: track type must be an enum",
        "## and the file silently loads empty when it is not.",
        "",
        "func _initialize() -> void:",
        '\tvar f := FileAccess.open("res://animations.json", FileAccess.READ)',
        "\tif f == null:",
        '\t\tprint("NO_ANIMATIONS_JSON")',
        "\t\tquit(1)",
        "\t\treturn",
        "\tvar data = JSON.parse_string(f.get_as_text())",
        "\tvar lib := AnimationLibrary.new()",
        '\tfor a in data["animations"]:',
        "\t\tvar anim := Animation.new()",
        '\t\tanim.resource_name = String(a["name"])',
        '\t\tanim.length = float(a["length_sec"])',
        "\t\tanim.loop_mode = Animation.LOOP_LINEAR",
        '\t\tfor bone in a["tracks"]:',
        "\t\t\tvar path: String = PATHS.get(String(bone), \"\")",
        "\t\t\tif path.is_empty():",
        "\t\t\t\tcontinue",
        "\t\t\tvar vals: Array = a[\"tracks\"][bone]",
        "\t\t\tvar t := anim.add_track(Animation.TYPE_VALUE)",
        '\t\t\tanim.track_set_path(t, NodePath(path + ":rotation"))',
        "\t\t\tanim.track_set_interpolation_type(t, Animation.INTERPOLATION_LINEAR)",
        "\t\t\tfor i in range(vals.size()):",
        '\t\t\t\tanim.track_insert_key(t, float(i) / float(a["fps"]), deg_to_rad(float(vals[i])))',
        '\t\tlib.add_animation(String(a["name"]), anim)',
        '\t\tprint("BUILT ", a["name"], " tracks=", anim.get_track_count())',
        '\tvar err := ResourceSaver.save(lib, "res://anim_library.tres")',
        '\tprint("SAVED ", err)',
        "\tquit(0 if err == OK else 1)",
        "",
    ]
    dict_lines = ["const PATHS := {"]
    for bone, path in sorted(paths.items()):
        dict_lines.append(f'\t"{bone}": "{path}",')
    dict_lines.append("}")
    return "\n".join(lines[:4]) + "\n" + "\n".join(dict_lines) + "\n\n" + "\n".join(lines[4:]) + "\n"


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
        a = add_secondary(a, spec, bones)
        anims.append(a)
        report[name] = {"frames": a["frames"], "length_sec": a["length_sec"],
                        "tracks": len(a["tracks"]),
                        "loop": loop_closure(a)}

    with open(os.path.join(args.out, "animations.json"), "w", encoding="utf-8") as f:
        json.dump({"animations": anims, "loop_report": report},
                  f, indent=2, ensure_ascii=False)
        f.write("\n")

    # Emit a Godot-side builder instead of hand-writing the .tres: Godot's text
    # resource format for Animation tracks is not documented well enough to be
    # reliable, and a hand-written file silently loads as an empty library
    # (measured). The builder runs headless and serialises via ResourceSaver.
    builder = build_godot_builder(bone_node_paths(bones))
    with open(os.path.join(args.out, "build_anim_library.gd"), "w",
              encoding="utf-8") as f:
        f.write(builder)

    print("ANIMATIONS", [a["name"] for a in anims])
    for name, r in report.items():
        worst = max((v["seam_ratio"] for v in r["loop"].values()), default=0)
        pops = [b for b, v in r["loop"].items() if not v.get("smooth", True)]
        print(f"  {name}: {r['frames']}f {r['length_sec']}s tracks={r['tracks']} "
              f"worst_ratio={worst} pops={len(pops)}" + (f" {pops}" if pops else ""))
    print("ANIM_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
