import os
import tempfile
import pytest
from coterminal.config import AgentConfig, ProjectRule
from coterminal.scanner import TerminalScanner, TerminalSession
from coterminal.injector import TerminalInjector
from coterminal.orchestrator import ReplyAgentLoop
from coterminal.windows import get_parent_pid
from coterminal.events import Event, EventStore, make_proc_uri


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
events_file: "/tmp/custom_events.yaml"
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
        assert cfg.events_file == "/tmp/custom_events.yaml"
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


def test_orchestrator_loop_with_cooldown(monkeypatch, tmp_path):
    events_file = str(tmp_path / "events.yaml")
    cfg = AgentConfig(dry_run=True, cooldown_seconds=999999, events_file=events_file)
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
        ),
        TerminalSession(
            pid=99992,
            name="agy",
            cmdline="agy",
            pts_dev="/dev/pts/100",
            state="S",
            wchan="futex_do_wait",
            is_waiting=False,
            busy_reason="child_task:python3",
            cwd="/home/tom/test2",
            terminal_app="gnome-terminal",
        ),
    ]
    monkeypatch.setattr(loop.scanner, "scan_sessions", lambda: list(mock_sessions))
    from coterminal.context import TerminalContext
    monkeypatch.setattr(loop.context_reader, "read", lambda _: TerminalContext(">", "fixture", 0))

    # First run will process waiting sessions and write events
    res1 = loop.run_once()
    assert len(res1) == 1

    # Check event store recorded InputInjected event and SessionDiscovered with busy_reason
    events = loop.event_store.read_all()
    assert any(e.event == "InputInjected" for e in events)
    discovered = [e for e in events if e.event == "SessionDiscovered"]
    assert len(discovered) == 2
    busy_ev = next(e for e in discovered if e.uri == "proc://99992/pts/100")
    assert busy_ev.payload.get("is_waiting") is False
    assert busy_ev.payload.get("busy_reason") == "child_task:python3"

    # Immediate second run will skip them due to cooldown
    res2 = loop.run_once()
    assert len(res2) == 0

    events2 = loop.event_store.read_all()
    assert any(e.event == "CooldownSkipped" for e in events2)


def test_windows_parent_pid():
    my_pid = os.getpid()
    ppid = get_parent_pid(my_pid)
    assert ppid is not None
    assert ppid > 0


def test_injector_ydotool_socket_and_wtype_fallback(monkeypatch):
    injector = TerminalInjector()
    sock = injector._detect_ydotool_socket()
    assert sock is None or isinstance(sock, str)

    injector._wtype_supported = True
    monkeypatch.setattr("shutil.which", lambda command: "/usr/bin/wtype")
    monkeypatch.setattr(
        "subprocess.run",
        lambda *args, **kwargs: type("CompletedProcess", (), {"returncode": 1, "stderr": "Compositor does not support the virtual keyboard protocol", "stdout": ""})(),
    )
    res = injector._inject_via_wtype("test")
    assert res is False
    assert injector._wtype_supported is False


def test_scanner_filters_daemons_without_tty():
    scanner = TerminalScanner(resolve_windows=False)
    assert "xterm" in scanner.TERMINAL_EMULATORS
    assert "gnome-terminal" in scanner.TERMINAL_EMULATORS
    assert "bash" in scanner.TERMINAL_EMULATORS


