"""Isolated tests for the Backlot Studio launcher and its health identity."""

from __future__ import annotations

import hashlib
import json
import os
import re

import pytest
from fastapi.testclient import TestClient

from backlot import __main__ as cli
from backlot import server as server_mod


@pytest.fixture
def projects_root(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    root.mkdir()
    (root / "film").mkdir()
    install = tmp_path / "install"
    install.mkdir()
    monkeypatch.setattr(cli, "PROJECTS_DIR", root)
    monkeypatch.setattr(cli, "REPO_ROOT", install)
    monkeypatch.delenv("BACKLOT_PORT", raising=False)
    return root


@pytest.fixture
def opened(monkeypatch):
    urls = []
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: urls.append(url) or True)
    return urls


def _fake_ports(monkeypatch, health, available, ready=True):
    spawns = []
    monkeypatch.setattr(
        cli, "_studio_health", lambda port, scope: health.get(port), raising=False
    )
    monkeypatch.setattr(
        cli, "_port_available", lambda port: available.get(port, False), raising=False
    )
    monkeypatch.setattr(cli, "_spawn_server", lambda port: spawns.append(port))
    monkeypatch.setattr(
        cli,
        "_wait_for_studio",
        lambda port, scope: ready(port) if callable(ready) else ready,
        raising=False,
    )
    return spawns


def _scope(install, projects):
    value = "\0".join(
        (
            os.path.normcase(str(install.resolve())),
            os.path.normcase(str(projects.resolve())),
        )
    )
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class _FakeResponse:
    def __init__(self, status, payload, headers=None):
        self.status = status
        self.headers = headers or {}
        self._body = json.dumps(payload).encode("utf-8")

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]

    def getheader(self, name):
        return self.headers.get(name)


def _fake_health_response(monkeypatch, response):
    connections = []

    class FakeConnection:
        def __init__(self, host, port, timeout):
            connections.append({"host": host, "port": port, "timeout": timeout})

        def request(self, method, path, headers):
            connections[-1]["request"] = (method, path, headers)

        def getresponse(self):
            return response

        def close(self):
            connections[-1]["closed"] = True

    monkeypatch.setattr(cli.http.client, "HTTPConnection", FakeConnection, raising=False)
    return connections


def test_health_advertises_non_sensitive_studio_identity(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    projects.mkdir()
    install = tmp_path / "install"
    install.mkdir()
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", projects)
    monkeypatch.setattr(server_mod, "REPO_ROOT", install)
    monkeypatch.setattr(cli, "PROJECTS_DIR", projects)
    monkeypatch.setattr(cli, "REPO_ROOT", install)

    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "app": "backlot"}
    assert response.headers["X-Backlot-Studio"] == "renderer-approval-v1"
    expected_scope = _scope(install, projects)
    assert response.headers["X-Backlot-Scope"] == expected_scope
    assert cli._studio_scope() == expected_scope
    assert re.fullmatch(r"[0-9a-f]{64}", expected_scope)
    exposed = json.dumps(response.json()) + str(response.headers)
    assert str(projects) not in exposed
    assert str(install) not in exposed


def test_scope_changes_with_projects_folder(tmp_path, monkeypatch, projects_root):
    original = cli._studio_scope()
    monkeypatch.setattr(cli, "PROJECTS_DIR", tmp_path / "other-projects")
    assert cli._studio_scope() != original


def test_health_requires_exact_capability_scope_and_backlot_payload(monkeypatch):
    scope = "a" * 64
    headers = {"X-Backlot-Studio": "renderer-approval-v1", "X-Backlot-Scope": scope}
    connections = _fake_health_response(
        monkeypatch, _FakeResponse(200, {"ok": True, "app": "backlot"}, headers)
    )

    assert cli._studio_health(4750, scope) is True
    assert connections[0]["host"] == "127.0.0.1"
    assert connections[0]["port"] == 4750
    assert connections[0]["request"][0:2] == ("GET", "/api/health")
    assert connections[0]["closed"] is True


