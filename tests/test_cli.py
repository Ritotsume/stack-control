from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from stackctl import cli
from stackctl.runner import Result
from stackctl.status import _SEP
from tests.conftest import FakeRunner


@pytest.fixture
def env(tree: Path, monkeypatch: pytest.MonkeyPatch):
    cfg = tree / "config.toml"
    cfg.write_text(
        f'[[roots]]\npath = "{tree / "sistemas"}"\n\n'
        f'[systems.legacy]\npath = "{tree / "avulso" / "legacy"}"\n'
    )
    monkeypatch.setenv("STACKCTL_CONFIG", str(cfg))
    fake = FakeRunner()
    monkeypatch.setattr(cli, "SubprocessRunner", lambda: fake)
    return tree, fake


def invoke(*args: str):
    return CliRunner().invoke(cli.app, list(args))


def test_up_runs_in_system_folder(env) -> None:
    tree, fake = env
    result = invoke("up", "xpto", "server", "db")
    assert result.exit_code == 0, result.output
    assert fake.calls[0].argv == ["docker", "compose", "up", "-d", "server", "db"]
    assert fake.calls[0].cwd == (tree / "sistemas" / "xpto").resolve()


def test_exit_code_propagates(env) -> None:
    _, fake = env
    fake.responder = lambda argv: Result(3)
    assert invoke("restart", "xpto").exit_code == 3


def test_unknown_system_is_error(env) -> None:
    result = invoke("stop", "nope")
    assert result.exit_code != 0
    assert isinstance(result.exception, cli.StackctlError)


def test_dry_run_does_not_execute_actions(env, capsys) -> None:
    _, fake = env
    result = invoke("--dry-run", "down", "xxp")
    assert result.exit_code == 0
    assert fake.calls == []  # nada executado
    assert "docker compose down" in result.output


def test_compose_passthrough(env) -> None:
    _, fake = env
    result = invoke("compose", "xpto", "exec", "server", "bash", "-lc", "ls")
    assert result.exit_code == 0, result.output
    assert fake.calls[0].argv[2:] == ["exec", "server", "bash", "-lc", "ls"]


def test_cmd_prints_equivalent(env) -> None:
    tree, _ = env
    result = invoke("cmd", "xpto", "up", "-d", "server")
    assert result.exit_code == 0, result.output
    assert "docker compose up -d server" in result.output
    assert str((tree / "sistemas" / "xpto").resolve()) in result.output


def test_list_shows_partial(env) -> None:
    tree, fake = env
    xxp = str((tree / "sistemas" / "xxp").resolve())

    def respond(argv: list[str]) -> Result:
        if argv[:2] == ["docker", "ps"]:
            return Result(0, _SEP.join(["xxp-server-1", "running", "xxp", xxp, "server", "h1"]))
        if "--hash" in argv:
            return Result(0, "db h0\nserver h1\n")
        return Result(0)

    fake.responder = respond
    result = invoke("list")
    assert result.exit_code == 0, result.output
    lines = {ln.split()[0]: ln for ln in result.output.splitlines() if ln.strip()}
    assert "parcial" in lines["xxp"] and "1/2" in lines["xxp"]
    assert "sem containers" in lines["xpto"]
    assert "legacy" in lines


def test_config_init_and_no_overwrite(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "cfg" / "config.toml"
    monkeypatch.setenv("STACKCTL_CONFIG", str(target))
    assert invoke("config", "init").exit_code == 0
    assert "[[roots]]" in target.read_text()
    result = invoke("config", "init")
    assert isinstance(result.exception, cli.StackctlError)
    assert invoke("config", "init", "--force").exit_code == 0


def test_config_show(env) -> None:
    result = invoke("config", "show")
    assert result.exit_code == 0, result.output
    assert "xpto" in result.output and "legacy" in result.output


# ---- env ------------------------------------------------------------------


def _services_responder(argv: list[str]) -> Result:
    if "--services" in argv:
        return Result(0, "db\nserver\n")
    return Result(0)


def test_env_set_show_and_apply(env) -> None:
    _, fake = env
    fake.responder = _services_responder
    result = invoke("env", "set", "xpto", "XXP_SYSTEM=http://h:8088", "-s", "server", "--apply")
    assert result.exit_code == 0, result.output
    assert "XXP_SYSTEM definida" in result.output
    up = fake.calls[-1].argv
    assert up[-2:] == ["up", "-d"] and up.count("-f") == 2  # compose.yaml + override

    shown = invoke("env", "show", "xpto")
    assert "XXP_SYSTEM" in shown.output and "server" in shown.output


def test_env_set_rejects_unknown_service(env) -> None:
    _, fake = env
    fake.responder = _services_responder
    result = invoke("env", "set", "xpto", "A=1", "-s", "srv")
    assert isinstance(result.exception, cli.StackctlError)
    assert "srv" in str(result.exception)


def test_env_set_needs_assignment(env) -> None:
    result = invoke("env", "set", "xpto", "SEM_IGUAL")
    assert "VAR=valor" in str(result.exception)


def test_env_dry_run_does_not_write(env) -> None:
    tree, fake = env
    before = (tree / "config.toml").read_text()
    result = invoke("-n", "env", "set", "xpto", "A=1", "--apply")
    assert result.exit_code == 0, result.output
    assert "(dry-run)" in result.output
    assert (tree / "config.toml").read_text() == before
    assert fake.calls == []


def test_env_disable_then_unset(env) -> None:
    tree, fake = env
    fake.responder = _services_responder
    invoke("env", "set", "xpto", "A=1")
    assert invoke("env", "disable", "xpto", "A").exit_code == 0
    assert "enabled = false" in (tree / "config.toml").read_text()
    assert invoke("env", "unset", "xpto", "A").exit_code == 0
    assert "systems.xpto" not in (tree / "config.toml").read_text()
