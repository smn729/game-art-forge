"""2D rig — stage 2c: mesh + skin weights (Polygon2D deformation).

Godot's 2D deformation node is `Polygon2D` with `skeleton` + `bones` + per-vertex
weights; Sprite2D cannot deform. This module builds, per part:

  polygon  the part's OUTLINE in canvas pixels, traced in boundary order
  uv       the same pixel coordinates (textures are full-canvas, so they match)
  bones    flat PackedInt32Array, 4 slots per vertex
  weights  flat PackedFloat32Array, 4 per vertex (applied via set_bone_weights)

Outline tracing: Moore boundary following over the 8-neighbourhood. Sorting edge
pixels by polar angle (the previous approach) only works for star-shaped parts;
a torso with a waist notch or hair with split strands has several boundary points
at the same angle, so the ring self-intersects and Godot's triangulation tears
the part into radial spikes (measured). Moore following walks the actual
boundary, so the ring is simple by construction.

Vertex budget is graded per part (small parts 24-64, main parts 64-160) because
430 vertices on a single part is wasted work once the outline is smooth.

Pure numpy + PIL.

Usage:
  python3 rig_mesh.py --rig DIR/rig.json --parts DIR/parts --body BODY.png --out DIR
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rig_bone_split import segments_from_bones  # noqa: E402

MAX_INFLUENCES = 2      # two bones already give a smooth seam
SMOOTH_POWER = 2.0

# Per-part vertex budget (Gemini verdict 2026-12-11: 430 is wasted, and small
# parts do not need the same density as the torso).
SMALL_PARTS = {"hand_l", "hand_r", "foot_l", "foot_r", "shoulder_l", "shoulder_r",
               "neck", "head", "hair"}
SMALL_BUDGET = 56
MAIN_BUDGET = 132

# 8-neighbour directions, clockwise starting at north.
DIRS = [(-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1)]


def boundary_pixels(mask: np.ndarray) -> np.ndarray:
    """Pixels of `mask` that touch a background pixel in the 4-neighbourhood."""
    p = np.pad(mask, 1, mode="constant", constant_values=False)
    core = p[1:-1, 1:-1]
    edge = np.zeros_like(mask)
    for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        edge |= core & ~p[1 + dy:p.shape[0] - 1 + dy, 1 + dx:p.shape[1] - 1 + dx]
    return edge


def largest_component(mask: np.ndarray) -> np.ndarray:
    """Keep only the biggest 4-connected blob.

    A part mask may contain several disconnected pieces (sleeve slivers left in
    the skirt mask, stray hair pixels, ...). Tracing starts from one boundary
    pixel, so it must be a pixel of the part's main body, not of a fragment.
    """
    h, w = mask.shape
    lab = np.zeros((h, w), dtype=np.int32)
    from collections import deque
    cur = 0
    best, best_n = 0, 0
    ys, xs = np.where(mask)
    for y0, x0 in zip(ys, xs):
        if lab[y0, x0]:
            continue
        cur += 1
        q = deque([(y0, x0)])
        lab[y0, x0] = cur
        n = 0
        while q:
            y, x = q.popleft()
            n += 1
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                ny, nx = y + dy, x + dx
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not lab[ny, nx]:
                    lab[ny, nx] = cur
                    q.append((ny, nx))
        if n > best_n:
            best, best_n = cur, n
    return (lab == best) if best else mask


def moore_trace(mask: np.ndarray) -> np.ndarray:
    """Trace the outer boundary in walking order (Moore neighbour following).

    Returns an ordered ring of (x, y) points with no polar re-sorting, which is
    what keeps concave parts from self-intersecting.
    """
    mask = largest_component(mask)
    edge = boundary_pixels(mask)
    ey, ex = np.where(edge)
    if not len(ey):
        return np.zeros((0, 2), dtype=np.int32)

    # start at the topmost-then-leftmost boundary pixel of the MAIN blob
    start_i = int(np.lexsort((ex, ey))[0])
    start = (int(ey[start_i]), int(ex[start_i]))
    h, w = mask.shape

    def inside(y: int, x: int) -> bool:
        return 0 <= y < h and 0 <= x < w and bool(mask[y, x])

    def is_edge(y: int, x: int) -> bool:
        return 0 <= y < h and 0 <= x < w and bool(edge[y, x])

    ring = [start]
    cur = start
    # came from the west of the start pixel (background), so begin scanning north
    prev_dir = 7
    for _ in range(8 * h * w):
        found = None
        for k in range(8):
            d = (prev_dir + k) % 8
            dy, dx = DIRS[d]
            ny, nx = cur[0] + dy, cur[1] + dx
            if is_edge(ny, nx):
                found = (ny, nx)
                prev_dir = (d + 5) % 8   # back off one step for the next scan
                break
        if found is None:
            # fall back to any boundary neighbour (thin/1px structures)
            for d, (dy, dx) in enumerate(DIRS):
                ny, nx = cur[0] + dy, cur[1] + dx
                if is_edge(ny, nx) and (ny, nx) != cur:
                    found = (ny, nx)
                    prev_dir = (d + 5) % 8
                    break
        if found is None or found == start:
            break
        ring.append(found)
        cur = found

    pts = np.array([(x, y) for y, x in ring], dtype=np.int32)
    return pts


def subsample_ordered(pts: np.ndarray, budget: int) -> np.ndarray:
    """Uniform arc-length subsample that PRESERVES point order."""
    if len(pts) <= budget:
        return pts
    step = len(pts) / float(budget)
    idx = [int(round(i * step)) % len(pts) for i in range(budget)]
    # keep order and drop duplicates
    out = []
    seen = set()
    for i in idx:
        if i not in seen:
            seen.add(i)
            out.append(pts[i])
    return np.array(out, dtype=np.int32)


def vertex_weights(pts: np.ndarray, segments: dict, bone_names: list) -> tuple:
    """Inverse-distance weights to the nearest bone segments."""
    if not len(pts):
        return [], []
    d = np.zeros((len(pts), len(bone_names)), dtype=np.float64)
    for j, name in enumerate(bone_names):
        ax, ay, bx, by = segments[name]
        vx, vy = bx - ax, by - ay
        wx = pts[:, 0].astype(np.float64) - ax
        wy = pts[:, 1].astype(np.float64) - ay
        den = vx * vx + vy * vy
        if den < 1e-6:
            d[:, j] = np.sqrt(wx * wx + wy * wy)
        else:
            t = np.clip((wx * vx + wy * vy) / den, 0.0, 1.0)
            dx = wx - t * vx
            dy = wy - t * vy
            d[:, j] = np.sqrt(dx * dx + dy * dy)

    bones_out = []
    weights_out = []
    for i in range(len(pts)):
        order = np.argsort(d[i])[:MAX_INFLUENCES]
        idx = [int(k) for k in order]
        dist = np.maximum(d[i][order], 1e-3)
        w = 1.0 / np.power(dist, SMOOTH_POWER)
        w = w / w.sum()
        bones_out.append(idx)
        weights_out.append([round(float(v), 4) for v in w])
    return bones_out, weights_out


def cloth_weights(pts: np.ndarray, parent_idx: int, cloth_idx: int,
                  y_top: float, y_bottom: float) -> tuple:
    """Vertex-graded cloth weights: waist follows the torso, hem follows `hem`.

    A skirt must not move rigidly: the waistband is pinned to the body and the
    hem swings. Blending by vertical position produces that gradient, which is
    what makes the secondary motion visible at small angles (a single-bone
    rotation measured 0.0 px of change at 1-3 degrees).
    """
    bones_out = []
    weights_out = []
    span = max(1.0, y_bottom - y_top)
    for x, y in pts:
        t = (float(y) - y_top) / span
        t = min(max(t, 0.0), 1.0)
        # ease so the top stays pinned a bit longer than a linear ramp
        cloth = t * t * (3.0 - 2.0 * t)
        bones_out.append([parent_idx, cloth_idx])
        weights_out.append([round(1.0 - cloth, 4), round(cloth, 4)])
    return bones_out, weights_out


def ring_is_simple(pts: np.ndarray) -> bool:
    """Reject self-intersecting rings before they reach Godot."""
    n = len(pts)
    if n < 4:
        return True
    p = pts.astype(np.float64)

    def seg_cross(a, b, c, d):
        def orient(u, v, w):
            return (v[0] - u[0]) * (w[1] - u[1]) - (v[1] - u[1]) * (w[0] - u[0])
        o1, o2 = orient(a, b, c), orient(a, b, d)
        o3, o4 = orient(c, d, a), orient(c, d, b)
        return (o1 * o2 < 0) and (o3 * o4 < 0)

    # sample pairs to keep this O(n^2) check affordable on 2048px rings
    stride = max(1, n // 220)
    idx = list(range(0, n, stride))
    for ii in range(len(idx)):
        i = idx[ii]
        a, b = p[i], p[(i + 1) % n]
        for jj in range(ii + 2, len(idx)):
            j = idx[jj]
            if (j + 1) % n == i:
                continue
            c, d = p[j], p[(j + 1) % n]
            if seg_cross(a, b, c, d):
                return False
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rig", required=True)
    ap.add_argument("--parts", required=True)
    ap.add_argument("--body", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--outfit-parts", default=None,
                    help="outfit parts dir; skirt gets vertex-graded cloth weights")
    args = ap.parse_args(argv)

    rig = json.load(open(args.rig, encoding="utf-8"))
    segments = segments_from_bones(rig)
    bones = [b for b in rig["bones"] if b["name"] in segments]
    bone_names = [b["name"] for b in bones]

    canvas = rig.get("canvas") or [2048, 2048]
    out = {"canvas": canvas, "bones": bone_names, "parts": {}}
    bad = []

    for f in sorted(os.listdir(args.parts)):
        if not f.endswith(".png"):
            continue
        part = f[:-4]
        mask = np.array(Image.open(os.path.join(args.parts, f)).convert("RGBA"))[:, :, 3] > 32
        if not mask.any():
            continue
        ring = moore_trace(mask)
        if len(ring) < 3:
            print("SKIP", part, "ring too small")
            continue
        budget = SMALL_BUDGET if part in SMALL_PARTS else MAIN_BUDGET
        pts = subsample_ordered(ring, budget)
        simple = ring_is_simple(pts)
        if not simple:
            bad.append(part)
            # halve the budget until simple or too few points
            for b in (budget // 2, budget // 3, 16):
                if b < 8:
                    break
                cand = subsample_ordered(ring, b)
                if ring_is_simple(cand):
                    pts, simple = cand, True
                    break
        bi, wt = vertex_weights(pts, segments, bone_names)
        out["parts"][part] = {
            "polygon": [[int(x), int(y)] for x, y in pts],
            "uv": [[int(x), int(y)] for x, y in pts],
            "bones": bi,
            "weights": wt,
            "vertex_count": len(pts),
            "simple": simple,
        }
        print(f"MESH {part:14s} verts={len(pts):4d} simple={simple}")

    # Outfit pieces: skirt uses a vertical weight gradient (waist pinned to the
    # torso, hem swinging on the hem bone) so the cloth actually moves.
    if args.outfit_parts and os.path.isdir(args.outfit_parts):
        hem_idx = bone_names.index("hem") if "hem" in bone_names else -1
        spine_idx = bone_names.index("spine") if "spine" in bone_names else -1
        outfit = {}
        for f in sorted(os.listdir(args.outfit_parts)):
            if not f.endswith(".png"):
                continue
            part = f[:-4]
            mask = np.array(Image.open(os.path.join(args.outfit_parts, f)).convert("RGBA"))[:, :, 3] > 32
            if not mask.any():
                continue
            ring = moore_trace(mask)
            if len(ring) < 3:
                continue
            pts = subsample_ordered(ring, MAIN_BUDGET)
            if part == "robe_skirt" and hem_idx >= 0 and spine_idx >= 0:
                ys, _ = np.where(mask)
                bi, wt = cloth_weights(pts, spine_idx, hem_idx,
                                       float(ys.min()), float(ys.max()))
            else:
                # uniform weight on the torso bone: keeps the robe one continuous
                # piece (nearest-bone weighting tore it apart)
                torso = spine_idx if spine_idx >= 0 else 0
                bi = [[torso, torso] for _ in range(len(pts))]
                wt = [[1.0, 0.0] for _ in range(len(pts))]
            outfit[part] = {
                "polygon": [[int(x), int(y)] for x, y in pts],
                "uv": [[int(x), int(y)] for x, y in pts],
                "bones": bi, "weights": wt,
                "vertex_count": len(pts),
                "simple": ring_is_simple(pts),
            }
            print(f"OUTFIT_MESH {part:14s} verts={len(pts):4d} "
                  f"cloth={'yes' if part == 'robe_skirt' else 'no'}")
        out["outfit"] = outfit

    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "mesh.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    total = sum(p["vertex_count"] for p in out["parts"].values())
    simple_n = sum(1 for p in out["parts"].values() if p["simple"])
    print("MESH_DONE parts", len(out["parts"]), "total_verts", total,
          "simple", f"{simple_n}/{len(out['parts'])}")
    if bad:
        print("SELF_INTERSECTING", bad)
    return 0


if __name__ == "__main__":
    sys.exit(main())
