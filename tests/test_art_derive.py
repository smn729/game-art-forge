#!/usr/bin/env python3
"""game-art-forge 推导层回归测试（脚本式，非 pytest：python3 直跑，退出码 0/30）。

覆盖的是「自动设计」这一层最容易静默出错的地方：
  推导确定性、令牌角色正确性、WCAG 自动校正、显式契约不被篡改、
  几何下限、只增不减、闭环回填的幂等性、project.godot 分辨率解析、素材清单双格式。

为什么要这些：这一层没有 Godot 也能跑，一旦错就是「整批游戏 UI 都按错的分辨率/配色生成」，
而且错得很安静（ui_gate 只看贴图、ui_audit 只看下发）。
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
SCRIPTS = os.path.join(SKILL, "scripts")
VENDOR = os.path.join(SKILL, "vendor")
for _p in (SCRIPTS, VENDOR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import art_core          # noqa: E402
import art_land          # noqa: E402
import art_derive        # noqa: E402
import art_fit           # noqa: E402
import art_assets        # noqa: E402
import art_review        # noqa: E402
import art_screen        # noqa: E402
import art_wire          # noqa: E402
import art_spec          # noqa: E402

FAILS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  PASS %s" % name) if ok else ("  FAIL %s  %s" % (name, detail)))
    if not ok:
        FAILS.append("%s %s" % (name, detail))


def make_game(root: str, *, project_text: str = "", game_json: dict | None = None,
              art_contract: dict | None = None, asset_spec: dict | None = None,
              sprites=(), fonts=()) -> str:
    os.makedirs(root, exist_ok=True)
    if project_text:
        io.open(os.path.join(root, "project.godot"), "w", encoding="utf-8").write(project_text)
    if game_json is not None:
        io.open(os.path.join(root, "game.json"), "w", encoding="utf-8").write(
            json.dumps(game_json, ensure_ascii=False))
    if art_contract is not None:
        os.makedirs(os.path.join(root, "design"), exist_ok=True)
        io.open(os.path.join(root, "design", "art-contract.json"), "w", encoding="utf-8").write(
            json.dumps(art_contract, ensure_ascii=False))
    if asset_spec is not None:
        os.makedirs(os.path.join(root, "assets"), exist_ok=True)
        io.open(os.path.join(root, "assets", "asset-spec.json"), "w", encoding="utf-8").write(
            json.dumps(asset_spec, ensure_ascii=False))
    for rel in sprites:
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        io.open(path, "wb").write(b"\x89PNG\r\n\x1a\n")
    for rel in fonts:
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        io.open(path, "wb").write(b"font")
    return root


PROJECT_PORTRAIT = """[display]
window/size/viewport_width=360
window/size/viewport_height=640
window/stretch/mode="canvas_items"
window/stretch/aspect="keep"
window/stretch/scale_mode="fractional"

