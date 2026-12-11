"""2D rig — anatomical part split by nearest bone segment.

The rectangular template split (rig_split.py) leaves hard edges outside joints
because its cut lines are axis-aligned. This module instead assigns every
silhouette pixel to the closest bone SEGMENT: boundaries then fall on the
perpendicular bisector between two bones, which is exactly where a joint
naturally bends. Pure numpy (no scipy/cv2).

Pipeline position: rig_split.py detects landmarks + joints, this script
re-partitions the silhouette with those joints, then rig_export.py consumes
the result.

Usage:
  python3 rig_bone_split.py --body PATH --out DIR [--rig DIR/rig.json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rig_split import find_landmarks, row_span  # noqa: E402


def seg_distance(px: np.ndarray, py: np.ndarray, ax: float, ay: float,
                 bx: float, by: float) -> np.ndarray:
    """Distance from every pixel (px,py grids) to segment AB."""
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    denom = vx * vx + vy * vy
    if denom < 1e-6:
        return np.sqrt(wx * wx + wy * wy)
    t = np.clip((wx * vx + wy * vy) / denom, 0.0, 1.0)
    dx = wx - t * vx
    dy = wy - t * vy
    return np.sqrt(dx * dx + dy * dy)


def build_segments(lm: dict, geom: dict, alpha: np.ndarray) -> dict:
    """Bone name -> (ax, ay, bx, by) in canvas pixels.

    Left/right leg and arm x positions come from the silhouette centroid of
    that half at mid-limb height, so they follow the actual art.
    """
    x0, y0, x1, y1 = lm["bbox"]
    cx = geom["cx"]
    y_sh = geom["y_shoulder"]; y_hip = geom["y_hip"]
    y_knee = geom["y_knee"]; y_ankle = geom["y_ankle"]
    y_elbow = geom["y_elbow"]; y_wrist = geom["y_wrist"]; y_hand = geom["y_hand"]

    def half_centroid_x(ya: int, yb: int, side: str) -> float:
        ys, xs = [], []
        for y in range(max(0, ya), min(alpha.shape[0], yb)):
            idx = np.where(alpha[y] > 32)[0]
            if not len(idx):
                continue
            if side == "l":
                idx = idx[idx < cx]
            else:
                idx = idx[idx >= cx]
            if len(idx):
                xs.append(idx.mean())
        return float(np.mean(xs)) if xs else float(cx)

    leg_l_x = half_centroid_x(y_knee, y_ankle, "l")
    leg_r_x = half_centroid_x(y_knee, y_ankle, "r")

    # arms: centroid of the outer region at forearm height
    def arm_x(side: str) -> float:
        vals = []
        for y in range(y_elbow, y_hand):
            idx = np.where(alpha[y] > 32)[0]
            if not len(idx):
                continue
            if side == "l":
                sel = idx[idx < cx - 20]
            else:
                sel = idx[idx > cx + 20]
            if len(sel):
                vals.append(sel.mean())
        return float(np.mean(vals)) if vals else float(cx)

    arm_l_x = arm_x("l")
    arm_r_x = arm_x("r")

    return {
        "head":   (cx, y_sh, cx, y0),
        "torso":  (cx, y_hip, cx, y_sh),
        "arm_upper_l": (arm_l_x, y_sh, arm_l_x, y_elbow),
        "arm_fore_l":  (arm_l_x, y_elbow, arm_l_x, y_hand),
        "hand_l":      (arm_l_x, y_hand, arm_l_x, y_wrist),
        "arm_upper_r": (arm_r_x, y_sh, arm_r_x, y_elbow),
        "arm_fore_r":  (arm_r_x, y_elbow, arm_r_x, y_hand),
        "hand_r":      (arm_r_x, y_hand, arm_r_x, y_wrist),
        "thigh_l": (leg_l_x, y_hip, leg_l_x, y_knee),
        "shin_l":  (leg_l_x, y_knee, leg_l_x, y_ankle),
        "foot_l":  (leg_l_x, y_ankle, leg_l_x, y1),
        "thigh_r": (leg_r_x, y_hip, leg_r_x, y_knee),
        "shin_r":  (leg_r_x, y_knee, leg_r_x, y_ankle),
        "foot_r":  (leg_r_x, y_ankle, leg_r_x, y1),
    }


def assign_parts(alpha: np.ndarray, segments: dict, side_split: bool = True,
                 arm_grow: int = 0, rgba_rgb=None) -> dict:
    """Each silhouette pixel goes to the bone whose segment is closest.

    Left/right limbs are gated by the centre line so a leg never claims pixels
    on the other side of the body. `arm_grow` dilates arm masks inward by that
    many pixels so a swinging arm keeps a strip of shoulder/torso skin under it
    instead of opening a gap at the armpit (measured defect).
    """
    h, w = alpha.shape
    yy, xx = np.mgrid[0:h, 0:w]
    xx = xx.astype(np.float32)
    yy = yy.astype(np.float32)
    solid = alpha > 32

    best = np.full((h, w), np.inf, dtype=np.float32)
    label = np.full((h, w), -1, dtype=np.int16)
    names = list(segments.keys())

    # centre line: the trunk bone (named "torso" in the template rig, "spine" in
    # the A-pose rig); fall back to the segment with the smallest |dx|.
    trunk = None
    for cand in ("torso", "spine", "chest", "hip"):
        if cand in segments:
            trunk = cand
            break
    if trunk is None:
        trunk = min(segments, key=lambda k: abs(segments[k][2] - segments[k][0]))
    cx = segments[trunk][0]
    y_shoulder_line = min((v[1] for k, v in segments.items()
                           if k.startswith("shoulder_")), default=600)

    for i, name in enumerate(names):
        ax, ay, bx, by = segments[name]
        d = seg_distance(xx, yy, ax, ay, bx, by).astype(np.float32)
        # side gating for limbs
        if side_split and name.endswith("_l"):
            d = np.where(xx < cx, d, np.inf)
        if side_split and name.endswith("_r"):
            d = np.where(xx >= cx, d, np.inf)
        closer = d < best
        best = np.where(closer, d, best)
        label = np.where(closer, np.int16(i), label)

    masks = {}
    for i, name in enumerate(names):
        m = (label == i) & solid
        if m.any():
            masks[name] = m

    # Hair is a COLOUR region, not a bone region: silver strands run over the
    # shoulders and torso, so nearest-bone assignment scatters them into head,
    # neck and spine. Re-cut by brightness so one hair bone drives one part.
    if "hair" in segments or True:
        rgb = rgba_rgb
        if rgb is not None:
            bright = rgb.mean(axis=2) > 150
            # silver = bright AND low saturation (hair, not skin/white cloth)
            mx = rgb.max(axis=2).astype(np.float32)
            mn = rgb.min(axis=2).astype(np.float32)
            sat = (mx - mn) / np.maximum(mx, 1.0)
            # tighter: silver hair is bright AND very low saturation; the face
            # and the white bodysuit highlights fall outside this band
            hair_px = bright & (sat < 0.10) & solid
            if hair_px.sum() > 2000:
                # Only take hair pixels that are NOT the face/skin: skin has a
                # warm hue, hair is neutral silver. Also keep the taken region
                # connected to the top of the head so stray bright specks on the
                # body are not stolen (that is what punched a hole in the head).
                head_region = masks.get("head", np.zeros_like(solid))
                above_shoulder = np.zeros_like(solid)
                above_shoulder[: int(y_shoulder_line), :] = True
                take = hair_px & (head_region | above_shoulder)
                for k in list(masks):
                    masks[k] = masks[k] & ~take
                masks["hair"] = take

    # Guarantee full coverage: any silhouette pixel no part claimed is handed to
    # the nearest claimed pixel. Without this, colour-based hair extraction and
    # short bone segments both punch holes (measured 28k px in the head band).
    owned = np.zeros_like(solid)
    for m in masks.values():
        owned |= m
    missing = solid & ~owned
    if missing.any() and masks:
        # multi-source BFS by iterative dilation: cheap and exact for a 2048 grid
        filled = owned.copy()
        names_arr = list(masks.keys())
        label = np.zeros(solid.shape, dtype=np.int16)
        for i, n in enumerate(names_arr, 1):
            label[masks[n]] = i
        while True:
            newly = missing & ~filled
            if not newly.any():
                break
            shifted = np.zeros_like(label)
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                src = np.roll(np.roll(label, dy, axis=0), dx, axis=1)
                take = (shifted == 0) & (src != 0) & newly
                shifted[take] = src[take]
            grew = shifted != 0
            if not grew.any():
                break
            label[grew] = shifted[grew]
            filled |= grew
        for i, n in enumerate(names_arr, 1):
            masks[n] = masks[n] | (label == i) & missing
        owned = filled

    if arm_grow > 0:
        # grow each arm part toward the torso so the armpit keeps coverage
        for side in ("l", "r"):
            arm = np.zeros_like(solid)
            for name in (f"arm_upper_{side}", f"arm_fore_{side}", f"hand_{side}"):
                if name in masks:
                    arm |= masks[name]
            grown = arm.copy()
            for _ in range(arm_grow):
                shifted = np.zeros_like(grown)
                shifted[1:, :] |= grown[:-1, :]
                shifted[:-1, :] |= grown[1:, :]
                shifted[:, 1:] |= grown[:, :-1]
                shifted[:, :-1] |= grown[:, 1:]
                grown |= shifted
            grown &= solid
            # give the grown ring to the arm parts, taken from the torso
            ring = grown & ~arm
            if not ring.any():
                continue
            upper_sel = np.zeros_like(solid)
            upper_sel[: int(segments[f"arm_upper_{side}"][3]), :] = True
            for name in (f"arm_upper_{side}", f"arm_fore_{side}", f"hand_{side}"):
                if name in masks:
                    masks[name] = masks[name] | (ring & upper_sel)
            if trunk in masks:
                masks[trunk] = masks[trunk] & ~(ring & upper_sel)
    return masks


def save_parts(rgba: np.ndarray, masks: dict, out_dir: str) -> list:
    os.makedirs(out_dir, exist_ok=True)
    saved = []
    for name, m in masks.items():
        out = rgba.copy()
        out[:, :, 3] = np.where(m, rgba[:, :, 3], 0)
        Image.fromarray(out, "RGBA").save(os.path.join(out_dir, name + ".png"))
        saved.append(name)
    return saved


def draw_debug(rgba: np.ndarray, masks: dict, segments: dict, out_path: str):
    base = Image.fromarray(rgba, "RGBA").convert("RGB")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    palette = [(255, 80, 80), (80, 200, 255), (255, 220, 80), (120, 255, 120),
               (255, 120, 255), (120, 160, 255), (255, 170, 60), (60, 255, 200)]
    arr = np.array(overlay)
    for i, (name, m) in enumerate(masks.items()):
        col = palette[i % len(palette)]
        edge = np.zeros_like(m)
        edge[1:, :] |= m[1:, :] & ~m[:-1, :]
        edge[:-1, :] |= m[:-1, :] & ~m[1:, :]
        edge[:, 1:] |= m[:, 1:] & ~m[:, :-1]
        edge[:, :-1] |= m[:, :-1] & ~m[:, 1:]
        arr[edge] = (*col, 235)
    overlay = Image.fromarray(arr, "RGBA")
    base = base.convert("RGBA")
    base.alpha_composite(overlay)
    d = ImageDraw.Draw(base)
    for name, (ax, ay, bx, by) in segments.items():
        d.line([(ax, ay), (bx, by)], fill=(255, 0, 0, 255), width=4)
    base.convert("RGB").save(out_path)


def segments_from_bones(rig: dict) -> dict:
    """Bone name -> segment, using each bone's origin and its first child's origin."""
    bones = {b["name"]: b for b in rig["bones"]}
    children: dict = {}
    for b in rig["bones"]:
        p = b["parent"]
        if p:
            children.setdefault(p, []).append(b)
    segs = {}
    for name, b in bones.items():
        if name in ("root", "hip"):
            continue
        if name in ("chest",):
            continue
        if name.startswith("shoulder_"):
            # clavicle: from the spine centreline out to the shoulder joint, so
            # the trapezius band is actually owned (a zero-length segment leaves
            # a hole measured at ~28k px)
            sp = bones.get("spine") or bones.get("chest")
            x_in = sp["x"] if sp else b["x"]
            segs[name] = (x_in, b["y"], b["x"], b["y"])
            continue
        if name == "neck":
            # Neck is a short collar band between the head bone and the shoulder
            # line. Its natural segment (neck origin -> head origin) is only ~35px
            # yet still swallows the whole head because the head's own tail runs
            # upward from the same point; keep neck a SHORT segment anchored at
            # the shoulder line instead so the head keeps its pixels.
            # extend 45px ABOVE the head bone's origin (smaller y), which is the
            # collar band; anchoring at head.y alone leaves neck a 35px stub that
            # still steals head pixels via the nearest-segment rule.
            hb = bones.get("head")
            y_top = (hb["y"] - 45) if hb else (b["y"] - 45)
            segs[name] = (b["x"], b["y"], b["x"], y_top)
            continue
        kids = children.get(name)
        if kids:
            k = kids[0]
            segs[name] = (b["x"], b["y"], k["x"], k["y"])
            continue
        # leaf bones (head/hand/foot) need a synthetic tail so they own pixels;
        # extend along the parent's direction by the parent's own length.
        parent = bones.get(b.get("parent") or "")
        if parent is None:
            continue
        dx = b["x"] - parent["x"]
        dy = b["y"] - parent["y"]
        if name in ("head",):
            # head owns everything above the neck: give it a long tail upward
            segs[name] = (b["x"], b["y"], b["x"], max(0, b["y"] - 220))
        elif name.startswith("hand"):
            segs[name] = (b["x"], b["y"], b["x"] + int(dx * 0.8), b["y"] + int(dy * 0.8))
        elif name.startswith("foot"):
            segs[name] = (b["x"], b["y"], b["x"], min(bones[name]["y"] + 120,
                                                    bones[name]["y"] + 120))
        else:
            segs[name] = (b["x"], b["y"], b["x"] + dx, b["y"] + dy)
    return segs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--body", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--rig", default=None, help="existing rig.json to update in place")
    ap.add_argument("--arm-grow", type=int, default=18,
                    help="dilate arm masks inward (px) to keep the armpit covered")
    args = ap.parse_args(argv)

    rgba = np.array(Image.open(args.body).convert("RGBA"))
    alpha = rgba[:, :, 3]
    lm = find_landmarks(alpha)

    segments = None
    if args.rig and os.path.exists(args.rig):
        rig = json.load(open(args.rig, encoding="utf-8"))
        if "geometry" in rig:
            geom = rig["geometry"]
            segments = build_segments(lm, geom, alpha)
        else:
            # A-pose rigs (rig_apose.py) carry joints on the bones themselves:
            # each bone spans from its own origin to its child's origin.
            segments = segments_from_bones(rig)
    if segments is None:
        from rig_split import cut_masks
        _, geom = cut_masks(alpha, lm)
        segments = build_segments(lm, geom, alpha)
    masks = assign_parts(alpha, segments, arm_grow=args.arm_grow,
                         rgba_rgb=rgba[:, :, :3].astype(np.int16))
    parts_dir = os.path.join(args.out, "parts")
    saved = save_parts(rgba, masks, parts_dir)

    coverage = {n: round(float(m.sum()) / max(1, int((alpha > 32).sum())), 4)
                for n, m in masks.items()}
    print("PARTS", len(saved), "COVERAGE_SUM", round(sum(coverage.values()), 4))
    print("SEGMENTS", json.dumps({k: [round(v, 1) for v in vals]
                                  for k, vals in segments.items()}, ensure_ascii=False))
    draw_debug(rgba, masks, segments, os.path.join(args.out, "bone_split_debug.png"))

    if args.rig and os.path.exists(args.rig):
        rig = json.load(open(args.rig, encoding="utf-8"))
        rig["parts"] = saved
        rig["part_coverage"] = coverage
        rig["segments"] = {k: [round(v, 1) for v in vals] for k, vals in segments.items()}
        for b in rig["bones"]:
            if b["name"] in segments:
                ax, ay, bx, by = segments[b["name"]]
                # The clavicle SEGMENT starts at the spine (so it owns the
                # trapezius band), but the BONE must stay at the shoulder joint.
                # Writing the segment origin into the bone moved the joint to the
                # body centre (gate: 141px lateral error).
                if b["name"].startswith("shoulder_"):
                    b["x"], b["y"] = int(round(bx)), int(round(by))
                else:
                    b["x"], b["y"] = int(round(ax)), int(round(ay))
        # Overlay and extremity bones sit at their own part centroid so the
        # joint really lands inside the part it drives; must run AFTER the loop
        # above. Feet in particular: pivoting at a bone x that differs from the
        # foot's centroid swings the shoe off the ankle.
        for overlay in ("hair", "hem", "foot_l", "foot_r"):
            if overlay in masks and masks[overlay].any():
                oy, ox = np.where(masks[overlay])
                for b in rig["bones"]:
                    if b["name"] == overlay:
                        b["x"], b["y"] = int(ox.mean()), int(oy.mean())
        with open(args.rig, "w", encoding="utf-8") as f:
            json.dump(rig, f, indent=2, ensure_ascii=False)
            f.write("\n")
        print("RIG_UPDATED", args.rig)
    print("BONE_SPLIT_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
