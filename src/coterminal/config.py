"""Configuration management for terminal-reply-agent."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional
import yaml


@dataclass
class ProjectRule:
    pattern: str
    reply: str


@dataclass
class AgentConfig:
    interval_seconds: int = 180
    cooldown_seconds: int = 300
    default_reply: str = "kontynuuj"
    agent_replies: Dict[str, str] = field(default_factory=lambda: {
        "agy": "kontynuuj",
        "codex": "continue",
        "claude": "continue",
    })
    project_rules: List[ProjectRule] = field(default_factory=list)
    blacklist_patterns: List[str] = field(default_factory=list)
    dry_run: bool = False
    use_subllm: bool = False
    events_file: Optional[str] = None

    @classmethod
    def load(cls, config_path: Optional[str] = None) -> AgentConfig:
        search_paths = []
        if config_path:
            search_paths.append(Path(config_path))
        
        # User home config
        xdg_config = os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
        search_paths.append(Path(xdg_config) / "coterminal" / "config.yaml")
        search_paths.append(Path(xdg_config) / "terminal-reply-agent" / "config.yaml")
        search_paths.append(Path.cwd() / "coterminal.yaml")
        search_paths.append(Path.cwd() / "terminal-reply-agent.yaml")

        for p in search_paths:
            if p.is_file():
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        data = yaml.safe_load(f) or {}
                    return cls._from_dict(data)
                except Exception as e:
                    print(f"Warning: Failed to load config from {p}: {e}")

        return cls()

    @classmethod
    def _from_dict(cls, data: dict) -> AgentConfig:
        rules = []
        for r in data.get("project_rules", []):
            if isinstance(r, dict) and "pattern" in r and "reply" in r:
                rules.append(ProjectRule(pattern=str(r["pattern"]), reply=str(r["reply"])))

        return cls(
            interval_seconds=int(data.get("interval_seconds", 180)),
            cooldown_seconds=int(data.get("cooldown_seconds", 300)),
            default_reply=str(data.get("default_reply", "kontynuuj")),
            agent_replies=data.get("agent_replies", {
                "agy": "kontynuuj",
                "codex": "continue",
                "claude": "continue",
            }),
            project_rules=rules,
            blacklist_patterns=data.get("blacklist_patterns", []),
            dry_run=bool(data.get("dry_run", False)),
            use_subllm=bool(data.get("use_subllm", False)),
            events_file=data.get("events_file"),
        )

    def resolve_reply(self, agent_name: str, cwd: Optional[str]) -> str:
        """Resolve the reply message based on project rules, agent identity, or default."""
        import fnmatch
        if cwd:
            for rule in self.project_rules:
                if fnmatch.fnmatch(cwd, rule.pattern) or rule.pattern in cwd:
                    return rule.reply

        for key, reply in self.agent_replies.items():
            if key in agent_name.lower():
                return reply

        return self.default_reply

    def is_blacklisted(self, cwd: Optional[str]) -> bool:
        import fnmatch
        if not cwd:
            return False
        for pattern in self.blacklist_patterns:
            if fnmatch.fnmatch(cwd, pattern) or pattern in cwd:
                return True
        return False
