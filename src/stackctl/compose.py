"""Montagem e execução dos comandos `docker compose` de um sistema.

Os comandos rodam com cwd na pasta do sistema e, quando nada extra está
configurado, são idênticos ao que você digitaria lá dentro. Isso mantém o
mesmo nome de projeto (o Compose respeita `name:` e COMPOSE_PROJECT_NAME do
.env), então containers subidos à mão e pela ferramenta são os mesmos.

Com sobrescritas ativas (fase 2), os arquivos do projeto passam a ir
explícitos em -f, seguidos do override gerado (ver overrides.py).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from stackctl.config import System
from stackctl.errors import StackctlError
from stackctl.overrides import base_compose_files, build_override, write_override
from stackctl.runner import Result, Runner, format_command

_HASH_LABEL = re.compile(r"(?:^|,)com\.docker\.compose\.config-hash=([^,]+)")


@dataclass(frozen=True)
class ServiceState:
    service: str
    container: str | None
    state: str  # running, exited, created, paused, restarting, dead, "não criado"
    health: str = ""
    status: str = ""
    ports: tuple[str, ...] = ()
    config_hash: str = ""
    # True: container reflete a config atual; False: precisa de 'up';
    # None: não se aplica (sem container) ou não foi possível comparar.
    in_sync: bool | None = None

    @property
    def running(self) -> bool:
        return self.state == "running"


class ComposeProject:
    def __init__(self, system: System, runner: Runner) -> None:
        self.system = system
        self.runner = runner
        self._argv: list[str] | None = None
        self._services: list[str] | None = None

    # ---- montagem ---------------------------------------------------------

    def _plain_argv(self) -> list[str]:
        """Comando sem o override: o mesmo que o Compose faria sozinho."""
        argv = ["docker", "compose"]
        for fname in self.system.compose_files:
            argv += ["-f", fname]
        if self.system.project_name:
            argv += ["-p", self.system.project_name]
        return argv

    def base_argv(self) -> list[str]:
        """Comando base, com o override gerado quando houver sobrescritas."""
        if self._argv is None:
            if not self.system.has_overrides:
                write_override(self.system, None)  # remove um override antigo
                self._argv = self._plain_argv()
            else:
                content = build_override(self.system, self.services())
                path = write_override(self.system, content)
                argv = ["docker", "compose"]
                for fname in base_compose_files(self.system):
                    argv += ["-f", fname]
                if path is not None:
                    argv += ["-f", str(path)]
                if self.system.project_name:
                    argv += ["-p", self.system.project_name]
                self._argv = argv
        return list(self._argv)

    def argv(self, *args: str) -> list[str]:
        return [*self.base_argv(), *args]

    def describe(self, *args: str) -> str:
        """Comando equivalente, para copiar e rodar à mão."""
        return format_command(self.argv(*args), self.system.path)

    def _exec(self, *args: str, capture: bool = False) -> Result:
        return self.runner.run(self.argv(*args), cwd=self.system.path, capture=capture)

    # ---- ações ------------------------------------------------------------

    def up(self, services: Sequence[str] = (), *, build: bool = False) -> Result:
        extra = ["--build"] if build else []
        return self._exec("up", "-d", *extra, *services)

    def stop(self, services: Sequence[str] = ()) -> Result:
        return self._exec("stop", *services)

    def start(self, services: Sequence[str] = ()) -> Result:
        return self._exec("start", *services)

    def restart(self, services: Sequence[str] = ()) -> Result:
        return self._exec("restart", *services)

    def down(self) -> Result:
        return self._exec("down")

    def logs(
        self, services: Sequence[str] = (), *, follow: bool = False, tail: int = 100
    ) -> Result:
        args = ["logs", "--tail", str(tail)]
        if follow:
            args.append("-f")
        return self._exec(*args, *services)

    def raw(self, args: Sequence[str]) -> Result:
        return self._exec(*args)

    # ---- consultas --------------------------------------------------------

    def services(self) -> list[str]:
        """Serviços definidos. Usa o comando sem override (o override não cria serviços)."""
        if self._services is None:
            res = self.runner.run(
                [*self._plain_argv(), "config", "--services"], cwd=self.system.path, capture=True
            )
            if not res.ok:
                raise StackctlError(
                    f"Falha ao ler o compose de '{self.system.name}':\n{res.stderr.strip()}"
                )
            # Ordem estável: a do `config --services` varia entre chamadas.
            self._services = sorted(ln.strip() for ln in res.stdout.splitlines() if ln.strip())
        return list(self._services)

    def expected_hashes(self) -> dict[str, str]:
        """Hash de config que cada serviço teria se aplicado agora.

        É o mesmo valor que o Compose grava no label com.docker.compose.config-hash
        ao criar o container; se diferirem, o container está desatualizado
        (.env editado, override ligado/desligado, 'up' manual sem o override...).
        """
        res = self._exec("config", "--hash", "*", capture=True)
        if not res.ok:
            raise StackctlError(
                f"Falha ao ler o compose de '{self.system.name}':\n{res.stderr.strip()}"
            )
        result = {}
        for line in res.stdout.splitlines():
            parts = line.split()
            if len(parts) == 2:
                result[parts[0]] = parts[1]
        return result

    def config_json(self) -> dict[str, Any]:
        """Config final resolvida pelo Compose (com o override, se houver)."""
        res = self._exec("config", "--format", "json", capture=True)
        if not res.ok:
            raise StackctlError(
                f"Falha ao ler o compose de '{self.system.name}':\n{res.stderr.strip()}"
            )
        data = json.loads(res.stdout or "{}")
        return data if isinstance(data, dict) else {}

    def ps(
        self,
        *,
        defined: Sequence[str] | None = None,
        expected: dict[str, str] | None = None,
    ) -> list[ServiceState]:
        """Estado de todos os serviços definidos, inclusive os nunca criados.

        `defined` e `expected` podem vir de um cache (a TUI atualiza a cada
        poucos segundos e não precisa recalcular os hashes toda vez).
        """
        defined = list(defined) if defined is not None else self.services()
        res = self._exec("ps", "--all", "--format", "json", capture=True)
        if not res.ok:
            raise StackctlError(f"Falha ao consultar '{self.system.name}':\n{res.stderr.strip()}")
        if expected is None:
            expected = self.expected_hashes()
        by_service: dict[str, ServiceState] = {}
        for entry in parse_json_stream(res.stdout):
            state = _service_state_from_ps(entry)
            want = expected.get(state.service)
            if want and state.config_hash:
                state = replace(state, in_sync=state.config_hash == want)
            # Com réplicas há vários containers por serviço; mostra o primeiro
            # e prioriza um que esteja rodando.
            current = by_service.get(state.service)
            if current is None or (state.running and not current.running):
                by_service[state.service] = state

        result = [by_service.pop(s, ServiceState(s, None, "não criado")) for s in defined]
        # Serviços que existem em container mas saíram do compose (órfãos).
        result += sorted(by_service.values(), key=lambda s: s.service)
        return result


def parse_json_stream(text: str) -> list[dict[str, Any]]:
    """Aceita tanto um array JSON quanto um objeto por linha (NDJSON).

    Versões antigas do Compose v2 imprimiam um array; as atuais imprimem
    um objeto por linha.
    """
    text = text.strip()
    if not text:
        return []
    if text.startswith("["):
        data = json.loads(text)
        return [d for d in data if isinstance(d, dict)]
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _service_state_from_ps(entry: dict[str, Any]) -> ServiceState:
    match = _HASH_LABEL.search(entry.get("Labels") or "")
    return ServiceState(
        config_hash=match.group(1) if match else "",
        service=entry.get("Service", "?"),
        container=entry.get("Name"),
        state=(entry.get("State") or "?").lower(),
        health=entry.get("Health") or "",
        status=entry.get("Status") or "",
        ports=format_publishers(entry.get("Publishers") or []),
    )


def format_publishers(publishers: list[dict[str, Any]]) -> tuple[str, ...]:
    seen: list[str] = []
    for pub in publishers:
        published = pub.get("PublishedPort") or 0
        target = pub.get("TargetPort")
        proto = pub.get("Protocol") or "tcp"
        if not published:  # porta exposta mas não publicada no host
            continue
        label = f"{published}→{target}/{proto}"
        if label not in seen:  # IPv4 e IPv6 geram entradas repetidas
            seen.append(label)
    return tuple(seen)
