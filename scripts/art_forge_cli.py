#!/usr/bin/env python3
"""art_forge_cli.py —— 游戏美术总控（game-art-forge 的唯一入口）。

职责：从游戏内容推导美术方向，落成 UI 规格与主题，跑工程闸门；需要生成素材时统御
`game-asset-forge`（子进程 CLI，退出码契约见下）。

阶段（每个都能单独跑，也可 --all 串起来）：
  derive   游戏主题/内容            → design/art-brief.json
  spec     art-brief               → design/ui-spec.json（+ assets/ui/ui-plan.json）
  theme    ui-plan.json            → ui/theme.tres + ui/theme.manifest.json
  gate     theme + 贴图            → 静态门(ui_gate) + Godot 实测(ui_audit)
  selfcheck derive 结果的可读性自检  → 不依赖 Godot 的令牌/几何快检
  survey   批量扫描多个游戏          → 每个游戏的美术缺口表

统御 game-asset-forge 的退出码契约（不重试、不掩盖）：
  0  COMPLETED        采纳产物，进下游
  10 WAITING_REVIEW   挂起为 AWAITING_HUMAN，打印审图页路径，**不重试**
  11 NEEDS_HUMAN_FIX  同上，附问题清单
  12 RUNNING_IN_BG    轮询 status，**不重复派发**
  13 自己续跑          继续轮询
  20 输入非法          本层参数错误，不改素材状态
  30 ComfyUI 不可达    环境问题，不改素材状态
  31 运行时错          记录并上报

退出码（本层）：
  0 PASS / 1 计划过期 / 10 PASS_WITH_WARN / 20 输入错误 / 30 HARD_FAIL / 40 环境缺口

用法：
  python3 art_forge_cli.py derive --game-dir .
  python3 art_forge_cli.py spec   --game-dir . --write
  python3 art_forge_cli.py theme  --game-dir .
  python3 art_forge_cli.py gate   --game-dir .
  python3 art_forge_cli.py all    --game-dir . --write
  python3 art_forge_cli.py survey --games-dir /path/to/games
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

EXIT_PASS = 0
EXIT_STALE = 1
EXIT_WARN = 10
EXIT_INPUT = 20
EXIT_HARD = 30
EXIT_ENV_GAP = 40

PY = sys.executable
HERE = TOOLS

# Godot 是机器级单实例：别的进程（另一个游戏跑测试、或另一个 agent）占着锁时，
# ui_audit 会返回 ENV_GAP「单实例锁被占用」。这不是我们的失败，重试即可。
LOCK_RETRIES = 8
LOCK_BACKOFF_SEC = 5

FORGE_CLI_CANDIDATES = (
    os.path.expanduser("~/.agents/skills/game-asset-forge/scripts/forge_cli.py"),
    "/Users/sam/.agents/skills/game-asset-forge/scripts/forge_cli.py",
)


# --- 子进程工具 ------------------------------------------------------------

def _run_once(script: str, args, vendor: bool = False) -> tuple:
    base = VENDOR if vendor else HERE
    cmd = [PY, os.path.join(base, script)] + list(args)
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _run(script: str, args, vendor: bool = False) -> tuple:
    """跑同目录脚本；命中 Godot 单实例锁时退避重试，不把别人的锁当成我们的失败。"""
    import time
    rc, out = _run_once(script, args, vendor=vendor)
    if rc != EXIT_ENV_GAP or "单实例锁被占用" not in out:
        return rc, out
    for attempt in range(LOCK_RETRIES):
        time.sleep(LOCK_BACKOFF_SEC)
        rc, out = _run_once(script, args)
        if rc != EXIT_ENV_GAP or "单实例锁被占用" not in out:
            print("  (Godot 锁等待 %d 秒后取得)" % ((attempt + 1) * LOCK_BACKOFF_SEC))
            return rc, out
    return rc, out + "\n(等待 %d 秒仍被占用)" % (LOCK_RETRIES * LOCK_BACKOFF_SEC)


def _echo(label: str, rc: int, output: str) -> None:
    tail = output.strip().splitlines()
    print("[%s] rc=%d" % (label, rc))
    for line in tail[-24:]:
        print("  " + line)


def _worst(*codes) -> int:
    """取最严重的退出码。数值越大越严重（0<1<10<20<30<40 不成立，单独排序）。"""
    rank = {EXIT_PASS: 0, EXIT_STALE: 1, EXIT_WARN: 2, EXIT_INPUT: 3,
            EXIT_HARD: 4, EXIT_ENV_GAP: 5}
    worst = EXIT_PASS
    for code in codes:
        if code is None:
            continue
        if rank.get(code, 9) > rank.get(worst, 0):
            worst = code
    return worst


def find_forge_cli():
    for path in FORGE_CLI_CANDIDATES:
        if os.path.isfile(path):
            return path
    return None


# --- 各阶段 ----------------------------------------------------------------

def stage_derive(game_dir: str, write: bool) -> int:
    args = ["--game-dir", game_dir]
    if write:
        args.append("--write")
    rc, out = _run("art_derive.py", args)
    _echo("derive", rc, out)
    # 字体是主题的硬前置。缺它的话后面六个阶段全部白跑，最后在 ui_audit
    # 才炸「default_font 为空」—— 在这里就拦下，把根因摆在第一步（2026-12-08）。
    if "没有中文字体" in out:
        print("  derive: 缺中文字体，停止（主题的 default_font 会是空的）")
        print("  修法：cp _tools/fonts/NotoSansSC-Regular.otf %s/assets/fonts/"
              % game_dir)
        return EXIT_HARD
    return rc


def stage_spec(game_dir: str, write: bool, textured: bool = False,
               procedural: bool = False) -> int:
    args = ["--game-dir", game_dir]
    if write:
        args.append("--write")
    if textured:
        args.append("--textured")
    if procedural:
        args.append("--procedural")
    rc, out = _run("art_spec.py", args)
    _echo("spec(art_spec)", rc, out)
    if rc != EXIT_PASS:
        return rc
    # 真正的校验器：ui_spec.py 建 plan
    rc2, out2 = _run("ui_spec.py", ["--game-dir", game_dir])
    _echo("spec(ui_spec)", rc2, out2)
    return _worst(rc, rc2)


def stage_texture(game_dir: str, write: bool, material: str = "none",
                  seed: int = 0) -> int:
    """九宫格贴图（textured 后端才有活干；全 procedural 时直接 PASS）。"""
    args = ["--game-dir", game_dir] + (["--write"] if write else [])
    if material and material != "none":
        args += ["--material", material, "--seed", str(seed)]
    rc, out = _run("ui_texture.py", args)
    _echo("texture", rc, out)
    if rc != EXIT_PASS or not write:
        return rc
    # 新贴图必须先被 Godot 导入（生成 .import），否则 theme 阶段会以
    # 「资源未导入」整批 HARD —— 实测 dodge-runner 一次报 26 条。
    # 首轮常报「1 个 .import 已陈旧」（刚写入的图还没被扫到），重试一次即可；
    # 仍陈旧也只当提示 —— 真正的判据是 theme 阶段能否读到 .import。
    import_rc, import_out = _run("godot_import.py", ["--game-dir", game_dir], vendor=True)
    if import_rc != EXIT_PASS:
        import_rc, import_out = _run("godot_import.py", ["--game-dir", game_dir], vendor=True)
    _echo("texture(import)", import_rc, import_out)
    if import_rc == EXIT_STALE:
        print("  texture: 导入报了陈旧（重试后仍在），交给 theme 阶段判定")
        return rc
    return _worst(rc, import_rc)


def stage_theme(game_dir: str, check_only: bool) -> int:
    args = ["--game-dir", game_dir]
    if check_only:
        args.append("--check")
    rc, out = _run("ui_theme_build.py", args)
    _echo("theme", rc, out)
    # 退出码 0 不等于文件存在：实测出现过 theme 阶段报 PASS 但 ui/theme.tres 没落盘，
    # 一路跑到 audit 才炸成「主题加载失败」，把根因埋掉。这里就地拦。
    if not check_only and rc == EXIT_PASS:
        theme_path = os.path.join(game_dir, "ui", "theme.tres")
        if not os.path.isfile(theme_path):
            print("  theme: PASS 但 %s 不存在 —— 主题没落盘，后面 audit 必挂" % theme_path)
            return EXIT_HARD
    return rc


def stage_fit(game_dir: str, write: bool) -> int:
    args = ["--game-dir", game_dir]
    if write:
        args.append("--write")
    rc, out = _run("art_fit.py", args)
    _echo("fit", rc, out)
    return rc


def stage_wire(game_dir: str, write: bool) -> int:
    rc, out = _run("art_wire.py", ["--game-dir", game_dir] + (["--write"] if write else []))
    _echo("wire", rc, out)
    return rc


def stage_export(game_dir: str, write: bool) -> int:
    """把流水线中间产物排除出导出包（幂等；没有 export_presets.cfg 时不算失败）。"""
    args = ["--game-dir", game_dir] + (["--write"] if write else [])
    rc, out = _run("art_export.py", args)
    _echo("export", 0 if rc in (0, 1) else rc, out)
    return 0


def stage_screen(game_dir: str, write: bool, gate: bool) -> int:
    args = ["--game-dir", game_dir]
    if write:
        args.append("--write")
    if gate:
        args.append("--gate")
    rc, out = _run("art_screen.py", args)
    _echo("screen", rc, out)
    return rc


def stage_gate(game_dir: str) -> int:
    rc1, out1 = _run("ui_gate.py", ["--game-dir", game_dir])
    _echo("gate(ui_gate 静态)", rc1, out1)
    rc2, out2 = _run("ui_audit.py", ["--game-dir", game_dir])
    _echo("gate(ui_audit 实测)", rc2, out2)
    return _worst(rc1, rc2)


def stage_selfcheck(game_dir: str) -> int:
    """不依赖 Godot 的令牌快检：对比度 / 可点面积 / 几何是否装得下。

    只报工程事实，不打分。ui_audit 需要 Godot 二进制，这条在无引擎环境下也能跑。
    """
    import art_core
    import art_derive

    brief = art_derive.derive(game_dir)
    tokens = brief["ui"]["tokens"]
    problems, warns = [], []
    obs = {}

    for backdrop in ("bg", "panel"):
        ratio = art_core.wcag_contrast(tokens["text"], tokens[backdrop])
        obs["contrast_text_" + backdrop] = round(ratio, 2)
        if ratio < 4.5:
            problems.append("text 对 %s 对比度 %.2f < 4.5" % (backdrop, ratio))
    for key in ("accent", "danger", "ok"):
        ratio = art_core.wcag_contrast(tokens[key], tokens["panel"])
        obs["contrast_%s_panel" % key] = round(ratio, 2)
        if ratio < 3.0:
            warns.append("%s 对 panel 对比度 %.2f < 3.0" % (key, ratio))

    import art_spec
    min_target = int(brief["ui"]["min_target_px"])
    ref_w, ref_h = brief["rendering"]["base_resolution"]
    spec_obj = art_spec.build_spec(brief, game_dir)
    tappable_kinds = ("button", "checkbox", "line_edit")
    for comp in spec_obj["components"]:
        if comp["kind"] not in tappable_kinds:
            continue
        size = comp.get("size") or []
        height = int(size[1]) if len(size) == 2 else 0
        obs["target_%s" % comp["id"]] = height
        if height < min_target:
            problems.append("%s 参考分辨率下高 %dpx < min_target_px %d"
                            % (comp["id"], height, min_target))

    if not brief["ui"]["screens"] and not brief["ui"]["code_ui_files"]:
        warns.append("既没有 .tscn 界面也没有代码构建界面的证据：可能还没有可套主题的 UI")

    verdict = "HARD_FAIL" if problems else ("PASS_WITH_WARN" if warns else "PASS")
    print("selfcheck: %s" % verdict)
    print("  参考分辨率 %dx%d / 最小可点 %dpx" % (ref_w, ref_h, min_target))
    for key in sorted(obs):
        print("    %-28s %s" % (key, obs[key]))
    for item in problems:
        print("    HARD " + item)
    for item in warns:
        print("    warn " + item)
    if verdict == "HARD_FAIL":
        return EXIT_HARD
    return EXIT_WARN if warns else EXIT_PASS


def stage_assets(game_dir: str, write: bool, dispatch: bool = False,
                 desc_file=None) -> int:
    """统御 game-asset-forge：art-brief → forge brief → 校验 →（可选）派发。"""
    args = ["--game-dir", game_dir]
    if write:
        args.append("--write")
    if dispatch:
        args.append("--dispatch")
    if desc_file:
        args += ["--desc-file", desc_file]
    rc, out = _run("art_assets.py", args)
    _echo("assets", rc, out)
    return rc


def stage_land(game_dir: str, write: bool) -> int:
    """把 forge 的 dist 产物落进游戏仓（assets/ + asset-manifest.json）。"""
    args = ["--game-dir", game_dir]
    if write:
        args.append("--write")
    rc, out = _run("art_land.py", args)
    _echo("land", rc, out)
    return rc


def stage_survey(games_dir: str) -> int:
    games_dir = os.path.abspath(games_dir)
    rows = []
    for name in sorted(os.listdir(games_dir)):
        path = os.path.join(games_dir, name)
        if not os.path.isdir(path) or not os.path.isfile(os.path.join(path, "project.godot")):
            continue
        has_spec = os.path.isfile(os.path.join(path, "design", "ui-spec.json"))
        has_theme = os.path.isfile(os.path.join(path, "ui", "theme.tres"))
        has_brief = os.path.isfile(os.path.join(path, "design", "art-brief.json"))
        rc, out = _run("art_derive.py", ["--game-dir", path, "--json"])
        if rc != EXIT_PASS:
            rows.append({"game": name, "error": "derive 失败"})
            continue
        brief = json.loads(out)
        counts = brief["assets"]["counts"]
        rows.append({
            "game": name,
            "brief": has_brief,
            "spec": has_spec,
            "theme": has_theme,
            "ref": "x".join(str(v) for v in brief["rendering"]["base_resolution"]),
            "style": brief["style"]["name"] or "-",
            "declared": counts["declared"],
            "sprites": counts["sprites"],
            "bg": counts["backgrounds"],
            "ui": counts["ui"],
            "warnings": len(brief["warnings"]),
        })

    head = "%-22s %-5s %-5s %-6s %-9s %-26s %4s %4s %3s %3s %3s" % (
        "game", "brief", "spec", "theme", "res", "style", "decl", "spr", "bg", "ui", "warn")
    print(head)
    print("-" * len(head))
    for row in rows:
        if row.get("error"):
            print("%-22s %s" % (row["game"], row["error"]))
            continue
        style = row["style"]
        if len(style) > 26:
            style = style[:24] + ".."
        print("%-22s %-5s %-5s %-6s %-9s %-26s %4d %4d %3d %3d %3d" % (
            row["game"],
            "Y" if row["brief"] else "-",
            "Y" if row["spec"] else "-",
            "Y" if row["theme"] else "-",
            row["ref"], style,
            row["declared"], row["sprites"], row["bg"], row["ui"], row["warnings"]))
    missing = [r["game"] for r in rows if not r.get("error") and not r["theme"]]
    print("\n缺 theme.tres 的游戏：%d / %d" % (len(missing), len(rows)))
    if missing:
        print("  " + ", ".join(missing))
    return EXIT_PASS


# --- 主流程 ----------------------------------------------------------------

def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="游戏美术总控（game-art-forge）")
    parser.add_argument("stage", choices=("derive", "spec", "texture", "theme", "gate", "selfcheck",
                                          "fit", "screen", "wire", "export", "assets", "land", "all", "survey"))
    parser.add_argument("--game-dir", default=".")
    parser.add_argument("--games-dir")
    parser.add_argument("--write", action="store_true", help="允许写设计文件")
    parser.add_argument("--check", action="store_true", help="theme 只校验不生成")
    parser.add_argument("--textured", action="store_true",
                        help="圆角容器走九宫格贴图（切过就保持，除非 --procedural）")
    parser.add_argument("--procedural", action="store_true",
                        help="强制退回 StyleBoxFlat")
    parser.add_argument("--material", default="none", choices=("none", "grain"),
                        help="贴图材质：none=与 Flat 等价，grain=确定性噪声+顶部高光")
    parser.add_argument("--seed", type=int, default=0, help="grain 噪声种子")
    parser.add_argument("--with-gate", action="store_true",
                        help="screen 阶段同时跑结构闸门与 Godot 实载")
    parser.add_argument("--dispatch", action="store_true",
                        help="assets 阶段真的调 ComfyUI（烧算力，默认只校验 brief）")
    parser.add_argument("--desc-file", help="assets 阶段的人工描述 JSON（{id: desc}）")
    args = parser.parse_args(argv)

    if args.stage == "survey":
        target = args.games_dir or args.game_dir
        return stage_survey(target)

    game_dir = os.path.abspath(args.game_dir)
    if not os.path.isdir(game_dir):
        print("art_forge: --game-dir 不是目录：%s" % game_dir, file=sys.stderr)
        return EXIT_INPUT

    if args.stage == "derive":
        return stage_derive(game_dir, args.write)
    if args.stage == "spec":
        return stage_spec(game_dir, args.write, textured=args.textured,
                          procedural=args.procedural)
    if args.stage == "texture":
        return stage_texture(game_dir, args.write, args.material, args.seed)
    if args.stage == "theme":
        return stage_theme(game_dir, args.check)
    if args.stage == "gate":
        return stage_gate(game_dir)
    if args.stage == "selfcheck":
        return stage_selfcheck(game_dir)
    if args.stage == "wire":
        return stage_wire(game_dir, args.write)
    if args.stage == "export":
        return stage_export(game_dir, args.write)
    if args.stage == "screen":
        return stage_screen(game_dir, args.write, args.with_gate)
    if args.stage == "fit":
        return stage_fit(game_dir, args.write)
    if args.stage == "land":
        return stage_land(game_dir, args.write)
    if args.stage == "assets":
        return stage_assets(game_dir, args.write, args.dispatch, args.desc_file)

    # all
    codes = [stage_derive(game_dir, args.write)]
    # derive 缺字体时已经返回 HARD，别继续往下跑 —— 六个阶段全会白跑
    if any(c in (EXIT_INPUT, EXIT_ENV_GAP, EXIT_HARD) for c in codes):
        print("\nart_forge: 前序阶段失败，停止（不跳过闸门）")
        return _worst(*codes)
    codes.append(stage_spec(game_dir, args.write, textured=args.textured,
                            procedural=args.procedural))
    codes.append(stage_texture(game_dir, args.write, args.material, args.seed))
    if any(c in (EXIT_INPUT, EXIT_ENV_GAP) for c in codes):
        print("\nart_forge: 前序阶段失败，停止（不跳过闸门）")
        return _worst(*codes)
    codes.append(stage_theme(game_dir, args.check))
    # 闭环：Godot 实测最小尺寸 → 回填几何 → 重建 theme → 再验
    if args.write:
        for round_index in range(3):
            # fit 改的是 ui-spec.json；plan 与 theme 都是它的下游产物，必须依次重建
            fit_rc = stage_fit(game_dir, write=True)
            codes.append(fit_rc)
            if fit_rc not in (EXIT_PASS, EXIT_WARN):
                break
            rc_plan, out_plan = _run("ui_spec.py", ["--game-dir", game_dir])
            if rc_plan != EXIT_PASS:
                _echo("plan(rebuild %d)" % (round_index + 1), rc_plan, out_plan)
                codes.append(rc_plan)
                break
            rc_theme, out_theme = _run("ui_theme_build.py", ["--game-dir", game_dir])
            if rc_theme != EXIT_PASS:
                _echo("theme(rebuild %d)" % (round_index + 1), rc_theme, out_theme)
                codes.append(rc_theme)
                break
            if "无需调整" in out_theme or "已生成" not in out_theme:
                # fit 没有改动 → 几何已收敛，退出闭环
                pass
            # 用实测判断是否收敛：再量一次最小尺寸
            probe, _rc, _err = (None, 0, "")
            import art_fit
            probe, _audit_rc, _err = art_fit._run_audit(game_dir)
            if probe is None:
                break
            with open(os.path.join(game_dir, "design", "ui-spec.json"), "r", encoding="utf-8") as fh:
                current = json.load(fh)
            remaining = art_fit.compute_fit(current, probe.get("measurements") or {})
            if not remaining:
                break
    # forge 还没出过图时 land 无事可做：有 dist 清单才落盘，没有就跳过并说明，
    # 不把这个可选阶段算进退出码（否则所有还没烧过图的游戏一跑 all 就是 INPUT 错）。
    dist_manifest = os.path.join(game_dir, "assets", "_forge-batches", "dist", "manifest.json")
    if os.path.isfile(dist_manifest):
        codes.append(stage_land(game_dir, args.write))
    else:
        print("[land] 跳过：本仓还没有 forge 产物（assets/_forge-batches/dist/manifest.json 不存在）")
    codes.append(stage_screen(game_dir, args.write, gate=args.write))
    codes.append(stage_wire(game_dir, args.write))
    # 导出过滤：forge 批次 / 审图页 / 参考图都是 res:// 下的中间产物，
    # 不排除就会被原样打进 web 包（实测 afterlight 20MB pck 背后还有 23.6MB 垃圾）
    codes.append(stage_export(game_dir, args.write))
    codes.append(stage_selfcheck(game_dir))
    codes.append(stage_gate(game_dir))
    worst = _worst(*codes)
    print("\nart_forge --all: %s" % {0: "PASS", 1: "STALE", 10: "PASS_WITH_WARN",
                                     20: "INPUT_ERROR", 30: "HARD_FAIL",
                                     40: "ENV_GAP"}.get(worst, "rc=%d" % worst))
    return worst


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
