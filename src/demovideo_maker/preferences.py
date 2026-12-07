"""Global user preferences persisted in <data-dir>/preferences.json."""

import json

from .core import dumps
from .errors import require

DEFAULT_MODES = ("interactive", "automatic")
DISPLAY_MODES = ("fullscreen", "inline")
_UNSET = object()


def preferences_path(core):
    return core.root / "preferences.json"


def _read_raw(core):
    try:
        data = json.loads(preferences_path(core).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError, TypeError):
        pass
    return {}


def get_preferences(core):
    raw = _read_raw(core)
    default_mode = raw.get("default_mode")
    if default_mode not in DEFAULT_MODES:
        default_mode = None
    preferred_display_mode = raw.get("preferred_display_mode")
    if preferred_display_mode not in DISPLAY_MODES:
        preferred_display_mode = None
    return {
        "default_mode": default_mode,
        "preferred_display_mode": preferred_display_mode,
        "initialized": default_mode is not None or preferred_display_mode is not None,
    }


def update_preferences(core, *, default_mode=_UNSET, preferred_display_mode=_UNSET):
    current = get_preferences(core)
    next_default_mode = current["default_mode"]
    next_display_mode = current["preferred_display_mode"]

    if default_mode is not _UNSET:
        require(
            default_mode is None or default_mode in DEFAULT_MODES,
            "INVALID_INPUT",
            f"Unknown default_mode '{default_mode}'. Choose from: {', '.join(DEFAULT_MODES)}.",
        )
        next_default_mode = default_mode

    if preferred_display_mode is not _UNSET:
        require(
            preferred_display_mode is None or preferred_display_mode in DISPLAY_MODES,
            "INVALID_INPUT",
            f"Unknown preferred_display_mode '{preferred_display_mode}'. Choose from: {', '.join(DISPLAY_MODES)}.",
        )
        next_display_mode = preferred_display_mode

    payload = {
        "default_mode": next_default_mode,
        "preferred_display_mode": next_display_mode,
    }
    preferences_path(core).write_text(dumps(payload), encoding="utf-8")
    return get_preferences(core)
