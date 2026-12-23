from __future__ import annotations

import json
from pathlib import Path

import pytest

from stackctl.compose import ComposeProject
from stackctl.config import EnvOverride, System, parse_config
from stackctl.dotenv import read_dotenv
from stackctl.errors import ConfigError, StackctlError
from stackctl.overrides import (
    HOST_GATEWAY_ENTRY,
    base_compose_files,
    build_override,
    override_path,
    write_override,
)
from stackctl.runner import Result
from tests.conftest import FakeRunner

# ---- config ---------------------------------------------------------------


def test_parse_env_short_and_full_forms(tmp_path: Path) -> None:
    cfg = parse_config(
        {
            "systems": {
                "xpto": {
                    "path": str(tmp_path),
                    "host_gateway": ["server"],
                    "env": {
                        "A": "1",
                        "B": {"value": "2", "enabled": False, "services": ["db"]},
                    },
                }
            }
        }
    )
    xpto = cfg.get("xpto")
    assert xpto.env == (EnvOverride("A", "1"), EnvOverride("B", "2", False, ("db",)))
    assert xpto.active_env == (EnvOverride("A", "1"),)
    assert xpto.host_gateway == ("server",)
    assert xpto.has_overrides


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"1A": "x"}, "nome de variável inválido"),
        ({"A": 1}, "string ou"),
        ({"A": {"enabled": True}}, "value deve ser"),
        ({"A": {"value": "x", "enabled": "sim"}}, "enabled deve ser"),
        ({"A": {"value": "x", "services": "db"}}, "services deve ser"),
        ({"A": {"value": "x", "valor": "y"}}, "desconhecida"),
    ],
)
def test_parse_env_errors(tmp_path: Path, env: dict, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_config({"systems": {"x": {"path": str(tmp_path), "env": env}}})


def test_host_gateway_type_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="host_gateway"):
        parse_config({"systems": {"x": {"path": str(tmp_path), "host_gateway": "sim"}}})


# ---- arquivos base ----------------------------------------------------------


def _sys(path: Path, **kw) -> System:
    return System("s", path, **kw)


def test_base_files_default_with_auto_override(tmp_path: Path) -> None:
    for f in ("compose.yaml", "compose.override.yaml", "compose.override.yml"):
        (tmp_path / f).write_text("services: {}\n")
    # Compose prefere compose.override.yml a compose.override.yaml (medido).
    assert base_compose_files(_sys(tmp_path), {}) == ["compose.yaml", "compose.override.yml"]


def test_base_files_docker_compose_yml_beats_yaml(tmp_path: Path) -> None:
    for f in ("docker-compose.yaml", "docker-compose.yml"):
        (tmp_path / f).write_text("services: {}\n")
    assert base_compose_files(_sys(tmp_path), {}) == ["docker-compose.yml"]


