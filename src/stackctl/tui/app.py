"""TUI do stackctl.

Organização:
- O núcleo (config, compose, status, details) é síncrono e chama o Docker
  via subprocess; aqui ele roda em workers de thread e os resultados voltam
  para a interface com call_from_thread.
- A cada POLL_SECONDS: um `docker ps` (todos os sistemas) e um
  `docker compose ps` (sistema selecionado). Hashes esperados e lista de
  serviços ficam em cache por CACHE_SECONDS, ou até uma ação/edição
  invalidar, porque `docker compose config` é a chamada cara.
- Os logs são um `docker compose logs -f` assíncrono, reiniciado ao trocar
  de sistema ou de modo.
"""

from __future__ import annotations

import asyncio
import re
import time
import zlib
from collections.abc import Callable
from pathlib import Path

from rich.markup import escape
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import (
    DataTable,
    Footer,
    Header,
    Input,
    OptionList,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
)
from textual.widgets.option_list import Option

from stackctl.compose import ComposeProject, ServiceState
from stackctl.config import Config, System, load_config
from stackctl.configedit import set_env, toggle_env, unset_env
from stackctl.details import (
    Details,
    describe_file,
    describe_image,
    describe_network,
    describe_volume,
    files_of,
    from_config,
    human_age,
    human_size,
    inspect_images,
    inspect_one,
    volume_sizes,
)
from stackctl.dotenv import read_dotenv
from stackctl.errors import StackctlError
from stackctl.runner import CallbackRunner, Result, Runner, SubprocessRunner
from stackctl.status import Overall, SystemOverview, list_compose_containers, overview
from stackctl.tui.prefs import DEFAULT_THEME, load_prefs, save_prefs
from stackctl.tui.screens import ConfirmScreen, DetailScreen, EnvEdit, EnvEditScreen
from stackctl.tui.themes import CUSTOM_THEMES

POLL_SECONDS = 2.0
CACHE_SECONDS = 20.0
SIZES_SECONDS = 60.0
LOG_TAIL = 100
LOG_MAX_LINES = 2000
# Sequências ANSI (cores, "apagar linha" do progresso do compose) e \r.
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)|\x1b[@-_]|\r")
_LOG_PREFIX = re.compile(r"^(?P<svc>\S+?)(?:-\d+)?\s+\|\s?(?P<msg>.*)$")


class ServicesTable(DataTable):
    """Tabela de serviços; a linha destacada é o alvo de U/S/R."""


class EnvTable(DataTable):
    BINDINGS = [
        Binding("enter", "app.env_edit", "Editar", show=False),
        Binding("space", "app.env_toggle", "Liga/desliga", show=False),
        Binding("x", "app.env_remove", "Remover", show=False),
    ]


