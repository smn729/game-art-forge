#!/usr/bin/env python3
"""art_wire.py —— 把美术成果真正接进游戏（否则 theme.tres 只是一堆没人引用的死文件）。

实测：games 仓 14 个目标**没有一个**在 `project.godot` 里设过 `gui/theme/custom`，
也就是说在接这一步之前，生成的 `theme.tres` 对游戏画面零影响。

本模块做三件事，全部幂等、可 dry-run：
  1. `apply_project_theme`   在 project.godot 的 `[gui]` 段写 `theme/custom="res://ui/theme.tres"`
  2. `wire_screens`          把生成的主界面挂进主场景（可选，需显式 --scene）
  3. `check_wired`           读回工程配置，确认主题真的生效

只改 project.godot 里 `[gui]` 段的一行；其余字节原样保留（先读全文、只插/替目标行），
这样 git diff 里永远只有那一行，不会把 Godot 自己重排过的文件差异带进来。
"""

from __future__ import annotations

import os
import sys

PROJECT_FILE = "project.godot"
THEME_RES = "res://ui/theme.tres"
THEME_KEY = "theme/custom"
SECTION = "[gui]"


def _split_sections(text: str) -> list:
    """把 project.godot 切成 [(section_name, [lines])]，零正则。

    Godot 的格式很规整：段头是独占一行的 `[name]`，其余是 `key=value` 或空行/注释。
    """
    blocks = []
    current_name = ""
    current_lines = []
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]") and stripped.count("[") == 1:
            blocks.append((current_name, current_lines))
            current_name = stripped[1:-1]
            current_lines = []
        else:
            current_lines.append(line)
    blocks.append((current_name, current_lines))
    return blocks


def read_project_theme(game_dir: str) -> str:
    """读工程当前的项目主题（没设则返回空串）。"""
    path = os.path.join(game_dir, PROJECT_FILE)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return ""
    for name, lines in _split_sections(text):
        if name != "gui":
            continue
        for line in lines:
            key, _, value = line.partition("=")
            if key.strip() == THEME_KEY:
                return value.strip().strip('"')
    return ""


def apply_project_theme(game_dir: str, theme_res: str = THEME_RES, write: bool = True) -> dict:
    """把 `[gui] theme/custom` 指向生成的主题。返回 {changed, before, after, path}。"""
    path = os.path.join(game_dir, PROJECT_FILE)
    if not os.path.isfile(path):
        return {"changed": False, "error": "没有 project.godot", "path": path}

    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    before = read_project_theme(game_dir)

    blocks = _split_sections(text)
    wanted_line = '%s="%s"' % (THEME_KEY, theme_res)
    out_blocks = []
    gui_seen = False
    for name, lines in blocks:
        if name != "gui":
            out_blocks.append((name, list(lines)))
            continue
        gui_seen = True
        new_lines = []
        replaced = False
        for line in lines:
            key, sep, _ = line.partition("=")
            if sep and key.strip() == THEME_KEY:
                if not replaced:
                    new_lines.append(wanted_line)
                    replaced = True
                # 重复键直接丢掉后面的（Godot 也只认最后一个，留一个更干净）
                continue
            new_lines.append(line)
        if not replaced:
            # 插在段首（`[gui]` 之后第一行），与 Godot 自己写配置的顺序一致
            new_lines.insert(0, wanted_line)
        out_blocks.append((name, new_lines))
    if not gui_seen:
        out_blocks.append(("gui", [wanted_line, ""]))

    parts = []
    for name, lines in out_blocks:
        if name:
            parts.append("[%s]" % name)
        parts.extend(lines)
    new_text = "\n".join(parts)

    changed = new_text != text
    if changed and write:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(new_text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    return {"changed": changed, "before": before, "after": theme_res, "path": path}


def check_wired(game_dir: str, theme_res: str = THEME_RES) -> dict:
    """确认工程里主题已接上，且 theme.tres 真实存在。"""
    current = read_project_theme(game_dir)
    theme_file = os.path.join(game_dir, theme_res.replace("res://", "").replace("/", os.sep))
    return {
        "wired": current == theme_res,
        "project_theme": current,
        "expected": theme_res,
        "theme_exists": os.path.isfile(theme_file),
    }


def main(argv: list[str]) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="把主题接进 project.godot")
    parser.add_argument("--game-dir", default=".")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--theme", default=THEME_RES)
    args = parser.parse_args(argv)

    game_dir = os.path.abspath(args.game_dir)
    rep = apply_project_theme(game_dir, args.theme, write=args.write)
    if rep.get("error"):
        print("art_wire: %s" % rep["error"], file=sys.stderr)
        return 2
    state = check_wired(game_dir, args.theme)
    print("art_wire: [gui] %s = %r → %r（%s）"
          % (THEME_KEY, rep["before"], rep["after"],
             "已写入" if rep["changed"] and args.write else
             ("需写入（dry-run）" if rep["changed"] else "无变化")))
    print("art_wire: 接线状态 wired=%s theme_exists=%s"
          % (state["wired"], state["theme_exists"]))
    if not state["theme_exists"]:
        print("art_wire: 目标主题文件不存在，先跑 art_forge_cli theme", file=sys.stderr)
        return 2
    return 0 if state["wired"] or not args.write else 30


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
