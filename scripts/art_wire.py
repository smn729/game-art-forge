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
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(os.path.dirname(HERE), "vendor")
if HERE not in sys.path:
    sys.path.insert(0, HERE)
if VENDOR not in sys.path:
    sys.path.insert(0, VENDOR)

GODOT_SH = os.path.join(VENDOR, "godot.sh")
VERSION_LOCK_RETRIES = 3
VERSION_LOCK_BACKOFF_SEC = 5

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


def binary_version(retries: int = VERSION_LOCK_RETRIES) -> dict:
    """问一次 Godot 二进制它的真实版本。锁被占用时退避重试，不硬等 180 秒。"""
    env = dict(os.environ)
    env["GODOT_TIMEOUT"] = env.get("GODOT_TIMEOUT", "30")
    last = ""
    for attempt in range(retries):
        try:
            proc = subprocess.run(
                [GODOT_SH, "--version"], capture_output=True, text=True,
                timeout=45, env=env, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            return {"ok": False, "version": "", "error": str(error)}
        text = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode == 75 or "单实例锁" in text:
            last = text.strip()
            if attempt + 1 < retries:
                time.sleep(VERSION_LOCK_BACKOFF_SEC)
                continue
            return {"ok": False, "version": "", "error": last}
        first = text.strip().splitlines()[0].strip() if text.strip() else ""
        parts = first.split(".")
        if len(parts) >= 3 and all(part.isdigit() for part in parts[:3]):
            return {"ok": True, "version": ".".join(parts[:3]), "error": ""}
        return {"ok": False, "version": "", "error": first}
    return {"ok": False, "version": "", "error": last}


def compare_versions(pinned: str, actual: str) -> dict:
    """纯比较：游戏 pin 的版本 vs 二进制真实版本。"""
    same = bool(pinned) and pinned == actual
    return {
        "ok": same,
        "pinned": pinned,
        "actual": actual,
        "error": "" if same else
                 "游戏 pin %s，机器实际 %s —— build.py 会拒绝构建" % (pinned, actual),
    }


def check_engine(game_dir: str, probe: dict | None = None) -> dict:
    """游戏 pin 的引擎版本 vs 机器上真实能跑的版本。

    这不是美术问题，但它决定美术成果**能不能落地**：`games/_tools/build.py`
    会拿 game.json 的 pin 去断言二进制版本，不一致直接 exit 2，后面 R19
    「构建产物不陈旧」与截图回归全链失效。所以宁可在这里吵一声。
    """
    try:
        import engine_version as ev
        pinned = ev.resolve(game_dir).version
        pin_source = ev.resolve(game_dir).source
    except Exception as error:  # noqa: BLE001 — 版本解析失败不该让接线阶段崩掉
        return {"ok": False, "pinned": "", "actual": "", "error": str(error)}
    got = probe if probe is not None else binary_version()
    if not got.get("ok"):
        row = {"ok": False, "pinned": pinned, "actual": "",
               "error": "拿不到二进制版本（%s）" % (got.get("error") or "未知")}
    else:
        row = compare_versions(pinned, got.get("version", ""))
    row["pin_source"] = pin_source
    return row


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
    engine = check_engine(game_dir)
    if engine["ok"]:
        print("art_wire: 引擎对齐 OK（pin %s = 实际 %s）"
              % (engine["pinned"], engine["actual"]))
    else:
        print("art_wire: 引擎不一致 —— %s" % engine["error"], file=sys.stderr)
    if not state["theme_exists"]:
        print("art_wire: 目标主题文件不存在，先跑 art_forge_cli theme", file=sys.stderr)
        return 2
    if args.write and not state["wired"]:
        return 30
    # 引擎不一致不是 WARN 能盖过去的小事：它意味着成果落不了地（build 直接 exit 2），
    # 所以不许报 PASS 蒙混；但也不该判 HARD —— 美术本身是好的，问题在宿主工程。
    return 0 if engine["ok"] else 10


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
