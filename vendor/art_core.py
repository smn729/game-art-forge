"""美术流水线共用的纯函数：颜色换算、WCAG 对比度、PNG 元数据探测、美术源解析。

设计取舍（现成优先留痕）：
- 这些函数原本散在 `games/_tools/design_materialize.py`、`asset_gate.py`、`asset_style.py`。
  为了技能自成一体（可移植到任何 Godot 项目），把**纯函数**下放为 vendor。
  重的素材生成链路照旧走 game-asset-forge，不复刻。
- 零正则：全部用长度/字符集/切片判断。

命名：对外用 `hex_to_rgb`；保留 `_hex_to_rgb` 别名，便于与旧代码逐行对照。
"""

from __future__ import annotations

import json
import os

FORBIDDEN_PNG_CHUNKS = ("tEXt", "iTXt", "zTXt", "eXIf")


# --- 颜色 -----------------------------------------------------------------

def hex_to_rgb(value: str):
    """#RRGGBB → (r,g,b)。非法返回 None（零正则，逐字符校验）。"""
    text = str(value or "").strip()
    if len(text) != 7 or not text.startswith("#"):
        return None
    digits = set("0123456789abcdefABCDEF")
    for ch in text[1:]:
        if ch not in digits:
            return None
    return (int(text[1:3], 16), int(text[3:5], 16), int(text[5:7], 16))


_hex_to_rgb = hex_to_rgb  # 兼容旧调用点


def relative_luminance(rgb) -> float:
    """WCAG 2.1 相对亮度。"""
    out = []
    for value in rgb:
        c = value / 255.0
        out.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]


_relative_luminance = relative_luminance


def wcag_contrast(fg_hex: str, bg_hex: str) -> float:
    """两色的 WCAG 对比度；任一侧非法返回 0.0（调用方据此判死）。"""
    fg = hex_to_rgb(fg_hex)
    bg = hex_to_rgb(bg_hex)
    if fg is None or bg is None:
        return 0.0
    l1, l2 = relative_luminance(fg), relative_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def hex_luminance(value: str) -> float:
    """十六进制串的相对亮度；非法返回 -1（排序时排到最后）。"""
    rgb = hex_to_rgb(value)
    return -1.0 if rgb is None else relative_luminance(rgb)


# --- PNG ------------------------------------------------------------------

def png_metadata_chunks(path: str) -> list:
    """返回 PNG 里命中的禁止块名（已排序去重）。非 PNG / 读不到返回空。

    水印/元数据清理是流程最后一步：ComfyUI 的 tEXt 工作流会随图入库。
    """
    try:
        with open(path, "rb") as fh:
            if fh.read(8) != b"\x89PNG\r\n\x1a\n":
                return []
            hits = set()
            while True:
                raw = fh.read(8)
                if len(raw) < 8:
                    break
                length = int.from_bytes(raw[:4], "big")
                ctype = raw[4:8].decode("latin-1", "replace")
                if ctype in FORBIDDEN_PNG_CHUNKS:
                    hits.add(ctype)
                if ctype == "IEND":
                    break
                fh.seek(length + 4, os.SEEK_CUR)
            return sorted(hits)
    except OSError:
        return []


# --- 美术源 ----------------------------------------------------------------

ART_CONTRACT_REL = "design/art-contract.json"
BLUEPRINT_REL = "design/blueprint.json"
ASSET_SPEC_REL = os.path.join("assets", "asset-spec.json")


def _read_json(rel: str, game_dir: str):
    path = os.path.join(game_dir, rel)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def load_art_source(game_dir: str) -> dict:
    """统一美术源入口：优先 art-contract，回落 blueprint.art_direction。

    返回 {palette, outline_color, outline_weight_pct, ui_theme, style, source}；
    一路取不到就返回 source="none" 与本模块的兜底调色板。
    """
    contract = _read_json(ART_CONTRACT_REL, game_dir)
    if contract:
        return {
            "palette": list(contract.get("palette") or []),
            "outline_color": contract.get("outline_color"),
            "outline_weight_pct": contract.get("outline_weight_pct"),
            "ui_theme": dict(contract.get("ui_theme") or {}),
            "style": contract.get("style"),
            "rendering_mode": contract.get("rendering_mode"),
            "shape": contract.get("shape"),
            "title": contract.get("title"),
            "source": "art-contract",
        }

    blueprint = _read_json(BLUEPRINT_REL, game_dir) or {}
    direction = blueprint.get("art_direction") or {}
    if isinstance(direction, dict) and direction:
        return {
            "palette": list(direction.get("palette") or []),
            "outline_color": direction.get("outline_color"),
            "outline_weight_pct": direction.get("outline_weight_pct"),
            "ui_theme": {},
            "style": direction.get("style"),
            "rendering_mode": None,
            "shape": None,
            "title": blueprint.get("title"),
            "source": "blueprint-fallback",
        }

    # 第三顺位：assets/asset-spec.json 的 style 段（实测 12 个游戏里最完整的调色板常在这里）
    spec = _read_json(ASSET_SPEC_REL, game_dir) or {}
    spec_style = spec.get("style") if isinstance(spec.get("style"), dict) else {}
    if spec_style and spec_style.get("palette"):
        return {
            "palette": list(spec_style.get("palette") or []),
            "outline_color": (spec_style.get("outline") or {}).get("color"),
            "outline_weight_pct": None,
            "ui_theme": {},
            "style": spec_style.get("name"),
            "rendering_mode": None,
            "shape": None,
            "title": spec.get("game_id"),
            "source": "asset-spec.style",
            "palette_usage": dict(spec_style.get("palette_usage") or {}),
        }

    # 最后一道：从**已有素材**取色。游戏没写任何美术声明，但磁盘上可能已经有
    # 背景图/精灵 —— 那时套中性兜底色会做出「近黑 UI 压在暖奶油背景上」的割裂感
    # （i-am-rich-and-good 实测就是这个组合）。取不到才用兜底常量。
    sampled = sample_palette_from_assets(game_dir)
    if sampled:
        return {
            "palette": sampled,
            "outline_color": None,
            "outline_weight_pct": None,
            "ui_theme": {},
            "style": None,
            "rendering_mode": None,
            "shape": None,
            "title": None,
            "source": "assets-sampled",
        }

    return {
        "palette": list(DEFAULT_PALETTE),
        "outline_color": "#111116",
        "outline_weight_pct": 4.0,
        "ui_theme": {},
        "style": None,
        "rendering_mode": None,
        "shape": None,
        "title": None,
        "source": "none",
    }


