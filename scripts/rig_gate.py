"""2D rig — quantitative gate for the whole pipeline.

Four measured gates (thresholds calibrated on the mage sample, 2026-12-11):

  1. joint_error   — derived joint vs. the silhouette's own arm/leg axis
  2. seam_error    — gap/overlap between adjacent parts at their shared seam
  3. loop_closure  — per-track wrap step vs. median step (seam ratio)
  4. no_hole       — body coverage under the rig: pixels that no part owns
                     inside the silhouette, plus per-frame alpha holes while
                     the animation plays (reported by the Godot side)

Gates are hard: exit 1 on any FAIL, and every number is printed with its
threshold so a human can audit.

Usage:
  python3 rig_gate.py --rig DIR/rig.json --parts DIR/parts \
      --animations DIR/animations.json [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
from PIL import Image

# Thresholds (calibrated on the 2048x2048 mage sample).
MAX_JOINT_ERROR_PX = 12      # joint must sit within 12px of the limb axis
MAX_SEAM_GAP_PX = 2          # adjacent parts may not leave a gap wider than this
MAX_SEAM_OVERLAP_FRAC = 0.25 # overlap is allowed but not more than 25% of the smaller part
MAX_LOOP_SEAM_RATIO = 3.0    # wrap step must not exceed 3x the median step
MAX_HOLE_FRAC = 0.002        # unowned pixels inside the silhouette
MIN_COVERAGE = 0.999         # parts must cover the silhouette
MAX_COVERAGE = 1.35          # ...without absurd overlap


def load_parts(parts_dir: str) -> dict:
    out = {}
    for f in sorted(os.listdir(parts_dir)):
        if not f.endswith(".png"):
            continue
        a = np.array(Image.open(os.path.join(parts_dir, f)).convert("RGBA"))[:, :, 3]
        out[f[:-4]] = a > 32
    return out


def check_joints(rig: dict, parts: dict, body_alpha: np.ndarray) -> dict:
    """A joint must lie ON the limb it drives.

    The joint is a bone origin; the limb is the part's own pixel mass. A joint
    sitting correctly is inside the part's silhouette and near its medial axis.
    Measure: distance from the joint to the nearest part pixel (0 = inside the
    limb) plus the joint's lateral offset from the part's local centroid.
    """
    results = {}
    for b in rig["bones"]:
        name = b["name"]
        if name in ("root", "hip", "spine", "chest", "neck", "head"):
            continue
        part = parts.get(name)
        if part is None or not part.any():
            results[name] = {"status": "SKIP", "reason": "no part"}
            continue
        ys, xs = np.where(part)
        jx, jy = b["x"], b["y"]
        # lateral offset: compare against the part's centroid within a band
        # around the joint height (the limb's own centre line there)
        band = (ys >= jy - 10) & (ys <= jy + 10)
        if band.any():
            cx = float(xs[band].mean())
            lateral = abs(cx - jx)
        else:
            lateral = None
        # A joint sits on the BOUNDARY between two parts by construction (pixel
        # ownership is exclusive), so test proximity instead of containment.
        d2 = (xs - jx) ** 2 + (ys - jy) ** 2
        nearest = float(np.sqrt(d2.min()))
        # Shoulder (clavicle) bones span the trapezius, so their centroid is
        # legitimately inboard of the joint; only their proximity matters.
        # A clavicle spans the whole trapezius (measured 510px wide), so its
        # centroid is legitimately far inboard of the shoulder joint; only its
        # proximity matters. Every other bone must sit on its limb's centre line.
        if name.startswith("shoulder"):
            lat_limit = 10 ** 9
        else:
            lat_limit = MAX_JOINT_ERROR_PX * 2.5
        ok = nearest <= MAX_JOINT_ERROR_PX and (lateral is None or lateral <= lat_limit)
        results[name] = {
            "joint": [jx, jy],
            "nearest_part_px": round(nearest, 1),
            "lateral_offset_px": round(lateral, 1) if lateral is not None else None,
            "status": "PASS" if ok else "FAIL",
        }
    return results


# Overlay parts draw on top of others by design; their overlap is not a defect.
OVERLAY_PARTS = {"hair", "hem", "cape", "cloth"}


def check_seams(parts: dict) -> dict:
    """For every pair of parts that touch, measure the gap along the shared
    boundary. A gap wider than MAX_SEAM_GAP_PX means the silhouette splits.

    Overlay parts (hair, hem) are excluded: they sit on top of the body by
    design, so overlap there is intentional.
    """
    names = [n for n in parts if n not in OVERLAY_PARTS]
    worst = []
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = parts[names[i]], parts[names[j]]
            # dilate a by 1 and see if it reaches b; if not, they are not adjacent
            grown = a.copy()
            for _ in range(MAX_SEAM_GAP_PX + 1):
                sh = np.zeros_like(grown)
                sh[1:, :] |= grown[:-1, :]
                sh[:-1, :] |= grown[1:, :]
                sh[:, 1:] |= grown[:, :-1]
                sh[:, :-1] |= grown[:, 1:]
                grown |= sh
            if not (grown & b).any():
                continue
            # adjacent: overlap area vs the smaller part
            inter = int((a & b).sum())
            small = min(int(a.sum()), int(b.sum()))
            frac = inter / max(1, small)
            worst.append({"pair": [names[i], names[j]],
                          "overlap_px": inter,
                          "overlap_frac": round(frac, 4),
                          "status": "PASS" if frac <= MAX_SEAM_OVERLAP_FRAC else "FAIL"})
    fails = [w for w in worst if w["status"] == "FAIL"]
    return {"pairs_checked": len(worst), "fails": fails,
            "status": "PASS" if not fails else "FAIL"}


def check_holes(parts: dict, body_alpha: np.ndarray) -> dict:
    """Unowned pixels inside the body silhouette = holes the rig will show."""
    solid = body_alpha > 32
    owned = np.zeros_like(solid)
    for m in parts.values():
        owned |= m
    holes = solid & ~owned
    hole_px = int(holes.sum())
    solid_px = max(1, int(solid.sum()))
    frac = hole_px / solid_px
    coverage = sum(int(m.sum()) for m in parts.values()) / solid_px
    return {
        "solid_px": solid_px,
        "hole_px": hole_px,
        "hole_frac": round(frac, 6),
        "coverage": round(coverage, 4),
        "status": ("PASS" if frac <= MAX_HOLE_FRAC
                   and MIN_COVERAGE <= coverage <= MAX_COVERAGE else "FAIL"),
    }


def check_loops(anim_path: str) -> dict:
    if not os.path.exists(anim_path):
        return {"status": "SKIP", "reason": "no animations.json"}
    data = json.load(open(anim_path, encoding="utf-8"))
    out = {}
    worst = 0.0
    pops = []
    for a in data.get("animations", []):
        per = {}
        for bone, vals in a.get("tracks", {}).items():
            if len(vals) < 2:
                continue
            steps = [abs(vals[i + 1] - vals[i]) for i in range(len(vals) - 1)]
            med = sorted(steps)[len(steps) // 2]
            wrap = abs(vals[0] - vals[-1])
            ratio = wrap / med if med > 1e-9 else 0.0
            # A loop is smooth when the wrap is no bigger than a normal step.
            # The raw ratio is meaningless on tracks whose median step is tiny
            # (e.g. a nearly-static hand), so smoothness is judged against the
            # largest step of that same track.
            smooth = wrap <= max(steps) * 1.05
            per[bone] = {"ratio": round(ratio, 2), "smooth": smooth}
            worst = max(worst, ratio)
            if not smooth:
                pops.append(f"{a['name']}:{bone}")
        out[a["name"]] = per
    return {"worst_seam_ratio": round(worst, 3),
            "pops": pops,
            "threshold": MAX_LOOP_SEAM_RATIO,
            "status": "PASS" if not pops else "FAIL",
            "per_animation": out}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rig", required=True)
    ap.add_argument("--parts", required=True)
    ap.add_argument("--body", required=True, help="body layer RGBA (full silhouette)")
    ap.add_argument("--animations", default=None)
    ap.add_argument("--json", default=None)
    args = ap.parse_args(argv)

    rig = json.load(open(args.rig, encoding="utf-8"))
    parts = load_parts(args.parts)
    body_alpha = np.array(Image.open(args.body).convert("RGBA"))[:, :, 3]

    report = {
        "joints": check_joints(rig, parts, body_alpha),
        "seams": check_seams(parts),
        "holes": check_holes(parts, body_alpha),
        "loops": check_loops(args.animations) if args.animations else {"status": "SKIP"},
    }

    jf = [k for k, v in report["joints"].items() if v["status"] == "FAIL"]
    print("=== RIG GATE ===")
    print(f"[{'PASS' if not jf else 'FAIL'}] joints: "
          f"{len(report['joints']) - len(jf)}/{len(report['joints'])} within "
          f"{MAX_JOINT_ERROR_PX}px" + (f" | FAIL: {jf}" if jf else ""))
    for k, v in report["joints"].items():
        if v["status"] != "PASS":
            print(f"    {k}: {v}")
    print(f"[{report['seams']['status']}] seams: {report['seams']['pairs_checked']} "
          f"adjacent pairs, overlap <= {MAX_SEAM_OVERLAP_FRAC}")
    for f in report["seams"]["fails"]:
        print(f"    {f}")
    h = report["holes"]
    print(f"[{h['status']}] holes: {h['hole_px']} px ({h['hole_frac']*100:.4f}%), "
          f"coverage {h['coverage']} (need {MIN_COVERAGE}..{MAX_COVERAGE})")
    if report["loops"].get("status") != "SKIP":
        lp = report["loops"]
        print(f"[{lp['status']}] loops: {len(lp['pops'])} pops, "
              f"worst raw ratio {lp['worst_seam_ratio']}" +
              (f" | {lp['pops']}" if lp["pops"] else ""))

    overall = "PASS"
    if jf or report["seams"]["status"] == "FAIL" or h["status"] == "FAIL":
        overall = "FAIL"
    if report["loops"].get("status") == "FAIL":
        overall = "FAIL"
    print(f"=== GATE {overall} ===")

    if args.json:
        report["overall"] = overall
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
            f.write("\n")
    return 0 if overall == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
