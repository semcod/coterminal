"""Contextual interactions, key protocols and isolated terminal round trips."""

import json
import os
import pty
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from coterminal import cli
from coterminal.config import AgentConfig
from coterminal.context import ContextReader, TerminalContext, find_tmux_pane, screen_path
from coterminal.events import EventStore
from coterminal.injector import TerminalInjector
from coterminal.interaction import Action, parse_prompt, plan_action, selection_keys
from coterminal.keyboard import parse_key
from coterminal.llm_responder import generate_llm_action
from coterminal.orchestrator import ReplyAgentLoop
from coterminal.scanner import TerminalScanner, TerminalSession

MENU = "Which format?\n❯ 1. JSON (Recommended)\n  2. YAML\n  3. Text\nEnter to select"


def session(pid=98101, waiting=True):
    return TerminalSession(
        pid, "codex", "codex", "/dev/pts/fixture", "S", "wait_woken", waiting, cwd="/tmp/project"
    )


def context(text=MENU):
    return TerminalContext(text, "fixture", time.time())


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Shift+Left", b"\x1b[1;2D"),
        ("ctrl+right", b"\x1b[1;5C"),
        ("alt+up", b"\x1b[1;3A"),
        ("ctrl+shift+left", b"\x1b[1;6D"),
        ("alt+ctrl+shift+end", b"\x1b[1;8F"),
        ("shift+tab", b"\x1b[Z"),
        ("ctrl+c", b"\x03"),
        ("alt+x", b"\x1bx"),
        ("control-home", b"\x1b[1;5H"),
        ("shift+delete", b"\x1b[3;2~"),
        ("pageup", b"\x1b[5~"),
    ],
)
def test_key_protocol(name, expected):
    assert parse_key(name).data == expected


@pytest.mark.parametrize(
    "name", ["unknown", "shift+shift+left", "super+left", "ctrl+shift+a", "alt+enter", "", "+left"]
)
def test_invalid_key_never_reports_success(name):
    with pytest.raises(ValueError):
        TerminalInjector().inject_key(9999, name, dry_run=True)


def test_validate_entire_sequence_before_injection(monkeypatch):
    injector = TerminalInjector()
    calls = []
    monkeypatch.setattr(injector, "_inject_via_direct_pty", lambda *a, **kw: calls.append(kw))
    with pytest.raises(ValueError):
        injector.inject_selectlist(9999, ["down", "unknown"], pts_dev="/dev/pts/fixture")
    assert not calls


def test_menu_selection_observes_current_position():
    prompt = parse_prompt(MENU)
    assert prompt.question == "Which format?"
    assert prompt.options == ("JSON (Recommended)", "YAML", "Text")
    assert selection_keys(prompt, "YAML") == ("down", "enter")
    assert selection_keys(prompt, "JSON") == ("enter",)
    assert selection_keys(prompt, "3") == ("down", "down", "enter")
    for bad in ("4", "XML", "YA"):
        with pytest.raises(ValueError):
            selection_keys(prompt, bad)
    with pytest.raises(ValueError):
        selection_keys(parse_prompt(MENU.replace("❯", " ")), "YAML")


@pytest.mark.parametrize(
    "value",
    [
        {"type": "reply", "text": "yes\nrm -rf /"},
        {"type": "reply", "text": "\x1b[A"},
        {"type": "keys", "keys": ["unknown"]},
        {"type": "select", "choice": "YAML", "text": "yes"},
        {"type": "shell", "command": "yes"},
        {"type": "reply", "text": ""},
        [],
    ],
)
def test_action_schema_rejects_invalid_data(value):
    with pytest.raises(ValueError):
        Action.from_dict(value)


def test_rules_answer_question_instead_of_continuation():
    cfg = AgentConfig(
        interaction_rules=[
            {
                "agent": "codex",
                "match": "Which format?",
                "action": {"type": "select", "choice": "YAML"},
            }
        ]
    )
    assert plan_action(session(), context(), cfg).choice == "YAML"
    assert plan_action(session(), context(), AgentConfig()).type == "noop"
    assert plan_action(session(), context("Ready\n>"), AgentConfig()).text == "continue"
    assert (
        plan_action(
            session(),
            context("Do you want to proceed?\n❯ 1. Yes\n  2. No"),
            AgentConfig(use_subllm=True),
        ).type
        == "noop"
    )


