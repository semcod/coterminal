"""Cyclic orchestrator loop running periodically (default: every 180s = 3 minutes) with CQRS+ES event logging."""

from __future__ import annotations

import time
from typing import Optional, List, Dict
from coterminal.scanner import TerminalScanner, TerminalSession
from coterminal.injector import TerminalInjector
from coterminal.config import AgentConfig
from coterminal.events import Event, EventStore, make_proc_uri


class ReplyAgentLoop:
    def __init__(
        self,
        config: Optional[AgentConfig] = None,
        interval_seconds: Optional[int] = None,
        default_reply: Optional[str] = None,
        dry_run: Optional[bool] = None,
        event_store: Optional[EventStore] = None,
    ):
        self.config = config or AgentConfig.load()
        if interval_seconds is not None:
            self.config.interval_seconds = interval_seconds
        if default_reply is not None:
            self.config.default_reply = default_reply
        if dry_run is not None:
            self.config.dry_run = dry_run

        self.scanner = TerminalScanner()
        self.injector = TerminalInjector()
        self.event_store = event_store or EventStore(self.config.events_file)
        # Track last injection time per PID to enforce cooldown
        self._last_injected: Dict[int, float] = {}

    def run_once(self) -> List[TerminalSession]:
        sessions = self.scanner.scan_sessions()
        waiting_sessions = [s for s in sessions if s.is_waiting]
        now = time.time()

        timestamp_str = time.strftime('%Y-%m-%d %H:%M:%S')
        print(f"[{timestamp_str}] Scanned {len(sessions)} terminal agent sessions, {len(waiting_sessions)} waiting for input.", flush=True)

        # Emit SessionDiscovered events for each session
        for s in sessions:
            uri = make_proc_uri(s.pid, s.pts_dev, s.terminal_app)
            self.event_store.append(
                Event(
                    uri=uri,
                    event="SessionDiscovered",
                    params={
                        "agent": s.name,
                        "app": s.terminal_app or "unknown",
                        "disp": s.display or ":1",
                    },
                    payload={
                        "is_waiting": s.is_waiting,
                        "busy_reason": s.busy_reason,
                        "cwd": s.cwd,
                        "state": s.state,
                        "wchan": s.wchan,
                    },
                )
            )

        eligible_sessions = []
        for s in waiting_sessions:
            uri = make_proc_uri(s.pid, s.pts_dev, s.terminal_app)
            if self.config.is_blacklisted(s.cwd):
                print(f"  [SKIPPED] PID {s.pid} ({s.name}) in {s.short_cwd}: matches blacklist pattern.", flush=True)
                self.event_store.append(
                    Event(
                        uri=uri,
                        event="BlacklistSkipped",
                        params={"agent": s.name, "app": s.terminal_app or "unknown"},
                        payload={"cwd": s.cwd},
                    )
                )
                continue

            last_time = self._last_injected.get(s.pid, 0.0)
            elapsed = now - last_time
            if elapsed < self.config.cooldown_seconds:
                remaining = int(self.config.cooldown_seconds - elapsed)
                print(f"  [COOLDOWN] PID {s.pid} ({s.name}) waiting, cooldown remaining: {remaining}s", flush=True)
                self.event_store.append(
                    Event(
                        uri=uri,
                        event="CooldownSkipped",
                        params={"agent": s.name, "app": s.terminal_app or "unknown"},
                        payload={"remaining_seconds": remaining, "cwd": s.cwd},
                    )
                )
                continue

            eligible_sessions.append(s)

        for s in eligible_sessions:
            uri = make_proc_uri(s.pid, s.pts_dev, s.terminal_app)
            if self.config.use_subllm:
                from coterminal.llm_responder import generate_llm_reply
                llm_reply = generate_llm_reply(s.name, s.cwd, user_hint=self.config.default_reply)
                reply_text = llm_reply or self.config.resolve_reply(s.name, s.cwd)
            else:
                reply_text = self.config.resolve_reply(s.name, s.cwd)

            win_parts = []
            if s.tab_index is not None:
                win_parts.append(f"tab=#{s.tab_index}")
            if s.window_id:
                win_parts.append(f"win={s.window_id}")
                if s.window_title:
                    win_parts.append(f"'{s.window_title}'")
            if s.terminal_app and s.terminal_app != "unknown":
                win_parts.append(f"app={s.terminal_app}")
            if s.display:
                win_parts.append(f"disp={s.display}")

            win_info = ", ".join(win_parts) if win_parts else "no window"
            print(f" -> Injecting reply to PID={s.pid} ({s.name}) on {s.pts_dev} ({win_info}) in {s.short_cwd}: {reply_text!r}", flush=True)
            success = self.injector.inject_reply(
                session_pid=s.pid,
                text=reply_text,
                pts_dev=s.pts_dev,
                window_id=s.window_id,
                display=s.display,
                app=s.terminal_app,
                dry_run=self.config.dry_run,
            )
            if success:
                self._last_injected[s.pid] = now

            # Append CQRS / Event Sourcing event log entry
            event_params = {
                "agent": s.name,
                "app": s.terminal_app or "unknown",
                "disp": s.display or ":1",
            }
            if s.tab_index is not None:
                event_params["tab"] = str(s.tab_index)

            self.event_store.append(
                Event(
                    uri=uri,
                    event="InputInjected",
                    params=event_params,
                    payload={
                        "input": reply_text,
                        "cwd": s.cwd,
                        "status": "success" if success else "failed",
                        "dry_run": self.config.dry_run,
                        "subllm": self.config.use_subllm,
                        "tab_index": s.tab_index,
                    },
                )
            )

        return eligible_sessions

    def run_loop(self, max_cycles: Optional[int] = None):
        print(
            f"Starting coterminal watcher loop (interval: {self.config.interval_seconds}s, "
            f"cooldown: {self.config.cooldown_seconds}s, dry_run: {self.config.dry_run})...",
            flush=True,
        )
        print(f"Event store: {self.event_store.events_path}", flush=True)
        cycles = 0
        try:
            while max_cycles is None or cycles < max_cycles:
                self.run_once()
                cycles += 1
                if max_cycles is not None and cycles >= max_cycles:
                    break
                time.sleep(self.config.interval_seconds)
        except KeyboardInterrupt:
            print("\nLoop stopped by user.", flush=True)
