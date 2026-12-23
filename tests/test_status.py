from __future__ import annotations

from pathlib import Path

from stackctl.config import System
from stackctl.runner import Result
from stackctl.status import (
    _SEP,
    Container,
    Overall,
    SystemOverview,
    list_compose_containers,
    overview,
    parse_ps_lines,
)
from tests.conftest import FakeRunner


def line(*parts: str) -> str:
    return _SEP.join(parts)


def test_parse_ps_lines_tolerates_commas_and_garbage() -> None:
    text = "\n".join(
        [
            line("xpto-server-1", "running", "xpto", "/srv/a,b", "server", "abc"),
            "linha quebrada",
            "",
        ]
    )
    assert parse_ps_lines(text) == [
        Container("xpto-server-1", "running", "xpto", "/srv/a,b", "server", "abc")
    ]


def test_list_uses_label_filter() -> None:
    runner = FakeRunner(lambda argv: Result(0, ""))
    list_compose_containers(runner)
    argv = runner.calls[0].argv
    assert argv[:3] == ["docker", "ps", "--all"]
    assert "label=com.docker.compose.project" in argv
    assert runner.calls[0].capture


def test_overview_matches_by_working_dir_regardless_of_project_name(tmp_path: Path) -> None:
    a, b = tmp_path / "xpto", tmp_path / "xxp"
    a.mkdir()
    b.mkdir()
    systems = [System("xpto", a), System("xxp", b)]
    containers = [
        Container("c1", "running", "xpto", str(a), "server"),
        Container("c2", "running", "xxp-custom", str(b), "server"),  # name: no compose
        Container("c3", "running", "outro", "/em/outro/lugar", "x"),  # não é nosso
    ]
    rows = {r.system.name: r for r in overview(systems, containers)}
    assert [c.name for c in rows["xpto"].containers] == ["c1"]
    assert [c.name for c in rows["xxp"].containers] == ["c2"]


def test_overview_matches_by_project_name(tmp_path: Path) -> None:
    systems = [System("legacy", tmp_path, project_name="leg")]
    rows = overview(systems, [Container("c", "running", "leg", "/outro", "api")])
    assert rows[0].total == 1


def _row(
    states: list[tuple[str, str]],
    defined: list[str] | None,
    hashes: dict[str, str] | None = None,
) -> SystemOverview:
    expected = None if defined is None else {s: f"h-{s}" for s in defined}
    row = SystemOverview(System("s", Path("/s")), expected=expected)
    hashes = hashes or {}
    row.containers = [
        Container(f"c{i}", st, "s", "/s", svc, hashes.get(svc, f"h-{svc}"))
        for i, (svc, st) in enumerate(states)
    ]
    return row


def test_overall_counts_defined_services() -> None:
    # 1 de 2 serviços criado e rodando: parcial, não "rodando 1/1".
    row = _row([("server", "running")], defined=["server", "db"])
    assert (row.running, row.total, row.overall) == (1, 2, Overall.PARTIAL)


def test_overall_states() -> None:
    assert _row([], None).overall == Overall.ABSENT
    assert _row([("a", "running")], ["a"]).overall == Overall.RUNNING
    assert _row([("a", "exited")], ["a"]).overall == Overall.STOPPED
    # réplicas contam como um serviço
    assert _row([("w", "running"), ("w", "exited")], ["w"]).overall == Overall.RUNNING


def test_pending_only_for_changed_services() -> None:
    row = _row([("server", "running"), ("db", "running")], ["server", "db"], {"server": "velho"})
    assert row.pending == ["server"]
    assert _row([("server", "running")], ["server"]).pending == []
    # sem hash esperado (não consultado) nunca acusa pendência
    assert _row([("server", "running")], None, {"server": "x"}).pending == []
