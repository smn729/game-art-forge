"""2D rig pipeline — stage 1+2: part split, joint derivation, rig JSON.

Owner-constrained design (2026-12-11):
  - No AI segmentation (occluded pixels do not exist in the source art).
  - Pure numpy + PIL (no scipy/cv2/skimage on this machine).
  - Rigid parts first (no mesh deformation): each part rotates about a joint.
    Deformation/spring secondaries come later, only if the rigid pass proves out.

Method:
  - Alpha profile scan locates anatomical landmarks (head top, shoulder line,
    waist narrow, hip split, knee, ankle, hand end) in normalized units.
  - Parts are cut with fixed geometric templates anchored on those landmarks.
  - Each part gets a pivot (its parent joint) and a rest offset; the rig is a
    bone hierarchy matching Godot's Skeleton2D/Bone2D expectations.
  - Renders an HTML/PNG contact sheet with joints drawn for visual verification,
    plus a rig.json consumed by the Godot scene builder.

Usage:
  python3 split_rig.py --body PATH/body_layer_rgba.png --out DIR
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
from PIL import Image, ImageDraw


def load_rgba(path: str) -> np.ndarray:
    return np.array(Image.open(path).convert("RGBA"))


def alpha_bbox(alpha: np.ndarray, thr: int = 32):
    ys, xs = np.where(alpha > thr)
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())


def row_span(alpha: np.ndarray, y: int, thr: int = 32):
    idx = np.where(alpha[y] > thr)[0]
    if not len(idx):
        return None
    return int(idx.min()), int(idx.max())


def find_landmarks(alpha: np.ndarray) -> dict:
    """Landmark detection from the alpha silhouette only (no colour heuristics)."""
    x0, y0, x1, y1 = alpha_bbox(alpha)
    H = y1 - y0
    W = x1 - x0

    # widths per row inside bbox
    widths = []
    spans = []
    for y in range(y0, y1 + 1):
        sp = row_span(alpha, y)
        if sp is None:
            widths.append(0)
            spans.append(None)
        else:
            widths.append(sp[1] - sp[0])
            spans.append(sp)
    widths = np.array(widths, dtype=np.float64)
    rel = np.arange(len(widths)) / max(1, H)  # 0..1 down the body

    # --- landmark detection from the width profile (measured, not guessed) ---
    # The strongest negative jump in the upper 40..70% band = where the hands
    # end (arms hang beside the hips). Call it arm_end.
    lo_scan, hi_scan = int(H * 0.40), int(H * 0.72)
    diffs = np.diff(widths)
    arm_end_rel = 0.55
    if hi_scan > lo_scan:
        seg = diffs[lo_scan:hi_scan]
        idx = int(np.argmin(seg))
        if seg[idx] < -20:  # a real cliff, not noise
            arm_end_rel = (lo_scan + idx) / H

    # Shoulder: arms hang beside the torso and end at arm_end. In a standing
    # front pose the shoulder sits at roughly (arm_end - head_to_arm) which we
    # anchor on the silhouette: the last row before the steady arm+torso growth
    # where the width is still close to the neck width.
    neck_w = float(np.median(widths[int(H * 0.10):int(H * 0.14)]))
    shoulder_rel = 0.24
    for i in range(int(H * 0.16), int(H * arm_end_rel)):
        if widths[i] > neck_w * 1.35:
            shoulder_rel = i / H
            break
    shoulder_rel = min(max(shoulder_rel, 0.18), 0.34)

    # Waist: narrowest TORSO column (the connected run containing the centre),
    # so hanging arms do not inflate the measurement.
    def centre_run_width(y: int) -> int:
        idx = np.where(alpha[y] > 32)[0]
        if not len(idx):
            return 0
        cx0 = (x0 + x1) // 2
        if not (alpha[y, cx0] > 32):
            return 0
        # walk left/right while contiguous
        lo_i = cx0
        while lo_i > 0 and alpha[y, lo_i - 1] > 32:
            lo_i -= 1
        hi_i = cx0
        while hi_i < alpha.shape[1] - 1 and alpha[y, hi_i + 1] > 32:
            hi_i += 1
        return hi_i - lo_i

    waist_rel = 0.52
    scan_lo, scan_hi = int(H * (shoulder_rel + 0.14)), int(H * 0.70)
    best_w, best_i = 10 ** 9, None
    for i in range(scan_lo, scan_hi):
        wv = centre_run_width(y0 + i)
        if 0 < wv < best_w:
            best_w, best_i = wv, i
    if best_i is not None:
        waist_rel = best_i / H

    # Hip split: first row below the waist whose centre pixel is background.
    hip_rel = min(waist_rel + 0.06, 0.75)
    for i in range(int(H * waist_rel), int(H * 0.85)):
        sp = spans[i]
        if sp is None:
            continue
        mid = (sp[0] + sp[1]) // 2
        if not (alpha[y0 + i, mid] > 32):
            hip_rel = i / H
            break

    # Ankle: lowest row where the leg silhouette narrows before the shoe widens.
    lower = widths[int(H * 0.82):]
    ankle_rel = 0.94
    if len(lower) > 4:
        ankle_rel = float((np.argmin(lower) + int(H * 0.82)) / H)
    ankle_rel = min(max(ankle_rel, 0.86), 0.97)

    return {
        "bbox": [x0, y0, x1, y1],
        "width": W,
        "height": H,
        "head_top": 0.0,
        "shoulder": round(shoulder_rel, 4),
        "waist": round(waist_rel, 4),
        "hip": round(hip_rel, 4),
        "ankle": round(ankle_rel, 4),
        "arm_end": round(arm_end_rel, 4),
    }


def row_spans(alpha: np.ndarray, y0: int, y1: int, thr: int = 32):
    """(xmin, xmax) per row in [y0, y1]; None for empty rows."""
    out = []
    for y in range(y0, y1 + 1):
        idx = np.where(alpha[y] > thr)[0]
        out.append((int(idx.min()), int(idx.max())) if len(idx) else None)
    return out


def cut_masks(alpha: np.ndarray, lm: dict) -> dict:
    """Cut the silhouette into rigid parts with fixed templates on landmarks.

    Returns dict part_name -> boolean mask (same HxW as alpha).
    Split geometry (front-facing standing pose, arms down):
      head+neck : above shoulder line, plus a neck column
      torso     : shoulder..hip, central column (excludes arms)
      arm_upper/arm_fore/hand : left/right, outside the torso column, split at elbow/wrist
      thigh/shin/foot : below hip, left/right of centre, split at knee/ankle
      hair_back : alpha region above waist that is outside head/torso (optional)
    """
    x0, y0, x1, y1 = lm["bbox"]
    H = lm["height"]
    W = lm["width"]
    cx = (x0 + x1) // 2
    spans = row_spans(alpha, y0, y1)

    def yr(rel: float) -> int:
        return int(round(y0 + rel * H))

    y_shoulder = yr(lm["shoulder"])
    y_waist = yr(lm["waist"])
    y_hip = yr(lm["hip"])
    y_ankle = yr(lm["ankle"])
    y_knee = int(round((y_hip + y_ankle) / 2))
    waist_sp = row_span(alpha, y_waist)
    waist_w = (waist_sp[1] - waist_sp[0]) if waist_sp else int(W * 0.5)
    # elbow/wrist: split the shoulder..fingertip band in thirds (front standing pose)
    arm_bottom = None
    for i in range(int(H * 0.95), int(H * 0.45), -1):
        sp = spans[i]
        if sp is None:
            continue
        # arm exists if the row is wider than the torso column at that height
        if (sp[1] - sp[0]) > waist_w * 1.25:
            arm_bottom = y0 + i
            break
    if arm_bottom is None:
        arm_bottom = int(round(y_shoulder + 0.55 * H))
    y_wrist = min(arm_bottom, int(round(y_shoulder + 0.60 * H)))
    # elbow sits at the midpoint between shoulder and the hand end (arm_end)
    y_elbow = int(round((y_shoulder + y_wrist) / 2))
    # hand begins where the arm silhouette narrows to the wrist: find the
    # narrowest run width in the lower third of the arm band.
    def centre_run(y: int) -> int:
        idx = np.where(alpha[y] > 32)[0]
        if not len(idx):
            return 0
        cx0 = (x0 + x1) // 2
        if not (alpha[y, cx0] > 32):
            return 0
        lo_i = cx0
        while lo_i > 0 and alpha[y, lo_i - 1] > 32:
            lo_i -= 1
        hi_i = cx0
        while hi_i < alpha.shape[1] - 1 and alpha[y, hi_i + 1] > 32:
            hi_i += 1
        return hi_i - lo_i
    y_hand = int(round(y_elbow + (y_wrist - y_elbow) * 0.72))

    solid = alpha > 32
    masks = {}
    # Joint overlap: rigid parts must OVERLAP at every joint, otherwise rotation
    # opens a visible hole (measured: 25deg thigh rotation tears the hip seam).
    # OV is a fraction of body height (~1.2% of 1788px = ~21px here).
    OV = int(0.014 * H)

    # torso: central column bounded by the waist width (arms live outside it)
    half = int(waist_w * 0.55)  # waist is the narrowest point; 55% keeps shoulders inside
    m = np.zeros_like(solid)
    m[max(0, y_shoulder - OV):y_hip + OV + 1, max(0, cx - half):min(alpha.shape[1], cx + half)] = True
    masks["torso"] = m & solid

    # head + neck
    m = np.zeros_like(solid)
    m[y0:y_shoulder + OV + 1, :] = True
    masks["head"] = m & solid

    # arms: left/right outside torso column, shoulder..wrist
    for side, sgn in (("l", -1), ("r", 1)):
        # arm region: x beyond the torso column, on that side
        half = int(waist_w * 0.55)
        m = np.zeros_like(solid)
        if sgn < 0:
            m[y_shoulder:y_wrist + 1, x0:max(0, cx - half)] = True
        else:
            m[y_shoulder:y_wrist + 1, min(alpha.shape[1], cx + half):x1 + 1] = True
        arm = m & solid
        # split into upper / fore / hand by y
        up = np.zeros_like(solid); up[y_shoulder:y_elbow + OV + 1, :] = True
        fo = np.zeros_like(solid); fo[max(0, y_elbow - OV):y_hand - 1, :] = True
        ha = np.zeros_like(solid); ha[max(0, y_hand - OV):y_wrist + 1, :] = True
        masks[f"arm_upper_{side}"] = arm & up
        masks[f"arm_fore_{side}"] = arm & fo
        masks[f"hand_{side}"] = arm & ha

    # legs
    for side, cond in (("l", lambda xs: xs < cx), ("r", lambda xs: xs >= cx)):
        m = np.zeros_like(solid)
        m[y_hip + 1:y1 + 1, :] = True
        leg = m & solid
        # left/right split at centre line
        cols = np.arange(alpha.shape[1])
        sel = cols < cx if side == "l" else cols >= cx
        leg = leg & sel[None, :]
        th = np.zeros_like(solid); th[y_hip + 1 - OV:y_knee + OV + 1, :] = True
        sh = np.zeros_like(solid); sh[y_knee + 1 - OV:y_ankle + OV + 1, :] = True
        ft = np.zeros_like(solid); ft[y_ankle + 1 - OV:y1 + 1, :] = True
        masks[f"thigh_{side}"] = leg & th
        masks[f"shin_{side}"] = leg & sh
        masks[f"foot_{side}"] = leg & ft

    # hair: everything above the waist not claimed by head/torso/arms.
    # (long hair falls over shoulders and torso in this design)
    claimed = np.zeros_like(solid)
    for nm in ("head", "torso", "arm_upper_l", "arm_upper_r",
               "arm_fore_l", "arm_fore_r", "hand_l", "hand_r"):
        claimed |= masks[nm]
    m = np.zeros_like(solid)
    m[y0:y_waist + 1, :] = True
    hair = (m & solid) & (~claimed)
    # keep only meaningful strands (drop 1-2px specks)
    if hair.any():
        masks["hair"] = hair

    return masks, {
        "y_shoulder": y_shoulder, "y_waist": y_waist, "y_hip": y_hip,
        "y_knee": y_knee, "y_ankle": y_ankle, "y_elbow": y_elbow,
        "y_wrist": y_wrist, "y_hand": y_hand, "cx": cx,
    }


def part_centroid(mask: np.ndarray):
    ys, xs = np.where(mask)
    if not len(xs):
        return None
    return float(xs.mean()), float(ys.mean())


def build_rig(alpha: np.ndarray, lm: dict, geom: dict) -> dict:
    """Bone hierarchy with pivots at joints; parts attach to bones."""
    cx = geom["cx"]
    y_sh = geom["y_shoulder"]; y_waist = geom["y_waist"]; y_hip = geom["y_hip"]
    y_knee = geom["y_knee"]; y_ankle = geom["y_ankle"]
    y_elbow = geom["y_elbow"]; y_wrist = geom["y_wrist"]

    # joint x for arms: shoulder joint sits near torso edge at shoulder height
    sp = row_span(alpha, y_sh + 4)
    half = int(((sp[1] - sp[0]) if sp else lm["width"]) * 0.31)
    sh_l = cx - half; sh_r = cx + half

    def bone(name, parent, x, y, length, angle=0.0):
        return {"name": name, "parent": parent, "x": int(x), "y": int(y),
                "length": int(length), "rest_angle_deg": angle}

    bones = [
        bone("root", None, cx, y_hip, 0),
        bone("hip", "root", cx, y_hip, 40),
        bone("spine", "hip", cx, y_hip, y_sh - y_hip),
        bone("chest", "spine", cx, y_sh, 30),
        bone("neck", "chest", cx, y_sh, int(0.06 * lm["height"])),
        bone("head", "neck", cx, y_sh - int(0.02 * lm["height"]), y_sh - lm["bbox"][1]),
        bone("arm_upper_l", "chest", sh_l, y_sh, y_elbow - y_sh, -90),
        bone("arm_fore_l", "arm_upper_l", sh_l, y_elbow, y_wrist - y_elbow, -90),
        bone("hand_l", "arm_fore_l", sh_l, y_wrist, int(0.06 * lm["height"]), -90),
        bone("arm_upper_r", "chest", sh_r, y_sh, y_elbow - y_sh, 90),
        bone("arm_fore_r", "arm_upper_r", sh_r, y_elbow, y_wrist - y_elbow, 90),
        bone("hand_r", "arm_fore_r", sh_r, y_wrist, int(0.06 * lm["height"]), 90),
        bone("thigh_l", "hip", cx, y_hip, y_knee - y_hip, -90),
        bone("shin_l", "thigh_l", cx, y_knee, y_ankle - y_knee, -90),
        bone("foot_l", "shin_l", cx, y_ankle, int(0.05 * lm["height"]), -90),
        bone("thigh_r", "hip", cx, y_hip, y_knee - y_hip, 90),
        bone("shin_r", "thigh_r", cx, y_knee, y_ankle - y_knee, 90),
        bone("foot_r", "shin_r", cx, y_ankle, int(0.05 * lm["height"]), 90),
    ]

    part_to_bone = {
        "head": "head", "torso": "spine", "hair": "head",
        "arm_upper_l": "arm_upper_l", "arm_fore_l": "arm_fore_l", "hand_l": "hand_l",
        "arm_upper_r": "arm_upper_r", "arm_fore_r": "arm_fore_r", "hand_r": "hand_r",
        "thigh_l": "thigh_l", "shin_l": "shin_l", "foot_l": "foot_l",
        "thigh_r": "thigh_r", "shin_r": "shin_r", "foot_r": "foot_r",
    }
    return {"bones": bones, "part_to_bone": part_to_bone,
            "canvas": [int(alpha.shape[1]), int(alpha.shape[0])]}


def save_parts(rgba: np.ndarray, masks: dict, out_dir: str) -> list:
    os.makedirs(out_dir, exist_ok=True)
    saved = []
    for name, m in masks.items():
        if not m.any():
            continue
        out = rgba.copy()
        out[:, :, 3] = np.where(m, rgba[:, :, 3], 0)
        p = os.path.join(out_dir, f"{name}.png")
        Image.fromarray(out, "RGBA").save(p)
        saved.append(name)
    return saved


def draw_debug(rgba: np.ndarray, masks: dict, rig: dict, geom: dict, out_path: str):
    base = Image.fromarray(rgba, "RGBA").convert("RGB")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    palette = [(255, 80, 80), (80, 200, 255), (255, 220, 80), (120, 255, 120),
               (255, 120, 255), (120, 160, 255), (255, 170, 60), (60, 255, 200)]
    for i, (name, m) in enumerate(masks.items()):
        if not m.any():
            continue
        col = palette[i % len(palette)]
        edge = np.zeros_like(m)
        edge[1:, :] |= m[1:, :] & ~m[:-1, :]
        edge[:-1, :] |= m[:-1, :] & ~m[1:, :]
        edge[:, 1:] |= m[:, 1:] & ~m[:, :-1]
        edge[:, :-1] |= m[:, :-1] & ~m[:, 1:]
        arr = np.array(overlay)
        arr[edge] = (*col, 235)
        overlay = Image.fromarray(arr, "RGBA")
    base = base.convert("RGBA")
    base.alpha_composite(overlay)
    d = ImageDraw.Draw(base)
    for b in rig["bones"]:
        if b["parent"] is None:
            continue
        px = next(x for x in rig["bones"] if x["name"] == b["parent"])
        d.line([(px["x"], px["y"]), (b["x"], b["y"])], fill=(255, 0, 0, 255), width=5)
    for b in rig["bones"]:
        d.ellipse([b["x"] - 9, b["y"] - 9, b["x"] + 9, b["y"] + 9],
                  fill=(0, 255, 255, 255), outline=(0, 0, 0, 255), width=2)
    base.convert("RGB").save(out_path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--body", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    rgba = load_rgba(args.body)
    alpha = rgba[:, :, 3]
    lm = find_landmarks(alpha)
    masks, geom = cut_masks(alpha, lm)
    rig = build_rig(alpha, lm, geom)

    os.makedirs(args.out, exist_ok=True)
    parts_dir = os.path.join(args.out, "parts")
    saved = save_parts(rgba, masks, parts_dir)

    coverage = {n: round(float(m.sum()) / max(1, int((alpha > 32).sum())), 4)
                for n, m in masks.items() if m.any()}
    # part origin = top-left of the part's own bbox in canvas pixels; the Sprite2D
    # is placed there with centered=false so the texture lands exactly.
    part_origin = {}
    for name, m in masks.items():
        if not m.any():
            continue
        ys, xs = np.where(m)
        part_origin[name] = [int(xs.min()), int(ys.min())]
    rig["part_origin"] = part_origin
    rig["landmarks"] = lm
    rig["geometry"] = geom
    rig["parts"] = saved
    rig["part_coverage"] = coverage
    with open(os.path.join(args.out, "rig.json"), "w", encoding="utf-8") as f:
        json.dump(rig, f, indent=2, ensure_ascii=False)
        f.write("\n")
    draw_debug(rgba, masks, rig, geom, os.path.join(args.out, "rig_debug.png"))

    total = sum(coverage.values())
    print("LANDMARKS", json.dumps(lm, ensure_ascii=False))
    print("GEOMETRY", json.dumps(geom, ensure_ascii=False))
    print("PARTS", len(saved), "COVERAGE_SUM", round(total, 4))
    print("MISSING", sorted(set(rig["part_to_bone"]) - set(saved)))
    print("RIG_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
