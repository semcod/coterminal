"""Cyclic orchestrator loop running periodically (default: every 180s = 3 minutes) with CQRS+ES event logging."""

from __future__ import annotations

import time
from typing import Dict, List, Optional

from coterminal.config import AgentConfig
from coterminal.context import ContextReader, process_start
from coterminal.events import Event, EventStore, make_proc_uri
from coterminal.injector import TerminalInjector
from coterminal.interaction import execute_action, plan_action
from coterminal.scanner import TerminalScanner, TerminalSession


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
        self.context_reader = ContextReader(self.config.context_file, self.config.terminal_titles)
        self.event_store = event_store or EventStore(self.config.events_file)
        # Track last injection time per PID to enforce cooldown
        self._last_injected: Dict[int, float] = {}
        self._last_context: dict[tuple, str] = {}

    def _skip_interaction(self, session, reason):
        print(f"  [SKIPPED] PID {session.pid}: {reason}", flush=True)
        self.event_store.append(
            Event(
                uri=make_proc_uri(session.pid, session.pts_dev, session.terminal_app),
                event="InteractionSkipped",
                payload={"reason": reason},
            )
        )

    @staticmethod
    def _identity(session):
        try:
            return (session.pid, session.pts_dev, process_start(session.pid))
        except (OSError, IndexError):
            return (session.pid, session.pts_dev, None)

    def run_once(self) -> List[TerminalSession]:
        sessions = self.scanner.scan_sessions()
        waiting_sessions = [s for s in sessions if s.is_waiting]
        now = time.time()

        timestamp_str = time.strftime("%Y-%m-%d %H:%M:%S")
        print(
            f"[{timestamp_str}] Scanned {len(sessions)} terminal agent sessions, {len(waiting_sessions)} waiting for input.",
            flush=True,
        )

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
                print(
                    f"  [SKIPPED] PID {s.pid} ({s.name}) in {s.short_cwd}: matches blacklist pattern.",
                    flush=True,
                )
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
                print(
                    f"  [COOLDOWN] PID {s.pid} ({s.name}) waiting, cooldown remaining: {remaining}s",
                    flush=True,
                )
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

        processed_sessions = []
        handled_terminals = set()
        for s in eligible_sessions:
            if s.pts_dev in handled_terminals:
                self._skip_interaction(s, "This terminal already received an action in this cycle")
                continue
            uri = make_proc_uri(s.pid, s.pts_dev, s.terminal_app)
            identity = self._identity(s)
            context = self.context_reader.read(s)
            if context is None:
                self._skip_interaction(
                    s, "Terminal context unavailable; use wrap, tmux or an explicit context source"
                )
                continue
            if self._last_context.get(identity) == context.fingerprint:
                self._skip_interaction(s, "This unchanged prompt already received an action")
                continue
            try:
                action = plan_action(s, context, self.config)
                if action.type == "noop":
                    self._skip_interaction(s, action.reason)
                    continue
                self.event_store.append(
                    Event(
                        uri=uri,
                        event="ActionPlanned",
                        payload={
                            "action": action.as_dict(),
                            "source": context.source,
                            "fingerprint": context.fingerprint,
                        },
                    )
                )
                latest_session = next(
                    (
                        candidate
                        for candidate in self.scanner.scan_sessions()
                        if candidate.pid == s.pid
                    ),
                    None,
                )
                latest_context = self.context_reader.read(s)
                if (
                    latest_session is None
                    or not latest_session.is_waiting
                    or latest_session.pts_dev != s.pts_dev
                    or self._identity(s) != identity
                    or latest_context is None
                    or latest_context.fingerprint != context.fingerprint
                ):
                    self._skip_interaction(
                        s, "Session became busy, exited or changed its prompt before injection"
                    )
                    continue
                success = execute_action(
                    self.injector, s, context, action, dry_run=self.config.dry_run
                )
            except ValueError as error:
                self._skip_interaction(s, str(error))
                continue
            if success:
                handled_terminals.add(s.pts_dev)
                self._last_injected[s.pid] = time.time()
                if not self.config.dry_run:
                    self._last_context[identity] = context.fingerprint
            print(
                f"  [{'DRY RUN' if self.config.dry_run else 'INJECTED' if success else 'FAILED'}] PID {s.pid}: {action.as_dict()}",
                flush=True,
            )
            self.event_store.append(
                Event(
                    uri=uri,
                    event="InputInjected" if action.type == "reply" else "InteractionInjected",
                    params={"agent": s.name, "app": s.terminal_app or "unknown"},
                    payload={
                        "input": action.text,
                        "action": action.as_dict(),
                        "cwd": s.cwd,
                        "status": "success" if success else "failed",
                        "dry_run": self.config.dry_run,
                        "subllm": self.config.use_subllm,
                        "tab_index": s.tab_index,
                        "fingerprint": context.fingerprint,
                    },
                )
            )
            processed_sessions.append(s)

        return processed_sessions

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
