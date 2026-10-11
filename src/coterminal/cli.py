"""CLI interface for coterminal (CQRS + Event Sourcing terminal watcher & responder)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# Ensure src/ is on sys.path when executed directly
_src_dir = Path(__file__).resolve().parent.parent
if _src_dir.name == "src" and str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from coterminal.config import AgentConfig
from coterminal.scanner import TerminalScanner
from coterminal.injector import TerminalInjector
from coterminal.orchestrator import ReplyAgentLoop
from coterminal.events import Event, EventStore, make_proc_uri


def print_sessions_table(sessions):
    if not sessions:
        print("No terminal agent sessions found.")
        return

    header = f"{'PID':<8} {'AGENT':<8} {'TTY':<12} {'APP':<16} {'TAB':<6} {'STATE':<6} {'WCHAN':<16} {'WAITING':<8} {'CWD':<28} {'WINDOW'}"
    print(header)
    print("-" * (len(header) + 20))
    for s in sessions:
        waiting_badge = "YES" if s.is_waiting else "NO"
        app = s.terminal_app or "-"
        tab_str = f"#{s.tab_index}" if s.tab_index is not None else "-"
        win = f"[{s.window_id}] {s.window_title}" if s.window_id else "-"
        print(f"{s.pid:<8} {s.name:<8} {str(s.pts_dev):<12} {app:<16} {tab_str:<6} {s.state:<6} {s.wchan:<16} {waiting_badge:<8} {s.short_cwd:<28} {win[:35]}")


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

    # Command: list / scan
    scan_parser = subparsers.add_parser("list", aliases=["scan"], help="List detected terminal agent sessions")
    scan_parser.add_argument("--waiting-only", action="store_true", help="Show only sessions waiting for input")

    # Command: once
    once_parser = subparsers.add_parser("once", help="Run a single scan & reply cycle")
    once_parser.add_argument("--dry-run", action="store_true", help="Simulate without typing")
    once_parser.add_argument("--reply", type=str, default=None, help="Override reply text")
    once_parser.add_argument("--subllm", action="store_true", help="Use SubLLM (Gemini) to generate replies")

    # Command: run / daemon
    run_parser = subparsers.add_parser("run", aliases=["daemon"], help="Run continuous cyclic watcher loop")
    run_parser.add_argument("--interval", type=int, default=None, help="Check interval in seconds (default: 180)")
    run_parser.add_argument("--cooldown", type=int, default=None, help="Cooldown between replies per PID (default: 300)")
    run_parser.add_argument("--reply", type=str, default=None, help="Default reply text")
    run_parser.add_argument("--dry-run", action="store_true", help="Simulate without typing")
    run_parser.add_argument("--subllm", action="store_true", help="Use SubLLM (Gemini) to generate replies")

    # Command: send
    send_parser = subparsers.add_parser("send", help="Send manual reply to a specific session")
    send_parser.add_argument("--pid", type=int, required=True, help="Process ID of the agent session")
    send_parser.add_argument("--text", type=str, required=True, help="Text to inject")
    send_parser.add_argument("--dry-run", action="store_true", help="Simulate without typing")

    # Command: events / log
    events_parser = subparsers.add_parser("events", aliases=["log"], help="Display recorded CQRS+ES events from log")
    events_parser.add_argument("--tail", type=int, default=50, help="Number of trailing events to display")
    events_parser.add_argument("--uri", type=str, default=None, help="Filter by session URI")

    # Command: replay
    replay_parser = subparsers.add_parser("replay", help="Replay stored events into CQRS read-model projection")
    replay_parser.add_argument("--uri", type=str, default=None, help="Filter by session URI")

    # Command: stats
    stats_parser = subparsers.add_parser("stats", help="Show aggregate CQRS+ES event statistics")

    # Command: emit
    emit_parser = subparsers.add_parser("emit", help="Emit a custom CQRS event into the event store")
    emit_parser.add_argument("--uri", type=str, required=True, help="Session URI (e.g. proc://1234/pts/1)")
    emit_parser.add_argument("--event", type=str, default="CustomEvent", help="Event name")
    emit_parser.add_argument("--payload", type=str, default="{}", help="JSON payload dictionary")
    emit_parser.add_argument("--param", action="append", default=[], help="Extra parameter in key:value format")

    # Command: service
    subparsers.add_parser("service", help="Print systemd user service unit configuration")

    # Default top-level arguments for backwards compatibility
    parser.add_argument("--interval", type=int, default=None, help="Check interval in seconds")
    parser.add_argument("--reply", type=str, default=None, help="Text message/prompt to reply with")
    parser.add_argument("--dry-run", action="store_true", help="Scan and report without typing")
    parser.add_argument("--once", action="store_true", help="Run a single scan cycle and exit")
    parser.add_argument("--subllm", action="store_true", help="Use SubLLM (Gemini) to generate replies")

    args = parser.parse_args()

    config = AgentConfig.load(args.config)
    if getattr(args, "interval", None) is not None:
        config.interval_seconds = args.interval
    if getattr(args, "reply", None) is not None:
        config.default_reply = args.reply
    if getattr(args, "dry_run", False):
        config.dry_run = True
    if getattr(args, "subllm", False):
        config.use_subllm = True
    if getattr(args, "events_file", None):
        config.events_file = args.events_file

    store = EventStore(config.events_file)

    if args.command in ("list", "scan"):
        scanner = TerminalScanner()
        sessions = scanner.scan_sessions()
        if args.waiting_only:
            sessions = [s for s in sessions if s.is_waiting]
        print_sessions_table(sessions)
        return 0

    elif args.command == "send":
        injector = TerminalInjector()
        ok = injector.inject_reply(session_pid=args.pid, text=args.text, dry_run=args.dry_run)
        print("Success" if ok else "Failed")

        # Record manual event in store
        uri = make_proc_uri(args.pid)
        store.append(
            Event(
                uri=uri,
                event="InputInjected",
                params={"manual": "true"},
                payload={"input": args.text, "status": "success" if ok else "failed", "dry_run": args.dry_run},
            )
        )
        return 0 if ok else 1

    elif args.command in ("events", "log"):
        events = store.read_all(uri_filter=args.uri)
        tail_events = events[-args.tail:] if args.tail and args.tail < len(events) else events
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

    # Default action if no subcommand is given
    loop = ReplyAgentLoop(config=config, event_store=store)
    if args.once or args.command == "once":
        loop.run_once()
    else:
        loop.run_loop()

    return 0


if __name__ == "__main__":
    sys.exit(main())
