#!/usr/bin/env python3
"""art_derive.py —— 从游戏的既有内容确定性推导美术方向。

输入（存在即读，缺失不报错）：
  game.json                     id / title / genre / tags / engine_version
  design/art-contract.json      palette / ui_theme / style / outline_* / rendering_mode
  design/blueprint.json         art_direction{palette,style,outline_color,...}
  assets/asset-spec.json        style.name / style.palette / style.palette_usage / assets
  game/**/*.tscn                实有界面根节点（Control / CanvasLayer）
  assets/sprites|backgrounds|ui 实有素材文件

输出：
  design/art-brief.json         美术总纲（风格 / 调色板角色 / UI 令牌 / 组件集 / 界面清单 /
                                素材缺口 / 渲染模式 / 分辨率基准）

设计原则：
- **纯确定性**：同一输入必出同一字节，重复跑 sha256 零漂移（无时间戳、无随机、无浮点打印噪声）。
- **零正则**：全部用 split/slice/startswith/字符集判断。
- **不猜艺术品味**：只做「角色指派 + 可读性校正」，不做审美判断。
- **缺失即降级并留痕**：没有美术设定的游戏走兜底调色板，并写 warning，不静默假装有设定。

用法：
  python3 art_derive.py --game-dir .            # 打印摘要
  python3 art_derive.py --game-dir . --json     # 打印 art-brief
  python3 art_derive.py --game-dir . --write    # 原子写入 design/art-brief.json
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(os.path.dirname(TOOLS), "vendor")
for _p in (TOOLS, VENDOR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import art_core  # noqa: E402  (vendor：颜色 / 对比度 / 美术源)

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_HARD = 30

SCHEMA_VERSION = 1
BRIEF_REL = os.path.join("design", "art-brief.json")
GAME_REL = "game.json"
ASSET_SPEC_REL = os.path.join("assets", "asset-spec.json")

TOKEN_KEYS = ("bg", "panel", "text", "accent", "danger", "ok")

# 令牌可读性下限（与 ui_spec 的 WCAG 口径一致；此处只用于自动校正，不重复判定）
TEXT_MIN_CONTRAST = 4.5
NON_TEXT_MIN_CONTRAST = 3.0

# 面板是承载内容的暗表面：相对亮度上限。超过它就不是面板而是高光块了。
PANEL_MAX_LUM = 0.22

# 分辨率基准：像素风走低分辨率整数缩放，其余走 1080p 等比扩展。
PIXEL_BASE = (640, 360)
HD_BASE = (1920, 1080)

# 像素风判定信号（在 style 名称 / art-contract.shape / rendering_mode 里找）
PIXEL_SIGNALS = ("pixel", "像素", "8-bit", "16-bit", "8bit", "16bit")

# UI 组件：基础集在任何游戏都要有（对应 ui_spec.STARTER_COMPONENTS 的口径）
BASE_COMPONENTS = (
    {"id": "panel.default", "kind": "panel"},
    {"id": "label.default", "kind": "label"},
    {"id": "label.title", "kind": "label", "size": "title"},
    {"id": "button.primary", "kind": "button"},
    {"id": "button.secondary", "kind": "button", "variant": "secondary"},
    {"id": "button.danger", "kind": "button", "variant": "danger"},
    {"id": "checkbox.default", "kind": "checkbox"},
    {"id": "line_edit.default", "kind": "line_edit"},
    {"id": "progress.default", "kind": "progress"},
    {"id": "separator.default", "kind": "separator"},
)

# 证据驱动的附加组件：命中玩法信号才加，不做「每个游戏都塞满」
EXTRA_COMPONENTS = (
    {"signal": ("hp", "health", "生命", "血量"), "need": "progress",
     "component": {"id": "progress.health", "kind": "progress", "variant": "health"}},
    {"signal": ("coin", "gold", "score", "金币", "分数"), "need": "label",
     "component": {"id": "label.score", "kind": "label", "variant": "score"}},
    {"signal": ("pause", "暂停"), "need": "button",
     "component": {"id": "button.icon-pause", "kind": "button", "variant": "ghost"}},
)

# game-art-forge 生成目录的标记文件：带它的目录一律不当输入。
# 否则本技能产出的 .tscn 会喂回 _find_tscn，推导结果每跑一次都不一样（实测踩过）。
GENERATED_MARKER = ".art-forge-generated"

SPRITE_DIRS = (os.path.join("assets", "sprites"),
               os.path.join("assets", "characters"),
               os.path.join("assets", "items"))
BG_DIRS = (os.path.join("assets", "backgrounds"), os.path.join("assets", "bg"))
UI_DIRS = (os.path.join("assets", "ui"),)
# 字体与音频也要扫：spec 里 `type: font / sfx / bgm` 的条目同样需要
# 「磁盘上有没有」这个事实，否则会被误判成缺失。
# 2026-12-08 实测：merge-watermelon 报「磁盘缺 cjk-font, bgm-main」，
# 而 assets/fonts/NotoSansSC-Regular.otf 与 assets/audio/bgm-main.mp3 都在。
FONT_DIRS = (os.path.join("assets", "fonts"), os.path.join("assets", "misc"))
AUDIO_DIRS = (os.path.join("assets", "audio"), os.path.join("assets", "sfx"),
              os.path.join("assets", "music"))
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".svg")
FONT_SUFFIXES = (".otf", ".ttf", ".woff", ".woff2")
AUDIO_SUFFIXES = (".mp3", ".ogg", ".wav", ".flac")


# --- 读取 ------------------------------------------------------------------

def _read_json(game_dir: str, rel: str):
    path = os.path.join(game_dir, rel)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _list_files(game_dir: str, dirs, suffixes) -> list:
    """列出目录下指定后缀的文件（相对路径）。字体/音频用它，别复用图片那个。"""
    found = []
    for rel in dirs:
        root = os.path.join(game_dir, rel)
        if not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            if name.startswith("."):
                continue
            if os.path.splitext(name)[1].lower() not in suffixes:
                continue
            found.append(os.path.join(rel, name).replace(os.sep, "/"))
    return found


def _list_images(game_dir: str, dirs) -> list:
    found = []
    for rel in dirs:
        root = os.path.join(game_dir, rel)
        if not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            path = os.path.join(root, name)
            if not os.path.isfile(path):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext in IMAGE_SUFFIXES:
                found.append(os.path.join(rel, name).replace(os.sep, "/"))
    return sorted(found)


def _find_tscn(game_dir: str, limit: int = 200) -> list:
    """列出 .tscn（跳过 .godot/.git/build/exports）。"""
    skip = {".godot", ".git", "build", "exports", ".import", "node_modules", "addons"}
    out = []
    for root, dirs, files in os.walk(game_dir):
        dirs[:] = sorted(d for d in dirs if d not in skip and not d.startswith("."))
        if GENERATED_MARKER in files:
            dirs[:] = []          # 我们自己的产物目录：不深入
            continue
        for name in sorted(files):
            if name.endswith(".tscn"):
                rel = os.path.relpath(os.path.join(root, name), game_dir)
                out.append(rel.replace(os.sep, "/"))
                if len(out) >= limit:
                    return sorted(out)
    return sorted(out)


def _screen_roots(game_dir: str, tscn_paths) -> list:
    """从 .tscn 头部识别界面根节点（Control / CanvasLayer）。

    只读前 4KB：.tscn 是文本格式，根节点在最前面。不解析整棵树。
    """
    screens = []
    for rel in tscn_paths:
        path = os.path.join(game_dir, rel)
        try:
            with open(path, "rb") as fh:
                head = fh.read(4096).decode("utf-8", "replace")
        except OSError:
            continue
        if "type=\"Control\"" not in head and "type=\"CanvasLayer\"" not in head:
            continue
        node_name = ""
        for line in head.splitlines():
            if line.startswith("[node name="):
                start = line.find('"')
                end = line.find('"', start + 1) if start >= 0 else -1
                if start >= 0 and end > start:
                    node_name = line[start + 1:end]
                break
        screens.append({"scene": rel, "root": node_name or "Root"})
    return screens


# --- 调色板角色指派 --------------------------------------------------------

def _hue_chroma(hex_value: str):
    """返回 (hue_deg, chroma, lightness)。非法返回 None。"""
    rgb = art_core.hex_to_rgb(hex_value)
    if rgb is None:
        return None
    r, g, b = (v / 255.0 for v in rgb)
    hi, lo = max(r, g, b), min(r, g, b)
    chroma = hi - lo
    lightness = (hi + lo) / 2.0
    if chroma == 0:
        return (0.0, 0.0, lightness)
    if hi == r:
        hue = 60.0 * (((g - b) / chroma) % 6)
    elif hi == g:
        hue = 60.0 * (((b - r) / chroma) + 2)
    else:
        hue = 60.0 * (((r - g) / chroma) + 4)
    return (hue % 360.0, chroma, lightness)


def _pick_accent(palette, used_roles):
    """暖色（20°–70°）里彩度/明度乘积最高的；没有暖色就退到彩度最高。"""
    best = None
    best_score = -1.0
    for color in palette:
        if color in used_roles:
            continue
        info = _hue_chroma(color)
        if info is None:
            continue
        hue, chroma, light = info
        warm = 20.0 <= hue <= 70.0
        score = chroma * (0.6 + light) * (2.0 if warm else 0.6)
        if score > best_score:
            best_score, best = score, color
    return best


def _pick_hue_family(palette, used_roles, ranges):
    """在给定色相区间内挑彩度最高的颜色。ranges 是 [(lo,hi), ...]（含环绕）。"""
    best, best_chroma = None, 0.0
    for color in palette:
        if color in used_roles:
            continue
        info = _hue_chroma(color)
        if info is None:
            continue
        hue, chroma, _light = info
        hit = False
        for lo, hi in ranges:
            if lo <= hi:
                if lo <= hue <= hi:
                    hit = True
                    break
            else:  # 环绕（例如 345→15）
                if hue >= lo or hue <= hi:
                    hit = True
                    break
        if hit and chroma > best_chroma:
            best_chroma, best = chroma, color
    return best


def _desaturate(hex_value: str, max_chroma: float) -> str:
    """把颜色朝同明度的灰靠拢，使彩度不超过 max_chroma（0..1）。

    为什么需要：实测 probe-ld 的调色板全是高饱和色
    (['#6EE7A8','#3FB37A','#E67E22','#F1C40F','#3D4A6B','#9AA7C7'])，
    机械取「最亮」会把荧光绿 #6EE7A8 当正文色——技术上对比度够，但语义是错的。
    正文与底色必须是中性色，饱和度留给 accent/danger/ok。
    """
    rgb = art_core.hex_to_rgb(hex_value)
    if rgb is None:
        return hex_value
    r, g, b = (v / 255.0 for v in rgb)
    hi, lo = max(r, g, b), min(r, g, b)
    chroma = hi - lo
    if chroma <= max_chroma or chroma <= 1e-6:
        return hex_value
    keep = max_chroma / chroma
    gray = (hi + lo) / 2.0
    moved = []
    for value in (r, g, b):
        mixed = gray + (value - gray) * keep
        mixed = 0.0 if mixed < 0.0 else (1.0 if mixed > 1.0 else mixed)
        moved.append(int(round(mixed * 255)))
    return "#%02X%02X%02X" % (moved[0], moved[1], moved[2])


def _shift_lightness(hex_value: str, delta: float) -> str:
    """整体平移亮度（-1..1）。用于合成调色板里缺的角色色，结果确定。"""
    rgb = art_core.hex_to_rgb(hex_value)
    if rgb is None:
        return hex_value
    moved = []
    for value in rgb:
        scaled = value / 255.0 + delta
        scaled = 0.0 if scaled < 0.0 else (1.0 if scaled > 1.0 else scaled)
        moved.append(int(round(scaled * 255)))
    return "#%02X%02X%02X" % (moved[0], moved[1], moved[2])


def _nudge_for_contrast(fg: str, bg: str, minimum: float, steps: int = 24) -> str:
    """朝「离 bg 更远」的方向逐级调亮度，直到对比度达标或步数用尽。

    确定性：每次固定 +6% 或 −6% 亮度，取第一个达标的。
    """
    if art_core.wcag_contrast(fg, bg) >= minimum:
        return fg
    rgb_fg = art_core.hex_to_rgb(fg)
    rgb_bg = art_core.hex_to_rgb(bg)
    if rgb_fg is None or rgb_bg is None:
        return fg
    fg_lum = art_core.relative_luminance(rgb_fg)
    bg_lum = art_core.relative_luminance(rgb_bg)
    direction = 1.0 if fg_lum >= bg_lum else -1.0
    for step in range(1, steps + 1):
        delta = 0.06 * step * direction
        moved = []
        for value in rgb_fg:
            scaled = value / 255.0 + delta
            scaled = 0.0 if scaled < 0.0 else (1.0 if scaled > 1.0 else scaled)
            moved.append(int(round(scaled * 255)))
        candidate = "#%02X%02X%02X" % (moved[0], moved[1], moved[2])
        if art_core.wcag_contrast(candidate, bg) >= minimum:
            return candidate
    # 反向再试一轮（判错方向时仍能收口）
    for step in range(1, steps + 1):
        delta = -0.06 * step * direction
        moved = []
        for value in rgb_fg:
            scaled = value / 255.0 + delta
            scaled = 0.0 if scaled < 0.0 else (1.0 if scaled > 1.0 else scaled)
            moved.append(int(round(scaled * 255)))
        candidate = "#%02X%02X%02X" % (moved[0], moved[1], moved[2])
        if art_core.wcag_contrast(candidate, bg) >= minimum:
            return candidate
    return fg


def derive_tokens(source: dict, warnings: list) -> dict:
    """派 6 个 UI 令牌。优先用 art-contract.ui_theme，缺失才从 palette 推。"""
    explicit = dict(source.get("ui_theme") or {})
    palette = [c for c in (source.get("palette") or []) if art_core.hex_to_rgb(c)]
    tokens = {}

    if len(explicit) == len(TOKEN_KEYS) and all(
            art_core.hex_to_rgb(explicit.get(k)) for k in TOKEN_KEYS):
        tokens = {k: explicit[k] for k in TOKEN_KEYS}
        origin = "art-contract.ui_theme"
        # 显式声明的不自动改（尊重既有艺术契约），只把不达标项记成 warning
        for pair, minimum, label in (("text/bg", TEXT_MIN_CONTRAST, "U5"),
                                     ("text/panel", TEXT_MIN_CONTRAST, "U5")):
            fg_key, bg_key = pair.split("/")
            ratio = art_core.wcag_contrast(tokens[fg_key], tokens[bg_key])
            if ratio < minimum:
                warnings.append("art-contract 声明的 %s 对 %s 对比度 %.2f < %.1f（%s），"
                                "令牌按契约保留，需人工决定是否调整"
                                % (fg_key, bg_key, ratio, minimum, label))
    else:
        origin = "derived.palette"
        if not palette:
            palette = list(art_core.DEFAULT_PALETTE)
            warnings.append("游戏没有任何调色板，使用兜底中性调色板（美术方向缺失）")

        ordered = sorted(((art_core.hex_luminance(c), c) for c in palette))
        used = set()
        bg = _desaturate(ordered[0][1], 0.20)
        used.add(bg)
        text = _desaturate(ordered[-1][1], 0.10)
        if text == bg:  # 极端窄调色板：把文字提到纯白
            text = "#F5F7FA"
        text_lum = art_core.hex_luminance(text)
        # panel：暗色里**彩度最低**的一档。
        # 面板是承载内容的背景，不能是主题色（实测把西瓜游戏的紫 #8E44AD 当 panel，
        # 危险色被迫提亮成粉 #FFA4A0）。排序键：(彩度, |亮度-bg亮度|, hex)。
        bg_lum = art_core.hex_luminance(bg)
        candidates = []
        for color in palette:
            if color in used:
                continue
            info = _hue_chroma(color)
            if info is None:
                continue
            _hue, chroma, _light = info
            lum = art_core.hex_luminance(color)
            if lum <= bg_lum + 0.08 and lum <= PANEL_MAX_LUM:   # 必须是暗表面
                candidates.append((round(chroma, 4), round(abs(lum - bg_lum), 4), color))
        if not candidates:
            # 放宽到「比文字暗、不是 bg 本身」，仍优先低彩度
            candidates = []
            for color in palette:
                if color == bg or color == text:
                    continue
                info = _hue_chroma(color)
                if info is None:
                    continue
                lum = art_core.hex_luminance(color)
                if lum < text_lum and lum <= PANEL_MAX_LUM:
                    candidates.append((round(info[1], 4), round(abs(lum - bg_lum), 4), color))
        # 排序必须对**两个分支**都生效。旧版只写在 `if not candidates` 里，
        # 主路径算出了排序键却从不排序 → panel 实际按调色板顺序取第一张暗色，
        # 「低彩度优先」形同虚设（i-am-rich-and-good 实测：取到饱和红 #B22720，
        # 压成玫瑰灰 #805452 后太亮，逼得 danger 一路压到近黑 #280000）。
        candidates.sort()
        if candidates:
            # 面板必须中性：候选即使低彩度也可能是饱和绿/紫，统一压到 ≤0.18
            panel = _desaturate(candidates[0][2], 0.18)
        else:
            # 调色板里没有任何可当面板的中性暗色 → 从 bg 提亮 6%，确定性合成
            panel = _shift_lightness(bg, 0.06)
            warnings.append("调色板里没有可用的次级底色，panel 由 bg 提亮 6%% 合成（#%s）"
                            % panel.lstrip("#"))
        used.add(panel)
        used.add(text)
        accent = _pick_accent(palette, used) or art_core.DEFAULT_PALETTE[3]
        used.add(accent)
        danger = _pick_hue_family(palette, used, [(345, 360), (0, 15)]) \
            or art_core.DEFAULT_PALETTE[4]
        used.add(danger)
        ok = _pick_hue_family(palette, used, [(90, 160)]) or art_core.DEFAULT_PALETTE[5]

        tokens = {"bg": bg, "panel": panel, "text": text,
                  "accent": accent, "danger": danger, "ok": ok}

        # 可读性自动校正（确定性、逐级调亮度）
        # 文字要同时对 bg 与 panel 达标，取两者里更严的那次校正
        fixed_text = tokens["text"]
        for backdrop in ("bg", "panel"):
            fixed_text = _nudge_for_contrast(fixed_text, tokens[backdrop], TEXT_MIN_CONTRAST)
        if fixed_text != tokens["text"]:
            warnings.append(
                "text 对 bg/panel 对比度不足，已自动调整到 %s（原 %s）"
                % (fixed_text, tokens["text"]))
            tokens["text"] = fixed_text
        for key, minimum in (("accent", NON_TEXT_MIN_CONTRAST),
                             ("danger", NON_TEXT_MIN_CONTRAST),
                             ("ok", NON_TEXT_MIN_CONTRAST)):
            fixed = _nudge_for_contrast(tokens[key], tokens["panel"], minimum)
            if fixed != tokens[key]:
                warnings.append("%s 对 panel 对比度不足，已自动调整到 %s（原 %s）"
                                % (key, fixed, tokens[key]))
                tokens[key] = fixed

    return {"tokens": tokens, "origin": origin}


# --- project.godot（渲染基准的唯一权威来源）--------------------------------

def _text_sizes(ref_h: int) -> dict:
    """字号按参考分辨率等比给，不写死 36/72/28。

    实测教训：把 1080p 口径的 36px 正文搬到 360x640 竖屏游戏上，36px = 屏宽 10%，
    Godot 实测按钮最小宽 200px > 固定宽 137px，文本直接溢出（U10 HARD）。
    以 1080p 的 36/72/28 为锚，按高度比例缩放，并给像素风/小屏兜一个下限。
    """
    scale = float(ref_h) / 1080.0
    body = int(round(36 * scale))
    title = int(round(72 * scale))
    caption = int(round(28 * scale))
    # 下限：再小的屏，正文字号也不低于 16px（否则 CJK 笔画糊成一团）
    return {"body": max(16, body), "title": max(24, title), "caption": max(12, caption)}


def _read_project_godot(game_dir: str) -> dict:
    """解析 project.godot 的 `[section]` + `key=value`，返回 {"section/key": value}。

    这是渲染基准的**权威来源**：Godot 自己就是照它初始化的，不存在推断误差。
    零正则：section 用 startswith("[")+切片，键值用 split("=", 1)。
    """
    path = os.path.join(game_dir, "project.godot")
    out = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            section = ""
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith(";"):
                    continue
                if line.startswith("[") and line.endswith("]"):
                    section = line[1:-1]
                    continue
                if "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
                    value = value[1:-1]
                out[(section + "/" + key) if section else key] = value
    except OSError:
        return {}
    return out


def _as_int(value, fallback=0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return fallback


# --- 风格 / 渲染模式 -------------------------------------------------------

def derive_style(source: dict, asset_spec, game: dict) -> dict:
    name = ""
    if asset_spec:
        name = ((asset_spec.get("style") or {}).get("name") or "")
    if not name:
        name = source.get("style") or ""
    blob = " ".join(str(x).lower() for x in
                    (name, source.get("shape") or "", source.get("rendering_mode") or "",
                     game.get("genre") or "", " ".join(game.get("tags") or [])))
    pixel = any(sig.lower() in blob for sig in PIXEL_SIGNALS)
    # shading / light 是 spec 里常写、但旧版整个丢掉的字段。
    # dodge-runner 的 spec 写着 `"shading": "flat"`、`"light": {"direction": "none"}`，
    # 丢了它们 style_anchor 只剩一句「描边 #0B1020」——出图模型拿不到画风约束。
    spec_style = (asset_spec or {}).get("style") or {}
    return {
        "name": name or None,
        "pixel_art": pixel,
        "source": source.get("source"),
        "outline_color": source.get("outline_color"),
        "outline_weight_pct": source.get("outline_weight_pct"),
        "shading": spec_style.get("shading"),
        "light": spec_style.get("light"),
    }


def derive_rendering(style: dict, source: dict, project: dict, warnings: list) -> dict:
    """渲染基准：project.godot 优先（权威），缺失才按像素风推断。

    实测差异极大——zombie-nightwatch 是 360x640 竖屏、afterlight-survival 是
    1280x720 横屏；凭风格名猜分辨率会直接把 UI 布局做错一个数量级。
    """
    width = _as_int(project.get("display/window/size/viewport_width"))
    height = _as_int(project.get("display/window/size/viewport_height"))
    mode = project.get("display/window/stretch/mode")
    aspect = project.get("display/window/stretch/aspect")
    scale_mode = project.get("display/window/stretch/scale_mode")

    if width > 0 and height > 0:
        basis = "project.godot"
        base = [width, height]
    else:
        warnings.append("project.godot 里读不到 viewport 尺寸，渲染基准按风格推断")
        base = list(PIXEL_BASE if style["pixel_art"] else HD_BASE)
        basis = "inferred"

    if mode not in ("canvas_items", "viewport"):
        mode = "viewport" if style["pixel_art"] else "canvas_items"
    if not scale_mode:
        scale_mode = "integer" if mode == "viewport" else "fractional"
    if not aspect:
        aspect = "keep"

    return {
        "mode": mode,
        "stretch_mode": aspect,
        "aspect": aspect,
        "base_resolution": base,
        "scale_mode": scale_mode,
        "basis": basis,
    }


# --- 代码构建的界面（很多游戏不用 .tscn，全靠 .gd new 出来）----------------

UI_API_SIGNALS = ("Control.new(", "Button.new(", "Label.new(", "Panel.new(",
                  "ProgressBar.new(", "CheckBox.new(", "LineEdit.new(",
                  "theme_type_variation", "add_theme_font_override",
                  "add_theme_stylebox_override", "add_theme_color_override")


def _code_built_ui(game_dir: str, limit: int = 400) -> dict:
    """扫描 .gd 判断界面是否在代码里构建，并收集玩法信号词。

    返回 {"files": [...], "hits": {...}}；hits 是信号词 → 命中计数。
    """
    skip = {".godot", ".git", "build", "exports", ".import", "addons", "node_modules"}
    hits = {}
    files = []
    for root, dirs, names in os.walk(game_dir):
        dirs[:] = sorted(d for d in dirs if d not in skip and not d.startswith("."))
        if GENERATED_MARKER in names:
            dirs[:] = []
            continue
        for name in sorted(names):
            if not name.endswith(".gd"):
                continue
            rel = os.path.relpath(os.path.join(root, name), game_dir).replace(os.sep, "/")
            try:
                with open(os.path.join(root, name), "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError:
                continue
            for sig in UI_API_SIGNALS:
                count = text.count(sig)
                if count:
                    hits[sig] = hits.get(sig, 0) + count
                    if rel not in files:
                        files.append(rel)
            if len(files) >= limit:
                return {"files": sorted(files), "hits": dict(sorted(hits.items()))}
    return {"files": sorted(files), "hits": dict(sorted(hits.items()))}


# --- 组件 / 界面 / 素材 ----------------------------------------------------

def derive_components(haystack: str) -> tuple:
    """基础 10 件 + 证据触发的附加件。返回 (components, added_ids)。"""
    components = [dict(c) for c in BASE_COMPONENTS]
    have = {c["id"] for c in components}
    added = []
    for rule in EXTRA_COMPONENTS:
        if not any(sig.lower() in haystack for sig in rule["signal"]):
            continue
        comp = dict(rule["component"])
        if comp["id"] in have:
            continue
        # 基础集里已有同名 kind 的非变体件时，只有变体件才追加
        if comp["id"] not in have:
            components.append(comp)
            have.add(comp["id"])
            added.append(comp["id"])
    return components, added


def _normalize_spec_assets(asset_spec) -> dict:
    """asset-spec.assets 有两种写法：dict（键=资产 id）与 list（元素含 id/name）。

    实测 12 个游戏里 5 个是 list。统一归一成 {id: entry}，不丢字段。
    """
    if not asset_spec:
        return {}
    raw = asset_spec.get("assets")
    if isinstance(raw, dict):
        return {str(k): (v if isinstance(v, dict) else {}) for k, v in raw.items()}
    if isinstance(raw, list):
        out = {}
        for index, item in enumerate(raw):
            if isinstance(item, dict):
                key = item.get("id") or item.get("name") or item.get("asset_id") or ("asset-%02d" % index)
            else:
                key = "asset-%02d" % index
            out[str(key)] = item if isinstance(item, dict) else {}
        return out
    return {}


# asset-spec 没声明背景、磁盘也没有时，由本层补一张。理由是 Owner 的边界：
# 「整个游戏的美术都由这个流水线负责」——没声明不等于不需要，只等于还没人声明。
DERIVED_BACKGROUND_ID = "bg-main"


def derive_background(style: dict, title: str = "") -> dict:
    """确定性生成一条背景资产（只拼已有事实，不编造画面内容）。

    第一版只写了「full-screen game background」→ 生成图里画了一个站在房间中央的人物，
    压根不是背景（2026-12-07 实测）。背景最容易踩的就是模型自动补主体，
    所以必须显式排除人物与文字，并把「这是环境、不是角色」写在前半句。
    """
    name = str((style or {}).get("name") or "").strip()
    palette = [str(c) for c in ((style or {}).get("palette") or [])][:3]
    # title 故意不进 desc：2026-12-07 实测，desc 里带 `"游戏名"` 会显著提高模型把标题文字画进图里的概率
    #（math-gate-runner / stack-runner 两张都被打回，原因都是顶部大字）。游戏名只留在 brief 元数据里。
    _ = title
    scene = ("empty environment background, no characters, no people, "
             "no text, no letters, no numbers, no signage, no UI, full-bleed scenery")
    bits = [scene]
    if name:
        bits.append(name)
    if palette:
        bits.append("palette " + " ".join(palette))
    return {
        "id": DERIVED_BACKGROUND_ID,
        "kind": "background",
        "desc": "，".join(bits),
        "why": "asset-spec 未声明背景、磁盘也没有 → 按「整个游戏美术由本流水线负责」补一张",
    }


CODE_REF_PREFIX = "res://assets/"
REF_SCAN_SKIP = {".godot", ".git", "build", "exports", ".import", "node_modules", "addons",
                 "assets"}
REF_SCAN_MAX_FILES = 120
REF_SCAN_MAX_BYTES = 400_000


def _scan_asset_refs(game_dir: str) -> list:
    """扫 .gd/.tscn 里引用的 res://assets/(sprites|backgrounds)/*.png。

    只认字符串里直接写出来的路径（preload/load/贴图字段都长这样），不猜、不拼。
    有界：最多 120 个文件 / 400KB，避免大仓把推导拖死。
    """
    found = set()
    files = 0
    budget = REF_SCAN_MAX_BYTES
    stop = False
    for root, dirs, names in os.walk(game_dir):
        if stop:
            break
        dirs[:] = [d for d in sorted(dirs) if d not in REF_SCAN_SKIP and not d.startswith(".")]
        for name in sorted(names):
            if not name.endswith(".gd") and not name.endswith(".tscn"):
                continue
            path = os.path.join(root, name)
            try:
                size = os.path.getsize(path)
                if size > budget:
                    continue
                text = io.open(path, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            budget -= size
            files += 1
            for line in text.splitlines():
                idx = line.find(CODE_REF_PREFIX)
                while idx >= 0:
                    end = idx
                    while end < len(line) and line[end] not in "\"' )},;\t":
                        end += 1
                    ref = line[idx:end]
                    if ref.endswith(".png"):
                        found.add(ref[len("res://"):])
                    idx = line.find(CODE_REF_PREFIX, end if end > idx else idx + 1)
            if files >= REF_SCAN_MAX_FILES:
                stop = True
                break
    return sorted(found)


def _manifest_assets(game_dir: str) -> list:
    """读 assets/asset-manifest.json 里已登记、且文件真在盘上的 <id, kind>。

    清单是「有人明确登记过这件东西在用」的记录，比猜测强得多。
    """
    doc = _read_json(game_dir, os.path.join("assets", "asset-manifest.json")) or {}
    out = []
    for row in doc.get("assets") or []:
        if not isinstance(row, dict):
            continue
        path = str(row.get("path") or "")
        ident = str(row.get("id") or "")
        if not ident or not path.endswith(".png"):
            continue
        if not os.path.isfile(os.path.join(game_dir, "assets", path)):
            continue
        if path.startswith("backgrounds/"):
            kind = "background"
        elif path.startswith("sprites/"):
            kind = "sprite"
        else:
            continue
        out.append({"id": ident, "kind": kind, "path": "assets/" + path})
    return out


def derive_adopted_assets(spec_assets: dict, sprite_files: list, bg_files: list, refs: list,
                          manifest_rows: list = ()) -> list:
    """把「代码引用到、但 asset-spec 没声明」的图登记进清单。

    只在有代码证据时登记：脚本里真的写了 res://assets/sprites/x.png。
    光「磁盘上有个文件」不够——可能是废弃素材，凭什么替人决定它还在用。
    2026-12-07 实测：i-am-rich-and-good 有 4 张卡牌图被脚本引用、清单里也早就有，
    但 asset-spec 不存在 → 推导层报「一件都没声明」，明明有素材却像空仓。
    """
    declared = set(spec_assets)
    disk = set(sprite_files) | set(bg_files)
    adopted = []
    for row in manifest_rows:
        ident = str(row.get("id") or "")
        if not ident or ident in declared:
            continue
        adopted.append({"id": ident, "kind": row["kind"],
                        "why": "已在 asset-manifest 登记但 asset-spec 未声明", "on_disk": True})
        declared.add(ident)
    for rel in refs:
        if any(tok in rel for tok in ("%s", "%d", "%i", "{", "}", "$")):
            # 代码里拼出来的路径（"res://assets/sprites/%s.png" % id）不是具体资产，
            # 拿它当声明只会造出 `%s` 这种幽灵条目。宁可不登记。
            continue
        stem = os.path.splitext(os.path.basename(rel))[0]
        if stem in declared:
            continue
        is_bg = rel.startswith("assets/backgrounds/") or rel.startswith("assets/bg/")
        adopted.append({
            "id": stem,
            "kind": "background" if is_bg else "sprite",
            "why": ("代码引用且磁盘存在，asset-spec 未声明" if rel in disk
                    else "代码引用但磁盘缺失，需要生成"),
            "on_disk": rel in disk,
        })
        declared.add(stem)
    return adopted


def _blueprint_visuals(game_dir: str) -> dict:
    """从 blueprint.json 的 entities 里取 `id → visual`。

    设计阶段的 `visual` 字段是给人看的角色/物件描述，出图 prompt 直接用得上；
    丢了它就只能拿 id 拼词（`u wanderer`），那不是美术描述。
    """
    blueprint = _read_json(game_dir, os.path.join("design", "blueprint.json")) or {}
    entities = blueprint.get("entities") or {}
    out = {}
    if isinstance(entities, dict):
        groups = entities.values()
    elif isinstance(entities, list):
        groups = [entities]
    else:
        groups = []
    for group in groups:
        if not isinstance(group, list):
            continue
        for row in group:
            if not isinstance(row, dict):
                continue
            asset_id = str(row.get("id") or "")
            visual = str(row.get("visual") or "").strip()
            # 同一 id 会出现两次：设计表里是完整描述，数值表里是「（数值表引用）」这种
            # 占位。保留更长的那个 —— 短的那条不是描述，是引用标记（2026-12-08 实测）。
            if asset_id and visual and len(visual) > len(out.get(asset_id, "")):
                out[asset_id] = visual
    return out


def derive_assets(game_dir: str, asset_spec) -> dict:
    spec_assets = _normalize_spec_assets(asset_spec)
    sprite_files = _list_images(game_dir, SPRITE_DIRS)
    bg_files = _list_images(game_dir, BG_DIRS)
    ui_files = _list_images(game_dir, UI_DIRS)
    font_files = _list_files(game_dir, FONT_DIRS, FONT_SUFFIXES)
    audio_files = _list_files(game_dir, AUDIO_DIRS, AUDIO_SUFFIXES)

    declared = sorted(spec_assets)
    by_type = {}
    for key in declared:
        entry = spec_assets.get(key) or {}
        kind = entry.get("type") or "unknown"
        by_type.setdefault(kind, []).append(key)

    adopted = derive_adopted_assets(spec_assets, sprite_files, bg_files,
                                    _scan_asset_refs(game_dir), _manifest_assets(game_dir))
    for item in adopted:
        by_type.setdefault(item["kind"], []).append(item["id"])
    merged = sorted(set(declared) | {item["id"] for item in adopted})

    # 把 spec 里跟尺寸/动效有关的字段原样带出去：下游要按声明出图，
    # 不能自己拍脑袋定 59px（2026-12-07 实测：afterlight 的 spec 明写 display_size 384，
    # 下游没读，生成了 59x59，主体只占 14%~23%）。
    # blueprint.json 的 entities[].visual 是设计阶段写的角色描述（比 id 拼词强得多）。
    # afterlight-survival 的 spec 只有 display_size，没有 shape/note，
    # 而 blueprint 里写着「末日废土青年男性幸存者，深色夹克与背包…」—— 不读它
    # 下游只能拿 `u wanderer` 当 prompt（2026-12-08）。
    blueprint_visual = _blueprint_visuals(game_dir)

    spec_meta = {}
    for key, entry in sorted(spec_assets.items()):
        row = {}
        # `shape` / `note` 是 spec 里作者写的人话描述，下游出图要用它当 prompt；
        # 只带尺寸字段会让 13 件资产全被判成「空 desc」（2026-12-08 实测 merge-watermelon）。
        for field in ("type", "display_size", "frame_size", "animation",
                      "shape", "note", "desc"):
            if isinstance(entry, dict) and field in entry:
                row[field] = entry[field]
        visual = blueprint_visual.get(str(key))
        if visual and "shape" not in row:
            row["shape"] = visual
        if row:
            spec_meta[str(key)] = row

    # 字体/音频这类「一两个文件代表整类」的资产，id 与文件名常常对不上
    # （merge-watermelon 的 spec 写 `cjk-font`，磁盘是 `NotoSansSC-Regular.otf`）。
    # 对它们用「类型级就绪」判断：只要该类型有文件在盘上，就不算缺。
    type_ready = {
        "font": bool(font_files),
        "audio": bool(audio_files),
    }

    return {
        "declared": merged,
        "type_ready": type_ready,
        "declared_by_kind": {k: sorted(set(v)) for k, v in sorted(by_type.items())},
        "on_disk": {"sprites": sprite_files, "backgrounds": bg_files, "ui": ui_files,
                    "fonts": font_files, "audio": audio_files},
        "spec_entries": spec_meta,
        "adopted": adopted,
        "counts": {"declared": len(merged), "sprites": len(sprite_files),
                   "backgrounds": len(bg_files), "ui": len(ui_files),
                   "adopted": len(adopted)},
    }


# --- 主流程 ----------------------------------------------------------------

def derive(game_dir: str) -> dict:
    game_dir = os.path.abspath(game_dir)
    warnings = []

    game = _read_json(game_dir, GAME_REL) or {}
    source = art_core.load_art_source(game_dir)
    asset_spec = _read_json(game_dir, ASSET_SPEC_REL)
    tscn = _find_tscn(game_dir)
    screens = _screen_roots(game_dir, tscn)

    if source.get("source") == "none":
        warnings.append("既无 design/art-contract.json 也无 blueprint.art_direction；"
                        "美术方向全部靠兜底推导，建议人工补一份 art-contract")
    elif source.get("source") == "assets-sampled":
        warnings.append("没有美术声明，调色板取自仓库已有素材（%d 色，确定性取色）；"
                        "这是推导结果，不是人的美术决定" % len(source.get("palette") or []))
    if asset_spec is None:
        warnings.append("没有 assets/asset-spec.json：素材清单只能靠扫描磁盘")
    # 字体是主题的硬前置：没有它 default_font 为空，ui_audit 会 HARD_FAIL，
    # 而那时候已经跑完 derive/spec/theme/fit/screen/wire 六个阶段了。
    # 提前在这里点名，能省掉一整轮白跑（2026-12-08 空白游戏实测）。
    font_files = _list_files(game_dir, FONT_DIRS, FONT_SUFFIXES)
    if not font_files:
        warnings.append("没有中文字体（assets/fonts/*.otf）：主题 default_font 会为空，"
                        "ui_audit 必判 HARD；从 _tools/fonts/ 拷一份进 assets/fonts/")

    style = derive_style(source, asset_spec, game)
    token_info = derive_tokens(source, warnings)
    project = _read_project_godot(game_dir)
    rendering = derive_rendering(style, source, project, warnings)
    code_ui = _code_built_ui(game_dir)

    # 玩法信号文本：组件集按证据收敛，不无条件铺满
    haystack_parts = [game.get("genre") or "", " ".join(game.get("tags") or []),
                      game.get("name") or "", game.get("purpose") or "",
                      " ".join(code_ui["hits"]),
                      " ".join(_normalize_spec_assets(asset_spec).keys()),
                      " ".join(s["scene"] for s in screens)]
    haystack = " ".join(haystack_parts).lower()
    components, added = derive_components(haystack)

    assets = derive_assets(game_dir, asset_spec)
    if assets.get("adopted"):
        gaps = [a["id"] for a in assets["adopted"] if not a.get("on_disk")]
        warnings.append("asset-spec 未声明但代码/清单里有 %d 件素材，已按证据登记%s"
                        % (len(assets["adopted"]),
                           ("（其中 %d 件磁盘缺失，需要生成：%s）" % (len(gaps), "、".join(gaps)))
                           if gaps else "（文件都在盘上，不会重烧）"))
    # 没有任何背景：补一张由本层推导的（只加声明，不加磁盘文件；缺口照旧算到生成之后）
    if not assets["counts"]["backgrounds"] and "background" not in assets["declared_by_kind"]:
        style_for_bg = dict(style or {})
        style_for_bg["palette"] = list(source.get("palette") or [])
        derived = derive_background(style_for_bg, game.get("name") or game.get("title") or "")
        assets["declared_by_kind"]["background"] = [derived["id"]]
        assets["declared"] = sorted(set(assets["declared"]) | {derived["id"]})
        assets["counts"]["declared"] += 1
        assets["derived"] = [derived]
        warnings.append("背景：asset-spec 未声明且磁盘为空，已推导 %s（待生成）" % derived["id"])

    brief = {
        "schema_version": SCHEMA_VERSION,
        "game_id": game.get("id") or os.path.basename(game_dir),
        "title": game.get("title") or source.get("title") or game.get("id"),
        "inputs": {
            "game_json": bool(game),
            "art_source": source.get("source"),
            "asset_spec": asset_spec is not None,
            "scene_count": len(tscn),
            "code_built_ui": bool(code_ui["files"]),
        },
        "warnings": warnings,
        "style": style,
        "rendering": rendering,
        "palette": {
            "all": list(source.get("palette") or []),
            "roles": token_info["tokens"],
            "origin": token_info["origin"],
        },
        "ui": {
            "tokens": token_info["tokens"],
            "radius": 8 if style["pixel_art"] else 12,
            "spacing": 12,
            "text_sizes": _text_sizes(rendering["base_resolution"][1]),
            "min_target_px": 44,
            "components": components,
            "auto_components": added,
            "screens": screens,
            "code_ui_files": code_ui["files"],
        },
        # 玩法信号也进 brief：art_screen 靠它决定建哪些界面（hud/pause/gameover）。
        # 原来只有内部 haystack 用 genre/tags，brief 里没有，art_screen 就拿不到
        # （2026-12-08 实测：一个「合成类」游戏只建出 main 一个界面）。
        "game": {
            "genre": game.get("genre"),
            "tags": list(game.get("tags") or []),
            "name": game.get("name"),
            "purpose": game.get("purpose"),
            "stage": game.get("stage"),
        },
        "assets": assets,
        "backend": "procedural",
        "notes": [
            "backend=procedural：UI 用 Godot StyleBoxFlat 程序化绘制，零贴图、零九宫格拉伸风险。",
            "需要贴图质感时把 backend 改成 texture，并给组件补 texture 字段（走 game-asset-forge 生成）。",
        ],
    }
    return brief


def write_brief(game_dir: str, brief: dict) -> str:
    """原子写入；内容没变就不碰文件（保住 mtime，重复跑零漂移）。"""
    path = os.path.join(os.path.abspath(game_dir), BRIEF_REL)
    text = json.dumps(brief, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            if fh.read() == text:
                return path
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return path


def render_summary(brief: dict) -> str:
    style = brief["style"]
    rendering = brief["rendering"]
    ui = brief["ui"]
    assets = brief["assets"]
    lines = [
        "art_derive: %s" % brief["game_id"],
        "  美术源      %s   风格 %s%s" % (
            brief["inputs"]["art_source"],
            style["name"] or "(未命名)",
            "  [像素风]" if style["pixel_art"] else ""),
        "  渲染        %s / %s / %dx%d / %s" % (
            rendering["mode"], rendering["stretch_mode"],
            rendering["base_resolution"][0], rendering["base_resolution"][1],
            rendering["scale_mode"]),
        "  令牌源      %s" % brief["palette"]["origin"],
        "  令牌        " + "  ".join("%s=%s" % (k, v)
                                     for k, v in brief["palette"]["roles"].items()),
        "  组件        %d 件（自动追加 %s）" % (
            len(ui["components"]), ", ".join(ui["auto_components"]) or "无"),
        "  界面        %d 个 .tscn 场景 / 代码构建 %s" % (
            len(ui["screens"]),
            ("是（%d 个 .gd）" % len(ui["code_ui_files"])) if ui["code_ui_files"] else "否"),
        "  素材        声明 %d / 磁盘 sprites %d, backgrounds %d, ui %d" % (
            assets["counts"]["declared"], assets["counts"]["sprites"],
            assets["counts"]["backgrounds"], assets["counts"]["ui"]),
    ]
    if brief["warnings"]:
        lines.append("  WARN        %d 条" % len(brief["warnings"]))
        for item in brief["warnings"]:
            lines.append("    - " + item)
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="从游戏内容确定性推导美术方向")
    parser.add_argument("--game-dir", default=".")
    parser.add_argument("--write", action="store_true", help="写入 design/art-brief.json")
    parser.add_argument("--json", action="store_true", help="打印完整 art-brief")
    args = parser.parse_args(argv)

    game_dir = os.path.abspath(args.game_dir)
    if not os.path.isdir(game_dir):
        print("art_derive: --game-dir 不是目录：%s" % game_dir, file=sys.stderr)
        return EXIT_INPUT

    brief = derive(game_dir)
    if args.write:
        path = write_brief(game_dir, brief)
        print("art_derive: 已写入 %s" % os.path.relpath(path, game_dir))
    if args.json:
        print(json.dumps(brief, ensure_ascii=False, indent=2, sort_keys=True))
    elif not args.write:
        print(render_summary(brief))
    else:
        print(render_summary(brief))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
