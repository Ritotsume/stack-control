from __future__ import annotations

import json
from pathlib import Path

import pytest

from stackctl.compose import ComposeProject, format_publishers, parse_json_stream
from stackctl.config import System
from stackctl.errors import StackctlError
from stackctl.runner import Result
from tests.conftest import FakeRunner

SYS = System(name="xpto", path=Path("/srv/xpto"))


def test_plain_system_matches_manual_command(fake_runner: FakeRunner) -> None:
    ComposeProject(SYS, fake_runner).up(["server"])
    call = fake_runner.calls[0]
    assert call.argv == ["docker", "compose", "up", "-d", "server"]
    assert call.cwd == Path("/srv/xpto")
    assert call.capture is False


def test_compose_files_and_project_name(fake_runner: FakeRunner) -> None:
    system = System("x", Path("/x"), compose_files=("a.yml", "b.yml"), project_name="proj")
    ComposeProject(system, fake_runner).stop()
    assert fake_runner.calls[0].argv == [
        "docker", "compose", "-f", "a.yml", "-f", "b.yml", "-p", "proj", "stop",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("action", "kwargs", "expected"),
    [
        ("up", {}, ["up", "-d"]),
        ("up", {"build": True}, ["up", "-d", "--build"]),
        ("stop", {}, ["stop"]),
        ("start", {}, ["start"]),
        ("restart", {}, ["restart"]),
    ],
)
def test_actions(fake_runner: FakeRunner, action: str, kwargs: dict, expected: list[str]) -> None:
    getattr(ComposeProject(SYS, fake_runner), action)(**kwargs)
    assert fake_runner.calls[0].argv[2:] == expected


def test_down_and_logs(fake_runner: FakeRunner) -> None:
    proj = ComposeProject(SYS, fake_runner)
    proj.down()
    proj.logs(["server", "db"], follow=True, tail=20)
    assert fake_runner.calls[0].argv[2:] == ["down"]
    assert fake_runner.calls[1].argv[2:] == ["logs", "--tail", "20", "-f", "server", "db"]


def test_describe() -> None:
    proj = ComposeProject(System("a b", Path("/srv/meu sistema")), FakeRunner())
    assert proj.describe("up", "-d") == "cd '/srv/meu sistema' && docker compose up -d"


def _ps_responder(services: str, ps_output: str):
    def respond(argv: list[str]) -> Result:
        if "config" in argv:
            return Result(0, services)
        if "ps" in argv:
            return Result(0, ps_output)
        return Result(0)

    return respond


def test_ps_includes_never_created_services() -> None:
    ps = "\n".join(
        json.dumps(e)
        for e in [
            {
                "Service": "server",
                "Name": "xpto-server-1",
                "State": "running",
                "Status": "Up",
                "Publishers": [
                    {"URL": "0.0.0.0", "TargetPort": 80, "PublishedPort": 8080, "Protocol": "tcp"},
                    {"URL": "::", "TargetPort": 80, "PublishedPort": 8080, "Protocol": "tcp"},
                ],
            },
            {"Service": "db", "Name": "xpto-db-1", "State": "exited", "Status": "Exited (0)"},
        ]
    )
    runner = FakeRunner(_ps_responder("db\nredis\nserver\n", ps))
    states = {s.service: s for s in ComposeProject(SYS, runner).ps()}

    assert list(states) == ["db", "redis", "server"]
    assert states["server"].running
    assert states["server"].ports == ("8080→80/tcp",)
    assert states["db"].state == "exited"
    assert states["redis"].state == "não criado"
    assert states["redis"].container is None


def test_ps_prefers_running_replica_and_lists_orphans() -> None:
    ps = "\n".join(
        json.dumps(e)
        for e in [
            {"Service": "worker", "Name": "w-1", "State": "exited"},
            {"Service": "worker", "Name": "w-2", "State": "running"},
            {"Service": "old", "Name": "old-1", "State": "exited"},
        ]
    )
    runner = FakeRunner(_ps_responder("worker\n", ps))
    states = ComposeProject(SYS, runner).ps()
    assert [(s.service, s.container) for s in states] == [("worker", "w-2"), ("old", "old-1")]


def test_ps_reports_compose_error() -> None:
    runner = FakeRunner(lambda argv: Result(1, "", "yaml: line 3: bad"))
    with pytest.raises(StackctlError, match="yaml: line 3"):
        ComposeProject(SYS, runner).ps()


def test_parse_json_stream_formats() -> None:
    assert parse_json_stream("") == []
    assert parse_json_stream('[{"a": 1}, {"b": 2}]') == [{"a": 1}, {"b": 2}]
    assert parse_json_stream('{"a": 1}\n{"b": 2}\n') == [{"a": 1}, {"b": 2}]


def test_format_publishers_skips_unpublished() -> None:
    pubs = [{"TargetPort": 6379, "PublishedPort": 0, "Protocol": "tcp"}]
    assert format_publishers(pubs) == ()
