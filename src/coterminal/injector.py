"""Injects responses into terminal sessions using direct PTY injection and targeted window tools."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import List, Optional

from coterminal.windows import (
    activate_window,
    activate_terminal_app,
    detect_terminal_app,
    find_window_for_pid,
    get_proc_pts,
)
from coterminal.tabs import switch_terminal_tab


KEY_MAP_XDOTOOL = {
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "enter": "Return",
    "return": "Return",
    "space": "space",
    "tab": "Tab",
    "escape": "Escape",
    "esc": "Escape",
    "backspace": "BackSpace",
}

KEY_MAP_BYTES = {
    "up": b"\x1b[A",
    "down": b"\x1b[B",
    "right": b"\x1b[C",
    "left": b"\x1b[D",
    "enter": b"\r",
    "return": b"\r",
    "space": b" ",
    "tab": b"\t",
    "escape": b"\x1b",
    "esc": b"\x1b",
    "backspace": b"\x7f",
}


class TerminalInjector:
    """Handles text typing, key presses, and selectlist navigation for terminal windows."""

    def __init__(self, backend: str = "auto"):
        self.backend = backend
        self._ydotool_socket = self._detect_ydotool_socket()
        self._wtype_supported = self._init_wtype_supported()

    @staticmethod
    def _detect_ydotool_socket() -> Optional[str]:
        if os.environ.get("YDOTOOL_SOCKET"):
            return os.environ["YDOTOOL_SOCKET"]
        for candidate in [
            "/tmp/.ydotool_socket",
            os.path.expanduser("~/.ydotool_socket"),
            os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), ".ydotool_socket"),
        ]:
            if candidate and os.path.exists(candidate):
                return candidate
        return None

    def _init_wtype_supported(self) -> Optional[bool]:
        session_type = os.environ.get("XDG_SESSION_TYPE", "").lower()
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        if session_type == "wayland" and "gnome" in desktop:
            return False
        return None

    def _find_injector_binary(self) -> Optional[str]:
        """Locate the direct PTY injection binary (coterminal-inject)."""
        candidates = [
            shutil.which("coterminal-inject"),
            "/usr/local/bin/coterminal-inject",
            str(Path(__file__).resolve().parent.parent.parent / "bin" / "coterminal-inject"),
            str(Path(__file__).resolve().parent.parent.parent / "crates" / "coterminal-rs" / "target" / "release" / "coterminal-inject"),
        ]
        for candidate in candidates:
            if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    def _inject_via_direct_pty(
        self,
        pts_dev: str,
        text: Optional[str] = None,
        no_enter: bool = False,
        key: Optional[str] = None,
        keys: Optional[List[str]] = None,
        repeat: int = 1,
    ) -> bool:
        """
        Inject text or key events directly into the pseudo-terminal input queue via TIOCSTI.
        This writes strictly to the target PTS and never affects the user's active window.
        """
        if not pts_dev or not os.path.exists(pts_dev):
            return False

        bin_path = self._find_injector_binary()
        cmd = []
        if bin_path:
            cmd = [bin_path, pts_dev]
            if key:
                cmd.extend(["--key", key])
                if repeat > 1:
                    cmd.extend(["--repeat", str(repeat)])
            elif keys:
                cmd.extend(["--keys", ",".join(keys)])
            elif text is not None:
                if no_enter:
                    cmd.append("--no-enter")
                cmd.append(text)

            try:
                res = subprocess.run(
                    cmd,
                    capture_output=True,
                    timeout=3.0,
                    check=False,
                )
                if res.returncode == 0:
                    return True
            except Exception:
                pass

        # Fallback 1: Direct ioctl if process has capability
        try:
            import fcntl
            import termios
            fd = os.open(pts_dev, os.O_WRONLY)
            try:
                if key:
                    seq = KEY_MAP_BYTES.get(key.lower(), b"")
                    for _ in range(repeat):
                        for b in seq:
                            fcntl.ioctl(fd, termios.TIOCSTI, bytes([b]))
                        time.sleep(0.02)
                    return True
                elif keys:
                    for k in keys:
                        seq = KEY_MAP_BYTES.get(k.lower(), b"")
                        for b in seq:
                            fcntl.ioctl(fd, termios.TIOCSTI, bytes([b]))
                        time.sleep(0.025)
                    return True
                elif text is not None:
                    # In terminal raw mode, Carriage Return (\r = 0x0D) triggers Enter/Submit
                    to_send = (text + ("" if no_enter else "\r")).encode("utf-8")
                    for b in to_send:
                        fcntl.ioctl(fd, termios.TIOCSTI, bytes([b]))
                    return True
            finally:
                os.close(fd)
        except Exception:
            pass

        # Fallback 2: Passwordless sudo helper if permitted
        if bin_path and cmd and shutil.which("sudo"):
            try:
                res = subprocess.run(
                    ["sudo", "-n"] + cmd,
                    capture_output=True,
                    timeout=3.0,
                    check=False,
                )
                if res.returncode == 0:
                    return True
            except Exception:
                pass

        return False

    def inject_reply(
        self,
        session_pid: int,
        text: str,
        pts_dev: Optional[str] = None,
        window_id: Optional[str] = None,
        display: Optional[str] = None,
        app: Optional[str] = None,
        dry_run: bool = False,
        no_enter: bool = False,
    ) -> bool:
        """Inject a full reply or prompt command into the session."""
        if dry_run:
            print(f"[DRY RUN] Would inject reply to PID {session_pid} (pts={pts_dev}, win={window_id}, app={app}): {text!r}")
            return True

        if not pts_dev:
            pts_dev = get_proc_pts(session_pid)

        # Step 1: Switch tab in tabbed terminal emulators
        switch_terminal_tab(session_pid, pts_dev=pts_dev, app=app)

        # Step 2: PRIMARY METHOD - Direct PTY injection via TIOCSTI
        if pts_dev and os.path.exists(pts_dev):
            if self._inject_via_direct_pty(pts_dev, text=text, no_enter=no_enter):
                return True

        # Step 3: Targeted X11 window typing with strict --window target
        if window_id and shutil.which("xdotool"):
            if self._inject_via_xdotool(window_id, text, display=display, no_enter=no_enter):
                return True

        # Step 4: Wayland wtype fallback
        if self._wtype_supported is True and shutil.which("wtype"):
            if self._inject_via_wtype(text, no_enter=no_enter):
                return True

        return False

    def inject_key(
        self,
        session_pid: int,
        key_name: str,
        repeat: int = 1,
        pts_dev: Optional[str] = None,
        window_id: Optional[str] = None,
        display: Optional[str] = None,
        app: Optional[str] = None,
        dry_run: bool = False,
    ) -> bool:
        """Inject a navigation key (up, down, left, right, enter, space, tab, esc)."""
        if dry_run:
            print(f"[DRY RUN] Would inject key '{key_name}' (x{repeat}) to PID {session_pid}")
            return True

        if not pts_dev:
            pts_dev = get_proc_pts(session_pid)

        switch_terminal_tab(session_pid, pts_dev=pts_dev, app=app)

        if pts_dev and os.path.exists(pts_dev):
            if self._inject_via_direct_pty(pts_dev, key=key_name, repeat=repeat):
                return True

        if window_id and shutil.which("xdotool"):
            if self._inject_keys_via_xdotool(window_id, [key_name] * repeat, display=display):
                return True

        if self._wtype_supported is True and shutil.which("wtype"):
            if self._inject_keys_via_wtype([key_name] * repeat):
                return True

        return False

    def inject_selectlist(
        self,
        session_pid: int,
        moves: List[str],
        confirm: bool = True,
        pts_dev: Optional[str] = None,
        window_id: Optional[str] = None,
        display: Optional[str] = None,
        app: Optional[str] = None,
        dry_run: bool = False,
    ) -> bool:
        """
        Navigate an interactive select list using cursor keys and optionally confirm.
        Example: moves=['down', 'down'], confirm=True sends Down, Down, Enter.
        """
        keys_to_send = list(moves)
        if confirm:
            keys_to_send.append("enter")

        if dry_run:
            print(f"[DRY RUN] Would inject selectlist sequence {keys_to_send} to PID {session_pid}")
            return True

        if not pts_dev:
            pts_dev = get_proc_pts(session_pid)

        switch_terminal_tab(session_pid, pts_dev=pts_dev, app=app)

        if pts_dev and os.path.exists(pts_dev):
            if self._inject_via_direct_pty(pts_dev, keys=keys_to_send):
                return True

        if window_id and shutil.which("xdotool"):
            if self._inject_keys_via_xdotool(window_id, keys_to_send, display=display):
                return True

        if self._wtype_supported is True and shutil.which("wtype"):
            if self._inject_keys_via_wtype(keys_to_send):
                return True

        return False

    def _inject_via_xdotool(
        self,
        window_id: str,
        text: str,
        display: Optional[str] = None,
        no_enter: bool = False,
    ) -> bool:
        """Targeted X11 typing using --window to strictly prevent typing into other windows."""
        try:
            sub_env = os.environ.copy()
            if display:
                sub_env["DISPLAY"] = display

            subprocess.run(
                ["xdotool", "type", "--window", str(window_id), "--delay", "12", "--", text],
                check=True,
                timeout=8.0,
                env=sub_env,
                capture_output=True,
            )
            if not no_enter:
                time.sleep(0.05)
                subprocess.run(
                    ["xdotool", "key", "--window", str(window_id), "Return"],
                    check=True,
                    timeout=2.0,
                    env=sub_env,
                    capture_output=True,
                )
            return True
        except Exception as e:
            print(f"xdotool error on win {window_id} ({display}): {e}")
            return False

    def _inject_keys_via_xdotool(
        self,
        window_id: str,
        keys: List[str],
        display: Optional[str] = None,
    ) -> bool:
        """Targeted X11 key sequence injection using xdotool."""
        try:
            sub_env = os.environ.copy()
            if display:
                sub_env["DISPLAY"] = display

            for k in keys:
                xk = KEY_MAP_XDOTOOL.get(k.lower(), k)
                subprocess.run(
                    ["xdotool", "key", "--window", str(window_id), xk],
                    check=True,
                    timeout=2.0,
                    env=sub_env,
                    capture_output=True,
                )
                time.sleep(0.03)
            return True
        except Exception as e:
            print(f"xdotool key error on win {window_id}: {e}")
            return False

    def _inject_via_wtype(self, text: str, no_enter: bool = False) -> bool:
        if self._wtype_supported is False or not shutil.which("wtype"):
            return False
        try:
            res = subprocess.run(
                ["wtype", "--", text],
                capture_output=True,
                text=True,
                check=False,
                timeout=5.0,
            )
            if res.returncode != 0:
                if "does not support the virtual keyboard protocol" in res.stderr:
                    self._wtype_supported = False
                return False

            self._wtype_supported = True
            if not no_enter:
                time.sleep(0.05)
                res_key = subprocess.run(
                    ["wtype", "-k", "Return"],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=2.0,
                )
                return res_key.returncode == 0
            return True
        except Exception:
            self._wtype_supported = False
            return False

    def _inject_keys_via_wtype(self, keys: List[str]) -> bool:
        if self._wtype_supported is False or not shutil.which("wtype"):
            return False
        try:
            for k in keys:
                wk = KEY_MAP_XDOTOOL.get(k.lower(), k)
                res = subprocess.run(
                    ["wtype", "-k", wk],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=2.0,
                )
                if res.returncode != 0:
                    return False
                time.sleep(0.03)
            return True
        except Exception:
            self._wtype_supported = False
            return False
