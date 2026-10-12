"""Optional system-Python AT-SPI reader for one explicitly named terminal tab."""

import json
import sys


def read_terminal(title):
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi, GLib

    Atspi.set_timeout(150, 800)
    desktop = Atspi.get_desktop(0)
    matched_tabs, matched_windows = [], []
    visited = 0

    def terminals(root, visible_only=False):
        nonlocal visited
        result, stack = [], [root]
        while stack and visited < 1500:
            obj = stack.pop()
            visited += 1
            try:
                if obj.get_role_name() == "terminal":
                    if not visible_only or obj.get_state_set().contains(Atspi.StateType.SHOWING):
                        result.append(obj)
                else:
                    stack.extend(obj.get_child_at_index(i) for i in range(obj.get_child_count()))
            except (GLib.Error, RuntimeError, AttributeError):
                continue
        return result

    stack = [desktop]
    while stack and visited < 1500:
        obj = stack.pop()
        visited += 1
        try:
            role = obj.get_role_name()
            if obj.get_name() == title:
                if role == "page tab":
                    matched_tabs.extend(terminals(obj))
                    continue
                if role == "frame":
                    matched_windows.extend(terminals(obj, visible_only=True))
                    continue
            stack.extend(obj.get_child_at_index(i) for i in range(obj.get_child_count()))
        except (GLib.Error, RuntimeError, AttributeError):
            continue
    matches = matched_tabs or matched_windows
    if visited >= 1500:
        return {"error": "Accessibility tree exceeded the search budget"}
    if len(matches) != 1:
        return {"error": "Terminal title is absent or ambiguous"}
    text = matches[0].get_text_iface()
    return {"text": Atspi.Text.get_text(text, max(0, text.get_character_count() - 16000), -1)}


if __name__ == "__main__":
    try:
        print(json.dumps(read_terminal(sys.argv[1])))
    except Exception as exc:  # noqa: BLE001 - optional GI integration must report a failed read
        print(json.dumps({"error": str(exc)}))
        sys.exit(1)
