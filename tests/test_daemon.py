"""Shutdown regressions: exact selection, activation order and real process exit."""

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from coterminal import cli, daemon


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch, tmp_path):
    monkeypatch.setattr(daemon.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


@pytest.mark.parametrize(
    "argv",
    [
        ["coterminal", "run", "--interval", "180"],
        ["/usr/local/bin/coterminal", "daemon"],
        ["terminal-reply-agent"],
        ["coterminal", "--dry-run"],
        ["coterminal", "--config", "/tmp/config.yaml", "run"],
        ["coterminal", "--reply", "status"],
        ["python3.13", "/usr/local/bin/coterminal", "run"],
        ["python", "/usr/local/bin/terminal-reply-agent", "daemon"],
        ["python3", "-u", "-m", "coterminal", "run"],
        ["python3", "-m", "coterminal.cli"],
        ["python3", "/repo/src/coterminal/cli.py", "run"],
        ["python3", "/repo/src/coterminal/__main__.py", "daemon"],
    ],
)
def test_match_watchers(argv):
    assert daemon.is_daemon_command(argv)


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["coterminal", "stop"],
        ["coterminal", "down"],
        ["coterminal", "once"],
        ["coterminal", "--once"],
        ["coterminal", "status"],
        ["coterminal", "service"],
        ["coterminal", "run", "--help"],
        ["coterminal", "--help"],
        ["coterminal", "--reply", "run", "once"],
        ["coterminal", "--config"],
        ["bash", "-c", "cd /repo/coterminal && coterminal run"],
        ["codex", "please run coterminal"],
        ["pytest", "/repo/coterminal/tests/test_run.py"],
        ["python3", "-c", "print('coterminal run')"],
        ["python3", "unrelated.py", "coterminal", "run"],
        ["python3", "run.py", "run"],
        ["coterminal-inject", "run"],
    ],
)
def test_never_match_other_commands(argv):
    assert not daemon.is_daemon_command(argv)


def test_relative_repo_launcher_uses_process_cwd(tmp_path):
    package = tmp_path / "src/coterminal"
    package.mkdir(parents=True)
    (package / "cli.py").touch()
    assert daemon.is_daemon_command(["python3", "run.py", "run"], cwd=tmp_path)


