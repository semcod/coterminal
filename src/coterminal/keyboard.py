"""Validated xterm key names shared by terminal interaction backends."""

from __future__ import annotations

from dataclasses import dataclass

BASE_KEYS = {
    "up": b"\x1b[A",
    "down": b"\x1b[B",
    "right": b"\x1b[C",
    "left": b"\x1b[D",
    "home": b"\x1b[H",
    "end": b"\x1b[F",
    "pageup": b"\x1b[5~",
    "pagedown": b"\x1b[6~",
    "insert": b"\x1b[2~",
    "delete": b"\x1b[3~",
    "enter": b"\r",
    "space": b" ",
    "tab": b"\t",
    "esc": b"\x1b",
    "backspace": b"\x7f",
}
ALIASES = {
    "return": "enter",
    "escape": "esc",
    "control": "ctrl",
    "meta": "alt",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "del": "delete",
}
MODIFIERS = {"shift": 1, "alt": 2, "ctrl": 4}
X_KEYS = {
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "home": "Home",
    "end": "End",
    "pageup": "Prior",
    "pagedown": "Next",
    "insert": "Insert",
    "delete": "Delete",
    "enter": "Return",
    "space": "space",
    "tab": "Tab",
    "esc": "Escape",
    "backspace": "BackSpace",
}


@dataclass(frozen=True)
class Key:
    name: str
    base: str
    modifiers: tuple[str, ...]
    data: bytes

    @property
    def x_name(self) -> str:
        return "+".join(
            [
                *("ctrl" if m == "ctrl" else m for m in self.modifiers),
                X_KEYS.get(self.base, self.base),
            ]
        )


def parse_key(name: str) -> Key:
    if not isinstance(name, str):
        raise ValueError("Key name must be a string")  # noqa: TRY004 - one validation exception
    parts = [ALIASES.get(p, p) for p in name.lower().replace("-", "+").split("+")]
    if not parts or any(not p for p in parts):
        raise ValueError(f"Invalid key: {name!r}")
    base = parts[-1].removeprefix("arrow")
    modifiers = parts[:-1]
    if len(set(modifiers)) != len(modifiers) or any(m not in MODIFIERS for m in modifiers):
        raise ValueError(f"Invalid modifiers: {name!r}")
    modifiers = tuple(m for m in MODIFIERS if m in modifiers)
    if not modifiers and base in BASE_KEYS:
        data = BASE_KEYS[base]
    elif base in {"up", "down", "left", "right", "home", "end"}:
        suffix = {"up": "A", "down": "B", "right": "C", "left": "D", "home": "H", "end": "F"}[base]
        data = f"\x1b[1;{1 + sum(MODIFIERS[m] for m in modifiers)}{suffix}".encode()
    elif base in {"pageup", "pagedown", "insert", "delete"}:
        number = {"insert": 2, "delete": 3, "pageup": 5, "pagedown": 6}[base]
        data = f"\x1b[{number};{1 + sum(MODIFIERS[m] for m in modifiers)}~".encode()
    elif base == "tab" and modifiers == ("shift",):
        data = b"\x1b[Z"
    elif len(base) == 1 and "a" <= base <= "z":
        if "ctrl" in modifiers and "shift" in modifiers:
            raise ValueError(
                "Ctrl+Shift+letters need an enhanced keyboard protocol; use supported navigation keys"
            )
        data = (
            bytes([ord(base) - 96])
            if "ctrl" in modifiers
            else (base.upper() if "shift" in modifiers else base).encode()
        )
        if "alt" in modifiers:
            data = b"\x1b" + data
    else:
        raise ValueError(f"Unsupported key: {name!r}")
    return Key("+".join([*modifiers, base]), base, modifiers, data)


def normalize_key(name: str) -> str:
    return parse_key(name).name
