"""Discover and stop coterminal watchers and their systemd activation units."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

ENTRY_POINTS = {"coterminal", "terminal-reply-agent"}
UNIT_PATTERN = re.compile(
    r"^(?:coterminal|terminal-reply-agent)(?:[-@.].*)?\.(?:service|timer|socket|path)$"
)


def is_daemon_command(argv: list[str] | tuple[str, ...], cwd: Path | None = None) -> bool:
    """Match the actual CLI invocation, never text inside a shell command."""
    if not argv:
        return False
    executable = Path(argv[0]).name
    args = list(argv[1:])
    if executable not in ENTRY_POINTS:
        if not re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", executable):
            return False
        while args and args[0] in {"-u", "-B", "-E", "-s", "-S", "-I", "-O", "-OO"}:
            args.pop(0)
        if args[:2] in (["-m", "coterminal"], ["-m", "coterminal.cli"]):
            args = args[2:]
        elif args:
            script = Path(args.pop(0))
            if not script.is_absolute() and cwd is not None:
                script = cwd / script
            package_script = (
                script.name in {"cli.py", "__main__.py"} and script.parent.name == "coterminal"
            )
            repo_script = (
                script.name == "run.py"
                and script.is_absolute()
                and (script.parent / "src/coterminal/cli.py").is_file()
            )
            if not (script.name in ENTRY_POINTS or package_script or repo_script):
                return False
        else:
            return False

    # Skip option values so '--reply run' does not become a daemon subcommand.
    value_options = {"--config", "--events-file", "--interval", "--reply"}
    while args:
        option = args.pop(0)
        if option in {"--once", "--help", "-h", "--version"}:
            return False
        if option in value_options:
            if not args:
                return False
            args.pop(0)
        elif (
            option.split("=", 1)[0] in value_options
            and "=" in option
            or option in {"--dry-run", "--subllm"}
        ):
            continue
        elif option in {"run", "daemon"}:
            return not any(arg in {"--help", "-h", "--once"} for arg in args)
        else:
            return False
    return True  # The CLI's default action is the continuous watcher.


@dataclass(frozen=True)
class RunningDaemon:
    pid: int
    argv: tuple[str, ...]
    start_time: str
    cwd: Path | None


def _read_daemon(pid: int) -> RunningDaemon | None:
    try:
        proc = Path("/proc") / str(pid)
        argv = tuple(
            os.fsdecode(arg) for arg in (proc / "cmdline").read_bytes().split(b"\0") if arg
        )
        try:
            cwd = (proc / "cwd").resolve(strict=True)
        except OSError:
            cwd = None
        if not is_daemon_command(argv, cwd):
            return None
        fields = (proc / "stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] in {"Z", "X"}:
            return None
        start_time = fields[19]
        return RunningDaemon(pid, argv, start_time, cwd)
    except (OSError, ValueError, IndexError):
        return None


def find_running_daemons() -> list[RunningDaemon]:
    daemons = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and int(entry.name) != os.getpid():
            daemon = _read_daemon(int(entry.name))
            if daemon is not None:
                daemons.append(daemon)
    return sorted(daemons, key=lambda daemon: daemon.pid)


def _is_alive(daemon: RunningDaemon) -> bool:
    current = _read_daemon(daemon.pid)
    return current is not None and current.start_time == daemon.start_time


def _send_signal(daemon: RunningDaemon, sig: signal.Signals) -> None:
    # A pidfd prevents signalling a different process after PID reuse.
    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        fd = os.pidfd_open(daemon.pid)
        try:
            if _is_alive(daemon):
                signal.pidfd_send_signal(fd, sig)
        finally:
            os.close(fd)
    elif _is_alive(daemon):
        os.kill(daemon.pid, sig)


def _systemctl(scope: str, *args: str) -> subprocess.CompletedProcess:
    command = ["systemctl"]
    if scope == "user":
        command.append("--user")
    return subprocess.run(
        [*command, "--no-ask-password", *args],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


def _list_systemd_units(scope: str) -> tuple[set[str], bool]:
    units = set()
    ok = True
    for operation in ("list-units", "list-unit-files"):
        result = _systemctl(
            scope,
            operation,
            "--all",
            "--plain",
            "--no-legend",
            "--no-pager",
            "coterminal*",
            "terminal-reply-agent*",
        )
        # systemctl returns 1 when no installed unit matches the patterns.
        if result.returncode == 1 and not result.stdout.strip() and not result.stderr.strip():
            continue
        if result.returncode:
            detail = result.stderr.strip()
            # A missing manager (e.g. a container) cannot restart a daemon.
            unavailable = any(
                message in detail
                for message in (
                    "No such file or directory",
                    "No medium found",
                    "not been booted with systemd",
                )
            )
            print(f"systemd ({scope}) unavailable: {detail}")
            ok = unavailable
            break
        units.update(
            line.split()[0]
            for line in result.stdout.splitlines()
            if line.split()
            and UNIT_PATTERN.fullmatch(line.split()[0])
            and "@." not in line.split()[0]  # Uninstantiated service templates.
        )
    return units, ok


def _stop_systemd_units() -> bool:
    if shutil.which("systemctl") is None:
        return True
    ok = True
    for scope in ("user", "system"):
        try:
            units, discovered = _list_systemd_units(scope)
            ok = discovered and ok
            # Stop timers/sockets/path watchers before stopping restartable services.
            for suffixes in ((".timer", ".socket", ".path"), (".service",)):
                group = sorted(unit for unit in units if unit.endswith(suffixes))
                if not group:
                    continue
                result = _systemctl(scope, "stop", *group)
                if result.returncode:
                    print(
                        f"Failed to stop systemd ({scope}): {', '.join(group)}: {result.stderr.strip()}"
                    )
                    if scope == "system" and os.geteuid() != 0:
                        print("System services may require: sudo systemctl stop " + " ".join(group))
                    ok = False
                else:
                    print(f"Stopped systemd ({scope}): {', '.join(group)}")
                if suffixes != (".service",):
                    # Stopping a transient timer may unload its inactive service.
                    units, discovered = _list_systemd_units(scope)
                    ok = discovered and ok
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"Failed to stop systemd ({scope}): {exc}")
            ok = False
    return ok


def _wait_for_exit(daemons: list[RunningDaemon], timeout: float) -> list[RunningDaemon]:
    deadline = time.monotonic() + timeout
    remaining = [daemon for daemon in daemons if _is_alive(daemon)]
    while remaining and time.monotonic() < deadline:
        time.sleep(min(0.05, max(0, deadline - time.monotonic())))
        remaining = [daemon for daemon in remaining if _is_alive(daemon)]
    return remaining


def stop_all(pid_file: Path | None = None, timeout: float = 3) -> int:
    """Stop activation units, then every watcher visible on this host."""
    initial = find_running_daemons()
    ok = _stop_systemd_units()
    daemons = find_running_daemons()
    all_daemons = {(daemon.pid, daemon.start_time): daemon for daemon in [*initial, *daemons]}

    for daemon in daemons:
        try:
            _send_signal(daemon, signal.SIGTERM)
            print(f"Stopping coterminal daemon (PID: {daemon.pid})...")
        except ProcessLookupError:
            pass
        except OSError as exc:
            print(f"Failed to stop PID {daemon.pid}: {exc}")
            ok = False

    for daemon in _wait_for_exit(daemons, timeout):
        try:
            _send_signal(daemon, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError as exc:
            print(f"Failed to kill PID {daemon.pid}: {exc}")
            ok = False
    _wait_for_exit(daemons, 1)

    remaining = find_running_daemons()
    if remaining:
        print("coterminal still running (PIDs: " + ", ".join(str(d.pid) for d in remaining) + ").")
        ok = False

    state_root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    pid_files = {
        pid_file or Path(".coterminal.pid"),
        Path.home() / ".local/state/coterminal/coterminal.pid",
        state_root / "coterminal/coterminal.pid",
    }
    pid_files.update(d.cwd / ".coterminal.pid" for d in all_daemons.values() if d.cwd)
    for path in pid_files:
        try:
            content = path.read_text().strip()
            if not content.isdigit() or _read_daemon(int(content)) is None:
                path.unlink(missing_ok=True)
        except FileNotFoundError:
            pass
        except OSError as exc:
            print(f"Failed to remove PID file {path}: {exc}")
            ok = False

    if ok:
        print(f"coterminal stopped ({len(all_daemons)} daemon(s)).")
    else:
        print("coterminal shutdown incomplete; see errors above.")
    return 0 if ok else 1
