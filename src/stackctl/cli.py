"""Interface de linha de comando."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from stackctl import __version__
from stackctl.compose import ComposeProject, ServiceState
from stackctl.config import EXAMPLE_CONFIG, Config, System, load_config
from stackctl.configedit import set_env, toggle_env, unset_env
from stackctl.dotenv import read_dotenv
from stackctl.errors import StackctlError
from stackctl.overrides import override_path
from stackctl.paths import default_config_path
from stackctl.runner import DryRunRunner, Runner, SubprocessRunner
from stackctl.status import (
    Overall,
    SystemOverview,
    fill_expected,
    list_compose_containers,
    overview,
)

app = typer.Typer(
    name="stackctl",
    help="Gerencia stacks docker compose agrupadas por sistema.",
    no_args_is_help=True,
    rich_markup_mode="rich",
    context_settings={"help_option_names": ["-h", "--help"]},
)
config_app = typer.Typer(help="Arquivo de configuração.", no_args_is_help=True)
app.add_typer(config_app, name="config")
env_app = typer.Typer(
    help="Sobrescritas de variáveis de ambiente por sistema (sem editar o .env).",
    no_args_is_help=True,
)
app.add_typer(env_app, name="env")

console = Console()
err_console = Console(stderr=True)


# ---- contexto -------------------------------------------------------------


@dataclass
class AppContext:
    config_path: Path
    runner: Runner
    _config: Config | None = field(default=None, repr=False)

    @property
    def config(self) -> Config:
        if self._config is None:
            self._config = load_config(self.config_path)
        return self._config

    def reload(self) -> None:
        self._config = None

    def project(self, name: str) -> ComposeProject:
        return ComposeProject(self.config.get(name), self.runner)


def _ctx(ctx: typer.Context) -> AppContext:
    return ctx.ensure_object(AppContext)


def complete_system(incomplete: str) -> list[str]:
    try:
        names = load_config(default_config_path()).systems()
    except StackctlError:
        return []
    return [n for n in names if n.startswith(incomplete)]


SystemArg = Annotated[
    str, typer.Argument(help="Nome do sistema.", autocompletion=complete_system, show_default=False)
]
ServicesArg = Annotated[
    list[str] | None,
    typer.Argument(help="Serviços (opcional; padrão: todos).", show_default=False),
]


def _version(value: bool) -> None:
    if value:
        console.print(f"stackctl {__version__}")
        raise typer.Exit()


@app.callback()
def root(
    ctx: typer.Context,
    config: Annotated[
        Path | None,
        typer.Option(
            "--config",
            "-c",
            help="Arquivo de configuração. Padrão: $STACKCTL_CONFIG ou "
            "~/.config/stackctl/config.toml.",
            show_default=False,
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", "-n", help="Mostra os comandos de ação sem executar."),
    ] = False,
    version: Annotated[
        bool | None,
        typer.Option("--version", "-V", callback=_version, is_eager=True, help="Mostra a versão."),
    ] = None,
) -> None:
    runner: Runner = DryRunRunner() if dry_run else SubprocessRunner()
    ctx.obj = AppContext(config_path=(config or default_config_path()).expanduser(), runner=runner)


def _finish(code: int) -> None:
    if code != 0:
        raise typer.Exit(code)


# ---- visão geral ----------------------------------------------------------

_OVERALL_STYLE = {
    Overall.RUNNING: "green",
    Overall.PARTIAL: "yellow",
    Overall.STOPPED: "red",
    Overall.ABSENT: "dim",
}


@app.command("list")
def list_cmd(ctx: typer.Context) -> None:
    """Lista os sistemas e o estado de cada um."""
    actx = _ctx(ctx)
    systems = actx.config.systems().values()
    rows = overview(systems, list_compose_containers(actx.runner))
    fill_expected(rows, actx.runner)

    # Colunas de dados nunca quebram; a pasta usa o espaço que sobrar.
    table = Table(box=None, pad_edge=False, header_style="bold", expand=True)
    table.add_column("SISTEMA", no_wrap=True)
    table.add_column("ESTADO", no_wrap=True)
    table.add_column("SERVIÇOS", justify="right", no_wrap=True)
    table.add_column("CONFIG", no_wrap=True)
    table.add_column("PASTA", style="dim", no_wrap=True, overflow="ellipsis", ratio=1)
    for row in rows:
        style = _OVERALL_STYLE[row.overall]
        count = f"{row.running}/{row.total}" if row.total else "-"
        table.add_row(
            escape(row.system.name),
            f"[{style}]{row.overall}[/]",
            count,
            _config_text(row),
            escape(_short(row.system.path)),
        )
    console.print(table)
    if any(row.pending for row in rows):
        console.print(
            "[yellow]⚠[/] config mudou desde que os containers foram criados; "
            "aplique com [bold]stackctl up <sistema>[/]."
        )


def _config_text(row: SystemOverview) -> str:
    marks = []
    if row.pending:
        marks.append(f"[yellow]⚠ pendente ({len(row.pending)})[/]")
    active = len(row.system.active_env)
    if active:
        marks.append(f"[cyan]env:{active}[/]")
    if row.system.host_gateway:
        marks.append("[cyan]gateway[/]")
    return " ".join(marks)


@app.command()
def status(ctx: typer.Context, system: SystemArg) -> None:
    """Mostra os serviços de um sistema, com estado e portas."""
    project = _ctx(ctx).project(system)
    states = project.ps()

    title = f"{escape(system)}  [dim]{escape(_short(project.system.path))}[/]"
    table = Table(title=title, title_justify="left", box=None, pad_edge=False, header_style="bold")
    table.add_column("SERVIÇO")
    table.add_column("ESTADO")
    table.add_column("SAÚDE")
    table.add_column("PORTAS")
    table.add_column("CONFIG")
    table.add_column("STATUS", style="dim")
    for st in states:
        sync = {True: "[green]ok[/]", False: "[yellow]⚠ pendente[/]"}.get(st.in_sync, "")
        table.add_row(
            escape(st.service),
            _state_text(st),
            escape(st.health),
            ", ".join(st.ports),
            sync,
            escape(st.status),
        )
    console.print(table)
    if any(st.in_sync is False for st in states):
        hint = f"stackctl up {escape(system)}"
        console.print(f"[yellow]⚠[/] config mudou; aplique com [bold]{hint}[/].")
    if project.system.has_overrides:
        console.print(f"[dim]sobrescritas ativas: stackctl env show {escape(system)}[/]")


def _state_text(st: ServiceState) -> str:
    color = {
        "running": "green",
        "exited": "red",
        "dead": "red",
        "restarting": "yellow",
        "paused": "yellow",
        "created": "yellow",
    }.get(st.state, "dim")
    return f"[{color}]{st.state}[/]"


# ---- ações ----------------------------------------------------------------


@app.command()
def up(
    ctx: typer.Context,
    system: SystemArg,
    services: ServicesArg = None,
    build: Annotated[bool, typer.Option("--build", help="Reconstrói as imagens.")] = False,
) -> None:
    """Sobe o sistema (ou só os serviços dados). Também aplica mudanças no compose/.env."""
    _finish(_ctx(ctx).project(system).up(services or [], build=build).returncode)


@app.command()
def stop(ctx: typer.Context, system: SystemArg, services: ServicesArg = None) -> None:
    """Para os containers, sem removê-los."""
    _finish(_ctx(ctx).project(system).stop(services or []).returncode)


@app.command()
def start(ctx: typer.Context, system: SystemArg, services: ServicesArg = None) -> None:
    """Inicia containers já criados e parados."""
    _finish(_ctx(ctx).project(system).start(services or []).returncode)


@app.command()
def restart(ctx: typer.Context, system: SystemArg, services: ServicesArg = None) -> None:
    """Reinicia containers. Não aplica mudanças de config/variáveis: para isso use 'up'."""
    _finish(_ctx(ctx).project(system).restart(services or []).returncode)


@app.command()
def down(ctx: typer.Context, system: SystemArg) -> None:
    """Para e remove os containers e redes do sistema. Volumes são mantidos."""
    _finish(_ctx(ctx).project(system).down().returncode)


@app.command()
def logs(
    ctx: typer.Context,
    system: SystemArg,
    services: ServicesArg = None,
    follow: Annotated[bool, typer.Option("--follow", "-f", help="Acompanha a saída.")] = False,
    tail: Annotated[int, typer.Option("--tail", "-t", help="Linhas finais por serviço.")] = 100,
) -> None:
    """Mostra os logs do sistema ou de serviços específicos."""
    _finish(_ctx(ctx).project(system).logs(services or [], follow=follow, tail=tail).returncode)


@app.command(
    "compose",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def compose_cmd(
    ctx: typer.Context,
    system: SystemArg,
) -> None:
    """Repassa qualquer comando ao docker compose do sistema.

    Ex.: stackctl compose xpto exec server bash
    """
    if not ctx.args:
        raise StackctlError("Informe o comando do compose. Ex.: stackctl compose xpto ps")
    _finish(_ctx(ctx).project(system).raw(ctx.args).returncode)


@app.command("cmd", context_settings={"ignore_unknown_options": True})
def cmd_cmd(
    ctx: typer.Context,
    system: SystemArg,
    action: Annotated[list[str] | None, typer.Argument(help="Ação do compose.")] = None,
) -> None:
    """Mostra o comando docker compose equivalente, para rodar à mão.

    Ex.: stackctl cmd xpto up -d server
    """
    project = _ctx(ctx).project(system)
    console.print(project.describe(*(action or [])), soft_wrap=True, highlight=False)


@app.command()
def tui(ctx: typer.Context) -> None:
    """Abre a interface de terminal (TUI)."""
    actx = _ctx(ctx)
    if isinstance(actx.runner, DryRunRunner):
        raise StackctlError("--dry-run não se aplica à TUI.")
    actx.config.systems()  # valida antes de abrir a tela, com erro legível
    from stackctl.tui.app import run  # import tardio: Textual só quando usado

    run(actx.config_path)


# ---- env ------------------------------------------------------------------

ApplyOpt = Annotated[
    bool,
    typer.Option("--apply", "-a", help="Roda 'up' em seguida para recriar os containers afetados."),
]


@env_app.command("show")
def env_show(ctx: typer.Context, system: SystemArg) -> None:
    """Mostra as sobrescritas do sistema e o valor original no .env."""
    actx = _parent_ctx(ctx)
    sysm = actx.config.get(system)
    dotenv = read_dotenv(sysm.path / ".env")

    if not sysm.env and not sysm.host_gateway:
        console.print(f"{escape(system)} não tem sobrescritas.")
        console.print(f"[dim]Crie uma com: stackctl env set {escape(system)} VAR=valor[/]")
        return

    table = Table(box=None, pad_edge=False, header_style="bold")
    table.add_column("VARIÁVEL")
    table.add_column("VALOR")
    table.add_column("ATIVA")
    table.add_column("SERVIÇOS")
    table.add_column("NO .env", style="dim", overflow="fold")
    for var in sysm.env:
        table.add_row(
            escape(var.name),
            escape(var.value),
            "[green]sim[/]" if var.enabled else "[dim]não[/]",
            escape(", ".join(var.services)) or "[dim]todos[/]",
            escape(dotenv.get(var.name, "—")),
        )
    console.print(table)
    if sysm.host_gateway:
        where = "todos" if sysm.host_gateway is True else ", ".join(sysm.host_gateway)
        console.print(f"host_gateway: host.docker.internal → host ({escape(where)})")
    path = override_path(sysm)
    if path.is_file():
        console.print(f"[dim]override gerado: {escape(_short(path))}[/]")


@env_app.command("set")
def env_set(
    ctx: typer.Context,
    system: SystemArg,
    assignment: Annotated[str, typer.Argument(help="VAR=valor", show_default=False)],
    service: Annotated[
        list[str] | None,
        typer.Option(
            "--service",
            "-s",
            help="Aplica só a este serviço (repita para vários). Padrão: mantém o atual, "
            "ou todos se for nova.",
        ),
    ] = None,
    disabled: Annotated[bool, typer.Option("--disabled", help="Grava desligada.")] = False,
    apply: ApplyOpt = False,
) -> None:
    """Cria ou altera uma sobrescrita. Ex.: env set xpto XXP_SYSTEM=http://host.docker.internal:8088"""
    var, sep, value = assignment.partition("=")
    if not sep:
        raise StackctlError("Use o formato VAR=valor.")
    actx = _parent_ctx(ctx)
    sysm = actx.config.get(system)
    if service:
        known = ComposeProject(sysm, actx.runner).services()
        unknown = [s for s in service if s not in known]
        if unknown:
            raise StackctlError(
                f"Serviço(s) inexistente(s) em {system}: {', '.join(unknown)}. "
                f"Serviços: {', '.join(known)}"
            )
    _edit_and_report(
        ctx, system, f"{var} definida",
        lambda write: set_env(
            actx.config_path, system, var, value,
            services=service or None, enabled=not disabled, write=write,
        ),
        apply,
    )  # fmt: skip


