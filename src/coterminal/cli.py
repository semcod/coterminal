"""CLI interface for coterminal (CQRS + Event Sourcing terminal watcher & responder)."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

# Ensure src/ is on sys.path when executed directly
_src_dir = Path(__file__).resolve().parent.parent
if _src_dir.name == "src" and str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from coterminal.config import AgentConfig
from coterminal.context import ContextReader, process_start
from coterminal.daemon import find_running_daemons, stop_all
from coterminal.events import Event, EventStore, make_proc_uri
from coterminal.injector import TerminalInjector
from coterminal.interaction import Action, execute_action, parse_prompt, plan_action
from coterminal.keyboard import normalize_key
from coterminal.orchestrator import ReplyAgentLoop
from coterminal.scanner import TerminalScanner, TerminalSession
from coterminal.windows import get_proc_pts


def key_sequence(value):
    try:
        keys = [normalize_key(key.strip()) for key in value.split(",")]
        if not 1 <= len(keys) <= 64:
            raise ValueError("A sequence needs between 1 and 64 keys")
        return keys
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def target_session(pid):
    """Resolve an explicitly requested live terminal process without guessing a window."""
    if pid <= 0:
        raise ValueError("PID must be positive")
    scanner = TerminalScanner(resolve_windows=False)
    session = next((s for s in scanner.scan_sessions() if s.pid == pid), None)
    if session:
        return session
    try:
        proc = Path(f"/proc/{pid}")
        pts = get_proc_pts(pid)
        if not pts:
            raise ValueError(f"PID {pid} has no terminal")
        state = (proc / "stat").read_text().rsplit(")", 1)[1].split()[0]
        wchan = (proc / "wchan").read_text().strip()
        waiting = state in {"S", "I"} and wchan in {
            "futex_do_wait",
            "wait_woken",
            "n_tty_read",
            "read_chan",
            "ep_poll",
        }
        children, info = scanner._build_process_tree()
        busy = scanner._get_active_child_tasks(pid, children, info)
        if busy or scanner._has_running_thread(pid):
            waiting = False
        return TerminalSession(
            pid=pid,
            name=(proc / "comm").read_text().strip(),
            cmdline=(proc / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace"),
            pts_dev=pts,
            state=state,
            wchan=wchan,
            is_waiting=waiting,
            cwd=os.readlink(proc / "cwd"),
        )
    except OSError as error:
        raise ValueError(f"Cannot inspect PID {pid}: {error}") from error


def interact_once(args, config, store):
    try:
        session = target_session(args.pid)
        identity = process_start(session.pid)
        reader = ContextReader(config.context_file, config.terminal_titles)
        context = reader.read(
            session, context_file=args.context_file, terminal_title=args.terminal_title
        )
        if context is None:
            raise ValueError(
                "Terminal context unavailable; use coterminal wrap, tmux, --context-file or --terminal-title"
            )
        prompt = parse_prompt(context.text)
        if args.command == "context":
            print(
                json.dumps(
                    {
                        "pid": session.pid,
                        "source": context.source,
                        "text": context.text,
                        "question": prompt.question,
                        "options": prompt.options,
                        "selected": prompt.selected,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if args.answer is not None:
            action = Action.from_dict({"type": "reply", "text": args.answer})
        elif args.choice is not None:
            action = Action.from_dict({"type": "select", "choice": args.choice})
        elif args.keys is not None:
            action = Action.from_dict({"type": "keys", "keys": args.keys})
        else:
            action = plan_action(session, context, config)
        print(
            json.dumps(
                {
                    "pid": session.pid,
                    "source": context.source,
                    "question": prompt.question,
                    "options": prompt.options,
                    "action": action.as_dict(),
                    "dry_run": config.dry_run,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        if action.type == "noop":
            return 2
        current = target_session(args.pid)
        latest = reader.read(
            current, context_file=args.context_file, terminal_title=args.terminal_title
        )
        if (
            process_start(session.pid) != identity
            or current.pts_dev != session.pts_dev
            or not current.is_waiting
            or latest is None
            or latest.fingerprint != context.fingerprint
        ):
            raise ValueError("Session is busy, exited or changed its prompt before injection")
        ok = execute_action(TerminalInjector(), session, context, action, dry_run=config.dry_run)
        store.append(
            Event(
                uri=make_proc_uri(session.pid, session.pts_dev),
                event="InteractionInjected",
                params={"manual": "true"},
                payload={
                    "action": action.as_dict(),
                    "source": context.source,
                    "fingerprint": context.fingerprint,
                    "status": "success" if ok else "failed",
                    "dry_run": config.dry_run,
                },
            )
        )
        print("Success" if ok else "Failed")
        return 0 if ok else 1
    except (ValueError, OSError) as error:
        print(f"Interaction skipped: {error}", file=sys.stderr)
        return 1


def find_running_daemon() -> Optional[Dict[str, Any]]:
    """Return the first real watcher, excluding shells and unrelated processes."""
    daemons = find_running_daemons()
    if daemons:
        daemon = daemons[0]
        return {"pid": daemon.pid, "cmdline": " ".join(daemon.argv), "source": "/proc"}
    return None


def print_sessions_table(sessions):
    if not sessions:
        print("No terminal agent sessions found.")
        return

    header = f"{'PID':<8} {'AGENT':<8} {'TTY':<12} {'APP':<16} {'TAB':<6} {'STATE':<6} {'STATUS':<26} {'CWD':<28} {'WINDOW'}"
    print(header)
    print("-" * (len(header) + 20))
    for s in sessions:
        if s.is_waiting:
            status_str = "WAITING"
        else:
            status_str = f"BUSY ({s.busy_reason or 'running'})"
        app = s.terminal_app or "-"
        tab_str = f"#{s.tab_index}" if s.tab_index is not None else "-"
        win = f"[{s.window_id}] {s.window_title}" if s.window_id else "-"
        print(
            f"{s.pid:<8} {s.name:<8} {str(s.pts_dev):<12} {app:<16} {tab_str:<6} {s.state:<6} {status_str:<26} {s.short_cwd:<28} {win[:35]}"
        )


def print_replay_projection(projection):
    print("=" * 70)
    print(f"COTERMINAL CQRS + ES REPLAY PROJECTION (Total Events: {projection.total_events})")
    print("=" * 70)
    if not projection.sessions:
        print("No session events recorded in store.")
        return

    print(f"Event breakdown: {projection.event_counts}")
    print("-" * 70)
    for uri, sess in sorted(projection.sessions.items()):
        print(f"URI:           {uri}")
        tab_info = f" | Tab: #{sess.tab_index}" if sess.tab_index is not None else ""
        print(f"  Agent:       {sess.agent or 'unknown'} | App: {sess.app or 'unknown'}{tab_info}")
        if sess.cwd:
            print(f"  Directory:   {sess.cwd}")
        print(f"  First seen:  {sess.first_seen}")
        print(f"  Last seen:   {sess.last_seen}")
        print(f"  Injections:  {sess.injection_count}")
        if sess.last_input:
            print(f"  Last input:  {sess.last_input!r} at {sess.last_injected}")
        print()


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="coterminal",
        description="Event-sourced Ubuntu terminal agent monitor and responder (CQRS + ES).",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Path to YAML configuration file",
    )
    parser.add_argument(
        "--events-file",
        type=str,
        default=None,
        help="Path to CQRS+ES events YAML/JSON log file",
    )

    subparsers = parser.add_subparsers(dest="command")

    wrap_parser = subparsers.add_parser(
        "wrap", help="Run a tool in a terminal with an exactly matched readable screen"
    )
    wrap_parser.add_argument(
        "tool_command", nargs=argparse.REMAINDER, help="Command, e.g. -- codex"
    )

    context_parser = subparsers.add_parser(
        "context", help="Read the selected terminal's current question and options"
    )
    interact_parser = subparsers.add_parser(
        "interact", help="Answer the current question or select an observed menu option"
    )
    for context_command in (context_parser, interact_parser):
        context_command.add_argument("--pid", type=int, required=True)
        context_command.add_argument("--context-file", help="Explicit text source; supports {pid}")
        context_command.add_argument(
            "--terminal-title", help="Exact accessible terminal tab or window title"
        )
    action_options = interact_parser.add_mutually_exclusive_group()
    action_options.add_argument(
        "--answer", help="Explicit single-line answer, submitted with Enter"
    )
    action_options.add_argument("--choice", help="Exact visible option label or 1-based number")
    action_options.add_argument(
        "--keys", type=key_sequence, help="Comma-separated sequence, e.g. shift+left,enter"
    )
    interact_parser.add_argument(
        "--subllm",
        action="store_true",
        help="Choose an action using the observed screen and user goal",
    )
    interact_parser.add_argument("--goal", help="User goal guiding contextual SubLLM answers")
    interact_parser.add_argument(
        "--dry-run", action="store_true", help="Inspect the planned action without typing"
    )

    # Command: list / scan
    scan_parser = subparsers.add_parser(
        "list", aliases=["scan"], help="List detected terminal agent sessions"
    )
    scan_parser.add_argument(
        "--waiting-only", action="store_true", help="Show only sessions waiting for input"
    )
    scan_parser.add_argument(
        "--agent", type=str, default=None, help="Filter sessions by agent name (e.g. agy, codex)"
    )
    scan_parser.add_argument(
        "--cwd",
        "--filter",
        dest="cwd",
        type=str,
        default=None,
        help="Filter sessions by path substring in CWD",
    )

    # Command: once
    once_parser = subparsers.add_parser("once", help="Run a single scan & reply cycle")
    once_parser.add_argument("--dry-run", action="store_true", help="Simulate without typing")
    once_parser.add_argument("--reply", type=str, default=None, help="Override reply text")
    once_parser.add_argument(
        "--subllm", action="store_true", help="Use SubLLM (Gemini) to generate replies"
    )
    once_parser.add_argument("--goal", help="User goal guiding contextual SubLLM answers")

    # Command: run / daemon
    run_parser = subparsers.add_parser(
        "run", aliases=["daemon"], help="Run continuous cyclic watcher loop"
    )
    run_parser.add_argument(
        "--interval", type=int, default=None, help="Check interval in seconds (default: 180)"
    )
    run_parser.add_argument(
        "--cooldown", type=int, default=None, help="Cooldown between replies per PID (default: 300)"
    )
    run_parser.add_argument("--reply", type=str, default=None, help="Default reply text")
    run_parser.add_argument("--dry-run", action="store_true", help="Simulate without typing")
    run_parser.add_argument(
        "--subllm", action="store_true", help="Use SubLLM (Gemini) to generate replies"
    )
    run_parser.add_argument("--goal", help="User goal guiding contextual SubLLM answers")

    # Command: stop / down
    stop_parser = subparsers.add_parser(
        "stop", aliases=["down"], help="Stop all coterminal daemons and systemd units on this host"
    )
    stop_parser.add_argument(
        "--pid-file", type=Path, default=None, help="Additional PID file to clean up"
    )
    stop_parser.add_argument(
        "--timeout", type=float, default=3, help="Seconds before forcing daemon exit (default: 3)"
    )

    # Command: send
    send_parser = subparsers.add_parser("send", help="Send manual reply to a specific session")
    send_parser.add_argument(
        "--pid", type=int, required=True, help="Process ID of the agent session"
    )
    send_parser.add_argument("--text", type=str, required=True, help="Text to inject")
    send_parser.add_argument("--no-enter", action="store_true", help="Do not submit with Enter")
    send_parser.add_argument("--dry-run", action="store_true", help="Simulate without typing")

    # Command: key
    key_parser = subparsers.add_parser("key", help="Send a key or Shift/Ctrl/Alt combination")
    key_parser.add_argument(
        "--pid", type=int, required=True, help="Process ID of the agent session"
    )
    key_parser.add_argument(
        "--name",
        type=normalize_key,
        required=True,
        help="Key name, e.g. shift+left, ctrl+right, alt+left, shift+tab",
    )
    key_parser.add_argument(
        "--repeat", type=int, default=1, help="Number of times to press the key"
    )
    key_parser.add_argument("--dry-run", action="store_true", help="Simulate without typing")

    # Command: select
    select_parser = subparsers.add_parser(
        "select", help="Navigate an interactive select list using cursor keys"
    )
    select_parser.add_argument(
        "--pid", type=int, required=True, help="Process ID of the agent session"
    )
    select_parser.add_argument(
        "--up", type=int, default=0, help="Number of times to press Up arrow"
    )
    select_parser.add_argument(
        "--down", type=int, default=0, help="Number of times to press Down arrow"
    )
    select_parser.add_argument(
        "--left", type=int, default=0, help="Number of times to press Left arrow"
    )
    select_parser.add_argument(
        "--right", type=int, default=0, help="Number of times to press Right arrow"
    )
    select_parser.add_argument(
        "--space", action="store_true", help="Press Space key to toggle selection"
    )
    select_parser.add_argument(
        "--confirm",
        action="store_true",
        default=True,
        help="Confirm selection with Enter (default: True)",
    )
    select_parser.add_argument(
        "--no-confirm", action="store_false", dest="confirm", help="Do not confirm with Enter"
    )
    select_parser.add_argument("--dry-run", action="store_true", help="Simulate without typing")

    # Command: events / log
    events_parser = subparsers.add_parser(
        "events", aliases=["log"], help="Display recorded CQRS+ES events from log"
    )
    events_parser.add_argument(
        "--tail", type=int, default=50, help="Number of trailing events to display"
    )
    events_parser.add_argument("--uri", type=str, default=None, help="Filter by session URI")

    # Command: replay
    replay_parser = subparsers.add_parser(
        "replay", help="Replay stored events into CQRS read-model projection"
    )
    replay_parser.add_argument("--uri", type=str, default=None, help="Filter by session URI")

    # Command: stats
    subparsers.add_parser("stats", help="Show aggregate CQRS+ES event statistics")

    # Command: emit
    emit_parser = subparsers.add_parser(
        "emit", help="Emit a custom CQRS event into the event store"
    )
    emit_parser.add_argument(
        "--uri", type=str, required=True, help="Session URI (e.g. proc://1234/pts/1)"
    )
    emit_parser.add_argument("--event", type=str, default="CustomEvent", help="Event name")
    emit_parser.add_argument("--payload", type=str, default="{}", help="JSON payload dictionary")
    emit_parser.add_argument(
        "--param", action="append", default=[], help="Extra parameter in key:value format"
    )

    # Command: service
    subparsers.add_parser("service", help="Print systemd user service unit configuration")

    # Command: status
    status_parser = subparsers.add_parser(
        "status", help="Show daemon runtime status and active sessions summary"
    )
    status_parser.add_argument(
        "--table", "-v", action="store_true", help="Print full table of active sessions"
    )

    # Default top-level arguments for backwards compatibility
    parser.add_argument("--interval", type=int, default=None, help="Check interval in seconds")
    parser.add_argument("--reply", type=str, default=None, help="Text message/prompt to reply with")
    parser.add_argument("--dry-run", action="store_true", help="Scan and report without typing")
    parser.add_argument("--once", action="store_true", help="Run a single scan cycle and exit")
    parser.add_argument(
        "--subllm", action="store_true", help="Use SubLLM (Gemini) to generate replies"
    )

    args = parser.parse_args()

    if args.command == "wrap":
        from coterminal.wrapper import wrap

        command = args.tool_command[1:] if args.tool_command[:1] == ["--"] else args.tool_command
        if not command:
            parser.error("wrap requires a command, e.g. wrap -- codex")
        try:
            return wrap(command)
        except (OSError, ValueError) as error:
            print(f"Cannot wrap tool: {error}", file=sys.stderr)
            return 1
    if args.command == "key" and not 1 <= args.repeat <= 256:
        parser.error("--repeat must be between 1 and 256")

    if args.command in ("stop", "down"):
        if not math.isfinite(args.timeout) or args.timeout < 0:
            parser.error("--timeout must be a finite non-negative number")
        return stop_all(pid_file=args.pid_file, timeout=args.timeout)

    config = AgentConfig.load(args.config)
    if getattr(args, "interval", None) is not None:
        config.interval_seconds = args.interval
    if getattr(args, "reply", None) is not None:
        config.default_reply = args.reply
    if getattr(args, "dry_run", False):
        config.dry_run = True
    if getattr(args, "subllm", False):
        config.use_subllm = True
    if getattr(args, "goal", None):
        config.user_goal = args.goal
    if getattr(args, "events_file", None):
        config.events_file = args.events_file

    store = EventStore(config.events_file)

    if args.command in ("context", "interact"):
        return interact_once(args, config, store)

    if args.command in ("list", "scan"):
        scanner = TerminalScanner()
        sessions = scanner.scan_sessions()
        if args.waiting_only:
            sessions = [s for s in sessions if s.is_waiting]
        if getattr(args, "agent", None):
            sessions = [s for s in sessions if s.name.lower() == args.agent.lower()]
        if getattr(args, "cwd", None):
            sessions = [s for s in sessions if args.cwd.lower() in (s.cwd or "").lower()]
        print_sessions_table(sessions)
        return 0

    elif args.command == "send":
        injector = TerminalInjector()
        ok = injector.inject_reply(
            session_pid=args.pid,
            text=args.text,
            no_enter=args.no_enter,
            dry_run=args.dry_run,
        )
        print("Success" if ok else "Failed")

        uri = make_proc_uri(args.pid)
        store.append(
            Event(
                uri=uri,
                event="InputInjected",
                params={"manual": "true"},
                payload={
                    "input": args.text,
                    "no_enter": args.no_enter,
                    "status": "success" if ok else "failed",
                    "dry_run": args.dry_run,
                },
            )
        )
        return 0 if ok else 1

    elif args.command == "key":
        injector = TerminalInjector()
        ok = injector.inject_key(
            session_pid=args.pid,
            key_name=args.name,
            repeat=args.repeat,
            dry_run=args.dry_run,
        )
        print("Success" if ok else "Failed")

        uri = make_proc_uri(args.pid)
        store.append(
            Event(
                uri=uri,
                event="KeyInjected",
                params={"manual": "true"},
                payload={
                    "key": args.name,
                    "repeat": args.repeat,
                    "status": "success" if ok else "failed",
                    "dry_run": args.dry_run,
                },
            )
        )
        return 0 if ok else 1

    elif args.command == "select":
        injector = TerminalInjector()
        moves = []
        if args.down > 0:
            moves.extend(["down"] * args.down)
        if args.up > 0:
            moves.extend(["up"] * args.up)
        if args.left > 0:
            moves.extend(["left"] * args.left)
        if args.right > 0:
            moves.extend(["right"] * args.right)
        if args.space:
            moves.append("space")

        ok = injector.inject_selectlist(
            session_pid=args.pid,
            moves=moves,
            confirm=args.confirm,
            dry_run=args.dry_run,
        )
        print("Success" if ok else "Failed")

        uri = make_proc_uri(args.pid)
        store.append(
            Event(
                uri=uri,
                event="SelectInjected",
                params={"manual": "true"},
                payload={
                    "moves": moves,
                    "confirm": args.confirm,
                    "status": "success" if ok else "failed",
                    "dry_run": args.dry_run,
                },
            )
        )
        return 0 if ok else 1

    elif args.command in ("events", "log"):
        events = store.read_all(uri_filter=args.uri)
        tail_events = events[-args.tail :] if args.tail and args.tail < len(events) else events
        print(f"# Event log: {store.events_path} ({len(tail_events)} of {len(events)} events)")
        for ev in tail_events:
            print(ev.to_line())
        return 0

    elif args.command == "replay":
        projection = store.replay(uri_filter=args.uri)
        print_replay_projection(projection)
        return 0

    elif args.command == "stats":
        projection = store.replay()
        print(f"Total events recorded: {projection.total_events}")
        print(f"Event breakdown:       {json.dumps(projection.event_counts, indent=2)}")
        print(f"Unique session URIs:   {len(projection.sessions)}")
        return 0

    elif args.command == "emit":
        try:
            payload_dict = json.loads(args.payload)
        except Exception:
            payload_dict = {"raw": args.payload}

        param_dict = {}
        for p in args.param:
            if ":" in p:
                k, v = p.split(":", 1)
                param_dict[k.strip()] = v.strip()

        event = Event(uri=args.uri, event=args.event, params=param_dict, payload=payload_dict)
        store.append(event)
        print(f"Emitted: {event.to_line()}")
        return 0

    elif args.command == "service":
        py_bin = sys.executable
        print(f"""# ~/.config/systemd/user/coterminal.service
