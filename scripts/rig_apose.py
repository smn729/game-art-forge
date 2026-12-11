"""2D rig — A-pose joint detection by tracking limb axes.

A standing arms-down pose has no gap between arm and torso, so any rotation
tears the armpit. The rigging input must be an A-pose (arms out, visible gap).
In an A-pose the arm is a separate connected run per row, so its centre traces
a straight line; fit that line and the shoulder/elbow/wrist fall out of it.

Pure numpy + PIL.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
from PIL import Image, ImageDraw


def runs_of(row, gap: int = 3):
    idx = np.where(row)[0]
    if not len(idx):
        return []
    out = []
    s = p = idx[0]
    for k in idx[1:]:
        if k - p > gap:
            out.append((int(s), int(p)))
            s = k
        p = k
    out.append((int(s), int(p)))
    return out


def track_arms(alpha, cx: int, y0: int, H: int):
    left, right = [], []
    for frac in np.arange(0.18, 0.52, 0.005):
        y = int(y0 + frac * H)
        if y >= alpha.shape[0]:
            break
        rs = runs_of(alpha[y] > 32)
        if len(rs) < 2:
            continue
        l, r = rs[0], rs[-1]
        mid_run = next((q for q in rs if q[0] <= cx <= q[1]), None)
        if mid_run is None:
            continue
        if l[1] < mid_run[0] - 2:
            left.append((y, (l[0] + l[1]) // 2))
        if r[0] > mid_run[1] + 2:
            right.append((y, (r[0] + r[1]) // 2))
    return left, right


def fit_line(pts):
    if len(pts) < 4:
        return None
    ys = np.array([p[0] for p in pts], dtype=np.float64)
    xs = np.array([p[1] for p in pts], dtype=np.float64)
    a, b = np.polyfit(ys, xs, 1)
    return float(a), float(b), float(ys.min()), float(ys.max())


def detect(alpha, alpha_rgb=None, rgb_ok: bool = False):
    ys, xs = np.where(alpha > 32)
    y0, y1 = int(ys.min()), int(ys.max())
    H = y1 - y0
    cx = int((xs.min() + xs.max()) // 2)

    left, right = track_arms(alpha, cx, y0, H)
    fl = fit_line(left)
    fr = fit_line(right)

    sh_l = left[0][0] if left else y0 + int(0.20 * H)
    sh_r = right[0][0] if right else y0 + int(0.20 * H)
    y_shoulder = min(sh_l, sh_r)

    # wrist: last tracked arm row MINUS the hand length, so the hand bone covers
    # the palm and the forearm bone stops at the wrist (measured on the art).
    y_arm_end = max(left[-1][0], right[-1][0]) if left and right else y0 + int(0.44 * H)
    y_wrist = int(y_arm_end - 0.045 * H)
    y_elbow = (y_shoulder + y_wrist) // 2

    def x_at(fit, y):
        if fit is None:
            return cx
        a, b, _, _ = fit
        return int(round(a * y + b))

    sh_x_l, sh_x_r = x_at(fl, y_shoulder), x_at(fr, y_shoulder)
    el_x_l, el_x_r = x_at(fl, y_elbow), x_at(fr, y_elbow)
    # wrist x: the hand's own centroid at that height (the fitted line
    # extrapolates past the palm and lands outside the limb)
    def hand_x(side: str, yc):
        """Centroid of the OUTERMOST connected run (the hand), not the whole row."""
        vals = []
        for yy in range(max(0, yc - 25), min(alpha.shape[0], yc + 25)):
            rs = runs_of(alpha[yy] > 32)
            if not rs:
                continue
            run = rs[0] if side == "l" else rs[-1]
            # the hand run must be clearly outboard of the torso
            if side == "l" and run[1] < cx - 20:
                vals.append((run[0] + run[1]) / 2)
            elif side == "r" and run[0] > cx + 20:
                vals.append((run[0] + run[1]) / 2)
        return int(round(float(np.mean(vals)))) if vals else None

    wr_l = hand_x("l", y_wrist)
    wr_r = hand_x("r", y_wrist)
    wr_x_l = wr_l if wr_l is not None else x_at(fl, y_wrist)
    wr_x_r = wr_r if wr_r is not None else x_at(fr, y_wrist)

    widths = []
    for y in range(y0, y1 + 1):
        rs = runs_of(alpha[y] > 32)
        widths.append(sum(b - a for a, b in rs))
    w = np.array(widths, dtype=np.float64)
    # knee: per-side run width minimum between hip and ankle
    best = (1 << 30, int(0.80 * H))
    for yy in range(int(0.62 * H), int(0.90 * H)):
        rs = runs_of(alpha[y0 + yy] > 32)
        side_runs = [q for q in rs if (q[1] - q[0]) < 0.18 * (xs.max() - xs.min())]
        if not side_runs:
            continue
        wid = min(q[1] - q[0] for q in side_runs)
        if wid < best[0]:
            best = (wid, yy)
    y_knee = y0 + best[1]
    y_ankle = y0 + int(0.94 * H)
    y_hip = y0 + int(0.60 * H)

    def leg_center(side: str, ya: int, yb: int) -> int:
        vals = []
        for y in range(ya, yb):
            idx = np.where(alpha[y] > 32)[0]
            idx = idx[idx < cx] if side == "l" else idx[idx >= cx]
            if len(idx):
                vals.append(idx.mean())
        return int(round(float(np.mean(vals)))) if vals else cx

    leg_x = {}
    for side in ("l", "r"):
        leg_x[side] = {
            "hip": leg_center(side, y_hip, (y_hip + y_knee) // 2),
            "knee": leg_center(side, y_knee - 40, y_knee + 40),
            "ankle": leg_center(side, y_ankle - 30, y_ankle + 30),
        }

    # hair centroid (bright, low-saturation pixels) for the hair bone
    hair_cx, hair_cy = cx, ys - int(0.02 * H)
    if rgb_ok:
        rgb = alpha_rgb
        bright = rgb.mean(axis=2) > 150
        mx = rgb.max(axis=2).astype(np.float32)
        mn = rgb.min(axis=2).astype(np.float32)
        sat = (mx - mn) / np.maximum(mx, 1.0)
        hp = bright & (sat < 0.10) & (alpha > 32)
        if hp.sum() > 2000:
            hy, hx = np.where(hp)
            hair_cx, hair_cy = int(hx.mean()), int(hy.mean())

    return {
        "cx": cx, "y0": y0, "y1": y1, "height": H,
        "hair_cx": hair_cx, "hair_cy": hair_cy,
        "y_shoulder": y_shoulder, "y_hip": y_hip, "y_knee": y_knee,
        "y_ankle": y_ankle, "y_elbow": y_elbow, "y_wrist": y_wrist,
        "sh_l": (sh_x_l, y_shoulder), "sh_r": (sh_x_r, y_shoulder),
        "el_l": (el_x_l, y_elbow), "el_r": (el_x_r, y_elbow),
        "wr_l": (wr_x_l, y_wrist), "wr_r": (wr_x_r, y_wrist),
        "leg_x": leg_x,
        "arm_fit_l": fl, "arm_fit_r": fr,
    }


def build_rig(info):
    cx = info["cx"]
    ys, yh, yk, ya = (info["y_shoulder"], info["y_hip"],
                      info["y_knee"], info["y_ankle"])


    def bone(name, parent, x, y, angle=0.0):
        return {"name": name, "parent": parent, "x": int(x), "y": int(y),
                "length": 0, "rest_angle_deg": angle}

    bones = [
        bone("root", None, cx, yh),
        bone("hip", "root", cx, yh),
        bone("spine", "hip", cx, yh),
        bone("chest", "spine", cx, ys),
        bone("shoulder_l", "chest", info["sh_l"][0], info["sh_l"][1]),
        bone("shoulder_r", "chest", info["sh_r"][0], info["sh_r"][1]),
        bone("neck", "chest", cx, ys),
        bone("head", "neck", cx, ys - int(0.02 * info["height"])),
        # secondary bones: hair follows the head, hem follows the hips
        # hair: place the bone at the hair region's centroid so the joint sits
        # inside the hair part (gate: nearest part pixel <= 12px)
        bone("hair", "head", int(info.get("hair_cx", cx)),
             int(info.get("hair_cy", ys - int(0.02 * info["height"])))),
        # hem hangs off the SPINE (not the hip): the skirt must inherit the
        # torso transform so the robe stays continuous at the waist, while the
        # hem bone adds its own lagged swing on top.
        bone("hem", "spine", cx, yh),
        bone("arm_upper_l", "shoulder_l", info["sh_l"][0], info["sh_l"][1]),
        bone("arm_fore_l", "arm_upper_l", info["el_l"][0], info["el_l"][1]),
        bone("hand_l", "arm_fore_l", info["wr_l"][0], info["wr_l"][1]),
        bone("arm_upper_r", "shoulder_r", info["sh_r"][0], info["sh_r"][1]),
        bone("arm_fore_r", "arm_upper_r", info["el_r"][0], info["el_r"][1]),
        bone("hand_r", "arm_fore_r", info["wr_r"][0], info["wr_r"][1]),
        bone("thigh_l", "hip", info["leg_x"]["l"]["hip"], yh),
        bone("shin_l", "thigh_l", info["leg_x"]["l"]["knee"], yk),
        bone("foot_l", "shin_l", info["leg_x"]["l"]["ankle"], ya),
        bone("thigh_r", "hip", info["leg_x"]["r"]["hip"], yh),
        bone("shin_r", "thigh_r", info["leg_x"]["r"]["knee"], yk),
        bone("foot_r", "shin_r", info["leg_x"]["r"]["ankle"], ya),
    ]
    part_to_bone = {
        "head": "head", "hair": "hair", "hem": "hem", "torso": "spine",
        "shoulder_l": "shoulder_l", "shoulder_r": "shoulder_r",
        "arm_upper_l": "arm_upper_l", "arm_fore_l": "arm_fore_l", "hand_l": "hand_l",
        "arm_upper_r": "arm_upper_r", "arm_fore_r": "arm_fore_r", "hand_r": "hand_r",
        "thigh_l": "thigh_l", "shin_l": "shin_l", "foot_l": "foot_l",
        "thigh_r": "thigh_r", "shin_r": "shin_r", "foot_r": "foot_r",
    }
    return {"bones": bones, "part_to_bone": part_to_bone}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--body", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)

    rgba = np.array(Image.open(args.body).convert("RGBA"))
    alpha = rgba[:, :, 3]
    info = detect(alpha, rgba[:, :, :3].astype(np.int16), True)
    rig = build_rig(info)
    rig["canvas"] = [int(alpha.shape[1]), int(alpha.shape[0])]
    rig["landmarks"] = {k: (list(v) if isinstance(v, tuple) else v)
                        for k, v in info.items() if k != "arm_fit"}
    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "rig.json"), "w", encoding="utf-8") as f:
        json.dump(rig, f, indent=2, ensure_ascii=False)
        f.write("\n")

    dbg = Image.fromarray(rgba, "RGBA").convert("RGB")
    d = ImageDraw.Draw(dbg)
    for b in rig["bones"]:
        if b["parent"]:
            p = next(x for x in rig["bones"] if x["name"] == b["parent"])
            d.line([(p["x"], p["y"]), (b["x"], b["y"])], fill=(255, 0, 0), width=5)
    for b in rig["bones"]:
        d.ellipse([b["x"] - 10, b["y"] - 10, b["x"] + 10, b["y"] + 10],
                  fill=(0, 255, 255), outline=(0, 0, 0), width=2)
    dbg.save(os.path.join(args.out, "apose_debug.png"))

    print("LANDMARKS", json.dumps(rig["landmarks"], ensure_ascii=False, default=str))
    print("APOSE_RIG_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
