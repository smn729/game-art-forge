#!/usr/bin/env python3
"""art_fit.py —— 用 Godot 实测出的「最小尺寸」回填 ui-spec 的组件几何。

为什么需要：字号、字体、内边距共同决定一个控件至少要多大。手算永远差几个像素——
实测 zombie-nightwatch 的按钮推导宽 137px，Godot 量出来要 140px，文本溢出（U10 HARD）。

做法（闭环、确定性）：
  1. 跑 ui_audit --json 拿到每个组件的 `min: [w, h]`
  2. required = ceil(min) + padding（padding 由 spacing 推，不是魔法数）
  3. 只把「当前尺寸 < required」的组件放大到 required，绝不缩小
  4. 写回 design/ui-spec.json 后必须重建 theme（几何变了）

幂等：尺寸一旦够大，重跑不再改动（required 恒定，比较严格小于）。

用法：
  python3 art_fit.py --game-dir .            # 预览要改什么
  python3 art_fit.py --game-dir . --write    # 回填 ui-spec.json
  python3 art_fit.py --game-dir . --write --measurements m.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(os.path.dirname(TOOLS), "vendor")
for _p in (TOOLS, VENDOR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_ENV_GAP = 40
EXIT_HARD = 30

PY = sys.executable
SPEC_REL = os.path.join("design", "ui-spec.json")


def _run_audit(game_dir: str) -> tuple:
    proc = subprocess.run([PY, os.path.join(TOOLS, "ui_audit.py"),
                           "--game-dir", game_dir, "--json"],
                          capture_output=True, text=True)
    text = proc.stdout or ""
    start = text.find("{")
    if proc.returncode == EXIT_ENV_GAP or start < 0:
        return None, proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    try:
        return json.loads(text[start:]), proc.returncode, ""
    except ValueError:
        return None, proc.returncode, text


def _padding(spec: dict) -> int:
    """回填余量：与 spacing 挂钩，避免手写魔法数。最少 4px。"""
    spacing = int(spec.get("spacing") or 12)
    return max(4, int(round(spacing / 3.0)))


def compute_fit(spec: dict, measurements: dict) -> list:
    """返回需要调整的组件列表 [{id, before, after, min, reason}]。"""
    pad = _padding(spec)
    changes = []
    for comp in spec.get("components") or []:
        if comp.get("backend") not in (None, "", "procedural"):
            continue  # 贴图后端的尺寸由贴图本身决定，不在这一步改
        measured = measurements.get(comp["id"])
        if not isinstance(measured, dict):
            continue
        minimum = measured.get("min")
        if not isinstance(minimum, list) or len(minimum) != 2:
            continue
        try:
            # 不能加 padding：audit 的 `min` 是 max(控件当前尺寸, 内容最小尺寸)。
            # 一旦在它上面再加余量，下一次量出来的 min 又变大，会无限膨胀
            # （实测 231→235→239 一直长）。只做「内容撑破时才放大」。
            need_w = int(math.ceil(float(minimum[0])))
            need_h = int(math.ceil(float(minimum[1])))
        except (TypeError, ValueError):
            continue
        before = list(comp.get("size") or [])
        if len(before) != 2:
            # 没有固定尺寸的组件（label 等）不在此处强行加尺寸
            continue
        if need_w <= int(before[0]) and need_h <= int(before[1]):
            continue
        after = [max(int(before[0]), need_w), max(int(before[1]), need_h)]
        changes.append({
            "id": comp["id"],
            "before": before,
            "after": after,
            "min": [minimum[0], minimum[1]],
            "reason": "Godot 实测内容需要 %sx%s，超出当前固定尺寸" % (
                _num(minimum[0]), _num(minimum[1])),
        })
    return changes


def _num(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(int(number)) if number == int(number) else "%.1f" % number


def apply_changes(spec: dict, changes) -> dict:
    by_id = {c["id"]: c for c in changes}
    out = json.loads(json.dumps(spec))
    for comp in out.get("components") or []:
        change = by_id.get(comp.get("id"))
        if change:
            comp["size"] = list(change["after"])
    return out


def write_spec(game_dir: str, spec: dict) -> tuple:
    path = os.path.join(os.path.abspath(game_dir), SPEC_REL)
    text = json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            if fh.read() == text:
                return path, False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return path, True


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="按 Godot 实测最小尺寸回填组件几何")
    parser.add_argument("--game-dir", default=".")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--measurements", help="直接用现成的 measurements JSON（跳过 Godot）")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    game_dir = os.path.abspath(args.game_dir)
    spec_path = os.path.join(game_dir, SPEC_REL)
    if not os.path.isfile(spec_path):
        print("art_fit: 缺 %s（先跑 art_forge_cli spec --write）" % SPEC_REL, file=sys.stderr)
        return EXIT_INPUT
    with open(spec_path, "r", encoding="utf-8") as fh:
        spec = json.load(fh)

    if args.measurements:
        with open(args.measurements, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        rc = EXIT_OK
    else:
        payload, rc, err = _run_audit(game_dir)
        if payload is None:
            print("art_fit: ENV_GAP 拿不到 Godot 实测（rc=%d）" % rc)
            for line in err.strip().splitlines()[-10:]:
                print("  " + line)
            return EXIT_ENV_GAP

    measurements = payload.get("measurements") or {}
    changes = compute_fit(spec, measurements)

    if args.json:
        print(json.dumps({"changes": changes}, ensure_ascii=False, indent=2))
    else:
        if not changes:
            print("art_fit: 全部组件尺寸已满足 Godot 实测最小，无需调整")
        else:
            print("art_fit: %d 个组件需要放大" % len(changes))
            for change in changes:
                print("  %-22s %sx%s → %sx%s  (%s)" % (
                    change["id"],
                    change["before"][0], change["before"][1],
                    change["after"][0], change["after"][1],
                    change["reason"]))

    if args.write and changes:
        updated = apply_changes(spec, changes)
        path, changed = write_spec(game_dir, updated)
        print("art_fit: %s %s" % ("已写回" if changed else "无变化（跳过）",
                                  os.path.relpath(path, game_dir)))
        print("art_fit: 几何已变，需重建 theme（art_forge_cli theme --game-dir .）")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
