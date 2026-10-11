"""Injects responses into terminal sessions using GUI automation (xdotool/ydotool/wtype)."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Optional

from coterminal.windows import (
    activate_window,
    activate_terminal_app,
    detect_terminal_app,
    find_window_for_pid,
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

        # Resolve app if not supplied
        if not app:
            app = detect_terminal_app(session_pid)

        # Step 1: Switch tab in tabbed terminal emulators (GNOME Terminal, tmux, etc.)
        # Never opens new windows - directly activates existing tab
        tab_idx = switch_terminal_tab(session_pid, pts_dev=pts_dev, app=app)
        if tab_idx is not None:
            time.sleep(0.12)

        # Step 2: If window_id is known (X11) and xdotool is available
        if window_id and shutil.which("xdotool"):
            if self._inject_via_xdotool(window_id, text, display=display):
                return True

        # Step 3: If app is a known terminal application, raise existing window
        if app and app != "unknown":
            activate_terminal_app(app, window_id=window_id, display=display)
            time.sleep(0.12)

        # Step 4: Wayland wtype fallback
        if self._wtype_supported is not False and shutil.which("wtype"):
            if self._inject_via_wtype(text):
                return True

        # Step 5: ydotool fallback
        if shutil.which("ydotool"):
            if self._inject_via_ydotool(text):
                return True

        return False

    def _inject_via_xdotool(self, window_id: str, text: str, display: Optional[str] = None) -> bool:
        try:
            # Activate window first
            activate_window(window_id, display=display)
            time.sleep(0.12)
            sub_env = os.environ.copy()
            if display:
                sub_env["DISPLAY"] = display
            # Type text
            subprocess.run(
                ["xdotool", "type", "--delay", "12", "--", text],
                check=True,
                timeout=8.0,
                env=sub_env,
            )
            time.sleep(0.05)
            # Send Enter
            subprocess.run(
                ["xdotool", "key", "Return"],
                check=True,
                timeout=2.0,
                env=sub_env,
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

    def _inject_via_ydotool(self, text: str) -> bool:
        if not shutil.which("ydotool"):
            return False
        try:
            env = os.environ.copy()
            if self._ydotool_socket:
                env["YDOTOOL_SOCKET"] = self._ydotool_socket

            res = subprocess.run(
                ["ydotool", "type", "--key-delay", "10", "--", text],
                capture_output=True,
                text=True,
                check=False,
                timeout=10.0,
                env=env,
            )
            if res.returncode != 0:
                print(f"ydotool type error: {res.stderr.strip()}")
                return False

            time.sleep(0.08)
            res_enter = subprocess.run(
                ["ydotool", "key", "Return"],
                capture_output=True,
                text=True,
                check=False,
                timeout=3.0,
                env=env,
            )
            return res_enter.returncode == 0
        except Exception as e:
            print(f"ydotool error: {e}")
            return False