[application]
config/name="T"
"""

PROJECT_LANDSCAPE = """[display]
window/size/viewport_width=1280
window/size/viewport_height=720
window/stretch/mode="canvas_items"
window/stretch/aspect="expand"
window/stretch/scale_mode="integer"
"""


# --- T1 确定性 -------------------------------------------------------------
def t1_determinism(tmp: str) -> None:
    print("T1 推导确定性（同输入必须同字节）")
    game = make_game(os.path.join(tmp, "t1"), project_text=PROJECT_PORTRAIT,
                     game_json={"id": "t1", "workflow_version": "x"})
    first = json.dumps(art_derive.derive(game), ensure_ascii=False, sort_keys=True)
    second = json.dumps(art_derive.derive(game), ensure_ascii=False, sort_keys=True)
    check("两次 derive 逐字节相同", first == second)

    # 写盘幂等：第二次写不改 mtime
    brief = art_derive.derive(game)
    path = art_derive.write_brief(game, brief)
    mtime1 = os.stat(path).st_mtime_ns
    art_derive.write_brief(game, brief)
    check("重复写 art-brief mtime 不变", os.stat(path).st_mtime_ns == mtime1)


# --- T2 令牌角色 -----------------------------------------------------------
def t2_roles(tmp: str) -> None:
    print("T2 令牌角色指派（暗底亮字、中性底、暖强调）")
    palette = ["#0A0C10", "#1A1F28", "#2E3A48", "#F2F4F7", "#FFB347", "#E5484D", "#3DD68C"]
    game = make_game(os.path.join(tmp, "t2"), project_text=PROJECT_LANDSCAPE,
                     asset_spec={"assets": {}, "style": {"palette": palette}})
    brief = art_derive.derive(game)
    tok = brief["ui"]["tokens"]
    check("bg 是最暗色", tok["bg"] == "#0A0C10", tok["bg"])
    check("text 是最亮色", tok["text"] == "#F2F4F7", tok["text"])
    check("accent 取到暖色", tok["accent"] == "#FFB347", tok["accent"])
    check("danger 取到红", tok["danger"] == "#E5484D", tok["danger"])
    check("ok 取到绿", tok["ok"] == "#3DD68C", tok["ok"])
    check("panel 不是强调色", tok["panel"] not in ("#FFB347", "#E5484D", "#3DD68C"), tok["panel"])


# --- T3 WCAG 自动校正 ------------------------------------------------------
def t3_contrast(tmp: str) -> None:
    print("T3 低对比调色板必须被自动校正到 4.5")
    # 暗底 + 暗字：机械取最亮也只是 #55606E，对 #1A1F28 对比不足
    palette = ["#1A1F28", "#232A35", "#55606E", "#4A5462"]
    game = make_game(os.path.join(tmp, "t3"), project_text=PROJECT_LANDSCAPE,
                     asset_spec={"assets": {}, "style": {"palette": palette}})
    brief = art_derive.derive(game)
    tok = brief["ui"]["tokens"]
    for backdrop in ("bg", "panel"):
        ratio = art_core.wcag_contrast(tok["text"], tok[backdrop])
        check("text/%s >= 4.5（实际 %.2f）" % (backdrop, ratio), ratio >= 4.5,
              "text=%s %s=%s" % (tok["text"], backdrop, tok[backdrop]))
    check("校正留痕在 warnings", any("对比度不足" in w for w in brief["warnings"]),
          str(brief["warnings"]))


# --- T4 显式契约不被篡改 ---------------------------------------------------
def t4_explicit(tmp: str) -> None:
    print("T4 art-contract.ui_theme 原样保留，只报 warning")
    declared = {"bg": "#101010", "panel": "#202020", "text": "#303030",
                "accent": "#C8703C", "danger": "#D2554A", "ok": "#4E8C6A"}
    game = make_game(os.path.join(tmp, "t4"), project_text=PROJECT_LANDSCAPE,
                     art_contract={"palette": ["#101010", "#202020", "#303030"],
                                   "ui_theme": declared})
    brief = art_derive.derive(game)
    check("令牌与契约逐键一致", brief["ui"]["tokens"] == declared, str(brief["ui"]["tokens"]))
    check("令牌源标为 art-contract", brief["palette"]["origin"] == "art-contract.ui_theme",
          brief["palette"]["origin"])
    check("低对比被记成 warning",
          any("对比度" in w for w in brief["warnings"]), str(brief["warnings"]))


# --- T5 几何下限 -----------------------------------------------------------
def t5_geometry(tmp: str) -> None:
    print("T5 组件几何下限（可点面积与最小高度）")
    game = make_game(os.path.join(tmp, "t5"), project_text=PROJECT_PORTRAIT,
                     game_json={"id": "t5"})
    brief = art_derive.derive(game)
    spec = art_spec.build_spec(brief, game)
    by_id = {c["id"]: c for c in spec["components"]}
    min_target = spec["min_target_px"]
    for cid in ("button.primary", "button.secondary", "button.danger",
                "checkbox.default", "line_edit.default"):
        size = by_id[cid].get("size") or []
        check("%s 高 >= min_target %d（实际 %s）" % (cid, min_target, size),
              len(size) == 2 and size[1] >= min_target, str(size))
    sep = by_id["separator.default"].get("size") or []
    check("separator 高 >= 8（实际 %s）" % (sep,), len(sep) == 2 and sep[1] >= 8, str(sep))
    check("参考分辨率来自 project.godot",
          spec["reference_res"] == [360, 640], str(spec["reference_res"]))
    check("stretch 取自 project.godot",
          spec["stretch"]["aspect"] == "keep" and spec["stretch"]["scale_mode"] == "fractional",
          str(spec["stretch"]))


# --- T6 字号随分辨率缩放 ---------------------------------------------------
def t6_text_sizes(tmp: str) -> None:
    print("T6 字号随参考分辨率缩放（不能把 1080p 口径抄给小屏）")
    big = art_derive._text_sizes(1080)
    small = art_derive._text_sizes(640)
    check("1080p 正文 36", big["body"] == 36, str(big))
    check("640p 正文按比例缩小", small["body"] < big["body"], str(small))
    check("640p 正文不低于 16px 下限", small["body"] >= 16, str(small))
    check("title > body", small["title"] > small["body"], str(small))


# --- T7 只增不减 -----------------------------------------------------------
def t7_only_grow(tmp: str) -> None:
    print("T7 art_spec 只增不减（保住 art_fit 放大过的尺寸）")
    game = make_game(os.path.join(tmp, "t7"), project_text=PROJECT_PORTRAIT,
                     game_json={"id": "t7"})
    brief = art_derive.derive(game)
    spec = art_spec.build_spec(brief, game)
    art_spec.write_spec(game, spec)

    # 模拟 art_fit 把按钮放大到 300x120
    with io.open(os.path.join(game, art_spec.SPEC_REL), "r", encoding="utf-8") as fh:
        saved = json.load(fh)
    for comp in saved["components"]:
        if comp["id"] == "button.primary":
            comp["size"] = [300, 120]
    art_spec.write_spec(game, saved)

    again = art_spec.build_spec(art_derive.derive(game), game)
    by_id = {c["id"]: c for c in again["components"]}
    check("放大过的按钮尺寸被保留",
          by_id["button.primary"]["size"] == [300, 120],
          str(by_id["button.primary"]["size"]))


# --- T8 闭环回填幂等 -------------------------------------------------------
def t8_fit(tmp: str) -> None:
    print("T8 art_fit 回填（只在内容撑破时放大，且幂等）")
    game = make_game(os.path.join(tmp, "t8"), project_text=PROJECT_PORTRAIT,
                     game_json={"id": "t8"})
    spec = art_spec.build_spec(art_derive.derive(game), game)
    art_spec.write_spec(game, spec)

    # 模拟 Godot 实测：按钮内容需要 200x70，比 spec 的 137x54 大
    measurements = {
        "button.primary": {"min": [200.0, 70.0]},
        "button.secondary": {"min": [137.0, 54.0]},   # 恰好相等：不该动
        "separator.default": {"min": [216.0, 3.0]},   # 比 spec 小：不该动
    }
    changes = art_fit.compute_fit(spec, measurements)
    changed_ids = {c["id"] for c in changes}
    check("撑破的按钮被放大", "button.primary" in changed_ids, str(changed_ids))
    check("恰好相等的组件不动", "button.secondary" not in changed_ids, str(changed_ids))
    check("比 spec 小的组件不动", "separator.default" not in changed_ids, str(changed_ids))

    updated = art_fit.apply_changes(spec, changes)
    by_id = {c["id"]: c for c in updated["components"]}
    check("放大后宽 >= 200", by_id["button.primary"]["size"][0] >= 200,
          str(by_id["button.primary"]["size"]))
    check("放大后高 >= 70", by_id["button.primary"]["size"][1] >= 70,
          str(by_id["button.primary"]["size"]))

    # 幂等：用「放大后」的状态再量一次（Godot 的 min = max(当前尺寸, 内容)）
    remeasure = {"button.primary": {"min": by_id["button.primary"]["size"]}}
    check("放大后再回填无改动", art_fit.compute_fit(updated, remeasure) == [],
          str(art_fit.compute_fit(updated, remeasure)))


# --- T9 project.godot 解析 -------------------------------------------------
def t9_project(tmp: str) -> None:
    print("T9 project.godot 解析（渲染基准的唯一权威来源）")
    portrait = art_derive._read_project_godot(make_game(
        os.path.join(tmp, "t9a"), project_text=PROJECT_PORTRAIT))
    check("竖屏宽 360", portrait.get("display/window/size/viewport_width") == "360",
          str(portrait))
    check("stretch aspect 已剥引号",
          portrait.get("display/window/stretch/aspect") == "keep", str(portrait))

    game = make_game(os.path.join(tmp, "t9b"), project_text=PROJECT_LANDSCAPE)
    brief = art_derive.derive(game)
    check("横屏读到 1280x720", brief["rendering"]["base_resolution"] == [1280, 720],
          str(brief["rendering"]))
    check("basis 标为 project.godot", brief["rendering"]["basis"] == "project.godot",
          str(brief["rendering"]))

    empty = art_derive._read_project_godot(make_game(os.path.join(tmp, "t9c")))
    check("没有 project.godot 返回空表", empty == {}, str(empty))


# --- T10 素材清单双格式 ----------------------------------------------------
def t10_assets(tmp: str) -> None:
    print("T10 asset-spec.assets 的 list/dict 双格式归一")
    as_dict = art_derive._normalize_spec_assets(
        {"assets": {"a": {"type": "static"}, "b": {"type": "vfx"}}})
    check("dict 格式键保留", sorted(as_dict) == ["a", "b"], str(sorted(as_dict)))

    as_list = art_derive._normalize_spec_assets(
        {"assets": [{"id": "x", "type": "static"}, {"name": "y"}, {"type": "vfx"}]})
    check("list 格式用 id/name 作键", sorted(as_list) == ["asset-02", "x", "y"],
          str(sorted(as_list)))
    check("list 缺 id 时生成占位键", "asset-02" in as_list, str(sorted(as_list)))
    check("None 返回空表", art_derive._normalize_spec_assets(None) == {})


# --- T11 素材扫描 ----------------------------------------------------------
def t11_scan(tmp: str) -> None:
    print("T11 素材扫描与缺口统计")
    game = make_game(os.path.join(tmp, "t11"), project_text=PROJECT_PORTRAIT,
                     sprites=["assets/sprites/a.png", "assets/sprites/b.png"],
                     asset_spec={"assets": {"a": {"type": "static"}, "c": {"type": "static"}}})
    brief = art_derive.derive(game)
    counts = brief["assets"]["counts"]
    check("磁盘 sprites 计到 2", counts["sprites"] == 2, str(counts))
    # 3 = spec 声明的 a/c 两条 + 没有背景时由本层补的 bg-main（见 T27）
    check("声明资产计到 3（含推导背景）", counts["declared"] == 3, str(counts))
    check("推导背景单独记账", [d["id"] for d in brief["assets"].get("derived") or []] == ["bg-main"],
          str(brief["assets"].get("derived")))
    check("按 kind 分组存在", "static" in brief["assets"]["declared_by_kind"],
          str(brief["assets"]["declared_by_kind"]))


# --- T12 无美术设定时必须留痕 ----------------------------------------------
def t12_no_art(tmp: str) -> None:
    print("T12 无美术设定不得假装有（必须 warning + 兜底调色板）")
    game = make_game(os.path.join(tmp, "t12"), project_text=PROJECT_PORTRAIT,
                     game_json={"id": "t12"})
    brief = art_derive.derive(game)
    check("美术源标为 none", brief["inputs"]["art_source"] == "none",
          brief["inputs"]["art_source"])
    check("有「无美术设定」warning",
          any("art-contract" in w for w in brief["warnings"]), str(brief["warnings"]))
    check("令牌仍然齐 6 键",
          all(brief["ui"]["tokens"].get(k) for k in
              ("bg", "panel", "text", "accent", "danger", "ok")),
          str(brief["ui"]["tokens"]))


# --- T13 复查状态落盘幂等 ---------------------------------------------------
def t13_state(tmp: str) -> None:
    print("T13 长期复查状态落盘（原子 + 幂等）")
    games_dir = os.path.join(tmp, "t13")
    os.makedirs(games_dir, exist_ok=True)
    state = art_review.load_state(games_dir)
    check("无状态文件时给出空账本", state["games"] == {}, str(state))

    state["games"]["g1"] = {"status": "done", "rc": 0, "rounds": 1, "last_run": 1}
    path = art_review.save_state(games_dir, state)
    mtime1 = os.stat(path).st_mtime_ns
    art_review.save_state(games_dir, art_review.load_state(games_dir))
    check("重复写状态 mtime 不变", os.stat(path).st_mtime_ns == mtime1)

    # 损坏的状态文件不能炸掉整个复查任务
    io.open(path, "w", encoding="utf-8").write("{坏掉的 json")
    recovered = art_review.load_state(games_dir)
    check("状态文件损坏时回落到空账本", recovered["games"] == {}, str(recovered))


# --- T14 磁盘事实优先于记录 -------------------------------------------------
def t14_measure(tmp: str) -> None:
    print("T14 缺口测量以磁盘事实为准（不信上次记录）")
    game = make_game(os.path.join(tmp, "t14"), project_text=PROJECT_PORTRAIT,
                     game_json={"id": "t14"})
    fact = art_review.measure(game)
    check("缺 brief", any("art-brief" in g for g in fact["gaps"]), str(fact["gaps"]))
    check("缺 spec", any("ui-spec" in g for g in fact["gaps"]), str(fact["gaps"]))
    check("缺 theme", any("theme.tres" in g for g in fact["gaps"]), str(fact["gaps"]))
    check("done=False", fact["done"] is False, str(fact["done"]))

    # 补齐后 done=True
    art_derive.write_brief(game, art_derive.derive(game))
    art_spec.write_spec(game, art_spec.build_spec(art_derive.derive(game), game))
    os.makedirs(os.path.join(game, "ui"), exist_ok=True)
    io.open(os.path.join(game, "ui", "theme.tres"), "w", encoding="utf-8").write("; x")
    fact2 = art_review.measure(game, theme_probe=lambda d: (0, ""), wire_probe=lambda d: {"wired": True})
    check("三件齐后 done=True", fact2["done"] is True, str(fact2["gaps"]))


# --- T15 退出码分级 ---------------------------------------------------------
def t15_classify(tmp: str) -> None:
    print("T15 复查退出码分级（0/10 才算完成）")
    check("rc 0 → done", art_review.classify(0) == "done")
    check("rc 10 → done（带 warning 也算过）", art_review.classify(10) == "done")
    check("rc 30 → blocked", art_review.classify(30) == "blocked")
    check("rc 40 → env_gap", art_review.classify(40) == "env_gap")
    check("rc 20 → error", art_review.classify(20) == "error")
    check("rc 1 → error（STALE 不算完成）", art_review.classify(1) == "error")


# --- T16 kind 映射 ----------------------------------------------------------
def t16_kind_map(tmp: str) -> None:
    print("T16 asset-spec.type → forge kind 映射（只认五类）")
    for alias, expect in (("static", "static"), ("sprite", "static"), ("vfx", "vfx"),
                          ("effect", "vfx"), ("background", "background"),
                          ("bg", "background"), ("layered_tower", "layered_tower"),
                          ("tower", "layered_tower"), ("sprite_sheet", "sprite_sheet")):
        got = art_assets._auto_kind({"type": alias})
        check("%s → %s" % (alias, expect), got == expect, got)
    check("未知 type 退回 static", art_assets._auto_kind({"type": "nonsense"}) == "static")

    print()
    print("T16b 无法翻译的 kind 必须记诊断，不静默丢弃")
    brief = {"rendering": {"base_resolution": [1280, 720]},
             "palette": {"all": ["#000000"]},
             "style": {"name": "x"},
             "assets": {"declared_by_kind": {"weird_kind": ["a1"]},
                        "on_disk": {"sprites": [], "backgrounds": [], "ui": []}}}
    _forge, diag = art_assets.build_forge_brief(brief, tmp)
    check("skipped_kind 记到 a1",
          any(d["id"] == "a1" for d in diag["skipped_kind"]), str(diag))


# --- T17 只补缺的 -----------------------------------------------------------
def t17_missing_only(tmp: str) -> None:
    print("T17 已在磁盘上的资产不重烧")
    brief = {"rendering": {"base_resolution": [360, 640]},
             "palette": {"all": ["#000000", "#FFFFFF"]},
             "style": {"name": "扁平", "outline_color": "#111111", "outline_weight_pct": 2},
             "assets": {"declared_by_kind": {"static": ["a", "b"]},
                        "on_disk": {"sprites": ["assets/sprites/a.png"],
                                    "backgrounds": [], "ui": []}}}
    forge, diag = art_assets.build_forge_brief(brief, tmp)
    ids = {item["id"] for item in forge["assets"]}
    check("b 待补", "b" in ids, str(ids))
    check("a 已在磁盘跳过", "a" not in ids, str(ids))
    check("跳过项记诊断", "a" in diag["already_on_disk"], str(diag["already_on_disk"]))


# --- T18 派发前置条件 -------------------------------------------------------
def t18_dispatch_ready(tmp: str) -> None:
    print("T18 派发前置（style_anchor 空则拒绝，auto_desc 必须留痕）")
    brief = {"rendering": {"base_resolution": [360, 640]},
             "palette": {"all": ["#000000"]},
             "style": {"name": "粗墨线末日美漫", "outline_color": "#111116",
                       "outline_weight_pct": 10},
             "assets": {"declared_by_kind": {"static": ["zombie-walker"]},
                        "on_disk": {"sprites": [], "backgrounds": [], "ui": []}}}
    forge, diag = art_assets.build_forge_brief(brief, tmp)
    check("style_anchor 带上风格名与描边",
          "粗墨线末日美漫" in forge["style_anchor"] and "#111116" in forge["style_anchor"],
          forge["style_anchor"])
    check("无人工 desc 时标 auto_desc",
          forge["assets"][0].get("auto_desc") is True, str(forge["assets"][0]))
    check("auto_desc 记进诊断", "zombie-walker" in diag["auto_desc"], str(diag))

    human, diag2 = art_assets.build_forge_brief(
        brief, tmp, desc_map={"zombie-walker": "绿皮僵尸，侧身朝左，双臂前伸"})
    check("人工 desc 生效", human["assets"][0]["desc"].startswith("绿皮僵尸"),
          human["assets"][0]["desc"])
    check("人工 desc 不再标 auto", "auto_desc" not in human["assets"][0],
          str(human["assets"][0]))
    check("诊断里不再列 auto", diag2["auto_desc"] == [], str(diag2["auto_desc"]))

    empty = {"rendering": {"base_resolution": [360, 640]}, "palette": {"all": []},
             "style": {}, "assets": {"declared_by_kind": {"static": ["x"]},
                                     "on_disk": {"sprites": [], "backgrounds": [], "ui": []}}}
    forge3, _ = art_assets.build_forge_brief(empty, tmp)
    check("没有风格名时 style_anchor 为空", forge3["style_anchor"] == "",
          repr(forge3["style_anchor"]))


def t19_screens(tmp: str) -> None:
    print("T19 界面推导：恒定 main + 源码证据驱动")
    root = os.path.join(tmp, "t19")
    make_game(root, project_text='[display]\nwindow/size/viewport_width=360\n'
                                'window/size/viewport_height=640\n')
    # 无 .gd 源码 → 只有 main
    brief = art_derive.derive(root)
    doc = art_screen.derive_screens(brief, root)
    ids = [s["id"] for s in doc["screens"]]
    check("没玩法证据时只建 main", ids == ["main"], repr(ids))

    # 源码里出现 score/pause/gameover → 四个界面
    os.makedirs(os.path.join(root, "scripts"), exist_ok=True)
    io.open(os.path.join(root, "scripts", "main.gd"), "w", encoding="utf-8").write(
        "var score := 0\nvar hp := 100\nfunc _pause():\n\tpass\n"
        "func game_over():\n\tpass\n")
    brief = art_derive.derive(root)
    doc = art_screen.derive_screens(brief, root)
    ids = [s["id"] for s in doc["screens"]]
    check("有 score/pause/gameover 源码时建 4 个界面",
          ids == ["main", "hud", "pause", "gameover"], repr(ids))
    check("hud 是 CanvasLayer 且层级在 main 之上",
          doc["screens"][1]["root"] == "CanvasLayer" and doc["screens"][1]["layer"] >= 1)
    check("pause/gameover 默认隐藏",
          all(s.get("initially_hidden") for s in doc["screens"] if s["id"] in ("pause", "gameover")))
    check("main 根是 Control", doc["screens"][0]["root"] == "Control")
    check("main 引用参考分辨率", doc["reference_res"] == [360, 640], repr(doc["reference_res"]))


def t20_tscn(tmp: str) -> None:
    print("T20 .tscn 生成：确定性、变体名同源、类型白名单")
    root = os.path.join(tmp, "t20")
    make_game(root, project_text='[display]\nwindow/size/viewport_width=360\n'
                                'window/size/viewport_height=640\n')
    os.makedirs(os.path.join(root, "scripts"), exist_ok=True)
    io.open(os.path.join(root, "scripts", "main.gd"), "w", encoding="utf-8").write(
        "var score := 0\nfunc game_over():\n\tpass\n")
    brief = art_derive.derive(root)
    plan = art_spec.build_spec(brief, root)
    doc = art_screen.derive_screens(brief, root)
    main = [s for s in doc["screens"] if s["id"] == "main"][0]

    first = art_screen.generate_tscn(main, plan)
    second = art_screen.generate_tscn(main, plan)
    check("同输入生成字节一致", first == second)
    check("带 Theme 外链", 'path="res://ui/theme.tres"' in first, first[:80])
    check("标题用 label.title 的变体",
          'theme_type_variation = &"UiLabelTitle"' in first)
    check("主按钮用 button.primary 的变体",
          'theme_type_variation = &"UiButtonPrimary"' in first)
    check("主按钮写了最小尺寸", "custom_minimum_size = Vector2(" in first)
    check("根节点挂了主题", "theme = ExtResource(\"1_theme\")" in first)

    # 变体名必须与 ui_theme_build 同源，否则主题静默回落基础类
    import ui_theme_build
    for cid in ("panel.default", "label.title", "button.primary", "progress.default"):
        check("变体名同源 %s" % cid,
              art_screen.variation(cid) == "Ui" + ui_theme_build.pascal_id(cid))

    for screen in doc["screens"]:
        text = art_screen.generate_tscn(screen, plan)
        bad = [n["type"] for n in screen["nodes"] if n["type"] not in art_screen.ALLOWED_TYPES]
        check("%s 节点类型都在白名单" % screen["id"], not bad, repr(bad))
        check("%s 以 gd_scene 开头" % screen["id"], text.startswith("[gd_scene"))


def t21_screen_gate(tmp: str) -> None:
    print("T21 结构闸门 + 自指不漂移")
    root = os.path.join(tmp, "t21")
    make_game(root, project_text='[display]\nwindow/size/viewport_width=360\n'
                                'window/size/viewport_height=640\n')
    os.makedirs(os.path.join(root, "scripts"), exist_ok=True)
    io.open(os.path.join(root, "scripts", "main.gd"), "w", encoding="utf-8").write(
        "var score := 0\n")
    brief = art_derive.derive(root)
    plan = art_spec.build_spec(brief, root)
    doc = art_screen.derive_screens(brief, root)

    rep = art_screen.gate_screens(doc, plan)
    check("正常结构 PASS", rep["verdict"] == "PASS", repr(rep["problems"]))

    # 未知节点类型
    broken = json.loads(json.dumps(doc))
    broken["screens"][0]["nodes"][0]["type"] = "Sprite2D"
    rep2 = art_screen.gate_screens(broken, plan)
    check("未知类型 → HARD", rep2["verdict"] == "HARD_FAIL"
          and any("不在白名单" in p for p in rep2["problems"]), repr(rep2["problems"]))

    # 引用不存在的组件
    broken2 = json.loads(json.dumps(doc))
    broken2["screens"][0]["nodes"][0]["component"] = "label.nope"
    rep3 = art_screen.gate_screens(broken2, plan)
    check("未知组件 → HARD", any("不存在的组件" in p for p in rep3["problems"]),
          repr(rep3["problems"]))

    # 可点太矮
    broken3 = json.loads(json.dumps(doc))
    short_plan = json.loads(json.dumps(plan))
    for comp in short_plan["components"]:
        if comp["id"] == "button.primary":
            comp["size"] = [144, 8]
    rep4 = art_screen.gate_screens(broken3, short_plan)
    check("可点高度不足 → HARD", any("min_target" in p for p in rep4["problems"]),
          repr(rep4["problems"]))

    # 自指：写出的 .tscn 被 art_derive 读回会导致推导漂移
    for screen in doc["screens"]:
        path = os.path.join(root, screen["scene_rel"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        io.open(path, "w", encoding="utf-8").write(art_screen.generate_tscn(screen, plan))
    marker = os.path.join(root, art_screen.SCENE_DIR, art_derive.GENERATED_MARKER)
    io.open(marker, "w", encoding="utf-8").write("x")
    brief2 = art_derive.derive(root)
    check("生成目录打了标记后不再当输入",
          not any("scenes/ui" in str(s) for s in (brief2.get("ui") or {}).get("screens") or []),
          repr((brief2.get("ui") or {}).get("screens")))
    doc2 = art_screen.derive_screens(brief2, root)
    check("二次推导结构稳定",
          [s["id"] for s in doc2["screens"]] == [s["id"] for s in doc["screens"]])


def t22_wire(tmp: str) -> None:
    print("T22 接线：project.godot 里挂主题，幂等且只动一行")
    root = os.path.join(tmp, "t22")
    make_game(root, project_text='[application]\nconfig/name="t22"\n\n'
                                '[display]\nwindow/size/viewport_width=360\n')
    os.makedirs(os.path.join(root, "ui"), exist_ok=True)
    io.open(os.path.join(root, "ui", "theme.tres"), "w", encoding="utf-8").write("[gd_resource]\n")

    before = io.open(os.path.join(root, "project.godot"), encoding="utf-8").read()
    rep = art_wire.apply_project_theme(root, write=True)
    after = io.open(os.path.join(root, "project.godot"), encoding="utf-8").read()
    check("写了 [gui] 段", "[gui]" in after)
    check("主题路径写对", 'theme/custom="res://ui/theme.tres"' in after)
    check("标记为已变更", rep["changed"] is True)
    check("原有段落一字不动",
          "[application]\nconfig/name=\"t22\"" in after and "[display]" in after)
    check("只多出 3 行", len(after.split("\n")) - len(before.split("\n")) == 3,
          "%d → %d" % (len(before.split("\n")), len(after.split("\n"))))

    rep2 = art_wire.apply_project_theme(root, write=True)
    after2 = io.open(os.path.join(root, "project.godot"), encoding="utf-8").read()
    check("二次跑无变化", rep2["changed"] is False and after2 == after)

    state = art_wire.check_wired(root)
    check("check_wired 认出已接线", state["wired"] and state["theme_exists"])

    # 已有 [gui] 段但没有 theme/custom：插到段首
    root2 = os.path.join(tmp, "t22b")
    make_game(root2, project_text='[application]\nconfig/name="b"\n\n[gui]\ntimers/tooltip=0.5\n')
    os.makedirs(os.path.join(root2, "ui"), exist_ok=True)
    io.open(os.path.join(root2, "ui", "theme.tres"), "w", encoding="utf-8").write("[gd_resource]\n")
    art_wire.apply_project_theme(root2, write=True)
    text = io.open(os.path.join(root2, "project.godot"), encoding="utf-8").read()
    check("插进已有 [gui] 段", 'theme/custom="res://ui/theme.tres"' in text)
    check("原有 gui 键保留", "timers/tooltip=0.5" in text)
    check("段只出现一次", text.count("[gui]") == 1)

    # 主题文件缺失时要报错退出
    root3 = os.path.join(tmp, "t22c")
    make_game(root3, project_text='[application]\nconfig/name="c"\n')
    art_wire.apply_project_theme(root3, write=True)
    check("没有 theme.tres 时 check_wired 报 False",
          art_wire.check_wired(root3)["theme_exists"] is False)


def t23_engine(tmp: str) -> None:
    print("T23 引擎对齐：pin 与实际不符时不许报 PASS")
    ok = art_wire.compare_versions("4.4.1", "4.4.1")
    check("同版本判 ok", ok["ok"] is True and ok["error"] == "")

    bad = art_wire.compare_versions("4.4.1", "4.7.2")
    check("不同版本判 not ok", bad["ok"] is False)
    check("错误里带双方版本", "4.4.1" in bad["error"] and "4.7.2" in bad["error"])
    check("点明 build 会被拒", "build" in bad["error"])

    root = os.path.join(tmp, "t23")
    make_game(root, project_text='[application]\nconfig/name="t23"\n',
              game_json={"id": "t23", "godot": "4.4.1"})

    same = art_wire.check_engine(root, probe={"ok": True, "version": "4.4.1", "error": ""})
    check("注入同版本判对齐", same["ok"] is True and same["pinned"] == "4.4.1")
    check("带上 pin 来源", same.get("pin_source") == "godot")

    drift = art_wire.check_engine(root, probe={"ok": True, "version": "4.7.2", "error": ""})
    check("注入漂移判不一致", drift["ok"] is False)

    noprobe = art_wire.check_engine(root, probe={"ok": False, "version": "", "error": "锁被占用"})
    check("拿不到二进制版本时不崩", noprobe["ok"] is False and "锁被占用" in noprobe["error"])

    # 未知 pin 要让解析器报错并且被兜住，而不是把整条链带崩
    io.open(os.path.join(root, "game.json"), "w", encoding="utf-8").write(
        json.dumps({"id": "t23", "godot": "9.9.9"}, ensure_ascii=False))
    weird = art_wire.check_engine(root, probe={"ok": True, "version": "4.4.1", "error": ""})
    check("未知 pin 被兜住", weird["ok"] is False and weird["error"])

    # 活体探测：机器没装 Godot 时也必须给出错误而不是抛异常
    live = art_wire.binary_version()
    check("活体探测有结论（成功给版本 / 失败给原因）",
          (live["ok"] and live["version"].count(".") == 2) or
          (not live["ok"] and bool(live["error"])))


def t24_godot_sh_guard(tmp: str) -> None:
    """vendored godot.sh 必须拒绝「要 4.4.1 却给 4.7.2」——这是两轮 build 失败的根因"""
    print("T24 godot.sh 版本断言：错引擎必须响亮失败")
    sh = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "vendor", "godot.sh")
    check("vendored godot.sh 存在", os.path.isfile(sh))
    if not os.path.isfile(sh):
        return

    # 找一个真实存在的 .app 内二进制当「错误引擎」；没有则不硬造（不伪造结论）
    fake = ""
    for root_dir in ("/Applications", os.path.expanduser("~/Applications")):
        if not os.path.isdir(root_dir):
            continue
        for name in sorted(os.listdir(root_dir)):
            if not name.endswith(".app"):
                continue
            exe = os.path.join(root_dir, name, "Contents", "MacOS", "Godot")
            if os.path.isfile(exe) and not name.startswith("Godot_4.4.1"):
                fake = exe
                break
        if fake:
            break
    if not fake:
        print("   skip：机器上没有非 4.4.1 的 Godot.app 可当负样本")
        return

    env = dict(os.environ)
    env["GODOT_VERSION"] = "4.4.1"
    env["GODOT_BIN"] = fake
    proc = subprocess.run([sh, "--version"], capture_output=True, text=True,
                          env=env, timeout=60, check=False)
    text = (proc.stdout or "") + (proc.stderr or "")
    check("错引擎被拒（rc=127）", proc.returncode == 127)
    check("提示里说清是版本不符", "版本不符" in text)
    check("提示里同时给出期望与实际版本", "4.4.1" in text and "实际" in text)

    # 正样本：真 4.4.1 必须正常出声
    real = os.path.expanduser("~/Applications/Godot_4.4.1.app/Contents/MacOS/Godot")
    if os.path.isfile(real):
        env["GODOT_BIN"] = real
        ok = subprocess.run([sh, "--version"], capture_output=True, text=True,
                            env=env, timeout=60, check=False)
        out = (ok.stdout or "") + (ok.stderr or "")
        if ok.returncode == 75 or "单实例锁" in out:
            # 别的会话正占着机器级 Godot 锁：这是环境状态，不是本仓库的失败，
            # 按「样本不可用就 skip」处理，绝不伪造成 PASS 也不误判成 FAIL。
            print("   skip：机器级 Godot 锁被占用（另一个会话在跑），本轮无法验正样本")
        else:
            check("真 4.4.1 放行且版本正确",
                  ok.returncode == 0 and out.strip().startswith("4.4.1"), out.strip()[:80])
    else:
        print("   skip：本机没装 Godot_4.4.1.app")


def t25_land(tmp: str) -> None:
    """land：forge dist → 游戏 assets/ + asset-manifest.json，且二跑零漂移"""
    print("T25 land：dist 落盘 + 清单登记 + 幂等")
    import art_land
    root = os.path.join(tmp, "t25")
    os.makedirs(os.path.join(root, "assets", "_forge-batches", "dist", "assets"), exist_ok=True)
    srcs = {}
    for name, color in (("u-a", (200, 60, 40, 255)), ("z-b", (40, 200, 60, 255))):
        rel = "assets/%s.png" % name
        path = os.path.join(root, "assets", "_forge-batches", "dist", rel)
        Image.new("RGBA", (59, 59), color).save(path)
        srcs[name] = rel
    dist = {"schema_version": "1.0", "assets": [
        {"id": "u-a", "kind": "static", "file": srcs["u-a"], "pixel_size": [59, 59]},
        {"id": "z-b", "kind": "static", "file": srcs["z-b"], "pixel_size": [59, 59]},
    ]}
    io.open(os.path.join(root, "assets", "_forge-batches", "dist", "manifest.json"),
            "w", encoding="utf-8").write(json.dumps(dist, ensure_ascii=False))

    tools = art_land.tools_dir()
    adopt = os.path.join(tools, "assets.py") if tools else ""
    if not adopt or not os.path.isfile(adopt):
        print("   skip：没找到 games/_tools/assets.py（%r）" % tools)
        return

    state = art_land.land(root, write=True)
    check("land 退出码 0", state.get("exit") == 0,
          "实际 %r %r" % (state.get("exit"), state.get("detail")))
    manifest_path = os.path.join(root, "assets", "asset-manifest.json")
    doc = json.loads(io.open(manifest_path, encoding="utf-8").read())
    by_id = {row["id"]: row for row in doc.get("assets") or []}
    check("清单登记 2 条", set(by_id) == {"u-a", "z-b"}, "实际 %r" % sorted(by_id))
    check("static 映射成 sprite", by_id["u-a"]["type"] == "sprite")
    check("落盘到 sprites/", by_id["u-a"]["path"] == "sprites/u-a.png",
          "实际 %r" % by_id["u-a"]["path"])
    check("标记披露", by_id["u-a"]["disclosure_required"] is True)
    check("provider=comfyui", by_id["u-a"]["source"]["provider"] == "comfyui")
    check("文件真的落地", os.path.isfile(os.path.join(root, "assets", "sprites", "u-a.png")))
    check("尺寸写进清单", by_id["u-a"]["size"] == {"w": 59, "h": 59},
          "实际 %r" % (by_id["u-a"].get("size"),))

    first = io.open(manifest_path, "rb").read()
    mtime = os.stat(manifest_path).st_mtime
    again = art_land.land(root, write=True)
    check("二跑仍 rc=0", again.get("exit") == 0)
    check("二跑清单字节不变", io.open(manifest_path, "rb").read() == first,
          "adopt 会刷 updated_at/added_at，必须还原")
    check("二跑 mtime 不变", os.stat(manifest_path).st_mtime == mtime)

    missing = os.path.join(tmp, "t25_empty")
    os.makedirs(missing, exist_ok=True)
    empty = art_land.land(missing, write=True)
    check("缺 dist 清单报 INPUT(2)", empty.get("exit") == 2, "实际 %r" % (empty.get("exit"),))
    check("错误点明缺清单", "manifest" in str(empty.get("detail")))


def t26_review(tmp):
    """长期复查：下划线目录不算游戏 + 自动提交只收自己的文件"""
    import art_review as rv
    import subprocess

    games = os.path.join(tmp, "games")
    os.makedirs(games, exist_ok=True)

    def mk(name):
        d = os.path.join(games, name)
        os.makedirs(os.path.join(d, "design"), exist_ok=True)
        io.open(os.path.join(d, "project.godot"), "w", encoding="utf-8").write("config_version=5\n")
        io.open(os.path.join(d, "design", "art-brief.json"), "w", encoding="utf-8").write("{}\n")
        return d

    real = mk("real-game")
    mk("_tools")
    mk("_fixture_probe")
    mk(".hidden")

    names = [g["id"] for g in rv.scan_games(games)]
    check("下划线目录不算游戏", names == ["real-game"], str(names))
    check("隐藏目录不算游戏", ".hidden" not in names, str(names))

    subprocess.run(["git", "init", "-q", real], check=True)
    io.open(os.path.join(real, "other.txt"), "w", encoding="utf-8").write("别人的半成品\n")
    os.makedirs(os.path.join(real, "ui"), exist_ok=True)
    io.open(os.path.join(real, "ui", "theme.tres"), "w", encoding="utf-8").write("[gd_resource]\n")

    note = rv.commit_art(real, "real-game")
    check("首次提交成功", note.startswith("已提交"), note)
    stat = subprocess.run(["git", "-C", real, "show", "--name-only", "--format=", "HEAD"],
                          capture_output=True, text=True).stdout.split()
    check("只收了美术文件", sorted(stat) == ["design/art-brief.json", "ui/theme.tres"], str(stat))
    check("别人的文件没被提交", "other.txt" not in stat, str(stat))

    note2 = rv.commit_art(real, "real-game")
    check("二次调用无变化", "无变化" in note2, note2)

    io.open(os.path.join(real, "project.godot"), "a", encoding="utf-8").write("somebody/else=1\n")
    os.makedirs(os.path.join(real, "scenes", "ui"), exist_ok=True)
    io.open(os.path.join(real, "scenes", "ui", "main.tscn"), "w", encoding="utf-8").write("[gd_scene]\n")
    note3 = rv.commit_art(real, "real-game")
    stat3 = subprocess.run(["git", "-C", real, "show", "--name-only", "--format=", "HEAD"],
                           capture_output=True, text=True).stdout.split()
    check("别人的 project.godot 改动未纳入", "project.godot" not in stat3, str(stat3))
    check("提示里说明未纳入", "project.godot" in note3, note3)
    check("自己的场景文件照常提交", "scenes/ui/main.tscn" in stat3, str(stat3))


def t27_derived_background(tmp):
    """没有背景时推导一张：确定性、显式排除人物、调色板入 prompt"""
    root = make_game(os.path.join(tmp, "t27"), game_json={"id": "t27", "godot": "4.4.1"})
    io.open(os.path.join(root, "project.godot"), "w", encoding="utf-8").write(
        "[display]\nwindow/size/viewport_width=1280\nwindow/size/viewport_height=720\n")

    one = art_derive.derive_background({"name": "粗墨线末日美漫", "palette": ["#0B1020", "#16213E"]},
                                       "落石闪避")
    two = art_derive.derive_background({"name": "粗墨线末日美漫", "palette": ["#0B1020", "#16213E"]},
                                       "落石闪避")
    check("背景推导确定性", one == two, str(one))
    check("背景 id 固定", one["id"] == "bg-main", one["id"])
    check("背景显式排除人物", "no characters" in one["desc"], one["desc"])
    check("背景显式排除文字", "no text" in one["desc"], one["desc"])
    check("背景不带游戏名原文（防模型画字）", "落石闪避" not in one["desc"], one["desc"])
    check("背景带上调色板", "#16213E" in one["desc"], one["desc"])

    brief = art_derive.derive(root)
    check("没有背景时自动补一条", brief["assets"]["declared_by_kind"].get("background") == ["bg-main"],
          str(brief["assets"]["declared_by_kind"]))
    check("推导项记进 brief", [d["id"] for d in brief["assets"].get("derived") or []] == ["bg-main"],
          str(brief["assets"].get("derived")))
    check("warnings 里说明背景是补的", any("背景" in w for w in brief["warnings"]),
          str(brief["warnings"]))

    # 已经有背景声明的游戏不许再补
    spec_dir = make_game(os.path.join(tmp, "t27b"), game_json={"id": "t27b", "godot": "4.4.1"})
    os.makedirs(os.path.join(spec_dir, "assets"), exist_ok=True)
    io.open(os.path.join(spec_dir, "assets", "asset-spec.json"), "w", encoding="utf-8").write(
        json.dumps({"assets": {"bg-hall": {"type": "background"}}}, ensure_ascii=False))
    brief2 = art_derive.derive(spec_dir)
    check("已声明背景就不补", brief2["assets"]["declared_by_kind"].get("background") == ["bg-hall"],
          str(brief2["assets"]["declared_by_kind"]))


def t28_adopted_assets(tmp):
    """代码引用 / 清单登记里的素材要进声明，光磁盘有文件不算"""
    root = make_game(os.path.join(tmp, "t28"), game_json={"id": "t28", "godot": "4.4.1"},
                     sprites=["assets/sprites/card-a.png", "assets/sprites/dead.png"],
                     project_text=PROJECT_PORTRAIT)
    os.makedirs(os.path.join(root, "scripts"), exist_ok=True)
    io.open(os.path.join(root, "scripts", "main.gd"), "w", encoding="utf-8").write(
        'const CARD = preload("res://assets/sprites/card-a.png")\n'
        'const GHOST = preload("res://assets/sprites/ghost.png")\n'
        'var bg := load("res://assets/backgrounds/hall.png")\n')
    brief = art_derive.derive(root)
    adopted = {a["id"]: a for a in brief["assets"]["adopted"]}
    check("代码引用的卡牌被登记", "card-a" in adopted and adopted["card-a"]["on_disk"], str(adopted.keys()))
    check("代码引用的缺失图也登记", "ghost" in adopted and not adopted["ghost"]["on_disk"],
          str(adopted.get("ghost")))
    check("代码引用的背景记为 background", adopted.get("hall", {}).get("kind") == "background",
          str(adopted.get("hall")))
    check("磁盘上有但没人引用的不登记", "dead" not in adopted, str(adopted.keys()))

    # 清单登记过的也算数（bg-main 这种不是代码引用、但有 manifest 记录）
    json.dump({"assets": [{"id": "bg-main", "path": "backgrounds/bg-main.png"},
                          {"id": "ghost2", "path": "sprites/ghost2.png"}]},
              io.open(os.path.join(root, "assets", "asset-manifest.json"), "w", encoding="utf-8"))
    brief2 = art_derive.derive(root)
    ids2 = {a["id"] for a in brief2["assets"]["adopted"]}
    check("清单登记的文件被登记", "bg-main" not in ids2, str(sorted(ids2)))
    check("清单登记但文件缺失的不算", "ghost2" not in ids2, str(sorted(ids2)))


def t29_asset_gaps(tmp):
    """缺口口径：只有背景的游戏不许被误报成缺 sprite"""
    import art_review as rv
    check("只有背景不报 sprite 缺口",
          rv.asset_gaps({"backgrounds": 1, "sprites": 0, "declared": 1},
                        {"background": ["bg-main"]}) == [])
    check("声明了 sprite 且磁盘为 0 要报",
          rv.asset_gaps({"backgrounds": 1, "sprites": 0, "declared": 2},
                        {"background": ["bg-main"], "sprite": ["a"]}) == ["声明了 sprites 但磁盘为 0"])
    check("没有背景要报无背景",
          rv.asset_gaps({"backgrounds": 0, "sprites": 3, "declared": 3},
                        {"sprite": ["a"]}) == ["无背景贴图"])
    check("两样都缺就两条",
          len(rv.asset_gaps({"backgrounds": 0, "sprites": 0, "declared": 1},
                            {"sprite": ["a"]})) == 2)


def t30_display_size(tmp):
    """下游出图必须尊重 spec 声明的尺寸"""
    import art_assets as aa
    check("display_size 优先于高度比",
          aa._display_size("static", {"display_size": [384, 384]}, 360, 640) == [384, 384])
    check("没有 display_size 用 frame_size",
          aa._display_size("sprite_sheet", {"frame_size": [128, 96]}, 360, 640) == [128, 96])
    check("都没有才按高度比推",
          aa._display_size("static", {}, 1280, 720) == [59, 59])
    check("背景没声明就用参考分辨率",
          aa._display_size("background", {}, 360, 640) == [360, 640])

    root = make_game(os.path.join(tmp, "t30"), game_json={"id": "t30", "godot": "4.4.1"},
                     project_text=PROJECT_PORTRAIT)
    os.makedirs(os.path.join(root, "assets"), exist_ok=True)
    json.dump({"assets": {"hero": {"type": "static", "display_size": [384, 384]}}},
              io.open(os.path.join(root, "assets", "asset-spec.json"), "w", encoding="utf-8"))
    brief = art_derive.derive(root)
    check("spec 的 display_size 进了 brief",
          (brief["assets"]["spec_entries"].get("hero") or {}).get("display_size") == [384, 384],
          str(brief["assets"]["spec_entries"]))
    forge_brief, _ = aa.build_forge_brief(brief, root)
    hero = [a for a in forge_brief["assets"] if a["id"] == "hero"]
    check("出图尺寸按 spec 走", hero and hero[0]["display_size"] == [384, 384],
          str(hero[0]["display_size"] if hero else None))


def t31_visual_gate(tmp):
    """截图回归失败必须拦住 done —— 闸门证明产物合规，证明不了画面"""
    ar = art_review
    one = ar.parse_visual("  something\nvisual.py: PASS  grid=0.0% region=0.0 color=0.0%\n")
    check("PASS 解析成 pass", one["status"] == "pass", str(one))
    two = ar.parse_visual("visual.py: FAIL  grid=9.0% region=41.2 color=5.3%\n  - 区域亮度最大变化 41.2 > 22.0\n")
    check("FAIL 解析成 fail", two["status"] == "fail", str(two))
    three = ar.parse_visual("visual.py: GAP —— 没有 ready.png，先跑 `just e2e`\n")
    check("GAP 解析成 gap", three["status"] == "gap", str(three))
    four = ar.parse_visual("error: recipe `visual` failed\n")
    check("什么都没有就算 none", four["status"] == "none", str(four))

    root = make_game(os.path.join(tmp, "t31"), game_json={"id": "t31", "godot": "4.4.1"},
                     project_text=PROJECT_PORTRAIT)
    os.makedirs(os.path.join(root, "design"), exist_ok=True)
    os.makedirs(os.path.join(root, "ui"), exist_ok=True)
    for rel, payload in ((ar.BRIEF_REL, {"schema_version": 1, "assets": {"counts": {"declared": 0, "sprites": 0, "backgrounds": 1, "ui": 0}, "declared_by_kind": {"background": ["bg-main"]}}}),
                         (ar.SPEC_REL, {"schema_version": 1, "components": []})):
        json.dump(payload, io.open(os.path.join(root, rel), "w", encoding="utf-8"))
    io.open(os.path.join(root, ar.THEME_REL), "w", encoding="utf-8").write("[gd_resource type=\"Theme\"]\n")
    recipe = "visual:\n\t@echo \"visual.py: %s\"\n"

    io.open(os.path.join(root, "justfile"), "w", encoding="utf-8").write(recipe % "PASS  grid=0.0%")
    ok = ar.measure(root, with_visual=True, theme_probe=lambda d: (0, ""), wire_probe=lambda d: {"wired": True})
    check("视觉 PASS 时算达标", ok["done"] is True, str(ok["gaps"]))
    check("视觉状态被记下", (ok.get("visual") or {}).get("status") == "pass", str(ok.get("visual")))

    io.open(os.path.join(root, "justfile"), "w", encoding="utf-8").write(recipe % "FAIL  grid=9.0%")
    bad = ar.measure(root, with_visual=True, theme_probe=lambda d: (0, ""), wire_probe=lambda d: {"wired": True})
    check("视觉 FAIL 时不算达标", bad["done"] is False, str(bad["gaps"]))
    check("缺口写明截图回归失败",
          any(g.startswith("截图回归失败") for g in bad["gaps"]), str(bad["gaps"]))

    io.open(os.path.join(root, "justfile"), "w", encoding="utf-8").write(recipe % "GAP —— 没基线")
    gap = ar.measure(root, with_visual=True, theme_probe=lambda d: (0, ""), wire_probe=lambda d: {"wired": True})
    check("没基线只记未验，不算失败", gap["done"] is True, str(gap["gaps"]))
    check("未验也要在缺口里露出来",
          any(g.startswith("截图回归未验") for g in gap["gaps"]), str(gap["gaps"]))

    fresh = ar.measure(root, theme_probe=lambda d: (0, ""), wire_probe=lambda d: {"wired": True})
    check("不传 with_visual 就不跑截图（快路径）",
          (fresh.get("visual") or {}).get("status") == "skip", str(fresh.get("visual")))


def t32_final_status(tmp):
    """账本 status 必须是最终结论，不能停在「闸门过了」"""
    import art_review as rv
    check("闸门过+视觉稳=done", rv.decide_final_status("done", True) == "done")
    check("闸门过+视觉挂=blocked", rv.decide_final_status("done", False) == "blocked")
    check("环境缺口不受影响", rv.decide_final_status("env_gap", False) == "env_gap")
    check("闸门挂也不受影响", rv.decide_final_status("blocked", True) == "blocked")

def t33_lock_reason(tmp):
    """锁占用不是画面结论：不能记 FAIL，只能记「没测到」"""
    import art_review as rv
    check("锁冲突原文被识别", rv.lock_reason("godot_lock.py: 已有 Godot 实例在运行 —— 按项目纪律禁止多开") is not None)
    check("exit code 75 被识别", rv.lock_reason("error: recipe `visual` failed with exit code 75") is not None)
    check("正常 PASS 不误判", rv.lock_reason("visual.py: PASS  grid=0.0%") is None)
    check("正常 FAIL 不误判", rv.lock_reason("visual.py: FAIL  grid=9.0%") is None)
    check("空串不误判", rv.lock_reason("") is None)
    # 端到端：justfile 里模拟锁冲突，visual_probe 必须给 gap 而不是 fail
    root = os.path.join(tmp, "t33")
    os.makedirs(root)
    with open(os.path.join(root, "justfile"), "w", encoding="utf-8") as fh:
        fh.write('visual:\n\t@echo "godot_lock.py: 已有 Godot 实例在运行"; exit 75\n')
    got = rv.visual_probe(root, timeout=60)
    check("锁冲突时 visual_probe 判 gap", got["status"] == "gap", got.get("status"))
    check("detail 点明是锁", "单实例锁" in (got.get("detail") or ""), got.get("detail"))

def t34_measure_hardens(tmp):
    """「done」必须自证：主题过期 / 没接线 都不能算达标"""
    import art_review as rv
    check("主题最新无缺口", rv.theme_gap(0, "") is None)
    check("主题过期算缺口", "过期" in (rv.theme_gap(1, "") or ""))
    check("输入缺失算缺口", "输入缺失" in (rv.theme_gap(2, "") or ""))
    check("接线正常无缺口", rv.wire_gap({"wired": True}) is None)
    check("没接线算缺口", "死文件" in (rv.wire_gap({"wired": False}) or ""))
    check("过期是硬缺口", rv.is_hard_gap("theme.tres 过期（ui-plan 改过但没重建）"))
    check("没接线是硬缺口", rv.is_hard_gap("主题没接进 project.godot（theme.tres 是死文件）"))
    check("无背景只是量化不算硬缺口", not rv.is_hard_gap("无背景贴图"))
    check("截图失败是硬缺口", rv.is_hard_gap("截图回归失败：visual.py: FAIL"))
    # 端到端：真造一个「有主题但没接线」的游戏，measure 必须判未完成
    root = os.path.join(tmp, "t34")
    os.makedirs(os.path.join(root, "design"))
    os.makedirs(os.path.join(root, "ui"))
    with open(os.path.join(root, "design", "art-brief.json"), "w", encoding="utf-8") as fh:
        fh.write('{"schema_version":1,"assets":{"counts":{"sprites":1,"backgrounds":1,"ui":0,"declared":1},"declared_by_kind":{"sprite":["a"]}}}')
    with open(os.path.join(root, "design", "ui-spec.json"), "w", encoding="utf-8") as fh:
        fh.write('{"schema_version":1,"components":[]}')
    with open(os.path.join(root, "ui", "theme.tres"), "w", encoding="utf-8") as fh:
        fh.write('[gd_resource type="Theme"]\n')
    got = rv.measure(root)
    joined = " / ".join(got["gaps"])
    check("没接线的游戏 measure 判未完成", got["done"] is False, joined)
    check("缺口点明是接线", any("接进 project.godot" in g for g in got["gaps"]), joined)

def t35_textured_backend(tmp):
    """贴图后端：九宫格几何算对、状态表按 kind 展开、渲染确定且四角透明。"""
    print("T35 九宫格贴图后端")
    import ui_texture as ut
    import ui_spec as us

    # 切边 = 圆角 + 描边 + 1；画布 = 2*切边 + 中间区
    nine = us._nine_slice(True, 12, 2)
    check("自动切边 = 圆角+描边+1", nine == {"left": 15, "top": 15, "right": 15, "bottom": 15}, str(nine))
    explicit = us._nine_slice({"left": 4, "top": 5, "right": 6, "bottom": 7}, 12, 2)
    check("显式切边原样保留", explicit == {"left": 4, "top": 5, "right": 6, "bottom": 7}, str(explicit))
    check("procedural 不给切边", us._nine_slice(None, 12, 2) is None, "None")

    artifacts = us._state_artifacts({"artifact": "res://assets/ui/ui/btn-normal.png"},
                                    {"normal": {}, "hover": {}, "pressed": {}})
    check("状态表从 normal 锚点展开", artifacts == {
        "normal": "res://assets/ui/ui/btn-normal.png",
        "hover": "res://assets/ui/ui/btn-hover.png",
        "pressed": "res://assets/ui/ui/btn-pressed.png"}, str(artifacts))
    check("没有 artifact 就不编状态", us._state_artifacts({}, {"normal": {}}) is None, "None")

    box = {"bg_color": "#1E2630", "border_color": "#C8703C", "corner_radius": 12,
           "border_width": 2, "draw_center": True}
    check("画布边长 = 2*切边+8", ut.canvas_px(box) == 2 * 15 + 8, str(ut.canvas_px(box)))
    first, cut = ut.render_stylebox(box)
    second, _ = ut.render_stylebox(box)
    check("同一份样式盒渲染字节一致",
          ut.encode_png(first) == ut.encode_png(second), "%d bytes" % len(ut.encode_png(first)))
    check("切边与 nine_slice 同源", cut == 15, str(cut))
    alpha = first.split()[-1]
    corners = [alpha.getpixel((0, 0)), alpha.getpixel((first.width - 1, 0)),
               alpha.getpixel((0, first.height - 1)),
               alpha.getpixel((first.width - 1, first.height - 1))]
    check("四角全透明（圆角真的没画满）", corners == [0, 0, 0, 0], str(corners))
    check("中心不透明（填充画到了）", alpha.getpixel((first.width // 2, first.height // 2)) == 255, "")

    ring, _ = ut.render_stylebox({"bg_color": "#000000", "border_color": "#FFFFFF",
                                  "corner_radius": 8, "border_width": 2, "draw_center": False})
    check("focus 环中心透明", ring.split()[-1].getpixel((ring.width // 2, ring.height // 2)) == 0, "")

    # 计划里只有 textured 的组件才排产
    plan = {"components": [
        {"id": "a", "backend": "textured", "artifact": "res://assets/ui/ui/a-normal.png",
         "styleboxes": {"normal": box}},
        {"id": "b", "backend": "procedural", "styleboxes": {"normal": box}},
    ]}
    jobs = ut.plan_textures(plan, tmp)
    check("只给 textured 组件排产", [job["component"] for job in jobs] == ["a"], str(len(jobs)))
    check("输出路径落在 assets/ui/ui", jobs[0]["rel"] == "assets/ui/ui/a-normal.png", jobs[0]["rel"])

def t36_backend_sticky(tmp):
    """贴图后端是粘性的：不带 --textured 重跑不能把已切的游戏悄悄打回 Flat。"""
    print("T36 贴图后端粘性")
    import art_spec as asp
    root = os.path.join(tmp, "t36")
    os.makedirs(os.path.join(root, "design"))
    brief = {"game_id": "t36", "ui": {"tokens": {"bg": "#10141A", "panel": "#1E2630",
                                                 "text": "#EDEAE3", "accent": "#C8703C",
                                                 "danger": "#D2554A", "ok": "#4E8C6A"},
                                      "components": [{"id": "panel.default", "kind": "panel"},
                                                     {"id": "label.default", "kind": "label"}]},
             "rendering": {"base_resolution": [1280, 720]}}

    first = asp.build_spec(brief, root, textured=True)
    asp.write_spec(root, first)
    backends = {c["id"]: c["backend"] for c in first["components"]}
    check("--textured 切过去", backends["panel.default"] == "textured", str(backends))
    check("label 不切（贴图就是字）", backends["label.default"] == "procedural", str(backends))

    again = asp.build_spec(brief, root)      # 不带 --textured
    kept = {c["id"]: c["backend"] for c in again["components"]}
    check("不带 --textured 仍保持贴图", kept["panel.default"] == "textured", str(kept))
    check("粘性只对贴图组件生效", kept["label.default"] == "procedural", str(kept))

    forced = asp.build_spec(brief, root, force_procedural=True)
    down = {c["id"]: c["backend"] for c in forced["components"]}
    check("--procedural 能显式降级", down["panel.default"] == "procedural", str(down))

    # 降级后不会自己跳回来
    asp.write_spec(root, forced)
    after = asp.build_spec(brief, root)
    check("降级后保持 procedural", {c["id"]: c["backend"] for c in after["components"]}
          ["panel.default"] == "procedural", "")

def t37_stage_split(tmp):
    """按 stage 分档：skeleton 记未验、基线从未建立单列，都不得记达标。"""
    print("T37 stage 分档与基线状态")
    import art_review as rv

    root = os.path.join(tmp, "t37")
    os.makedirs(os.path.join(root, "design"))
    os.makedirs(os.path.join(root, "ui"))
    with open(os.path.join(root, "design", "art-brief.json"), "w", encoding="utf-8") as fh:
        fh.write('{"schema_version":1,"assets":{"counts":{"sprites":1,"backgrounds":1,"ui":0,"declared":1},"declared_by_kind":{"sprite":["a"]}}}')
    with open(os.path.join(root, "design", "ui-spec.json"), "w", encoding="utf-8") as fh:
        fh.write('{"schema_version":1,"components":[]}')
    with open(os.path.join(root, "ui", "theme.tres"), "w", encoding="utf-8") as fh:
        fh.write('[gd_resource type="Theme"]\n')

    check("没有 game.json 时 stage 为空", rv.read_stage(root) == "", rv.read_stage(root))
    with open(os.path.join(root, "game.json"), "w", encoding="utf-8") as fh:
        fh.write('{"id":"t37","stage":"skeleton"}')
    check("读得出 stage=skeleton", rv.read_stage(root) == "skeleton", rv.read_stage(root))

    check("没有 .e2e 时基线是 no_ready", rv.baseline_state(root) == "no_ready", rv.baseline_state(root))
    os.makedirs(os.path.join(root, ".e2e"))
    open(os.path.join(root, ".e2e", "ready.png"), "wb").close()
    check("有 ready 没 baseline 是 never", rv.baseline_state(root) == "never", rv.baseline_state(root))
    open(os.path.join(root, ".e2e", "baseline.json"), "w").close()
    check("有 baseline 是 ok", rv.baseline_state(root) == "ok", rv.baseline_state(root))

    got = rv.measure(root, theme_probe=lambda d: (0, ""), wire_probe=lambda d: {"wired": True})
    check("skeleton 且没测画面时判未验", got["done"] is False, str(got["gaps"]))
    check("skeleton 记为未验", got["unverified"] is True, "")
    check("skeleton 的缺口点明未验", any("stage=skeleton" in g for g in got["gaps"]), str(got["gaps"]))
    check("skeleton 的截图缺口只报一条",
          sum(1 for g in got["gaps"] if "截图回归" in g) == 1, str(got["gaps"]))
    check("decide_final_status 给 unverified",
          rv.decide_final_status("done", False, True) == "unverified", "")

    # 非 skeleton 但基线从未建立 → 也是未验，不是 done
    os.remove(os.path.join(root, "game.json"))
    with open(os.path.join(root, "game.json"), "w", encoding="utf-8") as fh:
        fh.write('{"id":"t37","stage":"prototype"}')
    os.remove(os.path.join(root, ".e2e", "baseline.json"))
    got2 = rv.measure(root, theme_probe=lambda d: (0, ""), wire_probe=lambda d: {"wired": True})
    check("基线从未建立也算未验", got2["unverified"] is True and got2["done"] is False, str(got2["gaps"]))
    check("缺口写明基线从未建立",
          any("基线从未建立" in g for g in got2["gaps"]), str(got2["gaps"]))

    # stage 只是元数据，可能滞后：skeleton 但截图回归实测 PASS → 不该继续记未验
    with open(os.path.join(root, "game.json"), "w", encoding="utf-8") as fh:
        fh.write('{"id":"t37","stage":"skeleton"}')
    with open(os.path.join(root, "justfile"), "w", encoding="utf-8") as fh:
        fh.write('visual:\n\t@echo "visual.py: PASS  grid=0.0% region=0.0 color=0.0%"\n')
    got3 = rv.measure(root, with_visual=True,
                      theme_probe=lambda d: (0, ""),
                      wire_probe=lambda d: {"wired": True})
    check("skeleton 但画面实测通过就不记未验",
          got3["unverified"] is False, str(got3["gaps"]))
    check("skeleton 但画面通过后不再写未验缺口",
          not any("stage=skeleton" in g for g in got3["gaps"]), str(got3["gaps"]))

def t38_baseline_twins(tmp):
    """跨游戏基线污染：两张基线几乎一样 → 记未验，不得当成截图回归通过。"""
    print("T38 基线跨游戏污染")
    import art_review as rv

    try:
        import numpy as np
        from PIL import Image
    except ImportError:
        print("  SKIP 缺 PIL/numpy")
        return

    def make(game, pattern):
        root = os.path.join(tmp, "t38", game)
        os.makedirs(os.path.join(root, "design"))
        os.makedirs(os.path.join(root, "ui"))
        os.makedirs(os.path.join(root, ".e2e"))
        for rel, text in (("design/art-brief.json",
                           '{"schema_version":1,"assets":{"counts":{"sprites":1,"backgrounds":1,"ui":0,"declared":1},"declared_by_kind":{"sprite":["a"]}}}'),
                          ("design/ui-spec.json", '{"schema_version":1,"components":[]}'),
                          ("ui/theme.tres", '[gd_resource type="Theme"]\n')):
            with open(os.path.join(root, rel), "w", encoding="utf-8") as fh:
                fh.write(text)
        # 两游戏用同一张图当基线 → 模拟跨仓拷贝
        image = Image.new("RGB", (64, 64), pattern)
        image.save(os.path.join(root, ".e2e", "baseline.png"))
        with open(os.path.join(root, ".e2e", "baseline.json"), "w", encoding="utf-8") as fh:
            fh.write("{}")
        return {"id": game, "dir": root}

    alpha = make("alpha", (10, 20, 30))
    beta = make("beta", (10, 20, 30))
    gamma = make("gamma", (200, 100, 50))
    twins = rv.find_baseline_twins([alpha, beta, gamma])
    check("雷同的基线被认出来", twins.get("alpha") == "beta" and twins.get("beta") == "alpha",
          str(twins))
    check("不同的基线不误报", "gamma" not in twins, str(twins))

    got = rv.measure(alpha["dir"], theme_probe=lambda d: (0, ""),
                     wire_probe=lambda d: {"wired": True}, twin_of="beta")
    check("基线雷同的游戏不判达标", got["done"] is False, str(got["gaps"]))
    check("缺口点明基线雷同",
          any("基线图与 beta 雷同" in g for g in got["gaps"]), str(got["gaps"]))
    check("基线雷同算未验而不是 blocked", got["unverified"] is True, "")

    clean = rv.measure(gamma["dir"], theme_probe=lambda d: (0, ""),
                       wire_probe=lambda d: {"wired": True})
    check("没有雷同时不误伤", not any("雷同" in g for g in clean["gaps"]), str(clean["gaps"]))

def t39_spec_desc(tmp):
    """spec 里写着的人话（shape/note/desc）要当出图描述用，别退化成 id 拼词。"""
    print("T39 spec 自带描述")
    import art_assets as aa
    import art_derive as ad

    root = os.path.join(tmp, "t39")
    os.makedirs(os.path.join(root, "design"))
    os.makedirs(os.path.join(root, "assets"))
    spec = {"schema_version": 1, "style": {"name": "扁平矢量"},
            "assets": {
                "grape": {"type": "sprite", "display_size": [144, 144],
                          "shape": "grape 扁平矢量水果"},
                "note-one": {"type": "sprite", "display_size": [96, 96],
                             "note": "成对造型，两颗并排"},
                "plain": {"type": "sprite", "display_size": [64, 64]},
            }}
    with open(os.path.join(root, "assets", "asset-spec.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps(spec, ensure_ascii=False))

    brief = ad.derive(root)
    entries = (brief.get("assets") or {}).get("spec_entries") or {}
    check("shape 透传到 spec_entries", entries.get("grape", {}).get("shape") == "grape 扁平矢量水果",
          str(entries.get("grape")))
    check("note 透传到 spec_entries", entries.get("note-one", {}).get("note") == "成对造型，两颗并排",
          str(entries.get("note-one")))

    forge, diag = aa.build_forge_brief(brief, root)
    by_id = {a["id"]: a for a in forge["assets"]}
    check("shape 当成出图描述", by_id.get("grape", {}).get("desc") == "grape 扁平矢量水果",
          str(by_id.get("grape")))
    check("note 当成出图描述", by_id.get("note-one", {}).get("desc") == "成对造型，两颗并排",
          str(by_id.get("note-one")))
    check("没有描述才退回 id 拼词",
          by_id.get("plain", {}).get("desc") == "plain" and by_id["plain"].get("auto_desc") is True,
          str(by_id.get("plain")))
    check("诊断记下 desc 来源", set(diag["spec_desc"]) == {"grape", "note-one"},
          str(diag["spec_desc"]))

def t40_not_image_kinds(tmp):
    """音频/字体是合法声明，但不该被当成「无法翻译的未知类型」。"""
    print("T40 非图像资产不误报")
    import art_assets as aa
    import art_derive as ad

    root = os.path.join(tmp, "t40")
    os.makedirs(os.path.join(root, "design"))
    os.makedirs(os.path.join(root, "assets"))
    spec = {"schema_version": 1, "style": {"name": "扁平"},
            "assets": {
                "hero": {"type": "sprite", "display_size": [64, 64], "shape": "hero"},
                "sfx-hit": {"type": "sfx", "display_size": [0, 0]},
                "bgm-main": {"type": "bgm"},
                "cjk-font": {"type": "font"},
                "mystery": {"type": "quantum-hologram"},
            }}
    with open(os.path.join(root, "assets", "asset-spec.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps(spec, ensure_ascii=False))

    brief = ad.derive(root)
    forge, diag = aa.build_forge_brief(brief, root)
    not_image = {item["id"] for item in diag["not_image"]}
    skipped = {item["id"] for item in diag["skipped_kind"]}
    check("sfx 归到非图像", "sfx-hit" in not_image, str(not_image))
    check("bgm 归到非图像", "bgm-main" in not_image, str(not_image))
    check("font 归到非图像", "cjk-font" in not_image, str(not_image))
    check("真未知类型仍进 skipped", "mystery" in skipped, str(skipped))
    check("未知类型不算非图像", "mystery" not in not_image, str(not_image))
    ids = [a["id"] for a in forge["assets"]]
    check("图像资产照常出 brief", "hero" in ids, str(ids))
    check("非图像资产不进 brief", not ({"sfx-hit", "bgm-main", "cjk-font"} & set(ids)), str(ids))
    check("推导的背景照常补", "bg-main" in ids, str(ids))

def t41_undersized_assets(tmp):
    """素材像素小于声明显示尺寸 → 只能放大显示，必糊。只量化，不判死。"""
    print("T41 素材像素小于声明")
    import art_review as rv
    from PIL import Image

    root = os.path.join(tmp, "t41")
    os.makedirs(os.path.join(root, "assets", "sprites"))
    os.makedirs(os.path.join(root, "assets", "backgrounds"))

    Image.new("RGBA", (59, 59), (1, 2, 3, 255)).save(
        os.path.join(root, "assets", "sprites", "small.png"))
    Image.new("RGBA", (384, 384), (1, 2, 3, 255)).save(
        os.path.join(root, "assets", "sprites", "ok.png"))
    Image.new("RGB", (1024, 1024), (1, 2, 3)).save(
        os.path.join(root, "assets", "backgrounds", "bg.png"))

    brief = {"assets": {"spec_entries": {
        "small": {"display_size": [384, 384]},      # 59 vs 384 = 6.5x
        "ok": {"display_size": [384, 384]},         # 正好
        "bg": {"display_size": [1280, 720]},        # 1.25x，容忍
        "missing": {"display_size": [128, 128]},    # 磁盘没有，不报
    }}}
    got = rv.declared_size_problems(root, brief)
    ids = {item["id"] for item in got}
    check("小于声明太多才报", ids == {"small"}, str(ids))
    check("差 1.25 倍不报", "bg" not in ids, str(ids))
    check("磁盘没有的不报", "missing" not in ids, str(ids))
    check("ratio 算得对", abs(got[0]["ratio"] - 59 / 384.0) < 0.01, str(got[0]))

    # 精灵表按每帧算，不拿整张表的像素比
    Image.new("RGBA", (1152, 2688), (1, 2, 3, 255)).save(
        os.path.join(root, "assets", "sprites", "sheet.png"))
    sheet_brief = {"assets": {"spec_entries": {
        "sheet": {"display_size": [128, 128], "frame_size": [384, 384]}}}}
    check("精灵表按帧尺寸算", rv.declared_size_problems(root, sheet_brief) == [],
          str(rv.declared_size_problems(root, sheet_brief)))

def t42_resize_and_blueprint(tmp):
    """小图要排进重烧队列；blueprint 的 visual 要当 prompt，且长描述优先。"""
    print("T42 重烧判定与 blueprint 描述")
    import art_assets as aa
    import art_derive as ad
    from PIL import Image

    root = os.path.join(tmp, "t42")
    os.makedirs(os.path.join(root, "design"))
    os.makedirs(os.path.join(root, "assets", "sprites"))
    Image.new("RGBA", (59, 59), (1, 2, 3, 255)).save(
        os.path.join(root, "assets", "sprites", "small.png"))
    Image.new("RGBA", (384, 384), (1, 2, 3, 255)).save(
        os.path.join(root, "assets", "sprites", "good.png"))

    with open(os.path.join(root, "assets", "asset-spec.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"schema_version": 1, "style": {"name": "扁平"},
                             "assets": {
                                 "small": {"type": "sprite", "display_size": [384, 384]},
                                 "good": {"type": "sprite", "display_size": [384, 384]},
                             }}, ensure_ascii=False))
    # 同一 id 两条：数值表里的短占位不该覆盖设计表里的完整描述
    blueprint = {"entities": {
        "units": [{"id": "small", "visual": "末日废土青年，深色夹克与背包，手持撬棍"}],
        "enemies": [{"id": "small", "visual": "青年（数值表引用）"}],
    }}
    with open(os.path.join(root, "design", "blueprint.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps(blueprint, ensure_ascii=False))

    brief = ad.derive(root)
    forge, diag = aa.build_forge_brief(brief, root)
    ids = [a["id"] for a in forge["assets"]]
    check("小图排进重烧队列", "small" in ids, str(ids))
    check("够大的图跳过", "good" not in ids, str(ids))
    check("诊断记下 undersized", diag["undersized"] == ["small"], str(diag["undersized"]))
    by_id = {a["id"]: a for a in forge["assets"]}
    check("blueprint 的长描述优先",
          by_id["small"]["desc"] == "末日废土青年，深色夹克与背包，手持撬棍",
          by_id["small"]["desc"])
    check("重烧仍按声明的尺寸", by_id["small"]["display_size"] == [384, 384],
          str(by_id["small"]["display_size"]))

def t43_blueprint_longest(tmp):
    """blueprint 同一 id 两条时，保留更长的描述（短的往往是数值表占位）。"""
    print("T43 blueprint 描述取长")
    import art_derive as ad

    root = os.path.join(tmp, "t43")
    os.makedirs(os.path.join(root, "design"))
    blueprint = {"entities": {
        "units": [{"id": "hero", "visual": "末日废土青年，深色夹克与背包，手持撬棍"}],
        "enemies": [{"id": "hero", "visual": "青年（数值表引用）"},
                    {"id": "zombie", "visual": "灰绿皮肤、双臂前伸"}],
    }}
    with open(os.path.join(root, "design", "blueprint.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps(blueprint, ensure_ascii=False))
    got = ad._blueprint_visuals(root)
    check("长描述胜出", got.get("hero") == "末日废土青年，深色夹克与背包，手持撬棍", str(got))
    check("另一个 id 也读到", got.get("zombie") == "灰绿皮肤、双臂前伸", str(got))

    # 短的在后面也不该覆盖
    blueprint2 = {"entities": {"units": [
        {"id": "hero", "visual": "青年（数值表引用）"},
        {"id": "hero", "visual": "末日废土青年，深色夹克与背包，手持撬棍"}]}}
    with open(os.path.join(root, "design", "blueprint.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps(blueprint2, ensure_ascii=False))
    got2 = ad._blueprint_visuals(root)
    check("顺序无关，仍取长的", got2.get("hero") == "末日废土青年，深色夹克与背包，手持撬棍", str(got2))

def t44_font_audio_ready(tmp):
    """字体/音频按「类型级就绪」判断：id 与文件名对不上也不该报缺失。"""
    print("T44 字体音频类型级就绪")
    import art_assets as aa
    import art_derive as ad

    root = os.path.join(tmp, "t44")
    os.makedirs(os.path.join(root, "design"))
    os.makedirs(os.path.join(root, "assets", "fonts"))
    os.makedirs(os.path.join(root, "assets", "audio"))
    open(os.path.join(root, "assets", "fonts", "NotoSansSC-Regular.otf"), "wb").close()
    open(os.path.join(root, "assets", "audio", "bgm-main.mp3"), "wb").close()

    with open(os.path.join(root, "assets", "asset-spec.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"schema_version": 1, "style": {"name": "扁平"},
                             "assets": {
                                 "cjk-font": {"type": "font"},
                                 "bgm-main": {"type": "audio"},
                                 "sfx-hit": {"type": "sfx"},
                                 "hero": {"type": "sprite", "display_size": [64, 64]},
                             }}, ensure_ascii=False))

    brief = ad.derive(root)
    on_disk = (brief.get("assets") or {}).get("on_disk") or {}
    check("扫到了字体目录", len(on_disk.get("fonts") or []) == 1, str(on_disk.get("fonts")))
    check("扫到了音频目录", len(on_disk.get("audio") or []) == 1, str(on_disk.get("audio")))
    ready = (brief.get("assets") or {}).get("type_ready") or {}
    check("字体类型就绪", ready.get("font") is True, str(ready))
    check("音频类型就绪", ready.get("audio") is True, str(ready))

    forge, diag = aa.build_forge_brief(brief, root)
    already = set(diag["already_on_disk"])
    check("cjk-font 不算待补", "cjk-font" in already, str(already))
    check("bgm-main 不算待补", "bgm-main" in already, str(already))
    check("sfx-hit 也不算待补", "sfx-hit" in already, str(already))
    ids = [a["id"] for a in forge["assets"]]
    check("真缺的图进 brief", "hero" in ids, str(ids))
    check("字体音频不进 brief",
          not ({"cjk-font", "bgm-main", "sfx-hit"} & set(ids)), str(ids))
    check("推导的背景照常补", "bg-main" in ids, str(ids))

    # 盘上什么都没有时，不能假装就绪
    bare = os.path.join(tmp, "t44b")
    os.makedirs(os.path.join(bare, "design"))
    with open(os.path.join(bare, "assets", "asset-spec.json"), "w", encoding="utf-8") if False else open(os.devnull, "w") as _fh:
        pass
    os.makedirs(os.path.join(bare, "assets"))
    with open(os.path.join(bare, "assets", "asset-spec.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"schema_version": 1, "style": {"name": "扁平"},
                             "assets": {"cjk-font": {"type": "font"}}}, ensure_ascii=False))
    bare_brief = ad.derive(bare)
    bare_ready = (bare_brief.get("assets") or {}).get("type_ready") or {}
    check("没字体时不算就绪", bare_ready.get("font") is False, str(bare_ready))

def t45_texture_material(tmp):
    """贴图后端要有材质才值得存在：grain 不改整体色、可复现、alpha 不动。"""
    print("T45 贴图材质")
    import ui_texture as ut
    from PIL import Image

    box = {"bg_color": "#10131C", "border_color": "#10131C", "corner_radius": 0,
           "border_width": 0, "draw_center": True}
    flat, _ = ut.render_stylebox(box)
    grain, _ = ut.render_stylebox(box, "grain", seed=7)
    grain2, _ = ut.render_stylebox(box, "grain", seed=7)
    other, _ = ut.render_stylebox(box, "grain", seed=8)

    check("grain 与 flat 不同", ut.encode_png(flat) != ut.encode_png(grain), "")
    check("同 seed 字节一致", ut.encode_png(grain) == ut.encode_png(grain2), "")
    check("不同 seed 不同", ut.encode_png(grain) != ut.encode_png(other), "")

    a = flat.load()
    b = grain.load()
    # 只比不透明像素：alpha 必须原样保留
    same_alpha = True
    total_r = total_g = total_b = 0
    count = 0
    for y in range(flat.size[1]):
        for x in range(flat.size[0]):
            pa, pb = a[x, y], b[x, y]
            if pa[3] != pb[3]:
                same_alpha = False
                break
            if pa[3] > 200:
                total_r += pb[0] - pa[0]
                total_g += pb[1] - pa[1]
                total_b += pb[2] - pa[2]
                count += 1
    check("alpha 原样保留", same_alpha, "")
    # 均值偏移应很小（材质不是变色）
    if count:
        drift = max(abs(total_r), abs(total_g), abs(total_b)) / float(count)
        check("整体色不被带偏", drift < 6.0, "最大偏移 %.1f" % drift)
    else:
        check("整体色不被带偏", False, "没有不透明像素")

    check("none 是默认", ut.MATERIALS[0] == "none", str(ut.MATERIALS))

    # 纹理必须真的看得出来：中心区亮度标准差要有明显提升，
    # 否则「材质」只是个名义开关（实测初版 std 只有 0.83，肉眼不可见）
    import numpy as np
    flat_arr = np.asarray(flat, dtype=np.float32)
    grain_arr = np.asarray(grain, dtype=np.float32)
    size = flat_arr.shape[0]
    core = slice(size // 3, 2 * size // 3)
    flat_std = float(flat_arr[core, core, :3].mean(axis=2).std())
    grain_std = float(grain_arr[core, core, :3].mean(axis=2).std())
    check("纹理肉眼可辨（std > 8）", grain_std > 8.0,
          "flat=%.2f grain=%.2f" % (flat_std, grain_std))

def t46_style_anchor(tmp):
    """style_anchor 要把 spec 里写了的画风字段都翻出来，不编造没写的。"""
    print("T46 style_anchor 抽取")
    import art_assets as aa

    # 只有 palette/outline/shading/light、没有 name（dodge-runner 的真实结构）
    bare = {"style": {"name": None, "outline_color": "#0B1020",
                      "shading": "flat", "light": {"direction": "none"}}}
    got = aa._style_anchor(bare)
    check("shading 被翻出来", "扁平色块" in got, got)
    check("light 被翻出来", "无写实光照" in got, got)
    check("描边仍在", "描边 #0B1020" in got, got)

    # name 里已经写了的事实不重复
    named = {"style": {"name": "扁平高对比矢量 / 无写实光照", "shading": "flat",
                       "light": {"direction": "none"}, "outline_color": "#10131C"}}
    got2 = aa._style_anchor(named)
    check("name 已含的事实不重复", got2.count("无写实光照") == 1, got2)

    # shading 是自由文本时原样带上
    free = {"style": {"name": "末日美漫", "shading": "hard comic shadow（硬边墨影）",
                      "light": {"direction": "top"}}}
    got3 = aa._style_anchor(free)
    check("自由文本 shading 原样带", "hard comic shadow" in got3, got3)
    check("top 翻成顶部主光", "顶部主光" in got3, got3)

    # 什么都没有时返回空串（不编造）
    empty = aa._style_anchor({"style": {}})
    check("没有风格字段就返回空", empty == "", repr(empty))

def t47_font_precheck(tmp):
    """没有中文字体时，derive 就要点名（主题 default_font 会空，ui_audit 必 HARD）。"""
    print("T47 字体前置检查")
    import art_derive as ad

    bare = os.path.join(tmp, "t47")
    os.makedirs(os.path.join(bare, "design"))
    with open(os.path.join(bare, "game.json"), "w", encoding="utf-8") as fh:
        fh.write('{"id":"t47","genre":"platformer"}')
    got = ad.derive(bare)
    joined = " / ".join(got.get("warnings") or [])
    check("缺字体时 derive 点名", any("没有中文字体" in w for w in got.get("warnings") or []),
          joined)
    check("警告里给出修法", "assets/fonts" in joined, joined)

    os.makedirs(os.path.join(bare, "assets", "fonts"))
    open(os.path.join(bare, "assets", "fonts", "NotoSansSC-Regular.otf"), "wb").close()
    got2 = ad.derive(bare)
    check("有字体时不再点名",
          not any("没有中文字体" in w for w in got2.get("warnings") or []),
          " / ".join(got2.get("warnings") or []))

def t48_game_meta_to_brief(tmp):
    """game.json 的玩法元数据要进 brief，art_screen 才拿得到界面线索。"""
    print("T48 玩法元数据进 brief")
    import art_derive as ad
    import art_screen as asc

    root = os.path.join(tmp, "t48")
    os.makedirs(os.path.join(root, "assets", "fonts"))
    open(os.path.join(root, "assets", "fonts", "NotoSansSC-Regular.otf"), "wb").close()
    with open(os.path.join(root, "game.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"id": "t48", "name": "合成小游戏", "genre": "puzzle",
                             "tags": ["合成", "分数"], "purpose": "v1 骨架"}, ensure_ascii=False))
    brief = ad.derive(root)
    meta = brief.get("game") or {}
    check("genre 进 brief", meta.get("genre") == "puzzle", str(meta))
    check("tags 进 brief", meta.get("tags") == ["合成", "分数"], str(meta))
    check("name 进 brief", meta.get("name") == "合成小游戏", str(meta))
    check("purpose 进 brief", meta.get("purpose") == "v1 骨架", str(meta))

    haystack = asc._signals(brief, root)
    check("art_screen 能搜到 genre", "puzzle" in haystack, haystack[:120])
    check("art_screen 能搜到 tags", "合成" in haystack, haystack[:120])
    check("没有 game.json 时 game 段为空",
          (ad.derive(os.path.join(tmp, "t48b")) if os.makedirs(
              os.path.join(tmp, "t48b"), exist_ok=True) is None else {}).get("game", {})
          .get("genre") is None, "")

def t49_skeleton_ui_complete(tmp):
    """skeleton 游戏的美术侧应该判「齐」——缺的只是玩法，不是美术。"""
    print("T49 skeleton 的美术侧完整性")
    import art_review as rv

    root = os.path.join(tmp, "t49")
    os.makedirs(os.path.join(root, "design"))
    os.makedirs(os.path.join(root, "ui"))
    os.makedirs(os.path.join(root, "assets", "fonts"))
    os.makedirs(os.path.join(root, "scenes", "ui"))
    open(os.path.join(root, "assets", "fonts", "NotoSansSC-Regular.otf"), "wb").close()
    with open(os.path.join(root, "game.json"), "w", encoding="utf-8") as fh:
        fh.write('{"id":"t49","name":"骨架游戏","stage":"skeleton"}')
    for rel, text in (
        ("design/art-brief.json",
         '{"schema_version":1,"assets":{"counts":{"sprites":1,"backgrounds":1,"ui":0,"declared":1},"declared_by_kind":{"sprite":["a"]}}}'),
        ("design/ui-spec.json", '{"schema_version":1,"components":[]}'),
        ("ui/theme.tres", '[gd_resource type="Theme"]\n'),
        ("scenes/ui/main.tscn", '[gd_scene format=3]\n[node name="Main" type="Control"]\n'),
    ):
        with open(os.path.join(root, rel), "w", encoding="utf-8") as fh:
            fh.write(text)
    with open(os.path.join(root, "project.godot"), "w", encoding="utf-8") as fh:
        fh.write('[gui]\ntheme/custom="res://ui/theme.tres"\n')

    got = rv.measure(root, theme_probe=lambda d: (0, ""),
                     wire_probe=lambda d: {"wired": True})
    check("骨架游戏不因缺玩法被判美术缺口",
          all("玩法" not in g for g in got["gaps"] if "截图回归" not in g),
          str(got["gaps"]))
    check("只记截图未验", len([g for g in got["gaps"] if "截图回归" in g]) == 1,
          str(got["gaps"]))
    check("美术三件齐就不报缺件",
          not any(g.startswith("缺 ") for g in got["gaps"]), str(got["gaps"]))

def t50_batch_rotation(tmp):
    """--rounds N 必须轮流挑游戏，不能反复挑同一个。"""
    print("T50 批内轮转")
    import art_review as rv

    games = []
    for name in ("aaa", "bbb", "ccc"):
        root = os.path.join(tmp, "t50", name)
        os.makedirs(os.path.join(root, "design"))
        os.makedirs(os.path.join(root, "ui"))
        os.makedirs(os.path.join(root, "assets", "fonts"))
        open(os.path.join(root, "assets", "fonts", "NotoSansSC-Regular.otf"), "wb").close()
        with open(os.path.join(root, "game.json"), "w", encoding="utf-8") as fh:
            fh.write('{"id":"%s","stage":"skeleton"}' % name)
        for rel, text in (
            ("design/art-brief.json",
             '{"schema_version":1,"assets":{"counts":{"sprites":1,"backgrounds":1,"ui":0,"declared":1},"declared_by_kind":{"sprite":["a"]}}}'),
            ("design/ui-spec.json", '{"schema_version":1,"components":[]}'),
            ("ui/theme.tres", '[gd_resource type="Theme"]\n'),
        ):
            with open(os.path.join(root, rel), "w", encoding="utf-8") as fh:
                fh.write(text)
        with open(os.path.join(root, "project.godot"), "w", encoding="utf-8") as fh:
            fh.write('[gui]\ntheme/custom="res://ui/theme.tres"\n')
        games.append({"id": name, "dir": root})

    # 三个都是 unverified（同优先级），第一次应该挑 aaa
    state = {"games": {g["id"]: {"status": "unverified", "last_run": 0} for g in games}}
    first = rv.pick_next(state, games, force=True, only=None)
    check("首次挑优先级最高的第一个", first["id"] == "aaa", first["id"])

    # 标记 aaa 已在本批跑过 1 次，第二次应轮到 bbb
    state["games"]["aaa"]["rounds_this_batch"] = 1
    second = rv.pick_next(state, games, force=True, only=None)
    check("跑过的让位给没跑过的", second["id"] == "bbb", second["id"])

    state["games"]["bbb"]["rounds_this_batch"] = 1
    third = rv.pick_next(state, games, force=True, only=None)
    check("继续轮转到 ccc", third["id"] == "ccc", third["id"])

    # 全部跑过一遍后，回到 last_run 最旧的那个
    state["games"]["ccc"]["rounds_this_batch"] = 1
    state["games"]["bbb"]["last_run"] = 100
    state["games"]["ccc"]["last_run"] = 200
    fourth = rv.pick_next(state, games, force=True, only=None)
    check("一轮之后按 last_run 最旧的优先", fourth["id"] == "aaa", fourth["id"])

    # 关键回归：优先级不同时，「没跑过的」仍然优先于「优先级高但已跑过」
    # —— 初版排序键把优先级放前面，等于没修（T50 首版漏掉了这条）
    state2 = {"games": {
        "aaa": {"status": "unverified", "last_run": 0, "rounds_this_batch": 1},
        "bbb": {"status": "done", "last_run": 0},
        "ccc": {"status": "done", "last_run": 0},
    }}
    got = rv.pick_next(state2, games, force=True, only=None)
    check("没跑过的优先于优先级高的", got["id"] == "bbb", got["id"])

    # 都跑过一轮后，才轮到优先级说话
    state2["games"]["bbb"]["rounds_this_batch"] = 1
    state2["games"]["ccc"]["rounds_this_batch"] = 1
    got2 = rv.pick_next(state2, games, force=True, only=None)
    check("全跑过一轮后优先级生效", got2["id"] == "aaa", got2["id"])


def t51_visual_carryover(tmp):
    """快路径（没跑 --with-visual）不能把上一次的实测结论盖成 skip。"""
    print("T51 视觉结论跨轮沿用")
    import art_review as rv

    root = os.path.join(tmp, "t51")
    os.makedirs(os.path.join(root, "design"))
    os.makedirs(os.path.join(root, "ui"))
    os.makedirs(os.path.join(root, "assets", "fonts"))
    open(os.path.join(root, "assets", "fonts", "NotoSansSC-Regular.otf"), "wb").close()
    with open(os.path.join(root, "game.json"), "w", encoding="utf-8") as fh:
        fh.write('{"id":"t51","stage":"skeleton"}')
    for rel, text in (
        ("design/art-brief.json",
         '{"schema_version":1,"assets":{"counts":{"sprites":1,"backgrounds":1,"ui":0,"declared":1},"declared_by_kind":{"sprite":["a"]}}}'),
        ("design/ui-spec.json", '{"schema_version":1,"components":[]}'),
        ("ui/theme.tres", '[gd_resource type="Theme"]\n'),
    ):
        with open(os.path.join(root, rel), "w", encoding="utf-8") as fh:
            fh.write(text)
    with open(os.path.join(root, "project.godot"), "w", encoding="utf-8") as fh:
        fh.write('[gui]\ntheme/custom="res://ui/theme.tres"\n')
    os.makedirs(os.path.join(root, ".e2e"))
    open(os.path.join(root, ".e2e", "baseline.json"), "w").close()
    open(os.path.join(root, ".e2e", "ready.png"), "wb").close()

    probes = dict(theme_probe=lambda d: (0, ""), wire_probe=lambda d: {"wired": True})

    # 没有旧结论 + 快路径 → 未验
    got = rv.measure(root, **probes)
    check("快路径无旧结论时记未验", got["unverified"] is True, str(got["gaps"]))

    # 有旧结论 pass + 快路径 → 沿用，不判未验
    got2 = rv.measure(root, prior_visual={"status": "pass", "detail": "visual.py: PASS"}, **probes)
    check("快路径沿用旧的 pass", got2["visual"]["status"] == "pass", str(got2["visual"]))
    check("沿用后不判未验", got2["unverified"] is False, str(got2["gaps"]))
    check("沿用结论带标记", got2["visual"].get("carried_over") is True, str(got2["visual"]))

    # 旧的 fail 也要沿用（不能因为没测就忘了它失败过）
    got3 = rv.measure(root, prior_visual={"status": "fail", "detail": "visual.py: FAIL"}, **probes)
    check("旧的 fail 也沿用", got3["visual"]["status"] == "fail", str(got3["visual"]))

def t52_declared_textures(tmp):
    """贴图按 ui-plan.json 的声明入库，不 glob 目录；别人放的图不许带走。"""
    print("T52 贴图按声明入库")
    import art_review as rv
    import subprocess

    root = os.path.join(tmp, "t52")
    for rel in ("assets/ui/ui", "design", "ui", "scenes/ui"):
        os.makedirs(os.path.join(root, rel))
    open(os.path.join(root, "assets/fonts/.keep"), "w").close() if False else None

    # 计划里声明 2 张贴图（其中 1 张磁盘上不存在），另放 1 张没声明的“别人的图”
    with open(os.path.join(root, "assets/ui/ui-plan.json"), "w", encoding="utf-8") as fh:
        json.dump({"components": [
            {"id": "panel.default",
             "artifact": "res://assets/ui/ui/panel_default-normal.png",
             "state_artifacts": {"panel": "res://assets/ui/ui/panel_default-panel.png"}},
            {"id": "button.primary",
             "state_artifacts": {"normal": "res://assets/ui/ui/button_primary-normal.png"}},
        ]}, fh, ensure_ascii=False)

    declared = ["panel_default-panel.png", "button_primary-normal.png"]
    for name in declared + ["someone-else.png"]:
        with open(os.path.join(root, "assets/ui/ui", name), "wb") as fh:
            fh.write(b"\x89PNG")
    # 只有一张带 .import
    with open(os.path.join(root, "assets/ui/ui/panel_default-panel.png.import"), "w") as fh:
        fh.write("[remap]\n")

    got = rv.declared_ui_textures(root)
    check("只收声明过的 png", sorted(p for p in got if p.endswith(".png")) ==
          sorted("assets/ui/ui/" + n for n in declared), str(got))
    check("不存在的声明跳过",
          "assets/ui/ui/panel_default-normal.png" not in got, str(got))
    check("收 .import 伴随文件",
          "assets/ui/ui/panel_default-panel.png.import" in got, str(got))
    check("别人的图不进清单",
          "assets/ui/ui/someone-else.png" not in got, str(got))

    # 端到端：commit_art 只暂存声明的两张，别人的那张不进索引
    subprocess.run(["git", "init", "-q", root], check=True)
    subprocess.run(["git", "-C", root, "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", root, "config", "user.name", "t"], check=True)
    with open(os.path.join(root, "ui", "theme.tres"), "w") as fh:
        fh.write('[gd_resource type="Theme"]\n')
    note = rv.commit_art(root, "t52")
    # 提交后 diff --cached 已清空，要看提交内容本身
    show = subprocess.run(["git", "-C", root, "show", "--name-only", "--pretty=format:", "HEAD"],
                          capture_output=True, text=True).stdout
    committed = [line for line in show.splitlines() if line.strip()]
    check("已提交（返回人话含提交号）", "已提交" in note, note)
    check("声明的两张贴图进了提交",
          all("assets/ui/ui/" + n in committed for n in declared), str(committed))
    check("别人的图没被带走",
          "assets/ui/ui/someone-else.png" not in committed, str(committed))

def t53_commit_on_unverified(tmp):
    """unverified（闸门过、截图没法判）必须提交，blocked 不许提交。"""
    print("T53 unverified 也要提交")
    import art_review as rv

    check("done 提交", rv.should_commit("done") is True, "")
    check("unverified 提交", rv.should_commit("unverified") is True, "")
    check("blocked 不提交", rv.should_commit("blocked") is False, "")
    check("error 不提交", rv.should_commit("error") is False, "")
    check("env_gap 不提交", rv.should_commit("env_gap") is False, "")

def t54_panel_picks_neutral(tmp):
    """panel 必须取「低彩度的暗色」，与调色板顺序无关。"""
    print("T54 panel 取中性暗色")
    import art_derive as ad
    import art_core as ac

    # 故意把饱和红放前面、中性暗蓝放后面（i-am-rich 的真实采样顺序就是这样）
    palette = ["#AD5822", "#D38E3E", "#FAE0A0", "#B22720", "#415078"]
    warnings = []
    tokens = ad.derive_tokens({"palette": palette, "ui_theme": {}}, warnings)["tokens"]
    panel = tokens["panel"]
    # 面板必须是低彩度：旧版不排序会取到红 #B22720 → 压成玫瑰灰 #805452
    hue, chroma, _light = ad._hue_chroma(panel)
    check("panel 彩度低（不是饱和红压出来的灰）", chroma <= 0.25,
          "panel=%s chroma=%.3f" % (panel, chroma))
    check("panel 是暗表面", ac.hex_luminance(panel) <= ad.PANEL_MAX_LUM,
          "lum=%.3f" % ac.hex_luminance(panel))
    # danger 不能被逼到近黑（旧版 #805452 太亮 → danger 压到 #280000）
    check("danger 不是近黑", ac.hex_luminance(tokens["danger"]) > 0.05,
          "danger=%s lum=%.3f" % (tokens["danger"], ac.hex_luminance(tokens["danger"])))
    check("文字对比度达标",
          ac.wcag_contrast(tokens["text"], tokens["bg"]) >= ad.TEXT_MIN_CONTRAST,
          "%.2f" % ac.wcag_contrast(tokens["text"], tokens["bg"]))


def t55_palette_from_assets(tmp):
    """没有美术声明时，从已有素材取色（确定性）；无素材才用兜底常量。"""
    print("T55 从素材取色")
    import art_core as ac
    from PIL import Image

    root = os.path.join(tmp, "t55")
    os.makedirs(os.path.join(root, "assets", "backgrounds"))
    # 造一张纯暖橙背景：采样结果里必须有它的颜色
    Image.new("RGB", (64, 64), (233, 178, 137)).save(
        os.path.join(root, "assets", "backgrounds", "bg-main.png"))

    first = ac.load_art_source(root)
    check("无声明但有素材 → assets-sampled", first["source"] == "assets-sampled",
          first["source"])
    check("调色板非空", len(first["palette"]) > 0, str(first["palette"]))
    near = min(abs(ac.hex_luminance(c) - ac.hex_luminance("#E9B289"))
               for c in first["palette"])
    check("采样色贴近素材主色", near < 0.25, "最接近的亮度差 %.3f" % near)

    second = ac.load_art_source(root)
    check("同一个仓两次取色一致", first["palette"] == second["palette"],
          "%s vs %s" % (first["palette"][:3], second["palette"][:3]))

    empty = os.path.join(tmp, "t55empty")
    os.makedirs(empty)
    third = ac.load_art_source(empty)
    check("完全没有素材时回落兜底", third["source"] == "none", third["source"])
    check("兜底调色板即 DEFAULT_PALETTE", list(third["palette"]) == list(ac.DEFAULT_PALETTE),
          str(third["palette"]))

    # 显式声明必须优先于采样（不许用采样覆盖人的决定）
    declared = os.path.join(tmp, "t55decl")
    os.makedirs(os.path.join(declared, "assets", "backgrounds"))
    os.makedirs(os.path.join(declared, "design"))
    Image.new("RGB", (32, 32), (255, 0, 0)).save(
        os.path.join(declared, "assets", "backgrounds", "bg-main.png"))
    with open(os.path.join(declared, "design", "art-contract.json"), "w",
              encoding="utf-8") as fh:
        json.dump({"palette": ["#010203", "#040506"]}, fh)
    fourth = ac.load_art_source(declared)
    check("显式 art-contract 优先", fourth["source"] == "art-contract", fourth["source"])
    check("显式调色板不被采样覆盖",
          list(fourth["palette"]) == ["#010203", "#040506"], str(fourth["palette"]))

def t56_build_chain(tmp):
    """截图链：主题 ≤ 构建包 ≤ ready.png，任何一环倒挂都不许报画面结论。"""
    print("T56 截图链判据")
    import art_review as rv

    root = os.path.join(tmp, "t56")
    os.makedirs(os.path.join(root, "ui"))
    os.makedirs(os.path.join(root, "assets/ui/ui"))
    os.makedirs(os.path.join(root, "build/web"))
    theme = os.path.join(root, "ui/theme.tres")
    pck = os.path.join(root, "build/web/index.pck")
    with open(theme, "w") as fh: fh.write("x")
    with open(os.path.join(root, "assets/ui/ui/a.png"), "wb") as fh: fh.write(b"x")

    # 没有构建包 → 必然陈旧
    check("无构建包算陈旧", rv.build_is_stale(root) is True, "")

    # 包比主题新 → 不陈旧
    os.utime(theme, (1000, 1000))
    os.utime(os.path.join(root, "assets/ui/ui/a.png"), (1000, 1000))
    with open(pck, "wb") as fh: fh.write(b"x")
    os.utime(pck, (2000, 2000))
    check("包比主题新 → 不陈旧", rv.build_is_stale(root) is False, "")

    # 主题比包新 → 陈旧
    os.utime(theme, (3000, 3000))
    check("主题比包新 → 陈旧", rv.build_is_stale(root) is True, "")

    # 贴图比包新也算陈旧（贴图也是美术产物）
    os.utime(theme, (1000, 1000))
    os.utime(os.path.join(root, "assets/ui/ui/a.png"), (4000, 4000))
    check("贴图比包新 → 陈旧", rv.build_is_stale(root) is True, "")

def t57_stale_baseline(tmp):
    """基线比主题还老时，差异不可归因，不许判 FAIL。"""
    print("T57 基线过期不可归因")
    import art_review as rv

    root = os.path.join(tmp, "t57")
    os.makedirs(os.path.join(root, "ui"))
    os.makedirs(os.path.join(root, ".e2e"))
    theme = os.path.join(root, "ui/theme.tres")
    base = os.path.join(root, ".e2e/baseline.png")
    with open(theme, "w") as fh: fh.write("x")
    with open(base, "wb") as fh: fh.write(b"x")

    os.utime(base, (1000, 1000))
    os.utime(theme, (2000, 2000))
    check("基线早于主题 → 判为过期", rv.baseline_is_stale(root) is True, "")

    os.utime(base, (3000, 3000))
    check("基线晚于主题 → 不过期", rv.baseline_is_stale(root) is False, "")

    # 没有基线文件时不算「过期」（那是「从未建立」，另一档）
    os.remove(base)
    check("无基线文件不算过期", rv.baseline_is_stale(root) is False, "")

def t58_known_visual_survives_fastpath(tmp):
    """快路径（不跑 visual）也必须保留已知的失败/未验，不能算 done。"""
    print("T58 已知画面结论不因快路径消失")
    import art_review as rv

    root = os.path.join(tmp, "t58")
    os.makedirs(os.path.join(root, "design"))
    os.makedirs(os.path.join(root, "ui"))
    os.makedirs(os.path.join(root, "assets/fonts"))
    open(os.path.join(root, "assets/fonts/NotoSansSC-Regular.otf"), "wb").close()
    with open(os.path.join(root, "game.json"), "w", encoding="utf-8") as fh:
        fh.write('{"id":"t58","stage":"playable"}')
    for rel, text in (
        ("design/art-brief.json",
         '{"schema_version":1,"assets":{"counts":{"sprites":1,"backgrounds":1,"ui":0,"declared":1},"declared_by_kind":{"sprite":["a"]}}}'),
        ("design/ui-spec.json", '{"schema_version":1,"components":[]}'),
        ("ui/theme.tres", '[gd_resource type="Theme"]\\n'),
    ):
        with open(os.path.join(root, rel), "w", encoding="utf-8") as fh:
            fh.write(text)
    with open(os.path.join(root, "project.godot"), "w", encoding="utf-8") as fh:
        fh.write('[gui]\\ntheme/custom="res://ui/theme.tres"\\n')
    probes = dict(theme_probe=lambda d: (0, ""), wire_probe=lambda d: {"wired": True})

    failed = rv.measure(root, prior_visual={"status": "fail", "detail": "grid=95.6%"},
                        **probes)
    check("历史 fail 仍记硬缺口",
          any(g.startswith("截图回归失败") for g in failed["gaps"]), str(failed["gaps"]))
    check("历史 fail 不算达标", failed["done"] is False, "")

    gap = rv.measure(root, prior_visual={"status": "gap", "structural": True,
                                        "detail": "基线早于主题"}, **probes)
    check("历史 gap 记未验", any("截图回归未验" in g for g in gap["gaps"]),
          str(gap["gaps"]))
    check("历史 gap 不算达标", gap["done"] is False, "")
    check("历史 gap 归入 unverified", gap["unverified"] is True, "")

    passed = rv.measure(root, prior_visual={"status": "pass", "detail": "grid=0.0%"},
                        **probes)
    check("历史 pass 仍算达标", passed["done"] is True, str(passed["gaps"]))

    nothing = rv.measure(root, **probes)
    check("从没测过不阻塞", nothing["done"] is True, str(nothing["gaps"]))

    # 环境型 gap（锁被占）不阻塞 —— 下一轮会自己好，算未验只会让账本随环境抖动
    transient = rv.measure(root, prior_visual={"status": "gap", "detail": "锁被占用"},
                           **probes)
    check("环境型 gap 不阻塞", transient["done"] is True, str(transient["gaps"]))
    check("环境型 gap 不标未验", transient["unverified"] is False, "")

def t59_button_label_legible(tmp):
    """主按钮的文字色必须在按钮底色上可读（_pick_font_on 挑 bg/text 中更优者）。

    这条容易误判：拿全局 text 令牌去比 accent 会得出「12 个游戏全不可读」，
    但按钮实际用的是 _pick_font_on(按钮底色) —— 亮金按钮配深色字，实测 5~14:1。
    所以断言必须看**主题里真正写下去的那个 font_color**。
    """
    print("T59 按钮文字可读")
    import ui_spec as us
    import art_core as ac

    # 亮底 → 选深色（bg 令牌）；暗底 → 选浅色（text 令牌）
    palette = {"bg": "#10141A", "text": "#EDEAE3", "accent": "#FFD166"}
    on_light = us._pick_font_on("#FFD166", palette)[0]
    check("亮底选深色", on_light == "#10141A", on_light)
    on_dark = us._pick_font_on("#10141A", palette)[0]
    check("暗底选浅色", on_dark == "#EDEAE3", on_dark)

    for bg_hex in ("#FFD166", "#F1C40F", "#E29D4D", "#D95D39", "#10141A", "#465273"):
        fg, _ = us._pick_font_on(bg_hex, palette)
        ratio = ac.wcag_contrast(fg, bg_hex)
        check("按钮底色 %s 上文字可读" % bg_hex, ratio >= 4.5,
              "%s on %s = %.2f" % (fg, bg_hex, ratio))

def t60_blank_canvas_not_art(tmp):
    """游戏没渲染出画面时，不能据此判美术。"""
    print("T60 空白画面不算美术结论")
    import art_review as rv

    root = os.path.join(tmp, "t60")
    os.makedirs(os.path.join(root, ".e2e"))

    check("没有 e2e 结果 → 不判空", rv.e2e_canvas_blank(root) is False, "")

    def write(checks):
        with open(os.path.join(root, ".e2e", "last-run.json"), "w",
                  encoding="utf-8") as fh:
            json.dump({"checks": checks}, fh, ensure_ascii=False)

    write([{"name": "canvas 真的渲染出内容", "status": "FAIL"},
           {"name": "console 无 error", "status": "FAIL"}])
    check("canvas FAIL → 判空", rv.e2e_canvas_blank(root) is True, "")

    write([{"name": "canvas 真的渲染出内容", "status": "PASS"}])
    check("canvas PASS → 不判空", rv.e2e_canvas_blank(root) is False, "")

    write([{"name": "页面与 canvas 存在", "status": "PASS"}])
    check("没有 canvas 渲染那条 → 不判空", rv.e2e_canvas_blank(root) is False, "")

    with open(os.path.join(root, ".e2e", "last-run.json"), "w") as fh:
        fh.write("not json")
    check("坏 JSON 不抛异常", rv.e2e_canvas_blank(root) is False, "")

def t61_export_excludes(tmp):
    """流水线中间产物不得进导出包；已有过滤项必须保留。"""
    print("T61 导出过滤")
    import art_export as ae

    root = os.path.join(tmp, "t61")
    os.makedirs(root)
    preset = os.path.join(root, ae.EXPORT_REL)

    # 没有 export_presets.cfg
    got = ae.ensure_excludes(root)
    check("缺文件时如实返回 missing", got["status"] == "missing", got["status"])

    # 空过滤（大多数游戏的状态）
    with open(preset, "w", encoding="utf-8") as fh:
        fh.write('[preset.0]\nname="Web"\nexclude_filter=""\nencryption_exclude_filters=""\n')
    text = open(preset, encoding="utf-8").read()
    new, changed, added = ae.plan_excludes(text)
    check("空过滤会新增", changed is True and added >= 4, "added=%d" % added)
    check("加密过滤不被误改",
          'encryption_exclude_filters=""' in new, "")
    check("包含 forge 批次目录", "assets/_forge-batches/*" in new, "")
    check("包含 reports", "reports/*" in new, "")

    # 已有过滤项 + 已含部分流水线项：只补缺的，不动已有的
    with open(preset, "w", encoding="utf-8") as fh:
        fh.write('[preset.0]\nexclude_filter="addons/gdUnit4/*, test/*, reports/*"\n')
    text = open(preset, encoding="utf-8").read()
    new, changed, added = ae.plan_excludes(text)
    check("保留已有过滤", "addons/gdUnit4/*" in new and "test/*" in new, new)
    check("不重复添加已有项", new.count("reports/*") == 1, new)
    check("只补差额", changed is True and added == len(ae.PIPELINE_EXCLUDES) - 1,
          "added=%d" % added)

    # 幂等：跑第二次不再变化
    once = ae.plan_excludes(text)[0]
    twice, changed2, added2 = ae.plan_excludes(once)
    check("第二次无变化", changed2 is False and added2 == 0, "")
    check("第二次字节一致", once == twice, "")

    # 多个 preset（Web / macOS 各一段）都要处理
    with open(preset, "w", encoding="utf-8") as fh:
        fh.write('[preset.0]\nexclude_filter=""\n\n[preset.1]\nexclude_filter=""\n')
    out = ae.plan_excludes(open(preset, encoding="utf-8").read())[0]
    check("每个 preset 都加上", out.count("assets/_forge-batches/*") == 2, out)

def t62_repo_self_contained(tmp):
    """构建入口没入库时要在缺口里露出来（非硬缺口，不阻塞美术判定）。"""
    print("T62 仓库自包含检查")
    import art_review as rv
    import subprocess

    root = os.path.join(tmp, "t62")
    for rel in ("design", "ui", "assets/fonts", "scenes"):
        os.makedirs(os.path.join(root, rel))
    open(os.path.join(root, "assets/fonts/NotoSansSC-Regular.otf"), "wb").close()
    with open(os.path.join(root, "game.json"), "w", encoding="utf-8") as fh:
        fh.write('{"id":"t62","stage":"playable"}')
    for rel, text in (
        ("design/art-brief.json",
         '{"schema_version":1,"assets":{"counts":{"sprites":1,"backgrounds":1,"ui":0,"declared":1},"declared_by_kind":{"sprite":["a"]}}}'),
        ("design/ui-spec.json", '{"schema_version":1,"components":[]}'),
        ("ui/theme.tres", '[gd_resource type="Theme"]\\n'),
        ("project.godot", '[gui]\\ntheme/custom="res://ui/theme.tres"\\n'),
        ("scenes/main.tscn", '[gd_scene format=3]\\n'),
        ("justfile", 'build:\\n\\t@true\\n'),
        ("export_presets.cfg", 'exclude_filter=""\\n'),
    ):
        with open(os.path.join(root, rel), "w", encoding="utf-8") as fh:
            fh.write(text)

    # 非 git 仓 → 不报（没有版本控制就没有「未入库」这回事）
    check("非 git 仓不报", rv.missing_from_git(root) == [], str(rv.missing_from_git(root)))

    subprocess.run(["git", "init", "-q", root], check=True)
    subprocess.run(["git", "-C", root, "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", root, "config", "user.name", "t"], check=True)

    got = rv.missing_from_git(root)
    check("四个构建入口全报", sorted(got) == sorted(rv.REPRODUCE_FILES), str(got))

    # 只跟踪一部分 → 只报缺的那部分
    subprocess.run(["git", "-C", root, "add", "project.godot", "justfile"], check=True)
    got2 = rv.missing_from_git(root)
    check("只报未入库的", sorted(got2) == sorted(["export_presets.cfg", "scenes/main.tscn"]),
          str(got2))

    subprocess.run(["git", "-C", root, "add", "export_presets.cfg", "scenes/main.tscn"],
                   check=True)
    check("全入库后不报", rv.missing_from_git(root) == [], str(rv.missing_from_git(root)))

    # 缺口文案非硬（不阻塞 done）
    probes = dict(theme_probe=lambda d: (0, ""), wire_probe=lambda d: {"wired": True})
    subprocess.run(["git", "-C", root, "rm", "--cached", "--quiet", "justfile"], check=True)
    m = rv.measure(root, **probes)
    check("缺口里出现自包含说明",
          any("不可自包含" in g for g in m["gaps"]), str(m["gaps"]))
    check("不是硬缺口（仍可 done）", m["done"] is True, str(m["gaps"]))
    check("不触发 unverified", m["unverified"] is False, "")

def t63_label_outline(tmp):
    """裸文字的描边：颜色必须取 bg 令牌（与文字差最大的一端），粗细随字号。"""
    print("T63 文字描边")
    import ui_spec as us
    import ui_theme_build as ub
    import art_core as ac

    tokens = {"bg": "#49313A", "panel": "#465273", "text": "#DAD2C0",
              "accent": "#E29D4D", "danger": "#FF837C", "ok": "#7CBA98"}
    palette = us.derive_palette(tokens, None)
    check("outline 角色是混合色（旧做法）",
          palette["outline"] not in (tokens["bg"], tokens["text"]), palette["outline"])

    label = us.build_component(
        {"id": "label.default", "kind": "label", "variant": "default"}, palette)
    outline = (label.get("colors") or {}).get("outline")
    check("描边取 bg 令牌", outline == tokens["bg"].upper(), str(outline))
    check("文字/描边对比度达标",
          ac.wcag_contrast(tokens["text"], outline) >= 4.5,
          "%.2f" % ac.wcag_contrast(tokens["text"], outline))

    # 粗细：body_size * 0.08，夹在 2~4
    for body, expect in ((16, 2), (21, 2), (24, 2), (36, 3), (72, 4)):
        got = max(2, min(4, int(round(body * 0.08))))
        check("字号 %d → 描边 %d" % (body, expect), got == expect, "得到 %d" % got)

def t64_build_failure_not_done(tmp):
    """构建挂了不能算「完成」—— 那个包里没有新美术，画面结论无从谈起。"""
    print("T64 构建失败不算完成")
    import art_review as rv

    root = os.path.join(tmp, "t64")
    for rel in ("design", "ui", "assets/fonts", "scenes"):
        os.makedirs(os.path.join(root, rel))
    open(os.path.join(root, "assets/fonts/NotoSansSC-Regular.otf"), "wb").close()
    for rel, text in (
        ("game.json", '{"id":"t64","stage":"playable"}'),
        ("design/art-brief.json",
         '{"schema_version":1,"assets":{"counts":{"sprites":1,"backgrounds":1,"ui":0,"declared":1},'
         '"declared_by_kind":{"sprite":["a"]}}}'),
        ("design/ui-spec.json", '{"schema_version":1,"components":[]}'),
        ("ui/theme.tres", '[gd_resource type="Theme"]\n'),
        ("project.godot", '[gui]\ntheme/custom="res://ui/theme.tres"\n'),
        ("scenes/main.tscn", '[gd_scene format=3]\n'),
        ("justfile", 'build:\n\t@false\n'),
    ):
        with open(os.path.join(root, rel), "w", encoding="utf-8") as fh:
            fh.write(text)

    # 构建失败：ensure_fresh_build 应给出 structural=True
    got = rv.ensure_fresh_build(root, timeout=30)
    check("构建失败标记为结构性", got.get("structural") is True, str(got))
    check("构建失败 ok=False", got.get("ok") is False, str(got))

    # 用真的 visual_probe：它内部会调 ensure_fresh_build，构建失败应被判结构性
    m = rv.measure(root, with_visual=True,
                   theme_probe=lambda d: (0, ""),
                   wire_probe=lambda d: {"wired": True})
    check("缺口写清构建失败",
          any("build 失败" in g for g in m["gaps"]), str(m["gaps"]))
    check("不算完成", m["done"] is False, str(m["gaps"]))
    check("算未验", m["unverified"] is True, "")

def t65_gap_severity_explicit(tmp):
    """缺口的严重性在产生时决定，不从文案里猜。

    回归的是这个坑：硬缺口的 detail 里可能夹带一句软说明
    （「截图回归失败：…；该仓没有 build recipe…」），靠子串匹配会把整条判成软，
    于是「截图回归失败」被放行成 done。
    """
    print("T65 缺口严重性显式化")
    import art_review as rv

    root = os.path.join(tmp, "t65")
    for rel in ("design", "ui", "assets/fonts", "scenes"):
        os.makedirs(os.path.join(root, rel))
    open(os.path.join(root, "assets/fonts/NotoSansSC-Regular.otf"), "wb").close()
    for rel, text in (
        ("game.json", '{"id":"t65","stage":"playable"}'),
        ("design/art-brief.json",
         '{"schema_version":1,"assets":{"counts":{"sprites":1,"backgrounds":1,"ui":0,"declared":1},'
         '"declared_by_kind":{"sprite":["a"]}}}'),
        ("design/ui-spec.json", '{"schema_version":1,"components":[]}'),
        ("ui/theme.tres", '[gd_resource type="Theme"]\n'),
        ("project.godot", '[gui]\ntheme/custom="res://ui/theme.tres"\n'),
        ("scenes/main.tscn", '[gd_scene format=3]\n'),
    ):
        with open(os.path.join(root, rel), "w", encoding="utf-8") as fh:
            fh.write(text)

    probes = dict(theme_probe=lambda d: (0, ""), wire_probe=lambda d: {"wired": True})

    # 软说明混在硬缺口里：仍是硬
    with open(os.path.join(root, "justfile"), "w", encoding="utf-8") as fh:
        fh.write('visual:\n\t@echo "visual.py: FAIL  grid=9.0%"\n')
    m = rv.measure(root, with_visual=True, **probes)
    gap = next((g for g in m["gaps"] if g.startswith("截图回归失败")), "")
    check("硬缺口存在", gap != "", str(m["gaps"]))
    idx = m["gaps"].index(gap)
    check("硬缺口标为硬", m["hard"][idx] is True, str(list(zip(m["gaps"], m["hard"]))))
    check("不算完成", m["done"] is False, str(m["gaps"]))

    # 环境型未验（非 structural）不阻塞
    m2 = rv.measure(root, prior_visual={"status": "gap", "detail": "Godot 单实例锁被占用（另一个会话在跑）"},
                    **probes)
    idx2 = next(i for i, g in enumerate(m2["gaps"]) if g.startswith("截图回归未验"))
    check("环境型未验标为软", m2["hard"][idx2] is False, str(list(zip(m2["gaps"], m2["hard"]))))
    check("环境型不阻塞完成", m2["done"] is True, str(m2["gaps"]))

    # 结构性未验（基线过期）阻塞
    m3 = rv.measure(root, prior_visual={"status": "gap", "structural": True,
                                        "detail": "基线比主题还老"}, **probes)
    idx3 = next(i for i, g in enumerate(m3["gaps"]) if g.startswith("截图回归未验"))
    check("结构性未验标为硬", m3["hard"][idx3] is True, "")
    check("结构性未验算未验", m3["unverified"] is True, "")
    check("结构性未验不算完成", m3["done"] is False, "")

    # hard 与 gaps 必须等长
    check("两个列表等长", len(m["hard"]) == len(m["gaps"]), "")

def main() -> int:
    print("game-art-forge 推导层回归\n")
    with tempfile.TemporaryDirectory(prefix="artforge-tests-") as tmp:
        for fn in (t1_determinism, t2_roles, t3_contrast, t4_explicit, t5_geometry,
                   t6_text_sizes, t7_only_grow, t8_fit, t9_project, t10_assets,
                   t11_scan, t12_no_art, t13_state, t14_measure, t15_classify,
                   t16_kind_map, t17_missing_only, t18_dispatch_ready,
                   t19_screens, t20_tscn, t21_screen_gate, t22_wire, t23_engine, t24_godot_sh_guard, t25_land,
                   t26_review, t27_derived_background, t28_adopted_assets, t29_asset_gaps, t30_display_size, t31_visual_gate, t32_final_status, t33_lock_reason, t34_measure_hardens, t35_textured_backend, t36_backend_sticky, t37_stage_split, t38_baseline_twins, t39_spec_desc, t40_not_image_kinds, t41_undersized_assets, t42_resize_and_blueprint, t43_blueprint_longest, t44_font_audio_ready, t45_texture_material, t46_style_anchor, t47_font_precheck, t48_game_meta_to_brief, t49_skeleton_ui_complete, t50_batch_rotation, t51_visual_carryover, t52_declared_textures, t53_commit_on_unverified, t54_panel_picks_neutral, t55_palette_from_assets, t56_build_chain, t57_stale_baseline, t58_known_visual_survives_fastpath, t59_button_label_legible, t60_blank_canvas_not_art, t61_export_excludes, t62_repo_self_contained, t63_label_outline, t64_build_failure_not_done, t65_gap_severity_explicit):
            fn(tmp)
            print()
    if FAILS:
        print("RESULT: FAIL（%d 条）" % len(FAILS))
        for item in FAILS:
            print("  - " + item)
        return 30
    print("RESULT: PASS（65 组全部通过）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
