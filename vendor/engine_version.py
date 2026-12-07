#!/usr/bin/env python3
"""项目级 Godot 引擎版本的唯一解析器（Brain 2026-11-29 终裁：双版本按项目绑定）。

单真源优先级：game.json.engine_version > 旧 game.json.godot > 默认 4.4.1。
`4.4.1.stable` / `4.6.3.stable`（含 `.official.<hash>` 尾巴）归一为三段版本。
白名单恰好 {4.4.1, 4.6.3}；未知值是配置错误，绝不静默强转。

CLI --godot-version 是**断言**不是覆盖：与项目解析结果不一致必须报错并带双方值。

godot_env(game_dir) 给所有 godot.sh 调用方注入路由环境：
  * 4.4.1：保留既有 GODOT_BIN 注入（历史行为一字不动）；
  * 4.6.3：走 GODOT_BIN_4_6_3 / Godot_4.6.3.app，剥掉 GODOT_BIN，绝不回落 4.4.1。

    engine_version.py shell-env --game-dir DIR   # 供 justfile eval 的 export 语句

纯 stdlib，零正则，零 Godot 调用。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from typing import Final

SUPPORTED: Final[tuple[str, ...]] = ("4.4.1", "4.6.3")
DEFAULT_VERSION: Final[str] = "4.4.1"


class EngineVersionError(ValueError):
    """引擎版本配置错误（未知版本 / 断言不一致 / game.json 损坏）。"""


@dataclass(frozen=True, slots=True)
class EngineVersion:
    version: str
    source: str  # "engine_version" | "godot" | "default"


def normalize(raw: str) -> str:
    """`4.6.3.stable[.official.<hash>]` → `4.6.3`；白名单外一律抛错。"""
    parts = raw.strip().split(".")
    if len(parts) >= 3 and all(part.isdigit() for part in parts[:3]):
        base = ".".join(parts[:3])
        tail_is_stable = len(parts) == 3 or parts[3] == "stable"
        if base in SUPPORTED and tail_is_stable:
            return base
    raise EngineVersionError(
        f"unsupported engine version {raw!r} (supported: {', '.join(SUPPORTED)})")


def resolve(game_dir: str) -> EngineVersion:
    """按单真源优先级解析项目引擎版本；缺 game.json 回落默认 4.4.1。"""
    path = os.path.join(game_dir, "game.json")
    try:
        with open(path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError:
        return EngineVersion(DEFAULT_VERSION, "default")
    except (OSError, json.JSONDecodeError) as error:
        raise EngineVersionError(f"game.json 不可读（{path}）：{error}") from error
    if not isinstance(payload, dict):
        raise EngineVersionError(f"game.json 不是对象（{path}）")
    for key in ("engine_version", "godot"):
        raw = payload.get(key)
        if raw is None:
            continue
        if not isinstance(raw, str):
            raise EngineVersionError(f"game.json.{key} 必须是字符串，实际 {raw!r}")
        return EngineVersion(normalize(raw), key)
    return EngineVersion(DEFAULT_VERSION, "default")


def check_assertion(game_dir: str, asserted: str | None) -> EngineVersion:
    """CLI 断言校验：省略（None/空串）由解析器决定；不一致报双方值。"""
    resolved = resolve(game_dir)
    if not asserted:
        return resolved
    claimed = normalize(asserted)
    if claimed != resolved.version:
        raise EngineVersionError(
            f"--godot-version 断言 {claimed} 与项目引擎版本 {resolved.version} 不一致"
            f"（来源 game.json.{resolved.source}）；CLI 是断言不是覆盖")
    return resolved


def godot_env(game_dir: str) -> dict[str, str]:
    """构造 godot.sh 子进程环境：注入 GODOT_VERSION 并按版本隔离二进制注入。"""
    resolved = resolve(game_dir)
    env = dict(os.environ)
    env["GODOT_VERSION"] = resolved.version
    if resolved.version != DEFAULT_VERSION:
        # 4.4.1 的显式 GODOT_BIN 绝不能泄漏进 4.6.3 运行环境
        env.pop("GODOT_BIN", None)
    return env


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["shell-env", "version"])
    parser.add_argument("--game-dir", default=".")
    args = parser.parse_args(argv)
    try:
        resolved = resolve(args.game_dir)
    except EngineVersionError as error:
        print(f"engine_version.py: {error}", file=sys.stderr)
        return 2
    if args.command == "version":
        print(resolved.version)
        return 0
    print(f"export GODOT_VERSION={resolved.version}")
    if resolved.version != DEFAULT_VERSION:
        print("unset GODOT_BIN")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))