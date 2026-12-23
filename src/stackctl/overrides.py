"""Sobrescrita de variáveis via um compose extra gerado pela ferramenta.

Como funciona: para um sistema com sobrescritas ativas, o stackctl gera
~/.local/state/stackctl/<sistema>/override.yaml com `environment:` (e, se
pedido, `extra_hosts`) e roda o Compose com

    -f <arquivos do projeto> -f <override gerado>

No merge do Compose, `environment:` do último arquivo vence o `environment:`
base e o `env_file:`. Como variável de ambiente real, também vence o .env
lido pela aplicação (o Symfony Dotenv não sobrescreve variáveis reais).

Ao passar -f, o Compose deixa de procurar os arquivos sozinho: ignora o
compose.override.* automático e o COMPOSE_FILE do .env. Por isso
`base_compose_files` reproduz essa escolha antes de acrescentar o nosso.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from stackctl.config import COMPOSE_FILENAMES, OVERRIDE_FILENAMES, System
from stackctl.dotenv import read_dotenv
from stackctl.errors import StackctlError
from stackctl.paths import state_home

HOST_GATEWAY_ENTRY = "host.docker.internal:host-gateway"


# ---- arquivos do projeto ---------------------------------------------------


def compose_file_sources(
    system: System, environ: dict[str, str] | None = None
) -> list[tuple[str, str]]:
    """Arquivos que o Compose usaria sozinho na pasta do sistema, com a origem.

    Ordem: compose_files do config > COMPOSE_FILE do ambiente > COMPOSE_FILE
    do .env do projeto > arquivo padrão + override automático.
    Origens: "config", "COMPOSE_FILE", "projeto", "automático".
    """
    if system.compose_files:
        return [(f, "config") for f in system.compose_files]

    env = os.environ if environ is None else environ
    dotenv = read_dotenv(system.path / ".env")
    compose_file = env.get("COMPOSE_FILE") or dotenv.get("COMPOSE_FILE")
    if compose_file:
        sep = env.get("COMPOSE_PATH_SEPARATOR") or dotenv.get("COMPOSE_PATH_SEPARATOR") or ":"
        return [(f, "COMPOSE_FILE") for f in compose_file.split(sep) if f]

    main = next((f for f in COMPOSE_FILENAMES if (system.path / f).is_file()), None)
    if main is None:
        raise StackctlError(f"Nenhum arquivo compose encontrado em {system.path}")
    files = [(main, "projeto")]
    auto = next((f for f in OVERRIDE_FILENAMES if (system.path / f).is_file()), None)
    if auto:
        files.append((auto, "automático"))
    return files


def base_compose_files(system: System, environ: dict[str, str] | None = None) -> list[str]:
    """Só os nomes de compose_file_sources."""
    return [f for f, _ in compose_file_sources(system, environ)]


# ---- override ---------------------------------------------------------------


def override_path(system: System) -> Path:
    return state_home() / system.name / "override.yaml"


def build_override(system: System, services: Sequence[str]) -> dict[str, Any] | None:
    """Monta o conteúdo do override; None se não houver nada ativo."""
    defined = list(services)
    known = set(defined)
    per_service: dict[str, dict[str, Any]] = {}

    def targets(requested: Sequence[str], what: str) -> list[str]:
        unknown = [s for s in requested if s not in known]
        if unknown:
            raise StackctlError(
                f"{system.name}: {what} cita serviço(s) inexistente(s): {', '.join(unknown)}. "
                f"Serviços: {', '.join(defined) or '(nenhum)'}"
            )
        return list(requested) or defined

    for var in system.active_env:
        for svc in targets(var.services, f"a variável {var.name}"):
            env = per_service.setdefault(svc, {}).setdefault("environment", {})
            # O Compose interpola '$' também neste arquivo; '$$' vira '$' literal.
            env[var.name] = var.value.replace("$", "$$")

    if system.host_gateway:
        requested = () if system.host_gateway is True else system.host_gateway
        for svc in targets(requested, "host_gateway"):  # type: ignore[arg-type]
            per_service.setdefault(svc, {})["extra_hosts"] = [HOST_GATEWAY_ENTRY]

    if not per_service:
        return None
    return {"services": dict(sorted(per_service.items()))}


def write_override(system: System, content: dict[str, Any] | None) -> Path | None:
    """Grava (ou remove) o override. JSON é YAML válido e não exige dependência."""
    path = override_path(system)
    if content is None:
        path.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            path.parent.rmdir()  # só remove se estiver vazia
        return None
    text = json.dumps(content, indent=2, ensure_ascii=False) + "\n"
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    return path
