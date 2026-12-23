from __future__ import annotations

from pathlib import Path

import pytest

from stackctl.config import EnvOverride, load_config
from stackctl.configedit import set_env, toggle_env, unset_env
from stackctl.errors import ConfigError

ORIGINAL = """\
# meu config — comentários devem sobreviver
[[roots]]
path = "{root}"  # pasta dos sistemas

[systems.legacy]
path = "{legacy}"
"""


@pytest.fixture
def cfg(tree: Path) -> Path:
    path = tree / "config.toml"
    path.write_text(ORIGINAL.format(root=tree / "sistemas", legacy=tree / "avulso" / "legacy"))
    return path


def env_of(path: Path, system: str) -> tuple[EnvOverride, ...]:
    return load_config(path).get(system).env


def test_set_creates_tables_and_keeps_comments(cfg: Path) -> None:
    set_env(cfg, "xpto", "XXP_SYSTEM", "http://host.docker.internal:8088")
    text = cfg.read_text()
    assert "# meu config — comentários devem sobreviver" in text
    assert "# pasta dos sistemas" in text
    assert '[systems.xpto.env]\nXXP_SYSTEM = "http://host.docker.internal:8088"' in text
    assert "[systems.xpto]\n" not in text  # tabela intermediária implícita
    assert env_of(cfg, "xpto") == (EnvOverride("XXP_SYSTEM", "http://host.docker.internal:8088"),)


def test_set_on_existing_system_table(cfg: Path) -> None:
    set_env(cfg, "legacy", "A", "1", services=["api"])
    assert env_of(cfg, "legacy") == (EnvOverride("A", "1", True, ("api",)),)
    assert load_config(cfg).get("legacy").path.name == "legacy"


def test_set_keeps_services_when_not_given(cfg: Path) -> None:
    set_env(cfg, "xpto", "A", "1", services=["server"])
    set_env(cfg, "xpto", "A", "2")
    assert env_of(cfg, "xpto") == (EnvOverride("A", "2", True, ("server",)),)


def test_toggle_and_simplest_form(cfg: Path) -> None:
    set_env(cfg, "xpto", "A", "1")
    toggle_env(cfg, "xpto", "A", False)
    assert 'A = {value = "1", enabled = false}' in cfg.read_text()
    toggle_env(cfg, "xpto", "A", True)
    assert 'A = "1"' in cfg.read_text()


def test_unset_removes_empty_tables(cfg: Path) -> None:
    set_env(cfg, "xpto", "A", "1")
    unset_env(cfg, "xpto", "A")
    assert "systems.xpto" not in cfg.read_text()
    assert "[systems.legacy]" in cfg.read_text()


def test_errors(cfg: Path) -> None:
    with pytest.raises(ConfigError, match="não tem sobrescrita"):
        unset_env(cfg, "xpto", "A")
    set_env(cfg, "xpto", "A", "1")
    with pytest.raises(ConfigError, match="não tem sobrescrita para B"):
        toggle_env(cfg, "xpto", "B", True)
    with pytest.raises(ConfigError, match="inválido"):
        set_env(cfg, "xpto", "1X", "v")


def test_write_false_does_not_touch_file(cfg: Path) -> None:
    before = cfg.read_text()
    text = set_env(cfg, "xpto", "A", "1", write=False)
    assert "[systems.xpto.env]" in text
    assert cfg.read_text() == before
