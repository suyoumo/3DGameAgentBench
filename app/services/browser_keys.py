"""Canonical casing for named native keys; character keys retain their case."""

_SPECIAL_KEYS = {key.casefold(): key for key in (
    "Alt", "Backspace", "Control", "Delete", "End", "Enter", "Escape", "Home",
    "Insert", "Meta", "PageDown", "PageUp", "Shift", "Space", "Tab",
    "ArrowDown", "ArrowLeft", "ArrowRight", "ArrowUp",
)}


def canonical_browser_key(key: str) -> str:
    """Normalize known special-key names, including modifiers in key chords."""
    return "+".join(_SPECIAL_KEYS.get(part.casefold(), part) for part in key.split("+"))
