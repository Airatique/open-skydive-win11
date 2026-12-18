"""Translate the planner's shortcut names into the host Dexter adapter's key names."""

import sys

if sys.platform == "win32":
    from dexter_adapter_windows.keyboard import resolve_key
else:
    from dexter_adapter_mac.desktop import resolve_key


def known_keys(keys: list[str]) -> list[str]:
    """Validate the entire chord before the batch can send any of its input."""
    if sys.platform == "win32":
        keys = [windows_key(key) for key in keys]
    for key in keys:
        resolve_key(key)
    return keys


def windows_key(key: str) -> str:
    # pynput calls the Windows logo key "cmd". Reject ambiguous macOS shortcuts
    # from a model before e.g. Cmd+A can open Windows Quick Settings.
    if key in {"cmd", "cmd_l", "cmd_r"}:
        raise ValueError("Windows shortcuts use 'ctrl' for editing and 'win' for the logo key")
    return "cmd" if key == "win" else key