@env_app.command("unset")
def env_unset(ctx: typer.Context, system: SystemArg, var: str, apply: ApplyOpt = False) -> None:
    """Remove uma sobrescrita; a variável volta a vir do .env/compose."""
    actx = _parent_ctx(ctx)
    actx.config.get(system)
    _edit_and_report(
        ctx, system, f"{var} removida",
        lambda write: unset_env(actx.config_path, system, var, write=write), apply,
    )  # fmt: skip


@env_app.command("enable")
def env_enable(ctx: typer.Context, system: SystemArg, var: str, apply: ApplyOpt = False) -> None:
    """Liga uma sobrescrita desligada."""
    actx = _parent_ctx(ctx)
    actx.config.get(system)
    _edit_and_report(
        ctx, system, f"{var} ligada",
        lambda write: toggle_env(actx.config_path, system, var, True, write=write), apply,
    )  # fmt: skip


@env_app.command("disable")
def env_disable(ctx: typer.Context, system: SystemArg, var: str, apply: ApplyOpt = False) -> None:
    """Desliga uma sobrescrita sem apagar o valor (volta a valer o .env)."""
    actx = _parent_ctx(ctx)
    actx.config.get(system)
    _edit_and_report(
        ctx, system, f"{var} desligada",
        lambda write: toggle_env(actx.config_path, system, var, False, write=write), apply,
    )  # fmt: skip