class StackctlApp(App[None]):
    TITLE = "stackctl"
    CSS_PATH = "app.tcss"

    BINDINGS = [
        Binding("u", "up", "Subir"),
        Binding("s", "stop", "Parar"),
        Binding("r", "restart", "Reiniciar"),
        Binding("d", "down", "Down"),
        Binding("b", "build", "Subir c/ build", show=False),
        Binding("U", "up_service", "Subir serviço", show=False),
        Binding("S", "stop_service", "Parar serviço", show=False),
        Binding("R", "restart_service", "Reiniciar serviço", show=False),
        Binding("l", "toggle_logs", "Logs"),
        Binding("n", "env_new", "Nova var"),
        Binding("e", "focus_env", "Env", show=False),
        Binding("c", "copy_command", "Copiar cmd"),
        Binding("slash", "filter", "Filtrar", key_display="/"),
        Binding("f5", "refresh", "Atualizar"),
        Binding("q", "quit", "Sair"),
    ]

    def __init__(
        self,
        config_path: Path,
        runner: Runner | None = None,
        action_runner: Callable[[Callable[[str], None]], Runner] | None = None,
        stream_logs: bool = True,
    ) -> None:
        super().__init__()
        self.config_path = config_path
        self.runner: Runner = runner or SubprocessRunner()
        # Ações transmitem a saída linha a linha; nos testes, injeta-se um falso.
        self._action_runner = action_runner or (
            lambda emit: CallbackRunner(emit, inner=self.runner)
        )
        self._stream_logs_enabled = stream_logs
        self.config: Config = load_config(config_path)
        self.systems: dict[str, System] = self.config.systems()
        self._config_mtime = self._mtime()
        self.prefs = load_prefs()

        self.selected: str | None = None
        self.filter_text = ""
        self.rows: dict[str, SystemOverview] = {}
        self.states: list[ServiceState] = []
        self.log_mode = "all"  # "all" ou "service"
        self.log_service: str | None = None

        # caches: sistema -> (instante, valor)
        self._expected: dict[str, tuple[float, dict[str, str] | None]] = {}
        self._services: dict[str, tuple[float, list[str]]] = {}
        self._sizes: tuple[float, dict[str, str]] = (0.0, {})
        self._details_for: str | None = None
        self._details: Details | None = None
        self._logs_alive = False

    # ---- layout -------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True, icon="≡")
        with Horizontal(id="body"):
            with Vertical(id="leftcol"):
                with Vertical(id="left") as left:
                    left.border_title = "Sistemas"
                    left.border_subtitle = "/ filtrar"
                    yield Input(placeholder="filtrar sistemas…", id="filter")
                    yield OptionList(id="systems")
                    yield Static(id="legend")
                with Vertical(id="details") as det:
                    det.border_title = "Detalhes"
                    with TabbedContent(id="tabs"):
                        with TabPane("Volumes", id="tab-volumes"):
                            yield DataTable(id="vol-table", cursor_type="row")
                            yield Static("", id="vol-hint", classes="tab-hint")
                        with TabPane("Redes", id="tab-networks"):
                            yield DataTable(id="net-table", cursor_type="row")
                            yield Static(
                                "externa = criada fora deste compose\nEnter: detalhes",
                                classes="tab-hint",
                            )
                        with TabPane("Imagens", id="tab-images"):
                            yield DataTable(id="img-table", cursor_type="row")
                            yield Static("⚒ build local · Enter: detalhes", classes="tab-hint")
                        with TabPane("Arquivos", id="tab-files"):
                            yield DataTable(id="file-table", cursor_type="row")
                            yield Static(
                                "na ordem passada ao compose (-f)\n"
                                "Enter: detalhes · c: copiar comando",
                                classes="tab-hint",
                            )
            with Vertical(id="right"):
                with Vertical(id="services", classes="panel") as svc:
                    svc.border_subtitle = "U S R: só o serviço destacado"
                    yield ServicesTable(id="svc-table", cursor_type="row")
                    yield Static("", id="svc-hint")
                with Vertical(id="env", classes="panel") as env:
                    env.border_title = "Sobrescritas"
                    yield EnvTable(id="env-table", cursor_type="row")
                    yield Static("", id="env-hint")
                with Vertical(id="logs", classes="panel"):
                    yield RichLog(id="log", markup=False, wrap=False, max_lines=LOG_MAX_LINES)
        yield Footer()

    def on_mount(self) -> None:
        for custom in CUSTOM_THEMES:
            self.register_theme(custom)
        theme = self.prefs.get("theme", DEFAULT_THEME)
        self.theme = theme if theme in self.available_themes else DEFAULT_THEME
        self.watch(self, "theme", self._on_theme_changed, init=False)

        self.query_one("#filter").display = False
        self._setup_tables()
        self._render_legend()
        self._rebuild_systems()

        last = self.prefs.get("system")
        names = self._visible_names()
        if names:
            self._select(last if last in names else names[0])
        self.set_interval(POLL_SECONDS, self.poll)
        self.poll()
        self.query_one("#systems").focus()

    def _setup_tables(self) -> None:
        self.query_one("#svc-table", DataTable).add_columns(
            "SERVIÇO", "ESTADO", "SAÚDE", "PORTAS", "CONFIG", "STATUS"
        )
        self.query_one("#env-table", DataTable).add_columns(
            "", "VARIÁVEL", "VALOR", "SERVIÇOS", "NO .env"
        )
        self.query_one("#vol-table", DataTable).add_columns("NOME", "TAM.", "USO")
        self.query_one("#net-table", DataTable).add_columns("REDE", "TIPO", "SERVIÇOS")
        self.query_one("#img-table", DataTable).add_columns("SERV.", "IMAGEM", "TAM.", "IDADE")
        self.query_one("#file-table", DataTable).add_columns("ARQUIVO", "ORIGEM")

    # ---- cores do tema -----------------------------------------------------

    def color(self, name: str) -> str:
        theme = self.current_theme
        value = getattr(theme, name, None)
        fallback = {"success": "green", "warning": "yellow", "error": "red", "accent": "cyan"}
        return value or theme.primary or fallback.get(name, "white")

    def _state_color(self, overall: Overall) -> str:
        return {
            Overall.RUNNING: self.color("success"),
            Overall.PARTIAL: self.color("warning"),
            Overall.STOPPED: self.color("error"),
        }.get(overall, "grey50")

    def _service_color(self, service: str) -> str:
        palette = [self.color(c) for c in ("secondary", "primary", "accent", "success", "warning")]
        return palette[zlib.crc32(service.encode()) % len(palette)]

    def _on_theme_changed(self, theme: str) -> None:
        save_prefs(theme=theme)
        self._render_legend()
        self._render_systems()
        self._render_services()
        self._render_env()

    def _render_legend(self) -> None:
        ok, warn, err = self.color("success"), self.color("warning"), self.color("error")
        self.query_one("#legend", Static).update(
            f"[{ok}]●[/] rodando  [{warn}]●[/] parcial  [{err}]●[/] parado\n"
            f"[grey50]●[/] sem containers  [{warn}]⚠[/] config pendente"
        )

    # ---- lista de sistemas ----------------------------------------------------

    def _visible_names(self) -> list[str]:
        needle = self.filter_text.lower()
        return [n for n in self.systems if needle in n.lower()]

    def _system_prompt(self, name: str) -> Text:
        row = self.rows.get(name)
        text = Text()
        if row is None:
            text.append("○ ", style="grey50")
            text.append(name, style="bold")
            return text
        text.append("● ", style=self._state_color(row.overall))
        text.append(f"{name:<12.12}", style="bold")
        count = f"{row.running}/{row.total}" if row.total else "-"
        text.append(f"{count:>5}  ", style="dim")
        text.append("⚠" if row.pending else " ", style=f"{self.color('warning')} bold")
        system = row.system
        marks = []
        if system.active_env:
            marks.append(f"env:{len(system.active_env)}")
        if system.host_gateway:
            marks.append("gw")
        if marks:
            text.append(" " + " ".join(marks), style=self.color("secondary"))
        return text

    def _rebuild_systems(self) -> None:
        options = self.query_one("#systems", OptionList)
        names = self._visible_names()
        options.clear_options()
        options.add_options([Option(self._system_prompt(n), id=n) for n in names])
        if self.selected in names:
            options.highlighted = names.index(self.selected)
        elif names:
            options.highlighted = 0

    def _render_systems(self) -> None:
        options = self.query_one("#systems", OptionList)
        names = self._visible_names()
        current = [options.get_option_at_index(i).id for i in range(options.option_count)]
        if current != names:
            self._rebuild_systems()
            return
        for name in names:
            options.replace_option_prompt(name, self._system_prompt(name))

    @on(OptionList.OptionHighlighted, "#systems")
    def _on_system_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option.id and event.option.id != self.selected:
            self._select(event.option.id)

    def _select(self, name: str) -> None:
        self.selected = name
        self.states = []
        self.log_service = None
        save_prefs(system=name)
        system = self.systems[name]
        self.query_one("#services").border_title = f"{name} · {_short(system.path)}"
        self.query_one("#details").border_title = f"Detalhes · {name}"
        self._render_services()
        self._render_env()
        self._clear_details()
        self.load_details()
        self.start_logs()
        self.poll()

    # ---- atualização periódica --------------------------------------------

    def _mtime(self) -> float:
        try:
            return self.config_path.stat().st_mtime
        except OSError:
            return 0.0

    def reload_config(self) -> None:
        try:
            config = load_config(self.config_path)
            systems = config.systems()
        except StackctlError as exc:
            self.notify(str(exc), title="config.toml inválido", severity="error", timeout=8)
            return
        self.config, self.systems = config, systems
        self._config_mtime = self._mtime()
        self.invalidate()
        if self.selected not in self.systems:
            names = self._visible_names()
            self.selected = None
            if names:
                self._select(names[0])
        self._rebuild_systems()
        self._render_env()

    def invalidate(self, system: str | None = None) -> None:
        """Descarta caches de config; a próxima atualização recalcula."""
        if system is None:
            self._expected.clear()
            self._services.clear()
        else:
            self._expected.pop(system, None)
            self._services.pop(system, None)
        self._details_for = None

    @work(thread=True, exclusive=True, group="poll")
    def poll(self) -> None:
        if self._mtime() != self._config_mtime:
            self.call_from_thread(self.reload_config)
            return
        try:
            containers = list_compose_containers(self.runner)
        except StackctlError as exc:
            self.call_from_thread(self._poll_failed, str(exc))
            return

        rows = overview(self.systems.values(), containers)
        now = time.monotonic()
        for row in rows:
            if not row.containers:
                continue
            name = row.system.name
            cached = self._expected.get(name)
            if cached is None or now - cached[0] > CACHE_SECONDS:
                try:
                    value = ComposeProject(row.system, self.runner).expected_hashes()
                except StackctlError:
                    value = None
                cached = (now, value)
                self._expected[name] = cached
            row.expected = cached[1]

        states: list[ServiceState] | None = None
        error = None
        selected = self.selected
        if selected and selected in self.systems:
            project = ComposeProject(self.systems[selected], self.runner)
            try:
                svc_cache = self._services.get(selected)
                if svc_cache is None or now - svc_cache[0] > CACHE_SECONDS:
                    svc_cache = (now, project.services())
                    self._services[selected] = svc_cache
                expected = self._expected.get(selected, (0, None))[1]
                has_containers = any(r.containers for r in rows if r.system.name == selected)
                if has_containers and expected is None:
                    expected = project.expected_hashes()
                states = project.ps(defined=svc_cache[1], expected=expected or {})
            except StackctlError as exc:
                error = str(exc)
        self.call_from_thread(self._apply_poll, rows, selected, states, error)

    def _poll_failed(self, message: str) -> None:
        self.sub_title = "Docker indisponível"
        self.query_one("#svc-hint", Static).update(f"[red]{escape(message)}[/]")

    def _apply_poll(
        self,
        rows: list[SystemOverview],
        selected: str | None,
        states: list[ServiceState] | None,
        error: str | None,
    ) -> None:
        self.rows = {r.system.name: r for r in rows}
        running = sum(1 for r in rows if r.overall in (Overall.RUNNING, Overall.PARTIAL))
        pending = sum(1 for r in rows if r.pending)
        sub = f"{len(rows)} sistemas · {running} com containers rodando"
        if pending:
            sub += f" · {pending} com config pendente"
        self.sub_title = sub
        self._render_systems()

        if selected != self.selected:
            return  # seleção mudou durante a consulta
        if error:
            self.states = []
            self._render_services(error=error)
            return
        if states is not None:
            self.states = states
            self._render_services()

        row = self.rows.get(selected or "")
        has_running = bool(row and row.running)
        if has_running and not self._logs_alive:
            self.start_logs()

    # ---- painel de serviços ----------------------------------------------

    def _render_services(self, error: str | None = None) -> None:
        table = self.query_one("#svc-table", DataTable)
        hint = self.query_one("#svc-hint", Static)
        panel = self.query_one("#services")
        cursor = table.cursor_row
        table.clear()
        ok, warn, err = self.color("success"), self.color("warning"), self.color("error")
        state_colors = {"running": ok, "exited": err, "dead": err, "restarting": warn,
                        "paused": warn, "created": warn}  # fmt: skip

        for st in self.states:
            sync = {True: Text("ok", style=ok), False: Text("⚠ pendente", style=f"{warn} bold")}
            health_color = {"healthy": ok, "unhealthy": err, "starting": warn}.get(st.health, "")
            table.add_row(
                Text(st.service, style="bold"),
                Text(st.state, style=state_colors.get(st.state, "dim")),
                Text(st.health, style=health_color),
                ", ".join(st.ports),
                sync.get(st.in_sync, Text("")),
                Text(st.status, style="dim"),
                key=st.service,
            )
        if self.states:
            table.move_cursor(row=min(cursor, len(self.states) - 1), animate=False)

        row = self.rows.get(self.selected or "")
        panel.border_subtitle = (
            f"{row.running}/{row.total} rodando · U S R: só o serviço destacado"
            if row and row.total
            else "U S R: só o serviço destacado"
        )
        stale = [st.service for st in self.states if st.in_sync is False]
        if error:
            hint.update(f"[{err}]{escape(error)}[/]")
        elif stale:
            hint.update(
                f"[{warn}]⚠ {escape(', '.join(stale))} com config antiga: "
                f"Subir (u) recria só o que mudou[/]"
            )
        elif self.states and not any(st.container for st in self.states):
            hint.update("[dim]Nenhum container criado. u: subir o sistema[/]")
        else:
            hint.update("")

    def _highlighted_service(self) -> str | None:
        table = self.query_one("#svc-table", DataTable)
        if not self.states or table.cursor_row < 0:
            return None
        return self.states[min(table.cursor_row, len(self.states) - 1)].service

    @on(DataTable.RowHighlighted, "#svc-table")
    def _on_service_highlighted(self, _: DataTable.RowHighlighted) -> None:
        if self.log_mode == "service":
            service = self._highlighted_service()
            if service and service != self.log_service:
                self.start_logs()

    # ---- painel de sobrescritas -------------------------------------------

    def _current_system(self) -> System | None:
        return self.systems.get(self.selected or "")

    def _render_env(self) -> None:
        table = self.query_one("#env-table", DataTable)
        hint = self.query_one("#env-hint", Static)
        panel = self.query_one("#env")
        system = self._current_system()
        cursor = table.cursor_row
        table.clear()
        if system is None:
            hint.update("")
            return
        dotenv = read_dotenv(system.path / ".env")
        ok = self.color("success")
        for var in system.env:
            table.add_row(
                Text("◉", style=f"{ok} bold") if var.enabled else Text("○", style="grey50"),
                Text(var.name, style="bold" if var.enabled else "dim"),
                Text(var.value, style="" if var.enabled else "dim strike"),
                Text(", ".join(var.services) or "todos", style="" if var.services else "dim"),
                Text(dotenv.get(var.name, "—"), style="dim"),
                key=var.name,
            )
        table.display = bool(system.env)
        if system.env:
            table.move_cursor(row=min(cursor, len(system.env) - 1), animate=False)

        lines = []
        if not system.env:
            lines.append("[dim]Nenhuma sobrescrita. n: criar uma[/]")
        if system.host_gateway:
            where = "todos" if system.host_gateway is True else ", ".join(system.host_gateway)
            lines.append(f"host_gateway: host.docker.internal → host ({escape(where)})")
        if system.env:
            lines.append(
                "[b]n[/] nova  [b]Enter[/] editar  [b]espaço[/] liga/desliga  [b]x[/] remove"
            )
        hint.update("\n".join(lines))
        panel.border_subtitle = "override ativo" if system.has_overrides else ""

    def _env_under_cursor(self):
        system = self._current_system()
        table = self.query_one("#env-table", DataTable)
        if system is None or not system.env or table.cursor_row < 0:
            return None
        return system.env[min(table.cursor_row, len(system.env) - 1)]

    def action_focus_env(self) -> None:
        self.query_one("#env-table").focus()

    def action_env_new(self) -> None:
        self._open_env_editor(None)

    def action_env_edit(self) -> None:
        current = self._env_under_cursor()
        if current is not None:
            self._open_env_editor(current)

    def _open_env_editor(self, current) -> None:
        system = self._current_system()
        if system is None:
            return
        services = [st.service for st in self.states] or self._services.get(system.name, (0, []))[1]
        dotenv = read_dotenv(system.path / ".env")

        def done(result: EnvEdit | None) -> None:
            if result is not None:
                self._save_env(system.name, result)

        self.push_screen(EnvEditScreen(system.name, services, current, dotenv), done)

    @work(thread=True, group="config")
    def _save_env(self, system: str, edit: EnvEdit) -> None:
        try:
            if edit.previous_var and edit.previous_var != edit.var:
                unset_env(self.config_path, system, edit.previous_var)
            set_env(self.config_path, system, edit.var, edit.value, services=list(edit.services))
        except StackctlError as exc:
            self.call_from_thread(self.notify, str(exc), severity="error")
            return
        self.call_from_thread(self._after_env_change, system, f"{edit.var} salva", edit.apply)

    def action_env_toggle(self) -> None:
        var = self._env_under_cursor()
        if var is None or self.selected is None:
            return
        system = self.selected
        try:
            toggle_env(self.config_path, system, var.name, not var.enabled)
        except StackctlError as exc:
            self.notify(str(exc), severity="error")
            return
        state = "ligada" if not var.enabled else "desligada"
        self._after_env_change(system, f"{var.name} {state}", apply=False)

    def action_env_remove(self) -> None:
        var = self._env_under_cursor()
        if var is None or self.selected is None:
            return
        system = self.selected

        def done(confirmed: bool | None) -> None:
            if not confirmed:
                return
            try:
                unset_env(self.config_path, system, var.name)
            except StackctlError as exc:
                self.notify(str(exc), severity="error")
                return
            self._after_env_change(system, f"{var.name} removida", apply=False)

        self.push_screen(
            ConfirmScreen(
                f"Remover sobrescrita · {system}",
                f"Remove [b]{escape(var.name)}[/] do config.toml. A variável volta a vir "
                f"do .env/compose depois do próximo Subir.",
                confirm="Remover",
            ),
            done,
        )

    def _after_env_change(self, system: str, message: str, apply: bool) -> None:
        self.reload_config()
        if apply:
            self.notify(f"{message}; aplicando…")
            self._run_action(system, "up", lambda p: p.up())
        else:
            self.notify(f"{message}. Subir (u) aplica.", timeout=4)
            self.poll()

    # ---- ações ------------------------------------------------------------------

    def _run_action(
        self, system: str, label: str, call: Callable[[ComposeProject], Result]
    ) -> None:
        self._action_worker(system, label, call)

    @work(thread=True, group="actions")
    def _action_worker(
        self, system_name: str, label: str, call: Callable[[ComposeProject], Result]
    ) -> None:
        system = self.systems.get(system_name)
        if system is None:
            return
        accent = self.color("accent")

        def emit(line: str) -> None:
            line = _ANSI.sub("", line)
            if not line.strip():
                return
            text = Text()
            text.append("stackctl │ ", style=f"{accent} bold")
            text.append(line)
            self.call_from_thread(self._write_log, text)

        emit(f"▶ {label} {system_name}")
        try:
            result = call(ComposeProject(system, self._action_runner(emit)))
        except StackctlError as exc:
            self.call_from_thread(self.notify, str(exc), title=label, severity="error")
            return
        if result.ok:
            self.call_from_thread(self.notify, f"{label} {system_name}: concluído", timeout=3)
        else:
            self.call_from_thread(
                self.notify,
                f"{label} {system_name} falhou (código {result.returncode}). Veja os logs.",
                severity="error",
                timeout=8,
            )
        self.invalidate(system_name)
        self.call_from_thread(self._after_action, system_name)

    def _after_action(self, system: str) -> None:
        self.poll()
        if system == self.selected:
            self.load_details()

    def _system_action(self, label: str, call: Callable[[ComposeProject], Result]) -> None:
        if self.selected:
            self._run_action(self.selected, label, call)

    def _service_action(self, label: str, call: Callable[[ComposeProject, str], Result]) -> None:
        service = self._highlighted_service()
        if self.selected and service:
            self._run_action(self.selected, f"{label} {service} ·", lambda p: call(p, service))

    def action_up(self) -> None:
        self._system_action("up", lambda p: p.up())

    def action_build(self) -> None:
        self._system_action("up --build", lambda p: p.up(build=True))

    def action_stop(self) -> None:
        self._system_action("stop", lambda p: p.stop())

    def action_restart(self) -> None:
        self._system_action("restart", lambda p: p.restart())

    def action_up_service(self) -> None:
        self._service_action("up", lambda p, s: p.up([s]))

    def action_stop_service(self) -> None:
        self._service_action("stop", lambda p, s: p.stop([s]))

    def action_restart_service(self) -> None:
        self._service_action("restart", lambda p, s: p.restart([s]))

    def action_down(self) -> None:
        if not self.selected:
            return
        system = self.selected
        names = ", ".join(st.service for st in self.states) or "todos os serviços"
        self._confirm_down(system, names)

    @work(thread=True, group="describe")
    def _confirm_down(self, system: str, services: str) -> None:
        try:
            command = ComposeProject(self.systems[system], self.runner).describe("down")
        except StackctlError as exc:
            self.call_from_thread(self.notify, str(exc), severity="error")
            return

        def done(confirmed: bool | None) -> None:
            if confirmed:
                self._run_action(system, "down", lambda p: p.down())

        self.call_from_thread(
            self.push_screen,
            ConfirmScreen(
                f"Down · {system}",
                f"Remove os containers e redes de [b]{escape(system)}[/] ({escape(services)}).\n"
                "Volumes são mantidos: os dados não se perdem.",
                command=command,
                confirm="Down",
            ),
            done,
        )

    @work(thread=True, group="describe")
    def action_copy_command(self) -> None:
        system = self._current_system()
        if system is None:
            return
        try:
            command = ComposeProject(system, self.runner).describe("up", "-d")
        except StackctlError as exc:
            self.call_from_thread(self.notify, str(exc), severity="error")
            return
        self.call_from_thread(self.copy_to_clipboard, command)
        self.call_from_thread(self.notify, command, title="Copiado", timeout=6)

    def action_refresh(self) -> None:
        self.invalidate()
        self._sizes = (0.0, {})
        self.poll()
        self.load_details()
        self.notify("Atualizando…", timeout=2)

    # ---- filtro ---------------------------------------------------------------

    def action_filter(self) -> None:
        box = self.query_one("#filter", Input)
        box.display = True
        box.focus()

    @on(Input.Changed, "#filter")
    def _on_filter(self, event: Input.Changed) -> None:
        self.filter_text = event.value.strip()
        self._rebuild_systems()

    @on(Input.Submitted, "#filter")
    def _on_filter_submit(self, _: Input.Submitted) -> None:
        self.query_one("#systems").focus()

    def key_escape(self) -> None:
        box = self.query_one("#filter", Input)
        if box.display:
            box.value = ""
            box.display = False
            self.filter_text = ""
            self._rebuild_systems()
            self.query_one("#systems").focus()

    # ---- logs -------------------------------------------------------------------

    def action_toggle_logs(self) -> None:
        self.log_mode = "service" if self.log_mode == "all" else "all"
        self.start_logs()

    def _write_log(self, text: Text) -> None:
        self.query_one("#log", RichLog).write(text)

    def start_logs(self) -> None:
        log = self.query_one("#log", RichLog)
        panel = self.query_one("#logs")
        log.clear()
        system = self._current_system()
        if system is None:
            return
        service = self._highlighted_service() if self.log_mode == "service" else None
        if self.log_mode == "service" and service is None:
            self.log_mode = "all"
        self.log_service = service
        panel.border_title = f"Logs · {service}" if service else "Logs · todos os serviços"
        panel.border_subtitle = f"l: {'todos' if service else 'só o destacado'} · tail {LOG_TAIL}"
        self._logs_alive = True
        if self._stream_logs_enabled:
            self._stream_logs(system, service)

    @work(exclusive=True, group="logs")
    async def _stream_logs(self, system: System, service: str | None) -> None:
        project = ComposeProject(system, self.runner)
        args = ["logs", "-f", "--tail", str(LOG_TAIL), "--no-color"]
        if service:
            args.append(service)
        try:
            argv = await asyncio.to_thread(project.argv, *args)
        except StackctlError as exc:
            self._write_log(Text(str(exc), style="red"))
            self._logs_alive = False
            return

        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=system.path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL,
        )
        assert proc.stdout is not None
        try:
            async for raw in proc.stdout:
                self._write_log(self._format_log(raw.decode(errors="replace").rstrip("\n")))
        finally:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2)
                except TimeoutError:
                    proc.kill()
        if self.selected == system.name:
            self._write_log(Text("— logs encerrados (nenhum container rodando) —", style="dim"))
            self._logs_alive = False

    def _format_log(self, line: str) -> Text:
        line = _ANSI.sub("", line)
        match = _LOG_PREFIX.match(line)
        if not match:
            # Avisos do próprio compose ("server-1 exited with code 0").
            return Text(line, style="dim italic")
        svc = match.group("svc")
        text = Text()
        text.append(f"{svc:<9.9}│ ", style=self._service_color(svc))
        text.append(match.group("msg"))
        return text

    # ---- detalhes -----------------------------------------------------------------

    def _clear_details(self) -> None:
        for table_id in ("#vol-table", "#net-table", "#img-table", "#file-table"):
            self.query_one(table_id, DataTable).clear()
        self.query_one("#vol-hint", Static).update("[dim]carregando…[/]")

    @on(TabbedContent.TabActivated, "#tabs")
    def _on_tab(self, event: TabbedContent.TabActivated) -> None:
        if event.pane.id == "tab-volumes":
            self.load_sizes()

    @work(thread=True, exclusive=True, group="details")
    def load_details(self) -> None:
        system = self._current_system()
        if system is None:
            return
        project = ComposeProject(system, self.runner)
        try:
            details = from_config(project.config_json(), system.path)
            details.files = files_of(project)
        except StackctlError as exc:
            self.call_from_thread(self._details_failed, system.name, str(exc))
            return
        self.call_from_thread(self._render_details, system.name, details)
        details.images = inspect_images(self.runner, details.images)
        self.call_from_thread(self._render_details, system.name, details)
        self.call_from_thread(self.load_sizes)

    def _details_failed(self, system: str, message: str) -> None:
        if system == self.selected:
            self.query_one("#vol-hint", Static).update(f"[red]{escape(message)}[/]")

    def _render_details(self, system: str, details: Details) -> None:
        if system != self.selected:
            return
        self._details = details
        self._details_for = system
        secondary, warn = self.color("secondary"), self.color("warning")

        self._render_volumes()

        nets = self.query_one("#net-table", DataTable)
        nets.clear()
        all_services = {img.service for img in details.images}
        for net in details.networks:
            users = (
                f"todos ({len(net.services)})"
                if set(net.services) == all_services and len(all_services) > 1
                else ", ".join(net.services) or "—"
            )
            nets.add_row(
                # Rede do projeto: a chave basta (o prefixo é redundante);
                # externa: o nome real, que é como ela é conhecida.
                Text(net.name if net.external else net.key, style="bold"),
                Text("externa", style=secondary) if net.external else Text(net.driver, style="dim"),
                Text(users, style="dim" if users.startswith("todos") else ""),
            )

        imgs = self.query_one("#img-table", DataTable)
        imgs.clear()
        for img in details.images:
            label = Text(img.image, style="bold")
            if img.build:
                label.append(" ⚒", style=warn)
            imgs.add_row(
                Text(img.service, style=secondary),
                label,
                human_size(img.size),
                Text(human_age(img.created), style="dim"),
            )

        files = self.query_one("#file-table", DataTable)
        files.clear()
        origin_style = {"stackctl": secondary, "automático": "dim", "variáveis": "dim"}
        for f in details.files:
            shown = _short(Path(f.path)) if f.path.startswith("/") else f.path
            if len(shown) > 24:
                shown = "…" + shown[-23:]
            files.add_row(
                Text(
                    shown,
                    style="bold" if f.origin == "projeto" else ("red" if not f.exists else ""),
                ),
                Text(f.origin, style=origin_style.get(f.origin, "")),
            )

    def _render_volumes(self) -> None:
        details = self._details
        if details is None or self._details_for != self.selected:
            return
        stamp, sizes = self._sizes
        table = self.query_one("#vol-table", DataTable)
        table.clear()
        secondary, warn = self.color("secondary"), self.color("warning")
        for vol in details.volumes:
            users = Text(", ".join(vol.services), style=secondary)
            if vol.kind == "volume":
                size = sizes.get(vol.name, "…" if not stamp else "—")
                big = size.endswith("GB") or size.endswith("TB")
                label = Text(vol.label, style="bold")
                if vol.external:
                    label.append(" ext", style="dim")
                table.add_row(label, Text(size, style=warn if big else ""), users)
            else:
                table.add_row(
                    Text(vol.label, style="dim italic"), Text(vol.kind, style="dim"), users
                )
        hint = self.query_one("#vol-hint", Static)
        if not details.volumes:
            hint.update("[dim]Nenhum volume ou bind.[/]")
        elif stamp:
            when = time.strftime("%H:%M", time.localtime(stamp))
            hint.update(f"[dim]tamanhos de {when} · F5 recalcula\nEnter: detalhes[/]")
        else:
            hint.update("[dim]calculando tamanhos…[/]")

    @on(DataTable.RowSelected, "#vol-table, #net-table, #img-table, #file-table")
    def _on_detail_selected(self, event: DataTable.RowSelected) -> None:
        table_id = event.data_table.id or ""
        self._open_detail(table_id, event.cursor_row)

    @work(thread=True, group="detail-open")
    def _open_detail(self, table_id: str, index: int) -> None:
        details, system = self._details, self._current_system()
        if details is None or system is None or self._details_for != system.name:
            return
        try:
            if table_id == "vol-table":
                vol = details.volumes[index]
                info = inspect_one(self.runner, "volume", vol.name) if vol.name else {}
                size = self._sizes[1].get(vol.name)
                title, rows = f"Volume · {vol.label}", describe_volume(vol, info, size)
            elif table_id == "net-table":
                net = details.networks[index]
                info = inspect_one(self.runner, "network", net.name)
                title, rows = f"Rede · {net.name}", describe_network(net, info)
            elif table_id == "img-table":
                img = details.images[index]
                title, rows = f"Imagem · {img.service}", describe_image(img)
            else:
                f = details.files[index]
                title, rows = f"Arquivo · {f.path}", describe_file(f, system.path)
        except IndexError:
            return  # a tabela mudou entre o Enter e a consulta
        self.call_from_thread(self.push_screen, DetailScreen(title, rows))

    @work(thread=True, exclusive=True, group="sizes")
    def load_sizes(self) -> None:
        stamp, _ = self._sizes
        if stamp and time.time() - stamp < SIZES_SECONDS:
            self.call_from_thread(self._render_volumes)
            return
        sizes = volume_sizes(self.runner)
        self._sizes = (time.time(), sizes)
        self.call_from_thread(self._render_volumes)


def _file_style(origin: str, exists: bool) -> str:
    if not exists:
        return "red"
    return "bold" if origin == "projeto" else ""


def _short(path: Path) -> str:
    home = str(Path.home())
    text = str(path)
    return "~" + text[len(home) :] if text.startswith(home + "/") else text


def run(config_path: Path) -> None:
    StackctlApp(config_path).run()
