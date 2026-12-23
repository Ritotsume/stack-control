"""Leitura do config.toml e resolução dos sistemas.

Formato:

    [[roots]]                      # pasta com uma subpasta por sistema
    path = "~/sistemas"
    ignore = ["legado"]            # opcional

    [systems.xpto]                 # complementa um sistema descoberto...
    compose_files = ["compose.yaml", "compose.dev.yaml"]

    [systems.xxp]                  # ...ou declara um sistema avulso
    path = "~/outro-lugar/xxp"
    project_name = "xxp"           # opcional; por padrão o Compose decide

    [systems.xpto.env]             # sobrescritas de variáveis (fase 2)
    XXP_SYSTEM = "http://host.docker.internal:8088"
    DEBUG = { value = "1", enabled = false, services = ["server"] }
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from stackctl.dotenv import read_dotenv
from stackctl.errors import ConfigError, SystemNotFoundError

# Mesma ordem de preferência que o Compose usa (medida com Compose v5.8:
# compose.yaml > compose.yml > docker-compose.yml > docker-compose.yaml).
COMPOSE_FILENAMES = (
    "compose.yaml",
    "compose.yml",
    "docker-compose.yml",
    "docker-compose.yaml",
)
# Override carregado automaticamente junto do arquivo principal, também na
# ordem do Compose (aqui .yml vence .yaml).
OVERRIDE_FILENAMES = (
    "compose.override.yml",
    "compose.override.yaml",
    "docker-compose.override.yml",
    "docker-compose.override.yaml",
)

_ROOT_KEYS = {"path", "ignore"}
_SYSTEM_KEYS = {"path", "compose_files", "project_name", "env", "host_gateway"}
_ENV_KEYS = {"value", "enabled", "services"}
_TOP_KEYS = {"roots", "systems"}
_VAR_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class EnvOverride:
    """Variável que sobrescreve a do .env/compose do sistema."""

    name: str
    value: str
    enabled: bool = True
    services: tuple[str, ...] = ()  # vazio = todos os serviços


@dataclass(frozen=True)
class Root:
    path: Path
    ignore: frozenset[str] = frozenset()


@dataclass(frozen=True)
class SystemSpec:
    """Entrada [systems.<nome>] como escrita no arquivo."""

    name: str
    path: Path | None = None
    compose_files: tuple[str, ...] = ()
    project_name: str | None = None
    env: tuple[EnvOverride, ...] = ()
    host_gateway: bool | tuple[str, ...] = False


@dataclass(frozen=True)
class System:
    """Sistema já resolvido, pronto para uso."""

    name: str
    path: Path
    compose_files: tuple[str, ...] = ()
    project_name: str | None = None
    origin: str = "config"  # "config" ou "root:<caminho>"
    env: tuple[EnvOverride, ...] = ()
    # True = todos os serviços; tupla = só esses; False/() = desligado
    host_gateway: bool | tuple[str, ...] = False

    @property
    def active_env(self) -> tuple[EnvOverride, ...]:
        return tuple(e for e in self.env if e.enabled)

    @property
    def has_overrides(self) -> bool:
        return bool(self.active_env or self.host_gateway)


@dataclass
class Config:
    roots: list[Root] = field(default_factory=list)
    specs: dict[str, SystemSpec] = field(default_factory=dict)
    source: Path | None = None
    base_dir: Path = field(default_factory=Path.cwd)

    # ---- resolução -------------------------------------------------------

    def systems(self) -> dict[str, System]:
        """Descobre os sistemas das roots e aplica as entradas explícitas."""
        found: dict[str, System] = {}

        for root in self.roots:
            for sys_path in discover(root):
                name = sys_path.name
                if name in found:
                    raise ConfigError(
                        f"Sistema '{name}' encontrado em duas pastas: "
                        f"{found[name].path} e {sys_path}. "
                        f"Ignore um deles com 'ignore' na root."
                    )
                found[name] = System(name=name, path=sys_path, origin=f"root:{root.path}")

        for name, spec in self.specs.items():
            base = found.get(name)
            if spec.path is None and base is None:
                raise ConfigError(
                    f"[systems.{name}] não tem 'path' e nenhuma root contém uma pasta '{name}'."
                )
            path = spec.path or base.path  # type: ignore[union-attr]
            if not path.is_dir():
                raise ConfigError(f"[systems.{name}] path não existe: {path}")
            found[name] = System(
                name=name,
                path=path,
                compose_files=spec.compose_files,
                project_name=spec.project_name,
                origin=base.origin if base and spec.path is None else "config",
                env=spec.env,
                host_gateway=spec.host_gateway,
            )

        return dict(sorted(found.items()))

    def get(self, name: str) -> System:
        systems = self.systems()
        try:
            return systems[name]
        except KeyError:
            available = ", ".join(systems) or "(nenhum)"
            raise SystemNotFoundError(
                f"Sistema '{name}' não encontrado. Disponíveis: {available}"
            ) from None


# ---- descoberta ---------------------------------------------------------


def has_compose_file(path: Path) -> bool:
    """Pasta é um projeto Compose: arquivo padrão ou COMPOSE_FILE no .env."""
    if any((path / fname).is_file() for fname in COMPOSE_FILENAMES):
        return True
    return bool(read_dotenv(path / ".env").get("COMPOSE_FILE"))


def discover(root: Root) -> list[Path]:
    if not root.path.is_dir():
        raise ConfigError(f"Root não existe ou não é pasta: {root.path}")
    return sorted(
        child
        for child in root.path.iterdir()
        if child.is_dir()
        and not child.name.startswith(".")
        and child.name not in root.ignore
        and has_compose_file(child)
    )


# ---- leitura e validação ----------------------------------------------


def load_config(path: Path) -> Config:
    if not path.is_file():
        raise ConfigError(
            f"Arquivo de configuração não encontrado: {path}\nCrie um com: stackctl config init"
        )
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"TOML inválido em {path}: {exc}") from None
    return parse_config(data, source=path)


def parse_config(data: dict[str, Any], *, source: Path | None = None) -> Config:
    base_dir = source.parent if source else Path.cwd()
    _reject_unknown(data, _TOP_KEYS, "raiz do arquivo")

    roots_raw = data.get("roots", [])
    if not isinstance(roots_raw, list):
        raise ConfigError("'roots' deve ser uma lista ([[roots]]).")
    roots = [_parse_root(item, i, base_dir) for i, item in enumerate(roots_raw)]

    systems_raw = data.get("systems", {})
    if not isinstance(systems_raw, dict):
        raise ConfigError("'systems' deve ser uma tabela ([systems.<nome>]).")
    specs = {name: _parse_system(name, item, base_dir) for name, item in systems_raw.items()}

    if not roots and not specs:
        raise ConfigError("Nenhuma root ou sistema configurado.")
    return Config(roots=roots, specs=specs, source=source, base_dir=base_dir)


def _parse_root(item: Any, index: int, base_dir: Path) -> Root:
    where = f"roots[{index}]"
    if not isinstance(item, dict):
        raise ConfigError(f"{where} deve ser uma tabela.")
    _reject_unknown(item, _ROOT_KEYS, where)
    if "path" not in item:
        raise ConfigError(f"{where} precisa de 'path'.")
    ignore = item.get("ignore", [])
    if not _is_str_list(ignore):
        raise ConfigError(f"{where}.ignore deve ser uma lista de strings.")
    return Root(path=_expand(item["path"], base_dir, where), ignore=frozenset(ignore))


def _parse_system(name: str, item: Any, base_dir: Path) -> SystemSpec:
    where = f"systems.{name}"
    if not isinstance(item, dict):
        raise ConfigError(f"[{where}] deve ser uma tabela.")
    _reject_unknown(item, _SYSTEM_KEYS, f"[{where}]")

    path = _expand(item["path"], base_dir, where) if "path" in item else None

    files = item.get("compose_files", [])
    if not _is_str_list(files):
        raise ConfigError(f"[{where}].compose_files deve ser uma lista de strings.")

    project = item.get("project_name")
    if project is not None and (not isinstance(project, str) or not project):
        raise ConfigError(f"[{where}].project_name deve ser uma string não vazia.")

    env = _parse_env(item.get("env", {}), where)

    gateway = item.get("host_gateway", False)
    if isinstance(gateway, list):
        if not _is_str_list(gateway):
            raise ConfigError(f"[{where}].host_gateway deve ser true/false ou lista de serviços.")
        gateway = tuple(gateway)
    elif not isinstance(gateway, bool):
        raise ConfigError(f"[{where}].host_gateway deve ser true/false ou lista de serviços.")

    return SystemSpec(
        name=name,
        path=path,
        compose_files=tuple(files),
        project_name=project,
        env=env,
        host_gateway=gateway,
    )


def _parse_env(table: Any, where: str) -> tuple[EnvOverride, ...]:
    where = f"[{where}.env]"
    if not isinstance(table, dict):
        raise ConfigError(f"{where} deve ser uma tabela.")
    result = []
    for var, raw in table.items():
        if not _VAR_NAME.match(var):
            raise ConfigError(f"{where}: nome de variável inválido: {var!r}")
        if isinstance(raw, str):
            result.append(EnvOverride(var, raw))
            continue
        if not isinstance(raw, dict):
            raise ConfigError(f"{where}.{var} deve ser uma string ou {{ value = ... }}.")
        _reject_unknown(raw, _ENV_KEYS, f"{where}.{var}")
        value = raw.get("value")
        if not isinstance(value, str):
            raise ConfigError(f"{where}.{var}.value deve ser uma string.")
        enabled = raw.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigError(f"{where}.{var}.enabled deve ser true ou false.")
        services = raw.get("services", [])
        if not _is_str_list(services):
            raise ConfigError(f"{where}.{var}.services deve ser uma lista de strings.")
        result.append(EnvOverride(var, value, enabled, tuple(services)))
    return tuple(result)


def _expand(value: Any, base_dir: Path, where: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where}.path deve ser uma string não vazia.")
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path.resolve()


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _reject_unknown(table: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ConfigError(
            f"Chave(s) desconhecida(s) em {where}: {', '.join(unknown)}. "
            f"Permitidas: {', '.join(sorted(allowed))}."
        )


EXAMPLE_CONFIG = """\
# Configuração do stackctl
# Documentação: README.md do projeto

# Cada subpasta de uma root que tenha compose.yaml/docker-compose.yml
# vira um sistema com o nome da pasta.
[[roots]]
path = "~/sistemas"
# ignore = ["pasta-que-nao-e-sistema"]

# Sistema avulso, fora de qualquer root:
# [systems.xxp]
# path = "~/outro-lugar/xxp"

# Complementar um sistema descoberto (sem 'path'):
# [systems.xpto]
# compose_files = ["compose.yaml", "compose.dev.yaml"]
# project_name = "xpto"

# Mapeia host.docker.internal para o IP do host (true = todos os serviços).
# Fica em [systems.<nome>], ANTES de [systems.<nome>.env].
# host_gateway = ["server"]

# Sobrescrever variáveis sem editar o .env do sistema
# (gerencie também com: stackctl env set/unset/enable/disable)
# [systems.xpto.env]
# XXP_SYSTEM = "http://host.docker.internal:8088"
# DEBUG = { value = "1", enabled = false, services = ["server"] }
"""