def test_events_cqrs_es_serialization_and_replay(tmp_path):
    events_file = tmp_path / "test_events.yaml"
    store = EventStore(events_file)

    ev1 = Event(
        uri="proc://542885/pts/24",
        event="InputInjected",
        ts="2026-10-11T12:00:00Z",
        params={"agent": "codex", "app": "gnome-terminal", "disp": ":1"},
        payload={"input": "echo test", "status": "success"},
    )
    line1 = ev1.to_line()
    assert "uri: proc://542885/pts/24" in line1
    assert "event: InputInjected" in line1
    assert '{"input": "echo test", "status": "success"}' in line1

    # Test deserialization
    parsed1 = Event.from_line(line1)
    assert parsed1 is not None
    assert parsed1.uri == "proc://542885/pts/24"
    assert parsed1.event == "InputInjected"
    assert parsed1.params["agent"] == "codex"
    assert parsed1.payload["input"] == "echo test"

    # Append to store and replay
    store.append(ev1)

    ev2 = Event(
        uri="proc://542885/pts/24",
        event="InputInjected",
        ts="2026-10-11T12:05:00Z",
        params={"agent": "codex"},
        payload={"input": "continue", "status": "success"},
    )
    store.append(ev2)

    all_events = store.read_all()
    assert len(all_events) == 2

    # Replay projection
    projection = store.replay()
    assert projection.total_events == 2
    assert "proc://542885/pts/24" in projection.sessions
    sess = projection.sessions["proc://542885/pts/24"]
    assert sess.injection_count == 2
    assert sess.last_input == "continue"
    assert sess.last_injected == "2026-10-11T12:05:00Z"
    assert sess.pid == 542885
    assert sess.pts_dev == "/dev/pts/24"


def test_user_line_format_and_arbitrary_parameters(tmp_path):
    events_file = tmp_path / "user_events.yaml"
    store = EventStore(events_file)

    # User's exact requested line pattern: uri: proc://xx/xx {"input": "test"}
    line_simple = 'uri: proc://1234/pts/5 {"input": "test"}'
    ev_simple = Event.from_line(line_simple)
    assert ev_simple is not None
    assert ev_simple.uri == "proc://1234/pts/5"
    assert ev_simple.payload == {"input": "test"}
    assert ev_simple.event == "InputInjected"
    store.append(ev_simple)

    # Line with arbitrary multiple parameters (quotes, paths, custom tags)
    line_multi = 'uri: proc://5678/gnome-terminal agent: agy role: "worker-agent" cwd: "/home/tom/my repo" disp: :1 custom_flag: 42 {"input": "echo test", "extra": "data"}'
    ev_multi = Event.from_line(line_multi)
    assert ev_multi is not None
    assert ev_multi.uri == "proc://5678/gnome-terminal"
    assert ev_multi.params["agent"] == "agy"
    assert ev_multi.params["role"] == "worker-agent"
    assert ev_multi.params["cwd"] == "/home/tom/my repo"
    assert ev_multi.params["disp"] == ":1"
    assert ev_multi.params["custom_flag"] == "42"
    assert ev_multi.payload["input"] == "echo test"
    store.append(ev_multi)

    # Replay and verify reconstructed state
    proj = store.replay()
    assert proj.total_events == 2

    s1 = proj.sessions["proc://1234/pts/5"]
    assert s1.pid == 1234
    assert s1.pts_dev == "/dev/pts/5"
    assert s1.last_input == "test"
    assert s1.injection_count == 1

    s2 = proj.sessions["proc://5678/gnome-terminal"]
    assert s2.pid == 5678
    assert s2.agent == "agy"
    assert s2.cwd == "/home/tom/my repo"
    assert s2.last_input == "echo test"
    assert s2.injection_count == 1


def test_make_proc_uri():
    assert make_proc_uri(1234, "/dev/pts/5") == "proc://1234/pts/5"
    assert make_proc_uri(5678, app="gnome-terminal") == "proc://5678/gnome-terminal"
    assert make_proc_uri(9999) == "proc://9999/terminal"


def test_tabs_discovery_and_mapping():
    from coterminal.tabs import (
        find_gnome_terminal_server_pid,
        get_gnome_terminal_tabs,
        get_gnome_terminal_tab_for_session,
    )
    server_pid = find_gnome_terminal_server_pid()
    # If running in environment with gnome-terminal
    if server_pid:
        pts_map, pid_map = get_gnome_terminal_tabs()
        assert isinstance(pts_map, dict)
        assert isinstance(pid_map, dict)
        # Any known child should resolve to an int tab index
        for pts, idx in pts_map.items():
            resolved = get_gnome_terminal_tab_for_session(999999, pts_dev=pts)
            assert resolved == idx


