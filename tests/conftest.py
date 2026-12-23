from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from stackctl.runner import Result


@dataclass
class Call:
    argv: list[str]
    cwd: Path | None
    capture: bool


@dataclass
class FakeRunner:
    """Registra as chamadas e responde consultas via `responder`."""

    responder: Callable[[list[str]], Result] = lambda argv: Result(0)
    calls: list[Call] = field(default_factory=list)

    def run(self, argv: Sequence[str], *, cwd: Path | None = None, capture: bool = False) -> Result:
        self.calls.append(Call(list(argv), cwd, capture))
        return self.responder(list(argv))


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Overrides gerados nos testes nunca vão para o ~/.local/state real."""
    state = tmp_path / "_state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.delenv("COMPOSE_FILE", raising=False)
    monkeypatch.delenv("COMPOSE_PATH_SEPARATOR", raising=False)
    return state


@pytest.fixture
def fake_runner() -> FakeRunner:
    return FakeRunner()


def make_system_dir(base: Path, name: str, compose_name: str = "compose.yaml") -> Path:
    path = base / name
    path.mkdir(parents=True)
    (path / compose_name).write_text("services: {}\n")
    return path


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """
    tmp/
      sistemas/xpto (compose.yaml)
      sistemas/xxp  (docker-compose.yml)
      sistemas/docs (sem compose -> ignorado)
      sistemas/.oculto (com compose, oculto -> ignorado)
      avulso/legacy (compose.yml)
    """
    root = tmp_path / "sistemas"
    make_system_dir(root, "xpto")
    make_system_dir(root, "xxp", "docker-compose.yml")
    (root / "docs").mkdir()
    (root / "docs" / "README.md").write_text("x")
    make_system_dir(root, ".oculto")
    make_system_dir(tmp_path / "avulso", "legacy", "compose.yml")
    return tmp_path