def test_stop_activation_units_before_services(monkeypatch):
    calls = []

    def systemctl(scope, *args):
        calls.append((scope, args))
        if args[0] == "list-units":
            output = "coterminal@work.service loaded active running\ncoterminal-watch.path loaded active waiting\n"
        elif args[0] == "list-unit-files":
            output = "coterminal.service enabled\ncoterminal.timer enabled\ncoterminal.socket enabled\ncoterminal@.service disabled\nunrelated.service enabled\n"
        else:
            output = ""
        return subprocess.CompletedProcess(args, 0, output, "")

    monkeypatch.setattr(daemon.shutil, "which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr(daemon, "_systemctl", systemctl)
    assert daemon._stop_systemd_units()
    for scope in ("user", "system"):
        stops = [
            args[1:] for call_scope, args in calls if call_scope == scope and args[0] == "stop"
        ]
        assert stops == [
            ("coterminal-watch.path", "coterminal.socket", "coterminal.timer"),
            ("coterminal.service", "coterminal@work.service"),
        ]


def test_permission_failure_does_not_claim_success(monkeypatch, tmp_path, capsys):
    def systemctl(scope, *args):
        if args[0] == "stop":
            return subprocess.CompletedProcess(args, 1, "", "Interactive authentication required")
        return subprocess.CompletedProcess(args, 0, "coterminal.service enabled\n", "")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(daemon.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(daemon.shutil, "which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr(daemon, "_systemctl", systemctl)
    monkeypatch.setattr(daemon, "find_running_daemons", list)
    assert daemon.stop_all() == 1
    assert "shutdown incomplete" in capsys.readouterr().out


def test_no_matching_unit_files_is_success(monkeypatch):
    monkeypatch.setattr(daemon.shutil, "which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr(
        daemon,
        "_systemctl",
        lambda scope, *args: subprocess.CompletedProcess(args, 1, "", ""),
    )
    assert daemon._stop_systemd_units()


def test_stopping_transient_timer_can_unload_its_service(monkeypatch):
    stopped = set()

    def systemctl(scope, *args):
        if args[0] == "stop":
            assert args[1:] == ("coterminal-test.timer",)
            stopped.add(scope)
            output = ""
        elif scope in stopped:
            output = ""
        else:
            output = "coterminal-test.timer loaded\ncoterminal-test.service loaded\n"
        return subprocess.CompletedProcess(args, 0, output, "")

    monkeypatch.setattr(daemon.shutil, "which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr(daemon, "_systemctl", systemctl)
    assert daemon._stop_systemd_units()
    assert stopped == {"user", "system"}


def test_inaccessible_systemd_manager_is_failure(monkeypatch):
    monkeypatch.setattr(daemon.shutil, "which", lambda name: "/usr/bin/systemctl")
    monkeypatch.setattr(
        daemon,
        "_systemctl",
        lambda scope, *args: subprocess.CompletedProcess(
            args, 1, "", "Failed to connect to bus: Permission denied"
        ),
    )
    assert not daemon._stop_systemd_units()


def test_missing_systemd_is_supported(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(daemon.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(daemon.shutil, "which", lambda name: None)
    monkeypatch.setattr(daemon, "find_running_daemons", list)
    (tmp_path / ".coterminal.pid").write_text("999999999")
    assert daemon.stop_all() == 0
    assert not (tmp_path / ".coterminal.pid").exists()
    assert daemon.stop_all() == 0


@pytest.mark.parametrize("use_pidfd", [False, True])
def test_pid_reuse_is_not_signalled(monkeypatch, use_pidfd):
    old = daemon.RunningDaemon(12345, ("coterminal", "run"), "1", None)
    replacement = daemon.RunningDaemon(12345, ("coterminal", "run"), "2", None)
    monkeypatch.setattr(daemon, "_read_daemon", lambda pid: replacement)

    def unexpected_signal(*args):
        pytest.fail("a reused PID must never be signalled")

    if use_pidfd:
        monkeypatch.setattr(daemon.os, "pidfd_open", lambda pid: 99, raising=False)
        monkeypatch.setattr(daemon.os, "close", lambda fd: None)
        monkeypatch.setattr(daemon.signal, "pidfd_send_signal", unexpected_signal, raising=False)
    else:
        monkeypatch.delattr(daemon.os, "pidfd_open", raising=False)
        monkeypatch.setattr(daemon.os, "kill", unexpected_signal)
    daemon._send_signal(old, signal.SIGTERM)


@pytest.mark.parametrize("ignore_term", [False, True])
def test_stop_multiple_real_processes_from_other_directories(monkeypatch, tmp_path, ignore_term):
    script = tmp_path / "coterminal"
    script.write_text(
        "import signal, time\n"
        + ("signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if ignore_term else "")
        + "print('ready', flush=True)\ntime.sleep(60)\n"
    )
    processes = []
    dirs = [tmp_path / "one", tmp_path / "two"]
    try:
        for index, directory in enumerate(dirs):
            directory.mkdir()
            process = subprocess.Popen(
                [sys.executable, str(script), "run" if index == 0 else "daemon"],
                cwd=directory,
                stdout=subprocess.PIPE,
                text=True,
            )
            processes.append(process)
            assert process.stdout.readline().strip() == "ready"
        # One daemon has a PID file; the other must still be found globally.
        (dirs[0] / ".coterminal.pid").write_text(str(processes[0].pid))
        caller = tmp_path / "caller"
        caller.mkdir()
        monkeypatch.chdir(caller)
        monkeypatch.setattr(daemon.Path, "home", lambda: tmp_path)
        monkeypatch.setattr(daemon, "_stop_systemd_units", lambda: True)
        scan = daemon.find_running_daemons
        pids = {process.pid for process in processes}
        # Tests signal only processes they own, preserving any host watcher.
        monkeypatch.setattr(
            daemon, "find_running_daemons", lambda: [d for d in scan() if d.pid in pids]
        )
        assert {d.pid for d in daemon.find_running_daemons()} == pids
        assert daemon.stop_all(timeout=0.1) == 0
        expected_signal = signal.SIGKILL if ignore_term else signal.SIGTERM
        assert all(process.wait(timeout=2) == -expected_signal for process in processes)
        assert not (dirs[0] / ".coterminal.pid").exists()
        assert daemon.stop_all(timeout=0) == 0
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=2)
            process.stdout.close()


@pytest.mark.parametrize("command", ["stop", "down"])
def test_cli_stop_bypasses_config_scanner_and_event_store(monkeypatch, tmp_path, command):
    pid_file = tmp_path / "custom.pid"
    calls = []
    monkeypatch.setattr(
        sys, "argv", ["coterminal", command, "--pid-file", str(pid_file), "--timeout", "0"]
    )
    monkeypatch.setattr(cli, "stop_all", lambda **kwargs: calls.append(kwargs) or 1)

    def unexpected_load(*args):
        pytest.fail("stop must not initialize the agent or event store")

    monkeypatch.setattr(cli.AgentConfig, "load", unexpected_load)
    assert cli.main() == 1
    assert calls == [{"pid_file": pid_file, "timeout": 0}]


@pytest.mark.parametrize("timeout", ["-1", "nan", "inf"])
def test_invalid_timeout_is_rejected(monkeypatch, timeout):
    monkeypatch.setattr(sys, "argv", ["coterminal", "stop", "--timeout", timeout])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2


def test_service_print_does_not_start_a_watcher(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["coterminal", "service"])

    def unexpected_loop(*args, **kwargs):
        pytest.fail("printing a service unit must not start a watcher")

    monkeypatch.setattr(cli, "ReplyAgentLoop", unexpected_loop)
    assert cli.main() == 0
    assert "Restart=always" in capsys.readouterr().out


def test_make_stop_uses_cli_and_custom_pid_path(tmp_path):
    executable = tmp_path / "coterminal"
    executable.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n")
    executable.chmod(0o755)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["make", "--no-print-directory", "stop", "PID_FILE=custom pid.file"],
        cwd=root,
        env={**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"]},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["stop", "--pid-file", "custom pid.file"]