@pytest.mark.parametrize(
    ("response", "scope"),
    [
        (_FakeResponse(200, {"ok": True, "app": "backlot"}), "a" * 64),
        (
            _FakeResponse(
                200,
                {"ok": True, "app": "backlot"},
                {"X-Backlot-Studio": "renderer-approval-v1", "X-Backlot-Scope": "b" * 64},
            ),
            "a" * 64,
        ),
        (
            _FakeResponse(
                200,
                {"ok": True, "app": "unrelated"},
                {"X-Backlot-Studio": "renderer-approval-v1", "X-Backlot-Scope": "a" * 64},
            ),
            "a" * 64,
        ),
        (
            _FakeResponse(302, {"ok": True, "app": "backlot"}, {"Location": "https://example.invalid"}),
            "a" * 64,
        ),
    ],
)
def test_health_rejects_stale_mismatched_unrelated_and_redirects(monkeypatch, response, scope):
    connections = _fake_health_response(monkeypatch, response)
    assert cli._studio_health(4750, scope) is False
    assert len(connections) == 1


def test_stale_4750_uses_free_4751_without_touching_stale_service(
    monkeypatch, projects_root, opened
):
    spawns = _fake_ports(
        monkeypatch,
        health={4750: False, 4751: None},
        available={4750: False, 4751: True},
    )

    assert cli.cmd_studio("film") == 0
    assert spawns == [4751]
    assert opened == ["http://127.0.0.1:4751/studio/film"]


def test_idle_ports_start_only_the_default_server(monkeypatch, projects_root, opened):
    spawns = _fake_ports(
        monkeypatch,
        health={4750: None, 4751: None},
        available={4750: True, 4751: True},
    )

    assert cli.cmd_studio("film") == 0
    assert spawns == [4750]
    assert opened == ["http://127.0.0.1:4750/studio/film"]


def test_compatible_alternate_is_reused_before_any_spawn(monkeypatch, projects_root, opened):
    monkeypatch.setattr(
        cli, "_studio_health", lambda port, scope: {4750: False, 4751: True}[port], raising=False
    )
    monkeypatch.setattr(cli, "_port_available", lambda port: False, raising=False)
    monkeypatch.setattr(cli, "_spawn_server", lambda port: pytest.fail("must reuse the running Studio"))

    assert cli.cmd_studio("film") == 0
    assert opened == ["http://127.0.0.1:4751/studio/film"]


def test_compatible_default_skips_unnecessary_alternate_probe(monkeypatch, projects_root, opened):
    probes = []

    def health(port, scope):
        probes.append(port)
        return port == 4750

    monkeypatch.setattr(cli, "_studio_health", health, raising=False)
    monkeypatch.setattr(cli, "_spawn_server", lambda port: pytest.fail("must reuse default Studio"))

    assert cli.cmd_studio("film") == 0
    assert probes == [4750]
    assert opened == ["http://127.0.0.1:4750/studio/film"]


def test_repeated_calls_reuse_one_updated_server(monkeypatch, projects_root, opened):
    spawns = _fake_ports(
        monkeypatch,
        health={4750: True, 4751: None},
        available={4750: True, 4751: True},
    )

    assert cli.cmd_studio("film") == 0
    assert cli.cmd_studio("film") == 0
    assert spawns == []
    assert opened == [
        "http://127.0.0.1:4750/studio/film",
        "http://127.0.0.1:4750/studio/film",
    ]


def test_occupied_starting_port_is_awaited_instead_of_spawning_another(
    monkeypatch, projects_root, opened
):
    monkeypatch.setattr(
        cli, "_studio_health", lambda port, scope: None if port == 4750 else False, raising=False
    )
    monkeypatch.setattr(cli, "_port_available", lambda port: False, raising=False)
    monkeypatch.setattr(cli, "_wait_for_studio", lambda port, scope: port == 4750, raising=False)
    monkeypatch.setattr(cli, "_spawn_server", lambda port: pytest.fail("starting server must be reused"))

    assert cli.cmd_studio("film") == 0
    assert opened == ["http://127.0.0.1:4750/studio/film"]


def test_starting_default_is_awaited_before_using_free_alternate(
    monkeypatch, projects_root, opened
):
    monkeypatch.setattr(
        cli, "_studio_health", lambda port, scope: None if port == 4750 else None, raising=False
    )
    monkeypatch.setattr(cli, "_port_available", lambda port: port == 4751, raising=False)
    monkeypatch.setattr(cli, "_wait_for_studio", lambda port, scope: port == 4750, raising=False)
    monkeypatch.setattr(cli, "_spawn_server", lambda port: pytest.fail("starting default must be reused"))

    assert cli.cmd_studio("film") == 0
    assert opened == ["http://127.0.0.1:4750/studio/film"]


