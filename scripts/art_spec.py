#!/usr/bin/env python3
"""art_spec.py —— 把 art-brief 落成可编辑的 design/ui-spec.json。

这一步是「自动设计」的落点：人不用手写 UI 规格，从游戏内容推导出的令牌、组件集、
参考分辨率、字体一起写成 ui-spec.json；之后 ui_spec.py 校验、ui_theme_build.py 出 theme。

与 `ui_spec.py --init` 的区别：
  --init        只抄 art-contract 的 6 色 + 5 件固定组件，reference_res 硬编码 1920x1080
  art_spec.py   6 令牌来自推导（含 WCAG 自动校正）、组件随玩法证据收敛、
                reference_res 读 project.godot（实测 360x640 与 1280x720 混杂）

幂等：同一 art-brief 必出同一字节；已存在时只有内容真变了才写（保住 mtime）。

用法：
  python3 art_spec.py --game-dir .            # 预览
  python3 art_spec.py --game-dir . --write    # 原子写入 design/ui-spec.json
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(os.path.dirname(TOOLS), "vendor")
for _p in (TOOLS, VENDOR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import art_core  # noqa: E402
import art_derive  # noqa: E402  (复用推导，单点真源)

EXIT_OK = 0
EXIT_INPUT = 2

SPEC_REL = os.path.join("design", "ui-spec.json")
SPEC_SCHEMA_VERSION = 1
TOKEN_KEYS = ("bg", "panel", "text", "accent", "danger", "ok")

FONT_DIRS = (os.path.join("assets", "fonts"), "fonts", "assets")
FONT_SUFFIXES = (".otf", ".ttf")

# 组件几何：按参考分辨率的比例给，再按 min_target_px 兜住可点面积。
# 比例是工程常数（不是审美）：面板占屏 62%x50%，主按钮占宽 38%。
GEOMETRY = {
    "panel":     {"w": 0.62, "h": 0.50, "tappable": False},
    "button":    {"w": 0.38, "h": 0.085, "tappable": True},
    "checkbox":  {"w": 0.45, "h": 0.060, "tappable": True},
    "line_edit": {"w": 0.50, "h": 0.070, "tappable": True},
    "progress":  {"w": 0.60, "h": 0.035, "tappable": False},
    "separator": {"w": 0.60, "h": 0.004, "tappable": False, "min_h": 8},
}


def _find_font(game_dir: str):
    """找项目自带的字体文件（Godot 导入后是 .otf/.ttf）。确定性：按路径排序取第一个。"""
    hits = []
    for rel in FONT_DIRS:
        root = os.path.join(game_dir, rel)
        if not os.path.isdir(root):
            continue
        for path in sorted(glob.glob(os.path.join(root, "*"))):
            name = os.path.basename(path)
            if name.lower().endswith(FONT_SUFFIXES) and os.path.isfile(path):
                rel_path = os.path.relpath(path, game_dir).replace(os.sep, "/")
                hits.append("res://" + rel_path)
    return sorted(hits)[0] if hits else None


def _size_for(kind: str, ref_w: int, ref_h: int, min_target: int) -> list:
    spec = GEOMETRY.get(kind)
    if spec is None:
        return []
    width = int(round(ref_w * spec["w"]))
    height = int(round(ref_h * spec["h"]))
    if spec["tappable"]:
        # 可点控件在**参考分辨率**下就必须够大，而不是靠引擎缩放后期望用户点得中
        height = max(height, min_target)
        width = max(width, min_target * 2)
    # ui_spec 要求尺寸 y >= 8（低于 8 的线在实际渲染里会消失）
    height = max(height, int(spec.get("min_h") or 8))
    return [max(1, width), max(1, height)]


# 哪些组件值得做成贴图：有填充/描边/圆角的容器。label 与 separator 做贴图没有意义
# （label 的「贴图」就是字，separator 是一条线），继续走 procedural。
TEXTURED_KINDS = ("panel", "button", "checkbox", "line_edit", "progress")


def _texture_path(component_id: str) -> str:
    """贴图路径按约定生成：assets/ui/ui/<组件>-normal.png。

    只给 normal 这一个「锚点路径」——每个组件到底有哪几个状态（hover / pressed /
    focus / panel …）只有 ui_spec 的 KINDS 知道，由它按实际 styleboxes 展开。
    在这里瞎列状态会被校验器直接判 HARD（实测：progress 没有 pressed/read_only）。
    """
    return "res://assets/ui/ui/%s-normal.png" % component_id.replace(".", "_")


def _existing_sizes(game_dir: str) -> dict:
    """读既有 ui-spec 的组件尺寸，用于「只增不减」。

    没有这条，`art_spec --write` 每次都会把 art_fit 按 Godot 实测放大过的尺寸
    重新压回推导值，几何永远收敛不了（实测第二轮又开始「8 个组件需要放大」）。
    """
    path = os.path.join(os.path.abspath(game_dir), SPEC_REL)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            spec = json.load(fh)
    except (OSError, ValueError):
        return {}
    out = {}
    for comp in spec.get("components") or []:
        size = comp.get("size")
        if isinstance(size, list) and len(size) == 2:
            try:
                out[comp.get("id")] = (int(size[0]), int(size[1]))
            except (TypeError, ValueError):
                continue
    return out


def _existing_backends(game_dir: str) -> dict:
    """读既有 ui-spec 的组件后端。

    贴图后端是「一次切换、长期有效」的选择：不带 --textured 重跑 all
    不能把已经切过去的游戏悄悄打回 StyleBoxFlat —— 那会让 26 张 PNG 变孤儿，
    主题也退回无质感版本，而人完全看不出来（实测 stack-runner 就这么被降级过）。
    要降级必须显式 --procedural。
    """
    path = os.path.join(os.path.abspath(game_dir), SPEC_REL)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            spec = json.load(fh)
    except (OSError, ValueError):
        return {}
    out = {}
    for comp in spec.get("components") or []:
        backend = comp.get("backend")
        if backend:
            out[comp.get("id")] = backend
    return out


def build_spec(brief: dict, game_dir: str, textured: bool = False,
               force_procedural: bool = False) -> dict:
    ui = brief.get("ui") or {}
    rendering = brief.get("rendering") or {}
    tokens = dict(ui.get("tokens") or {})
    ref = list(rendering.get("base_resolution") or [1920, 1080])
    ref_w, ref_h = int(ref[0]), int(ref[1])
    min_target = int(ui.get("min_target_px") or 44)

    existing = _existing_sizes(game_dir)
    prior_backends = _existing_backends(game_dir)
    components = []
    for comp in ui.get("components") or []:
        kind = comp.get("kind") or ""
        backend = comp.get("backend") or brief.get("backend") or "procedural"
        want_texture = kind in TEXTURED_KINDS and (
            textured                                     # 本次显式要求
            or prior_backends.get(comp["id"]) == "textured"  # 上次切过，粘住
        )
        if force_procedural:
            backend = "procedural"
        elif want_texture:
            backend = "textured"
        elif backend == "textured":
            backend = "procedural"   # 非圆角类（label/separator）不该带贴图
        entry = {"id": comp["id"], "kind": kind, "backend": backend}
        size = _size_for(kind, ref_w, ref_h, min_target)
        prior = existing.get(comp["id"])
        if size and prior:
            # 只增不减：既有尺寸可能是 art_fit 按 Godot 实测放大过的
            size = [max(size[0], prior[0]), max(size[1], prior[1])]
        if size:
            entry["size"] = size
        if entry["backend"] == "textured" and kind in TEXTURED_KINDS:
            entry["backend"] = "textured"
            entry["artifact"] = _texture_path(comp["id"])
            entry["nine_slice"] = True   # 具体切边由 ui_spec 按圆角+描边算
        for key in ("variant", "size_role"):
            if comp.get(key):
                entry[key] = comp[key]
        if comp.get("size") == "title":
            entry["text_role"] = "title"
        components.append(entry)

    spec = {
        "schema_version": SPEC_SCHEMA_VERSION,
        "game_id": brief.get("game_id"),
        "tokens": {key: tokens.get(key) for key in TOKEN_KEYS},
        "reference_res": [ref_w, ref_h],
        "stretch": {
            "mode": rendering.get("mode") or "canvas_items",
            "aspect": rendering.get("aspect") or "keep",
            "scale_mode": rendering.get("scale_mode") or "fractional",
        },
        "safe_area": True,
        "min_target_px": min_target,
        "recommended_target_px": max(48, min_target + 4),
        "text_sizes": dict(ui.get("text_sizes") or {"body": 36, "title": 72, "caption": 28}),
        "spacing": int(ui.get("spacing") or 12),
        "radius": int(ui.get("radius") or 12),
        "font": _find_font(game_dir),
        "components": components,
    }
    return spec


def write_spec(game_dir: str, spec: dict) -> tuple:
    """原子写入；只有内容真变了才落盘（重复跑 mtime 不变）。

    返回 (path, changed)。
    """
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


def render_summary(spec: dict) -> str:
    ref = spec["reference_res"]
    lines = [
        "art_spec: %s" % spec["game_id"],
        "  参考分辨率  %dx%d  %s / %s / %s" % (
            ref[0], ref[1], spec["stretch"]["mode"],
            spec["stretch"]["aspect"], spec["stretch"]["scale_mode"]),
        "  令牌        " + " ".join("%s=%s" % (k, spec["tokens"].get(k)) for k in TOKEN_KEYS),
        "  组件        %d 件" % len(spec["components"]),
        "  字体        %s" % (spec["font"] or "(未找到，需补 assets/fonts/*.otf)"),
        "  最小可点    %dpx（推荐 %dpx）" % (spec["min_target_px"], spec["recommended_target_px"]),
    ]
    for comp in spec["components"]:
        size = comp.get("size")
        lines.append("    - %-22s %-10s %s" % (
            comp["id"], comp["kind"], "%dx%d" % (size[0], size[1]) if size else "auto"))
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="从 art-brief 生成 design/ui-spec.json")
    parser.add_argument("--game-dir", default=".")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--textured", action="store_true",
                        help="圆角容器走九宫格贴图（切过就保持，除非 --procedural）")
    parser.add_argument("--procedural", action="store_true",
                        help="强制退回 StyleBoxFlat（会留下没人引用的贴图）")
    args = parser.parse_args(argv)

    game_dir = os.path.abspath(args.game_dir)
    if not os.path.isdir(game_dir):
        print("art_spec: --game-dir 不是目录：%s" % game_dir, file=sys.stderr)
        return EXIT_INPUT

    brief = art_derive.derive(game_dir)
    spec = build_spec(brief, game_dir, textured=args.textured,
                      force_procedural=args.procedural)

    if args.write:
        path, changed = write_spec(game_dir, spec)
        rel = os.path.relpath(path, game_dir)
        print("art_spec: %s %s" % ("已更新" if changed else "无变化（跳过写入）", rel))
    if args.json:
        print(json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(render_summary(spec))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
