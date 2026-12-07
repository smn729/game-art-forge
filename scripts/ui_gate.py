#!/usr/bin/env python3
"""UI 贴图静态工程闸门：只判「能不能用」，不判「好不好看」。

## 边界（games/AGENTS.md 铁律）

HARD_FAIL 只允许放工程事实：能不能解码、尺寸对不对、单边是否超引擎上限、
PNG 是否夹带工作流元数据、九宫格切片是否会把贴图拉伸到失真、
令牌对比度是否达到可读性下限（沿用 design_materialize 的既有先例）。

构图、风格、像不像、配色悦目、圆角大小是否好看、留白比例——全部不判，
不产生任何质量分数。需要人眼判断的，交给 ui_audit 的整页截图 + 人工终审。

## 判据

  U1 工程完整性（HARD）：可解码 / 非空 / 单边 <= 4096 / 体积 <= 4MB 或 <= 4 B/px
  U2 元数据净空（HARD）：PNG 不得夹带 ComfyUI 工作流等元数据块
  U3 纯色空图（HARD）：整图只有一个颜色（含全透明）→ 生成链路坏了
  U4 九宫格切片（HARD）：texture_margin 必须 < 短边一半，否则 Godot 拉伸必失真
  U5 令牌可读性（HARD）：text 对 bg/panel 对比度 >= 4.5（WCAG AA 正文）
  U6 强调色可见性（WARN）：accent/danger/ok 对 panel >= 3.0（WCAG 1.4.11 非文本）
  U7 圆角一致性（WARN）：主题 radius>0 而贴图四角不透明 → 可能叠出方角
  U8 alpha 结构（WARN）：按钮/复选框类贴图完全不透明 → 圆角与描边可能被底色吃掉

退出码：0 PASS / 10 PASS_WITH_WARN / 30 HARD_FAIL / 40 ENV_GAP
用法：
  python3 _tools/ui_gate.py --game-dir .            # 审 ui-plan.json 里全部贴图
  python3 _tools/ui_gate.py --path x.png --expect 400x120 [--nine-slice 24,24,24,24]
  python3 _tools/ui_gate.py --game-dir . --json
"""
from __future__ import annotations