[Unit]
Description=Coterminal - Terminal Agent Periodic Auto-Responder (CQRS + ES)
After=graphical-session.target

[Service]
Type=simple
Environment=DISPLAY=:1
Environment=WAYLAND_DISPLAY=wayland-0
ExecStart={py_bin} -m coterminal run --interval 180
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
""")
        return 0
    elif args.command == "status":
        daemon = find_running_daemon()
        if daemon:
            print(f"● coterminal daemon is RUNNING (PID: {daemon['pid']})")
            print(f"  Command: {daemon['cmdline']}")
        else:
            print("○ coterminal daemon is STOPPED")

        print(f"  Event store: {store.events_path}")

        scanner = TerminalScanner()
        sessions = scanner.scan_sessions()
        waiting_count = sum(1 for s in sessions if s.is_waiting)
        busy_count = len(sessions) - waiting_count

        print("\nActive Sessions Summary:")
        print(f"  Total sessions:    {len(sessions)}")
        print(f"  Waiting for input: {waiting_count}")
        print(f"  Busy (working):    {busy_count}")

        if getattr(args, "table", False):
            print("\nCurrent terminal agent sessions:")
            print_sessions_table(sessions)
        else:
            print(
                "\nRun 'coterminal list' or 'coterminal status -v' to view the full session table."
            )
        return 0

    # Default action if no subcommand is given
    loop = ReplyAgentLoop(config=config, event_store=store)
    if args.once or args.command == "once":
        loop.run_once()
    else:
        loop.run_loop()

    return 0


if __name__ == "__main__":
    sys.exit(main())
