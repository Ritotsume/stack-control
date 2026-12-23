"""Edição do config.toml preservando comentários e formatação (tomlkit)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.items import InlineTable, Table

from stackctl.config import _VAR_NAME, parse_config
from stackctl.errors import ConfigError

_KEEP = object()  # marcador: manter o valor atual


def set_env(
    path: Path,
    system: str,
    var: str,
    value: str,
    *,
    services: Sequence[str] | None = None,
    enabled: bool = True,
    write: bool = True,
) -> str:
    """Cria ou altera uma sobrescrita. services=None mantém os serviços atuais."""
    if not _VAR_NAME.match(var):
        raise ConfigError(f"Nome de variável inválido: {var!r}")

    def change(env: Table) -> None:
        current = _read_entry(env.get(var))
        keep_services = current["services"] if services is None else list(services)
        env[var] = _entry(value, enabled, keep_services)

    return _edit(path, system, change, create=True, write=write)


def unset_env(path: Path, system: str, var: str, *, write: bool = True) -> str:
    def change(env: Table) -> None:
        if var not in env:
            raise ConfigError(f"{system} não tem sobrescrita para {var}.")
        del env[var]

    return _edit(path, system, change, create=False, write=write)


def toggle_env(path: Path, system: str, var: str, enabled: bool, *, write: bool = True) -> str:
    def change(env: Table) -> None:
        if var not in env:
            raise ConfigError(f"{system} não tem sobrescrita para {var}.")
        current = _read_entry(env[var])
        env[var] = _entry(current["value"], enabled, current["services"])

    return _edit(path, system, change, create=False, write=write)


# ---- internos --------------------------------------------------------------


def _read_entry(item: Any) -> dict[str, Any]:
    if item is None:
        return {"value": "", "enabled": True, "services": []}
    if isinstance(item, str):
        return {"value": str(item), "enabled": True, "services": []}
    data = item.unwrap() if hasattr(item, "unwrap") else dict(item)
    return {
        "value": data.get("value", ""),
        "enabled": data.get("enabled", True),
        "services": list(data.get("services", [])),
    }


def _entry(value: str, enabled: bool, services: Sequence[str]) -> str | InlineTable:
    """Forma mais simples que representa a entrada."""
    if enabled and not services:
        return value
    table = tomlkit.inline_table()
    table["value"] = value
    if not enabled:
        table["enabled"] = False
    if services:
        table["services"] = list(services)
    return table


def _edit(path: Path, system: str, change: Any, *, create: bool, write: bool) -> str:
    if not path.is_file():
        raise ConfigError(f"Arquivo de configuração não encontrado: {path}")
    doc = tomlkit.parse(path.read_text(encoding="utf-8"))

    systems = doc.get("systems")
    if systems is None:
        if not create:
            raise ConfigError(f"{system} não tem sobrescritas configuradas.")
        systems = tomlkit.table(is_super_table=True)
        doc["systems"] = systems

    sys_table = systems.get(system)
    if sys_table is None:
        if not create:
            raise ConfigError(f"{system} não tem sobrescritas configuradas.")
        sys_table = tomlkit.table(is_super_table=True)
        systems[system] = sys_table

    env = sys_table.get("env")
    if env is None:
        if not create:
            raise ConfigError(f"{system} não tem sobrescritas configuradas.")
        env = tomlkit.table()
        sys_table["env"] = env

    change(env)

    # Limpa tabelas que ficaram vazias.
    if len(env) == 0:
        del sys_table["env"]
    if len(sys_table) == 0:
        del systems[system]
    if len(systems) == 0:
        del doc["systems"]

    text = tomlkit.dumps(doc)
    # Valida antes de gravar: o arquivo nunca fica num estado inválido.
    parse_config(tomlkit.parse(text).unwrap(), source=path)
    if write:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    return text