@pytest.mark.parametrize(
    "message",
    [
        "Individual quota reached. Resets in 2h",
        "You've hit your limit · resets at 4pm",
        "You’ve hit your limit · resets at 4pm",
        "You have reached your usage limit",
        "Quota exhausted. Try again later",
        "Quota exceeded",
        "Rate limit exceeded",
        "Too many requests",
    ],
)
@pytest.mark.parametrize("use_subllm", [False, True])
def test_quota_screen_does_not_receive_continue(message, use_subllm, monkeypatch):
    def unexpected_llm(*args, **kwargs):
        pytest.fail("Exhausted quota must not invoke SubLLM")

    monkeypatch.setattr("coterminal.llm_responder.generate_llm_action", unexpected_llm)
    action = plan_action(
        session(), context(f"{message}\n>"), AgentConfig(use_subllm=use_subllm)
    )
    assert action.type == "noop"


def test_discussion_of_a_quota_is_not_a_limit_error():
    action = plan_action(session(), context("Quota remaining: 25%\n>"), AgentConfig())
    assert action.type == "reply"


@pytest.mark.parametrize("reply", ["continue", "kontynuuj"])
def test_subllm_generic_continuation_is_rejected_for_questions(monkeypatch, reply):
    monkeypatch.setitem(
        sys.modules,
        "subllm",
        SimpleNamespace(
            complete=lambda **kw: SimpleNamespace(
                content=json.dumps({"type": "reply", "text": reply})
            )
        ),
    )
    text = "What should the file be named?\n>"
    action = generate_llm_action("codex", None, text, parse_prompt(text))
    assert action.type == "noop"


def test_rule_does_not_match_old_question():
    cfg = AgentConfig(
        interaction_rules=[{"match": "Which format?", "action": {"type": "reply", "text": "YAML"}}]
    )
    assert (
        plan_action(session(), context("Which format?\nold answer\nWhat name?\n>"), cfg).type
        == "noop"
    )