def test_port_that_becomes_occupied_is_awaited_before_alternate(
    monkeypatch, projects_root, opened
):
    monkeypatch.setattr(cli, "_studio_health", lambda port, scope: None, raising=False)
    availability = iter([True, False])
    monkeypatch.setattr(cli, "_port_available", lambda port: next(availability, False), raising=False)
    monkeypatch.setattr(cli, "_wait_for_studio", lambda port, scope: port == 4750, raising=False)
    monkeypatch.setattr(cli, "_spawn_server", lambda port: pytest.fail("newly occupied port must be awaited"))

    assert cli.cmd_studio("film") == 0
    assert opened == ["http://127.0.0.1:4750/studio/film"]


def test_port_collisions_fail_closed_without_browser_or_spawn(
    monkeypatch, projects_root, opened, capsys, tmp_path
):
    spawns = _fake_ports(
        monkeypatch,
        health={4750: False, 4751: False},
        available={4750: False, 4751: False},
    )

    assert cli.cmd_studio("film") == 1
    assert spawns == []
    assert opened == []
    output = capsys.readouterr().out
    assert "4750" in output and "4751" in output
    assert "no browser" in output.lower()
    assert str(tmp_path) not in output


def test_spawn_failure_is_clear_and_does_not_leak_exception_details(
    monkeypatch, projects_root, opened, capsys
):
    monkeypatch.setattr(cli, "_studio_health", lambda port, scope: None, raising=False)
    monkeypatch.setattr(cli, "_port_available", lambda port: port == 4750, raising=False)

    def fail_spawn(port):
        raise RuntimeError("secret-token C:\\private\\projects")

    monkeypatch.setattr(cli, "_spawn_server", fail_spawn)

    assert cli.cmd_studio("film") == 1
    assert opened == []
    output = capsys.readouterr().out
    assert "4750" in output
    assert "secret-token" not in output
    assert "C:\\private" not in output


def test_ready_timeout_never_opens_an_unverified_url(monkeypatch, projects_root, opened):
    spawns = _fake_ports(
        monkeypatch,
        health={4750: None, 4751: False},
        available={4750: True, 4751: False},
        ready=False,
    )

    assert cli.cmd_studio("film") == 1
    assert spawns == [4750]
    assert opened == []


@pytest.mark.parametrize("project_id", ["../film", "film?token=secret", "C:\\film", "/tmp/film", "film #1"])
def test_invalid_project_ids_never_probe_or_open(monkeypatch, projects_root, opened, project_id):
    monkeypatch.setattr(
        cli, "_studio_health", lambda port, scope: pytest.fail("invalid ids must fail before probing"), raising=False
    )
    assert cli.cmd_studio(project_id) == 2
    assert opened == []


def test_unknown_project_never_probes_or_opens(monkeypatch, projects_root, opened):
    monkeypatch.setattr(
        cli, "_studio_health", lambda port, scope: pytest.fail("unknown projects must fail before probing"), raising=False
    )
    assert cli.cmd_studio("missing") == 1
    assert opened == []


def test_url_safe_project_id_is_used_in_studio_url(monkeypatch, projects_root, opened):
    (projects_root / "film-1~draft").mkdir()
    _fake_ports(monkeypatch, health={4750: True, 4751: None}, available={})

    assert cli.cmd_studio("film-1~draft") == 0
    assert opened == ["http://127.0.0.1:4750/studio/film-1~draft"]


def test_existing_open_command_keeps_board_url_convention(monkeypatch, projects_root, opened):
    monkeypatch.setattr(cli, "_port", lambda: 4750)
    monkeypatch.setattr(cli, "_server_alive", lambda port: True)

    assert cli.cmd_open("film") == 0
    assert opened == ["http://127.0.0.1:4750/p/film"]


def test_browser_refusal_returns_failure_with_safe_url(monkeypatch, projects_root, capsys):
    _fake_ports(monkeypatch, health={4750: True, 4751: None}, available={})
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: False)

    assert cli.cmd_studio("film") == 1
    output = capsys.readouterr().out
    assert "http://127.0.0.1:4750/studio/film" in output
    assert str(projects_root) not in output


def test_module_docstring_and_main_expose_studio_command(monkeypatch, projects_root):
    assert "python -m backlot studio <project-id>" in (cli.__doc__ or "")
    monkeypatch.setattr(cli, "cmd_studio", lambda project_id: 0 if project_id == "film" else 1, raising=False)
    assert cli.main(["studio", "film"]) == 0
