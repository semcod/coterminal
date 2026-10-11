"""CLI interface for terminal-reply-agent."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# Ensure src/ is on sys.path when executed directly
_src_dir = Path(__file__).resolve().parent.parent
if _src_dir.name == "src" and str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from terminal_reply_agent.config import AgentConfig
from terminal_reply_agent.scanner import TerminalScanner
from terminal_reply_agent.injector import TerminalInjector
from terminal_reply_agent.orchestrator import ReplyAgentLoop


def print_sessions_table(sessions):
    if not sessions:
        print("No terminal agent sessions found.")
        return

    header = f"{'PID':<8} {'AGENT':<8} {'TTY':<12} {'APP':<16} {'STATE':<6} {'WCHAN':<16} {'WAITING':<8} {'CWD':<28} {'WINDOW'}"
    print(header)
    print("-" * (len(header) + 20))
    for s in sessions:
        waiting_badge = "YES" if s.is_waiting else "NO"
        app = s.terminal_app or "-"
        win = f"[{s.window_id}] {s.window_title}" if s.window_id else "-"
        print(f"{s.pid:<8} {s.name:<8} {str(s.pts_dev):<12} {app:<16} {s.state:<6} {s.wchan:<16} {waiting_badge:<8} {s.short_cwd:<28} {win[:35]}")


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="terminal-reply-agent",
        description="Monitor Ubuntu terminal agent sessions (codex, agy, claude) and reply periodically.",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Path to YAML configuration file",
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
        return 0 if ok else 1

    elif args.command == "service":
        py_bin = sys.executable
        print(f"""# ~/.config/systemd/user/terminal-reply-agent.service
[Unit]
Description=Terminal Agent Periodic Auto-Responder
After=graphical-session.target

[Service]
Type=simple
Environment=DISPLAY=:1
Environment=WAYLAND_DISPLAY=wayland-0
ExecStart={py_bin} -m terminal_reply_agent.cli run --interval 180
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
""")
        return 0

    # Default action if no subcommand is given
    loop = ReplyAgentLoop(config=config)
    if args.once or args.command == "once":
        loop.run_once()
    else:
        loop.run_loop()

    return 0


if __name__ == "__main__":
    sys.exit(main())
