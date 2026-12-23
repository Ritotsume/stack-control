"""Testes da TUI com o Pilot do Textual e um Docker falso."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from stackctl.runner import Result
from stackctl.status import _SEP
from stackctl.tui.app import StackctlApp
from tests.conftest import FakeRunner


class FakeDocker:
    """Responde como o Docker para um sistema xpto com 2 serviços."""

    def __init__(self, xpto_dir: Path) -> None:
        self.xpto = str(xpto_dir)
        self.server_hash = "h-server"

    def __call__(self, argv: list[str]) -> Result:
        if argv[:2] == ["docker", "ps"]:
            rows = [
                ["xpto-server-1", "running", "xpto", self.xpto, "server", "h-server"],
                ["xpto-db-1", "exited", "xpto", self.xpto, "db", "h-db"],
            ]
            return Result(0, "\n".join(_SEP.join(r) for r in rows))
        if "--services" in argv:
            return Result(0, "server\ndb\n")
        if "--hash" in argv:
            return Result(0, f"db h-db\nserver {self.server_hash}\n")
        if "--format" in argv and "config" in argv:
            return Result(0, json.dumps({"name": "xpto", "services": {
                "server": {"image": "app"}, "db": {"image": "pg"}}}))  # fmt: skip
        if "ps" in argv:
            return Result(0, "\n".join(json.dumps(e) for e in [
                {"Service": "server", "Name": "xpto-server-1", "State": "running",
                 "Labels": "com.docker.compose.config-hash=h-server"},
                {"Service": "db", "Name": "xpto-db-1", "State": "exited",
                 "Labels": "com.docker.compose.config-hash=h-db"},
            ]))  # fmt: skip
        if argv[:3] == ["docker", "system", "df"]:
            return Result(0, json.dumps({"Volumes": []}))
        if argv[:3] == ["docker", "image", "inspect"]:
            return Result(0, "[]")
        return Result(0)


@pytest.fixture
def setup(tree: Path):
    cfg = tree / "config.toml"
    cfg.write_text(f'[[roots]]\npath = "{tree / "sistemas"}"\n')
    queries = FakeRunner(FakeDocker((tree / "sistemas" / "xpto").resolve()))
    actions = FakeRunner()
    return cfg, queries, actions


def make_app(setup) -> StackctlApp:
    cfg, queries, actions = setup
    return StackctlApp(cfg, runner=queries, action_runner=lambda emit: actions, stream_logs=False)


async def settle(pilot, app: StackctlApp) -> None:
    for _ in range(40):
        await pilot.pause(0.05)
        if app.states and not any(
            w.is_running for w in app.workers if w.group in ("poll", "actions", "config")
        ):
            return


def run(coro) -> None:
    asyncio.run(coro)


def action_calls(setup) -> list[list[str]]:
    return [c.argv[2:] for c in setup[2].calls]


def test_mounts_and_shows_state(setup) -> None:
    async def scenario() -> None:
        app = make_app(setup)
        async with app.run_test(size=(132, 40)) as pilot:
            await settle(pilot, app)
            assert app.selected == "xpto"  # primeiro sistema
            assert [s.service for s in app.states] == ["db", "server"]  # ordem estável
            assert app.rows["xpto"].overall.value == "parcial"
            assert "2 sistemas" in app.sub_title

    run(scenario())


def test_actions_on_system_and_service(setup) -> None:
    async def scenario() -> None:
        app = make_app(setup)
        async with app.run_test(size=(132, 40)) as pilot:
            await settle(pilot, app)
            await pilot.press("u")
            await settle(pilot, app)
            app.query_one("#svc-table").move_cursor(row=1)  # server
            await pilot.press("R")
            await settle(pilot, app)
        assert action_calls(setup) == [["up", "-d"], ["restart", "server"]]

    run(scenario())


def test_down_needs_confirmation(setup) -> None:
    async def scenario() -> None:
        app = make_app(setup)
        async with app.run_test(size=(132, 40)) as pilot:
            await settle(pilot, app)
            await pilot.press("d")
            await pilot.pause(0.3)
            await pilot.press("escape")  # cancela
            await settle(pilot, app)
            assert action_calls(setup) == []
            await pilot.press("d")
            await pilot.pause(0.3)
            await pilot.click("#ok")
            await settle(pilot, app)
        assert action_calls(setup) == [["down"]]

    run(scenario())


def test_pending_shown_after_config_change(setup) -> None:
    async def scenario() -> None:
        app = make_app(setup)
        async with app.run_test(size=(132, 40)) as pilot:
            await settle(pilot, app)
            fake: FakeDocker = setup[1].responder
            fake.server_hash = "h-novo"  # config mudou desde a criação
            await pilot.press("f5")
            await pilot.pause(0.5)
            await settle(pilot, app)
            server = next(s for s in app.states if s.service == "server")
            assert server.in_sync is False
            assert app.rows["xpto"].pending == ["server"]

    run(scenario())


def test_env_new_toggle_remove(setup) -> None:
    cfg = setup[0]

    async def scenario() -> None:
        app = make_app(setup)
        async with app.run_test(size=(132, 40)) as pilot:
            await settle(pilot, app)
            await pilot.press("n")
            await pilot.pause(0.2)
            for ch in "XXP":
                await pilot.press(ch)
            await pilot.press("tab")
            for ch in "url":
                await pilot.press(ch)
            await pilot.click("#apply")  # desliga "aplicar agora"
            await pilot.click("#save")
            await settle(pilot, app)
            assert 'XXP = "url"' in cfg.read_text()
            assert action_calls(setup) == []  # não aplicou

            app.query_one("#env-table").focus()
            await pilot.press("space")
            await pilot.pause(0.2)
            assert "enabled = false" in cfg.read_text()

            await pilot.press("x")
            await pilot.pause(0.2)
            await pilot.click("#ok")
            await pilot.pause(0.2)
            assert "XXP" not in cfg.read_text()

    run(scenario())


def test_filter(setup) -> None:
    async def scenario() -> None:
        app = make_app(setup)
        async with app.run_test(size=(132, 40)) as pilot:
            await settle(pilot, app)
            await pilot.press("slash", "x", "x", "p")
            await pilot.pause(0.2)
            assert app._visible_names() == ["xxp"]
            await pilot.press("escape")
            await pilot.pause(0.2)
            assert app._visible_names() == ["xpto", "xxp"]

    run(scenario())


def test_theme_is_remembered(setup) -> None:
    async def scenario() -> None:
        app = make_app(setup)
        async with app.run_test(size=(132, 40)) as pilot:
            await settle(pilot, app)
            app.theme = "nord"
            await pilot.pause(0.1)
        app2 = make_app(setup)
        async with app2.run_test(size=(132, 40)) as pilot:
            await pilot.pause(0.1)
            assert app2.theme == "nord"

    run(scenario())


def test_enter_opens_detail_and_escape_closes(setup) -> None:
    async def scenario() -> None:
        app = make_app(setup)
        async with app.run_test(size=(132, 40)) as pilot:
            await settle(pilot, app)
            for _ in range(40):  # espera os detalhes carregarem
                await pilot.pause(0.05)
                if app._details is not None:
                    break
            app.query_one("#tabs").active = "tab-images"
            await pilot.pause(0.1)
            app.query_one("#img-table").focus()
            await pilot.press("enter")
            for _ in range(40):
                await pilot.pause(0.05)
                if len(app.screen_stack) > 1:
                    break
            assert type(app.screen).__name__ == "DetailScreen"
            assert "Imagem · db" in app.screen._title
            await pilot.press("escape")
            await pilot.pause(0.1)
            assert len(app.screen_stack) == 1

    run(scenario())


def test_long_lists_scroll_inside_their_panels(tree: Path) -> None:
    root = tree / "muitos"
    for i in range(40):
        (root / f"s{i:02d}").mkdir(parents=True)
        (root / f"s{i:02d}" / "compose.yaml").write_text("services: {}\n")
    cfg = tree / "muitos.toml"
    cfg.write_text(f'[[roots]]\npath = "{root}"\n')

    async def scenario() -> None:
        app = StackctlApp(cfg, runner=FakeRunner(lambda argv: Result(0)), stream_logs=False)
        async with app.run_test(size=(132, 40)) as pilot:
            await pilot.pause(0.3)
            systems = app.query_one("#systems")
            details = app.query_one("#details")
            left = app.query_one("#left")
            assert systems.max_scroll_y > 0  # rola em vez de empurrar os detalhes
            assert abs(left.size.height - details.size.height) <= 1  # metade/metade

    run(scenario())
