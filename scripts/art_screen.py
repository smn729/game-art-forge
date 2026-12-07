#!/usr/bin/env python3
"""art_screen.py —— 界面结构：从 art-brief 推导 `design/ui-screens.json`，生成 `.tscn`。

为什么先出 JSON 再出 .tscn（而不是直接写场景）：
  · JSON 可读、可 diff、可人工改，能当**结构闸门**的输入；直接生成 .tscn 就没法在
    「生成了但结构不对」这一步拦住。
  · .tscn 是交付物，由 JSON 确定性生成，字节稳定（同一 JSON 必出同一文件）。

推导规则（有证据才建，不瞎铺）：
  main      恒定：标题 + 主按钮 + 次按钮（先「开始」，后「设置」）
  hud       命中 score/gold/coin/分数/金币 → 记分标签 + 血条
  pause     命中 pause/暂停 → 暂停面板 + 继续/退出
  gameover  命中 gameover/game over/失败/死亡/death/lose → 标题 + 重试

布局用 Godot 容器（CenterContainer / VBoxContainer / MarginContainer），
不是手算坐标——容器天生不会重叠，也就不需要在闸门里做重叠检测。

主题接线：节点写 `theme_type_variation = &"Ui<ComponentId>"`，
名字与 `ui_theme_build.pascal_id()` 同源，漏一个就静默回落基础类。

用法：
  python3 art_screen.py --game-dir .                 # 预览结构
  python3 art_screen.py --game-dir . --write         # 写 ui-screens.json + 生成 .tscn
  python3 art_screen.py --game-dir . --gate          # 结构闸门（需要 Godot 实载）
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

TOOLS = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(os.path.dirname(TOOLS), "vendor")
for _p in (TOOLS, VENDOR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import art_derive        # noqa: E402
import ui_theme_build    # noqa: E402  (pascal_id 单一真源)

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_HARD = 30
EXIT_ENV_GAP = 40

PY = sys.executable
SCREENS_REL = os.path.join("design", "ui-screens.json")
SCENE_DIR = "scenes/ui"
PLAN_REL = os.path.join("assets", "ui", "ui-plan.json")
THEME_REL = os.path.join("ui", "theme.tres")

SCREENS_SCHEMA = 1
GODOT_SH = os.path.join(VENDOR, "godot.sh")
LOCK_RETRIES = 8
LOCK_BACKOFF_SEC = 5
CHECK_SCRIPT = os.path.join(TOOLS, "screen_check_script.gd")

# Godot 里能用、且我们的主题覆盖到的节点类型
ALLOWED_TYPES = ("Label", "Button", "PanelContainer", "ProgressBar", "CheckBox",
                 "LineEdit", "HSeparator", "Control")

# 可交互节点：尺寸必须 >= min_target_px（触控可用性，工程事实）
INTERACTIVE_TYPES = ("Button", "CheckBox", "LineEdit")

# 玩法信号 → 建哪个界面。命中才建，不命中就不建。
HUD_SIGNALS = ("score", "gold", "coin", "hp", "health", "gems", "分数", "金币", "生命", "血量")
PAUSE_SIGNALS = ("pause", "暂停")
GAMEOVER_SIGNALS = ("gameover", "game_over", "game over", "death", "dead", "lose",
                    "失败", "死亡", "结算")

# 界面文案（确定性；游戏若有 i18n 表可后续覆盖，这里只给可运行的默认值）
DEFAULT_TEXT = {
    "main": {"title": "游戏标题", "primary": "开始游戏", "secondary": "设置"},
    "hud": {"score": "分数 0", "health": "生命"},
    "pause": {"title": "已暂停", "primary": "继续", "secondary": "退出"},
    "gameover": {"title": "游戏结束", "primary": "再试一次"},
}


# --- 推导 ------------------------------------------------------------------

GD_SCAN_SKIP = {".godot", ".git", "build", "exports", ".import", "addons", "node_modules"}
GD_SCAN_MAX_FILES = 120
GD_SCAN_MAX_BYTES = 400_000


def _code_keywords(game_dir: str) -> dict:
    """扫 .gd 源码找玩法关键词，返回 {keyword: 命中文件数}。

    为什么必须扫源码：资产 id 与文件名不足以判断「这个游戏有血条/暂停/结算」。
    实测 zombie-nightwatch 的资产 id 只有 tower-*-sheet 与 zombie-*-sheet，
    真正的 score/pause/gameover 都在 scripts/main.gd 里。
    零正则：用 str.count()。有界：跳 addons、限文件数与单文件字节数。
    """
    keywords = ("score", "gold", "coin", "hp", "health", "pause", "gameover",
                "game_over", "death", "dead", "lose", "victory", "win",
                "分数", "金币", "生命", "血量", "暂停", "失败", "死亡", "胜利", "结算")
    counts = {}
    budget = GD_SCAN_MAX_BYTES
    files_seen = 0
    for root, dirs, names in os.walk(game_dir):
        dirs[:] = sorted(d for d in dirs if d not in GD_SCAN_SKIP and not d.startswith("."))
        for name in sorted(names):
            if not name.endswith(".gd"):
                continue
            if files_seen >= GD_SCAN_MAX_FILES or budget <= 0:
                return counts
            path = os.path.join(root, name)
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            if size > budget:
                continue
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read().lower()
            except OSError:
                continue
            budget -= size
            files_seen += 1
            for kw in keywords:
                if kw in text:
                    counts[kw] = counts.get(kw, 0) + 1
    return counts


def _signals(brief: dict, game_dir: str = "") -> str:
    """把可用的玩法证据拼成一段可搜索文本（零正则，全部小写包含判断）。"""
    parts = []
    for comp in (brief.get("ui") or {}).get("components") or []:
        parts.append(str(comp.get("id") or ""))
    for key in (brief.get("assets") or {}).get("declared_by_kind") or {}:
        parts.append(str(key))
    for item in (brief.get("assets") or {}).get("declared") or []:
        parts.append(str(item))
    for scene in (brief.get("ui") or {}).get("screens") or []:
        parts.append(str(scene.get("scene") or ""))
    for gd in (brief.get("ui") or {}).get("code_ui_files") or []:
        parts.append(str(gd))
    # 玩法元数据：genre / tags / name / purpose 是最直接的界面线索，
    # 没有它就只能靠扫 .gd，而骨架期（或纯 .tscn 项目）压根没有代码可扫
    # （2026-12-08 实测：一个「合成类 puzzle」游戏只建出 main 一个界面）。
    meta = brief.get("game") or {}
    for key in ("genre", "name", "purpose", "stage"):
        if meta.get(key):
            parts.append(str(meta[key]))
    for tag in meta.get("tags") or []:
        parts.append(str(tag))
    if game_dir:
        for keyword in sorted(_code_keywords(game_dir)):
            parts.append(keyword)
    return " ".join(parts).lower()


def _hit(haystack: str, signals) -> bool:
    return any(str(sig).lower() in haystack for sig in signals)


def derive_screens(brief: dict, game_dir: str = "") -> dict:
    """按证据决定建哪些界面，每个界面的节点清单与结构。"""
    ui = brief.get("ui") or {}
    comps = {c["id"]: c for c in (ui.get("components") or [])}
    haystack = _signals(brief, game_dir)
    text = DEFAULT_TEXT

    screens = []

    # --- main：恒定
    main_nodes = []
    if "label.title" in comps:
        main_nodes.append({"id": "Title", "type": "Label", "component": "label.title",
                           "text": text["main"]["title"], "h_align": "center"})
    if "button.primary" in comps:
        main_nodes.append({"id": "StartButton", "type": "Button", "component": "button.primary",
                           "text": text["main"]["primary"], "interactive": True})
    if "button.secondary" in comps:
        main_nodes.append({"id": "SettingsButton", "type": "Button",
                           "component": "button.secondary",
                           "text": text["main"]["secondary"], "interactive": True})
    if main_nodes:
        screens.append({
            "id": "main", "root": "Control", "layout": "center-stack",
            "scene_rel": SCENE_DIR + "/main.tscn", "layer": 0, "nodes": main_nodes,
        })

    # --- hud：有记分/血量信号才建
    if _hit(haystack, HUD_SIGNALS):
        hud_nodes = []
        if "label.default" in comps:
            hud_nodes.append({"id": "ScoreLabel", "type": "Label", "component": "label.default",
                              "text": text["hud"]["score"], "h_align": "left"})
        if "progress.health" in comps:
            hud_nodes.append({"id": "HealthBar", "type": "ProgressBar",
                              "component": "progress.health", "value": 100})
        elif "progress.default" in comps:
            hud_nodes.append({"id": "HealthBar", "type": "ProgressBar",
                              "component": "progress.default", "value": 100})
        if hud_nodes:
            screens.append({
                "id": "hud", "root": "CanvasLayer", "layout": "top-stack",
                "scene_rel": SCENE_DIR + "/hud.tscn", "layer": 1, "nodes": hud_nodes,
            })

    # --- pause：有暂停信号才建
    if _hit(haystack, PAUSE_SIGNALS):
        pause_nodes = []
        if "label.title" in comps:
            pause_nodes.append({"id": "Title", "type": "Label", "component": "label.title",
                                "text": text["pause"]["title"], "h_align": "center"})
        if "button.primary" in comps:
            pause_nodes.append({"id": "ResumeButton", "type": "Button",
                                "component": "button.primary",
                                "text": text["pause"]["primary"], "interactive": True})
        if "button.secondary" in comps:
            pause_nodes.append({"id": "QuitButton", "type": "Button",
                                "component": "button.secondary",
                                "text": text["pause"]["secondary"], "interactive": True})
        if pause_nodes:
            screens.append({
                "id": "pause", "root": "CanvasLayer", "layout": "center-stack",
                "scene_rel": SCENE_DIR + "/pause.tscn", "layer": 10, "nodes": pause_nodes,
                "panel": "panel.default", "initially_hidden": True,
            })

    # --- gameover：有失败/死亡信号才建
    if _hit(haystack, GAMEOVER_SIGNALS):
        over_nodes = []
        if "label.title" in comps:
            over_nodes.append({"id": "Title", "type": "Label", "component": "label.title",
                               "text": text["gameover"]["title"], "h_align": "center"})
        if "button.primary" in comps:
            over_nodes.append({"id": "RetryButton", "type": "Button",
                               "component": "button.primary",
                               "text": text["gameover"]["primary"], "interactive": True})
        if over_nodes:
            screens.append({
                "id": "gameover", "root": "CanvasLayer", "layout": "center-stack",
                "scene_rel": SCENE_DIR + "/gameover.tscn", "layer": 11, "nodes": over_nodes,
                "panel": "panel.default", "initially_hidden": True,
            })

    return {
        "schema_version": SCREENS_SCHEMA,
        "game_id": brief.get("game_id"),
        "reference_res": list((brief.get("rendering") or {}).get("base_resolution") or [1920, 1080]),
        "theme_path": "res://" + THEME_REL.replace(os.sep, "/"),
        "evidence": {
            "components": sorted(comps),
            "signals": haystack[:600],
        },
        "screens": screens,
    }


# --- .tscn 生成 ------------------------------------------------------------

def variation(component_id: str) -> str:
    """组件 id → 主题类型变体名（与 ui_theme_build 同源，绝不能各写一份）。"""
    return "Ui" + ui_theme_build.pascal_id(component_id)


def _label_text(value: str) -> str:
    """Godot 字符串字面量转义。只处理引号与反斜杠，不用正则。"""
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def generate_tscn(screen: dict, plan: dict) -> str:
    """把界面结构渲染成 Godot 4 的 .tscn 文本（确定性，字节稳定）。"""
    comps = {c["id"]: c for c in plan.get("components") or []}
    theme_path = "res://" + THEME_REL.replace(os.sep, "/")
    min_target = int(plan.get("min_target_px") or 44)
    spacing = int(plan.get("spacing") or 12)

    lines = ["[gd_scene load_steps=2 format=3]", "",
             '[ext_resource type="Theme" path="%s" id="1_theme"]' % theme_path, ""]

    is_canvas = screen["root"] == "CanvasLayer"

    if is_canvas:
        lines += ['[node name="%s" type="CanvasLayer"]' % _pascal(screen["id"]),
                  "layer = %d" % int(screen.get("layer") or 0)]
        if screen.get("initially_hidden"):
            lines.append("visible = false")
        lines.append("")
        # CanvasLayer 不能直接挂 Control 子节点定位，必须套一层 Control
        lines += ['[node name="Root" type="Control" parent="."]',
                  "layout_mode = 3",
                  "anchors_preset = 15",
                  "anchor_right = 1.0",
                  "anchor_bottom = 1.0",
                  "grow_horizontal = 2",
                  "grow_vertical = 2",
                  "mouse_filter = 2",
                  "theme = ExtResource(\"1_theme\")",
                  ""]
        base_parent = "Root"
    else:
        lines += ['[node name="%s" type="Control"]' % _pascal(screen["id"]),
                  "layout_mode = 3",
                  "anchors_preset = 15",
                  "anchor_right = 1.0",
                  "anchor_bottom = 1.0",
                  "grow_horizontal = 2",
                  "grow_vertical = 2",
                  "theme = ExtResource(\"1_theme\")",
                  ""]
        base_parent = "."

    layout = screen.get("layout") or "center-stack"
    if layout == "center-stack":
        lines += ['[node name="Center" type="CenterContainer" parent="%s"]' % base_parent,
                  "layout_mode = 1",
                  "anchors_preset = 15",
                  "anchor_right = 1.0",
                  "anchor_bottom = 1.0",
                  "grow_horizontal = 2",
                  "grow_vertical = 2",
                  ""]
        box_parent = base_parent + "/Center" if base_parent != "." else "Center"
        # 对话框背板：必须用 PanelContainer（主题里注册的 base_type 就是它，
        # 写成裸 Panel 会静默回落默认主题——实测过）
        panel_id = screen.get("panel")
        if panel_id and panel_id in comps:
            lines += ['[node name="Dialog" type="PanelContainer" parent="%s"]' % box_parent,
                      "layout_mode = 2",
                      'theme_type_variation = &"%s"' % variation(panel_id),
                      ""]
            box_parent = box_parent + "/Dialog"
    else:  # top-stack
        lines += ['[node name="Margin" type="MarginContainer" parent="%s"]' % base_parent,
                  "layout_mode = 1",
                  "anchors_preset = 10",
                  "anchor_right = 1.0",
                  "grow_horizontal = 2",
                  "mouse_filter = 2",
                  "theme_override_constants/margin_left = %d" % spacing,
                  "theme_override_constants/margin_top = %d" % spacing,
                  "theme_override_constants/margin_right = %d" % spacing,
                  ""]
        box_parent = base_parent + "/Margin" if base_parent != "." else "Margin"

    lines += ['[node name="VBox" type="VBoxContainer" parent="%s"]' % box_parent,
              "layout_mode = 2",
              "theme_override_constants/separation = %d" % spacing,
              ""]
    box_path = box_parent + "/VBox"

    for node in screen["nodes"]:
        comp = comps.get(node.get("component") or "") or {}
        size = comp.get("size") or []
        lines.append('[node name="%s" type="%s" parent="%s"]'
                     % (node["id"], node["type"], box_path))
        lines.append("layout_mode = 2")
        if comp.get("id"):
            lines.append('theme_type_variation = &"%s"' % variation(comp["id"]))
        if node.get("interactive") and len(size) == 2:
            lines.append("custom_minimum_size = Vector2(%d, %d)" % (int(size[0]), int(size[1])))
        if node.get("type") == "Label":
            align = {"center": "1", "left": "0", "right": "2"}.get(node.get("h_align"), "1")
            lines.append("horizontal_alignment = %s" % align)
            lines.append('text = "%s"' % _label_text(node.get("text") or ""))
        elif node.get("type") == "Button":
            lines.append('text = "%s"' % _label_text(node.get("text") or ""))
        elif node.get("type") == "ProgressBar":
            lines.append("value = %d" % int(node.get("value") or 0))
        lines.append("")

    return "\n".join(lines).rstrip("\n") + "\n"


def _pascal(text: str) -> str:
    return ui_theme_build.pascal_id(text) or "Screen"


# --- 闸门 ------------------------------------------------------------------

def gate_screens(screens_doc: dict, plan: dict) -> dict:
    """纯 Python 结构闸门：节点类型、变体名、可点尺寸。"""
    comps = {c["id"]: c for c in plan.get("components") or []}
    known_variants = {variation(cid) for cid in comps}
    min_target = int(plan.get("min_target_px") or 44)
    problems, warnings = [], []
    observations = {"screens": len(screens_doc.get("screens") or [])}

    if not screens_doc.get("screens"):
        problems.append("S1 没有任何界面（derive_screens 未产出）")

    for screen in screens_doc.get("screens") or []:
        sid = screen["id"]
        if screen.get("root") not in ("Control", "CanvasLayer"):
            problems.append("S2 %s 根节点必须是 Control 或 CanvasLayer（实际 %s）"
                            % (sid, screen.get("root")))
        if not screen.get("nodes"):
            problems.append("S1 %s 没有节点" % sid)
        for node in screen.get("nodes") or []:
            if node.get("type") not in ALLOWED_TYPES:
                problems.append("S2 %s/%s 类型 %s 不在白名单"
                                % (sid, node.get("id"), node.get("type")))
            cid = node.get("component")
            if cid:
                if cid not in comps:
                    problems.append("S3 %s/%s 引用了不存在的组件 %s"
                                    % (sid, node.get("id"), cid))
                elif variation(cid) not in known_variants:
                    problems.append("S3 %s/%s 的变体 %s 未在 plan 注册"
                                    % (sid, node.get("id"), variation(cid)))
            if node.get("interactive"):
                size = (comps.get(cid) or {}).get("size") or []
                if len(size) != 2 or int(size[1]) < min_target:
                    problems.append("S4 %s/%s 可点高度 %s < min_target %d"
                                    % (sid, node.get("id"), size, min_target))

    observations["variants_known"] = sorted(known_variants)
    verdict = "HARD_FAIL" if problems else ("PASS_WITH_WARN" if warnings else "PASS")
    return {"verdict": verdict, "problems": problems, "warnings": warnings,
            "observations": observations}


def check_scenes_load(game_dir: str, screens_doc: dict) -> tuple:
    """真的让 Godot 加载每个 .tscn——结构闸门之外的最后一道。"""
    paths = []
    for screen in screens_doc.get("screens") or []:
        abs_path = os.path.join(game_dir, screen["scene_rel"])
        if os.path.isfile(abs_path):
            paths.append(screen["scene_rel"])
    if not paths:
        return None, "没有已生成的 .tscn"
    if not os.path.isfile(GODOT_SH):
        return None, "找不到 godot.sh"

    out_path = os.path.join("/tmp", "screen-load-check.json")
    if os.path.exists(out_path):
        os.unlink(out_path)
    cmd = [GODOT_SH, "--headless", "--path", game_dir, "--script", CHECK_SCRIPT,
           "--", "--out", out_path] + paths
    text = ""
    for attempt in range(LOCK_RETRIES):
        proc = subprocess.run(cmd, capture_output=True, text=True)
        text = (proc.stdout or "") + (proc.stderr or "")
        # 机器级单实例锁被别的 Godot 占着：等它退，不要多开（项目纪律）
        if proc.returncode == 75 or "单实例锁" in text:
            if attempt + 1 < LOCK_RETRIES:
                time.sleep(LOCK_BACKOFF_SEC)
                continue
        break
    if proc.returncode in (124, 127, 75) or not os.path.isfile(out_path):
        return None, text.strip()[-400:]
    with open(out_path, "r", encoding="utf-8") as fh:
        return json.load(fh), text


# --- 写入 ------------------------------------------------------------------

def write_json(path: str, payload: dict) -> bool:
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            if fh.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return True


def write_text(path: str, text: str) -> bool:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            if fh.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return True


def render_summary(doc: dict) -> str:
    lines = ["art_screen: %d 个界面（参考 %dx%d）" % (
        len(doc.get("screens") or []),
        doc["reference_res"][0], doc["reference_res"][1])]
    for screen in doc.get("screens") or []:
        kinds = [n["type"] for n in screen["nodes"]]
        lines.append("  %-9s %-12s layer=%-3s %-10s %s" % (
            screen["id"], screen["root"], screen.get("layer") or 0,
            screen.get("layout"), ",".join(kinds)))
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="界面结构：ui-screens.json + .tscn")
    parser.add_argument("--game-dir", default=".")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--gate", action="store_true", help="同时跑结构性闸门与 Godot 实载")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    game_dir = os.path.abspath(args.game_dir)
    if not os.path.isdir(game_dir):
        print("art_screen: --game-dir 不是目录：%s" % game_dir, file=sys.stderr)
        return EXIT_INPUT

    plan_path = os.path.join(game_dir, PLAN_REL)
    if not os.path.isfile(plan_path):
        print("art_screen: 缺 %s（先跑 art_forge_cli spec）" % PLAN_REL, file=sys.stderr)
        return EXIT_INPUT
    with open(plan_path, "r", encoding="utf-8") as fh:
        plan = json.load(fh)

    brief = art_derive.derive(game_dir)
    doc = derive_screens(brief, game_dir)

    if args.write:
        # 打标记：告诉 art_derive 这个目录是我们生成的，别再当输入读回来
        marker_dir = os.path.join(game_dir, SCENE_DIR)
        os.makedirs(marker_dir, exist_ok=True)
        marker = os.path.join(marker_dir, art_derive.GENERATED_MARKER)
        if not os.path.isfile(marker):
            with open(marker, "w", encoding="utf-8") as fh:
                fh.write("generated by game-art-forge; 请勿手工编辑\n")
        json_path = os.path.join(game_dir, SCREENS_REL)
        changed = write_json(json_path, doc)
        print("art_screen: %s %s" % ("已更新" if changed else "无变化", SCREENS_REL))
        for screen in doc.get("screens") or []:
            path = os.path.join(game_dir, screen["scene_rel"])
            wrote = write_text(path, generate_tscn(screen, plan))
            print("art_screen: %s %s" % ("已生成" if wrote else "无变化",
                                         screen["scene_rel"]))

    if args.json:
        print(json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(render_summary(doc))

    if not args.gate:
        return EXIT_OK

    print()
    rep = gate_screens(doc, plan)
    print("screen_gate: %s" % rep["verdict"])
    for item in rep["problems"]:
        print("  HARD " + item)
    for item in rep["warnings"]:
        print("  warn " + item)
    if rep["verdict"] == "HARD_FAIL":
        return EXIT_HARD

    loaded, err = check_scenes_load(game_dir, doc)
    if loaded is None:
        print("screen_gate: ENV_GAP 拿不到 Godot 实载结果（%s）" % err)
        return EXIT_ENV_GAP
    rows = loaded.get("scenes") or []
    bad = [row for row in rows if not row.get("ok")]
    unregistered = [row for row in rows if row.get("bad_variants")]
    for row in rows:
        if not row.get("ok"):
            print("  %-34s ERR %s" % (row["path"], str(row.get("error"))[:90]))
        elif row.get("bad_variants"):
            print("  %-34s 变体未注册 %s" % (row["path"], row["bad_variants"]))
        else:
            print("  %-34s OK（%d 个变体全部命中主题）"
                  % (row["path"], row.get("themed_nodes") or 0))
    if bad or unregistered:
        return EXIT_HARD
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
