"""Terminal tab discovery and switching for tabbed emulators (GNOME Terminal, tmux, etc.)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from typing import Dict, List, Optional, Tuple

from coterminal.windows import get_ancestors


def find_gnome_terminal_server_pid() -> Optional[int]:
    """Find PID of running gnome-terminal-server process."""
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            with open(f"/proc/{p}/comm", "r", encoding="utf-8") as f:
                comm = f.read().strip().lower()
            if "gnome-terminal" in comm:
                return int(p)
        except Exception:
            continue
    return None


def get_gnome_terminal_tabs() -> Tuple[Dict[str, int], Dict[int, int]]:
    """
    Map PTS devices and shell child PIDs to 0-based tab indices in GNOME Terminal.
    Returns (pts_to_tab, pid_to_tab).
    """
    server_pid = find_gnome_terminal_server_pid()
    if not server_pid:
        return {}, {}

    children = []
    for p in os.listdir("/proc"):
        if not p.isdigit():
            continue
        try:
            with open(f"/proc/{p}/stat", "r", encoding="utf-8") as f:
                fields = f.read().split()
                if int(fields[3]) == server_pid:
                    starttime = int(fields[21])
                    tty_nr = int(fields[6])
                    pts_minor = tty_nr & 0xFF
                    pts = f"/dev/pts/{pts_minor}"
                    children.append((int(p), starttime, pts))
        except Exception:
            continue

    children.sort(key=lambda x: x[1])

    pts_to_tab: Dict[str, int] = {}
    pid_to_tab: Dict[int, int] = {}
    for idx, (p, _, pts) in enumerate(children):
        pts_to_tab[pts] = idx
        pid_to_tab[p] = idx

    return pts_to_tab, pid_to_tab


def get_gnome_terminal_tab_for_session(pid: int, pts_dev: Optional[str] = None) -> Optional[int]:
    """Resolve the GNOME Terminal tab index for a specific session PID or PTS."""
    pts_to_tab, pid_to_tab = get_gnome_terminal_tabs()

    # Match by PTS device
    if pts_dev and pts_dev in pts_to_tab:
        return pts_to_tab[pts_dev]

    # Match by PID or its ancestors
    candidates = [pid] + get_ancestors(pid, max_depth=6)
    for c in candidates:
        if c in pid_to_tab:
            return pid_to_tab[c]

    return None


def get_gnome_terminal_windows() -> List[str]:
    """List window IDs under /org/gnome/Terminal/window via D-Bus."""
    if not shutil.which("gdbus"):
        return []
    try:
        res = subprocess.run(
            [
                "gdbus", "call", "--session",
                "--dest", "org.gnome.Terminal",
                "--object-path", "/org/gnome/Terminal/window",
                "--method", "org.freedesktop.DBus.Introspectable.Introspect",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=2.0,
        )
        if res.returncode != 0:
            return []
        return re.findall(r'<node name="([^"]+)"/>', res.stdout)
    except Exception:
        return []


def get_active_gnome_terminal_tab(window_id: Optional[str] = None) -> Optional[int]:
    """Get the currently active tab index for a GNOME Terminal window."""
    if not shutil.which("gdbus"):
        return None

    windows = [window_id] if window_id else get_gnome_terminal_windows()
    for wid in windows:
        try:
            res = subprocess.run(
                [
                    "gdbus", "call", "--session",
                    "--dest", "org.gnome.Terminal",
                    "--object-path", f"/org/gnome/Terminal/window/{wid}",
                    "--method", "org.gtk.Actions.Describe", "active-tab",
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=2.0,
            )
            # Match e.g. ((true, signature 'i', [<12>]),)
            m = re.search(r'\[<([0-9]+)>\]', res.stdout)
            if m:
                return int(m.group(1))
        except Exception:
            continue
    return None


def switch_gnome_terminal_tab(tab_index: int, window_id: Optional[str] = None) -> bool:
    """
    Switch to a specific tab index in GNOME Terminal via D-Bus org.gtk.Actions.SetState.
    Does NOT open new windows.
    """
    if not shutil.which("gdbus") or tab_index < 0:
        return False

    windows = [window_id] if window_id else get_gnome_terminal_windows()
    success = False

    for wid in windows:
        try:
            # Check if this window supports active-tab (has multiple tabs)
            desc_res = subprocess.run(
                [
                    "gdbus", "call", "--session",
                    "--dest", "org.gnome.Terminal",
                    "--object-path", f"/org/gnome/Terminal/window/{wid}",
                    "--method", "org.gtk.Actions.Describe", "active-tab",
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=2.0,
            )
            # If enabled is true (or single tab window when tab_index is 0)
            if "true" in desc_res.stdout or tab_index == 0:
                res = subprocess.run(
                    [
                        "gdbus", "call", "--session",
                        "--dest", "org.gnome.Terminal",
                        "--object-path", f"/org/gnome/Terminal/window/{wid}",
                        "--method", "org.gtk.Actions.SetState",
                        "active-tab", f"<@i {tab_index}>", "{}",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=2.0,
                )
                if res.returncode == 0:
                    success = True
        except Exception:
            continue

    return success


def activate_gnome_terminal_app() -> bool:
    """
    Raise/present existing GNOME Terminal window without launching any new windows.
    Never calls gtk-launch or spawns new terminal processes.
    """
    if not shutil.which("gdbus"):
        return False
    try:
        res = subprocess.run(
            [
                "gdbus", "call", "--session",
                "--dest", "org.gnome.Terminal",
                "--object-path", "/org/gnome/Terminal",
                "--method", "org.freedesktop.Application.Activate", "{}",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=2.0,
        )
        return res.returncode == 0
    except Exception:
        return False


def switch_tmux_pane_for_session(pid: int, pts_dev: Optional[str] = None) -> bool:
    """Switch tmux window or pane if session is running inside tmux."""
    if not shutil.which("tmux"):
        return False
    try:
        res = subprocess.run(
            ["tmux", "list-panes", "-a", "-F", "#{pane_id} #{pane_pid} #{pane_tty}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=2.0,
        )
        if res.returncode != 0:
            return False

        candidates = [pid] + get_ancestors(pid, max_depth=4)
        for line in res.stdout.strip().splitlines():
            parts = line.split()
            if len(parts) >= 3:
                pane_id, pane_pid, pane_tty = parts[0], parts[1], parts[2]
                if (pane_pid.isdigit() and int(pane_pid) in candidates) or (pts_dev and pane_tty == pts_dev):
                    subprocess.run(["tmux", "select-pane", "-t", pane_id], capture_output=True, timeout=2.0, check=False)
                    return True
    except Exception:
        pass
    return False


def switch_terminal_tab(
    session_pid: int,
    pts_dev: Optional[str] = None,
    app: Optional[str] = None,
) -> Optional[int]:
    """
    High-level tab switcher: switches to the existing tab for this session.
    Returns the tab index if switched, or None.
    """
    # 1. Check tmux first
    if app == "tmux" or os.environ.get("TMUX"):
        if switch_tmux_pane_for_session(session_pid, pts_dev=pts_dev):
            return 0

    # 2. GNOME Terminal tab switching
    if app == "gnome-terminal" or app is None:
        tab_idx = get_gnome_terminal_tab_for_session(session_pid, pts_dev=pts_dev)
        if tab_idx is not None:
            switched = switch_gnome_terminal_tab(tab_idx)
            # Raise existing GNOME Terminal window
            activate_gnome_terminal_app()
            if switched:
                return tab_idx

    return None
