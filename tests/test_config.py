from __future__ import annotations

from pathlib import Path

import pytest

from stackctl.config import load_config, parse_config
from stackctl.errors import ConfigError, SystemNotFoundError


def test_discovers_only_folders_with_compose(tree: Path) -> None:
    cfg = parse_config({"roots": [{"path": str(tree / "sistemas")}]})
    assert list(cfg.systems()) == ["xpto", "xxp"]


def test_ignore_list(tree: Path) -> None:
    cfg = parse_config({"roots": [{"path": str(tree / "sistemas"), "ignore": ["xxp"]}]})
    assert list(cfg.systems()) == ["xpto"]


def test_explicit_system_outside_root(tree: Path) -> None:
    cfg = parse_config(
        {
            "roots": [{"path": str(tree / "sistemas")}],
            "systems": {"legacy": {"path": str(tree / "avulso" / "legacy")}},
        }
    )
    systems = cfg.systems()
    assert list(systems) == ["legacy", "xpto", "xxp"]
    assert systems["legacy"].origin == "config"
    assert systems["xpto"].origin.startswith("root:")


def test_explicit_entry_complements_discovered(tree: Path) -> None:
    cfg = parse_config(
        {
            "roots": [{"path": str(tree / "sistemas")}],
            "systems": {"xpto": {"compose_files": ["a.yml", "b.yml"], "project_name": "p"}},
        }
    )
    xpto = cfg.get("xpto")
    assert xpto.path == (tree / "sistemas" / "xpto").resolve()
    assert xpto.compose_files == ("a.yml", "b.yml")
    assert xpto.project_name == "p"
    assert xpto.origin.startswith("root:")


def test_relative_paths_resolve_from_config_dir(tree: Path) -> None:
    cfg_file = tree / "config.toml"
    cfg_file.write_text('[[roots]]\npath = "sistemas"\n')
    cfg = load_config(cfg_file)
    assert cfg.roots[0].path == (tree / "sistemas").resolve()


def test_tilde_expansion(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tree))
    cfg = parse_config({"roots": [{"path": "~/sistemas"}]})
    assert cfg.roots[0].path == (tree / "sistemas").resolve()


def test_duplicate_names_across_roots(tmp_path: Path) -> None:
    for r in ("a", "b"):
        d = tmp_path / r / "xpto"
        d.mkdir(parents=True)
        (d / "compose.yaml").write_text("services: {}\n")
    cfg = parse_config({"roots": [{"path": str(tmp_path / "a")}, {"path": str(tmp_path / "b")}]})
    with pytest.raises(ConfigError, match="duas pastas"):
        cfg.systems()


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({}, "Nenhuma root"),
        ({"roots": [{"paht": "x"}]}, "desconhecida"),
        ({"roots": [{}]}, "precisa de 'path'"),
        ({"roots": {"path": "x"}}, "deve ser uma lista"),
        ({"roots": [{"path": "x", "ignore": "y"}]}, "ignore deve ser"),
        ({"systems": {"a": {"path": 1}}}, "string não vazia"),
        ({"systems": {"a": {"compose_files": "x"}}}, "compose_files"),
        ({"systems": {"a": {"project_name": ""}}}, "project_name"),
        ({"extra": 1, "roots": []}, "desconhecida"),
    ],
)
def test_validation_errors(data: dict, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        parse_config(data)


def test_system_without_path_and_not_discovered(tree: Path) -> None:
    cfg = parse_config({"systems": {"foo": {"compose_files": ["x.yml"]}}})
    with pytest.raises(ConfigError, match="não tem 'path'"):
        cfg.systems()


def test_missing_root_folder(tmp_path: Path) -> None:
    cfg = parse_config({"roots": [{"path": str(tmp_path / "nao-existe")}]})
    with pytest.raises(ConfigError, match="Root não existe"):
        cfg.systems()


def test_missing_config_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="config init"):
        load_config(tmp_path / "config.toml")


def test_invalid_toml(tmp_path: Path) -> None:
    f = tmp_path / "c.toml"
    f.write_text("[[roots]\n")
    with pytest.raises(ConfigError, match="TOML inválido"):
        load_config(f)


def test_unknown_system_lists_available(tree: Path) -> None:
    cfg = parse_config({"roots": [{"path": str(tree / "sistemas")}]})
    with pytest.raises(SystemNotFoundError, match="xpto, xxp"):
        cfg.get("nope")
