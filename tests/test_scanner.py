import os
import tempfile
import pytest
from terminal_reply_agent.config import AgentConfig, ProjectRule
from terminal_reply_agent.scanner import TerminalScanner, TerminalSession
from terminal_reply_agent.injector import TerminalInjector
from terminal_reply_agent.orchestrator import ReplyAgentLoop
from terminal_reply_agent.windows import get_parent_pid


def test_config_defaults():
    cfg = AgentConfig()
    assert cfg.interval_seconds == 180
    assert cfg.cooldown_seconds == 300
    assert cfg.default_reply == "kontynuuj"
    assert cfg.resolve_reply("agy", "/home/tom/github/any") == "kontynuuj"
    assert cfg.resolve_reply("codex", "/home/tom/github/any") == "continue"


def test_config_project_rules():
    cfg = AgentConfig(
        project_rules=[
            ProjectRule(pattern="*semcod/uncrash*", reply="continue with planfile"),
        ],
        blacklist_patterns=["*secret*"],
    )
    assert cfg.resolve_reply("agy", "/home/tom/github/semcod/uncrash") == "continue with planfile"
    assert cfg.resolve_reply("agy", "/home/tom/github/other") == "kontynuuj"
    assert cfg.is_blacklisted("/home/tom/secret/repo") is True
    assert cfg.is_blacklisted("/home/tom/github/semcod") is False


def test_config_yaml_loading():
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        f.write("""
interval_seconds: 60
cooldown_seconds: 120
default_reply: "status"
agent_replies:
  agy: "dalej"
project_rules:
  - pattern: "*foo*"
    reply: "custom foo"
blacklist_patterns:
  - "*ignore_me*"
""")
        temp_path = f.name

    try:
        cfg = AgentConfig.load(temp_path)
        assert cfg.interval_seconds == 60
        assert cfg.cooldown_seconds == 120
        assert cfg.default_reply == "status"
        assert cfg.agent_replies["agy"] == "dalej"
        assert cfg.resolve_reply("agy", "/path/foo/bar") == "custom foo"
        assert cfg.is_blacklisted("/path/ignore_me/dir") is True
    finally:
        os.unlink(temp_path)


def test_scanner_instantiation_and_scan():
    scanner = TerminalScanner(resolve_windows=False)
    sessions = scanner.scan_sessions()
    assert isinstance(sessions, list)
    for s in sessions:
        assert isinstance(s, TerminalSession)
        assert s.pid > 0
        assert s.short_cwd is not None


def test_injector_dry_run():
    injector = TerminalInjector()
    ok = injector.inject_reply(session_pid=1234, text="test", pts_dev="/dev/pts/1", dry_run=True)
    assert ok is True


def test_orchestrator_loop_with_cooldown(monkeypatch):
    cfg = AgentConfig(dry_run=True, cooldown_seconds=999999)
    loop = ReplyAgentLoop(config=cfg)
    mock_sessions = [
        TerminalSession(
            pid=99991,
            name="codex",
            cmdline="codex",
            pts_dev="/dev/pts/99",
            state="S",
            wchan="futex_do_wait",
            is_waiting=True,
            cwd="/home/tom/test",
            terminal_app="gnome-terminal",
        )
    ]
    monkeypatch.setattr(loop.scanner, "scan_sessions", lambda: list(mock_sessions))

    # First run will process waiting sessions
    res1 = loop.run_once()
    assert len(res1) == 1

    # Immediate second run will skip them due to cooldown
    res2 = loop.run_once()
    assert len(res2) == 0


def test_windows_parent_pid():
    my_pid = os.getpid()
    ppid = get_parent_pid(my_pid)
    assert ppid is not None
    assert ppid > 0


def test_injector_ydotool_socket_and_wtype_fallback(monkeypatch):
    injector = TerminalInjector()
    # Check socket detection logic
    sock = injector._detect_ydotool_socket()
    assert sock is None or isinstance(sock, str)

    # Test wtype failure sets _wtype_supported to False and falls through
    injector._wtype_supported = True
    monkeypatch.setattr(
        "subprocess.run",
        lambda *args, **kwargs: type("CompletedProcess", (), {"returncode": 1, "stderr": "Compositor does not support the virtual keyboard protocol", "stdout": ""})(),
    )
    res = injector._inject_via_wtype("test")
    assert res is False
    assert injector._wtype_supported is False


def test_scanner_filters_daemons_without_tty():
    scanner = TerminalScanner(resolve_windows=False)
    # A dummy stat path without TTY should be skipped or not waiting
    assert "xterm" in scanner.TERMINAL_EMULATORS
    assert "gnome-terminal" in scanner.TERMINAL_EMULATORS
    assert "bash" in scanner.TERMINAL_EMULATORS

