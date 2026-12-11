"""2D rig — stage 5: outfit swap (same rig, zero animation rework).

The robe is a separate RGBA layer generated in the same A-pose. It is bound to
the SAME skeleton as the body: each clothing piece is split with the body's bone
segments (so it follows the same joints), then attached to the same bones. The
animation data is untouched — that is the whole point of a 2D rig.

Two modes:
  --mode overlay   the robe stays one sprite parented to the torso bone (fast,
                   correct for a robe that mostly covers the trunk)
  --mode split     the robe is split by the body's bone segments so sleeves and
                   skirt follow arms/legs (default)

Outputs into <out>/outfit_<name>/: parts, rig.json (with outfit layer), plus an
alignment report (scale/offset applied, coverage).

Usage:
  python3 rig_outfit.py --body-rig DIR/rig.json --body-parts DIR/parts \
      --outfit PATH/robe_rgba.png --name robe --out DIR [--mode split]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rig_bone_split import segments_from_bones, assign_parts  # noqa: E402



# Garment-aware split: clothing is NOT cut by body bone segments. A robe's
# skirt is one continuous piece and its sleeves are not cut at the elbow, so
# cutting by nearest bone tears them apart (measured: skirt forked, sleeves
# detached). Split by garment structure instead.
# A robe must stay CONTINUOUS: collar/bodice/skirt may not follow bones that
# rotate apart, or a horizontal gap opens at the neck/waist (measured).
#
# The skirt gets its own `hem` bone, which is a CHILD of `spine` and only adds a
# small lagged swing on top of the torso motion. Because it is a child, the
# skirt still inherits the torso transform (so no gap), and the extra rotation
# gives the hem real secondary motion instead of a placeholder bone.
GARMENT_BONE = {
    "robe_body": "spine",
    "robe_skirt": "hem",
    "robe_sleeve_l": "spine",
    "robe_sleeve_r": "spine",
    "robe_collar": "spine",
}


def split_garment(alpha: np.ndarray, rig: dict) -> dict:
    """Cut a garment by its own structure: sleeves / body / skirt / collar.

    Sleeves are the connected runs that are clearly outboard of the torso and
    span the arm band; everything below the waist is the skirt; the narrow band
    at the very top is the collar.
    """
    bones = {b["name"]: b for b in rig["bones"]}
    cx = bones["spine"]["x"]
    y_sh = bones["chest"]["y"]
    y_hip = bones["hip"]["y"]
    solid = alpha > 32
    ys, xs = np.where(solid)
    if not len(ys):
        return {}
    y0, y1 = int(ys.min()), int(ys.max())
    H = y1 - y0

    # torso half-width at chest height (the run containing the centre)
    def centre_run(y):
        idx = np.where(solid[y])[0]
        if not len(idx) or not solid[y, cx]:
            return (cx, cx)
        lo = cx
        while lo > 0 and solid[y, lo - 1]:
            lo -= 1
        hi = cx
        while hi < alpha.shape[1] - 1 and solid[y, hi + 1]:
            hi += 1
        return (lo, hi)

    torso_lo, torso_hi = centre_run(int(y_sh + 0.06 * H))
    pad = int(0.03 * H)

    masks = {}
    # skirt: everything below the hip line
    m = np.zeros_like(solid)
    m[y_hip:, :] = True
    masks["robe_skirt"] = m & solid

    # sleeves: outboard of the torso column, in the arm band
    for side, lo, hi in (("l", 0, torso_lo - pad), ("r", torso_hi + pad, alpha.shape[1])):
        m = np.zeros_like(solid)
        m[y0:y_hip, max(0, lo):min(alpha.shape[1], hi)] = True
        masks[f"robe_sleeve_{side}"] = m & solid

    # collar: narrow band at the very top
    m = np.zeros_like(solid)
    m[y0:int(y_sh + 0.04 * H), :] = True
    masks["robe_collar"] = m & solid

    # body: the remaining central band between shoulder and hip
    claimed = np.zeros_like(solid)
    for k in ("robe_skirt", "robe_sleeve_l", "robe_sleeve_r", "robe_collar"):
        if k in masks:
            claimed |= masks[k]
    m = np.zeros_like(solid)
    m[int(y_sh + 0.04 * H):y_hip, :] = True
    masks["robe_body"] = (m & solid) & ~claimed

    return {k: v for k, v in masks.items() if v.any()}


def align_layer(outfit: np.ndarray, body: np.ndarray) -> tuple[np.ndarray, dict]:
    """Scale the outfit so its silhouette height matches the body, then centre it.

    The two layers come from the same camera but separate generations, so the
    figure height drifts a few percent. Height matching is the most stable
    anchor (both are full-body).
    """
    oy, ox = np.where(outfit[:, :, 3] > 32)
    by, bx = np.where(body[:, :, 3] > 32)
    oh = oy.max() - oy.min()
    bh = by.max() - by.min()
    scale = bh / max(1, oh)
    ocx = (ox.min() + ox.max()) / 2
    bcx = (bx.min() + bx.max()) / 2
    ocy = (oy.min() + oy.max()) / 2
    bcy = (by.min() + by.max()) / 2

    im = Image.fromarray(outfit, "RGBA")
    if abs(scale - 1.0) > 0.001:
        im = im.resize((int(round(im.width * scale)), int(round(im.height * scale))),
                       Image.LANCZOS)
    arr = np.array(im)
    # after scaling, recompute the silhouette centre and shift onto the body's
    oy2, ox2 = np.where(arr[:, :, 3] > 32)
    sx = int(round(bcx - (ox2.min() + ox2.max()) / 2))
    sy = int(round(bcy - (oy2.min() + oy2.max()) / 2))
    out = np.zeros_like(arr)
    h, w = arr.shape[:2]
    dst_x0, dst_y0 = max(0, sx), max(0, sy)
    src_x0, src_y0 = max(0, -sx), max(0, -sy)
    cw = min(w - src_x0, out.shape[1] - dst_x0)
    ch = min(h - src_y0, out.shape[0] - dst_y0)
    if cw > 0 and ch > 0:
        out[dst_y0:dst_y0 + ch, dst_x0:dst_x0 + cw] = \
            arr[src_y0:src_y0 + ch, src_x0:src_x0 + cw]
    return out, {"scale": round(float(scale), 4), "shift": [sx, sy],
                 "body_height": int(bh), "outfit_height_raw": int(oh)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--body-rig")
    ap.add_argument("--body-parts")
    ap.add_argument("--outfit")
    ap.add_argument("--name", default="robe")
    ap.add_argument("--out")
    ap.add_argument("--mode", choices=["split", "overlay"], default="split")
    ap.add_argument("--merge-into", default=None,
                    help="copy the outfits section into this rig.json")
    ap.add_argument("--outfit-rig", default=None,
                    help="rig_with_outfit.json to read the outfits section from")
    args = ap.parse_args(argv)

    if args.merge_into:
        # Standalone mode: copy outfits from --outfit-rig into --merge-into so the
        # runtime driver only ever has to read one rig file.
        target = json.load(open(args.merge_into, encoding="utf-8"))
        src = json.load(open(args.outfit_rig, encoding="utf-8"))
        target["outfits"] = src.get("outfits", {})
        with open(args.merge_into, "w", encoding="utf-8") as f:
            json.dump(target, f, indent=2, ensure_ascii=False)
            f.write("\n")
        print("MERGED outfits into", args.merge_into,
              "keys=", list(target["outfits"].keys()))
        return 0

    missing = [k for k in ("body_rig", "body_parts", "outfit", "out")
               if not getattr(args, k)]
    if missing:
        ap.error("missing required arguments: " + ", ".join("--" + m.replace("_", "-")
                                                           for m in missing))
    rig = json.load(open(args.body_rig, encoding="utf-8"))
    body_path = os.path.join(args.body_parts, "spine.png")
    body = np.array(Image.open(body_path).convert("RGBA"))
    # reconstruct the full body silhouette from all body parts
    body_sil = np.zeros_like(body)
    for f in os.listdir(args.body_parts):
        if f.endswith(".png"):
            a = np.array(Image.open(os.path.join(args.body_parts, f)).convert("RGBA"))
            body_sil = np.maximum(body_sil, a)

    outfit = np.array(Image.open(args.outfit).convert("RGBA"))
    aligned, align_report = align_layer(outfit, body_sil)
    print("ALIGN", json.dumps(align_report, ensure_ascii=False))

    out_dir = os.path.join(args.out, "outfit_" + args.name)
    parts_dir = os.path.join(out_dir, "parts")
    os.makedirs(parts_dir, exist_ok=True)

    if args.mode == "overlay":
        Image.fromarray(aligned, "RGBA").save(os.path.join(parts_dir, args.name + ".png"))
        outfit_parts = {args.name: "spine"}
    else:
        masks = split_garment(aligned[:, :, 3], rig)
        outfit_parts = {}
        for name, m in masks.items():
            out = aligned.copy()
            out[:, :, 3] = np.where(m, aligned[:, :, 3], 0)
            Image.fromarray(out, "RGBA").save(os.path.join(parts_dir, name + ".png"))
            outfit_parts[name] = GARMENT_BONE.get(name, "spine")

    rig.setdefault("outfits", {})[args.name] = {
        "parts": sorted(outfit_parts.keys()),
        "part_to_bone": outfit_parts,
        "align": align_report,
        "mode": args.mode,
    }
    with open(os.path.join(out_dir, "rig_with_outfit.json"), "w", encoding="utf-8") as f:
        json.dump(rig, f, indent=2, ensure_ascii=False)
        f.write("\n")

    cov = round(float((aligned[:, :, 3] > 32).mean()), 4)
    print("OUTFIT_PARTS", len(outfit_parts), "COVERAGE", cov)
    print("OUTFIT_OK", out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
