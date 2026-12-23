from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from stackctl.compose import ComposeProject
from stackctl.config import EnvOverride, System
from stackctl.details import (
    ImageInfo,
    files_of,
    from_config,
    human_age,
    human_size,
    inspect_images,
    volume_sizes,
)
from stackctl.overrides import override_path
from stackctl.runner import Result
from tests.conftest import FakeRunner

# Formato medido com `docker compose config --format json` (Compose v5.8).
CONFIG = {
    "name": "rich",
    "services": {
        "server": {
            "build": {"context": "/p"},
            "volumes": [
                {"type": "bind", "source": "/p/src", "target": "/app"},
                {"type": "volume", "source": "cache", "target": "/cache"},
                {"type": "bind", "source": "/etc/hosts", "target": "/h"},
            ],
            "networks": {"default": None, "shared": None},
        },
        "db": {
            "image": "postgres:16",
            "volumes": [{"type": "volume", "source": "pgdata", "target": "/data"}],
            "networks": {"default": None},
        },
        "tool": {"image": "alpine", "network_mode": "host", "volumes": [
            {"type": "volume", "target": "/tmp"},
            {"type": "tmpfs", "target": "/run"},
        ]},
    },
    "volumes": {
        "cache": {"name": "rich_cache"},
        "pgdata": {"name": "dados", "external": True},
    },
    "networks": {
        "shared": {"name": "dev-shared", "external": True},
        "default": {"name": "rich_default"},
    },
}  # fmt: skip


def test_from_config_volumes() -> None:
    vols = from_config(CONFIG, Path("/p")).volumes
    named = [
        (v.label, v.name, v.external, v.services) for v in vols if v.kind == "volume" and v.name
    ]
    assert named == [
        ("cache", "rich_cache", False, ("server",)),
        ("pgdata", "dados", True, ("db",)),
    ]
    binds = [(v.label, v.services) for v in vols if v.kind == "bind"]
    assert binds == [("./src", ("server",)), ("/etc/hosts", ("server",))]
    assert {v.kind for v in vols} == {"volume", "bind", "tmpfs"}
    assert any(v.label.startswith("(anônimo)") for v in vols)


def test_from_config_networks_default_first_and_network_mode() -> None:
    nets = from_config(CONFIG, Path("/p")).networks
    assert [(n.key, n.name, n.external, n.services) for n in nets] == [
        ("default", "rich_default", False, ("db", "server")),
        ("shared", "dev-shared", True, ("server",)),
    ]  # 'tool' usa network_mode: host e fica fora


def test_from_config_images_name_built_ones() -> None:
    imgs = from_config(CONFIG, Path("/p")).images
    assert [(i.service, i.image, i.build) for i in imgs] == [
        ("db", "postgres:16", False),
        ("server", "rich-server", True),  # padrão do Compose: <projeto>-<serviço>
        ("tool", "alpine", False),
    ]


def test_volume_sizes_parses_df() -> None:
    out = json.dumps({"Volumes": [{"Name": "rich_cache", "Size": "1.2GB"}, {"x": 1}]})
    runner = FakeRunner(lambda argv: Result(0, out))
    assert volume_sizes(runner) == {"rich_cache": "1.2GB"}
    assert runner.calls[0].argv == ["docker", "system", "df", "-v", "--format", "json"]
    assert volume_sizes(FakeRunner(lambda argv: Result(1, "", "erro"))) == {}
    assert volume_sizes(FakeRunner(lambda argv: Result(0, "não é json"))) == {}


def test_inspect_images_fills_found_and_keeps_missing() -> None:
    found = [
        {
            "RepoTags": ["postgres:16"],
            "Size": 245_000_000,
            "Created": "2026-12-21T00:04:04.76473317-03:00",
            "Id": "sha256:374c2feb6155af020163215f",
        },
        {"RepoTags": ["rich-server:latest"], "Size": 1000, "Created": "", "Id": "sha256:abc"},
    ]
    # Com uma imagem faltando, o inspect sai com erro mas imprime as achadas.
    runner = FakeRunner(lambda argv: Result(1, json.dumps(found), "No such image: x"))
    imgs = [ImageInfo("db", "postgres:16", False), ImageInfo("server", "rich-server", True),
            ImageInfo("x", "nao-existe", False)]  # fmt: skip
    result = {i.service: i for i in inspect_images(runner, imgs)}
    assert result["db"].size == 245_000_000
    assert result["db"].id == "374c2feb6155"
    assert result["db"].created == datetime(2026, 12, 21, 3, 4, 4, 764733, tzinfo=UTC)
    assert result["server"].size == 1000  # casou "rich-server" com "rich-server:latest"
    assert result["x"].size is None


def test_human_size_and_age() -> None:
    assert human_size(None) == "—"
    assert human_size(512) == "512 B"
    assert human_size(1_200_000_000) == "1,2 GB"
    assert human_size(41_000_000) == "41 MB"
    now = datetime(2026, 12, 21, tzinfo=UTC)
    assert human_age(None) == "—"
    assert human_age(now - timedelta(minutes=5), now) == "5 min"
    assert human_age(now - timedelta(hours=3), now) == "3 h"
    assert human_age(now - timedelta(days=1), now) == "1 dia"
    assert human_age(now - timedelta(days=20), now) == "2 sem"
    assert human_age(now - timedelta(days=70), now) == "2 meses"