def test_tabs_switching_mocked(monkeypatch):
    from coterminal.tabs import switch_gnome_terminal_tab, activate_gnome_terminal_app

    called_commands = []

    def mock_run(cmd, *args, **kwargs):
        called_commands.append(cmd)
        return type("CompletedProcess", (), {"returncode": 0, "stdout": "((true, signature 'i', [<0>]),)"})()

    monkeypatch.setattr("subprocess.run", mock_run)
    monkeypatch.setattr("shutil.which", lambda x: "/usr/bin/" + x)

    ok = switch_gnome_terminal_tab(2, window_id="3")
    assert ok is True
    assert any("active-tab" in " ".join(c) for c in called_commands)

    ok_act = activate_gnome_terminal_app()
    assert ok_act is True
    assert any("org.freedesktop.Application.Activate" in " ".join(c) for c in called_commands)
    # Ensure gtk-launch is NEVER called
    assert not any("gtk-launch" in " ".join(c) for c in called_commands)


def test_activate_terminal_app_no_gtk_launch(monkeypatch):
    from coterminal.windows import activate_terminal_app

    called_commands = []

    def mock_run(cmd, *args, **kwargs):
        called_commands.append(cmd)
        return type("CompletedProcess", (), {"returncode": 0, "stdout": ""})()

    monkeypatch.setattr("subprocess.run", mock_run)
    monkeypatch.setattr("shutil.which", lambda x: "/usr/bin/" + x)

    res = activate_terminal_app("gnome-terminal")
    assert res is True
    # Ensure gtk-launch was not called
    for c in called_commands:
        assert "gtk-launch" not in c
        assert "gnome-terminal" not in c[0]


def test_events_tab_index_projection(tmp_path):
    events_file = tmp_path / "tab_events.yaml"
    store = EventStore(events_file)

    ev = Event(
        uri="proc://1234/pts/27",
        event="InputInjected",
        params={"agent": "agy", "app": "gnome-terminal", "tab": "2"},
        payload={"input": "echo test", "tab_index": 2},
    )
    store.append(ev)

    proj = store.replay()
    sess = proj.sessions["proc://1234/pts/27"]
    assert sess.tab_index == 2
    assert sess.app == "gnome-terminal"
    assert sess.last_input == "echo test"


def test_direct_pty_injection():
    injector = TerminalInjector()
    bin_path = injector._find_injector_binary()
    assert bin_path is not None
    assert os.path.exists(bin_path)

    res = injector._inject_via_direct_pty("/dev/pts/nonexistent9999", "test")
    assert res is False


def test_active_child_tasks_detection():
    from coterminal.scanner import TerminalScanner, is_persistent_sidecar

    assert is_persistent_sidecar("twinerd-mcp", "") is True
    assert is_persistent_sidecar("python3", "/path/to/mcp-client") is True
    assert is_persistent_sidecar("python3", "python3 -m pytest") is False
    assert is_persistent_sidecar("bash", "bash test.sh") is False

    scanner = TerminalScanner(resolve_windows=False)
    ppid_map = {
        100: [101, 102],
        101: [103],
    }
    info_map = {
        101: ("twinerd-mcp", "S"),
        102: ("python3", "S"),
        103: ("xtigervnc", "S"),
    }
    active = scanner._get_active_child_tasks(100, ppid_map, info_map)
    # python3 should be detected, while twinerd-mcp and xtigervnc should be ignored
    assert len(active) == 1
    assert active[0][0] == 102
    assert active[0][1] == "python3"


def test_spinner_and_busy_indicators():
    from coterminal.scanner import BRAILLE_SPINNERS, BUSY_TITLE_WORDS

    assert "⠋" in BRAILLE_SPINNERS
    assert "⠙" in BRAILLE_SPINNERS
    assert "(running)" in BUSY_TITLE_WORDS
    assert "[thinking]" in BUSY_TITLE_WORDS


