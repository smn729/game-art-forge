#!/usr/bin/env python3
"""Enforce the machine-wide one-Godot-at-a-time rule.

Discipline (Owner 2026-11-19, hardened 2026-11-23): **only one Godot process may
run on this machine at a time. Never run Godot in parallel** — parallel instances
deadlock each other on project/import/editor state. Every game project must obey;
this is enforced globally, not per project.

1. Pre-flight ps check catches Godot started *outside* the script (e.g. the
   editor opened by hand), so a GUI instance also blocks automation.
2. A non-blocking flock serialises concurrent godot.sh calls. The fd is
   marked inheritable so the lock survives exec into perl → Godot and is
   released only when that instance exits.

On conflict it fails loudly (exit 75, EX_TEMPFAIL) instead of silently
starting a second instance.

    godot_lock.py <lockfile> <command> [args...]
"""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys

CONFLICT_EXIT = 75


def running_godot_pids() -> list[str]:
    """Find live Godot processes, excluding this wrapper and its ancestors."""
    try:
        output = subprocess.run(
            ["ps", "-eo", "pid=,command="],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout
    except Exception:
        return []

    excluded = {os.getpid(), os.getppid()}
    pids: list[str] = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        fields = line.split(None, 1)
        if len(fields) != 2:
            continue
        pid, command = fields
        try:
            if int(pid) in excluded:
                continue
        except ValueError:
            continue
        # Only the *executable* counts. Matching anywhere in the command line
        # flags the invoking shell (its argv contains the Godot path as an
        # argument), which would block every legitimate automation run.
        executable = command.split()[0] if command.split() else ""
        base = os.path.basename(executable).lower()
        # 覆盖：Godot（app bundle）、godot / Godot4 / Godot_v4.x、以及带版本后缀的二进制。
        is_godot = (
            base in ("godot", "godot4", "godot.app")
            or base.startswith("godot")
            or "godot.app/contents/macos/godot" in executable.lower()
        )
        if is_godot:
            pids.append(f"{pid}: {command[:120]}")
    return pids


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print("usage: godot_lock.py <lockfile> <command> [args...]", file=sys.stderr)
        return 2

    lock_path, command = argv[1], argv[2]
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)

    pids = running_godot_pids()
    if pids:
        print("godot_lock.py: 已有 Godot 实例在运行 —— 按项目纪律禁止多开，本次启动已拒绝。", file=sys.stderr)
        for entry in pids:
            print(f"  {entry}", file=sys.stderr)
        print("  等它退出后再试。若它是卡死的实例，先确认后手动结束它。", file=sys.stderr)
        return CONFLICT_EXIT

    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"godot_lock.py: 另一个 godot.sh 正持有锁 {lock_path} —— 禁止多开，本次启动已拒绝。", file=sys.stderr)
        os.close(fd)
        return CONFLICT_EXIT

    # PEP 446: Python-opened fds are close-on-exec by default. The lock must
    # outlive this process (we exec perl → Godot), so make it inheritable.
    os.set_inheritable(fd, True)
    os.execvp(command, [command] + argv[3:])
    return CONFLICT_EXIT  # unreachable


if __name__ == "__main__":
    sys.exit(main(sys.argv))