def test_files_of(tmp_path: Path) -> None:
    (tmp_path / "compose.yaml").write_text("services: {}\n")
    (tmp_path / "compose.override.yml").write_text("services: {}\n")
    (tmp_path / ".env").write_text("A=1\n")
    system = System("s", tmp_path, env=(EnvOverride("X", "1"),))
    override = override_path(system)
    override.parent.mkdir(parents=True)
    override.write_text("{}")
    files = [(f.path, f.origin) for f in files_of(ComposeProject(system, FakeRunner()))]
    assert files == [
        ("compose.yaml", "projeto"),
        ("compose.override.yml", "automático"),
        (str(override), "stackctl"),
        (".env", "variáveis"),
    ]


# ---- painel de detalhes (Enter) -------------------------------------------

from stackctl.details import (  # noqa: E402
    FileInfo,
    NetworkInfo,
    VolumeInfo,
    describe_file,
    describe_image,
    describe_network,
    describe_volume,
    inspect_one,
)


def test_mounts_collected_per_service() -> None:
    cfg = {
        "name": "p",
        "services": {
            "a": {
                "volumes": [{"type": "volume", "source": "v", "target": "/x", "read_only": True}]
            },
            "b": {"volumes": [{"type": "volume", "source": "v", "target": "/y"}]},
        },
        "volumes": {"v": {}},
    }
    (vol,) = from_config(cfg, Path("/p")).volumes
    assert vol.services == ("a", "b")
    assert vol.mounts == (("a", "/x", True), ("b", "/y", False))


def test_describe_volume_created_and_missing() -> None:
    vol = VolumeInfo("pgdata", "volume", ("db",), name="xpto_pgdata",
                     mounts=(("db", "/var/lib/data", True),))  # fmt: skip
    info = {"Driver": "local", "Mountpoint": "/var/lib/docker/volumes/xpto_pgdata/_data",
            "CreatedAt": "2026-12-21T18:23:00-03:00"}  # fmt: skip
    rows = dict(describe_volume(vol, info, "1.2GB"))
    assert rows["Nome no Docker"] == "xpto_pgdata"
    assert rows["No host"].endswith("/_data")
    assert rows["Tamanho"] == "1.2GB"
    assert rows["Montado em"] == "db → /var/lib/data (somente leitura)"
    assert "ainda não criado" in dict(describe_volume(vol, {}, None))["Estado"]


def test_describe_bind(tmp_path: Path) -> None:
    vol = VolumeInfo("./src", "bind", ("server",), source=str(tmp_path),
                     mounts=(("server", "/app", False),))  # fmt: skip
    rows = dict(describe_volume(vol, {}, None))
    assert rows["No host"] == str(tmp_path) and rows["Existe"] == "sim"
    missing = VolumeInfo("./x", "bind", ("s",), source=str(tmp_path / "x"))
    assert dict(describe_volume(missing, {}, None))["Existe"].startswith("não")


def test_describe_network() -> None:
    net = NetworkInfo("shared", "dev-shared", True, "bridge", ("server",))
    info = {"Driver": "bridge", "IPAM": {"Config": [{"Subnet": "172.18.0.0/16",
            "Gateway": "172.18.0.1"}]}, "Containers": {"x": {"Name": "xpto-server-1"}}}  # fmt: skip
    rows = dict(describe_network(net, info))
    assert rows["Subnet"] == "172.18.0.0/16" and rows["Gateway"] == "172.18.0.1"
    assert rows["Conectados agora"] == "xpto-server-1"
    assert "ainda não criada" in dict(describe_network(net, {}))["Estado"]


def test_describe_image_built_and_missing() -> None:
    img = ImageInfo(
        "server", "xpto-server", True, size=1_100_000, id="0e4d",
        tags=("xpto-server:latest",), context="/p", dockerfile="Dockerfile",
    )  # fmt: skip
    rows = dict(describe_image(img))
    assert rows["Origem"] == "build local" and rows["Contexto"] == "/p"
    assert rows["Tamanho"] == "1,1 MB"
    missing = dict(describe_image(ImageInfo("db", "pg", False)))
    assert "não existe localmente" in missing["Estado"]


def test_describe_file(tmp_path: Path) -> None:
    (tmp_path / "compose.yaml").write_text("x")
    rows = dict(describe_file(FileInfo("compose.yaml", "projeto"), tmp_path))
    assert rows["Caminho"] == str(tmp_path / "compose.yaml")
    assert "Modificado em" in rows
    gone = dict(describe_file(FileInfo("nao.yml", "config"), tmp_path))
    assert gone["Existe"] == "não"


def test_inspect_one() -> None:
    ok = FakeRunner(lambda argv: Result(0, '[{"Name": "v"}]'))
    assert inspect_one(ok, "volume", "v") == {"Name": "v"}
    assert ok.calls[0].argv == ["docker", "volume", "inspect", "v"]
    assert inspect_one(FakeRunner(lambda argv: Result(1, "", "no such")), "volume", "v") == {}
