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


def get_proc_pts(pid: int) -> Optional[str]:
    """Resolve the /dev/pts/X device for a given PID from /proc."""
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as f:
            tty_nr = int(f.read().split()[6])
            if tty_nr > 0:
                minor = tty_nr & 0xFF
                pts_path = f"/dev/pts/{minor}"
                if os.path.exists(pts_path):
                    return pts_path
    except Exception:
        pass
    return None


def get_ancestors(pid: int, max_depth: int = 6) -> List[int]:
    """Return list of ancestor PIDs up to max_depth."""
    ancestors: List[int] = []
    curr = pid
    for _ in range(max_depth):
        ppid = get_parent_pid(curr)
        if ppid and ppid > 1 and ppid not in ancestors:
            ancestors.append(ppid)
            curr = ppid
        else:
            break
    return ancestors


def get_proc_environ(pid: int) -> dict[str, str]:
    """Read environment variables for a process from /proc/<pid>/environ."""
    env: dict[str, str] = {}
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            raw = f.read()
        for item in raw.split(b"\x00"):
            if b"=" in item:
                k, v = item.split(b"=", 1)
                env[k.decode("utf-8", "ignore")] = v.decode("utf-8", "ignore")
    except Exception:
        pass
    return env


def detect_terminal_app(pid: int, ancestors: Optional[List[int]] = None) -> str:
    """Detect terminal emulator / host application from process ancestors."""
    if ancestors is None:
        ancestors = get_ancestors(pid)

    all_pids = [pid] + ancestors
    for p in all_pids:
        try:
            with open(f"/proc/{p}/comm", "r", encoding="utf-8") as f:
                comm = f.read().strip().lower()
            if "gnome-terminal" in comm:
                return "gnome-terminal"
            if "pycharm" in comm or "idea" in comm:
                return "pycharm"
            if "xterm" in comm:
                return "xterm"
            if "xfce4" in comm:
                return "xfce4-terminal"
            if "alacritty" in comm:
                return "alacritty"
            if "kitty" in comm:
                return "kitty"
            if "tmux" in comm:
                return "tmux"
            if "screen" in comm:
                return "screen"
        except Exception:
            continue
    return "unknown"


def find_window_for_pid(pid: int) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """
    Search for a visible X11 window associated with this PID or its parent processes.
    Returns (window_id, window_title, display).
    """
    if not shutil.which("xdotool"):
        return None, None, None

    ancestors = get_ancestors(pid, max_depth=6)
    candidates = [pid] + ancestors

    # Determine DISPLAY from process environ or ancestors or fallback
    display: Optional[str] = None
    for p in candidates:
        env = get_proc_environ(p)
        if "DISPLAY" in env and env["DISPLAY"]:
            display = env["DISPLAY"]
            break

    if not display:
        display = os.environ.get("DISPLAY", ":1")

    sub_env = os.environ.copy()
    sub_env["DISPLAY"] = display

    for p in candidates:
        try:
            res = subprocess.run(
                ["xdotool", "search", "--pid", str(p)],
                capture_output=True,
                text=True,
                check=False,
                timeout=1.0,
                env=sub_env,
            )
            wids = [w.strip() for w in res.stdout.split() if w.strip()]
            for wid in wids:
                title = get_window_title(wid, display=display)
                if title:
                    return wid, title, display
        except Exception:
            continue

    return None, None, display


def get_window_title(window_id: str, display: Optional[str] = None) -> Optional[str]:
    """Retrieve window title using xdotool."""
    if not shutil.which("xdotool"):
        return None
    try:
        sub_env = os.environ.copy()
        if display:
            sub_env["DISPLAY"] = display
        res = subprocess.run(
            ["xdotool", "getwindowname", window_id],
            capture_output=True,
            text=True,
            check=False,
            timeout=1.0,
            env=sub_env,
        )
        out = res.stdout.strip()
        return out if out else None
    except Exception:
        return None


def activate_window(window_id: str, display: Optional[str] = None) -> bool:
    """Activate/focus window by ID using xdotool."""
    if not shutil.which("xdotool"):
        return False
    try:
        sub_env = os.environ.copy()
        if display:
            sub_env["DISPLAY"] = display
        subprocess.run(
            ["xdotool", "windowactivate", "--sync", window_id],
            capture_output=True,
            check=False,
            timeout=2.0,
            env=sub_env,
        )
        return True
    except Exception:
        return False


def activate_terminal_app(app: str, window_id: Optional[str] = None, display: Optional[str] = None) -> bool:
    """Activate the terminal application or window without opening new windows."""
    if window_id:
        return activate_window(window_id, display=display)

    if app == "gnome-terminal":
        # Raise existing GNOME Terminal via D-Bus org.freedesktop.Application.Activate
        # NEVER invoke gtk-launch or spawn new terminal windows!
        if shutil.which("gdbus"):
            try:
                res = subprocess.run(
                    [
                        "gdbus", "call", "--session", "--dest", "org.gnome.Terminal",
                        "--object-path", "/org/gnome/Terminal",
                        "--method", "org.freedesktop.Application.Activate", "{}",
                    ],
                    capture_output=True,
                    timeout=2.0,
                    check=False,
                )
                return res.returncode == 0
            except Exception:
                pass

    return False
