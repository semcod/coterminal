"""Injects responses into terminal sessions using direct PTY injection and targeted window tools."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import List, Optional

from coterminal.context import find_tmux_pane
from coterminal.keyboard import parse_key
from coterminal.windows import get_proc_pts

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
            str(
                Path(__file__).resolve().parent.parent.parent
                / "crates"
                / "coterminal-rs"
                / "target"
                / "release"
                / "coterminal-inject"
            ),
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
        if not 1 <= repeat <= 256:
            raise ValueError("repeat must be between 1 and 256")
        sequences = (
            [parse_key(key).data] * repeat if key else [parse_key(k).data for k in keys or []]
        )
        if not pts_dev or not os.path.exists(pts_dev):
            return False

        bin_path = self._find_injector_binary()
        cmd = []
        if bin_path:
            cmd = [bin_path, pts_dev]
            if sequences:
                cmd.extend(["--raw", b"".join(sequences).decode("ascii")])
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
                if sequences:
                    for seq in sequences:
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

    @staticmethod
    def _inject_via_tmux(session_pid, pts_dev, *, text=None, keys=None, no_enter=False):
        pane = find_tmux_pane(session_pid, pts_dev)
        if not pane:
            return None
        command, pane_id = pane
        try:
            if text is not None:
                subprocess.run(
                    [*command, "send-keys", "-t", pane_id, "-l", "--", text],
                    check=True,
                    capture_output=True,
                    timeout=3,
                )
                if not no_enter:
                    subprocess.run(
                        [*command, "send-keys", "-t", pane_id, "Enter"],
                        check=True,
                        capture_output=True,
                        timeout=3,
                    )
            elif keys:
                data = b"".join(parse_key(key).data for key in keys)
                subprocess.run(
                    [*command, "send-keys", "-t", pane_id, "-H", *[f"{byte:02x}" for byte in data]],
                    check=True,
                    capture_output=True,
                    timeout=3,
                )
            return True
        except (OSError, subprocess.SubprocessError):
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
            print(
                f"[DRY RUN] Would inject reply to PID {session_pid} (pts={pts_dev}, win={window_id}, app={app}): {text!r}"
            )
            return True

        if not pts_dev:
            pts_dev = get_proc_pts(session_pid)

        tmux_result = self._inject_via_tmux(session_pid, pts_dev, text=text, no_enter=no_enter)
        if tmux_result is not None:
            return tmux_result

        # Step 2: PRIMARY METHOD - Direct PTY injection via TIOCSTI
        if pts_dev and os.path.exists(pts_dev):
            if self._inject_via_direct_pty(pts_dev, text=text, no_enter=no_enter):
                return True

        # Step 3: Targeted X11 window typing with strict --window target
        if window_id and shutil.which("xdotool"):
            if self._inject_via_xdotool(window_id, text, display=display, no_enter=no_enter):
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
        """Inject a validated key, including Shift/Ctrl/Alt navigation."""
        key_name = parse_key(key_name).name
        if not isinstance(repeat, int) or not 1 <= repeat <= 256:
            raise ValueError("repeat must be between 1 and 256")
        if dry_run:
            print(f"[DRY RUN] Would inject key '{key_name}' (x{repeat}) to PID {session_pid}")
            return True

        if not pts_dev:
            pts_dev = get_proc_pts(session_pid)

        tmux_result = self._inject_via_tmux(session_pid, pts_dev, keys=[key_name] * repeat)
        if tmux_result is not None:
            return tmux_result

        if pts_dev and os.path.exists(pts_dev):
            if self._inject_via_direct_pty(pts_dev, key=key_name, repeat=repeat):
                return True

        if window_id and shutil.which("xdotool"):
            if self._inject_keys_via_xdotool(window_id, [key_name] * repeat, display=display):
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
        keys_to_send = [parse_key(key).name for key in moves]
        if len(keys_to_send) > 256:
            raise ValueError("A sequence may contain at most 256 keys")
        if confirm:
            keys_to_send.append("enter")

        if dry_run:
            print(f"[DRY RUN] Would inject selectlist sequence {keys_to_send} to PID {session_pid}")
            return True

        if not pts_dev:
            pts_dev = get_proc_pts(session_pid)

        if not keys_to_send:
            return True
        tmux_result = self._inject_via_tmux(session_pid, pts_dev, keys=keys_to_send)
        if tmux_result is not None:
            return tmux_result

        if pts_dev and os.path.exists(pts_dev):
            if self._inject_via_direct_pty(pts_dev, keys=keys_to_send):
                return True

        if window_id and shutil.which("xdotool"):
            if self._inject_keys_via_xdotool(window_id, keys_to_send, display=display):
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
                xk = parse_key(k).x_name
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
                stderr = (res.stderr or "").casefold()
                if "not support" in stderr and "virtual keyboard protocol" in stderr:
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
