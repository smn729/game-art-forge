#!/usr/bin/env python3
"""UI 运行时审计：把 ui-plan.json 交给 Godot 探针，实测主题是否真的生效。

判据（全部是工程事实，不判美观）：
  A 主题可加载、default_font 非空（中文有字可显示的前提）
  B 类型变体生效：节点取到的 StyleBox 颜色 == 计划值；取不到就是变体没注册
  C 字色/字号下发：get_theme_color("font_color") == 计划值；字体资源非空
  D 命中区：交互控件 combined_minimum_size.y >= plan.min_target_px（1080p 逻辑像素）
  E 固定尺寸控件：文本最小宽 <= 显式尺寸，否则真机裁字

退出码：0 PASS / 10 PASS_WITH_WARN / 30 HARD_FAIL / 40 ENV_GAP
用法：
  python3 _tools/ui_audit.py --game-dir .
  python3 _tools/ui_audit.py --game-dir . --json
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile

TOOLS = os.path.dirname(os.path.abspath(__file__))
VENDOR = os.path.join(os.path.dirname(TOOLS), "vendor")
for _p in (TOOLS, VENDOR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import engine_version  # noqa: E402
import godot_import  # noqa: E402

EXIT_PASS = 0
EXIT_WARN = 10
EXIT_HARD = 30
EXIT_ENV_GAP = 40

PLAN_REL = os.path.join("assets", "ui", "ui-plan.json")
SCRIPT = os.path.join(TOOLS, "ui_audit_script.gd")
GODOT_SH = os.path.join(VENDOR, "godot.sh")
AUDIT_TIMEOUT = 180


def _run_audit(game_dir: str, plan_path: str) -> tuple[dict | None, str]:
    fd, out_path = tempfile.mkstemp(prefix="ui-audit-", suffix=".json")
    os.close(fd)
    os.unlink(out_path)
    env = engine_version.godot_env(game_dir)
    cmd = [GODOT_SH, "--headless", "--path", game_dir, "--script", SCRIPT,
           "--", "--plan", plan_path, "--out", out_path]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=AUDIT_TIMEOUT, env=env)
    except subprocess.TimeoutExpired:
        return None, f"Godot 探针超时 >{AUDIT_TIMEOUT}s（脚本没 quit 或场景死锁）"
    stderr_tail = "\n".join(proc.stderr.strip().splitlines()[-6:]) if proc.stderr else ""
    payload = None
    if os.path.isfile(out_path):
        try:
            with open(out_path, encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, json.JSONDecodeError):
            payload = None
        finally:
            os.unlink(out_path)
    if payload is None:
        if proc.returncode == 75:
            return None, "Godot 单实例锁被占用（另一次 Godot 正在跑）"
        if proc.returncode == 124:
            return None, "godot.sh 超时"
        if proc.returncode == 127:
            return None, "找不到 Godot 二进制（GODOT_BIN/GODOT_VERSION）"
        return None, f"探针没有产出 JSON（rc={proc.returncode}）" + (f"\n{stderr_tail}" if stderr_tail else "")
    if proc.returncode == 75:
        return None, "Godot 单实例锁被占用（另一次 Godot 正在跑）"
    return payload, ""


def run(game_dir: str, *, use_plan: str | None = None) -> dict:
    game_dir = os.path.abspath(game_dir)
    plan_path = use_plan or os.path.join(game_dir, PLAN_REL)
    if not os.path.isfile(plan_path):
        return {"verdict": "ENV_GAP", "reason": f"读不到 {PLAN_REL}（先跑 ui_spec.py）"}
    needs, reason = godot_import.needs_import(game_dir)
    if needs:
        ok = godot_import.ensure_godot_imported(game_dir)
        if not ok:
            return {"verdict": "ENV_GAP", "reason": f"资源导入未完成：{reason or '无 .import'}"}
    payload, error = _run_audit(game_dir, os.path.abspath(plan_path))
    if payload is None:
        return {"verdict": "ENV_GAP", "reason": error}
    problems = list(payload.get("problems") or [])
    warnings = list(payload.get("warnings") or [])
    measurements = payload.get("measurements") or {}
    # U11：计划要贴图后端，运行时就必须真的拿到 StyleBoxTexture 且纹理已加载。
    # 少了这一条，"textured" 会静默退化成 StyleBoxFlat —— 静态闸门看不出来。
    try:
        with open(plan_path, encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError):
        plan = {}
    for comp in plan.get("components") or []:
        if comp.get("backend") in (None, "procedural"):
            continue
        got = measurements.get(comp.get("id")) or {}
        if got.get("box") != "StyleBoxTexture":
            problems.append(
                "U11 %s 贴图后端没生效（拿到 %s，应是 StyleBoxTexture）"
                % (comp.get("id"), got.get("box") or "无 StyleBox"))
        elif not got.get("texture"):
            problems.append("U11 %s StyleBoxTexture 没有纹理（路径没导入或写错）" % comp.get("id"))
    verdict = "HARD_FAIL" if problems else ("PASS_WITH_WARN" if warnings else "PASS")
    return {"verdict": verdict, "problems": problems, "warnings": warnings,
            "measurements": payload.get("measurements") or {}}


def _render(rep: dict) -> None:
    print(f"ui_audit: {rep['verdict']}")
    if rep.get("reason"):
        print(f"  ENV {rep['reason']}")
    for item in rep.get("problems", []):
        print(f"  HARD {item}")
    for item in rep.get("warnings", []):
        print(f"  warn {item}")
    measurements = rep.get("measurements") or {}
    if measurements:
        print("  measurements:")
        for key, value in measurements.items():
            print(f"    {key}: {json.dumps(value, ensure_ascii=False)}")


def _exit(rep: dict) -> int:
    if rep["verdict"] == "ENV_GAP":
        return EXIT_ENV_GAP
    if rep["verdict"] == "HARD_FAIL":
        return EXIT_HARD
    if rep["verdict"] == "PASS_WITH_WARN":
        return EXIT_WARN
    return EXIT_PASS


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="UI 运行时审计")
    parser.add_argument("--game-dir", default=".")
    parser.add_argument("--plan")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    rep = run(args.game_dir, use_plan=args.plan)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        _render(rep)
    return _exit(rep)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))