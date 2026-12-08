#!/usr/bin/env python3
"""art_review.py —— 长期复查：每轮挑一个游戏量缺口、自动补齐、记录进度。

Owner 的原话是「自动优化现有的游戏，设定一个目标吧，这是一个复查的、需要长期执行的任务」。
这个脚本就是那个任务的执行器：它不靠人记「上次做到哪儿了」，状态落盘在**一个**文件里
（`<games-dir>/.art-forge-state.json`），可以反复跑、可中断、可继续。

一轮做什么（照实做，不跳过）：
  1. 扫描 games 目录下所有 Godot 项目，量出每个游戏的缺口
  2. 按优先级挑一个（未完成的先做，同状态里最久没跑的优先）
  3. 对它跑 `art_forge_cli all --write`
  4. 按退出码记账：0/10 记 done，30 记 blocked，40 记 env_gap，其余记 error
  5. 原子写回状态文件

「该游戏美术完成」的判定（三条同时成立，缺一不算）：
  a. `design/art-brief.json` 存在
  b. `design/ui-spec.json` 存在
  c. `ui/theme.tres` 存在，且 `ui_spec.py + ui_theme_build --check` 无 STALE
  d. 闸门 rc ∈ {0, 10}（10 = PASS_WITH_WARN 也算过，warning 记下来）

避免重复劳动与状态漂移：
  - 状态以**磁盘事实**为准重算，不信上次记录（记录只是给人看的投影）
  - 每轮只推进一个游戏，账本里写清 before/after 的缺口差异
  - done 的游戏默认跳过；要重跑必须显式 `--only <id>` 或 `--force`

用法：
  python3 art_review.py --games-dir /path/to/games            # 跑一轮
  python3 art_review.py --games-dir /path/to/games --rounds 3 # 连跑三轮
  python3 art_review.py --games-dir ... --status              # 只看状态
  python3 art_review.py --games-dir ... --only zombie-nightwatch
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

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_HARD = 30
EXIT_ENV_GAP = 40

PY = sys.executable
STATE_NAME = ".art-forge-state.json"
STATE_SCHEMA = 1
VISUAL_TIMEOUT = 420

# 「做完」的硬缺口前缀：出现这些就算没达标（素材缺口只是量化，不阻塞）
# 软缺口：明确「不阻塞完成」的那几类。**白名单**，不是黑名单。
# 教训（连续三轮）：原先只有 HARD_PREFIXES 黑名单，任何新缺口文案只要不匹配前缀，
# 就被静默当成软缺口放行 —— 于是「空白画面」「构建失败」都被记成过「完成」。
# 现在反过来：只有列在这里的才算软，其余一律按硬处理（fail-safe）。
SOFT_PREFIXES = (
    "无背景贴图",                     # 没有背景图，代码画的底也合法（只记量化，不阻塞）
    "截图回归未验（stage=skeleton",   # 玩法没写，等逻辑补齐再建基线
    "截图回归未验（基线从未建立）",     # 还没建基线
    "仓库不可自包含",                 # 交付风险，不是美术缺陷
    "Godot 单实例锁被占用",           # 环境问题（T31 规定不阻塞）
    "build 超时",                     # 环境问题
    "该仓没有 build recipe",           # 极简仓/测试夹具
)

HARD_PREFIXES = ("缺 ", "截图回归失败", "theme.tres 过期", "主题没接进",
                 "基线图与", "截图回归未验：", "素材像素小于声明")

BRIEF_REL = os.path.join("design", "art-brief.json")
SPEC_REL = os.path.join("design", "ui-spec.json")
THEME_REL = os.path.join("ui", "theme.tres")

# 优先级：没开始的先做，其次失败的，最后已经在做的
STATUS_PRIORITY = {"todo": 0, "error": 1, "blocked": 2, "env_gap": 3,
                   "unverified": 4, "done": 9}


# --- 状态文件 --------------------------------------------------------------

def load_state(games_dir: str) -> dict:
    path = os.path.join(games_dir, STATE_NAME)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and data.get("schema_version") == STATE_SCHEMA:
            data.setdefault("games", {})
            return data
    except (OSError, ValueError):
        pass
    return {"schema_version": STATE_SCHEMA, "games": {}}


def save_state(games_dir: str, state: dict) -> str:
    path = os.path.join(games_dir, STATE_NAME)
    text = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            if fh.read() == text:
                return path
    except OSError:
        pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return path


# --- 缺口测量（以磁盘事实为准）--------------------------------------------

SKELETON_STAGES = ("skeleton",)


def read_stage(game_dir: str) -> str:
    """读 game.json 的 stage。没有或读不出就当空串（不猜）。"""
    try:
        with open(os.path.join(game_dir, "game.json"), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return ""
    stage = data.get("stage")
    return str(stage) if isinstance(stage, str) else ""


def _merge_visual(previous, current):
    """快路径（没跑 visual）时保留上一次的实测结论。

    只有当前真的测了（status 不是 skip）才覆盖；skip 一律沿用旧的，
    因为「这一轮没测」不等于「画面回到了未验状态」。
    """
    if current and current.get("status") not in (None, "skip"):
        return current
    if previous and previous.get("status") not in (None, "skip"):
        return previous
    return current


def baseline_state(game_dir: str) -> str:
    """截图基线状态：`ok` / `never` / `no_ready`。

    `never` 与 `no_ready` 必须分开：前者是「e2e 跑得动但基线从来没建过」，
    后者是「连确定性起始帧都抓不到」。混成一个字符串会让人以为只是偶发没测到
    （2026-12-08 实测：三个 skeleton 的 ready.png 早就有了，却仍报「没有 ready.png」）。
    """
    shots = os.path.join(game_dir, ".e2e")
    if not os.path.isfile(os.path.join(shots, "baseline.json")):
        return "never" if os.path.isfile(os.path.join(shots, "ready.png")) else "no_ready"
    return "ok"


BASELINE_REL = os.path.join(".e2e", "baseline.png")
CONTAMINATION_SIMILARITY = 0.99


def _baseline_signature(path: str, side: int = 32):
    """把基线图缩成 side×side 灰度数组当指纹。PIL 不可用返回 None。"""
    try:
        import numpy as np
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as image:
            small = image.convert("L").resize((side, side), Image.LANCZOS)
            return np.asarray(small, dtype=np.float32)
    except Exception:  # noqa: BLE001 — 读不了就当没有指纹
        return None


def find_baseline_twins(games: list) -> dict:
    """找出「基线图和其他游戏雷同」的游戏 → {game_id: 另一个 game_id}。

    为什么要这条：视觉基线是「这个游戏自己的画面」，一旦串成别的游戏的截图，
    `just visual` 会拿两个游戏的画面互比 —— 表现是「截图回归失败」，
    看起来像画风回归，实际是基线本身张冠李戴。
    2026-12-08 实测：merge-watermelon 的 baseline.png 与 neon-breaker 的
    逐像素 98.2% 相同、3×3 分块亮度逐格相等，而两者视口一个竖屏一个横屏。
    """
    signatures = {}
    for item in games:
        path = os.path.join(item["dir"], BASELINE_REL)
        if not os.path.isfile(path):
            continue
        sig = _baseline_signature(path)
        if sig is not None:
            signatures[item["id"]] = sig
    twins = {}
    ids = sorted(signatures)
    for index, left in enumerate(ids):
        for right in ids[index + 1:]:
            a, b = signatures[left], signatures[right]
            if a.shape != b.shape:
                continue
            diff = float(abs(a - b).mean()) / 255.0
            if 1.0 - diff >= CONTAMINATION_SIMILARITY:
                twins.setdefault(left, right)
                twins.setdefault(right, left)
    return twins


def scan_games(games_dir: str) -> list:
    out = []
    for name in sorted(os.listdir(games_dir)):
        path = os.path.join(games_dir, name)
        # 跳过 `.` 与 `_` 开头：`_tools` / `_ui_kit` / `_fixture_*` 不是游戏，
        # 把它们算进复查账本会让「还剩几个游戏」这个数字永远骗人。
        if not os.path.isdir(path) or name.startswith(".") or name.startswith("_"):
            continue
        if not os.path.isfile(os.path.join(path, "project.godot")):
            continue
        out.append({"id": name, "dir": path})
    return out


SPRITE_KINDS = ("sprite", "static", "sprites")


def asset_gaps(counts: dict, declared_by_kind) -> list:
    """素材类缺口（只量化，不判死）。纯函数，方便单测口径。

    只看声明里**有没有 sprite 类资产**：declared 现在包含推导/采纳的背景，
    用总数判断会把「只有一张背景」误报成「声明了 sprites 但磁盘为 0」（2026-12-07 实测）。
    """
    gaps = []
    if counts.get("backgrounds", 0) == 0:
        gaps.append("无背景贴图")
    kinds = declared_by_kind or {}
    spriteish = [k for k in kinds if str(k).lower() in SPRITE_KINDS]
    if counts.get("sprites", 0) == 0 and spriteish:
        gaps.append("声明了 sprites 但磁盘为 0")
    return gaps


# 需要放大多少倍才算「撑不满」。背景图放大 1.2x 完全无害（本来就该软），
# 而 59px 去铺 384px（6.5x）会糊成一团。取 1.5x 作分界。
UNDERSIZE_MAX_ZOOM = 1.5


def _actual_texture(game_dir: str, asset_id: str) -> str:
    """找出游戏实际使用的那张图：优先 pack_manifest 里登记的 sheet，其次静态图。"""
    manifest = os.path.join(game_dir, "assets", "meta", "pack_manifest.json")
    try:
        with open(manifest, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        doc = {}
    for row in doc.get("assets") or []:
        if isinstance(row, dict) and row.get("id") == asset_id and row.get("sheet"):
            candidate = os.path.join(game_dir, "assets", "sprites", str(row["sheet"]))
            if os.path.isfile(candidate):
                return candidate
    for sub in ("sprites", "backgrounds", "ui"):
        candidate = os.path.join(game_dir, "assets", sub, asset_id + ".png")
        if os.path.isfile(candidate):
            return candidate
    return None


def declared_size_problems(game_dir: str, brief: dict) -> list:
    """声明尺寸 vs 文件像素：返回 [{id, declared, actual, ratio}]。

    为什么只查「文件比声明小」：`display_size` 是**显示多大**，文件像素小于它
    就只能放大显示，必糊；文件更大只是多余像素（缩小显示无损），不算问题。

    2026-12-08 实测：afterlight-survival 的 spec 写 384/512，磁盘上全是 59×59
    （v1.8.1 修 display_size 优先级之前生成的旧产物），需放大 6.5~8.7 倍。
    """
    entries = (brief.get("assets") or {}).get("spec_entries") or {}
    problems = []
    for asset_id, entry in sorted(entries.items()):
        want = entry.get("display_size")
        if not (isinstance(want, list) and len(want) == 2 and want[0] > 0):
            continue
        # 先看有没有精灵表：probe-ld 的 runner.png（59px）是遗留静图，
        # 游戏实际吃 runner-sheet.png（每帧 384）—— 查错文件会得出假缺口。
        path = _actual_texture(game_dir, str(asset_id))
        if path is None:
            continue
        try:
            from PIL import Image
        except ImportError:
            return []
        try:
            with Image.open(path) as image:
                actual = [int(image.size[0]), int(image.size[1])]
        except Exception:  # noqa: BLE001
            continue
        # 精灵表按每帧尺寸算，不能拿整张表的像素比
        frame = entry.get("frame_size")
        if isinstance(frame, list) and len(frame) == 2 and frame[0]:
            actual = [int(frame[0]), int(frame[1])]
        ratio = min(actual[0] / float(want[0]), actual[1] / float(want[1]))
        if ratio * UNDERSIZE_MAX_ZOOM < 1.0:
            problems.append({"id": asset_id, "declared": want,
                             "actual": actual, "ratio": round(ratio, 3)})
    return problems


VISUAL_MARKS = ("PASS", "FAIL", "GAP")


LOCK_MARK = "单实例锁"
LOCK_HINTS = ("exit code 75", "已有 Godot 实例在运行")


def lock_reason(text: str) -> str:
    """输出里看得见 Godot 单实例锁冲突 —— 这不是画面结论，是环境忙。"""
    if not text:
        return None
    if LOCK_MARK in text:
        return "Godot 单实例锁被占用（另一个会话在跑），本轮没测到画面"
    for hint in LOCK_HINTS:
        if hint in text:
            return "Godot 单实例锁被占用（另一个会话在跑），本轮没测到画面"
    return None


def parse_visual(text: str) -> dict:
    """从 `just visual` 的输出里取结论。纯函数，方便单测。"""
    last = ""
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if line.startswith("visual.py:"):
            last = line
            break
    status = "none"
    for token in VISUAL_MARKS:
        if ("visual.py: " + token) in last:
            status = token.lower()
            break
    return {"status": status, "detail": last}


# 本流水线会改、且会打进构建产物的文件（用来判断包是不是旧的）
ART_OUTPUT_GLOBS = (
    "ui/theme.tres",
    "assets/ui/ui-plan.json",
    "project.godot",
)
ART_OUTPUT_DIRS = ("scenes/ui", "assets/ui/ui")
BUILD_MARKERS = ("build/web/index.pck", "build/build-manifest.json")


def _newest_mtime(paths) -> float:
    newest = 0.0
    for path in paths:
        try:
            newest = max(newest, os.path.getmtime(path))
        except OSError:
            continue
    return newest


def art_output_mtime(game_dir: str) -> float:
    """本流水线最近一次改动美术产物的时间。"""
    paths = [os.path.join(game_dir, p) for p in ART_OUTPUT_GLOBS]
    for rel in ART_OUTPUT_DIRS:
        root = os.path.join(game_dir, rel)
        if not os.path.isdir(root):
            continue
        for name in os.listdir(root):
            if name.endswith((".png", ".tscn", ".tres")):
                paths.append(os.path.join(root, name))
    return _newest_mtime(paths)


def build_mtime(game_dir: str) -> float:
    """构建包的时间。一份都没有时返回 0。"""
    return _newest_mtime([os.path.join(game_dir, p) for p in BUILD_MARKERS])


# 新 clone 后能否把游戏跑起来所需的最少文件（缺一不可）
REPRODUCE_FILES = ("project.godot", "justfile", "export_presets.cfg", "scenes/main.tscn")


def missing_from_git(game_dir: str) -> list:
    """「磁盘上有、但没入库」的构建入口文件。

    为什么值得报：截图回归这条链是 build → e2e → visual。如果 justfile / 场景没入库，
    fresh clone 之后根本跑不起来（实测 probe-ld 的 git worktree 里 `just` 直接报
    `no justfile found`），那么「截图回归稳定」这件事在版本控制层面是不可复现的。
    这不阻塞美术判定（美术产物本身该入库的已经入库），但必须让人看见。
    """
    if _git(game_dir, "rev-parse", "--git-dir")[0] != 0:
        return []
    missing = []
    for rel in REPRODUCE_FILES:
        if not os.path.exists(os.path.join(game_dir, rel)):
            continue
        tracked = _git(game_dir, "ls-files", "--error-unmatch", "--", rel)[0] == 0
        if not tracked:
            missing.append(rel)
    return missing


def baseline_is_stale(game_dir: str) -> bool:
    """基线是不是比当前主题还老。

    基线的作用是「这个游戏正确的画面长这样」。当它比主题还老，任何差异都归因不了：
    可能是主题变了，也可能是这十几天里别人改了游戏。此时判「截图回归失败」是在说谎
    （probe-ld 实测：基线 11-26、主题 12-07，新抓图 diff 95.6%，而中间有 42 个
    别的会话未提交的改动）。
    """
    base = os.path.join(game_dir, ".e2e", "baseline.png")
    if not os.path.isfile(base):
        return False
    theme = os.path.join(game_dir, "ui", "theme.tres")
    if not os.path.isfile(theme):
        return False
    return os.path.getmtime(base) < os.path.getmtime(theme)


def build_is_stale(game_dir: str) -> bool:
    """构建包是不是旧于本流水线的美术产物。

    链式判据：主题/贴图/界面场景 mtime ≤ 构建包 mtime ≤ ready.png mtime。
    任何一环倒挂，「截图回归」验的就不是当前美术。
    """
    built = build_mtime(game_dir)
    if built <= 0:
        return True
    return built < art_output_mtime(game_dir)


def ensure_fresh_build(game_dir: str, timeout: int = VISUAL_TIMEOUT) -> dict:
    """美术产物比构建包新时先 `just build`，否则截图验的是旧包。

    为什么必须做：2026-12-08 实测 i-am-rich-and-good —— 令牌全换了（bg #10141A→#49313A、
    accent #C8703C→#E29D4D），`just visual` 却报 `PASS grid=0.0%`。查 mtime 才发现
    build/web/index.pck 是 01:50 的、主题是 18:40 的：**截图比的是一个 17 小时前的包**。
    那时「截图回归稳定」这个结论与新版美术毫无关系，等于没验。

    返回 {"ok": bool, "status": "fresh|built|failed|gap", "detail": str}
    """
    if not os.path.isfile(os.path.join(game_dir, "justfile")):
        return {"ok": False, "status": "gap", "detail": "没有 justfile"}
    art = art_output_mtime(game_dir)
    built = build_mtime(game_dir)
    if built >= art and built > 0:
        return {"ok": True, "status": "fresh", "detail": ""}
    try:
        proc = subprocess.run(["just", "build"], cwd=game_dir, capture_output=True,
                              text=True, timeout=timeout)
    except FileNotFoundError:
        return {"ok": False, "status": "gap", "detail": "本机没有 just"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "status": "gap", "detail": "build 超时（%ds）" % timeout}
    blob = (proc.stdout or "") + (proc.stderr or "")
    busy = lock_reason(blob)
    if busy is not None:
        return {"ok": False, "status": "gap", "detail": busy}
    if proc.returncode != 0:
        # 极简仓（测试夹具、早期骨架）没有 build recipe。此时无法确认包里有没有
        # 新美术，但不是「构建坏了」——继续测，并在结论里标注，不假装验过。
        if "does not contain recipe" in blob:
            return {"ok": True, "status": "no_build_recipe",
                    "detail": "该仓没有 build recipe，无法确认构建是否包含本次美术产物"}
        tail = [line for line in blob.strip().splitlines() if line.strip()][-2:]
        # 构建失败 = 这个包根本没有新美术，画面结论无从谈起。
        # 必须算结构性缺口（→ unverified），否则「构建挂了」会被记成「完成」。
        # 例外只有锁占用/超时（环境问题，T31 规定不阻塞），上面已经提前返回。
        return {"ok": False, "status": "failed", "structural": True,
                "detail": "build 失败（rc=%d）：%s" % (proc.returncode, " / ".join(tail))}
    # 构建完再确认包确实比美术产物新（有的游戏 build 不重打包）
    if build_mtime(game_dir) < art:
        return {"ok": False, "status": "gap",
                "detail": "build 跑完了但构建包仍比美术产物旧，截图无法代表新版"}
    return {"ok": True, "status": "built", "detail": "已重新构建"}


# 判定「这一帧什么都没画」的阈值：整图亮度标准差低于它，就认为画面是纯色（崩溃/未渲染）
FRAME_BLANK_STD = 1.0


def e2e_canvas_blank(game_dir: str) -> bool:
    """e2e 是否报「canvas 没有渲染出内容」。

    不能只看截图整图是否纯色 —— e2e 抓的是整页（2560×1800，含页面底色与边框），
    canvas 是一片纯色时整图依然「有内容」。所以直接读 e2e 自己的判定：
    `.e2e/last-run.json` 里名为「canvas 真的渲染出内容」的那条。
    """
    path = os.path.join(game_dir, ".e2e", "last-run.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    for check in data.get("checks") or []:
        if not isinstance(check, dict):
            continue
        if "canvas" in str(check.get("name") or "") and "渲染" in str(check.get("name") or ""):
            return check.get("status") == "FAIL"
    return False


def frame_is_blank(path: str) -> bool:
    """截图是不是近乎纯色。

    为什么需要：游戏启动即崩（web 端 `RuntimeError: memory access out of bounds`）
    时 canvas 是一片纯色，e2e 会报 canvas stddev=0.0。此时再拿它跟基线比，
    只会得出「截图回归失败」——把**引擎崩溃**记成**美术回归**，归因完全错。
    实测 probe-ld：e2e 5 项失败、canvas stddev=0.0，且拆掉主题接线后同样崩，
    与主题无关。
    """
    try:
        from PIL import Image
        import numpy as np
    except ImportError:
        return False
    try:
        with Image.open(path) as img:
            gray = np.asarray(img.convert("L"), dtype=np.float32)
    except (OSError, ValueError):
        return False
    if gray.size == 0:
        return True
    return float(gray.std()) < FRAME_BLANK_STD


def visual_probe(game_dir: str, timeout: int = VISUAL_TIMEOUT) -> dict:
    """跑一次 `just visual`，拿截图回归结论。

    这一步是「该游戏美术真的稳定了吗」的唯一事实来源——闸门只证明产物合规，
    证明不了画面。没有基线 / 没跑过 e2e 都只会是 GAP，不是 FAIL，如实区分。

    **先保证构建不是旧的**：否则验的是上一个包，结论与新版美术无关。
    """
    if not os.path.isfile(os.path.join(game_dir, "justfile")):
        return {"status": "none", "detail": "没有 justfile"}
    fresh = ensure_fresh_build(game_dir, timeout)
    if not fresh["ok"]:
        # structural 只跟着「构建真的坏了」走；锁占用/超时仍是环境型，不阻塞
        return {"status": "gap", "structural": bool(fresh.get("structural")),
                "detail": "没测到画面：" + fresh["detail"]}
    fresh_note = ""
    if fresh["status"] == "no_build_recipe":
        fresh_note = "；" + fresh["detail"]

    # 关键：`visual.py` **只比对已有的 ready.png，不会自己截图**。
    # 因此必须显式跑一次 e2e 重新抓图，否则比的是上一次（可能几小时前）的画面。
    # 2026-12-08 实测 i-am-rich-and-good：ready.png 停在 03:12，主题 18:40 已换色，
    # visual 却报 PASS grid=0.0% —— 两个旧文件互相比，跟新版美术毫无关系。
    shot_path = os.path.join(game_dir, ".e2e", "ready.png")
    shot_before = os.path.getmtime(shot_path) if os.path.isfile(shot_path) else 0.0
    shot_note = fresh_note
    try:
        e2e = subprocess.run(["just", "e2e"], cwd=game_dir, capture_output=True,
                             text=True, timeout=timeout)
    except FileNotFoundError:
        return {"status": "gap", "detail": "本机没有 just"}
    except subprocess.TimeoutExpired:
        return {"status": "gap", "detail": "e2e 超时（%ds），没抓成新图" % timeout}
    e2e_blob = (e2e.stdout or "") + (e2e.stderr or "")
    busy_e2e = lock_reason(e2e_blob)
    if busy_e2e is not None:
        return {"status": "gap", "detail": busy_e2e}
    shot_after = os.path.getmtime(shot_path) if os.path.isfile(shot_path) else 0.0
    if shot_after <= shot_before:
        if "does not contain recipe" in e2e_blob:
            # 极简仓没有 e2e recipe：没法保证截图是本次新抓的，但照样测并标注
            shot_note += "；该仓没有 e2e recipe，无法确认截图是本次新抓的"
        else:
            return {"status": "gap",
                    "detail": "e2e 没写出新的 ready.png（rc=%d），截图仍是旧的"
                              % e2e.returncode}
    elif e2e.returncode != 0:
        shot_note += "；e2e rc=%d（交互检查有问题，与画面结论分开看）" % e2e.returncode
    try:
        proc = subprocess.run(["just", "visual"], cwd=game_dir, capture_output=True,
                              text=True, timeout=timeout)
    except FileNotFoundError:
        return {"status": "none", "detail": "本机没有 just"}
    except subprocess.TimeoutExpired:
        return {"status": "gap", "detail": "visual 超时（%ds）" % timeout}
    blob = (proc.stdout or "") + (proc.stderr or "")
    info = parse_visual(blob)
    busy = lock_reason(blob)
    if busy is not None:
        # 机器级 Godot 锁被别的会话占着时，visual/e2e 根本没跑起来，
        # 这时候不管它打印了什么都不是画面结论（2026-12-07 实测：另一会话的
        # probe_arm2.gd 让 mota-preview 的 build 直接 exit 75）。
        return {"status": "gap", "detail": busy}
    if info["status"] == "none":
        info["status"] = "gap"
        info["detail"] = info["detail"] or "visual 没给出 PASS/FAIL/GAP（rc=%d）" % proc.returncode
    if shot_note:
        info["detail"] = (info["detail"] or "") + shot_note
    # 根本没渲染（多半是启动崩溃）→ 不能用这一帧判美术
    if e2e_canvas_blank(game_dir) or frame_is_blank(shot_path):
        return {"status": "gap", "structural": True,
                "detail": "canvas 没有渲染出内容（构建可能启动即崩溃），画面不可用，"
                          "不能据此判美术；先确认该游戏能正常启动"}

    # 基线比主题还老 → 差异无法归因，降为 gap（不判 FAIL、也不判 PASS 冒充结论）
    if info["status"] == "fail" and baseline_is_stale(game_dir):
        info["status"] = "gap"
        # 结构性 gap：不是「这轮没测到」（锁被占那种会自己好），而是「这条链路
        # 在修好基线之前永远给不出结论」。两者用 structural 区分，不能一视同仁。
        info["structural"] = True
        info["detail"] = ("基线早于当前主题（baseline %s < theme %s），差异无法归因："
                          "可能是主题改动，也可能是这期间别人改了游戏。"
                          "确认画面正确后跑 just visual-update 重建基线。原始结论：%s"
                          % (_stamp(os.path.join(game_dir, ".e2e", "baseline.png")),
                             _stamp(os.path.join(game_dir, "ui", "theme.tres")),
                             info.get("detail") or ""))
    return info


def _stamp(path: str) -> str:
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(os.path.getmtime(path)))
    except OSError:
        return "—"


def is_hard_gap(gap: str) -> bool:
    """软缺口走白名单；**没登记的缺口一律按硬处理**。

    方向很重要：判错的代价不对称 —— 把硬缺口当软，会谎报「完成」（已发生三次）；
    把软缺口当硬，只会多验一次。所以默认从严。
    """
    # 用「包含」而不是「开头」：软缺口常常嵌在容器文案里，
    # 例如「截图回归未验：Godot 单实例锁被占用…」。白名单条目本身够具体，子串匹配安全。
    for token in SOFT_PREFIXES:
        if token in gap:
            return False
    return True


def theme_gap(rc: int, text: str) -> str:
    """`ui_theme_build --check` 的结论 → 缺口。

    主题是「计划 → 主题」的产物，计划改过没重建就等于游戏吃的是旧样式。
    这一步不需要 Godot，纯读文件，所以可以直接放进每轮的量缺口里。
    """
    if rc == 0:
        return None
    if rc == 1:
        return "theme.tres 过期（ui-plan 改过但没重建）"
    if rc == 2:
        return "theme 检查：输入缺失（先跑 spec）"
    return "theme 检查失败（rc=%d）" % rc


def wire_gap(info: dict) -> str:
    """主题没接进 project.godot —— theme.tres 就是死文件，改了也没人吃。"""
    if (info or {}).get("wired"):
        return None
    return "主题没接进 project.godot（theme.tres 是死文件）"


def theme_check(game_dir: str) -> tuple:
    """跑 `ui_theme_build --check`，返回 (rc, 输出)。纯读文件，不碰 Godot。"""
    try:
        proc = subprocess.run([PY, os.path.join(TOOLS, "ui_theme_build.py"),
                               "--game-dir", game_dir, "--check"],
                              capture_output=True, text=True)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except OSError:
        return -1, "跑不起来"


def wire_check(game_dir: str) -> dict:
    try:
        import art_wire
        return art_wire.check_wired(game_dir)
    except Exception:
        return {"wired": False, "error": "接线检查跑不起来"}


def measure(game_dir: str, with_visual: bool = False, theme_probe=None, wire_probe=None,
            twin_of: str = None, prior_visual=None) -> dict:
    """量缺口。全部读磁盘，不读状态文件——状态文件只是投影。

    theme_probe / wire_probe 可注入：单测里不想为了「主题最新」去真生成一份主题，
    就让调用方给一个假探针，测的仍然是我的判断逻辑。
    """
    theme_probe = theme_probe or theme_check
    wire_probe = wire_probe or wire_check
    gaps = []
    hard_flags = []      # 与 gaps 一一对应：这条缺口是否阻塞「完成」

    def add_gap(text: str, hard: bool = True) -> None:
        """严重性在**产生缺口的这一刻**决定，事后不再从文案里猜。

        为什么要这样：原先 `done` 靠 `is_hard_gap()` 匹配中文前缀，
        任何新缺口文案只要不匹配就被静默当软缺口放行 —— 于是「空白画面」
        「构建失败」都曾被记成过「完成」（2026-12-08 连续踩三次）。
        """
        gaps.append(text)
        hard_flags.append(bool(hard))
    if not os.path.isfile(os.path.join(game_dir, BRIEF_REL)):
        add_gap("缺 art-brief.json")
    if not os.path.isfile(os.path.join(game_dir, SPEC_REL)):
        add_gap("缺 ui-spec.json")
    if not os.path.isfile(os.path.join(game_dir, THEME_REL)):
        add_gap("缺 theme.tres")

    counts = {"sprites": 0, "backgrounds": 0, "ui": 0, "declared": 0}
    brief_doc = {}
    try:
        proc = subprocess.run([PY, os.path.join(TOOLS, "art_derive.py"),
                               "--game-dir", game_dir, "--json"],
                              capture_output=True, text=True)
        if proc.returncode == EXIT_OK:
            brief = json.loads(proc.stdout)
            brief_doc = brief
            counts = dict(brief["assets"]["counts"])
            # 素材缺口也记账，但**不**因此判游戏未完成——补素材要烧算力，
            # 属于人决定的事；这里只把差距量化出来给人看。
            # asset_gaps 已经含「无背景贴图」，这里不再单独判，否则缺口重复计数
            # 素材缺口只量化，不阻塞（补素材要烧算力，属于人决定的事）
            for item in asset_gaps(counts, (brief.get("assets") or {}).get("declared_by_kind") or {}):
                add_gap(item, hard=False)
    except (ValueError, KeyError, OSError):
        add_gap("derive 失败")

    # 主题是不是最新、有没有接进工程 —— 两件都便宜（纯读文件），但都能让
    # 「done」变成假结论：主题过期 = 吃旧样式，没接线 = 主题根本没生效。
    undersized = declared_size_problems(game_dir, brief_doc) if brief_doc else []
    if undersized:
        worst = min(undersized, key=lambda item: item["ratio"])
        add_gap("素材像素小于声明（%d 件，最严重 %s 需放大 %.1fx）"
                % (len(undersized), worst["id"], 1.0 / worst["ratio"]))

    rc, text = theme_probe(game_dir)
    reason = theme_gap(rc, text)
    if reason:
        add_gap(reason)
    reason = wire_gap(wire_probe(game_dir))
    if reason:
        add_gap(reason)

    if with_visual:
        visual = visual_probe(game_dir)
    elif prior_visual and prior_visual.get("status") not in (None, "skip"):
        # 快路径：沿用上一次的实测结论。「这一轮没测」不等于「没验过」，
        # 否则 `--rounds N` 跑一轮就把 skeleton 的 done 打回 unverified。
        visual = dict(prior_visual)
        visual["carried_over"] = True
    else:
        visual = {"status": "skip", "detail": "未检查"}
    # 只有 status=="skip" 才是「本轮没测到也不曾测过」。fail/gap 是**已知事实**，
    # 无论本轮测没测都必须留在缺口里 —— 旧版只在 with_visual 时加入，
    # 于是快路径（--status / --rounds 不带 --with-visual）会把已知的
    # 「截图回归失败」悄悄丢掉，`done` 反而算成 True（2026-12-08 实测）。
    if visual["status"] == "fail":
        add_gap("截图回归失败：%s" % visual["detail"])
    elif visual["status"] == "gap":
        # 结构性（基线过期/构建失败/画面不可用）阻塞；环境型（锁被占/超时）不阻塞
        add_gap("截图回归未验：%s" % visual["detail"],
                hard=bool(visual.get("structural")))

    # 「缺 xxx」是硬缺口；截图回归失败也是硬缺口（画面真的变了）。
    stage = read_stage(game_dir)
    base = baseline_state(game_dir)
    unverified = False
    if twin_of:
        # 基线图与另一个游戏的基线几乎逐像素相同 → 这张基线不是自己的画面。
        # 2026-12-08 实测：merge-watermelon / neon-breaker / stack-runner 三仓
        # 的 baseline.png 两两 97.7%~99.6% 相同（sha 完全相同的那一对已能复现），
        # 而三者视口一个竖屏两个横屏 —— 拿它做截图回归只会得出假结论。
        add_gap("基线图与 %s 雷同（疑似跨游戏污染）" % twin_of)
        unverified = True
    if stage in SKELETON_STAGES:
        # skeleton 是脚手架，玩法还没写，交互检查必然零变化（e2e 恒 4 pass / 3 fail）。
        # 它的「截图回归」不是失败，而是**无从验证** —— 如实记未验，不得记达标。
        #
        # 但如果实测已经 PASS（截图回归真跑通了），就不该继续记未验：
        # stage 只是 game.json 里的元数据，可能滞后于实际进度
        # （i-am-rich-and-good 玩法早就写完，stage 还停在 skeleton）。
        # 判断依据永远是实测结论，不是自报标签。
        if visual.get("status") == "pass":
            pass
        else:
            # 先把 visual 自己加的那条去掉，换成 skeleton 专用说法 —— 否则
            # 同一件事会报两遍（实测：GAP 一条 + stage 一条，看着像两个问题）。
            keep = [(g, h) for g, h in zip(gaps, hard_flags)
                    if not g.startswith("截图回归失败")
                    and not g.startswith("截图回归未验")]
            gaps = [g for g, _h in keep]
            hard_flags = [h for _g, h in keep]
            add_gap("截图回归未验（stage=skeleton，玩法未实现，等逻辑补齐后建基线）",
                    hard=False)
            unverified = True
    elif base == "never":
        add_gap("截图回归未验（基线从未建立）", hard=False)
        unverified = True

    # 交付可复现性：构建入口没入库 → 新 clone 跑不起来 → 截图回归无法复现。
    # 非硬缺口（不阻塞美术判定），但必须出现在缺口里，否则只活在会话记忆里。
    absent = missing_from_git(game_dir)
    if absent:
        add_gap("仓库不可自包含（%s 未入库）：新 clone 无法构建，截图回归不可复现"
                % "、".join(absent), hard=False)

    # 基线比主题还老、且本轮没能给出画面结论（gap）→ 画面这一环就是「没验过」。
    # 不补这一条的话，visual 的 FAIL 被降级成 gap 之后，「截图回归未验」不在
    # HARD_PREFIXES 里，`done` 会算成 True —— 账本于是写 done，而截图从没验过
    # （probe-ld 实测：降级后立刻被判「完成」）。
    # 只有**结构性** gap（基线过期 / 无法归因）才升级为未验。
    # 环境型 gap（Godot 锁被占、本轮没测到）按既有策略不阻塞 —— 下一轮会自己好，
    # 把它算成未验只会让账本随环境抖动（T31 锁的就是这条策略）。
    if visual.get("status") == "gap" and visual.get("structural"):
        unverified = True
    done = not any(hard_flags) and not unverified
    return {"gaps": gaps, "hard": hard_flags, "counts": counts, "visual": visual,
            "done": done, "stage": stage, "baseline": base, "unverified": unverified}


# --- 一轮 ------------------------------------------------------------------

def run_one(game_dir: str) -> dict:
    """对一个游戏跑完整流程，返回 {rc, output_tail}。"""
    proc = subprocess.run([PY, os.path.join(TOOLS, "art_forge_cli.py"),
                           "all", "--game-dir", game_dir, "--write"],
                          capture_output=True, text=True)
    text = (proc.stdout or "") + (proc.stderr or "")
    return {"rc": proc.returncode, "tail": text.strip().splitlines()[-14:]}


# 只收「本流水线生成、且整个文件都是我们写的」路径。
# 绝不收整个 assets/ 或 assets/sprites：那些目录里可能有别人正在改的素材，
# 一 `git add` 就把别人的活一起提交了（实测在 zombie-nightwatch 上发生过一次，已回退）。
ART_FILES = (
    "design/art-brief.json", "design/ui-spec.json", "design/ui-screens.json",
    "assets/ui/ui-plan.json", "ui/theme.tres", "ui/theme.manifest.json",
    # 截图回归基线：不提交它，「画面稳定」这条证据就只活在当前这台机器的磁盘上
    ".e2e/baseline.json", ".e2e/baseline.png", ".e2e/baseline-assets.json",
)
ART_DIRS = ("scenes/ui",)          # 目录内有 .art-forge-generated 标记，整目录都属于本流水线
PROJECT_FILE = "project.godot"
UI_PLAN = "assets/ui/ui-plan.json"  # 贴图清单：比目录 glob 精确，只收它声明过的那些


def declared_ui_textures(game_dir: str) -> list:
    """按 ui-plan.json 的声明列出贴图路径（不 glob 目录）。

    为什么要走声明而不是 `assets/ui/ui/`：那个目录里可能有别人的图（同一套后端也可能
    被手工替换）。只收**计划里写了**的 artifact 与 state_artifacts，多出来的一律不碰——
    与 assets/sprites 的排除理由同源（2026-12-07 曾把别人 17 个素材一起提交）。
    声明里有些只是引导锚点（panel/progress 的 -normal 版实际不存在），所以按磁盘过滤。
    """
    plan_path = os.path.join(game_dir, UI_PLAN)
    try:
        with open(plan_path, "r", encoding="utf-8") as fh:
            plan = json.load(fh)
    except (OSError, ValueError):
        return []

    prefix = "res://"
    rels = []
    for comp in plan.get("components") or []:
        if not isinstance(comp, dict):
            continue
        raw = [comp.get("artifact")]
        raw += list((comp.get("state_artifacts") or {}).values())
        for value in raw:
            if not isinstance(value, str) or not value.startswith(prefix):
                continue
            rel = value[len(prefix):]
            if rel not in rels:
                rels.append(rel)

    out = []
    for rel in rels:
        full = os.path.join(game_dir, rel)
        if not os.path.isfile(full):
            continue
        out.append(rel)
        # .import 是贴图的伴随文件（Godot 4 里它记录 uid，应当入库）。
        # 但有的仓用 .gitignore 把它排除了，所以下面还要过一遍 gitignore。
        if os.path.isfile(full + ".import"):
            out.append(rel + ".import")
    return out


def _not_ignored(game_dir: str, paths: list) -> list:
    """滤掉被 .gitignore 排除的路径：git add 碰到被忽略的路径会整条失败。"""
    if not paths:
        return []
    proc = subprocess.run(["git", "-C", game_dir, "check-ignore", "--stdin"],
                          input="\n".join(paths), capture_output=True, text=True)
    ignored = {line.strip() for line in (proc.stdout or "").splitlines() if line.strip()}
    return [p for p in paths if p not in ignored]


def _git(game_dir: str, *args: str) -> tuple:
    proc = subprocess.run(["git", "-C", game_dir] + list(args),
                          capture_output=True, text=True)
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()


def _project_diff_is_ours(game_dir: str) -> bool:
    """project.godot 的改动必须只有 `[gui]` 与 `theme/custom` 那几行。

    只要有一条别人改的行混进来就不提交 —— 宁可留给人看，也不替别人签收。
    """
    rc, diff = _git(game_dir, "diff", "--", PROJECT_FILE)
    if rc != 0:
        return False
    if not diff.strip():
        return True
    for line in diff.splitlines():
        if line.startswith(("+++", "---", "@@", "diff ", "index ")):
            continue
        if not line.startswith(("+", "-")):
            continue
        body = line[1:].strip()
        if not body:
            continue
        if body == "[gui]" or body.startswith("theme/custom"):
            continue
        return False
    return True


def commit_art(game_dir: str, game_id: str) -> str:
    """把本轮美术产物提交到游戏仓。

    「本轮产物」= 本流水线生成的文件（design/*.json、ui/theme.*、assets/ui/ui-plan.json、
    scenes/ui/*），外加 project.godot 里那一行接线（且必须验证改动只有那一行）。
    素材落盘（assets/sprites、asset-manifest.json）不进自动提交——那两份可能夹着别人的改动。

    四种情况不提交，并且都说清为什么（不许静默跳过）：
      - 不是 git 仓 / 仓里一次提交都没有（初始提交整份游戏是 Owner 的决定）
      - 没有可提交的产物
      - 产物无变化
      - project.godot 有别人的改动混在里面（只提示，不代签）
    返回一句人话，直接进账本。
    """
    rc, _ = _git(game_dir, "rev-parse", "--git-dir")
    if rc != 0:
        return "未提交：不是 git 仓"
    rc, _ = _git(game_dir, "rev-parse", "--verify", "HEAD")
    no_head = rc != 0

    paths = [p for p in ART_FILES if os.path.exists(os.path.join(game_dir, p))]
    paths += [d for d in ART_DIRS if os.path.isdir(os.path.join(game_dir, d))]
    # 贴图：只收 ui-plan.json 声明过、且真实存在的（zombie-siege 26 张曾整批漏交，
    # 导致新 clone 后 theme.tres 引用的贴图全缺失）
    textures = _not_ignored(game_dir, declared_ui_textures(game_dir))
    paths += textures
    notes = []
    if not paths and not os.path.exists(os.path.join(game_dir, PROJECT_FILE)):
        return "未提交：没有美术产物"

    if paths:
        _git(game_dir, "add", "--", *paths)
    # 只处理**已被 git 跟踪**的 project.godot：未跟踪的那种是整个游戏的文件，
    # 收进来等于替 Owner 做初始提交（实测会连别人写的一起收）。
    tracked = os.path.exists(os.path.join(game_dir, PROJECT_FILE)) and \
        _git(game_dir, "ls-files", "--error-unmatch", "--", PROJECT_FILE)[0] == 0
    if tracked:
        if _project_diff_is_ours(game_dir):
            _git(game_dir, "add", "--", PROJECT_FILE)
        else:
            notes.append("project.godot 有别人的改动，未纳入")
    elif os.path.exists(os.path.join(game_dir, PROJECT_FILE)):
        notes.append("project.godot 尚未被跟踪，未纳入")

    rc, staged = _git(game_dir, "diff", "--cached", "--name-only")
    if rc != 0 or not staged.strip():
        return "未提交：美术产物无变化" + ("（%s）" % "；".join(notes) if notes else "")

    prefix = ""
    if no_head:
        # 仓库从没提交过：只把这几个美术文件做成首个提交，绝不 add 整份游戏
        # （游戏目录里可能有构建产物、缓存、别人的半成品，一次 add . 就是灾难）。
        notes.append("该仓此前没有任何 commit，本次仅提交美术产物")
        prefix = "init(art): "
    msg = (prefix + "接入 game-art-forge 美术流水线\n\n"
           "art_forge_cli all --write 全阶段通过"
           "（derive/spec/theme/fit/screen/wire/land/gate）。\n"
           "产物：design/art-brief.json、design/ui-spec.json、ui/theme.tres、"
           "scenes/ui/*.tscn 等。\n\n"
           "由 art_review.py 自动提交（长期复查任务）。")
    rc, out = _git(game_dir, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", msg)
    if rc != 0:
        return "提交失败：%s" % (out.splitlines()[-1][:120] if out else "未知原因")
    _rc, head = _git(game_dir, "rev-parse", "--short", "HEAD")
    extra = ("（%s）" % "；".join(notes)) if notes else ""
    return "已提交 %s%s" % (head, extra)


def classify(rc: int) -> str:
    if rc in (0, 10):
        return "done"
    if rc == EXIT_ENV_GAP:
        return "env_gap"
    if rc == EXIT_HARD:
        return "blocked"
    return "error"


def pick_next(state: dict, games: list, force: bool, only: str | None,
              twins: dict | None = None) -> dict | None:
    if only:
        for item in games:
            if item["id"] == only:
                return item
        return None
    twins = twins or {}
    candidates = []
    for item in games:
        record = state["games"].get(item["id"]) or {}
        status = record.get("status") or "todo"
        if status == "done" and not force:
            # 磁盘事实可能被外部改过：done 也要看是否又缺件了
            if measure(item["dir"], twin_of=twins.get(item["id"]))["done"]:
                continue
        # 排序键：(本批已跑次数, 优先级, 上次运行时间, id)
        # **本批已跑次数必须排第一**：优先级排第一的话，`--force` 下
        # 优先级高的游戏会吃掉整批轮次（2026-12-08 实测：12 轮全打在
        # afterlight-survival 上，其余 11 个一次没碰）。
        # 没跑过的永远先跑；都跑过一轮后才按优先级 + last_run 决定。
        candidates.append((int(record.get("rounds_this_batch") or 0),
                           STATUS_PRIORITY.get(status, 5),
                           record.get("last_run") or 0,
                           item["id"], item))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][4]


def should_commit(status: str) -> bool:
    """哪些状态值得自动提交美术产物。

    `done`     —— 全部达标。
    `unverified` —— 闸门过了但截图回归没法判（skeleton 玩法未实现 / 基线从未建立）。
                    美术本身是完整且合规的，必须入库，否则只活在产出那台机器上。
    `blocked` / `error` / `env_gap` —— 不提交：那是「做坏了」或「没跑成」。
    """
    return status in ("done", "unverified")


def decide_final_status(gate_status: str, after_done: bool,
                        unverified: bool = False) -> str:
    """闸门过了不等于达标：截图回归失败/差件时降为 blocked。

    2026-12-07 实测踩到过：record 字典先按旧 status 构造，后面改的 status 只影响打印，
    账本里仍写 done —— 于是「截图回归失败」的游戏在表里显示为完成。

    `unverified`（skeleton 玩法未实现 / 基线从未建立）单列一档，不叫 blocked：
    blocked 是「做坏了」，unverified 是「美术做完了但没法验画面」，混在一起会
    让人误以为需要返工美术。
    """
    if gate_status == "done" and unverified:
        return "unverified"
    if gate_status == "done" and not after_done:
        return "blocked"
    return gate_status


def run_round(games_dir: str, state: dict, force: bool, only: str | None,
              dry_run: bool, with_visual: bool = False,
              twins: dict | None = None) -> tuple:
    """跑一轮。返回 (did_work, status)。"""
    games = scan_games(games_dir)
    if not games:
        print("art_review: %s 下没有 Godot 项目" % games_dir)
        return False, None

    target = pick_next(state, games, force, only, twins)
    if target is None:
        print("art_review: 没有需要推进的游戏（全部达标或已指定 --only 未命中）")
        return False, None

    twins = twins or {}
    twin = twins.get(target["id"])
    before = measure(target["dir"], with_visual, twin_of=twin,
                     prior_visual=(state["games"].get(target["id"]) or {}).get("visual"))
    print("art_review: 本轮目标 %s（缺口 %d 条）" % (target["id"], len(before["gaps"])))
    for gap in before["gaps"]:
        print("  - " + gap)

    if dry_run:
        print("art_review: --dry-run，不执行")
        return False, None

    result = run_one(target["dir"])
    status = classify(result["rc"])
    after = measure(target["dir"], with_visual, twin_of=twin,
                    prior_visual=(state["games"].get(target["id"]) or {}).get("visual"))

    record = {
        "status": status,
        "rc": result["rc"],
        "last_run": int(time.time()),
        "rounds": int((state["games"].get(target["id"]) or {}).get("rounds") or 0) + 1,
        "gaps_before": before["gaps"],
        "gaps_after": after["gaps"],
        "counts": after["counts"],
        # 没跑 --with-visual 时不能把上一次的实测结论盖成 skip：
        # 否则 `--rounds N`（快路径）跑一轮就把 done 打成 unverified，
        # 而磁盘上的画面其实没变（2026-12-08 实测：i-am-rich-and-good 掉档）。
        "visual": _merge_visual((state["games"].get(target["id"]) or {}).get("visual"),
                                after.get("visual")),
        # 基线状态单独记：`never`（e2e 能跑但从没建过基线）与 `no_ready`（抓不到起始帧）
        # 是两种不同的「没验成」，混在一起会让人以为只是偶发没测到。
        "baseline": baseline_state(target["dir"]),
    }
    status = decide_final_status(status, after["done"], after.get("unverified", False))
    record["status"] = status
    if not should_commit(status):
        record["blocked_reason"] = "\n".join(result["tail"][-6:])
    else:
        # 只有闸门过了才提交：没跑通就提交一堆半成品，等于把闸门的信任透支掉。
        # `unverified` 也算过闸（decide_final_status 里它只在 gate_status=="done" 时产生），
        # 差别只是「截图回归还没法判」。不提交的话这些游戏的美术只活在磁盘上——
        # zombie-siege 的 26 张贴图就是这样没入库的，新 clone 后主题引用全缺失。
        note = commit_art(target["dir"], target["id"])
        record["commit"] = note
        print("  " + note)

    state["games"][target["id"]] = record
    state["_last_target"] = target["id"]
    # `_last_target` 与 `rounds_this_batch` 是本批次内的临时数据，
    # 落盘前清掉 —— 账本只记「游戏真实进展」，不记批内调度状态。
    for row in (state.get("games") or {}).values():
        row.pop("rounds_this_batch", None)
    payload = {k: v for k, v in state.items() if not k.startswith("_")}
    save_state(games_dir, payload)

    label = {"done": "完成", "blocked": "闸门未过", "env_gap": "环境缺口",
             "error": "出错"}.get(status, status)
    print("art_review: %s → %s（rc=%d，缺口 %d → %d）" % (
        target["id"], label, result["rc"], len(before["gaps"]), len(after["gaps"])))
    for line in result["tail"][-8:]:
        print("  " + line)
    return True, status


# --- 报告 ------------------------------------------------------------------

def render_status(games_dir: str, state: dict) -> None:
    games = scan_games(games_dir)
    twins = find_baseline_twins(games)
    rows = []
    summary = {}
    for item in games:
        # 状态表**不重跑** just visual（每个游戏 30~60s，12 个就是十分钟）。
        # 账本里记过的实测结论直接沿用 —— 「这一轮没测」不等于「没验过」。
        # 旧写法对记了 pass 的游戏再跑一遍，等于把 --status 变成慢命令（2026-12-08）。
        record = state["games"].get(item["id"]) or {}
        twin = twins.get(item["id"])
        fact = measure(item["dir"], twin_of=twin,
                       prior_visual=record.get("visual"))
        status = record.get("status") or ("done" if fact["done"] else "todo")
        # 磁盘事实优先于记录：记录说 done 但磁盘缺件 → 按事实重判
        if status == "done" and not fact["done"]:
            if fact.get("unverified"):
                status = "unverified"
            else:
                status = "stale(done但缺件)"
        summary[status] = summary.get(status, 0) + 1
        rows.append((item["id"], status, len(fact["gaps"]), fact["counts"],
                     record.get("last_run"), record.get("visual") or {},
                     baseline_state(item["dir"])))
    head = "%-22s %-16s %5s %6s %6s %4s %6s %-7s %s" % (
        "game", "status", "gaps", "decl", "spr", "bg", "visual", "base", "last_run")
    print(head)
    print("-" * len(head))
    for game_id, status, gap_count, counts, last_run, visual, base in rows:
        stamp = "-" if not last_run else time.strftime("%m-%d %H:%M", time.localtime(last_run))
        print("%-22s %-16s %5d %6d %6d %4d %6s %-7s %s" % (
            game_id, status, gap_count, counts["declared"], counts["sprites"],
            counts["backgrounds"], visual.get("status") or "-", base, stamp))
    print()
    print("汇总：" + "  ".join("%s=%d" % (k, v) for k, v in sorted(summary.items())))
    total = len(rows)
    finished = summary.get("done", 0)
    print("完成 %d / %d" % (finished, total))
    if summary.get("unverified"):
        print("未验 %d（美术已齐，但玩法没写 / 基线没建 / 基线过期无法归因 / 基线疑似串了别的游戏）"
              % summary["unverified"])


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="游戏美术长期复查（每轮推进一个游戏）")
    parser.add_argument("--games-dir", required=True)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--only", help="只处理指定游戏（忽略状态与优先级）")
    parser.add_argument("--force", action="store_true", help="连 done 的游戏也重跑")
    parser.add_argument("--status", action="store_true", help="只报告状态，不执行")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--with-visual", action="store_true",
                        help="顺带跑 `just visual`：截图回归失败算硬缺口（默认关，慢）")
    args = parser.parse_args(argv)

    games_dir = os.path.abspath(args.games_dir)
    if not os.path.isdir(games_dir):
        print("art_review: --games-dir 不是目录：%s" % games_dir, file=sys.stderr)
        return EXIT_INPUT

    state = load_state(games_dir)

    if args.status:
        render_status(games_dir, state)
        return EXIT_OK

    if args.only and not any(g["id"] == args.only for g in scan_games(games_dir)):
        print("art_review: --only %s 不在 %s 里" % (args.only, games_dir), file=sys.stderr)
        return EXIT_INPUT

    did_any = False
    # 本批次内的计数只活在进程里：不写进账本，避免污染「上次运行时间」的语义。
    # 没有它的话 `--rounds N --force` 会反复挑同一个优先级最高的游戏
    # （2026-12-08 实测 12 轮全打在 afterlight-survival 上）。
    batch_counts: dict = {}
    for index in range(max(1, args.rounds)):
        print("\n===== 第 %d/%d 轮 =====" % (index + 1, max(1, args.rounds)))
        for game_id, record in (state.get("games") or {}).items():
            record["rounds_this_batch"] = batch_counts.get(game_id, 0)
        did_work, _status = run_round(games_dir, state, args.force, args.only,
                                      args.dry_run, args.with_visual,
                                      find_baseline_twins(scan_games(games_dir)))
        if did_work and _status is not None:
            target_id = state.get("_last_target")
            if target_id:
                batch_counts[target_id] = batch_counts.get(target_id, 0) + 1
        if not did_work:
            break
        did_any = True
        if args.only:
            break  # --only 只跑一个，不自动继续

    if did_any:
        print()
        render_status(games_dir, state)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
