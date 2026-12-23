"""Preferências da TUI (tema, último sistema), fora do config.toml."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

from stackctl.paths import state_home

DEFAULT_THEME = "orbita"


def prefs_path() -> Path:
    return state_home() / "tui.json"


def load_prefs() -> dict[str, Any]:
    try:
        data = json.loads(prefs_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_prefs(**changes: Any) -> None:
    data = load_prefs() | changes
    path = prefs_path()
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
