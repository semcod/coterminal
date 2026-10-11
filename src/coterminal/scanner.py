"""Core models and scanner for terminal agent sessions."""

from __future__ import annotations

import glob
import os
from dataclasses import dataclass
from typing import Optional, List

from coterminal.windows import (
    find_window_for_pid,
    detect_terminal_app,
    get_ancestors,
)


@dataclass
class TerminalSession:
    pid: int
    name: str
    cmdline: str
    pts_dev: Optional[str]
    state: str
    wchan: str
    is_waiting: bool
    cwd: Optional[str] = None
    window_id: Optional[str] = None
    window_title: Optional[str] = None
    display: Optional[str] = None
    terminal_app: Optional[str] = None
    tab_index: Optional[int] = None

    @property
    def short_cwd(self) -> str:
        if not self.cwd:
            return "~"
        home = str(os.path.expanduser("~"))
        if self.cwd.startswith(home):
            return "~" + self.cwd[len(home):]
        return self.cwd


class TerminalScanner:
    """Scans Ubuntu/Linux processes and terminal sessions."""

    TARGET_AGENTS = ("codex", "agy", "claude")
    TERMINAL_EMULATORS = {
        "xterm",
        "gnome-terminal",
        "gnome-terminal-server",
        "ptyxis",
        "alacritty",
        "kitty",
        "konsole",
        "xfce4-terminal",
        "bash",
        "zsh",
        "sh",
    }

    def __init__(self, target_agents: Optional[tuple[str, ...]] = None, resolve_windows: bool = True):
        self.target_agents = target_agents or self.TARGET_AGENTS
        self.resolve_windows = resolve_windows

    def scan_sessions(self) -> List[TerminalSession]:
        sessions: List[TerminalSession] = []
        for stat_path in glob.glob("/proc/[0-9]*/stat"):
            session = self._inspect_pid(stat_path)
            if session:
                sessions.append(session)
        # Sort by PID
        sessions.sort(key=lambda s: s.pid)
        return sessions

    def _inspect_pid(self, stat_path: str) -> Optional[TerminalSession]:
        try:
            pid_str = stat_path.split("/")[2]
            pid = int(pid_str)

            with open(stat_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            # Process comm may contain spaces inside parentheses
            comm_start = content.find("(")
            comm_end = content.rfind(")")
            if comm_start == -1 or comm_end == -1:
                return None

            comm = content[comm_start + 1:comm_end]
            # Ignore terminal emulators and shells themselves
            if comm.lower() in self.TERMINAL_EMULATORS:
                return None

            rest = content[comm_end + 2:].split()
            state = rest[0]
            tty_nr = int(rest[4])

            # Resolve tty
            pts_dev: Optional[str] = None
            if tty_nr > 0:
                major = (tty_nr >> 8) & 0xFFF
                minor = (tty_nr & 0xFF) | ((tty_nr >> 12) & 0xFFF00)
                if major == 136:  # pts device major
                    pts_dev = f"/dev/pts/{minor}"

            cmdline_path = f"/proc/{pid}/cmdline"
            with open(cmdline_path, "rb") as f:
                raw_cmd = f.read()
            cmdline = raw_cmd.decode("utf-8", errors="ignore").replace("\x00", " ").strip()

            # Filter for agent
            matched = any(
                agent in comm.lower() or agent in cmdline.lower()
                for agent in self.target_agents
            )
            if not matched:
                return None

            # Ignore wrappers or child processes like mcp clients, grep, etc.
            if "mcp-client" in cmdline or "python" in comm.lower() and not any(
                cmdline.startswith(a) or f" {a} " in cmdline for a in self.target_agents
            ):
                return None

            # Interactive terminal requirement:
            # An interactive agent session waiting for human reply must have a TTY/PTS.
            # Headless daemons running without a terminal must be ignored.
            if not pts_dev:
                return None

            wchan_path = f"/proc/{pid}/wchan"
            wchan = ""
            if os.path.exists(wchan_path):
                with open(wchan_path, "r", encoding="utf-8", errors="ignore") as f:
                    wchan = f.read().strip()

            cwd = None
            cwd_link = f"/proc/{pid}/cwd"
            if os.path.islink(cwd_link):
                try:
                    cwd = os.readlink(cwd_link)
                except OSError:
                    cwd = None

            # Determine waiting condition:
            # When CLI agent waits for user input, state is 'S' or 'I' and wchan is typically:
            # futex_do_wait, wait_woken, n_tty_read, read_chan, ep_poll.
            is_waiting = (state in ("S", "I")) and (
                wchan in ("futex_do_wait", "wait_woken", "n_tty_read", "read_chan", "ep_poll")
            )

            window_id, window_title, display = None, None, None
            terminal_app = None
            tab_index = None
            if self.resolve_windows:
                ancestors = get_ancestors(pid)
                terminal_app = detect_terminal_app(pid, ancestors=ancestors)
                window_id, window_title, display = find_window_for_pid(pid)
                if terminal_app == "gnome-terminal" or not terminal_app:
                    from coterminal.tabs import get_gnome_terminal_tab_for_session
                    tab_index = get_gnome_terminal_tab_for_session(pid, pts_dev=pts_dev)

            return TerminalSession(
                pid=pid,
                name=comm,
                cmdline=cmdline,
                pts_dev=pts_dev,
                state=state,
                wchan=wchan,
                is_waiting=is_waiting,
                cwd=cwd,
                window_id=window_id,
                window_title=window_title,
                display=display,
                terminal_app=terminal_app,
                tab_index=tab_index,
            )
        except Exception:
            return None