import argparse
import json
import os
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(os.path.dirname(TOOLS), "vendor")
for _p in (TOOLS, VENDOR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import art_core as asset_gate  # noqa: E402  (vendor：PNG 元数据块解析)
import ui_spec  # noqa: E402  (令牌校验/对比度口径复用)

EXIT_PASS = 0
EXIT_WARN = 10
EXIT_HARD = 30
EXIT_ENV_GAP = 40

MAX_SIDE_PX = 4096
MAX_BYTES = 4 * 1024 * 1024
MAX_BYTES_PER_PX = 4.0
MIN_CORNER_ALPHA = 8          # 角像素 alpha 超过它就算「不透明角」
ROUNDED_KINDS = ("button", "checkbox", "line_edit", "panel", "progress")


def _load_plan(game_dir: str) -> dict | None:
    path = os.path.join(game_dir, ui_spec.PLAN_REL)
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def _artifact_paths(plan: dict) -> list:
    out: list = []
    for comp in plan.get("components", []):
        if comp.get("backend") == "procedural":
            continue
        if comp.get("state_artifacts"):
            for state, path in comp["state_artifacts"].items():
                out.append((comp, state, path))
        elif comp.get("artifact"):
            out.append((comp, "normal", comp["artifact"]))
    return out


def check_image(path: str, *, expect_size=None, nine_slice: dict | None = None,
                kind: str = "auto", radius: int = 0, tokens: dict | None = None) -> dict:
    problems: list[str] = []
    warnings: list[str] = []
    obs: dict = {"path": path, "kind": kind}

    if not os.path.isfile(path):
        return {"path": path, "verdict": "HARD_FAIL", "problems": ["U1 文件不存在"],
                "warnings": [], "observations": obs}
    size_bytes = os.path.getsize(path)
    obs["bytes"] = size_bytes
    if size_bytes == 0:
        return {"path": path, "verdict": "HARD_FAIL", "problems": ["U1 空文件"],
                "warnings": [], "observations": obs}

    try:
        from PIL import Image
    except ImportError:
        return {"path": path, "verdict": "ENV_GAP", "problems": ["缺 Pillow"],
                "warnings": [], "observations": obs}
    try:
        with Image.open(path) as im:
            mode = im.mode
            im.load()
            w, h = im.size
            rgba = im.convert("RGBA")
            pixels = list(rgba.getdata())
    except Exception as ex:  # noqa: BLE001
        return {"path": path, "verdict": "HARD_FAIL", "problems": [f"U1 无法解码：{ex}"],
                "warnings": [], "observations": obs}

    obs.update({"width": int(w), "height": int(h), "mode": mode})
    if max(w, h) > MAX_SIDE_PX:
        problems.append(f"U1 单边 {max(w, h)} > {MAX_SIDE_PX}（纹理上限）")
    bpp = size_bytes / float(max(1, w * h))
    obs["bytes_per_px"] = round(bpp, 3)
    if size_bytes > MAX_BYTES:
        problems.append(f"U1 体积 {size_bytes / 1048576:.2f}MB > 4MB")
    elif bpp > MAX_BYTES_PER_PX:
        warnings.append(f"U1 体积 {bpp:.2f} B/px > {MAX_BYTES_PER_PX}（同分辨率下异常膨胀）")
    if expect_size and (int(w), int(h)) != (int(expect_size[0]), int(expect_size[1])):
        problems.append(f"U1 尺寸 {w}x{h} != 目标 {expect_size[0]}x{expect_size[1]}")

    meta = asset_gate.png_metadata_chunks(path)
    obs["png_metadata"] = meta
    if meta:
        problems.append(f"U2 PNG 含元数据块 {meta}（工作流会随图入库）")

    # 纯色空图
    first = pixels[0]
    uniform = True
    for value in pixels:
        if value != first:
            uniform = False
            break
    if uniform:
        problems.append(f"U3 整图单一颜色 {first}（生成链路坏件）")

    # alpha 结构
    total = len(pixels)
    transparent = sum(1 for value in pixels if value[3] == 0)
    semi = sum(1 for value in pixels if 0 < value[3] < 255)
    obs["alpha_zero_pct"] = round(transparent * 100.0 / total, 2)
    obs["alpha_semi_pct"] = round(semi * 100.0 / total, 2)
    corners = [pixels[0], pixels[w - 1], pixels[(h - 1) * w], pixels[h * w - 1]]
    obs["corner_alpha"] = [value[3] for value in corners]
    opaque_corners = sum(1 for value in corners if value[3] >= MIN_CORNER_ALPHA)
    if kind in ROUNDED_KINDS and radius > 0 and opaque_corners >= 3:
        warnings.append(f"U7 主题圆角 {radius}px 但 {opaque_corners}/4 角像素不透明"
                        "（StyleBoxTexture 与圆角可能叠出方角）")
    if kind in ("button", "checkbox", "line_edit") and transparent == 0 and semi == 0:
        warnings.append("U8 贴图完全不透明（圆角/描边区域没有 alpha）")

    # 九宫格切片合法性
    if nine_slice:
        short = min(w, h)
        for side in ("left", "top", "right", "bottom"):
            value = int(nine_slice.get(side, 0))
            if value < 0:
                problems.append(f"U4 nine_slice.{side} 为负：{value}")
            elif value * 2 >= short:
                problems.append(f"U4 nine_slice.{side}={value} >= 短边一半（{short / 2:.0f}），"
                                "拉伸必失真")
    elif kind in ("button", "checkbox", "panel", "line_edit", "progress"):
        warnings.append("U4 缺 nine_slice（整图拉伸；若贴图本身是纯色/渐变可忽略）")

    # 令牌可读性
    if tokens:
        for bg_key in ("panel", "bg"):
            fg = tokens.get("text")
            bg = tokens.get(bg_key)
            if fg and bg:
                ratio = ui_spec.contrast(fg, bg)
                obs[f"contrast_text_{bg_key}"] = round(ratio, 2)
                if ratio < ui_spec.WCAG_TEXT:
                    problems.append(f"U5 text 对 {bg_key} 对比度 {ratio:.2f} < {ui_spec.WCAG_TEXT}")
        for key in ("accent", "danger", "ok"):
            fg = tokens.get(key)
            bg = tokens.get("panel")
            if fg and bg:
                ratio = ui_spec.contrast(fg, bg)
                obs[f"contrast_{key}_panel"] = round(ratio, 2)
                if ratio < ui_spec.WCAG_NON_TEXT:
                    warnings.append(f"U6 {key} 对 panel 对比度 {ratio:.2f} < {ui_spec.WCAG_NON_TEXT}")

    verdict = "HARD_FAIL" if problems else ("PASS_WITH_WARN" if warnings else "PASS")
    return {"path": path, "verdict": verdict, "problems": problems,
            "warnings": warnings, "observations": obs}


def run_game(game_dir: str) -> dict:
    plan = _load_plan(game_dir)
    if plan is None:
        return {"verdict": "ENV_GAP", "reason": f"读不到 {ui_spec.PLAN_REL}（先跑 ui_spec.py）",
                "reports": []}
    tokens = plan.get("tokens") or {}
    radius = int(plan.get("radius") or 0)
    reports: list = []
    for comp, state, res_path in _artifact_paths(plan):
        disk = res_path
        if res_path.startswith("res://"):
            disk = os.path.join(game_dir, res_path[len("res://"):])
        report = check_image(disk, nine_slice=comp.get("nine_slice"),
                             kind=comp["kind"], radius=radius, tokens=tokens)
        report["component"] = comp["id"]
        report["state"] = state
        reports.append(report)
    if not reports:
        # 全 procedural（StyleBoxFlat）时没有位图可审——这是「不适用」，不是环境缺口。
        # 曾返回 ENV_GAP 会让每个默认走程序化 UI 的游戏都被误报为「闸门跑不了」。
        return {"verdict": "PASS", "applicable": False,
                "reason": "计划里没有位图贴图（全部 procedural / StyleBoxFlat），贴图闸门不适用",
                "reports": []}
    hard = [r for r in reports if r["verdict"] == "HARD_FAIL"]
    warn = [r for r in reports if r["warnings"]]
    verdict = "HARD_FAIL" if hard else ("PASS_WITH_WARN" if warn else "PASS")
    return {"verdict": verdict, "reports": reports}


def _render(rep: dict) -> None:
    print(f"ui_gate: {rep['verdict']}")
    if rep.get("reason"):
        print(f"  {rep['reason']}")
    for report in rep.get("reports", []):
        head = f"  [{report.get('component', '')}:{report.get('state', '')}] {report['path']}"
        print(f"{head} → {report['verdict']}")
        for item in report["problems"]:
            print(f"    HARD {item}")
        for item in report["warnings"]:
            print(f"    warn {item}")


def _exit(rep: dict) -> int:
    if rep["verdict"] == "ENV_GAP":
        return EXIT_ENV_GAP
    if rep["verdict"] == "HARD_FAIL":
        return EXIT_HARD
    if rep["verdict"] == "PASS_WITH_WARN":
        return EXIT_WARN
    return EXIT_PASS


def _parse_pair(text: str):
    if not text:
        return None
    parts = str(text).lower().replace(" ", "").split("x")
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise SystemExit(f"尺寸格式应为 WxH：{text}")
    return (int(parts[0]), int(parts[1]))


def _parse_slice(text: str):
    if not text:
        return None
    parts = [p for p in str(text).replace(" ", "").split(",") if p]
    if len(parts) != 4:
        raise SystemExit(f"九宫格格式应为 left,top,right,bottom：{text}")
    values = [int(p) for p in parts]
    return {"left": values[0], "top": values[1], "right": values[2], "bottom": values[3]}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="UI 贴图静态工程闸门")
    parser.add_argument("--game-dir")
    parser.add_argument("--path")
    parser.add_argument("--expect")
    parser.add_argument("--nine-slice")
    parser.add_argument("--radius", type=int, default=0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.path:
        rep = check_image(args.path, expect_size=_parse_pair(args.expect),
                          nine_slice=_parse_slice(args.nine_slice), radius=args.radius)
        rep = {"verdict": rep["verdict"], "reports": [rep]}
    elif args.game_dir:
        rep = run_game(os.path.abspath(args.game_dir))
    else:
        print("ui_gate: 需要 --game-dir 或 --path", file=sys.stderr)
        return EXIT_ENV_GAP

    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        _render(rep)
    return _exit(rep)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))