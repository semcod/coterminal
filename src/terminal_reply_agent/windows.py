"""Window discovery and management for Linux X11 and Wayland environments."""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import Optional, Tuple, List


def get_parent_pid(pid: int) -> Optional[int]:
    """Read PPID for a given PID from /proc."""
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as f:
            parts = f.read().split()
            # 4th item is PPID (index 3)
            return int(parts[3])
    except Exception:
        return None


def find_window_for_pid(pid: int) -> Tuple[Optional[str], Optional[str]]:
    """
    Search for a visible X11 window associated with this PID or its parent processes.
    Returns (window_id, window_title).
    """
    if not shutil.which("xdotool"):
        return None, None

    # Check pid and up to 4 levels of ancestors (e.g. agy -> bash -> gnome-terminal)
    candidates = [pid]
    curr = pid
    for _ in range(4):
        parent = get_parent_pid(curr)
        if parent and parent > 1:
            candidates.append(parent)
            curr = parent
        else:
            break

    for p in candidates:
        try:
            res = subprocess.run(
                ["xdotool", "search", "--pid", str(p)],
                capture_output=True,
                text=True,
                check=False,
                timeout=1.0,
            )
            wids = [w.strip() for w in res.stdout.split() if w.strip()]
            for wid in wids:
                title = get_window_title(wid)
                if title:
                    return wid, title
        except Exception:
            continue

    return None, None


def get_window_title(window_id: str) -> Optional[str]:
    """Retrieve window title using xdotool."""
    if not shutil.which("xdotool"):
        return None
    try:
        res = subprocess.run(
            ["xdotool", "getwindowname", window_id],
            capture_output=True,
            text=True,
            check=False,
            timeout=1.0,
        )
        out = res.stdout.strip()
        return out if out else None
    except Exception:
        return None


def activate_window(window_id: str) -> bool:
    """Activate/focus window by ID."""
    if not shutil.which("xdotool"):
        return False
    try:
        subprocess.run(
            ["xdotool", "windowactivate", "--sync", window_id],
            capture_output=True,
            check=False,
            timeout=2.0,
        )
        return True
    except Exception:
        return False
