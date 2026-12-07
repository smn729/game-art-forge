#!/usr/bin/env python3
"""九宫格 UI 贴图（textured 后端）—— 确定性渲染，不调 AI。

为什么要这个文件：`ui_spec.py` 早就支持 `backend=textured`（组件带 artifact /
state_artifacts / nine_slice，主题里生成 StyleBoxTexture），但**没有人生成那些 PNG**。
于是贴图后端一直是个空分支，只能全走 StyleBoxFlat。

这里的渲染是纯程序化的：同一份 `assets/ui/ui-plan.json` 必然渲染出同样字节的 PNG。
它不是「AI 质感」，而是把 StyleBoxFlat 能画的东西（圆角、描边、填充、悬停/按下变体）
落成真贴图 —— 这样 9-slice 链路、纹理工件、图标叠加这些后续能力才有地基。

真需要材质（噪声、渐变、凹凸）时，把本模块产出的 PNG 交给 image 后端重绘即可，
接口不变：路径、尺寸、nine_slice 都写在 ui-plan.json 里。

九宫格几何约定（与 ui_gate U4/U7 一致）：
  切边 c = 圆角半径 + 描边宽度 + 1
  画布边长 = 2c + 中间区 8px
  texture_margin_* = c  →  c < 短边一半，拉伸只发生在中间与直边
"""
import argparse
import io
import json
import os
import sys

PLAN_REL = os.path.join("assets", "ui", "ui-plan.json")
EXIT_OK = 0
EXIT_INPUT = 2
EXIT_HARD = 30

CENTER_PX = 8          # 中间可拉伸区，太小会让 9-slice 拉伸出现接缝
SSAA = 4               # 超采样倍数：PIL 的圆角是硬边，放大再缩回来才有抗锯齿
ROUNDED_KINDS = ("button", "checkbox", "line_edit", "panel", "progress")


def load_plan(game_dir: str) -> dict:
    path = os.path.join(os.path.abspath(game_dir), PLAN_REL)
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def parse_color(text: str) -> tuple:
    """`#RRGGBB` / `#RRGGBBAA` → (r, g, b, a)。认不出就当全透明。"""
    if not isinstance(text, str) or not text.startswith("#"):
        return (0, 0, 0, 0)
    body = text[1:]
    try:
        if len(body) == 6:
            return (int(body[0:2], 16), int(body[2:4], 16), int(body[4:6], 16), 255)
        if len(body) == 8:
            return (int(body[0:2], 16), int(body[2:4], 16), int(body[4:6], 16),
                    int(body[6:8], 16))
    except ValueError:
        return (0, 0, 0, 0)
    return (0, 0, 0, 0)


def slice_px(stylebox: dict) -> int:
    """切边宽度：必须盖住「圆角 + 描边」，否则拉伸会把圆角拉变形。"""
    radius = int(stylebox.get("corner_radius") or 0)
    border = int(stylebox.get("border_width") or 0)
    return max(1, radius + border + 1)


def canvas_px(stylebox: dict) -> int:
    return 2 * slice_px(stylebox) + CENTER_PX


# 材质开关。默认 none：渲染结果与 StyleBoxFlat 逐像素等价（只当「真贴图」用）。
# `grain` 叠一层确定性噪声 + 顶部微高光 —— 这是 StyleBoxFlat 画不出来的东西，
# 也是贴图后端存在的唯一理由（2026-12-08 之前它只是个更慢的 Flat）。
MATERIALS = ("none", "grain")


def _grain_layer(size: int, strength: float, seed: int):
    """确定性噪声：同一个 seed 永远出同一张图（不依赖 random 的全局状态）。"""
    from PIL import Image
    image = Image.new("L", (size, size))
    pixels = image.load()
    state = (seed * 1103515245 + 12345) & 0x7FFFFFFF
    for y in range(size):
        for x in range(size):
            state = (state * 1103515245 + 12345) & 0x7FFFFFFF
            # 取高位做 0..255，低位周期太短会出竖条
            value = ((state >> 16) & 0xFF)
            pixels[x, y] = int(128 + (value - 128) * strength)
    return image


def _apply_grain(image, stylebox: dict, seed: int):
    """叠噪声 + 顶部高光，只作用在不透明区域（alpha 为 0 的地方保持透明）。

    用 numpy 做有符号加法：PIL 的 ImageChops.add 是 uint8 饱和运算，
    深色面板加负值会直接截到 0，均值整体上移（实测 21 → 25），
    那就不是「材质」而是「变亮」了。
    """
    import numpy as np
    from PIL import Image

    side = image.size[0]
    grain = np.asarray(_grain_layer(side, 0.35, seed), dtype=np.float32)
    rgba = np.asarray(image.convert("RGBA"), dtype=np.float32)
    alpha = rgba[:, :, 3]

    # 以**实际均值**为中性：噪声分布本身有偏（实测 126.2 而非 128），
    # 减 128 会让深色面板整体变暗（21 → 18）。减去实际均值才真正只加纹理不加色。
    delta = (grain - float(grain.mean())) * 0.9
    rgb = rgba[:, :, :3] + delta[:, :, None]
    # 顶部高光：上 35% 线性衰减，最多 +10
    top = int(side * 0.35)
    if top > 0:
        falloff = np.linspace(10.0, 0.0, top, dtype=np.float32)[:, None, None]
        rgb[:top] += falloff
    rgb = np.clip(rgb, 0.0, 255.0)

    out = np.dstack([rgb, alpha]).astype(np.uint8)
    return Image.fromarray(out, mode="RGBA")


