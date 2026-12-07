#!/usr/bin/env python3
"""art_assets.py —— 把 art-brief 翻译成 game-asset-forge 的 brief，并可选派发。

这一层是「统御」的落点：art-brief 只说「这个游戏声明了哪些资产、磁盘上还缺哪些」，
翻译成本层要补的 `{id, kind, desc, display_size}` 清单，交 `forge_cli.py init` 校验。

**默认不烧图**：没有 `--dispatch` 就只产出 brief 并让 forge 做 init 校验（不调 ComfyUI）。
生图/视频是 >15s 的重活，必须显式授权后才跑，且跑在后台（art_review 已有轮转机制）。

**desc 是薄弱环节，必须说清**：从资产 id 自动生成的 desc（"tower-gun" → "tower-gun"）
只能让 forge 走通校验，不构成美术描述。所以：
  · 每条自动 desc 都带 `"auto_desc": true`
  · brief 顶层列 `requires_human_desc`，让人一眼看到哪些还缺真描述
  · 用 `--desc-file` 传入人工写的 {id: desc} 覆盖，覆盖后该条不再标 auto

kind 映射与 forge 契约一致（见 game-asset-forge 的 SUPPORTED_KINDS）：
  static / vfx / background / layered_tower / sprite_sheet（后者必须带 clip_type +
  parent_id 或 ref_image）

用法：
  python3 art_assets.py --game-dir .                       # 只产出 brief + 校验
  python3 art_assets.py --game-dir . --write               # 写到 <game>/design/asset-forge-brief.json
  python3 art_assets.py --game-dir . --desc-file d.json    # 用人工描述覆盖
  python3 art_assets.py --game-dir . --write --dispatch    # 真的交给 forge（烧算力）
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(os.path.dirname(TOOLS), "vendor")
for _p in (TOOLS, VENDOR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import art_derive  # noqa: E402  (复用推导，单点真源)

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_ENV_GAP = 40
EXIT_HARD = 30

PY = sys.executable
BRIEF_REL = os.path.join("design", "asset-forge-brief.json")
BACKUP_REL = os.path.join("design", "art-brief.json")

FORGE_CLI_CANDIDATES = (
    os.path.expanduser("~/.agents/skills/game-asset-forge/scripts/forge_cli.py"),
    "/Users/sam/.agents/skills/game-asset-forge/scripts/forge_cli.py",
)

# asset-spec.type → forge kind。只有这五类能过 forge 闸门。
# 本流水线只产图。音频（sfx/bgm/music）与字体（font）在 spec 里合法存在，
# 但它们不由 game-art-forge 生成 —— 要明确标成「不归我管」，
# 而不是落进 skipped_kind 被当成「未知类型、无法翻译」。
NOT_IMAGE_KINDS = {"sfx", "bgm", "music", "audio", "sound", "font", "voice"}

KIND_MAP = {
    "static": "static",
    "sprite": "static",
    "vfx": "vfx",
    "effect": "vfx",
    "background": "background",
    "bg": "background",
    "layered_tower": "layered_tower",
    "tower": "layered_tower",
    "sprite_sheet": "sprite_sheet",
    "sheet": "sprite_sheet",
}

FORGE_KINDS = ("static", "vfx", "background", "layered_tower", "sprite_sheet")

# 精灵占参考高度的比例（工程常数，不是审美）：一屏能放下十几个角色。
SPRITE_HEIGHT_RATIO = 0.082
VFX_HEIGHT_RATIO = 0.062
TOWER_HEIGHT_RATIO = 0.13

DEFAULT_CLIP_TYPE = "cycle"


def find_forge_cli():
    for path in FORGE_CLI_CANDIDATES:
        if os.path.isfile(path):
            return path
    return None


def _spec_desc(entry: dict) -> str:
    """spec 里其实常写着人话（`shape` / `note` / `kind`），别丢掉。

    实测：merge-watermelon 的 spec 每条都有 `"shape": "grape 扁平矢量水果"`，
    但推导层只认 `desc` 字段，于是 13 件全被判成「空 desc」，下游只能拿
    id 硬拼出 `grape` 这种不构成美术描述的词（2026-12-08）。
    """
    for field in ("desc", "shape", "note", "prompt"):
        text = str((entry or {}).get(field) or "").strip()
        if text:
            return text
    return ""


def _humanize(asset_id: str) -> str:
    """把 id 变成人可读的英文短语（tower-gun-sheet → tower gun）。

    只做分隔符归一，不猜语义——猜出来的「描述」比没有更危险。
    """
    text = str(asset_id or "").replace("_", "-").replace(".", "-")
    parts = [p for p in text.split("-") if p]
    return " ".join(parts)


def _auto_kind(entry: dict) -> str:
    raw = str((entry or {}).get("type") or "").strip().lower()
    return KIND_MAP.get(raw, "static")


def _display_size(kind: str, entry: dict, ref_w: int, ref_h: int) -> list:
    """尺寸优先级：spec 的 display_size > frame_size > 按参考分辨率推 > 兜底 128。

    display_size 是美术自己声明的成品尺寸，必须尊重：实测 afterlight-survival 的 spec
    写的是 [384,384]，下游没读，按高度比算成 59x59，主体只占 14%~23%。
    """
    for field in ("display_size", "frame_size"):
        frame = (entry or {}).get(field)
        if isinstance(frame, list) and len(frame) == 2:
            try:
                return [int(frame[0]), int(frame[1])]
            except (TypeError, ValueError):
                pass
    if kind == "background":
        return [ref_w, ref_h]
    ratio = {"static": SPRITE_HEIGHT_RATIO, "vfx": VFX_HEIGHT_RATIO,
             "layered_tower": TOWER_HEIGHT_RATIO,
             "sprite_sheet": SPRITE_HEIGHT_RATIO}.get(kind, SPRITE_HEIGHT_RATIO)
    height = max(24, int(round(ref_h * ratio)))
    return [height, height]


def _undersized_on_disk(game_dir: str, asset_id: str, want, frame=None) -> bool:
    """磁盘上已有文件，但像素撑不起声明尺寸 → 该重烧，不能算「已就绪」。

    为什么需要这条：`already_on_disk` 原来只判「文件在不在」，
    于是 afterlight-survival 那批 59x59 的旧产物永远排在「已就绪」里，
    而 spec 声明的是 384/512 —— 重烧队列永远是空的，缺口永远消不掉（2026-12-08）。
    """
    if not (isinstance(want, list) and len(want) == 2 and want[0] > 0):
        return False
    path = None
    for sub in ("sprites", "backgrounds", "ui"):
        candidate = os.path.join(game_dir, "assets", sub, asset_id + ".png")
        if os.path.isfile(candidate):
            path = candidate
            break
    if path is None:
        return False
    try:
        from PIL import Image
    except ImportError:
        return False
    try:
        with Image.open(path) as image:
            actual = [int(image.size[0]), int(image.size[1])]
    except Exception:  # noqa: BLE001
        return False
    if isinstance(frame, list) and len(frame) == 2 and frame[0]:
        actual = [int(frame[0]), int(frame[1])]
    ratio = min(actual[0] / float(want[0]), actual[1] / float(want[1]))
    return ratio * 1.5 < 1.0      # 需要放大超过 1.5x


# shading / light 的取值 → 人话。只翻译 spec 里**已经写了**的事实，
# 不替作者补他没写的风格。
SHADING_WORDS = {"flat": "扁平色块", "cel": "赛璐璐分色", "gradient": "渐变",
                 "painted": "厚涂", "pixel": "像素色阶"}
LIGHT_WORDS = {"none": "无写实光照", "top": "顶部主光", "topleft": "左上主光",
               "front": "正面光", "ambient": "环境光"}


def _style_anchor(brief: dict) -> str:
    """画风一句话：游戏自己的风格名 + 描边事实 + shading/light。

    不编造没写的风格，但要把 spec 里**写了**的字段都翻出来 ——
    dodge-runner / neon-breaker 的 spec 只有 palette/outline/shading/light、
    没有 name，旧版只拼出「描边 #0B1020」，一句话里没有任何「画风」信息，
    出图模型拿不到可用约束（2026-12-08）。
    """
    style = brief.get("style") or {}
    name = str(style.get("name") or "").strip()
    parts = []
    if name:
        parts.append(name)
    # 已经写进 name 的事实不再重复（hop-runner 的名字里就有「无写实光照」）
    blob = name.lower()
    shading = str(style.get("shading") or "").strip().lower()
    # shading 常常是一句人话（`hard comic shadow（硬边墨影，2-3 阶）`），
    # 不在词表里就直接用原文 —— 那本来就是作者写的画风事实。
    shading_word = SHADING_WORDS.get(shading) or (
        str(style.get("shading") or "").strip() if shading else "")
    if shading_word and shading_word.lower() not in blob and shading not in blob:
        parts.append(shading_word)
    light = style.get("light")
    if isinstance(light, dict):
        light = light.get("direction")
    light = str(light or "").strip().lower()
    light_word = LIGHT_WORDS.get(light, "")
    if light_word and light_word not in blob:
        parts.append(light_word)
    if style.get("outline_color"):
        weight = style.get("outline_weight_pct")
        parts.append("描边 %s%s" % (
            style["outline_color"],
            (" %s%%" % weight) if weight not in (None, "") else ""))
    if style.get("pixel_art"):
        parts.append("像素风")
    if not parts:
        return ""
    return "；".join(parts)


def build_forge_brief(brief: dict, game_dir: str, desc_map=None,
                      clip_type: str = DEFAULT_CLIP_TYPE) -> tuple:
    """返回 (forge_brief, diagnostics)。diagnostics 记无法翻译的项，不静默丢弃。"""
    desc_map = desc_map or {}
    ref = (brief.get("rendering") or {}).get("base_resolution") or [1920, 1080]
    ref_w, ref_h = int(ref[0]), int(ref[1])
    declared_by_kind = (brief.get("assets") or {}).get("declared_by_kind") or {}
    on_disk = (brief.get("assets") or {}).get("on_disk") or {}
    type_ready = (brief.get("assets") or {}).get("type_ready") or {}
    disk_all = set()
    for key in ("sprites", "backgrounds", "ui", "fonts", "audio"):
        for rel in on_disk.get(key) or []:
            disk_all.add(os.path.basename(rel).split(".")[0])

    # 推导出来的资产自带 desc（只拼已有事实），不需要人再写一遍；
    # 显式 --desc-file 仍然优先，人的话永远压过机器拼的。
    derived_desc = {}
    for item in (brief.get("assets") or {}).get("derived") or []:
        if isinstance(item, dict) and item.get("id"):
            derived_desc[str(item["id"])] = item.get("desc") or ""

    spec_entries = (brief.get("assets") or {}).get("spec_entries") or {}
    assets = []
    diagnostics = {"skipped_kind": [], "auto_desc": [], "already_on_disk": [], "derived": [],
                   "spec_desc": [], "not_image": [], "undersized": []}
    for kind_key, ids in sorted(declared_by_kind.items()):
        kind = KIND_MAP.get(str(kind_key).lower())
        for asset_id in ids:
            base = str(asset_id).split(".")[0]
            spec_row = spec_entries.get(asset_id) or spec_entries.get(base) or {}
            if base in disk_all:
                # 文件在，但像素撑不起声明尺寸 → 不算就绪，排进重烧
                if _undersized_on_disk(game_dir, base, spec_row.get("display_size"),
                                       spec_row.get("frame_size")):
                    diagnostics.setdefault("undersized", []).append(asset_id)
                else:
                    diagnostics["already_on_disk"].append(asset_id)
                    continue
            if kind is None:
                kind_lower = str(kind_key).lower()
                if kind_lower in NOT_IMAGE_KINDS:
                    # 字体/音频：整类有文件在盘上就算就绪，不追 id 与文件名的对应
                    group = "font" if kind_lower in ("font",) else "audio"
                    if type_ready.get(group):
                        diagnostics["already_on_disk"].append(asset_id)
                        continue
                    # 音频/字体：合法声明，但不是本流水线的产物。
                    # 混进 skipped_kind 会让人以为「翻译失败」，其实是不该派。
                    diagnostics.setdefault("not_image", []).append(
                        {"id": asset_id, "type": kind_key})
                else:
                    diagnostics["skipped_kind"].append({"id": asset_id, "type": kind_key})
                continue
            spec_entry = spec_row
            entry = {"id": asset_id, "kind": kind,
                     "display_size": _display_size(kind, spec_entry, ref_w, ref_h)}
            if asset_id in derived_desc or base in derived_desc:
                diagnostics["derived"].append(asset_id)
            spec_text = _spec_desc(spec_entry)
            human = (desc_map.get(asset_id) or desc_map.get(base)
                     or derived_desc.get(asset_id) or derived_desc.get(base)
                     or spec_text)
            if human and human == spec_text and asset_id not in diagnostics["spec_desc"]:
                diagnostics["spec_desc"].append(asset_id)
            if human:
                entry["desc"] = human
            else:
                entry["desc"] = _humanize(asset_id)
                entry["auto_desc"] = True
                diagnostics["auto_desc"].append(asset_id)
            if kind == "sprite_sheet":
                entry["clip_type"] = clip_type
            assets.append(entry)

    forge_brief = {
        "output_dir": os.path.join(os.path.abspath(game_dir), "assets", "_forge"),
        "style_anchor": _style_anchor(brief),
        "palette": list((brief.get("palette") or {}).get("all") or []),
        "assets": assets,
    }
    return forge_brief, diagnostics


def validate_with_forge(forge_brief: dict) -> tuple:
    """让 forge 自己做 init 校验（不调 ComfyUI，只验 brief 形状）。"""
    cli = find_forge_cli()
    if cli is None:
        return None, "找不到 game-asset-forge 的 forge_cli.py"
    tmp_path = os.path.join("/tmp", "art-forge-brief-validate.json")
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(forge_brief, fh, ensure_ascii=False, indent=2)
    # 用一层临时 batch-dir，避免污染真实 batch 目录
    probe_dir = os.path.join("/tmp", "art-forge-validate-batch")
    proc = subprocess.run(
        [PY, cli, "init", "--brief", tmp_path,
         "--batch-dir", probe_dir, "--batch-id", "validate-only"],
        capture_output=True, text=True)
    text = (proc.stdout or "") + (proc.stderr or "")
    try:
        payload = json.loads((proc.stdout or "").strip() or "{}")
    except ValueError:
        payload = None
    return {"rc": proc.returncode, "payload": payload, "text": text}, None


def render_summary(forge_brief: dict, diagnostics: dict) -> str:
    assets = forge_brief["assets"]
    lines = [
        "art_assets: %d 件待补（forge brief）" % len(assets),
        "  output_dir   %s" % forge_brief["output_dir"],
        "  style_anchor %s" % (forge_brief["style_anchor"] or "(空——forge 会拒收)"),
        "  palette      %d 色" % len(forge_brief["palette"]),
    ]
    by_kind = {}
    for item in assets:
        by_kind[item["kind"]] = by_kind.get(item["kind"], 0) + 1
    if by_kind:
        lines.append("  按 kind      " + "  ".join(
            "%s=%d" % (k, v) for k, v in sorted(by_kind.items())))
    if diagnostics["spec_desc"]:
        print("  desc 取自 spec 自带描述：%d 件（%s）"
              % (len(diagnostics["spec_desc"]), ", ".join(diagnostics["spec_desc"][:6])))
    if diagnostics["auto_desc"]:
        lines.append("  自动描述 %d 条（需人工补 desc）: %s" % (
            len(diagnostics["auto_desc"]), ", ".join(diagnostics["auto_desc"][:8])))
    if diagnostics["already_on_disk"]:
        lines.append("  已在磁盘上跳过 %d 条" % len(diagnostics["already_on_disk"]))
    if diagnostics["skipped_kind"]:
        lines.append("  无法翻译的 kind %d 条: %s" % (
            len(diagnostics["skipped_kind"]),
            ", ".join("%s(%s)" % (d["id"], d["type"]) for d in diagnostics["skipped_kind"][:6])))
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="art-brief → game-asset-forge brief")
    parser.add_argument("--game-dir", default=".")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--dispatch", action="store_true", help="真的交给 forge（烧算力）")
    parser.add_argument("--desc-file", help='人工描述 JSON：{"tower-gun": "一句画面描述"}')
    parser.add_argument("--clip-type", default=DEFAULT_CLIP_TYPE,
                        choices=("cycle", "action"))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    game_dir = os.path.abspath(args.game_dir)
    if not os.path.isdir(game_dir):
        print("art_assets: --game-dir 不是目录：%s" % game_dir, file=sys.stderr)
        return EXIT_INPUT

    desc_map = {}
    if args.desc_file:
        try:
            with open(args.desc_file, "r", encoding="utf-8") as fh:
                desc_map = json.load(fh)
            if not isinstance(desc_map, dict):
                raise ValueError("desc-file 必须是 {id: desc} 对象")
        except (OSError, ValueError) as exc:
            print("art_assets: 读不了 --desc-file：%s" % exc, file=sys.stderr)
            return EXIT_INPUT

    brief = art_derive.derive(game_dir)
    forge_brief, diagnostics = build_forge_brief(
        brief, game_dir, desc_map=desc_map, clip_type=args.clip_type)

    if diagnostics["not_image"]:
        kinds = sorted({str(item["type"]).lower() for item in diagnostics["not_image"]})
        print("art_assets: 非图像资产 %d 件（%s）—— 合法声明，但不由本流水线生成"
              % (len(diagnostics["not_image"]), "/".join(kinds)))
    if not forge_brief["assets"]:
        print("art_assets: 没有待补资产（声明项都已在磁盘上，或没有 asset-spec 声明）")
        if diagnostics["skipped_kind"]:
            print("  有 %d 件声明无法翻译（类型不在 KIND_MAP 里）"
                  % len(diagnostics["skipped_kind"]))
        return EXIT_OK

    if not forge_brief["style_anchor"]:
        print("art_assets: 缺 style_anchor（游戏没有可用的风格名），forge 会拒收",
              file=sys.stderr)
        return EXIT_HARD

    if args.write:
        path = os.path.join(game_dir, BRIEF_REL)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        text = json.dumps(forge_brief, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        print("art_assets: 已写入 %s" % os.path.relpath(path, game_dir))

    if args.json:
        print(json.dumps(forge_brief, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(render_summary(forge_brief, diagnostics))

    # forge 自校验（不烧图）
    result, err = validate_with_forge(forge_brief)
    if result is None:
        print("art_assets: ENV_GAP %s" % err)
        return EXIT_ENV_GAP
    rc = result["rc"]
    print("art_assets: forge init 校验 rc=%d" % rc)
    if rc != 0:
        for line in result["text"].strip().splitlines()[-12:]:
            print("  " + line)
        return EXIT_HARD

    if not args.dispatch:
        print("art_assets: 未加 --dispatch，不调 ComfyUI（brief 已通过 forge 校验）")
        return EXIT_OK

    # 真正派发：交给 forge run（后台由 forge 自己管，返回 12 时轮询）
    cli = find_forge_cli()
    print("art_assets: 派发到 forge（会烧算力）")
    proc = subprocess.run([PY, cli, "init", "--brief",
                           os.path.join(game_dir, BRIEF_REL),
                           "--batch-dir", os.path.join(game_dir, "assets", "_forge-batches"),
                           "--batch-id", "art-forge-auto"], capture_output=True, text=True)
    for line in ((proc.stdout or "") + (proc.stderr or "")).strip().splitlines()[-12:]:
        print("  " + line)
    print("art_assets: init rc=%d；生成请用 forge_cli.py run --batch-dir <批次目录>" % proc.returncode)
    return EXIT_OK if proc.returncode == 0 else EXIT_HARD


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
