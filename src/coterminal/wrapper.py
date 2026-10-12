"""Run an agent in a PTY and publish its rendered screen for exact PID matching."""

from __future__ import annotations

import fcntl
import json
import os
import pty
import selectors
import shutil
import signal
import struct
import subprocess
import sys
import termios
import tty

from coterminal.context import process_start, screen_path


def wrap(command: list[str]) -> int:
    import pyte

    if not command:
        raise ValueError("wrap needs a command, e.g. coterminal wrap -- codex")
    master, slave = pty.openpty()
    pts_dev = os.ttyname(slave)
    size = shutil.get_terminal_size((100, 30))
    screen = pyte.Screen(size.columns, size.lines)
    stream = pyte.ByteStream(screen)
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", size.lines, size.columns, 0, 0))

    def controlling_terminal():
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    try:
        child = subprocess.Popen(
            command,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            preexec_fn=controlling_terminal,  # noqa: PLW1509 - single-threaded CLI; assigns the controlling PTY
            close_fds=True,
        )
    except BaseException:
        os.close(master)
        os.close(slave)
        raise
    os.close(slave)
    snapshot = screen_path(child.pid)

    def stop_child():
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()

    try:
        snapshot.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        start = process_start(child.pid)
    except BaseException:
        os.close(master)
        stop_child()
        raise

    def publish():
        data = {
            "pid": child.pid,
            "start_time": start,
            "pts_dev": pts_dev,
            "text": "\n".join(screen.display),
        }
        temporary = snapshot.with_suffix(f".{os.getpid()}.tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as output:
            json.dump(data, output)
        os.replace(temporary, snapshot)

    resize_pending = False

    def request_resize(*_):
        nonlocal resize_pending
        resize_pending = True

    def resize():
        current = shutil.get_terminal_size((100, 30))
        screen.resize(lines=current.lines, columns=current.columns)
        fcntl.ioctl(
            master, termios.TIOCSWINSZ, struct.pack("HHHH", current.lines, current.columns, 0, 0)
        )
        publish()

    def terminate(signum, _):
        raise SystemExit(128 + signum)

    saved_winch = signal.signal(signal.SIGWINCH, request_resize)
    saved_signals = {sig: signal.signal(sig, terminate) for sig in (signal.SIGTERM, signal.SIGHUP)}
    saved_stdin = termios.tcgetattr(sys.stdin.fileno()) if sys.stdin.isatty() else None
    selector = selectors.DefaultSelector()
    selector.register(master, selectors.EVENT_READ, "output")
    if saved_stdin is not None:
        tty.setraw(sys.stdin.fileno())
        selector.register(sys.stdin.fileno(), selectors.EVENT_READ, "input")
    try:
        publish()
        while True:
            if resize_pending:
                resize_pending = False
                resize()
            for key, _ in selector.select(timeout=0.1):
                try:
                    data = os.read(key.fd, 65536)
                except OSError:
                    data = b""
                if not data:
                    if key.data == "output":
                        return_code = child.wait()
                        return return_code if return_code >= 0 else 128 - return_code
                    selector.unregister(key.fd)
                    continue
                if key.data == "output":
                    stream.feed(data)
                    publish()
                    sys.stdout.buffer.write(data)
                    sys.stdout.buffer.flush()
                else:
                    while data:
                        data = data[os.write(master, data) :]
    finally:
        if saved_stdin is not None:
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, saved_stdin)
        signal.signal(signal.SIGWINCH, saved_winch)
        for sig, handler in saved_signals.items():
            signal.signal(sig, handler)
        selector.close()
        os.close(master)
        snapshot.unlink(missing_ok=True)
        stop_child()
