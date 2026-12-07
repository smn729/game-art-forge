#!/usr/bin/env python3
"""把 game-asset-forge 的 dist 产物落进游戏仓（assets/ + asset-manifest.json）。

为什么需要这一步：forge 的交付物是 `<batch>/dist/{assets/*.png, manifest.json}`，
它只保证「图被批准、双哈希自洽」；而游戏真正吃的是 `assets/<type_dir>/<name>.png`
加上 `assets/asset-manifest.json` 里的登记项（`test/art_test.gd` 就是照这份清单
逐个 `ResourceLoader.exists` 的）。两张清单字段不同，中间不转一次，图永远停在 dist。

## 为什么不自己拷文件

`/Volumes/SeagateDisk/dsh_data/games/_tools/assets.py adopt <game> <staging>` 已经
是「把 producer 清单落进游戏仓」的唯一实现：它自己算 sha256/bytes、按 type 选目录、
按 sha 去重、维护 plan_sha256。这里只做**清单翻译 + 调用**，不复制它的逻辑——
哪天它的目录规则变了，我们跟着变，不会出现两份真相。

## 幂等

`adopt` 每次都会把 `updated_at` 刷成当前时间。为了让「重复跑零漂移」成立，
本模块在 adopt 之后比对「除 updated_at 外一切相同」，相同就把旧字节原样写回。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RUNTIME_PATH = os.path.join(os.path.dirname(HERE), "runtime.json")

FORGE_DIST_REL = os.path.join("assets", "_forge-batches", "dist", "manifest.json")
STAGING_REL = os.path.join("assets", "_forge-staging")
GAME_MANIFEST_REL = os.path.join("assets", "asset-manifest.json")

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_HARD = 30
EXIT_ENV_GAP = 40

# forge 的 kind → 游戏清单的 type（TYPE_DIRS 再据此选 sprites/backgrounds/...）
KIND_TO_TYPE = {
    "static": "sprite",
    "sprite": "sprite",
    "sprite_sheet": "sprite_sheet",
    "vfx": "sprite",
    "background": "background",
    "layered_tower": "sprite",
}


def load_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def dump_json(path: str, payload) -> str:
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    return text


def tools_dir() -> str:
    """定位 games/_tools（assets.py 就在那儿）。

    顺序：环境变量 → 本技能 runtime.json 的 games_tools_dir → game-asset-forge
    runtime.json 的 tools_dir（那边早就是这个键，别再抄一份默认值）→ 空。
    """
    env = os.environ.get("ASSET_TOOLS_DIR") or ""
    if env:
        return env
    rt = load_json(RUNTIME_PATH, {}) or {}
    if rt.get("games_tools_dir"):
        return str(rt["games_tools_dir"])
    forge = (rt.get("game_asset_forge") or {}).get("cli") or ""
    if forge:
        sibling = os.path.join(os.path.dirname(os.path.abspath(os.path.expanduser(forge))),
                               "..", "runtime.json")
        other = load_json(os.path.abspath(sibling), {}) or {}
        if other.get("tools_dir"):
            return str(other["tools_dir"])
    return ""


def translate(dist_manifest: dict, dist_dir: str) -> list:
    """forge dist 清单 → assets.py adopt 认得的 assets[]。"""
    rows = []
    for entry in dist_manifest.get("assets") or []:
        if not isinstance(entry, dict):
            continue
        rel = entry.get("file") or ""
        src = os.path.join(dist_dir, rel) if rel else ""
        if not rel or not os.path.isfile(src):
            continue
        kind = str(entry.get("kind") or "static")
        rows.append({
            "id": entry.get("id"),
            "type": KIND_TO_TYPE.get(kind, "sprite"),
            "kind": kind,
            # adopt 用 staged_path 找源文件；给绝对路径，免得相对 staging 解析出歧义
            "staged_path": os.path.abspath(src),
            "size": {"w": int((entry.get("pixel_size") or [0, 0])[0]),
                     "h": int((entry.get("pixel_size") or [0, 0])[1])},
            "source": {
                "kind": "gen",
                "provider": "comfyui",
                "prompt": "",
                "post": "game-asset-forge: qwen-rgba → 闸门 → 审图 → export",
            },
            "generated_by": "game-asset-forge",
            # 走 AI 生成的一律要披露（R08）
            "disclosure_required": True,
        })
    return rows


def sha256_file(path: str) -> str:
    import hashlib
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def already_landed(manifest_doc, rows) -> bool:
    """每条的 id 与 sha256 都已在游戏清单里 → 不需要再跑 adopt。

    不先挡这一下，adopt 会无条件 copy2 + 刷时间戳 + 重写文件，mtime 必然变，
    「重复跑零漂移」就是假的。
    """
    if not isinstance(manifest_doc, dict):
        return False
    by_id = {row.get("id"): row for row in manifest_doc.get("assets") or []
             if isinstance(row, dict)}
    for row in rows:
        cur = by_id.get(row.get("id"))
        if not cur:
            return False
        if cur.get("sha256") != sha256_file(row["staged_path"]):
            return False
    return True


def _manifest_without_timestamp(payload):
    """抹掉 adopt 每次都会刷新的时间戳，只比较「内容」。

    adopt 刷两个字段：清单顶层的 `updated_at` 和每条的 `added_at`。
    少抹一个，第二次跑就会判成「变了」并写盘，幂等直接破功。
    """
    if not isinstance(payload, dict):
        return payload
    copy = dict(payload)
    copy.pop("updated_at", None)
    assets = copy.get("assets")
    if isinstance(assets, list):
        copy["assets"] = [
            {k: v for k, v in row.items() if k != "added_at"} if isinstance(row, dict) else row
            for row in assets
        ]
    return copy


def land(game_dir: str, write: bool = True) -> dict:
    game_dir = os.path.abspath(game_dir)
    dist_manifest_path = os.path.join(game_dir, FORGE_DIST_REL)
    dist_manifest = load_json(dist_manifest_path, None)
    if not isinstance(dist_manifest, dict):
        return {"ok": False, "exit": EXIT_INPUT,
                "detail": "没找到 forge 产物清单 %s（先跑 forge_cli export）" % FORGE_DIST_REL}

    dist_dir = os.path.dirname(dist_manifest_path)
    rows = translate(dist_manifest, dist_dir)
    if not rows:
        return {"ok": False, "exit": EXIT_INPUT,
                "detail": "forge 清单里没有可用文件（file 字段为空或不存在）"}

    staging = os.path.join(game_dir, STAGING_REL)
    if write:
        os.makedirs(staging, exist_ok=True)
        dump_json(os.path.join(staging, "asset-manifest.json"),
                  {"schema_version": 1, "producer": "game-art-forge art_land.py", "assets": rows})

    tools = tools_dir()
    adopt_py = os.path.join(tools, "assets.py") if tools else ""
    if not adopt_py or not os.path.isfile(adopt_py):
        return {"ok": False, "exit": EXIT_ENV_GAP, "staged": len(rows),
                "detail": "找不到 games/_tools/assets.py（runtime.json tools_dir=%r）" % tools}

    if not write:
        return {"ok": True, "exit": EXIT_OK, "dry_run": True, "staged": len(rows),
                "detail": "%d 件待落盘（--dry-run，未调 adopt）" % len(rows)}

    manifest_path = os.path.join(game_dir, GAME_MANIFEST_REL)
    before_text = None
    before_doc = None
    if os.path.isfile(manifest_path):
        with open(manifest_path, "r", encoding="utf-8") as fh:
            before_text = fh.read()
        before_doc = load_json(manifest_path, None)

    if before_doc is not None and already_landed(before_doc, rows):
        return {"ok": True, "exit": EXIT_OK, "staged": len(rows), "changed": False,
                "detail": "已落盘 %d 件（id 与 sha256 都对得上，跳过 adopt）" % len(rows)}

    proc = subprocess.run([sys.executable, adopt_py, "adopt", game_dir, staging],
                          capture_output=True, text=True)
    text = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        return {"ok": False, "exit": proc.returncode, "staged": len(rows), "detail": text}

    # adopt 无条件刷 updated_at：除掉这一项没别的变化就把旧字节写回，保证幂等
    if before_text is not None and before_doc is not None:
        after_doc = load_json(manifest_path, None)
        if _manifest_without_timestamp(after_doc) == _manifest_without_timestamp(before_doc):
            with open(manifest_path, "r", encoding="utf-8") as fh:
                now_text = fh.read()
            if now_text != before_text:
                tmp = manifest_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(before_text)
                os.replace(tmp, manifest_path)
            return {"ok": True, "exit": EXIT_OK, "staged": len(rows), "changed": False,
                    "detail": text.splitlines()[-1] if text else ""}

    return {"ok": True, "exit": EXIT_OK, "staged": len(rows), "changed": True,
            "detail": text.splitlines()[-1] if text else ""}


def main(argv):
    import argparse
    parser = argparse.ArgumentParser(description="把 forge dist 产物落进游戏仓")
    parser.add_argument("--game-dir", required=True)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    state = land(args.game_dir, write=args.write)
    print("art_land: %s" % state.get("detail", ""))
    return int(state.get("exit", EXIT_HARD))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