def _edit_and_report(
    ctx: typer.Context, system: str, done: str, edit: Callable[[bool], str], apply: bool
) -> None:
    actx = _parent_ctx(ctx)
    if isinstance(actx.runner, DryRunRunner):
        edit(False)  # valida sem gravar
        console.print(f"[dim](dry-run) {escape(done)} em {escape(str(actx.config_path))}[/]")
        if apply:
            console.print(f"[dim](dry-run) em seguida: stackctl up {escape(system)}[/]")
        return

    edit(True)
    console.print(f"{escape(done)} em {escape(system)}.")
    actx.reload()
    if apply:
        _finish(actx.project(system).up().returncode)
    else:
        console.print(f"[dim]Para aplicar: stackctl up {escape(system)}[/]")


# ---- config ---------------------------------------------------------------


@config_app.command("path")
def config_path(ctx: typer.Context) -> None:
    """Mostra o caminho do arquivo de configuração em uso."""
    console.print(str(_parent_ctx(ctx).config_path))


@config_app.command("init")
def config_init(
    ctx: typer.Context,
    force: Annotated[bool, typer.Option("--force", help="Sobrescreve se já existir.")] = False,
) -> None:
    """Cria um arquivo de configuração de exemplo."""
    path = _parent_ctx(ctx).config_path
    if path.exists() and not force:
        raise StackctlError(f"{path} já existe. Use --force para sobrescrever.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(EXAMPLE_CONFIG, encoding="utf-8")
    console.print(f"Criado: {escape(str(path))}\nEdite o 'path' da root e rode: stackctl list")


@config_app.command("show")
def config_show(ctx: typer.Context) -> None:
    """Valida a configuração e mostra os sistemas resolvidos."""
    cfg = _parent_ctx(ctx).config
    table = Table(box=None, pad_edge=False, header_style="bold")
    table.add_column("SISTEMA")
    table.add_column("ORIGEM", style="dim")
    table.add_column("PASTA", overflow="fold")
    table.add_column("EXTRAS", style="dim")
    for sysm in cfg.systems().values():
        table.add_row(
            escape(sysm.name), escape(sysm.origin), escape(_short(sysm.path)), escape(_extras(sysm))
        )
    console.print(f"[dim]{escape(str(cfg.source))}[/]")
    console.print(table)


def _parent_ctx(ctx: typer.Context) -> AppContext:
    parent = ctx.find_object(AppContext)
    if parent is None:  # pragma: no cover - callback raiz sempre roda
        raise StackctlError("Contexto não inicializado.")
    return parent


def _extras(sysm: System) -> str:
    parts = []
    if sysm.compose_files:
        parts.append("-f " + " -f ".join(sysm.compose_files))
    if sysm.project_name:
        parts.append(f"-p {sysm.project_name}")
    return " ".join(parts)


def _short(path: Path) -> str:
    home = str(Path.home())
    text = str(path)
    return "~" + text[len(home) :] if text.startswith(home + "/") else text


# ---- entrada --------------------------------------------------------------


def main() -> None:
    try:
        app()
    except StackctlError as exc:
        err_console.print(f"[red]erro:[/] {escape(str(exc))}", highlight=False)
        raise SystemExit(1) from None


if __name__ == "__main__":  # pragma: no cover
    main()
