#!/usr/bin/env python3
"""幂等的 Godot 资源导入（把 .import 与 .godot/imported/ 补齐）。

## 为什么必须有这一步（Gemini 2026-11-26 裁决）

Godot 4 的 `ResourceLoader.exists()` 只认**已导入**的资源：
每个 `assets/**/*.png|wav|otf` 需要有同名 `.import` 文件，且 `.godot/imported/`
里要有缓存，否则 `load()` 与 `ResourceLoader.exists()` 全部返回 false。

实测：`probe-ld` 刚 scaffold 完时，`art_test` 报「精灵表缺失」、`audio_test` 报
「音频无法加载」，但文件明明躺在磁盘上。跑一次 `--editor --quit` 生成
6 个 png.import + 4 个 wav.import 之后，全部测试立刻变绿。

**不做 FileAccess 绕行**：游戏本体运行时必须走 ResourceLoader，测试绕过去等于
掩盖真实加载故障（Web 导出时同样会挂）。

## 挂载点（两处）

1. `code.scaffold` 末尾 —— 此处全量原始资源首次齐备（字体 + 精灵 + 4 个 WAV + tres）
2. `playtest` 启动前 —— 兜住「assets 重跑换了图」或「.godot 缓存被清」

## 幂等判定（避免每次白跑编辑器）

只要满足任一条件才触发导入：
  - 有资源文件缺同名 `.import`
  - `.import` 的 mtime 早于资源文件（换了图但没重新导入）
  - `.godot/imported/` 目录不存在
否则 0ms 跳过。
"""
from __future__ import annotations

import os
import subprocess
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
GAMES = os.path.dirname(TOOLS)
GODOT_SH = os.path.join(TOOLS, "godot.sh")

IMPORT_SUFFIXES = (".png", ".wav", ".otf", ".ttf", ".jpg", ".svg", ".ogg", ".mp3")
SKIP_DIRS = {".godot", ".git", "build", "exports"}


def _resource_files(game_dir: str) -> list[str]:
    found: list[str] = []
    for current, dirs, files in os.walk(game_dir):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        for name in sorted(files):
            if name.endswith(IMPORT_SUFFIXES):
                found.append(os.path.join(current, name))
    return found


def needs_import(game_dir: str) -> tuple[bool, str]:
    """返回 (是否需要导入, 原因)。零正则，纯文件状态判断。"""
    if not os.path.isdir(os.path.join(game_dir, ".godot", "imported")):
        return True, "缺 .godot/imported/ 缓存"
    resources = _resource_files(game_dir)
    if not resources:
        return False, "没有需要导入的资源"
    missing = 0
    stale = 0
    for path in resources:
        import_path = path + ".import"
        if not os.path.isfile(import_path):
            missing += 1
            continue
        try:
            if os.path.getmtime(import_path) < os.path.getmtime(path):
                stale += 1
        except OSError:
            stale += 1
    if missing:
        return True, f"{missing} 个资源缺 .import"
    if stale:
        return True, f"{stale} 个 .import 已陈旧"
    return False, "全部已导入且不陈旧"


def ensure_godot_imported(game_dir: str, timeout_s: int = 300) -> tuple[bool, str]:
    """幂等触发 Godot 导入。返回 (是否成功, 说明)。"""
    game_dir = os.path.abspath(game_dir)
    needed, reason = needs_import(game_dir)
    if not needed:
        return True, f"跳过：{reason}"
    if not os.path.isfile(os.path.join(game_dir, "project.godot")):
        return False, "缺 project.godot，无法导入"
    if not os.path.isfile(GODOT_SH):
        return False, f"缺 {GODOT_SH}"
    sys.path.insert(0, TOOLS)
    import engine_version as ev
    try:
        run_env = ev.godot_env(game_dir)
    except ev.EngineVersionError as error:
        return False, f"引擎版本配置错误：{error}"
    try:
        proc = subprocess.run(
            [GODOT_SH, "--headless", "--path", game_dir, "--editor", "--quit"],
            capture_output=True, text=True, timeout=timeout_s, env=run_env)
    except subprocess.TimeoutExpired:
        return False, f"导入超时（>{timeout_s}s）"
    # Godot 的 --editor --quit 退出码不稳定（常返回非 0 但实际成功了），
    # 所以用「导入结果」而不是退出码判定。
    still_needed, still_reason = needs_import(game_dir)
    if still_needed:
        tail = ((proc.stdout or "") + (proc.stderr or "")).strip()[-200:]
        return False, f"导入后仍不完整：{still_reason}；{tail}"
    return True, f"已导入（{reason}）"


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--game-dir", required=True)
    args = ap.parse_args(argv)
    ok, note = ensure_godot_imported(args.game_dir)
    print(f"ensure_godot_imported: {note}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
