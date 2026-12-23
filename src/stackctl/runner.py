"""Execução de comandos externos, isolada para facilitar testes e --dry-run."""

from __future__ import annotations

import shlex
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from stackctl.errors import StackctlError


@dataclass(frozen=True)
class Result:
    returncode: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class Runner(Protocol):
    def run(self, argv: Sequence[str], *, cwd: Path | None = None, capture: bool = False) -> Result:
        """Executa argv. Com capture=False a saída vai direto para o terminal."""
        ...


def format_command(argv: Sequence[str], cwd: Path | None = None) -> str:
    cmd = shlex.join(argv)
    return f"cd {shlex.quote(str(cwd))} && {cmd}" if cwd else cmd


class SubprocessRunner:
    def run(self, argv: Sequence[str], *, cwd: Path | None = None, capture: bool = False) -> Result:
        if shutil.which(argv[0]) is None:
            raise StackctlError(f"Comando '{argv[0]}' não encontrado no PATH.")
        try:
            proc = subprocess.run(
                list(argv),
                cwd=cwd,
                capture_output=capture,
                text=True,
                check=False,
            )
        except KeyboardInterrupt:
            # Ctrl+C em 'logs -f' é a forma normal de sair.
            return Result(130)
        return Result(proc.returncode, proc.stdout or "", proc.stderr or "")


@dataclass
class DryRunRunner:
    """Mostra os comandos de ação em vez de executá-los.

    Consultas (capture=True) continuam sendo executadas de verdade pelo
    runner interno, para que 'status' e afins funcionem em --dry-run.
    """

    inner: Runner = field(default_factory=SubprocessRunner)
    printed: list[str] = field(default_factory=list)

    def run(self, argv: Sequence[str], *, cwd: Path | None = None, capture: bool = False) -> Result:
        if capture:
            return self.inner.run(argv, cwd=cwd, capture=True)
        line = format_command(argv, cwd)
        self.printed.append(line)
        print(line)
        return Result(0)


@dataclass
class CallbackRunner:
    """Executa ações entregando cada linha de saída a um callback.

    Usado pela TUI, onde não há terminal para herdar a saída. Consultas
    (capture=True) vão para o runner interno, como no DryRunRunner.
    """

    on_line: Callable[[str], None]
    inner: Runner = field(default_factory=SubprocessRunner)

    def run(self, argv: Sequence[str], *, cwd: Path | None = None, capture: bool = False) -> Result:
        if capture:
            return self.inner.run(argv, cwd=cwd, capture=True)
        if shutil.which(argv[0]) is None:
            raise StackctlError(f"Comando '{argv[0]}' não encontrado no PATH.")
        proc = subprocess.Popen(
            list(argv),
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            bufsize=1,
            errors="replace",
        )
        assert proc.stdout is not None
        for line in proc.stdout:
            self.on_line(line.rstrip("\n"))
        return Result(proc.wait())
