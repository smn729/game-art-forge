#!/usr/bin/env python3
"""UI 契约（design/ui-spec.json）校验 + 组件计划（assets/ui/ui-plan.json）生成。

为什么要有它（Owner 2026-12-06 批准的实施清单第 1 步）：
素材流水线能管精灵/背景/音频，UI 却一直是「代码里散落的颜色 + 手摆控件」。
本模块把 UI 变成可校验的契约，下游 ui_theme_build / ui_gate / ui_audit 只读计划：

  1) 令牌（bg/panel/text/accent/danger/ok）合法 + WCAG 对比度硬门
     —— 复用 design_materialize 的实现（_hex_to_rgb / wcag_contrast），不复制算法；
  2) 组件清单 schema 校验（kind/backend/state/size/padding/nine_slice）；
  3) 展开成确定性「组件计划」：每个组件的 stylebox 参数、颜色、状态齐套性都算好。

真源优先级（程序化 StyleBoxFlat 优先，Owner 决策）：
  spec.tokens 显式声明 > design/art-contract.json 的 ui_theme > blueprint.art_direction.ui_theme
  （后两者统一走 asset_style.load_art_source，消除 art_theme_gen 的真源分裂）

退出码（闸门家族）：0 PASS / 10 PASS_WITH_WARN / 30 HARD_FAIL / 40 ENV_GAP
  --check：0 计划最新 / 1 计划过期（与 art_theme_gen --check 语义一致）
  --init ：从 art-contract 派生一份可编辑的设计稿（已存在时拒绝覆盖，除非 --force）

用法：
  python3 _tools/ui_spec.py --game-dir .            # 校验并写 assets/ui/ui-plan.json
  python3 _tools/ui_spec.py --game-dir . --check    # 只校验计划是否最新
  python3 _tools/ui_spec.py --game-dir . --init     # 写 design/ui-spec.json 起始稿
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(os.path.dirname(TOOLS), "vendor")
for _p in (TOOLS, VENDOR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import art_core as dm  # noqa: E402  (vendor：hex/亮度/WCAG 对比度)
import art_core as asset_style  # noqa: E402  (vendor：art-contract / blueprint 统一入口)

EXIT_PASS = 0
EXIT_STALE = 1
EXIT_WARN = 10
EXIT_HARD = 30
EXIT_ENV_GAP = 40

SCHEMA_VERSION = 1
SPEC_REL = os.path.join("design", "ui-spec.json")
PLAN_REL = os.path.join("assets", "ui", "ui-plan.json")

TOKEN_KEYS = ("bg", "panel", "text", "accent", "danger", "ok")
WCAG_TEXT = 4.5      # 正文对比度（已有硬门，design_materialize 同值）
WCAG_NON_TEXT = 3.0  # 关键图形/强调色（WCAG 1.4.11；本项目先按 warn，见 README）

INTERACTIVE_STATES = ("normal", "hover", "pressed", "disabled", "focus")

# kind → 主题类 + 状态集 + 是否交互（命中区审计对象）
KINDS = {
    "button": {
        "theme_class": "Button", "interactive": True,
        "states": INTERACTIVE_STATES,
        "defaults": {"bg": "accent", "border": "outline", "radius": 16, "border_width": 2,
                     "padding": [28, 14], "font_size": "body"},
    },
    "checkbox": {
        "theme_class": "CheckBox", "interactive": True,
        "states": INTERACTIVE_STATES,
        "defaults": {"bg": "panel", "border": "outline", "radius": 8, "border_width": 2,
                     "padding": [12, 8], "font_size": "body"},
    },
    "line_edit": {
        "theme_class": "LineEdit", "interactive": True,
        "states": ("normal", "focus", "read_only"),
        "defaults": {"bg": "panel", "border": "outline", "radius": 10, "border_width": 2,
                     "padding": [16, 10], "font_size": "body"},
    },
    "panel": {
        "theme_class": "Panel", "interactive": False,
        "states": ("normal",),
        "defaults": {"bg": "panel", "border": "outline", "radius": 18, "border_width": 3,
                     "padding": [24, 20], "font_size": "body"},
    },
    "progress": {
        "theme_class": "ProgressBar", "interactive": False,
        "states": ("background", "fill"),
        "defaults": {"bg": "panel", "border": "outline", "radius": 10, "border_width": 2,
                     "padding": [0, 0], "font_size": "caption"},
    },
    "separator": {
        "theme_class": "HSeparator", "interactive": False,
        "states": ("normal",),
        "defaults": {"bg": "outline", "border": "outline", "radius": 0, "border_width": 0,
                     "padding": [0, 0], "font_size": "body"},
    },
    "label": {
        "theme_class": "Label", "interactive": False,
        "states": ("normal",),
        "defaults": {"bg": "panel", "border": "outline", "radius": 0, "border_width": 0,
                     "padding": [0, 0], "font_size": "body"},
    },
}

BACKENDS = ("procedural", "textured", "library")

# 派生色：全部由 6 个令牌确定性混合而来（整数四舍五入，跨平台可复现）
MIX = {
    "outline_fallback": ("text", "bg", 0.62),
    "text_muted": ("text", "bg", 0.40),
    "accent_hover": ("accent", "text", 0.12),
    "accent_pressed": ("accent", "bg", 0.18),
    "danger_hover": ("danger", "text", 0.12),
    "danger_pressed": ("danger", "bg", 0.18),
    "disabled_bg": ("panel", "bg", 0.45),
    "disabled_font": ("text", "bg", 0.55),
    "panel_hover": ("panel", "text", 0.08),
    "panel_pressed": ("panel", "text", 0.14),
    "placeholder": ("text", "bg", 0.45),
}

DEFAULT_TEXT_SIZES = {"body": 36, "title": 72, "caption": 28}
DEFAULT_RESOLUTIONS = ((1920, 1080), (1280, 720), (960, 540))
DEFAULT_SPACING = 12
DEFAULT_SAFE_MARGIN = 24


# ---------------------------------------------------------------------------
# 颜色工具（零正则；hex 解析复用 design_materialize）
# ---------------------------------------------------------------------------

def hex_to_rgb(value: str):
    return dm._hex_to_rgb(value)


def rgb_to_hex(rgb) -> str:
    return "#%02X%02X%02X" % (int(rgb[0]), int(rgb[1]), int(rgb[2]))


def mix_hex(a: str, b: str, t: float) -> str:
    """a→b 线性混合 t∈[0,1]，逐通道 round-half-up（确定性）。"""
    ra, rb = hex_to_rgb(a), hex_to_rgb(b)
    if ra is None or rb is None:
        return "#000000"
    out = []
    for i in range(3):
        value = ra[i] + (rb[i] - ra[i]) * t
        out.append(int(value + 0.5))
    return rgb_to_hex(out)


def contrast(fg: str, bg: str) -> float:
    return dm.wcag_contrast(fg, bg)


def darker_or_lighter(base: str, toward: str, t: float) -> str:
    return mix_hex(base, toward, t)


# ---------------------------------------------------------------------------
# spec 读取与校验
# ---------------------------------------------------------------------------

def load_json(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _error(errors: list, path: str, message: str) -> None:
    errors.append(f"{path}: {message}")


def _check_pair(value, path: str, errors: list, minimum: float, *, strict_positive: bool) -> None:
    ok = (isinstance(value, (list, tuple)) and len(value) == 2
          and all(_is_num(v) for v in value))
    if not ok:
        _error(errors, path, "必须是 [x, y] 两个数字")
        return
    for axis, item in zip("xy", value):
        if strict_positive and not item > 0:
            _error(errors, path, f"{axis} 必须 > 0（实际 {item}）")
        elif item < minimum:
            _error(errors, path, f"{axis} 必须 >= {minimum}（实际 {item}）")


def resolve_tokens(spec: dict, game_dir: str) -> tuple[dict, list, str]:
    """令牌真源：spec.tokens > art-contract.ui_theme > blueprint.art_direction.ui_theme。"""
    warnings: list = []
    declared = spec.get("tokens")
    if isinstance(declared, dict) and all(key in declared for key in TOKEN_KEYS):
        source = "ui-spec"
        tokens = {key: str(declared.get(key) or "") for key in TOKEN_KEYS}
    else:
        if isinstance(declared, dict):
            missing = [key for key in TOKEN_KEYS if key not in declared]
            warnings.append("ui-spec.tokens 缺键 " + ", ".join(missing) + "，回落到 art-contract")
        art = asset_style.load_art_source(game_dir)
        theme = art.get("ui_theme") or {}
        if not isinstance(theme, dict) or not all(key in theme for key in TOKEN_KEYS):
            return {}, warnings, "missing"
        source = art.get("source") or "art-source"
        tokens = {key: str(theme.get(key) or "") for key in TOKEN_KEYS}
    return tokens, warnings, source


def derive_palette(tokens: dict, outline_color: str | None) -> dict:
    """生成派生色：所有下游（主题/门/审图）共用同一套混合公式。"""
    palette = dict(tokens)
    outline = outline_color if hex_to_rgb(outline_color or "") else None
    if outline is None:
        a, b, t = MIX["outline_fallback"]
        outline = mix_hex(tokens[a], tokens[b], t)
    palette["outline"] = outline
    for name, (a, b, t) in MIX.items():
        if name == "outline_fallback":
            continue
        palette[name] = mix_hex(tokens[a], tokens[b], t)
    return palette


def validate_spec(spec: dict, palette: dict) -> tuple[list, list]:
    """返回 (errors, warnings)。只判工程事实：键齐、类型、状态集、对比度。"""
    errors: list = []
    warnings: list = []

    if not isinstance(spec, dict):
        return ["ui-spec 顶层必须是对象"], warnings
    if spec.get("schema_version") != SCHEMA_VERSION:
        _error(errors, "schema_version", f"必须等于 {SCHEMA_VERSION}")
    game_id = spec.get("game_id")
    if not isinstance(game_id, str) or not game_id.strip():
        _error(errors, "game_id", "必须是非空字符串")

    for key in TOKEN_KEYS:
        value = palette.get(key)
        if hex_to_rgb(value or "") is None:
            _error(errors, f"tokens.{key}", f"不是合法 #RRGGBB：{value!r}")

    # 对比度：text 对 bg/panel 是既有硬门（design_materialize 同口径）
    if all(hex_to_rgb(palette.get(k) or "") for k in ("text", "bg", "panel")):
        for bg_key in ("panel", "bg"):
            ratio = contrast(palette["text"], palette[bg_key])
            if ratio < WCAG_TEXT:
                _error(errors, f"tokens.text", f"对 {bg_key} 对比度 {ratio:.2f} < {WCAG_TEXT}")
        # 强调/危险色先按 warn（本项目质检门铁律：审美类不上硬门；可读性事实达标即可）
        for key in ("accent", "danger"):
            if hex_to_rgb(palette.get(key) or ""):
                ratio = contrast(palette[key], palette["panel"])
                if ratio < WCAG_NON_TEXT:
                    warnings.append(
                        f"tokens.{key} 对 panel 对比度 {ratio:.2f} < {WCAG_NON_TEXT}"
                        f"（WCAG 1.4.11 关键图形；先记 warn）")

    if spec.get("reference_res") is not None:
        _check_pair(spec.get("reference_res"), "reference_res", errors, 320, strict_positive=True)

    stretch = spec.get("stretch")
    if stretch is not None and not isinstance(stretch, dict):
        _error(errors, "stretch", "必须是对象 {mode, aspect, scale_mode}")
    elif isinstance(stretch, dict):
        if stretch.get("mode") not in ("canvas_items", "viewport", "disabled"):
            _error(errors, "stretch.mode", "必须是 canvas_items / viewport / disabled")
        if stretch.get("aspect") not in ("keep", "expand", "keep_width", "keep_height"):
            _error(errors, "stretch.aspect", "必须是 keep / expand / keep_width / keep_height")
        if stretch.get("scale_mode") not in ("fractional", "integer"):
            _error(errors, "stretch.scale_mode", "必须是 fractional / integer")

    min_target = spec.get("min_target_px", 44)
    if not _is_int(min_target) or min_target < 24:
        _error(errors, "min_target_px", "必须是 >= 24 的整数（逻辑像素，1080p 口径）")
    recommended = spec.get("recommended_target_px", 48)
    if not _is_int(recommended) or recommended < min_target:
        _error(errors, "recommended_target_px", f"必须是 >= min_target_px 的整数")

    text_sizes = spec.get("text_sizes")
    if not isinstance(text_sizes, dict):
        _error(errors, "text_sizes", "必须是对象 {body, title, caption}")
    else:
        for key, value in text_sizes.items():
            if not _is_int(value) or value <= 0:
                _error(errors, f"text_sizes.{key}", f"必须是正整数（实际 {value!r}）")
        body = text_sizes.get("body")
        if _is_int(body):
            # 字号阈值必须以**本项目的参考分辨率**为准。
            # 实测：360x640 竖屏手游的 21px 正文等价于 1080p 的 36px，
            # 用绝对 18/26 去判会把移动端游戏误报成「字号过小」。
            ref = spec.get("reference_res") or [1920, 1080]
            ref_h = int(ref[1]) if isinstance(ref, list) and len(ref) == 2 and _is_int(ref[1]) else 1080
            scale = (ref_h / 1080.0) if ref_h > 0 else 1.0
            pc_floor = max(10, int(round(18 * scale)))
            tv_floor = max(14, int(round(26 * scale)))
            if body < pc_floor:
                _error(errors, "text_sizes.body",
                       f"{ref_h}p 参考分辨率下正文 {body}px < {pc_floor}px（PC 可读下限）")
            elif body < tv_floor:
                warnings.append(
                    f"text_sizes.body={body} < {tv_floor}（{ref_h}p 参考分辨率的主机/电视口径下限，先记 warn）")

    font = spec.get("font")
    if font is not None:
        if not isinstance(font, str) or not font.startswith("res://"):
            _error(errors, "font", "必须是以 res:// 开头的路径字符串（或省略）")

    audit = spec.get("audit")
    if audit is not None:
        if not isinstance(audit, dict):
            _error(errors, "audit", "必须是对象")
        else:
            resolutions = audit.get("resolutions", [])
            if not isinstance(resolutions, list):
                _error(errors, "audit.resolutions", "必须是数组")
            else:
                ref = spec.get("reference_res") or [0, 0]
                for index, item in enumerate(resolutions):
                    _check_pair(item, f"audit.resolutions[{index}]", errors, 320,
                                strict_positive=True)
                    if isinstance(item, (list, tuple)) and len(item) == 2 and ref[0] and ref[1]:
                        # 超出参考分辨率时 integer 缩放会失效（内容装不下），先记 warn
                        if item[0] < ref[0] * 0.5 or item[1] < ref[1] * 0.5:
                            warnings.append(
                                f"audit.resolutions[{index}]={item} 小于参考分辨率一半，"
                                f"integer 缩放可能装不下（先记 warn）")

    components = spec.get("components")
    if not isinstance(components, list) or not components:
        _error(errors, "components", "必须是非空数组")
        return errors, warnings

    seen = set()
    for index, comp in enumerate(components):
        path = f"components[{index}]"
        if not isinstance(comp, dict):
            _error(errors, path, "必须是对象")
            continue
        cid = comp.get("id")
        if not isinstance(cid, str) or not cid.strip():
            _error(errors, f"{path}.id", "必须是非空字符串")
        elif cid in seen:
            _error(errors, f"{path}.id", f"重复的组件 id：{cid}")
        else:
            seen.add(cid)
            path = f"components[{index}]({cid})"
        kind = comp.get("kind")
        if kind not in KINDS:
            _error(errors, f"{path}.kind", f"未知 kind：{kind!r}（支持 {', '.join(KINDS)}）")
            continue
        backend = comp.get("backend", "procedural")
        if backend not in BACKENDS:
            _error(errors, f"{path}.backend", f"必须是 {', '.join(BACKENDS)}")
        states = comp.get("states")
        required = list(KINDS[kind]["states"])
        if states is None:
            states = required
        elif not isinstance(states, list) or not all(isinstance(s, str) for s in states):
            _error(errors, f"{path}.states", "必须是字符串数组")
            states = required
        else:
            missing = [s for s in required if s not in states]
            if missing:
                _error(errors, f"{path}.states", "缺少必需状态：" + ", ".join(missing))
        if comp.get("size") is not None:
            _check_pair(comp["size"], f"{path}.size", errors, 8, strict_positive=True)
        if comp.get("padding") is not None:
            _check_pair(comp["padding"], f"{path}.padding", errors, 0, strict_positive=False)
        for key in ("radius", "border"):
            if comp.get(key) is not None and not _is_num(comp[key]):
                _error(errors, f"{path}.{key}", "必须是数字")
        nine = comp.get("nine_slice")
        if nine is not None and nine is not True:
            # True = 自动（按圆角+描边算切边），见 _nine_slice()；对象 = 显式覆盖
            if not isinstance(nine, dict):
                _error(errors, f"{path}.nine_slice",
                       "必须是 true（自动）或对象 {left, top, right, bottom}")
            else:
                for side in ("left", "top", "right", "bottom"):
                    value = nine.get(side)
                    if not _is_num(value) or value < 0:
                        _error(errors, f"{path}.nine_slice.{side}", "必须是 >= 0 的数字")
        if backend != "procedural":
            artifact = comp.get("artifact")
            state_artifacts = comp.get("state_artifacts")
            if not artifact and not state_artifacts:
                _error(errors, f"{path}.artifact",
                       "非 procedural 后端必须给 artifact 或 state_artifacts")
            if artifact is not None and not isinstance(artifact, str):
                _error(errors, f"{path}.artifact", "必须是字符串路径")
            if state_artifacts is not None:
                if not isinstance(state_artifacts, dict):
                    _error(errors, f"{path}.state_artifacts", "必须是 {state: path} 对象")
                else:
                    for state, value in state_artifacts.items():
                        if state not in states:
                            _error(errors, f"{path}.state_artifacts",
                                   f"状态 {state} 不在 states 里")
                        if not isinstance(value, str):
                            _error(errors, f"{path}.state_artifacts.{state}",
                                   "必须是字符串路径")
        tokens_map = comp.get("tokens")
        if tokens_map is not None:
            if not isinstance(tokens_map, dict):
                _error(errors, f"{path}.tokens", "必须是 {role: 令牌名或 #RRGGBB}")
            else:
                for role, value in tokens_map.items():
                    if not isinstance(value, str) or not value:
                        _error(errors, f"{path}.tokens.{role}", "必须是非空字符串")
                    elif not value.startswith("#") and value not in palette:
                        _error(errors, f"{path}.tokens.{role}", f"未知令牌名：{value!r}")

    # 组内一致性预检（U6 的口径在这里固化，构建期即可看到）
    by_kind: dict = {}
    for comp in components:
        if isinstance(comp, dict) and comp.get("kind") in KINDS:
            by_kind.setdefault(comp["kind"], []).append(comp)
    for kind, items in sorted(by_kind.items()):
        if kind not in ("button", "panel"):
            continue
        radii = [comp.get("radius") for comp in items if _is_num(comp.get("radius"))]
        if len(radii) >= 2 and max(radii) - min(radii) > 2:
            warnings.append(
                f"{kind} 组圆角差 {max(radii) - min(radii)}px > 2px（同组控件视觉不齐，先记 warn）")

    return errors, warnings


# ---------------------------------------------------------------------------
# 组件计划展开（确定性：无时间戳、无随机、字典插入顺序固定）
# ---------------------------------------------------------------------------

def _resolve_color(value: str, palette: dict) -> str:
    if value.startswith("#"):
        return value.upper()
    return palette.get(value, value).upper()


def _pick_font_on(bg_hex: str, palette: dict) -> tuple[str, str]:
    """在 bg/text 两个令牌里选对比度更高的那个作为文字色（确定性）。"""
    bg = palette["bg"]
    text = palette["text"]
    return (bg, "bg") if contrast(bg, bg_hex) >= contrast(text, bg_hex) else (text, "text")


def _stylebox(bg: str, border: str, radius: float, border_width: float,
              padding, draw_center: bool = True, expand=(0, 0, 0, 0),
              shadow=None) -> dict:
    box = {
        "draw_center": bool(draw_center),
        "bg_color": bg,
        "border_color": border,
        "border_width": int(round(border_width)),
        "corner_radius": int(round(radius)),
        "content_margin": [int(round(padding[0])), int(round(padding[1]))],
        "expand_margin": [int(round(v)) for v in expand],
    }
    if shadow:
        # 投影是「看起来像设计过」与「看起来像占位块」之间最便宜的一步。
        # 只给有实心面的组件加（label/separator 这种没有面，加了反而脏）。
        box["shadow_color"] = shadow["color"]
        box["shadow_alpha"] = shadow["alpha"]
        box["shadow_size"] = int(round(shadow["size"]))
        box["shadow_offset"] = [int(round(shadow["offset"][0])), int(round(shadow["offset"][1]))]
    return box


# 投影随基准分辨率缩放：1080p 上 10px，720p 上约 7px，不会在小画布上糊成一团
SHADOW_SPECS = {
    "panel": {"size": 10, "offset": (0, 4), "alpha": 0.38},
    "button": {"size": 6, "offset": (0, 3), "alpha": 0.34},
    "progress": {"size": 4, "offset": (0, 2), "alpha": 0.30},
}


def shadow_for(kind: str, scale: float, color: str):
    spec = SHADOW_SPECS.get(kind)
    if not spec:
        return None
    return {"color": color, "alpha": spec["alpha"],
            "size": max(2, spec["size"] * scale),
            "offset": (spec["offset"][0] * scale, spec["offset"][1] * scale)}


def _state_artifacts(comp: dict, styleboxes: dict) -> dict | None:
    """按真实状态展开贴图路径：`x-normal.png` → `x-hover.png` / `x-focus.png` …

    状态的唯一真源是 KINDS[主题类].states 与这里的 styleboxes —— 别在别处再列一遍。
    """
    anchor = comp.get("artifact")
    if not anchor:
        return None
    if anchor.endswith("-normal.png"):
        stem = anchor[: -len("-normal.png")]
    else:
        stem = anchor[:-4] if anchor.endswith(".png") else anchor
    return {state: "%s-%s.png" % (stem, state) for state in styleboxes}


def _nine_slice(requested, radius: float, border: float) -> dict | None:
    """九宫格切边宽度 = 圆角 + 描边 + 1，四边相同。

    调用方（art_spec）只标「这件要贴图」，切边必须由这里算：只有这里同时知道
    圆角半径与描边宽度。切边太小会把圆角一起拉伸（Godot StyleBoxTexture 的
    texture_margin_* 是硬切，不认圆角）。
    """
    if not requested:
        return None
    if isinstance(requested, dict):
        return {key: int(round(float(requested.get(key, 0)))) for key in
                ("left", "top", "right", "bottom")}
    side = int(round(radius + border)) + 1
    return {"left": side, "top": side, "right": side, "bottom": side}


def build_component(comp: dict, palette: dict, scale: float = 1.0) -> dict:
    kind = comp["kind"]
    info = KINDS[kind]
    defaults = info["defaults"]
    overrides = comp.get("tokens") or {}
    comp_id = str(comp.get("id") or "")
    variant = str(comp.get("variant") or (comp_id.split(".", 1)[1] if "." in comp_id else "default")).lower()

    shadow = shadow_for(kind, scale, palette["bg"])

    def color(role: str, fallback: str) -> str:
        if role in overrides:
            return _resolve_color(overrides[role], palette)
        return palette[fallback]

    radius = comp.get("radius", defaults["radius"])
    border = comp.get("border", defaults["border_width"])
    padding = comp.get("padding", defaults["padding"])
    states = list(comp.get("states") or info["states"])

    font_source = "text"
    styleboxes: dict = {}
    colors: dict = {}

    if kind in ("button", "checkbox"):
        if kind == "button" and variant in ("secondary", "ghost"):
            bg_role, hover_role, pressed_role = "panel", "panel_hover", "panel_pressed"
        elif kind == "button" and variant == "danger":
            bg_role, hover_role, pressed_role = "danger", "danger_hover", "danger_pressed"
        else:
            bg_role = defaults["bg"]
            hover_role = "panel_hover" if kind == "checkbox" else "accent_hover"
            pressed_role = "panel_pressed" if kind == "checkbox" else "accent_pressed"
        normal_bg = color("bg", bg_role)
        hover_bg = color("hover_bg", hover_role)
        pressed_bg = color("pressed_bg", pressed_role)
        disabled_bg = color("disabled_bg", "disabled_bg")
        border_color = color("border", defaults["border"])
        if kind == "button" and "text" in overrides:
            font_color = _resolve_color(overrides["text"], palette)
            font_source = "explicit"
        elif kind == "button":
            font_color, font_source = _pick_font_on(normal_bg, palette)
        else:
            font_color = color("text", "text")
        focus_border = color("focus_border", "text")
        styleboxes = {
            "normal": _stylebox(normal_bg, border_color, radius, border, padding,
                                shadow=shadow),
            "hover": _stylebox(hover_bg, border_color, radius, border, padding,
                               shadow=shadow),
            "pressed": _stylebox(pressed_bg, border_color, radius, border, padding),
            "disabled": _stylebox(disabled_bg, border_color, radius, border, padding),
            "focus": _stylebox(focus_border, focus_border, radius, border + 2, padding,
                               draw_center=False),
        }
        colors = {
            "font": font_color,
            "font_hover": font_color,
            "font_pressed": font_color,
            "font_focus": font_color,
            "font_disabled": color("disabled_font", "disabled_font"),
            "border": border_color,
        }
    elif kind == "line_edit":
        normal_bg = color("bg", defaults["bg"])
        border_color = color("border", defaults["border"])
        font_color = color("text", "text")
        styleboxes = {
            "normal": _stylebox(normal_bg, border_color, radius, border, padding),
            "focus": _stylebox(normal_bg, color("focus_border", "accent"), radius, border + 2,
                               padding),
            "read_only": _stylebox(color("disabled_bg", "disabled_bg"), border_color, radius,
                                   border, padding),
        }
        colors = {
            "font": font_color,
            "placeholder": color("placeholder", "placeholder"),
            "caret": color("caret", "accent"),
            "selection": color("selection", "accent"),
        }
    elif kind == "panel":
        bg = color("bg", defaults["bg"])
        border_color = color("border", defaults["border"])
        styleboxes = {"panel": _stylebox(bg, border_color, radius, border, padding,
                                         shadow=shadow)}
        colors = {"font": color("text", "text")}
    elif kind == "progress":
        fill = color("fill", "accent")
        bg = color("bg", defaults["bg"])
        border_color = color("border", defaults["border"])
        styleboxes = {
            "background": _stylebox(bg, border_color, radius, border, padding,
                                    shadow=shadow),
            "fill": _stylebox(fill, fill, radius, 0, padding),
        }
        colors = {"font": color("text", "text")}
    elif kind == "separator":
        line = color("color", "outline")
        styleboxes = {"separator": _stylebox(line, line, 0, 0, (0, 0))}
        colors = {}
    else:  # label
        styleboxes = {"normal": _stylebox("#000000", "#000000", 0, 0, (0, 0),
                                          draw_center=False)}
        # 裸文字会直接压在游戏自己的背景图上，而背景图的明暗不由主题决定。
        # 只保证「对 bg 令牌」的对比度不够：实测 hop-runner 白字压近白背景 1.04、
        # probe-ld 1.33、merge-watermelon 1.53 —— HUD 完全读不出。
        # 加一层背景色描边，等于给文字做像素级背板，任何底色上都站得住。
        # 描边取 **bg 令牌**（与文字色差最大的那一端），不用混合出来的 outline 角色：
        # i-am-rich 的 outline 是 #806E6D，与文字 #DAD2C0 只差 3.20，描边等于没画；
        # 取 bg #49313A 后文字/描边 7.83、描边/米色底 5+，才真正立得住。
        colors = {"font": color("text", "text"),
                  "outline": palette["bg"]}

    return {
        "id": comp["id"],
        "kind": kind,
        "variant": variant,
        "backend": comp.get("backend", "procedural"),
        "theme_class": info["theme_class"],
        "interactive": bool(info["interactive"]),
        "states": states,
        "size": list(comp.get("size") or []),
        "radius": int(round(radius)),
        "border": int(round(border)),
        "padding": [int(round(padding[0])), int(round(padding[1]))],
        "font_size": comp.get("font_size", defaults["font_size"]),
        "sample_text": comp.get("sample_text", ""),
        "colors": colors,
        "font_source": font_source,
        "styleboxes": styleboxes,
        "state_artifacts": (_state_artifacts(comp, styleboxes)
                            if comp.get("backend", "procedural") != "procedural" else None),
        "nine_slice": _nine_slice(comp.get("nine_slice"), radius, border),
        "artifact": comp.get("artifact"),
    }


def build_plan(spec: dict, palette: dict, tokens_source: str, spec_sha: str) -> dict:
    text_sizes = spec.get("text_sizes") or DEFAULT_TEXT_SIZES
    audit = spec.get("audit") or {}
    ref = spec.get("reference_res") or [1920, 1080]
    resolutions = audit.get("resolutions") or [list(item) for item in DEFAULT_RESOLUTIONS]
    ref_h = float(ref[1]) if len(ref) > 1 else 1080.0
    scale = max(0.4, min(1.5, ref_h / 1080.0)) if ref_h > 0 else 1.0
    components = [build_component(comp, palette, scale) for comp in spec["components"]]
    plan = {
        "schema_version": SCHEMA_VERSION,
        "game_id": spec["game_id"],
        "source_spec": SPEC_REL.replace(os.sep, "/"),
        "source_spec_sha256": spec_sha,
        "tokens": {key: palette[key].upper() for key in TOKEN_KEYS},
        "palette": {key: value.upper() for key, value in sorted(palette.items())},
        "tokens_source": tokens_source,
        "reference_res": [int(ref[0]), int(ref[1])],
        "stretch": spec.get("stretch") or {"mode": "canvas_items", "aspect": "keep",
                                           "scale_mode": "integer"},
        "safe_area": bool(spec.get("safe_area", True)),
        "safe_margin": int(spec.get("safe_margin", DEFAULT_SAFE_MARGIN)),
        "min_target_px": int(spec.get("min_target_px", 44)),
        "recommended_target_px": int(spec.get("recommended_target_px", 48)),
        "spacing": int(spec.get("spacing", DEFAULT_SPACING)),
        "text_sizes": {key: int(value) for key, value in text_sizes.items()},
        "font": spec.get("font"),
        "theme_path": spec.get("theme_path", "res://ui/theme.tres"),
        "audit": {"resolutions": [[int(pair[0]), int(pair[1])] for pair in resolutions],
                  "scene": audit.get("scene")},
        "components": components,
    }
    canonical = json.dumps(plan, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    plan["spec_hash"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return plan


def render_plan(plan: dict) -> str:
    return json.dumps(plan, ensure_ascii=False, indent=2) + "\n"


def load_spec(game_dir: str) -> tuple[dict | None, str, str]:
    """返回 (spec, 错误, spec_sha256)。spec 缺失时返回 None。"""
    path = os.path.join(game_dir, SPEC_REL)
    try:
        raw = open(path, "rb").read()
    except OSError:
        return None, f"读不到 {SPEC_REL}", ""
    try:
        spec = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"{SPEC_REL} 不是合法 JSON：{exc}", ""
    return spec, "", hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# 起始稿（--init）
# ---------------------------------------------------------------------------

STARTER_COMPONENTS = [
    {"id": "panel.base", "kind": "panel", "backend": "procedural", "size": [720, 480]},
    {"id": "button.primary", "kind": "button", "backend": "procedural", "size": [320, 96]},
    {"id": "button.secondary", "kind": "button", "backend": "procedural", "size": [320, 96],
     "tokens": {"bg": "panel"}},
    {"id": "progress.health", "kind": "progress", "backend": "procedural", "size": [420, 28]},
    {"id": "separator.base", "kind": "separator", "backend": "procedural"},
]


def starter_spec(game_dir: str) -> dict:
    art = asset_style.load_art_source(game_dir)
    tokens = art.get("ui_theme") or {}
    game_id = os.path.basename(os.path.abspath(game_dir))
    game_json = load_json(os.path.join(game_dir, "game.json"))
    if isinstance(game_json, dict) and game_json.get("id"):
        game_id = str(game_json["id"])
    return {
        "schema_version": SCHEMA_VERSION,
        "game_id": game_id,
        "tokens": {key: tokens.get(key) for key in TOKEN_KEYS} if tokens else {},
        "reference_res": [1920, 1080],
        "stretch": {"mode": "canvas_items", "aspect": "keep", "scale_mode": "integer"},
        "safe_area": True,
        "min_target_px": 44,
        "recommended_target_px": 48,
        "text_sizes": dict(DEFAULT_TEXT_SIZES),
        "spacing": DEFAULT_SPACING,
        "font": None,
        "audit": {"resolutions": [list(item) for item in DEFAULT_RESOLUTIONS], "scene": None},
        "components": STARTER_COMPONENTS,
    }


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def run(game_dir: str, *, check: bool, init: bool, force: bool = False) -> int:
    game_dir = os.path.abspath(game_dir)
    if not os.path.isdir(game_dir):
        print(f"ui_spec: 目录不存在 {game_dir}", file=sys.stderr)
        return EXIT_ENV_GAP

    if init:
        target = os.path.join(game_dir, SPEC_REL)
        if os.path.exists(target) and not force:
            print(f"ui_spec: {SPEC_REL} 已存在（拒绝覆盖；要重写加 --force）", file=sys.stderr)
            return EXIT_ENV_GAP
        spec = starter_spec(game_dir)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(spec, ensure_ascii=False, indent=2) + "\n")
        print(f"ui_spec: 已写入起始稿 {SPEC_REL}（需人工补 tokens/font/components）")
        return EXIT_PASS

    spec, error, spec_sha = load_spec(game_dir)
    if spec is None:
        print(f"ui_spec: {error}；先跑 --init 生成起始稿，或手写 design/ui-spec.json",
              file=sys.stderr)
        return EXIT_ENV_GAP

    tokens, token_warnings, tokens_source = resolve_tokens(spec, game_dir)
    if not tokens:
        print("ui_spec: 无令牌真源（ui-spec.tokens 与 art-contract/blueprint 都缺 ui_theme）",
              file=sys.stderr)
        return EXIT_HARD
    outline = None
    art = asset_style.load_art_source(game_dir)
    if hex_to_rgb(art.get("outline_color") or ""):
        outline = art["outline_color"]
    palette = derive_palette(tokens, outline)

    errors, warnings = validate_spec(spec, palette)
    warnings = token_warnings + warnings

    if errors:
        for item in errors:
            print(f"  [HARD] {item}", file=sys.stderr)
        print(f"ui_spec: HARD_FAIL（{len(errors)} 条）", file=sys.stderr)
        return EXIT_HARD

    plan = build_plan(spec, palette, tokens_source, spec_sha)
    rendered = render_plan(plan)
    plan_path = os.path.join(game_dir, PLAN_REL)
    current = ""
    if os.path.isfile(plan_path):
        with open(plan_path, encoding="utf-8") as fh:
            current = fh.read()

    if check:
        if current == rendered:
            print(f"ui_spec: {PLAN_REL} 最新（spec_hash={plan['spec_hash'][:12]}）")
        else:
            print(f"ui_spec: {PLAN_REL} 过期，请重跑 ui_spec", file=sys.stderr)
            return EXIT_STALE
    elif current != rendered:
        os.makedirs(os.path.dirname(plan_path), exist_ok=True)
        tmp = plan_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(rendered)
        os.replace(tmp, plan_path)
        print(f"ui_spec: 已生成 {PLAN_REL}（{len(plan['components'])} 个组件，"
              f"令牌源 {tokens_source}）")

    for item in warnings:
        print(f"  [WARN] {item}")
    verdict = "PASS_WITH_WARN" if warnings else "PASS"
    print(f"ui_spec: {verdict}（组件 {len(plan['components'])}，令牌源 {tokens_source}）")
    return EXIT_WARN if warnings else EXIT_PASS


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="UI 契约校验 + 组件计划生成")
    parser.add_argument("--game-dir", default=".")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--init", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    return run(args.game_dir, check=args.check, init=args.init, force=args.force)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
