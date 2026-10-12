"""Read rendered terminal output without consuming a terminal's input queue."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from coterminal.windows import get_ancestors


def process_start(pid: int) -> str:
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]


def screen_path(pid: int) -> Path:
    state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    return state / "coterminal/screens" / f"{pid}.json"


def tmux_command(pid: int) -> list[str]:
    command = ["tmux"]
    try:
        for item in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
            if item.startswith(b"TMUX="):
                socket = os.fsdecode(item[5:]).rsplit(",", 2)[0]
                if socket:
                    command += ["-S", socket]
                break
    except OSError:
        pass
    return command


def find_tmux_pane(pid: int, pts_dev: str | None) -> tuple[list[str], str] | None:
    if not shutil.which("tmux"):
        return None
    command = tmux_command(pid)
    try:
        result = subprocess.run(
            [*command, "list-panes", "-a", "-F", "#{pane_id} #{pane_pid} #{pane_tty}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=1,
        )
        if result.returncode:
            return None
        ancestors = {pid, *get_ancestors(pid, max_depth=8)}
        matches = []
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) == 3 and (
                (parts[2] == pts_dev)
                if pts_dev
                else (parts[1].isdigit() and int(parts[1]) in ancestors)
            ):
                matches.append(parts[0])
        return (command, matches[0]) if len(matches) == 1 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


@dataclass(frozen=True)
class TerminalContext:
    text: str
    source: str
    observed_at: float

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


def clean_text(text: str, limit: int = 16000) -> str:
    text = re.sub(r"\x1b\][^\x07]*(?:\x07|\x1b\\)", "", text)
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    return "\n".join(
        line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    ).strip()[-limit:]


class ContextReader:
    def __init__(self, context_file: str | None = None, terminal_titles: dict | None = None):
        self.context_file = context_file
        self.terminal_titles = terminal_titles or {}

    def read(
        self, session, *, context_file: str | None = None, terminal_title: str | None = None
    ) -> TerminalContext | None:
        path = context_file or self.context_file
        if path:
            try:
                path = Path(path.format(pid=session.pid)).expanduser()
                with path.open("rb") as stream:
                    stream.seek(0, 2)
                    stream.seek(max(0, stream.tell() - 65536))
                    text = clean_text(stream.read().decode(errors="replace"))
                return TerminalContext(text, f"file:{path}", time.time()) if text else None
            except (OSError, ValueError, KeyError):
                return None
        for pid in [session.pid, *get_ancestors(session.pid, max_depth=8)]:
            try:
                snapshot = json.loads(screen_path(pid).read_text())
                if (
                    isinstance(snapshot, dict)
                    and snapshot.get("start_time") == process_start(pid)
                    and snapshot.get("pid") == pid
                    and snapshot.get("pts_dev") == session.pts_dev
                ):
                    text = clean_text(snapshot["text"])
                    if text:
                        return TerminalContext(text, f"wrapped:{pid}", time.time())
            except (OSError, ValueError, KeyError, IndexError, TypeError):
                pass
        pane = find_tmux_pane(session.pid, session.pts_dev)
        if pane:
            try:
                command, pane_id = pane
                result = subprocess.run(
                    [*command, "capture-pane", "-p", "-t", pane_id],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=1,
                )
                text = clean_text(result.stdout)
                if not result.returncode and text:
                    return TerminalContext(text, f"tmux:{pane_id}", time.time())
            except (OSError, subprocess.TimeoutExpired):
                pass
        title = (
            terminal_title
            or self.terminal_titles.get(str(session.pid))
            or self.terminal_titles.get(session.pts_dev)
        )
        if title:
            try:
                helper = Path(__file__).with_name("_accessibility.py")
                result = subprocess.run(
                    ["/usr/bin/python3", str(helper), str(title)],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=3,
                )
                data = json.loads(result.stdout) if result.returncode == 0 else {}
                text = clean_text(data.get("text", "")) if isinstance(data, dict) else ""
                if text:
                    return TerminalContext(text, f"atspi:{title}", time.time())
            except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
                pass
        return None
