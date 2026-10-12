"""Plan bounded terminal actions from the observed question and its choices."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from coterminal.keyboard import normalize_key


@dataclass(frozen=True)
class Prompt:
    question: str
    options: tuple[str, ...] = ()
    selected: int | None = None


OPTION = re.compile(
    r"^\s*(?P<mark>[❯›>●])?\s*(?:(?P<number>\d+)[.)]\s+|\[[ xX]\]\s+)(?P<label>.+)$"
)


def parse_prompt(text: str) -> Prompt:
    lines = text.splitlines()
    recent = list(reversed(lines[-40:]))
    question = next((line.strip() for line in recent if "?" in line), "")
    if not question:
        question = next(
            (
                line.strip()
                for line in recent
                if re.match(r"\s*(choose|select|wybierz|pytanie)\b", line, re.IGNORECASE)
            ),
            "",
        )
    groups, current = [], []
    for index, line in enumerate(lines):
        match = OPTION.match(line)
        if match:
            current.append((index, match.group("label").strip(), bool(match.group("mark"))))
        elif line.strip() and current:
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    groups = [group for group in groups if len(group) >= 2 and len(lines) - group[-1][0] <= 10]
    if not groups:
        return Prompt(question)
    group = groups[-1]
    selected = [i for i, (_, _, marked) in enumerate(group) if marked]
    return Prompt(
        question, tuple(label for _, label, _ in group), selected[0] if len(selected) == 1 else None
    )


@dataclass(frozen=True)
class Action:
    type: str
    text: str = ""
    choice: str = ""
    keys: tuple[str, ...] = ()
    reason: str = ""

    @classmethod
    def from_dict(cls, value: dict) -> Action:
        if not isinstance(value, dict) or set(value) - {"type", "text", "choice", "keys", "reason"}:
            raise ValueError("Action must contain only type, text, choice, keys and reason")
        kind = value.get("type")
        if kind not in {"reply", "select", "keys", "noop"}:
            raise ValueError("Action type must be reply, select, keys or noop")
        reason = value.get("reason", "")
        if not isinstance(reason, str) or len(reason) > 1000:
            raise ValueError("Action reason must be a short string")
        allowed = {"reply": {"text"}, "select": {"choice"}, "keys": {"keys"}, "noop": set()}[kind]
        if set(value) - {"type", "reason"} - allowed:
            raise ValueError("Action has fields belonging to a different type")
        if kind == "reply":
            text = value.get("text")
            if (
                not isinstance(text, str)
                or not text.strip()
                or len(text) > 4000
                or any(ord(c) < 32 or ord(c) == 127 for c in text)
            ):
                raise ValueError("Reply must be a nonempty single line without control characters")
            return cls(kind, text=text, reason=reason)
        if kind == "select":
            choice = value.get("choice")
            if not isinstance(choice, str) or not choice.strip() or len(choice) > 500:
                raise ValueError("Choice must be a nonempty option label or number")
            return cls(kind, choice=choice, reason=reason)
        if kind == "keys":
            keys = value.get("keys")
            if not isinstance(keys, list) or not 1 <= len(keys) <= 64:
                raise ValueError("Key action needs between 1 and 64 keys")
            return cls(kind, keys=tuple(normalize_key(key) for key in keys), reason=reason)
        return cls(kind, reason=reason)

    def as_dict(self) -> dict:
        fields = asdict(self)
        return {key: value for key, value in fields.items() if value or key == "type"}


def selection_keys(prompt: Prompt, choice: str) -> tuple[str, ...]:
    if not prompt.options or prompt.selected is None:
        raise ValueError("Cannot identify menu options and the currently selected option")

    def label(value):
        return (
            re.sub(
                r"\s*\((?:recommended|zalecane|rekomendowane)\)\s*$", "", value, flags=re.IGNORECASE
            )
            .strip()
            .casefold()
        )

    if choice.isdigit():
        index = int(choice) - 1
        if not 0 <= index < len(prompt.options):
            raise ValueError("Choice number is outside the observed menu")
    else:
        matches = [i for i, option in enumerate(prompt.options) if label(option) == label(choice)]
        if len(matches) != 1:
            raise ValueError("Choice does not uniquely match an observed option")
        index = matches[0]
    delta = index - prompt.selected
    return tuple(["down" if delta > 0 else "up"] * abs(delta) + ["enter"])


def requires_authorization(prompt: Prompt, text: str) -> bool:
    # Tool approval dialogs carry authority, rather than an ordinary text answer.
    tail = "\n".join(text.splitlines()[-30:])
    return bool(
        re.search(
            r"would you like to run|do you want to proceed|allow .* (?:access|execute|run)|approve (?:this|the)|trust (?:this|the) (?:folder|directory)|permission (?:request|required)|czy .*\b(?:zezwalasz|pozwalasz|usunąć|nadpisać)\b",
            tail,
            re.IGNORECASE,
        )
    )


def plan_action(session, context, config) -> Action:
    prompt = parse_prompt(context.text)
    for rule in config.interaction_rules:
        if not isinstance(rule, dict):
            raise ValueError("interaction_rules entries must be mappings")  # noqa: TRY004
        if rule.get("agent") and rule["agent"].casefold() != session.name.casefold():
            continue
        match = rule.get("match")
        visible_prompt = prompt.question or "\n".join(context.text.splitlines()[-10:])
        if isinstance(match, str) and match and match.casefold() in visible_prompt.casefold():
            return Action.from_dict(rule.get("action", {}))
    if requires_authorization(prompt, context.text):
        return Action(
            "noop",
            reason="Approval dialog needs an explicit answer or a configured interaction rule",
        )
    if re.search(
        r"\bquota (?:reached|exceeded|exhausted)\b"
        r"|\b(?:usage|rate|individual) limit (?:reached|exceeded)\b"
        r"|\byou(?:['’]ve| have) (?:hit|reached) (?:your|the) (?:usage |rate )?limit\b"
        r"|\btoo many requests\b",
        "\n".join(context.text.splitlines()[-30:]),
        re.IGNORECASE,
    ):
        return Action("noop", reason="Tool reports an exhausted quota or rate limit")
    if config.use_subllm:
        from coterminal.llm_responder import generate_llm_action

        return generate_llm_action(
            session.name,
            session.cwd,
            context.text,
            prompt,
            config.user_goal or config.default_reply,
        ) or Action("noop", reason="No valid contextual action returned by SubLLM")
    if prompt.question or prompt.options:
        return Action(
            "noop", reason="Question needs --answer, --choice, an interaction rule or --subllm"
        )
    # Only an observed empty input prompt may receive the configured continuation.
    if context.text.splitlines()[-1].strip() in {">", "❯", "›"}:
        return Action.from_dict(
            {"type": "reply", "text": config.resolve_reply(session.name, session.cwd)}
        )
    return Action("noop", reason="No question or input prompt identified")


def execute_action(injector, session, context, action: Action, dry_run=False) -> bool:
    if action.type == "noop":
        return False
    params = {
        "session_pid": session.pid,
        "pts_dev": session.pts_dev,
        "window_id": session.window_id,
        "display": session.display,
        "app": session.terminal_app,
        "dry_run": dry_run,
    }
    if action.type == "reply":
        return injector.inject_reply(text=action.text, **params)
    keys = (
        selection_keys(parse_prompt(context.text), action.choice)
        if action.type == "select"
        else action.keys
    )
    return injector.inject_selectlist(moves=list(keys), confirm=False, **params)
