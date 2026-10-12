"""Core models and scanner for terminal agent sessions with active task detection."""

from __future__ import annotations

import glob
import json
import os
import shutil
import sqlite3
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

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
    busy_reason: Optional[str] = None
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


PERSISTENT_SIDECARS: Set[str] = {
    "twinerd-mcp",
    "xtigervnc",
    "openbox",
    "websockify",
}

BRAILLE_SPINNERS: Tuple[str, ...] = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
BUSY_TITLE_WORDS: Tuple[str, ...] = ("(running)", "[working]", "[thinking]", "[streaming]", "(busy)")


def is_persistent_sidecar(comm: str, cmdline: str) -> bool:
    c = comm.lower()
    cl = cmdline.lower()
    if c in PERSISTENT_SIDECARS:
        return True
    if "mcp-client" in cl or "mcp" in c or "subllm.gateway_stdio" in cl:
        return True
    if "language-server" in cl or "pyright" in cl or "gopls" in cl or "rust-analyzer" in cl:
        return True
    return False


def get_cmdline(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            raw = f.read()
        return raw.decode("utf-8", errors="ignore").replace("\x00", " ").strip()
    except Exception:
        return ""


def check_codex_recent_activity(pid: int, window_seconds: float = 4.0) -> bool:
    """Check if Codex is actively streaming or processing a turn in its SQLite log."""
    db_path = os.path.expanduser("~/.codex/logs_2.sqlite")
    if not os.path.exists(db_path):
        return False
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.1)
        cur = conn.cursor()
        now_ts = int(time.time())
        cur.execute(
            "SELECT MAX(ts) FROM logs WHERE process_uuid LIKE ? AND target LIKE 'codex_tui::markdown%'",
            (f"%{pid}%",),
        )
        row = cur.fetchone()
        conn.close()
        if row and row[0]:
            last_ts = row[0]
            if now_ts - last_ts < window_seconds:
                return True
    except Exception:
        pass
    return False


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
        self._prev_cpu_ticks: Dict[int, Tuple[float, int]] = {}

    @staticmethod
    def _is_context_wrapper(session: TerminalSession) -> bool:
        args = session.cmdline.split()
        for index, arg in enumerate(args[:4]):
            if Path(arg).name in {"coterminal", "terminal-reply-agent"}:
                return "wrap" in args[index + 1:]
        return False

    def _build_process_tree(self) -> Tuple[Dict[int, List[int]], Dict[int, Tuple[str, str]]]:
        """Build PPID -> children map and PID -> (comm, state) lookup."""
        ppid_map: Dict[int, List[int]] = {}
        info_map: Dict[int, Tuple[str, str]] = {}
        for stat_path in glob.glob("/proc/[0-9]*/stat"):
            try:
                pid_str = stat_path.split("/")[2]
                pid = int(pid_str)
                with open(stat_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                c_start = content.find("(")
                c_end = content.rfind(")")
                if c_start == -1 or c_end == -1:
                    continue
                comm = content[c_start + 1:c_end]
                rest = content[c_end + 2:].split()
                state = rest[0]
                ppid = int(rest[1])
                ppid_map.setdefault(ppid, []).append(pid)
                info_map[pid] = (comm, state)
            except Exception:
                continue
        return ppid_map, info_map

    def _get_active_child_tasks(
        self,
        root_pid: int,
        ppid_map: Dict[int, List[int]],
        info_map: Dict[int, Tuple[str, str]],
    ) -> List[Tuple[int, str, str]]:
        """Traverse all descendants of root_pid and detect active non-sidecar command tasks."""
        active: List[Tuple[int, str, str]] = []
        queue = list(ppid_map.get(root_pid, []))
        while queue:
            curr = queue.pop(0)
            if curr in info_map:
                comm, st = info_map[curr]
                cmdline = get_cmdline(curr)
                if not is_persistent_sidecar(comm, cmdline):
                    # Any non-sidecar child in R/D state or running standard commands
                    if st in ("R", "D") or any(
                        cmd in comm.lower()
                        for cmd in (
                            "bash", "sh", "zsh", "python", "git", "gh",
                            "pytest", "cargo", "make", "npm", "node", "docker",
                            "curl", "wget", "uv", "pip", "mypy", "ruff",
                        )
                    ):
                        active.append((curr, comm, st))
            # Continue down descendant tree
            queue.extend(ppid_map.get(curr, []))
        return active

    def _has_running_thread(self, pid: int) -> bool:
        """Check if any thread of the process is actively executing (State R)."""
        for t_stat in glob.glob(f"/proc/{pid}/task/*/stat"):
            try:
                with open(t_stat, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read()
                c_end = content.rfind(")")
                if c_end != -1:
                    st = content[c_end + 2:].split()[0]
                    if st == "R":
                        return True
            except Exception:
                pass
        return False

    @staticmethod
    def _find_scanner_binary() -> Optional[str]:
        candidates = [
            shutil.which("coterminal-scan"),
            "/usr/local/bin/coterminal-scan",
            str(Path(__file__).resolve().parent.parent.parent / "bin" / "coterminal-scan"),
            str(Path(__file__).resolve().parent.parent.parent / "crates" / "coterminal-rs" / "target" / "release" / "coterminal-scan"),
        ]
        for candidate in candidates:
            if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    def _enrich_window_info(self, sess: TerminalSession) -> None:
        if not sess.terminal_app or sess.terminal_app == "unknown":
            ancestors = get_ancestors(sess.pid)
            sess.terminal_app = detect_terminal_app(sess.pid, ancestors=ancestors)

        if sess.terminal_app != "gnome-terminal":
            sess.window_id, sess.window_title, sess.display = find_window_for_pid(sess.pid)

        if sess.tab_index is None and (sess.terminal_app == "gnome-terminal" or not sess.terminal_app):
            from coterminal.tabs import get_gnome_terminal_tab_for_session
            sess.tab_index = get_gnome_terminal_tab_for_session(sess.pid, pts_dev=sess.pts_dev)

        if sess.is_waiting and sess.window_title:
            wt_lower = sess.window_title.lower()
            if any(sp in sess.window_title for sp in BRAILLE_SPINNERS):
                sess.is_waiting = False
                sess.busy_reason = "spinner_in_title"
            elif any(bw in wt_lower for bw in BUSY_TITLE_WORDS):
                sess.is_waiting = False
                sess.busy_reason = "busy_in_title"

        if sess.is_waiting and "codex" in sess.name.lower():
            if check_codex_recent_activity(sess.pid):
                sess.is_waiting = False
                sess.busy_reason = "codex_streaming"

    def scan_sessions(self) -> List[TerminalSession]:
        bin_path = self._find_scanner_binary()
        if bin_path:
            try:
                res = subprocess.run([bin_path], capture_output=True, text=True, timeout=5.0)
                if res.returncode == 0 and res.stdout.strip():
                    raw_sessions = json.loads(res.stdout)
                    sessions = []
                    for item in raw_sessions:
                        sess = TerminalSession(
                            pid=item["pid"],
                            name=item["name"],
                            cmdline=item["cmdline"],
                            pts_dev=item.get("pts_dev"),
                            state=item["state"],
                            wchan=item["wchan"],
                            is_waiting=item["is_waiting"],
                            busy_reason=item.get("busy_reason"),
                            cwd=item.get("cwd"),
                            window_id=item.get("window_id"),
                            window_title=item.get("window_title"),
                            display=item.get("display"),
                            terminal_app=item.get("terminal_app"),
                            tab_index=item.get("tab_index"),
                        )
                        if self._is_context_wrapper(sess):
                            continue
                        if self.resolve_windows:
                            self._enrich_window_info(sess)
                        elif sess.is_waiting and "codex" in sess.name.lower():
                            if check_codex_recent_activity(sess.pid):
                                sess.is_waiting = False
                                sess.busy_reason = "codex_streaming"
                        sessions.append(sess)
                    sessions.sort(key=lambda s: s.pid)
                    return sessions
            except Exception:
                pass
        return self._scan_sessions_python()

    def _scan_sessions_python(self) -> List[TerminalSession]:
        sessions: List[TerminalSession] = []
        ppid_map, info_map = self._build_process_tree()

        for stat_path in glob.glob("/proc/[0-9]*/stat"):
            session = self._inspect_pid(stat_path, ppid_map, info_map)
            if session and not self._is_context_wrapper(session):
                sessions.append(session)
        # Sort by PID
        sessions.sort(key=lambda s: s.pid)
        return sessions

    def _inspect_pid(
        self,
        stat_path: str,
        ppid_map: Optional[Dict[int, List[int]]] = None,
        info_map: Optional[Dict[int, Tuple[str, str]]] = None,
    ) -> Optional[TerminalSession]:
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
            if "mcp-client" in cmdline or ("python" in comm.lower() and not any(
                cmdline.startswith(a) or f" {a} " in cmdline for a in self.target_agents
            )):
                return None

            # Interactive terminal requirement:
            # An interactive agent session waiting for human reply must have a TTY/PTS.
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

            # Determine waiting / active task condition:
            # 1. Base OS wait state check
            is_waiting = (state in ("S", "I")) and (
                wchan in ("futex_do_wait", "wait_woken", "n_tty_read", "read_chan", "ep_poll")
            )
            busy_reason: Optional[str] = None
            if not is_waiting:
                busy_reason = f"os_state:{state}/{wchan or 'active'}"
            else:
                # 2. Check for active child tasks (e.g. bash, python, git, gh)
                if ppid_map is not None and info_map is not None:
                    active_tasks = self._get_active_child_tasks(pid, ppid_map, info_map)
                    if active_tasks:
                        is_waiting = False
                        busy_reason = f"child_task:{active_tasks[0][1]}"

                # 3. Check for actively running thread
                if is_waiting and self._has_running_thread(pid):
                    is_waiting = False
                    busy_reason = "thread_running"

                # 4. Check for active Codex turn / markdown streaming
                if is_waiting and "codex" in comm.lower():
                    if check_codex_recent_activity(pid):
                        is_waiting = False
                        busy_reason = "codex_streaming"

                # 5. Check window title for active braille spinners or busy labels
                if is_waiting and window_title:
                    wt_lower = window_title.lower()
                    if any(sp in window_title for sp in BRAILLE_SPINNERS):
                        is_waiting = False
                        busy_reason = "spinner_in_title"
                    elif any(bw in wt_lower for bw in BUSY_TITLE_WORDS):
                        is_waiting = False
                        busy_reason = "busy_in_title"

            return TerminalSession(
                pid=pid,
                name=comm,
                cmdline=cmdline,
                pts_dev=pts_dev,
                state=state,
                wchan=wchan,
                is_waiting=is_waiting,
                busy_reason=busy_reason,
                cwd=cwd,
                window_id=window_id,
                window_title=window_title,
                display=display,
                terminal_app=terminal_app,
                tab_index=tab_index,
            )
        except Exception:
            return None
