"""Injects responses into terminal sessions using GUI automation (xdotool/ydotool/wtype)."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Optional

from terminal_reply_agent.windows import activate_window, find_window_for_pid


class TerminalInjector:
    """Handles text typing and Enter submission to terminal windows."""

    def __init__(self, backend: str = "auto"):
        self.backend = backend

    def inject_reply(
        self,
        session_pid: int,
        text: str,
        pts_dev: Optional[str] = None,
        window_id: Optional[str] = None,
        dry_run: bool = False,
    ) -> bool:
        if dry_run:
            print(f"[DRY RUN] Would inject reply to PID {session_pid} (pts={pts_dev}, win={window_id}): {text!r}")
            return True

        # Resolve window if not supplied
        if not window_id:
            window_id, _ = find_window_for_pid(session_pid)

        # Method 1: If window_id is known and xdotool available
        if window_id and shutil.which("xdotool"):
            return self._inject_via_xdotool(window_id, text)

        # Method 2: Wayland fallback using wtype
        if shutil.which("wtype"):
            return self._inject_via_wtype(text)

        # Method 3: ydotool fallback
        if shutil.which("ydotool"):
            return self._inject_via_ydotool(text)

        return False

    def _inject_via_xdotool(self, window_id: str, text: str) -> bool:
        try:
            # Activate window first
            activate_window(window_id)
            time.sleep(0.12)
            # Type text
            subprocess.run(["xdotool", "type", "--delay", "12", "--", text], check=True, timeout=5.0)
            time.sleep(0.05)
            # Send Enter
            subprocess.run(["xdotool", "key", "Return"], check=True, timeout=2.0)
            return True
        except Exception as e:
            print(f"xdotool error on win {window_id}: {e}")
            return False

    def _inject_via_wtype(self, text: str) -> bool:
        try:
            subprocess.run(["wtype", text], check=True, timeout=5.0)
            time.sleep(0.05)
            subprocess.run(["wtype", "-k", "Return"], check=True, timeout=2.0)
            return True
        except Exception as e:
            print(f"wtype error: {e}")
            return False

    def _inject_via_ydotool(self, text: str) -> bool:
        try:
            subprocess.run(["ydotool", "type", text], check=True, timeout=5.0)
            time.sleep(0.05)
            subprocess.run(["ydotool", "key", "28:1", "28:0"], check=True, timeout=2.0)  # Enter key
            return True
        except Exception as e:
            print(f"ydotool error: {e}")
            return False
