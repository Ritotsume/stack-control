"""Caminhos padrão seguindo a especificação XDG."""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "stackctl"


def config_home() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / APP_NAME


def state_home() -> Path:
    """Onde ficarão arquivos gerados (overrides da fase 2)."""
    base = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(base) / APP_NAME


def default_config_path() -> Path:
    env = os.environ.get("STACKCTL_CONFIG")
    if env:
        return Path(env).expanduser()
    return config_home() / "config.toml"