def test_base_files_compose_file_from_dotenv(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text('COMPOSE_FILE="base.yml:extra.yml"\n')
    assert base_compose_files(_sys(tmp_path), {}) == ["base.yml", "extra.yml"]


def test_base_files_environment_beats_dotenv_and_custom_separator(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("COMPOSE_FILE=dotenv.yml\n")
    env = {"COMPOSE_FILE": "a.yml;b.yml", "COMPOSE_PATH_SEPARATOR": ";"}
    assert base_compose_files(_sys(tmp_path), env) == ["a.yml", "b.yml"]


def test_base_files_config_wins(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("COMPOSE_FILE=dotenv.yml\n")
    system = _sys(tmp_path, compose_files=("cfg.yml",))
    assert base_compose_files(system, {}) == ["cfg.yml"]


def test_base_files_missing(tmp_path: Path) -> None:
    with pytest.raises(StackctlError, match="Nenhum arquivo compose"):
        base_compose_files(_sys(tmp_path), {})


def test_folder_with_only_compose_file_in_dotenv_is_discovered(tmp_path: Path) -> None:
    proj = tmp_path / "root" / "multi"
    proj.mkdir(parents=True)
    (proj / ".env").write_text("COMPOSE_FILE=base.yml\n")
    cfg = parse_config({"roots": [{"path": str(tmp_path / "root")}]})
    assert list(cfg.systems()) == ["multi"]


def test_read_dotenv(tmp_path: Path) -> None:
    f = tmp_path / ".env"
    f.write_text(
        "# comentário\n\nexport A=1\nB='com espaço'\nC=\"x#y\"\nD=valor # nota\nSEMIGUAL\n"
    )
    assert read_dotenv(f) == {"A": "1", "B": "com espaço", "C": "x#y", "D": "valor"}
    assert read_dotenv(tmp_path / "nao-existe") == {}


# ---- conteúdo do override -------------------------------------------------


def test_build_override_targets_and_escapes_dollar(tmp_path: Path) -> None:
    system = _sys(
        tmp_path,
        env=(
            EnvOverride("ALL", "x"),
            EnvOverride("ONLY", "a$b", services=("server",)),
            EnvOverride("OFF", "no", enabled=False),
        ),
        host_gateway=("server",),
    )
    content = build_override(system, ["db", "server"])
    assert content == {
        "services": {
            "db": {"environment": {"ALL": "x"}},
            "server": {
                "environment": {"ALL": "x", "ONLY": "a$$b"},
                "extra_hosts": [HOST_GATEWAY_ENTRY],
            },
        }
    }


def test_build_override_host_gateway_true_means_all(tmp_path: Path) -> None:
    content = build_override(_sys(tmp_path, host_gateway=True), ["a", "b"])
    assert set(content["services"]) == {"a", "b"}


def test_build_override_nothing_active(tmp_path: Path) -> None:
    system = _sys(tmp_path, env=(EnvOverride("X", "1", enabled=False),))
    assert build_override(system, ["a"]) is None


def test_build_override_unknown_service(tmp_path: Path) -> None:
    system = _sys(tmp_path, env=(EnvOverride("X", "1", services=("srv",)),))
    with pytest.raises(StackctlError, match="srv"):
        build_override(system, ["server"])


def test_write_override_creates_and_cleans(tmp_path: Path) -> None:
    system = _sys(tmp_path)
    path = write_override(system, {"services": {"a": {"environment": {"X": "1"}}}})
    assert path == override_path(system)
    assert json.loads(path.read_text())["services"]["a"]["environment"]["X"] == "1"
    assert write_override(system, None) is None
    assert not path.exists()
    assert not path.parent.exists()  # pasta vazia também sai


# ---- integração com o ComposeProject --------------------------------------


def _responder(services: str = "db\nserver\n", hashes: str = "", ps: str = ""):
    def respond(argv: list[str]) -> Result:
        if "--services" in argv:
            return Result(0, services)
        if "--hash" in argv:
            return Result(0, hashes)
        if "ps" in argv:
            return Result(0, ps)
        return Result(0)

    return respond


def test_plain_system_keeps_manual_command_and_removes_stale_override(tmp_path: Path) -> None:
    (tmp_path / "compose.yaml").write_text("services: {}\n")
    system = _sys(tmp_path)
    stale = override_path(system)
    stale.parent.mkdir(parents=True)
    stale.write_text("{}")
    runner = FakeRunner(_responder())
    ComposeProject(system, runner).up()
    assert runner.calls[-1].argv == ["docker", "compose", "up", "-d"]
    assert not stale.exists()


def test_override_appended_after_project_files(tmp_path: Path) -> None:
    (tmp_path / "compose.yaml").write_text("services: {}\n")
    (tmp_path / "compose.override.yml").write_text("services: {}\n")
    system = _sys(tmp_path, env=(EnvOverride("X", "1"),), project_name="p")
    runner = FakeRunner(_responder())
    proj = ComposeProject(system, runner)
    proj.up(["server"])
    proj.restart()

    # serviços consultados uma vez só, sem o override
    assert [c.argv for c in runner.calls if "--services" in c.argv] == [
        ["docker", "compose", "-p", "p", "config", "--services"]
    ]
    up = runner.calls[1].argv
    assert up == [
        "docker", "compose",
        "-f", "compose.yaml", "-f", "compose.override.yml",
        "-f", str(override_path(system)),
        "-p", "p", "up", "-d", "server",
    ]  # fmt: skip
    assert override_path(system).is_file()


def test_ps_marks_out_of_sync_services(tmp_path: Path) -> None:
    ps = "\n".join(
        json.dumps({"Service": svc, "Name": f"{svc}-1", "State": "running", "Labels": labels})
        for svc, labels in [
            ("server", "a=b,com.docker.compose.config-hash=old,c=d"),
            ("db", "com.docker.compose.config-hash=hdb,x.config_files=/a,/b"),
        ]
    )
    runner = FakeRunner(_responder(hashes="db hdb\nserver hnew\n", ps=ps))
    states = {s.service: s for s in ComposeProject(_sys(tmp_path), runner).ps()}
    assert states["server"].in_sync is False
    assert states["db"].in_sync is True