def test_injector_key_and_selectlist():
    injector = TerminalInjector()
    # Dry run key injection
    assert injector.inject_key(1234, "up", repeat=2, pts_dev="/dev/pts/1", dry_run=True) is True
    assert injector.inject_key(1234, "enter", pts_dev="/dev/pts/1", dry_run=True) is True
    # Dry run selectlist injection
    assert injector.inject_selectlist(1234, moves=["down", "down", "space"], confirm=True, pts_dev="/dev/pts/1", dry_run=True) is True


def test_direct_pty_real_keys_and_enter_submission():
    import pty
    import subprocess
    import select
    import time

    injector = TerminalInjector()
    bin_path = injector._find_injector_binary()
    if not bin_path or not os.path.exists(bin_path):
        pytest.skip("coterminal-inject binary not found")

    master, slave = pty.openpty()
    slave_name = os.ttyname(slave)

    try:
        # 1. Test text injection with Carriage Return Enter
        res = subprocess.run([bin_path, slave_name, "test_cmd"], capture_output=True, timeout=2.0)
        if res.returncode == 3 and b"TIOCSTI error" in res.stderr and b"Input/output error" in res.stderr:
            pytest.skip("kernel blocks TIOCSTI injection for unprivileged processes")
        assert res.returncode == 0
        r, _, _ = select.select([master], [], [], 0.5)
        assert master in r
        out = os.read(master, 1024)
        assert b"test_cmd\r" in out

        # 2. Test key injection (down arrow \x1b[B)
        res_key = subprocess.run([bin_path, slave_name, "--key", "down"], capture_output=True, timeout=2.0)
        assert res_key.returncode == 0
        r, _, _ = select.select([master], [], [], 0.5)
        assert master in r
        out_key = os.read(master, 1024)
        # In canonical terminal echo, ESC is rendered as ^[, so \x1b[B appears as ^[[B
        assert b"\x1b[B" in out_key or b"^[[B" in out_key

        # 3. Test keys sequence (up, space, enter)
        res_keys = subprocess.run([bin_path, slave_name, "--keys", "up,space,enter"], capture_output=True, timeout=2.0)
        assert res_keys.returncode == 0
        collected = b""
        start = time.time()
        while time.time() - start < 1.0:
            r, _, _ = select.select([master], [], [], 0.1)
            if r:
                collected += os.read(master, 1024)
                if b"\r" in collected or b"\n" in collected:
                    break
        # Up arrow appears as \x1b[A or ^[[A, space as ' ', and Enter as \r or \r\n
        assert b"\x1b[A" in collected or b"^[[A" in collected
        assert b" " in collected
        assert b"\r" in collected or b"\n" in collected
    finally:
        os.close(master)
        os.close(slave)


def test_cli_key_and_select_commands(tmp_path, monkeypatch):
    from coterminal import cli

    events_file = str(tmp_path / "cli_test_events.yaml")
    monkeypatch.setattr(
        "sys.argv",
        ["coterminal", "--events-file", events_file, "key", "--pid", "9999", "--name", "down", "--dry-run"],
    )
    rc_key = cli.main()
    assert rc_key == 0

    monkeypatch.setattr(
        "sys.argv",
        ["coterminal", "--events-file", events_file, "select", "--pid", "9999", "--down", "2", "--space", "--dry-run"],
    )
    rc_sel = cli.main()
    assert rc_sel == 0

    store = EventStore(events_file)
    events = store.read_all()
    assert any(e.event == "KeyInjected" for e in events)
    assert any(e.event == "SelectInjected" for e in events)


