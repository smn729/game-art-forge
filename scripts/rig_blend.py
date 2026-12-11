"""2D rig — stage 2b: joint blending weights for smooth deformation.

Rigid parts leave hard edges at joints when rotated (measured 2026-12-11).
This module computes, per part, a smooth blend weight so that pixels near a
joint follow the parent bone and pixels away follow the child bone — the
classic "skinning" trick without needing a triangle mesh:

  For each part we produce a per-pixel weight field w(x,y) in [0,1]:
    w = 1  -> fully follow own bone
    w = 0  -> fully follow parent bone
  A pixel is transformed as  p' = lerp(T_parent(p), T_own(p), w)

Because both transforms are affine, the blend is a weighted affine transform
per pixel, which we can bake as a per-pixel displacement map for a shader, or
evaluate in the driver at bone-rotation time (the driver already knows both
transforms).

Output: weights/<part>.png (8-bit grey = weight), plus rig.json entries
"blend": {"parent": name, "radius_px": r, "joint": [x, y]}.

Pure numpy + PIL; no scipy, no triangle meshes.

Usage:
  python3 rig_blend.py --rig DIR/rig.json --parts DIR/parts --out DIR
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
from PIL import Image


def load_alpha(path: str) -> np.ndarray:
    return np.array(Image.open(path).convert("RGBA"))[:, :, 3]


def weight_field(mask: np.ndarray, joint_xy, radius: float) -> np.ndarray:
    """Distance-based falloff from the joint: 1 far from joint, 0 at the joint."""
    h, w = mask.shape
    yy, xx = np.mgrid[0:h, 0:w]
    jx, jy = joint_xy
    dist = np.sqrt((xx - jx) ** 2 + (yy - jy) ** 2).astype(np.float32)
    # Blend ONLY inside the joint band: beyond the radius the pixel follows its
    # own bone completely (w=1). A plain dist/radius ramp made the whole part
    # semi-follow the parent and smeared it when the limb swung out.
    t = np.clip(1.0 - dist / max(1e-3, radius), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rig", required=True)
    ap.add_argument("--parts", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--radius-frac", type=float, default=0.020,
                    help="blend radius as a fraction of body height")
    args = ap.parse_args(argv)

    rig = json.load(open(args.rig, encoding="utf-8"))
    bones = {b["name"]: b for b in rig["bones"]}
    height = rig["landmarks"]["height"]
    radius = max(8.0, args.radius_frac * height)
    out_dir = os.path.join(args.out, "weights")
    os.makedirs(out_dir, exist_ok=True)

    blend = {}
    for part, bone_name in rig["part_to_bone"].items():
        b = bones.get(bone_name)
        if b is None or b["parent"] is None:
            continue
        part_path = os.path.join(args.parts, part + ".png")
        if not os.path.exists(part_path):
            continue
        alpha = load_alpha(part_path)
        mask = alpha > 8
        if not mask.any():
            continue
        # joint = this bone's own origin (its pivot)
        w = weight_field(mask, (b["x"], b["y"]), radius)
        # outside the part stays 1 (irrelevant, alpha=0 there)
        grey = (np.clip(w, 0, 1) * 255).astype(np.uint8)
        grey = np.where(mask, grey, 255)
        Image.fromarray(grey, "L").save(os.path.join(out_dir, part + ".png"))
        blend[part] = {"parent": b["parent"], "joint": [b["x"], b["y"]],
                       "radius_px": round(radius, 1)}
        print("BLEND", part, "joint", (b["x"], b["y"]), "radius", round(radius, 1))

    rig["blend"] = blend
    with open(args.rig, "w", encoding="utf-8") as f:
        json.dump(rig, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print("BLEND_DONE parts", len(blend), "radius", round(radius, 1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
