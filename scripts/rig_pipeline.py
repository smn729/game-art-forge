"""2D rig — one-shot pipeline orchestrator.

Runs the whole chain in order and stops at the first failure:

  1. rig_apose.py      A-pose joint detection  -> rig.json
  2. rig_bone_split.py part split by bone segment -> parts/
  3. rig_animate.py    idle/walk/run templates + secondary -> animations.json
  4. rig_gate.py       four quantitative gates (hard fail)
  5. rig_outfit.py     optional outfit layer (same rig)
  6. rig_export.py     Godot 4.8 .tscn

Every step prints its own report; this script only sequences them, forwards the
exit codes, and writes a single pipeline.json summary so a caller can audit what
ran and what it produced.

Usage:
  python3 rig_pipeline.py --body PATH/body_apose_rgba.png --out DIR \
      [--outfit PATH/robe_rgba.png --outfit-name robe] [--skip-gate]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def run(step: str, cmd: list, log: list) -> tuple[bool, str]:
    print(f"\n=== [{step}] {' '.join(os.path.basename(c) for c in cmd[:2])} ===")
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True)
    dur = round(time.time() - t0, 2)
    out = (p.stdout or "") + (p.stderr or "")
    print(out.rstrip())
    ok = p.returncode == 0
    log.append({"step": step, "ok": ok, "seconds": dur,
                "returncode": p.returncode,
                "tail": out.strip().splitlines()[-6:] if out.strip() else []})
    return ok, out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--body", required=True, help="A-pose body layer RGBA")
    ap.add_argument("--out", required=True)
    ap.add_argument("--outfit", default=None, help="optional A-pose outfit RGBA")
    ap.add_argument("--outfit-name", default="robe")
    ap.add_argument("--skip-gate", action="store_true")
    ap.add_argument("--sprite-parts", action="store_true",
                    help="export rigid Sprite2D parts instead of skinned Polygon2D")
    ap.add_argument("--fps", type=int, default=24)
    args = ap.parse_args(argv)

    os.makedirs(args.out, exist_ok=True)
    rig_json = os.path.join(args.out, "rig.json")
    parts = os.path.join(args.out, "parts")
    anims = os.path.join(args.out, "animations.json")
    py = sys.executable
    log: list = []

    steps = [
        ("apose", [py, os.path.join(HERE, "rig_apose.py"),
                   "--body", args.body, "--out", args.out]),
        ("split", [py, os.path.join(HERE, "rig_bone_split.py"),
                   "--body", args.body, "--out", args.out,
                   "--rig", rig_json, "--arm-grow", "0"]),
        ("mesh", [py, os.path.join(HERE, "rig_mesh.py"),
                  "--rig", rig_json, "--parts", parts,
                  "--body", args.body, "--out", args.out]),
        ("animate", [py, os.path.join(HERE, "rig_animate.py"),
                     "--rig", rig_json, "--out", args.out,
                     "--fps", str(args.fps)]),
    ]
    outfit_parts = None
    if args.outfit:
        outfit_parts = os.path.join(args.out, "outfit_" + args.outfit_name, "parts")
    if not args.skip_gate:
        steps.append(("gate", [py, os.path.join(HERE, "rig_gate.py"),
                               "--rig", rig_json, "--parts", parts,
                               "--body", args.body, "--animations", anims,
                               "--json", os.path.join(args.out, "gate.json")]))
    if args.outfit:
        steps.append(("outfit", [py, os.path.join(HERE, "rig_outfit.py"),
                                 "--body-rig", rig_json, "--body-parts", parts,
                                 "--outfit", args.outfit,
                                 "--name", args.outfit_name, "--out", args.out,
                                 "--mode", "split"]))
        steps.append(("mesh_outfit", [py, os.path.join(HERE, "rig_mesh.py"),
                                      "--rig", rig_json, "--parts", parts,
                                      "--body", args.body, "--out", args.out,
                                      "--outfit-parts", outfit_parts]))
        steps.append(("merge_outfit", [py, os.path.join(HERE, "rig_outfit.py"),
                                       "--merge-into", rig_json,
                                       "--outfit-rig", os.path.join(
                                           args.out, "outfit_" + args.outfit_name,
                                           "rig_with_outfit.json")]))

    for name, cmd in steps:
        ok, _ = run(name, cmd, log)
        if not ok:
            summary = {"ok": False, "failed_at": name, "steps": log,
                       "out": args.out}
            with open(os.path.join(args.out, "pipeline.json"), "w",
                      encoding="utf-8") as f:
                json.dump(summary, f, indent=2, ensure_ascii=False)
                f.write("\n")
            print(f"\nPIPELINE FAILED at {name}")
            return 1

    # Export the body scene first, then (if an outfit exists) append the outfit
    # sprites to the SAME .tscn so one scene contains both layers.
    rig_for_export = rig_json
    scene = os.path.join(args.out, "Rig.tscn")
    mesh_json = os.path.join(args.out, "mesh.json")
    export_cmd = [py, os.path.join(HERE, "rig_export.py"),
                  "--rig", rig_for_export,
                  "--parts", "assets/parts",
                  "--out", scene,
                  "--name", "MageRig"]
    if os.path.exists(mesh_json) and not args.sprite_parts:
        export_cmd += ["--mesh", mesh_json]
    ok, _ = run("export", export_cmd, log)
    if not ok:
        print("\nPIPELINE FAILED at export")
        return 1
    if args.outfit:
        if args.sprite_parts:
            ok, _ = run("export_outfit",
                        [py, os.path.join(HERE, "rig_export.py"),
                         "--rig", os.path.join(args.out, "outfit_" + args.outfit_name,
                                               "rig_with_outfit.json"),
                         "--parts", "assets/outfit_" + args.outfit_name,
                         "--out", scene,
                         "--name", "MageRig",
                         "--append", "--z-index", "10"], log)
            if not ok:
                print("\nPIPELINE FAILED at export_outfit")
                return 1

    # Build the AnimationLibrary with Godot itself (hand-written .tres loads empty)
    builder = os.path.join(args.out, "build_anim_library.gd")
    if os.path.exists(builder):
        godot = os.environ.get("GODOT_BIN",
                               "/Users/sam/Applications/Godot.app/Contents/MacOS/Godot")
        ok_b, _ = run("anim_library",
                      [godot, "--headless", "--path", args.out,
                       "--script", "res://build_anim_library.gd"], log)
        if not ok_b:
            print("\nPIPELINE WARN: anim_library build failed (scene will have no animation)")

    summary = {"ok": True, "steps": log, "out": args.out,
               "rig": rig_for_export,
               "parts": parts, "animations": anims,
               "gate": os.path.join(args.out, "gate.json")
               if not args.skip_gate else None,
               "scene": os.path.join(args.out, "Rig.tscn")}
    with open(os.path.join(args.out, "pipeline.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print("\n=== PIPELINE OK ===")
    for s in log:
        print(f"  {s['step']:8s} {s['seconds']:6.2f}s ok={s['ok']}")
    print(f"  rig={rig_for_export}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
