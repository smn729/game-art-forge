#!/usr/bin/env bash
# Resolve a Godot 4 binary and run it under a hard timeout.
#
# Why a timeout: on macOS a Godot fatal error (e.g. a missing main scene, a
# broken import) raises an NSAlert and the process hangs at 0% CPU forever,
# including under --headless. macOS ships no `timeout(1)`, so perl's alarm is
# the portable hammer.
#
# Resolution order (per GODOT_VERSION, default 4.4.1):
#   4.4.1: $GODOT_BIN → $GODOT_BIN_4_4_1 → Godot_4.4.1.app → `godot` on PATH → legacy bundles.
#   4.6.3: $GODOT_BIN_4_6_3 → Godot_4.6.3.app in /Applications → ~/Applications.
#          NEVER falls through to the 4.4.1 chain — a missing 4.6.3 must fail 127.
#   Unknown GODOT_VERSION: exit 2 (config error, never coerced).
#   Any resolution then fails 127 if the resolved .app's Info.plist version != VERSION.
# A missing binary must fail loudly (127), never degrade into a hang.
#
# One-instance discipline (Owner 2026-11-19, hardened 2026-11-23): only ONE Godot
# process may exist on this machine at a time — parallel instances deadlock on
# project/import/editor state. All game projects must obey. Every launch goes
# through godot_lock.py with a **machine-wide** lock file and a ps pre-flight that
# also catches instances opened outside this script; a second launch exits 75.

# Exit codes: wrapped command's own code, 124 on timeout, 75 on lock conflict,
# 127 binary missing, 2 unknown GODOT_VERSION.
set -uo pipefail

TIMEOUT="${GODOT_TIMEOUT:-180}"
VERSION="${GODOT_VERSION:-4.4.1}"

case "$VERSION" in
  4.4.1)
    # 先找「版本明确」的 4.4.1 安装，再退到历史路径（Godot.app 可能已被升级成别的版本，
    # 2026-12-07 实测：Godot.app 变成 4.7.2，于是一个 pin 4.4.1 的游戏静默跑在 4.7.2 上）。
    if [ -n "${GODOT_BIN:-}" ]; then
      BIN="$GODOT_BIN"
    elif [ -n "${GODOT_BIN_4_4_1:-}" ]; then
      BIN="$GODOT_BIN_4_4_1"
    elif [ -x /Applications/Godot_4.4.1.app/Contents/MacOS/Godot ]; then
      BIN=/Applications/Godot_4.4.1.app/Contents/MacOS/Godot
    elif [ -x "$HOME/Applications/Godot_4.4.1.app/Contents/MacOS/Godot" ]; then
      BIN="$HOME/Applications/Godot_4.4.1.app/Contents/MacOS/Godot"
    elif command -v godot >/dev/null 2>&1; then
      BIN="$(command -v godot)"
    elif [ -x /Applications/Godot.app/Contents/MacOS/Godot ]; then
      BIN=/Applications/Godot.app/Contents/MacOS/Godot
    elif [ -x "$HOME/Applications/Godot.app/Contents/MacOS/Godot" ]; then
      BIN="$HOME/Applications/Godot.app/Contents/MacOS/Godot"
    else
      echo "godot.sh: no Godot 4 binary found (tried \$GODOT_BIN, \$GODOT_BIN_4_4_1, Godot_4.4.1.app, PATH, Godot.app)" >&2
      echo "godot.sh: install Godot 4.4.1 (official 2025-03-05 build 49a5bc7b6) or export GODOT_BIN_4_4_1=/path/to/Godot" >&2
      exit 127
    fi
    ;;
  4.6.3)
    # 版本隔离：绝不借用 4.4.1 的二进制（含 GODOT_BIN / PATH / Godot.app）。
    if [ -n "${GODOT_BIN_4_6_3:-}" ]; then
      BIN="$GODOT_BIN_4_6_3"
    elif [ -x /Applications/Godot_4.6.3.app/Contents/MacOS/Godot ]; then
      BIN=/Applications/Godot_4.6.3.app/Contents/MacOS/Godot
    elif [ -x "$HOME/Applications/Godot_4.6.3.app/Contents/MacOS/Godot" ]; then
      BIN="$HOME/Applications/Godot_4.6.3.app/Contents/MacOS/Godot"
    else
      echo "godot.sh: Godot 4.6.3 binary not found (tried \$GODOT_BIN_4_6_3, /Applications/Godot_4.6.3.app, ~/Applications/Godot_4.6.3.app)" >&2
      echo "godot.sh: install Godot 4.6.3 (official 2026-05-20 build 35e80b3a8) or export GODOT_BIN_4_6_3=/path/to/Godot; refusing to fall back to 4.4.1" >&2
      exit 127
    fi
    ;;
  *)
    echo "godot.sh: unknown GODOT_VERSION '$VERSION' (supported: 4.4.1, 4.6.3)" >&2
    exit 2
    ;;
esac

if [ ! -x "$BIN" ]; then
  echo "godot.sh: '$BIN' is not executable" >&2
  exit 127
fi

# 版本断言：从 .app 的 Info.plist 读版本（不启进程，零成本）。
# 宁可在这里响亮失败，也不要静默用错引擎跑出「一遍全绿但构建装不上」的结果。
APP_PLIST=""
case "$BIN" in
  *"/Contents/MacOS/"*)
    APP_PLIST="${BIN%/Contents/MacOS/*}/Contents/Info.plist"
    ;;
esac
if [ -n "$APP_PLIST" ] && [ -f "$APP_PLIST" ]; then
  BIN_VERSION="$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" "$APP_PLIST" 2>/dev/null || true)"
  if [ -n "$BIN_VERSION" ] && [ "$BIN_VERSION" != "$VERSION" ]; then
    echo "godot.sh: 版本不符 —— 要 ${VERSION}，'$BIN' 实际是 $BIN_VERSION" >&2
    echo "godot.sh: 拒绝用错引擎运行（会让构建断言失败、产物静默错版）" >&2
    echo "godot.sh: 安装 Godot_${VERSION}.app 或 export GODOT_BIN_${VERSION//./_}=/path/to/Godot" >&2
    exit 127
  fi
fi

TOOLS_DIR="$(cd "$(dirname "$0")" && pwd)"
# 机器级锁：所有项目共享同一个文件，避免"各项目各一把锁"导致并行。
LOCK_FILE="${GODOT_LOCK_FILE:-$HOME/.dsh/godot-global.lock}"
mkdir -p "$(dirname "$LOCK_FILE")"

# 标记"锁已由本脚本持有"，全局 godot 包装器看到后直接 exec，避免二次加锁死锁。
export GODOT_LOCK_HELD=1

rc=0
python3 "$TOOLS_DIR/godot_lock.py" "$LOCK_FILE" \
  perl -e 'alarm shift; exec @ARGV' "$TIMEOUT" "$BIN" "$@" || rc=$?

if [ "$rc" -eq 142 ]; then
  echo "godot.sh: timed out after ${TIMEOUT}s (a Godot fatal error on macOS hangs instead of exiting)" >&2
  exit 124
fi

exit "$rc"
