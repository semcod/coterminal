"""Injects responses into terminal sessions using direct PTY injection and targeted window tools."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Optional

from coterminal.windows import (
    activate_window,
    activate_terminal_app,
    detect_terminal_app,
    find_window_for_pid,
    get_proc_pts,
)
from coterminal.tabs import switch_terminal_tab


class TerminalInjector:
    """Handles text typing and Enter submission to terminal windows."""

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
        # Under GNOME on Wayland (Mutter), zwp_virtual_keyboard_v1 is unsupported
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
        ]
        for candidate in candidates:
            if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    def _inject_via_direct_pty(self, pts_dev: str, text: str) -> bool:
        """
        Inject text directly into the pseudo-terminal input queue via TIOCSTI.
        This writes strictly to the target PTS and never affects the user's active window.
        """
        if not pts_dev or not os.path.exists(pts_dev):
            return False

        bin_path = self._find_injector_binary()
        if bin_path:
            try:
                res = subprocess.run(
                    [bin_path, pts_dev, text],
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
                for b in (text + "\n").encode("utf-8"):
                    fcntl.ioctl(fd, termios.TIOCSTI, bytes([b]))
                return True
            finally:
                os.close(fd)
        except Exception:
            pass

        # Fallback 2: Passwordless sudo helper if permitted
        if bin_path and shutil.which("sudo"):
            try:
                res = subprocess.run(
                    ["sudo", "-n", bin_path, pts_dev, text],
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
    ) -> bool:
        if dry_run:
            print(f"[DRY RUN] Would inject reply to PID {session_pid} (pts={pts_dev}, win={window_id}, app={app}): {text!r}")
            return True

        # Resolve pts_dev if not supplied
        if not pts_dev:
            pts_dev = get_proc_pts(session_pid)

        # Step 1: Switch tab in tabbed terminal emulators (GNOME Terminal, tmux, etc.)
        # Keeps terminal UI in sync with the active session
        switch_terminal_tab(session_pid, pts_dev=pts_dev, app=app)

        # Step 2: PRIMARY METHOD - Direct PTY injection via TIOCSTI
        # Targets the exact PTS device directly.
        # NEVER touches GUI focus, NEVER opens windows, NEVER types into random windows!
        if pts_dev and os.path.exists(pts_dev):
            if self._inject_via_direct_pty(pts_dev, text):
                return True

        # Step 3: Targeted X11 window typing with strict --window target
        if window_id and shutil.which("xdotool"):
            if self._inject_via_xdotool(window_id, text, display=display):
                return True

        # Step 4: Wayland wtype fallback (only if compositor supports virtual keyboard)
        if self._wtype_supported is True and shutil.which("wtype"):
            if self._inject_via_wtype(text):
                return True

        return False

    def _inject_via_xdotool(self, window_id: str, text: str, display: Optional[str] = None) -> bool:
        """Targeted X11 typing using --window to strictly prevent typing into other windows."""
        try:
            sub_env = os.environ.copy()
            if display:
                sub_env["DISPLAY"] = display

            # Strictly target window_id with --window to prevent leaking to active window
            subprocess.run(
                ["xdotool", "type", "--window", str(window_id), "--delay", "12", "--", text],
                check=True,
                timeout=8.0,
                env=sub_env,
                capture_output=True,
            )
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

    def _inject_via_wtype(self, text: str) -> bool:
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
            time.sleep(0.05)
            res_key = subprocess.run(
                ["wtype", "-k", "Return"],
                capture_output=True,
                text=True,
                check=False,
                timeout=2.0,
            )
            return res_key.returncode == 0
        except Exception as e:
            self._wtype_supported = False
            return False
