"""Diálogos modais da TUI."""

from __future__ import annotations

from dataclasses import dataclass

from rich.markup import escape
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Label, SelectionList, Static, Switch

from stackctl.config import _VAR_NAME, EnvOverride


class ConfirmScreen(ModalScreen[bool]):
    """Pergunta sim/não. Esc ou Cancelar = não."""

    BINDINGS = [Binding("escape", "cancel", "Cancelar", show=False)]
    DEFAULT_CSS = """
    ConfirmScreen { align: center middle; background: $background 60%; }
    ConfirmScreen #dialog {
        width: 72; height: auto; max-width: 95%;
        border: round $error; background: $surface; padding: 1 2;
    }
    ConfirmScreen #msg { margin-bottom: 1; }
    ConfirmScreen #cmd { color: $text-muted; margin-bottom: 1; }
    ConfirmScreen #buttons { height: 3; align-horizontal: right; }
    ConfirmScreen #buttons Button { margin-left: 2; }
    """

    def __init__(self, title: str, message: str, command: str = "", confirm: str = "OK") -> None:
        super().__init__()
        self._title, self._message, self._command, self._confirm = title, message, command, confirm

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog") as dialog:
            dialog.border_title = self._title
            yield Static(self._message, id="msg")
            if self._command:
                yield Static(escape(self._command), id="cmd")
            with Horizontal(id="buttons"):
                yield Button("Cancelar", id="cancel")
                yield Button(self._confirm, variant="error", id="ok")

    def on_mount(self) -> None:
        self.query_one("#cancel", Button).focus()  # padrão seguro

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "ok")

    def action_cancel(self) -> None:
        self.dismiss(False)


@dataclass(frozen=True)
class EnvEdit:
    """Resultado do EnvEditScreen."""

    var: str
    value: str
    services: tuple[str, ...]
    apply: bool
    previous_var: str | None  # nome anterior, se a variável foi renomeada


class EnvEditScreen(ModalScreen[EnvEdit | None]):
    """Cria ou edita uma sobrescrita de variável."""

    BINDINGS = [Binding("escape", "cancel", "Cancelar", show=False)]
    DEFAULT_CSS = """
    EnvEditScreen { align: center middle; background: $background 60%; }
    EnvEditScreen #dialog {
        width: 76; height: auto; max-width: 95%; max-height: 95%;
        border: round $primary; background: $surface; padding: 1 2;
    }
    EnvEditScreen Label { margin-top: 1; color: $text-muted; }
    EnvEditScreen SelectionList { height: auto; max-height: 8; border: round $panel-lighten-2; }
    EnvEditScreen #apply-row { height: 3; margin-top: 1; }
    EnvEditScreen #apply-row Label { margin-top: 1; color: $text; }
    EnvEditScreen #error { color: $error; height: auto; }
    EnvEditScreen #preview { color: $text-muted; margin-top: 1; height: auto; }
    EnvEditScreen #buttons { height: 3; margin-top: 1; align-horizontal: right; }
    EnvEditScreen #buttons Button { margin-left: 2; }
    """

    def __init__(
        self,
        system: str,
        services: list[str],
        current: EnvOverride | None,
        dotenv: dict[str, str],
    ) -> None:
        super().__init__()
        self.system = system
        self.services = services
        self.current = current
        self.dotenv = dotenv

    def compose(self) -> ComposeResult:
        cur = self.current
        selected = set(cur.services) if cur else set()
        with Vertical(id="dialog") as dialog:
            action = "Editar" if cur else "Nova"
            dialog.border_title = f"{action} sobrescrita · {self.system}"
            yield Label("Variável")
            yield Input(value=cur.name if cur else "", placeholder="XXP_SYSTEM", id="var")
            yield Label("Valor")
            yield Input(
                value=cur.value if cur else "",
                placeholder="http://host.docker.internal:8088",
                id="value",
            )
            yield Label("Serviços (nenhum marcado = todos)")
            yield SelectionList[str](
                *[(svc, svc, svc in selected) for svc in self.services], id="services"
            )
            with Horizontal(id="apply-row"):
                yield Switch(value=True, id="apply")
                yield Label(" Aplicar agora (recria só os serviços afetados)")
            yield Static("", id="preview")
            yield Static("", id="error")
            with Horizontal(id="buttons"):
                yield Button("Cancelar", id="cancel")
                yield Button("Salvar", variant="primary", id="save")

    def on_mount(self) -> None:
        self.query_one("#var" if not self.current else "#value", Input).focus()
        self._update_preview()

    def on_input_changed(self, _: Input.Changed) -> None:
        self._update_preview()

    def on_selection_list_selected_changed(self, _: SelectionList.SelectedChanged) -> None:
        self._update_preview()

    def _selected(self) -> tuple[str, ...]:
        return tuple(self.query_one("#services", SelectionList).selected)

    def _update_preview(self) -> None:
        var = self.query_one("#var", Input).value.strip()
        original = self.dotenv.get(var)
        where = ", ".join(self._selected()) or "todos os serviços"
        before = f"No .env: {escape(original)}" if original is not None else "Não está no .env"
        self.query_one("#preview", Static).update(f"{before}  →  sobrescrita em: {escape(where)}")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.dismiss(None)
        else:
            self._save()

    def on_input_submitted(self, _: Input.Submitted) -> None:
        self._save()

    def _save(self) -> None:
        var = self.query_one("#var", Input).value.strip()
        if not _VAR_NAME.match(var):
            self.query_one("#error", Static).update(
                "Nome inválido: use letras, números e _, sem começar com número."
            )
            self.query_one("#var", Input).focus()
            return
        self.dismiss(
            EnvEdit(
                var=var,
                value=self.query_one("#value", Input).value,
                services=self._selected(),
                apply=self.query_one("#apply", Switch).value,
                previous_var=self.current.name if self.current else None,
            )
        )

    def action_cancel(self) -> None:
        self.dismiss(None)


class DetailScreen(ModalScreen[None]):
    """Detalhes de um item (volume, rede, imagem, arquivo) em pares chave/valor."""

    BINDINGS = [
        Binding("escape,q,enter", "close", "Fechar"),
        Binding("c", "copy", "Copiar valor"),
    ]
    DEFAULT_CSS = """
    DetailScreen { align: center middle; background: $background 60%; }
    DetailScreen #dialog {
        width: 90; height: auto; max-width: 95%; max-height: 90%;
        border: round $primary; background: $surface; padding: 1 2;
    }
    DetailScreen DataTable { height: auto; max-height: 30; background: transparent; }
    DetailScreen #hint { color: $text-muted; margin-top: 1; }
    """

    def __init__(self, title: str, rows: list[tuple[str, str]]) -> None:
        super().__init__()
        self._title = title
        self._rows = rows

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog") as dialog:
            dialog.border_title = self._title
            table = DataTable(cursor_type="row", show_header=False, id="detail-table")
            table.add_columns("campo", "valor")
            for key, value in self._rows:
                table.add_row(f"[b]{escape(key)}[/]" if key else "", escape(value))
            yield table
            yield Static("Esc/Enter: fechar · c: copiar o valor da linha", id="hint")

    def on_mount(self) -> None:
        self.query_one("#detail-table").focus()

    def action_close(self) -> None:
        self.dismiss(None)

    def action_copy(self) -> None:
        table = self.query_one("#detail-table", DataTable)
        if 0 <= table.cursor_row < len(self._rows):
            value = self._rows[table.cursor_row][1]
            self.app.copy_to_clipboard(value)
            self.app.notify(value, title="Copiado", timeout=4)