def test_interactive_selectlist_navigation_e2e():
    import pty
    import subprocess
    import select
    import time

    injector = TerminalInjector()
    bin_path = injector._find_injector_binary()
    if not bin_path or not os.path.exists(bin_path):
        pytest.skip("coterminal-inject binary not found")

    master, slave = pty.openpty()
    slave_name = os.ttyname(slave)

    code = r"""
import sys, tty, termios

options = ["Option 1", "Option 2", "Option 3", "Option 4"]
current = 0

fd = sys.stdin.fileno()
old = termios.tcgetattr(fd)
tty.setraw(fd)

try:
    while True:
        ch = sys.stdin.read(1)
        if ch == '\r':
            print(f"SELECTED: {options[current]}", flush=True)
            break
        elif ch == '\x1b':
            seq = sys.stdin.read(2)
            if seq == '[A':
                current = (current - 1) % len(options)
            elif seq == '[B':
                current = (current + 1) % len(options)
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, old)
"""

    proc = subprocess.Popen(
        ["python3", "-c", code],
        stdin=slave,
        stdout=slave,
        stderr=subprocess.PIPE,
        close_fds=True,
    )
    time.sleep(0.3)

    ok = injector.inject_selectlist(
        session_pid=proc.pid,
        moves=["down", "down"],
        confirm=True,
        pts_dev=slave_name,
    )
    assert ok is True

    out = b""
    start = time.time()
    while time.time() - start < 2.0:
        r, _, _ = select.select([master], [], [], 0.1)
        if r:
            out += os.read(master, 1024)
            if b"SELECTED:" in out:
                break

    proc.terminate()
    os.close(master)
    os.close(slave)

    assert b"SELECTED: Option 3" in out


def test_generate_llm_reply(monkeypatch):
    import sys
    import types
    from coterminal.llm_responder import generate_llm_reply

    mock_subllm = types.ModuleType("subllm")
    mock_resp = types.SimpleNamespace(content="Kontynuuj testy.")
    mock_subllm.complete = lambda *args, **kwargs: mock_resp

    monkeypatch.setitem(sys.modules, "subllm", mock_subllm)
    reply = generate_llm_reply("codex", "/home/tom/test", user_hint="hint")
    assert reply == "Kontynuuj testy."

    # Test failure fallback
    def mock_fail(*args, **kwargs):
        raise RuntimeError("API error")
    mock_subllm.complete = mock_fail
    assert generate_llm_reply("codex", "/home/tom/test") is None


def test_cli_stats_emit_and_service(tmp_path, monkeypatch, capsys):
    from coterminal import cli

    events_file = str(tmp_path / "cli_stats_events.yaml")
    monkeypatch.setattr(
        "sys.argv",
        ["coterminal", "--events-file", events_file, "emit", "--uri", "proc://1234/pts/1", "--event", "TestEv", "--payload", '{"k": "v"}', "--param", "agent:codex"],
    )
    assert cli.main() == 0

    monkeypatch.setattr(
        "sys.argv",
        ["coterminal", "--events-file", events_file, "stats"],
    )
    assert cli.main() == 0

    monkeypatch.setattr(
        "sys.argv",
        ["coterminal", "service"],
    )
    assert cli.main() == 0
    captured = capsys.readouterr()
    assert "coterminal.service" in captured.out


def test_cli_status_and_daemon_detection(tmp_path, monkeypatch, capsys):
    from coterminal import cli

    # 1. Test when daemon is running (mocked find_running_daemon)
    monkeypatch.setattr(
        cli,
        "find_running_daemon",
        lambda: {"pid": 12345, "cmdline": "coterminal run", "source": "/proc"},
    )
    monkeypatch.setattr("sys.argv", ["coterminal", "status"])
    assert cli.main() == 0
    captured = capsys.readouterr().out
    assert "coterminal daemon is RUNNING (PID: 12345)" in captured
    assert "Active Sessions Summary:" in captured

    # 2. Test status with --table
    monkeypatch.setattr("sys.argv", ["coterminal", "status", "--table"])
    assert cli.main() == 0
    captured_table = capsys.readouterr().out
    assert "Current terminal agent sessions:" in captured_table

    # 3. Test when daemon is stopped
    monkeypatch.setattr(cli, "find_running_daemon", lambda: None)
    monkeypatch.setattr("sys.argv", ["coterminal", "status"])
    assert cli.main() == 0
    captured_stopped = capsys.readouterr().out
    assert "coterminal daemon is STOPPED" in captured_stopped


