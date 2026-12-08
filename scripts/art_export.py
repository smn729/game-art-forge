#!/usr/bin/env python3
"""把「流水线自己的中间产物」排除出 Godot 导出包。

为什么需要这一层：`game-asset-forge` 的批次目录（`assets/_forge-batches/`，含 raw/staged/dist
三份同图副本）、审图页（`reports/*.html`）、生图参考图（`assets/refs/`）都躺在 `res://` 下，
而 `export_presets.cfg` 的 `exclude_filter` 默认是空的 —— 它们会被原样打进 web 包。

实测代价（2026-12-08）：
  afterlight-survival  pck 20.0MB / 可排除 23.6MB
  zombie-nightwatch    pck 42.6MB / 可排除 49.3MB（此前 L2 报「Web 包体 82.6MB 超 60MB 预算」）
  probe-ld             pck 13.0MB → 加过滤后 6.4MB

只增不减：保留各游戏已有的过滤项（如 zombie-nightwatch 的 `addons/gdUnit4/*,test/*`），
只把本流水线的目录并进去。幂等：第二次跑不改一个字节。
"""
from __future__ import annotations

import argparse
import io
import os
import sys

# 只排除**本流水线产出、且运行时不引用**的目录。
# 判断依据：这些路径在 12 个游戏的 scripts/ scenes/ test/ 里零引用（2026-12-08 全量 grep）。
PIPELINE_EXCLUDES = (
    "reports/*",                  # 审图页 / 素材总览 HTML，动辄数 MB
    "assets/_forge-batches/*",    # forge 批次：raw/staged/dist 三份同图
    "assets/_forge-staging/*",    # land 阶段的临时清单
    "assets/refs/*",              # 生图参考图（不是运行时素材）
    "assets/ui/ui-plan.json",     # 规格文件，运行时只吃 theme.tres
)

EXPORT_REL = "export_presets.cfg"


def _split_filter(value: str) -> list:
    parts = [p.strip() for p in value.split(",")]
    return [p for p in parts if p]


def plan_excludes(text: str) -> tuple:
    """返回 (新全文, 是否有改动, 每处新增了几项)。纯字符串处理，零正则。"""
    lines = text.splitlines()
    out = []
    changed = False
    added_total = 0
    for line in lines:
        if not line.startswith("exclude_filter="):
            out.append(line)
            continue
        raw = line[len("exclude_filter="):].strip()
        if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
            raw = raw[1:-1]
        existing = _split_filter(raw)
        added = [item for item in PIPELINE_EXCLUDES if item not in existing]
        if not added:
            out.append(line)
            continue
        merged = existing + added
        out.append('exclude_filter="%s"' % ", ".join(merged))
        changed = True
        added_total += len(added)
    return "\n".join(out) + ("\n" if text.endswith("\n") else ""), changed, added_total


def ensure_excludes(game_dir: str, write: bool = False) -> dict:
    path = os.path.join(game_dir, EXPORT_REL)
    if not os.path.isfile(path):
        return {"status": "missing", "detail": "没有 %s" % EXPORT_REL, "added": 0}
    with io.open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    new_text, changed, added = plan_excludes(text)
    if not changed:
        return {"status": "unchanged", "detail": "导出过滤已是最新", "added": 0}
    if write:
        with io.open(path, "w", encoding="utf-8") as fh:
            fh.write(new_text)
    return {"status": "updated" if write else "would_update",
            "detail": "新增 %d 项导出排除" % added, "added": added}


def main() -> int:
    parser = argparse.ArgumentParser(description="把流水线中间产物排除出 Godot 导出包")
    parser.add_argument("--game-dir", required=True)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check", action="store_true", help="有差异返回 1")
    args = parser.parse_args()

    result = ensure_excludes(args.game_dir, args.write)
    print("art_export: %s（%s）" % (result["status"], result["detail"]))
    if args.check and result["status"] in ("updated", "would_update"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