def render_stylebox(stylebox: dict, material: str = "none", seed: int = 0) -> tuple:
    """画一张九宫格图，返回 (PIL.Image, 切边宽度)。

    画法与 StyleBoxFlat 对齐：圆角矩形填充 + 内侧描边；
    `draw_center=false` 的样式（focus 环）只留描边，中心透明。
    """
    from PIL import Image, ImageDraw

    side = canvas_px(stylebox)
    big = side * SSAA
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    radius = int(stylebox.get("corner_radius") or 0) * SSAA
    border = int(stylebox.get("border_width") or 0) * SSAA
    fill = parse_color(stylebox.get("bg_color") or "")
    edge = parse_color(stylebox.get("border_color") or "")
    draw_center = bool(stylebox.get("draw_center", True))

    # 外框内缩半个描边，让描边整体落在画布内（否则外沿被裁掉一半）
    inset = border // 2
    box = [inset, inset, big - 1 - inset, big - 1 - inset]

    if draw_center:
        draw.rounded_rectangle(box, radius=radius, fill=fill, outline=None)
    if border > 0:
        draw.rounded_rectangle(box, radius=radius, outline=edge, width=border)

    small = image.resize((side, side), Image.LANCZOS)
    if material == "grain":
        small = _apply_grain(small, stylebox, seed)
    return (small, slice_px(stylebox))


def encode_png(image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def plan_textures(plan: dict, game_dir: str, material: str = "none") -> list:
    """从计划里列出「该有哪些贴图」：[(相对路径, 状态, 样式盒, 切边)]。"""
    jobs = []
    for comp in plan.get("components") or []:
        if comp.get("backend") != "textured":
            continue
        nine = comp.get("nine_slice") or {}
        states = comp.get("state_artifacts") or {}
        if states:
            pairs = list(states.items())
        elif comp.get("artifact"):
            pairs = [("normal", comp["artifact"])]
        else:
            continue
        styleboxes = comp.get("styleboxes") or {}
        for state, res_path in pairs:
            stylebox = styleboxes.get(state)
            if not stylebox:
                # 只有图没有样式盒：保留原图，不猜颜色
                continue
            rel = res_path.replace("res://", "", 1) if res_path.startswith("res://") else res_path
            jobs.append({
                "material": material,
                "component": comp["id"],
                "state": state,
                "rel": rel,
                "abs": os.path.join(os.path.abspath(game_dir), rel),
                "stylebox": stylebox,
                "slice": slice_px(stylebox),
                "side": canvas_px(stylebox),
                "nine": nine,
            })
    return jobs


def render_all(game_dir: str, jobs: list, write: bool, seed: int = 0) -> dict:
    """渲染并原子落盘。已存在且尺寸/切边一致的直接跳过（幂等）。"""
    import hashlib
    written, skipped, errors = [], [], []
    for job in jobs:
        stylebox = job["stylebox"]
        try:
            image, slice_width = render_stylebox(
                stylebox, job.get("material", "none"),
                seed + sum(ord(ch) for ch in job["component"]))
            data = encode_png(image)
        except ImportError:
            errors.append({"path": job["rel"], "error": "缺 Pillow"})
            continue
        except Exception as error:  # noqa: BLE001
            errors.append({"path": job["rel"], "error": str(error)})
            continue
        digest = hashlib.sha256(data).hexdigest()
        if os.path.isfile(job["abs"]):
            with open(job["abs"], "rb") as fh:
                if hashlib.sha256(fh.read()).hexdigest() == digest:
                    skipped.append(job["rel"])
                    continue
        if not write:
            written.append({"path": job["rel"], "sha256": digest, "dry_run": True})
            continue
        os.makedirs(os.path.dirname(job["abs"]), exist_ok=True)
        tmp = job["abs"] + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, job["abs"])
        written.append({"path": job["rel"], "sha256": digest, "slice": slice_width,
                        "side": job["side"]})
    return {"written": written, "skipped": skipped, "errors": errors}


def main(argv) -> int:
    parser = argparse.ArgumentParser(description="渲染九宫格 UI 贴图（textured 后端）")
    parser.add_argument("--game-dir", default=".")
    parser.add_argument("--write", action="store_true", help="真的落盘（默认只报告）")
    parser.add_argument("--material", default="none", choices=MATERIALS,
                        help="none=与 StyleBoxFlat 逐像素等价；grain=叠确定性噪声与顶部高光")
    parser.add_argument("--seed", type=int, default=0, help="grain 的噪声种子（同 seed 同字节）")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    game_dir = os.path.abspath(args.game_dir)
    if not os.path.isfile(os.path.join(game_dir, PLAN_REL)):
        print("ui_texture: 缺 %s（先跑 spec）" % PLAN_REL.replace(os.sep, "/"), file=sys.stderr)
        return EXIT_INPUT
    try:
        plan = load_plan(game_dir)
    except (OSError, ValueError) as error:
        print("ui_texture: 计划读不了：%s" % error, file=sys.stderr)
        return EXIT_INPUT

    jobs = plan_textures(plan, game_dir, args.material)
    if not jobs:
        print("ui_texture: 计划里没有 textured 组件（全部 procedural / StyleBoxFlat）")
        return EXIT_OK
    report = render_all(game_dir, jobs, args.write, args.seed)
    report.update({"components": len({job["component"] for job in jobs}),
                   "textures": len(jobs), "material": args.material})
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in report["written"]:
            print("ui_texture: 写入 %s（%dpx 切边 %s）" % (
                item["path"], item.get("side", 0), item.get("slice", "-")))
        print("ui_texture: 贴图 %d 张 / 组件 %d 件，写入 %d，跳过 %d%s" % (
            report["textures"], report["components"], len(report["written"]),
            len(report["skipped"]), "" if args.write else "（干跑，未落盘）"))
    if report["errors"]:
        for item in report["errors"]:
            print("ui_texture: [✗] %s：%s" % (item["path"], item["error"]), file=sys.stderr)
        return EXIT_HARD
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))