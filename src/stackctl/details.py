"""Detalhes de um sistema: volumes, redes, imagens e arquivos.

Tudo parte de `docker compose config --format json`, que já traz a config
final resolvida (com o override do stackctl, se houver). Tamanhos de
volumes e dados de imagens vêm de chamadas separadas ao Docker, porque
custam mais: o `system df -v` varre todos os volumes do host.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from stackctl.compose import ComposeProject
from stackctl.overrides import compose_file_sources, override_path
from stackctl.runner import Runner


@dataclass(frozen=True)
class VolumeInfo:
    label: str  # como mostrar: chave do volume ou caminho do bind
    kind: str  # volume, bind, tmpfs...
    services: tuple[str, ...]
    name: str = ""  # nome real no Docker (volumes nomeados)
    external: bool = False
    source: str = ""  # caminho absoluto no host (binds)
    # (serviço, caminho no container, somente leitura)
    mounts: tuple[tuple[str, str, bool], ...] = ()


@dataclass(frozen=True)
class NetworkInfo:
    key: str
    name: str
    external: bool
    driver: str
    services: tuple[str, ...]


@dataclass(frozen=True)
class ImageInfo:
    service: str
    image: str
    build: bool
    size: int | None = None  # bytes
    created: datetime | None = None
    id: str = ""
    tags: tuple[str, ...] = ()
    context: str = ""  # contexto de build (serviços com build)
    dockerfile: str = ""


@dataclass(frozen=True)
class FileInfo:
    path: str
    origin: str  # config, COMPOSE_FILE, projeto, automático, stackctl, variáveis
    exists: bool = True


@dataclass
class Details:
    volumes: list[VolumeInfo] = field(default_factory=list)
    networks: list[NetworkInfo] = field(default_factory=list)
    images: list[ImageInfo] = field(default_factory=list)
    files: list[FileInfo] = field(default_factory=list)


# ---- montagem a partir da config -------------------------------------------


def from_config(cfg: dict[str, Any], project_dir: Path) -> Details:
    project = cfg.get("name") or project_dir.name
    services: dict[str, Any] = cfg.get("services") or {}
    top_volumes: dict[str, Any] = cfg.get("volumes") or {}
    top_networks: dict[str, Any] = cfg.get("networks") or {}

    # Volumes: agrupa por origem, juntando os serviços que usam cada um.
    vol_mounts: dict[tuple[str, str], list[tuple[str, str, bool]]] = {}
    for svc_name, svc in sorted(services.items()):
        for mount in svc.get("volumes") or []:
            kind = mount.get("type", "volume")
            source = mount.get("source") or ""
            target = mount.get("target", "")
            key = (kind, source or f"(anônimo) {target}")
            entry = (svc_name, target, bool(mount.get("read_only")))
            vol_mounts.setdefault(key, []).append(entry)

    volumes = []
    for (kind, source), mounts in vol_mounts.items():
        users = tuple(dict.fromkeys(m[0] for m in mounts))  # sem repetir, na ordem
        if kind == "volume" and source in top_volumes:
            spec = top_volumes[source] or {}
            volumes.append(
                VolumeInfo(
                    label=source,
                    kind=kind,
                    services=users,
                    name=spec.get("name") or f"{project}_{source}",
                    external=bool(spec.get("external")),
                    mounts=tuple(mounts),
                )
            )
        elif kind == "bind":
            volumes.append(
                VolumeInfo(
                    _relative(source, project_dir),
                    kind,
                    users,
                    source=source,
                    mounts=tuple(mounts),
                )
            )
        else:
            volumes.append(VolumeInfo(source, kind, users, mounts=tuple(mounts)))
    # Volumes nomeados primeiro, depois binds e o resto.
    volumes.sort(key=lambda v: (v.kind != "volume", v.label))

    networks = []
    for key, spec in sorted(top_networks.items(), key=lambda kv: kv[0] != "default"):
        spec = spec or {}
        users = tuple(
            name for name, svc in sorted(services.items()) if key in _service_networks(svc)
        )
        networks.append(
            NetworkInfo(
                key=key,
                name=spec.get("name") or f"{project}_{key}",
                external=bool(spec.get("external")),
                driver=spec.get("driver") or "bridge",
                services=users,
            )
        )

    images = [
        ImageInfo(
            service=name,
            # Sem `image`, o Compose nomeia a imagem construída <projeto>-<serviço>.
            image=svc.get("image") or f"{project}-{name}",
            build=bool(svc.get("build")),
            context=(svc.get("build") or {}).get("context", ""),
            dockerfile=(svc.get("build") or {}).get("dockerfile", ""),
        )
        for name, svc in sorted(services.items())
    ]
    return Details(volumes=volumes, networks=networks, images=images)


def _service_networks(svc: dict[str, Any]) -> set[str]:
    nets = svc.get("networks")
    if nets is None:
        # network_mode (host, service:x...) não usa as redes do projeto.
        return set() if svc.get("network_mode") else {"default"}
    return set(nets)


def _relative(source: str, base: Path) -> str:
    try:
        return "./" + str(Path(source).relative_to(base))
    except ValueError:
        return source


def files_of(project: ComposeProject) -> list[FileInfo]:
    system = project.system
    files = [
        FileInfo(f, origin, (system.path / f).is_file())
        for f, origin in compose_file_sources(system)
    ]
    override = override_path(system)
    if system.has_overrides and override.is_file():
        files.append(FileInfo(str(override), "stackctl"))
    if (system.path / ".env").is_file():
        files.append(FileInfo(".env", "variáveis"))
    return files


# ---- dados extras do Docker ---------------------------------------------------


def volume_sizes(runner: Runner) -> dict[str, str]:
    """Tamanho de todos os volumes do host, por nome. Pode levar segundos."""
    res = runner.run(["docker", "system", "df", "-v", "--format", "json"], capture=True)
    if not res.ok or not res.stdout.strip():
        return {}
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return {}
    return {
        v["Name"]: v.get("Size", "")
        for v in data.get("Volumes") or []
        if isinstance(v, dict) and "Name" in v
    }


def inspect_images(runner: Runner, images: Iterable[ImageInfo]) -> list[ImageInfo]:
    """Completa tamanho, data e ID. Imagens inexistentes ficam como estão."""
    images = list(images)
    names = sorted({img.image for img in images})
    if not names:
        return images
    # Com alguma imagem inexistente, o inspect sai com erro mas ainda
    # imprime as que encontrou.
    res = runner.run(["docker", "image", "inspect", *names], capture=True)
    try:
        found = json.loads(res.stdout or "[]")
    except json.JSONDecodeError:
        return images

    by_ref: dict[str, dict[str, Any]] = {}
    for item in found:
        for tag in item.get("RepoTags") or []:
            by_ref[tag] = item
            by_ref[tag.removesuffix(":latest")] = item

    result = []
    for img in images:
        item = by_ref.get(img.image)
        if item is None:
            result.append(img)
            continue
        result.append(
            ImageInfo(
                service=img.service,
                image=img.image,
                build=img.build,
                size=item.get("Size"),
                created=_parse_time(item.get("Created", "")),
                id=(item.get("Id") or "").removeprefix("sha256:")[:12],
                tags=tuple(item.get("RepoTags") or ()),
                context=img.context,
                dockerfile=img.dockerfile,
            )
        )
    return result


def _parse_time(value: str) -> datetime | None:
    if not value:
        return None
    # O Docker usa nanossegundos; o fromisoformat aceita no máximo micro.
    if "." in value:
        head, _, tail = value.partition(".")
        n = 0
        while n < len(tail) and tail[n].isdigit():
            n += 1
        digits, zone = tail[:n], tail[n:]
        value = f"{head}.{digits[:6]}{zone}"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


# ---- formatação ---------------------------------------------------------------


def human_size(size: int | None) -> str:
    if size is None:
        return "—"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1000 or unit == "TB":
            text = f"{value:.0f}" if unit in ("B", "KB") or value >= 10 else f"{value:.1f}"
            return f"{text.replace('.', ',')} {unit}"
        value /= 1000
    return f"{size} B"  # pragma: no cover


def human_age(when: datetime | None, now: datetime | None = None) -> str:
    if when is None:
        return "—"
    now = now or datetime.now(UTC)
    seconds = max(0, int((now - when).total_seconds()))
    for limit, div, unit in (
        (3600, 60, "min"),
        (86400, 3600, "h"),
        (86400 * 14, 86400, "dias"),
        (86400 * 60, 86400 * 7, "sem"),
        (10**12, 86400 * 30, "meses"),
    ):
        if seconds < limit:
            n = max(1, seconds // div)
            if unit == "dias" and n == 1:
                return "1 dia"
            if unit == "meses" and n == 1:
                return "1 mês"
            return f"{n} {unit}"
    return "—"  # pragma: no cover


# ---- painel de detalhes (Enter) ---------------------------------------------

Row = tuple[str, str]


def inspect_one(runner: Runner, kind: str, name: str) -> dict[str, Any]:
    """`docker volume|network inspect` de um item; vazio se não existir."""
    res = runner.run(["docker", kind, "inspect", name], capture=True)
    if not res.ok:
        return {}
    try:
        data = json.loads(res.stdout or "[]")
    except json.JSONDecodeError:
        return {}
    return data[0] if data and isinstance(data[0], dict) else {}


def _when(value: datetime | None) -> str:
    if value is None:
        return "—"
    local = value.astimezone()
    return f"{local:%d/%m/%Y %H:%M} ({human_age(value)} atrás)"


def _mount_lines(vol: VolumeInfo) -> list[Row]:
    return [
        ("Montado em" if i == 0 else "", f"{svc} → {target}" + (" (somente leitura)" if ro else ""))
        for i, (svc, target, ro) in enumerate(vol.mounts)
    ]


def describe_volume(vol: VolumeInfo, info: dict[str, Any], size: str | None) -> list[Row]:
    if vol.kind == "bind":
        exists = Path(vol.source).exists() if vol.source else False
        return [
            ("Tipo", "bind mount (pasta do host)"),
            ("No host", vol.source or vol.label),
            ("Existe", "sim" if exists else "não — o Docker cria uma pasta vazia ao subir"),
            *_mount_lines(vol),
        ]
    if vol.kind != "volume" or not vol.name:
        return [("Tipo", vol.kind), ("Origem", vol.label), *_mount_lines(vol)]

    rows: list[Row] = [
        ("Nome no Docker", vol.name),
        ("Chave no compose", vol.label),
        ("Externo", "sim (criado fora deste compose)" if vol.external else "não"),
    ]
    if not info:
        rows.append(("Estado", "ainda não criado (é criado no primeiro Subir)"))
        return rows + _mount_lines(vol)
    rows += [
        ("Driver", info.get("Driver") or "—"),
        ("Tamanho", size or "—"),
        ("Criado em", _when(_parse_time(info.get("CreatedAt", "")))),
        ("No host", info.get("Mountpoint") or "—"),
        *_mount_lines(vol),
    ]
    return rows


def describe_network(net: NetworkInfo, info: dict[str, Any]) -> list[Row]:
    rows: list[Row] = [
        ("Nome no Docker", net.name),
        ("Chave no compose", net.key),
        ("Externa", "sim (criada fora deste compose)" if net.external else "não"),
        ("Serviços do sistema", ", ".join(net.services) or "—"),
    ]
    if not info:
        rows.append(("Estado", "ainda não criada (é criada no primeiro Subir)"))
        return rows
    rows.append(("Driver", info.get("Driver") or net.driver))
    for cfg in (info.get("IPAM") or {}).get("Config") or []:
        rows.append(("Subnet", cfg.get("Subnet") or "—"))
        if cfg.get("Gateway"):
            rows.append(("Gateway", cfg["Gateway"]))
    if info.get("Internal"):
        rows.append(("Interna", "sim (sem acesso externo)"))
    names = sorted(c.get("Name", "?") for c in (info.get("Containers") or {}).values())
    rows.append(("Conectados agora", ", ".join(names) or "nenhum container"))
    return rows


def describe_image(img: ImageInfo) -> list[Row]:
    rows: list[Row] = [
        ("Serviço", img.service),
        ("Imagem", img.image),
        ("Origem", "build local" if img.build else "registro (pull)"),
    ]
    if img.build:
        rows += [("Contexto", img.context or "—"), ("Dockerfile", img.dockerfile or "Dockerfile")]
    if img.size is None:
        rows.append(("Estado", "não existe localmente (build/pull no próximo Subir)"))
        return rows
    rows += [
        ("Tags", ", ".join(img.tags) or "—"),
        ("ID", img.id or "—"),
        ("Tamanho", human_size(img.size)),
        ("Criada em", _when(img.created)),
    ]
    return rows


def describe_file(f: FileInfo, base: Path) -> list[Row]:
    path = Path(f.path) if f.path.startswith("/") else base / f.path
    origins = {
        "projeto": "arquivo principal do projeto",
        "automático": "override carregado automaticamente pelo Compose",
        "config": "compose_files do config.toml",
        "COMPOSE_FILE": "COMPOSE_FILE (ambiente ou .env)",
        "stackctl": "override gerado pelo stackctl (sobrescritas)",
        "variáveis": ".env do projeto",
    }
    rows: list[Row] = [("Caminho", str(path)), ("Origem", origins.get(f.origin, f.origin))]
    try:
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    except OSError:
        rows.append(("Existe", "não"))
        return rows
    rows.append(("Modificado em", _when(mtime)))
    return rows
