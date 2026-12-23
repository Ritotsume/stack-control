"""Visão geral de todos os sistemas com uma única chamada ao Docker.

Cada container criado pelo Compose leva labels com o projeto e a pasta de
trabalho. Associamos containers a sistemas pela pasta (working_dir), que
não depende de como o nome do projeto foi decidido; se o sistema define
project_name, ele também serve para associar.
"""

from __future__ import annotations

from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from stackctl.config import System
from stackctl.errors import StackctlError
from stackctl.runner import Runner

LABEL_PROJECT = "com.docker.compose.project"
LABEL_WORKDIR = "com.docker.compose.project.working_dir"
LABEL_SERVICE = "com.docker.compose.service"
LABEL_HASH = "com.docker.compose.config-hash"

# Separador improvável em nomes/labels; evita depender do formato JSON de
# `docker ps`, cujo campo Labels é uma string "k=v,k=v" ambígua quando um
# valor contém vírgula.
_SEP = "\x1f"
_PS_FORMAT = _SEP.join(
    [
        "{{.Names}}",
        "{{.State}}",
        f'{{{{.Label "{LABEL_PROJECT}"}}}}',
        f'{{{{.Label "{LABEL_WORKDIR}"}}}}',
        f'{{{{.Label "{LABEL_SERVICE}"}}}}',
        f'{{{{.Label "{LABEL_HASH}"}}}}',
    ]
)


class Overall(StrEnum):
    RUNNING = "rodando"
    PARTIAL = "parcial"
    STOPPED = "parado"
    ABSENT = "sem containers"


@dataclass(frozen=True)
class Container:
    name: str
    state: str
    project: str
    working_dir: str
    service: str
    config_hash: str = ""

    @property
    def running(self) -> bool:
        return self.state == "running"


@dataclass
class SystemOverview:
    system: System
    containers: list[Container] = field(default_factory=list)
    # Hash esperado por serviço (docker compose config --hash '*').
    # As chaves são os serviços definidos. None = não consultado.
    expected: dict[str, str] | None = None

    @property
    def defined(self) -> list[str] | None:
        return None if self.expected is None else list(self.expected)

    @property
    def pending(self) -> list[str]:
        """Serviços com container cuja config difere da atual (precisam de 'up')."""
        if self.expected is None:
            return []
        stale = {
            c.service
            for c in self.containers
            if c.config_hash and c.service in self.expected
            and c.config_hash != self.expected[c.service]
        }  # fmt: skip
        return sorted(stale)

    @property
    def running(self) -> int:
        """Serviços com ao menos um container rodando."""
        return len({c.service for c in self.containers if c.running})

    @property
    def total(self) -> int:
        """Serviços definidos (ou, sem essa informação, serviços com container)."""
        services = {c.service for c in self.containers}
        if self.defined is not None:
            services |= set(self.defined)
        return len(services)

    @property
    def overall(self) -> Overall:
        if self.total == 0:
            return Overall.ABSENT
        if self.running == self.total:
            return Overall.RUNNING
        if self.running == 0:
            return Overall.STOPPED
        return Overall.PARTIAL


def list_compose_containers(runner: Runner) -> list[Container]:
    argv = [
        "docker", "ps", "--all",
        "--filter", f"label={LABEL_PROJECT}",
        "--format", _PS_FORMAT,
    ]  # fmt: skip
    res = runner.run(argv, capture=True)
    if not res.ok:
        raise StackctlError(f"Falha ao consultar o Docker:\n{res.stderr.strip()}")
    return parse_ps_lines(res.stdout)


def parse_ps_lines(text: str) -> list[Container]:
    containers = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split(_SEP)
        if len(parts) != 6:
            continue
        name, state, project, workdir, service, chash = parts
        containers.append(Container(name, state.lower(), project, workdir, service, chash))
    return containers


def overview(systems: Iterable[System], containers: Iterable[Container]) -> list[SystemOverview]:
    result = [SystemOverview(s) for s in systems]
    by_path = {_norm(o.system.path): o for o in result}
    by_project = {o.system.project_name: o for o in result if o.system.project_name}

    for c in containers:
        target = by_project.get(c.project) or (
            by_path.get(_norm(Path(c.working_dir))) if c.working_dir else None
        )
        if target is not None:
            target.containers.append(c)
    return result


def _norm(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def fill_expected(rows: list[SystemOverview], runner: Runner) -> None:
    """Lê serviços definidos e hashes esperados dos sistemas com containers.

    Os serviços evitam que 1 de 2 serviços de pé apareça como 1/1; os hashes
    mostram containers desatualizados. Roda em paralelo, só para sistemas
    que têm containers.
    """
    from stackctl.compose import ComposeProject  # evita import circular

    todo = [row for row in rows if row.containers]

    def fetch(row: SystemOverview) -> None:
        try:
            row.expected = ComposeProject(row.system, runner).expected_hashes()
        except StackctlError:
            row.expected = None  # compose inválido: conta só o que existe

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(fetch, todo))