def test_cli_send_no_enter(tmp_path, monkeypatch):
    from coterminal import cli

    events_file = str(tmp_path / "cli_send_events.yaml")
    monkeypatch.setattr(
        "sys.argv",
        ["coterminal", "--events-file", events_file, "send", "--pid", "9999", "--text", "echo hello", "--no-enter", "--dry-run"],
    )
    assert cli.main() == 0
    store = EventStore(events_file)
    events = store.read_all()
    assert any(e.payload.get("no_enter") is True for e in events)


def test_rust_scanner_and_fallback(monkeypatch):
    scanner = TerminalScanner(resolve_windows=False)
    bin_path = scanner._find_scanner_binary()
    assert bin_path is not None
    assert os.path.exists(bin_path)

    # 1. Test scanning via Rust binary
    sessions_rust = scanner.scan_sessions()
    assert isinstance(sessions_rust, list)
    for s in sessions_rust:
        assert isinstance(s.pid, int)
        assert s.name
        assert s.state

    # 2. Test fallback to pure Python scanner when binary is not found
    monkeypatch.setattr(scanner, "_find_scanner_binary", lambda: None)
    sessions_py = scanner.scan_sessions()
    assert isinstance(sessions_py, list)

    # 3. Test injector binary detection
    injector = TerminalInjector()
    inj_bin = injector._find_injector_binary()
    assert inj_bin is not None
    assert os.path.exists(inj_bin)


def test_cli_list_events_replay_and_once(tmp_path, monkeypatch, capsys):
    from coterminal import cli

    events_file = str(tmp_path / "cli_test_events.yaml")

    # 1. Test coterminal list --waiting-only, --agent, and --cwd
    monkeypatch.setattr("sys.argv", ["coterminal", "list", "--waiting-only"])
    assert cli.main() == 0
    capsys.readouterr()

    monkeypatch.setattr("sys.argv", ["coterminal", "list", "--agent", "agy", "--cwd", "coterminal"])
    assert cli.main() == 0
    capsys.readouterr()

    # 2. Test coterminal once --dry-run
    monkeypatch.setattr("sys.argv", ["coterminal", "--events-file", events_file, "once", "--dry-run"])
    assert cli.main() == 0

    # 3. Test coterminal events
    monkeypatch.setattr("sys.argv", ["coterminal", "--events-file", events_file, "events", "--tail", "10"])
    assert cli.main() == 0

    # 4. Test coterminal replay
    monkeypatch.setattr("sys.argv", ["coterminal", "--events-file", events_file, "replay"])
    assert cli.main() == 0
    out_replay = capsys.readouterr().out
    assert "COTERMINAL CQRS + ES REPLAY PROJECTION" in out_replay


def test_switch_tmux_pane_for_session(monkeypatch):
    from coterminal.tabs import switch_tmux_pane_for_session, switch_terminal_tab

    called = []

    def mock_run(cmd, *args, **kwargs):
        called.append(cmd)
        if len(cmd) > 1 and cmd[1] == "list-panes":
            return type("CompletedProcess", (), {
                "returncode": 0,
                "stdout": "%0 12345 /dev/pts/9\n%1 67890 /dev/pts/10\n",
            })()
        return type("CompletedProcess", (), {"returncode": 0, "stdout": ""})()

    monkeypatch.setattr("subprocess.run", mock_run)
    monkeypatch.setattr("shutil.which", lambda x: "/usr/bin/tmux" if x == "tmux" else None)

    # 1. Switch by PID
    res_pid = switch_tmux_pane_for_session(12345)
    assert res_pid is True
    assert any("select-pane" in c and "%0" in c for c in called)

    # 2. Switch by PTS
    res_pts = switch_tmux_pane_for_session(99999, pts_dev="/dev/pts/10")
    assert res_pts is True
    assert any("select-pane" in c and "%1" in c for c in called)

    # 3. Via high-level switch_terminal_tab with app='tmux'
    res_tab = switch_terminal_tab(12345, pts_dev="/dev/pts/9", app="tmux")
    assert res_tab == 0