# 取色时扫这些目录（与 art_derive 的 on_disk 视图保持一致，但只取最像“画面”的两类）
SAMPLE_SPRITE_DIRS = ("assets/sprites", "assets/characters", "assets/items")
SAMPLE_BACKGROUND_DIRS = ("assets/backgrounds", "assets/bg")
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")

# 从素材取色的边界：宁可少取也不要慢、不要抖。
SAMPLE_IMAGE_MAX = 64          # 每张图先缩到这个尺寸再统计（确定性、够用）
SAMPLE_BG_LIMIT = 6
SAMPLE_SPRITE_LIMIT = 24
SAMPLE_ALPHA_MIN = 200         # 只统计接近不透明的像素（描边/抗锯齿边不算颜色）
SAMPLE_COLORS = 8


def sample_palette_from_assets(game_dir: str) -> list:
    """从游戏**已有素材**的像素里取主色（确定性）。

    解决的缺口：游戏既没 art-contract、也没 blueprint.art_direction、也没
    asset-spec.style 时，旧版直接套中性兜底调色板 —— 于是「背景是明亮暖奶油色、
    UI 却是近黑面板」这种明显不搭的组合被当成正常（i-am-rich-and-good 实测：
    背景主色 #E9B289 / #FBE5B2，UI bg 却是 #10141A）。

    边界：
      - 只读，不写任何文件；无素材返回 []（调用方回落 DEFAULT_PALETTE）
      - 背景优先（整屏最能代表场景），再精灵；各自限量、按路径排序
      - 每张图缩到 64x64 后统计，结果与机器算力无关
      - 用 PIL 的 MEDIANCUT 量化：同输入必出同颜色序列
    """
    try:
        from PIL import Image
    except ImportError:                      # 没装 Pillow 就当作没有素材
        return []

    candidates = []
    for sub, limit in ((SAMPLE_BACKGROUND_DIRS, SAMPLE_BG_LIMIT),
                       (SAMPLE_SPRITE_DIRS, SAMPLE_SPRITE_LIMIT)):
        found = []
        for rel in sub:
            root = os.path.join(game_dir, rel)
            if not os.path.isdir(root):
                continue
            for name in sorted(os.listdir(root)):
                low = name.lower()
                if not low.endswith(IMAGE_SUFFIXES):
                    continue
                path = os.path.join(root, name)
                if os.path.isfile(path):
                    found.append(path)
        candidates.extend(sorted(found)[:limit])

    if not candidates:
        return []

    pixels = []
    for path in candidates:
        try:
            with Image.open(path) as img:
                small = img.convert("RGBA").resize(
                    (SAMPLE_IMAGE_MAX, SAMPLE_IMAGE_MAX), Image.BILINEAR)
        except (OSError, ValueError):
            continue
        for r, g, b, a in small.getdata():
            if a >= SAMPLE_ALPHA_MIN:
                pixels.append((r, g, b))
    if not pixels:
        return []

    strip = Image.new("RGB", (len(pixels), 1))
    strip.putdata(pixels)
    quantized = strip.quantize(colors=SAMPLE_COLORS, method=Image.MEDIANCUT)
    palette = quantized.getpalette() or []
    counts = sorted(quantized.getcolors() or [], reverse=True)

    out = []
    for _count, index in counts:
        base = index * 3
        if base + 2 >= len(palette):
            continue
        color = "#%02X%02X%02X" % tuple(palette[base:base + 3])
        if color not in out:
            out.append(color)
    return out


# 兜底调色板：中性深底 + 一个暖强调 + 一个危险色 + 一个成功色。
# 只在游戏既无 art-contract 又无 blueprint.art_direction 时使用，且必须在
# art-brief.json 里标 warning，让下游知道这是「没有美术设定」的游戏。
DEFAULT_PALETTE = ("#10141A", "#1E2630", "#EDEAE3", "#C8703C", "#D2554A", "#4E8C6A")