def test_subllm_gets_screen_question_choices_and_goal(monkeypatch):
    calls = []

    def complete(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(content='{"type":"select","choice":"YAML"}')

    monkeypatch.setitem(sys.modules, "subllm", SimpleNamespace(complete=complete))
    result = generate_llm_action("codex", "/tmp/project", MENU, parse_prompt(MENU), "Use YAML")
    assert result.choice == "YAML"
    request = json.loads(calls[0]["messages"][1]["content"])
    assert request["terminal_output"] == MENU
    assert request["question"] == "Which format?"
    assert request["options"][1] == "YAML"
    assert request["user_goal"] == "Use YAML"
    monkeypatch.setitem(
        sys.modules,
        "subllm",
        SimpleNamespace(
            complete=lambda **kw: SimpleNamespace(content='{"type":"keys","keys":["bad"]}')
        ),
    )
    assert generate_llm_action("codex", None, MENU, parse_prompt(MENU)) is None
    assert plan_action(session(), context(), AgentConfig(use_subllm=True)).type == "noop"


def test_context_file_missing_and_escape_cleanup(tmp_path):
    path = tmp_path / "screen.txt"
    reader = ContextReader(str(path))
    assert reader.read(session()) is None
    path.write_text("\x1b[31mWhich format?\x1b[0m\r\n> ")
    assert reader.read(session()).text == "Which format?\n>"


def test_wrapped_context_rejects_reused_pid_and_wrong_terminal(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr("coterminal.context.find_tmux_pane", lambda *a: None)
    monkeypatch.setattr("coterminal.context.get_ancestors", lambda *a, **kw: [])
    monkeypatch.setattr("coterminal.context.process_start", lambda pid: "current")
    path = screen_path(session().pid)
    path.parent.mkdir(parents=True)
    data = {"pid": session().pid, "start_time": "old", "pts_dev": session().pts_dev, "text": MENU}
    path.write_text(json.dumps(data))
    assert ContextReader().read(session()) is None
    data.update(start_time="current", pts_dev="/dev/pts/wrong")
    path.write_text(json.dumps(data))
    assert ContextReader().read(session()) is None
    data["pts_dev"] = session().pts_dev
    path.write_text(json.dumps(data))
    assert ContextReader().read(session()).text == MENU
    path.write_text("[]")
    assert ContextReader().read(session()) is None


def test_tmux_ambiguous_pane_is_rejected(monkeypatch):
    monkeypatch.setattr("coterminal.context.shutil.which", lambda _: "/usr/bin/tmux")
    monkeypatch.setattr("coterminal.context.get_ancestors", lambda *a, **kw: [])
    monkeypatch.setattr(
        "coterminal.context.subprocess.run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0, stdout="%1 100 /dev/pts/fixture\n%2 200 /dev/pts/fixture"
        ),
    )
    assert find_tmux_pane(session().pid, session().pts_dev) is None


def test_nested_pty_does_not_target_ancestors_tmux_pane(monkeypatch):
    monkeypatch.setattr("coterminal.context.shutil.which", lambda _: "/usr/bin/tmux")
    monkeypatch.setattr("coterminal.context.get_ancestors", lambda *a, **kw: [100])
    monkeypatch.setattr(
        "coterminal.context.subprocess.run",
        lambda *a, **kw: SimpleNamespace(returncode=0, stdout="%1 100 /dev/pts/outer"),
    )
    assert find_tmux_pane(session().pid, "/dev/pts/inner") is None


def test_wrapper_is_not_a_second_agent_session():
    wrapped = session()
    wrapped.cmdline = "/usr/bin/python3 -m coterminal wrap -- codex"
    assert TerminalScanner._is_context_wrapper(wrapped)
    wrapped.cmdline = (
        "/usr/bin/python3 /usr/local/bin/coterminal --config config.yaml wrap -- claude"
    )
    assert TerminalScanner._is_context_wrapper(wrapped)
    wrapped.cmdline = "codex --cwd /home/tom/github/semcod/coterminal"
    assert not TerminalScanner._is_context_wrapper(wrapped)


def loop_fixture(tmp_path, monkeypatch):
    cfg = AgentConfig(
        cooldown_seconds=0,
        events_file=str(tmp_path / "events.yaml"),
        interaction_rules=[
            {"match": "Which format?", "action": {"type": "select", "choice": "YAML"}}
        ],
    )
    loop = ReplyAgentLoop(config=cfg)
    monkeypatch.setattr(loop.scanner, "scan_sessions", lambda: [session()])
    monkeypatch.setattr(loop.context_reader, "read", lambda _: context())
    calls = []
    monkeypatch.setattr(loop.injector, "inject_selectlist", lambda **kw: calls.append(kw) or True)
    return loop, calls


def test_loop_deduplicates_unchanged_prompt(tmp_path, monkeypatch):
    loop, calls = loop_fixture(tmp_path, monkeypatch)
    assert len(loop.run_once()) == 1
    assert calls[0]["moves"] == ["down", "enter"]
    assert loop.run_once() == []
    assert len(calls) == 1
    monkeypatch.setattr(
        loop.context_reader, "read", lambda _: context(MENU.replace("Text", "Plain text"))
    )
    assert len(loop.run_once()) == 1


def test_loop_skips_missing_busy_and_changing_context(tmp_path, monkeypatch):
    loop, calls = loop_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(loop.context_reader, "read", lambda _: None)
    assert loop.run_once() == []
    monkeypatch.setattr(loop.context_reader, "read", lambda _: context())
    monkeypatch.setattr(loop.scanner, "scan_sessions", lambda: [session(waiting=False)])
    assert loop.run_once() == []
    monkeypatch.setattr(loop.scanner, "scan_sessions", lambda: [session()])
    contexts = iter([context(), context("New question?")])
    monkeypatch.setattr(loop.context_reader, "read", lambda _: next(contexts))
    assert loop.run_once() == []
    assert not calls


def test_cli_contextual_choice_dry_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "target_session", lambda _: session())
    monkeypatch.setattr(cli, "process_start", lambda _: "identity")
    monkeypatch.setattr(ContextReader, "read", lambda *a, **kw: context())
    path = tmp_path / "events.yaml"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "coterminal",
            "--events-file",
            str(path),
            "interact",
            "--pid",
            "98101",
            "--choice",
            "YAML",
            "--dry-run",
        ],
    )
    assert cli.main() == 0
    assert "down" in capsys.readouterr().out
    assert EventStore(path).read_all()[0].payload["dry_run"] is True
    monkeypatch.setattr(
        sys, "argv", ["coterminal", "key", "--pid", "98101", "--name", "unknown", "--dry-run"]
    )
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2


def wait_for(predicate, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.03)
    raise AssertionError("Isolated terminal did not become ready")


