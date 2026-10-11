"""CQRS + Event Sourcing (ES) event storage, line serialization, and replay projection."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


def make_proc_uri(pid: int, pts_dev: Optional[str] = None, app: Optional[str] = None) -> str:
    """Generate a canonical resource URI for a process/terminal session."""
    if pts_dev and pts_dev.startswith("/dev/pts/"):
        pts_num = pts_dev.split("/")[-1]
        return f"proc://{pid}/pts/{pts_num}"
    if pts_dev:
        clean_pts = pts_dev.lstrip("/")
        return f"proc://{pid}/{clean_pts}"
    if app and app != "unknown":
        return f"proc://{pid}/{app}"
    return f"proc://{pid}/terminal"


@dataclass
class Event:
    """
    CQRS / Event Sourcing event entry.
    Serialized on disk as one line per event with parameters and JSON payload:
    uri: proc://542885/pts/24 event: InputInjected ts: 2026-10-11T15:08:12Z agent: codex {"input": "echo test"}
    """
    uri: str
    event: str
    payload: Dict[str, Any] = field(default_factory=dict)
    ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    params: Dict[str, str] = field(default_factory=dict)

    def to_line(self) -> str:
        """Serialize event to a single line containing URI, parameters, and payload."""
        parts = [f"uri: {self.uri}"]
        if self.event:
            parts.append(f"event: {self.event}")
        if self.ts:
            parts.append(f"ts: {self.ts}")

        for k, v in sorted(self.params.items()):
            if k not in ("uri", "event", "ts"):
                # Quote if value contains space or quotes
                val_str = str(v)
                if any(c in val_str for c in " \t\n\"'"):
                    clean_v = val_str.replace('"', '\\"')
                    parts.append(f'{k}: "{clean_v}"')
                else:
                    parts.append(f"{k}: {val_str}")

        payload_json = json.dumps(self.payload, ensure_ascii=False) if self.payload else "{}"
        return " ".join(parts) + " " + payload_json

    @classmethod
    def from_line(cls, line: str) -> Optional[Event]:
        """Parse a single line into an Event instance."""
        line = line.strip()
        if not line or line.startswith("#"):
            return None

        # Check if line is a pure JSON object
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                uri = data.pop("uri", "proc://unknown")
                default_event = "InputInjected" if "input" in data else "SessionEvent"
                event_name = data.pop("event", default_event)
                ts = data.pop("ts", datetime.now(timezone.utc).isoformat())
                params = data.pop("params", {})
                return cls(uri=uri, event=event_name, ts=ts, params=params, payload=data)
            except Exception:
                return None

        # Extract trailing JSON payload if present
        payload: Dict[str, Any] = {}
        json_start = line.find("{")
        if json_start != -1 and line.endswith("}"):
            json_str = line[json_start:]
            prefix_str = line[:json_start].strip()
            try:
                payload = json.loads(json_str)
            except Exception:
                payload = {"raw_payload": json_str}
        else:
            prefix_str = line

        # Parse key: value pairs from prefix using quote-aware regex
        # Matches key: "value with spaces" or key: 'val' or key: val
        token_pattern = re.compile(r'([a-zA-Z0-9_\-]+):\s*(?:\"([^\"]*)\"|\'([^\']*)\'|([^\s{}]+))')
        token_dict = {}
        for m in token_pattern.finditer(prefix_str):
            k = m.group(1)
            v = m.group(2) if m.group(2) is not None else (m.group(3) if m.group(3) is not None else m.group(4))
            token_dict[k] = v

        uri = token_dict.pop("uri", "proc://unknown")
        # Infer event name if not explicitly provided
        default_event = "InputInjected" if ("input" in payload or "input" in token_dict) else "SessionEvent"
        event_name = token_dict.pop("event", default_event)
        ts = token_dict.pop("ts", datetime.now(timezone.utc).isoformat())

        return cls(
            uri=uri,
            event=event_name,
            ts=ts,
            params=token_dict,
            payload=payload,
        )


@dataclass
class SessionState:
    """Read-model projection for an individual terminal session."""
    uri: str
    pid: Optional[int] = None
    pts_dev: Optional[str] = None
    agent: Optional[str] = None
    app: Optional[str] = None
    cwd: Optional[str] = None
    first_seen: str = ""
    last_seen: str = ""
    last_injected: Optional[str] = None
    last_input: Optional[str] = None
    tab_index: Optional[int] = None
    injection_count: int = 0
    history: List[Event] = field(default_factory=list)


@dataclass
class ReplayProjection:
    """Reconstructed state (Read Model) from replaying the event log."""
    sessions: Dict[str, SessionState] = field(default_factory=dict)
    total_events: int = 0
    event_counts: Dict[str, int] = field(default_factory=dict)

    def apply(self, event: Event) -> None:
        self.total_events += 1
        self.event_counts[event.event] = self.event_counts.get(event.event, 0) + 1

        if event.uri not in self.sessions:
            # Parse PID and PTS from URI if present
            pid = None
            pts_dev = None
            m = re.match(r"proc://([0-9]+)(?:/pts/([0-9]+))?", event.uri)
            if m:
                pid = int(m.group(1))
                if m.group(2):
                    pts_dev = f"/dev/pts/{m.group(2)}"

            self.sessions[event.uri] = SessionState(
                uri=event.uri,
                pid=pid,
                pts_dev=pts_dev,
                agent=event.params.get("agent") or event.payload.get("agent"),
                app=event.params.get("app") or event.payload.get("app"),
                cwd=event.params.get("cwd") or event.payload.get("cwd"),
                first_seen=event.ts,
                last_seen=event.ts,
            )

        sess = self.sessions[event.uri]
        sess.last_seen = event.ts
        sess.history.append(event)

        # Update metadata if newer event provides it
        if "agent" in event.params:
            sess.agent = event.params["agent"]
        elif "agent" in event.payload:
            sess.agent = event.payload["agent"]

        if "app" in event.params:
            sess.app = event.params["app"]
        elif "app" in event.payload:
            sess.app = event.payload["app"]

        if "cwd" in event.params:
            sess.cwd = event.params["cwd"]
        elif "cwd" in event.payload:
            sess.cwd = event.payload["cwd"]

        tab_val = event.params.get("tab") or event.payload.get("tab_index")
        if tab_val is not None:
            try:
                sess.tab_index = int(str(tab_val).lstrip("#"))
            except Exception:
                pass

        input_val = event.payload.get("input") or event.params.get("input")
        if event.event == "InputInjected" or input_val:
            sess.last_injected = event.ts
            sess.last_input = input_val
            sess.injection_count += 1


class EventStore:
    """Append-only log store and replayer for CQRS + ES events."""

    def __init__(self, events_path: Optional[str | Path] = None):
        if events_path:
            self.events_path = Path(events_path)
        elif os.environ.get("COTERMINAL_EVENTS_PATH"):
            self.events_path = Path(os.environ["COTERMINAL_EVENTS_PATH"])
        else:
            xdg_state = os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))
            self.events_path = Path(xdg_state) / "coterminal" / "events.yaml"

    def append(self, event: Event) -> None:
        """Append an event line to the store."""
        try:
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.events_path, "a", encoding="utf-8") as f:
                f.write(event.to_line() + "\n")
        except Exception as e:
            print(f"[EventStore] Warning: Failed to append event: {e}")

    def read_all(self, uri_filter: Optional[str] = None) -> List[Event]:
        """Read all events from store, optionally filtering by URI."""
        events: List[Event] = []
        if not self.events_path.is_file():
            return events

        try:
            with open(self.events_path, "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    ev = Event.from_line(line)
                    if ev:
                        if uri_filter is None or uri_filter in ev.uri:
                            events.append(ev)
        except Exception as e:
            print(f"[EventStore] Warning: Failed to read events from {self.events_path}: {e}")

        return events

    def replay(self, uri_filter: Optional[str] = None) -> ReplayProjection:
        """Replay all stored events into a read-model projection."""
        projection = ReplayProjection()
        for ev in self.read_all(uri_filter=uri_filter):
            projection.apply(ev)
        return projection