@pytest.mark.parametrize("terminate", [False, True])
def test_wrapper_renders_screen_forwards_input_and_cleans_up(tmp_path, terminate):
    tool = tmp_path / "tool.py"
    metadata, result = tmp_path / "pid.json", tmp_path / "result.txt"
    tool.write_text(
        "import os,sys,tty,json,time\nfrom pathlib import Path\ntty.setraw(0)\nPath(sys.argv[1]).write_text(json.dumps({'pid':os.getpid(),'pts':os.ttyname(0)}))\nprint('\\x1b[2J\\x1b[HWhat name?\\r\\n> ',end='',flush=True)\ndata=b''\nwhile not data.endswith(b'\\r'):\n data+=os.read(0,64)\nPath(sys.argv[2]).write_bytes(data)\n"
    )
    env = os.environ.copy()
    env["XDG_STATE_HOME"] = str(tmp_path / "state")
    env["PYTHONPATH"] = str(Path(__file__).parents[1] / "src")
    master, slave = pty.openpty()
    child = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "coterminal",
            "wrap",
            "--",
            sys.executable,
            str(tool),
            str(metadata),
            str(result),
        ],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
    )
    os.close(slave)
    try:
        info = wait_for(
            lambda: (
                json.loads(metadata.read_text())
                if metadata.exists() and metadata.stat().st_size
                else None
            )
        )
        path = Path(env["XDG_STATE_HOME"]) / "coterminal/screens" / f"{info['pid']}.json"
        screen = wait_for(
            lambda: (
                json.loads(path.read_text())
                if path.exists() and "What name?" in path.read_text()
                else None
            )
        )
        assert screen["pts_dev"] == info["pts"]
        assert "\x1b" not in screen["text"]
        if terminate:
            child.terminate()
            assert child.wait(timeout=5) == 143
            assert not Path(f"/proc/{info['pid']}").exists()
        else:
            os.write(master, b"Alice\r")
            wait_for(result.exists)
            assert result.read_bytes() == b"Alice\r"
            assert child.wait(timeout=5) == 0
        assert not path.exists()
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=5)
        os.close(master)


def test_tmux_context_choice_and_shift_left_round_trip(tmp_path):
    if not shutil.which("tmux"):
        pytest.skip("tmux not installed")
    socket = tmp_path / "tmux.sock"
    metadata, result, keys = tmp_path / "pid.json", tmp_path / "choice.bin", tmp_path / "keys.bin"
    tool = tmp_path / "tool.py"
    tool.write_text(
        "import os,sys,tty,json,time\nfrom pathlib import Path\ntty.setraw(0)\nPath(sys.argv[1]).write_text(json.dumps({'pid':os.getpid(),'pts':os.ttyname(0)}))\nprint('\\x1b[2J\\x1b[HWhich format?\\r\\n❯ 1. JSON\\r\\n  2. YAML\\r\\n  3. Text',flush=True)\nfor path in sys.argv[2:]:\n data=b''\n while not data.endswith(b'\\r'):\n  data+=os.read(0,64)\n Path(path).write_bytes(data)\n print('\\x1b[2J\\x1b[HMove selection left?\\r\\n> ',flush=True)\ntime.sleep(30)\n"
    )
    command = "exec " + shlex.join(
        [sys.executable, str(tool), str(metadata), str(result), str(keys)]
    )
    subprocess.run(
        [
            "tmux",
            "-S",
            str(socket),
            "new-session",
            "-d",
            "-s",
            "fixture",
            "-x",
            "100",
            "-y",
            "30",
            command,
        ],
        check=True,
        capture_output=True,
    )
    try:
        info = wait_for(
            lambda: (
                json.loads(metadata.read_text())
                if metadata.exists() and metadata.stat().st_size
                else None
            )
        )
        selected = session(info["pid"])
        selected.pts_dev = info["pts"]
        captured = wait_for(lambda: ContextReader().read(selected))
        assert parse_prompt(captured.text).options == ("JSON", "YAML", "Text")
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).parents[1] / "src")
        command = [
            sys.executable,
            "-m",
            "coterminal",
            "--events-file",
            str(tmp_path / "events.yaml"),
            "interact",
            "--pid",
            str(info["pid"]),
        ]
        response = subprocess.run(
            [*command, "--choice", "YAML"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert response.returncode == 0, response.stdout + response.stderr
        wait_for(result.exists)
        assert result.read_bytes() == b"\x1b[B\r"
        wait_for(lambda: "Move selection left?" in ContextReader().read(selected).text)
        response = subprocess.run(
            [*command, "--keys", "shift+left,enter"],
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert response.returncode == 0, response.stdout + response.stderr
        wait_for(keys.exists)
        assert keys.read_bytes() == b"\x1b[1;2D\r"
    finally:
        subprocess.run(["tmux", "-S", str(socket), "kill-server"], check=False, capture_output=True)
