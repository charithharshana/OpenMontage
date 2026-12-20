"""Isolated tests for the Backlot Studio launcher and its health identity."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backlot import BUILD_FILES, BUILD_HEADER, __main__ as cli, server_identity, source_build_id
from backlot import server as server_mod


@pytest.fixture
def projects_root(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    root.mkdir()
    (root / "film").mkdir()
    install = tmp_path / "install"
    install.mkdir()
    exports = tmp_path / "exports"
    exports.mkdir()
    monkeypatch.setattr(cli, "PROJECTS_DIR", root)
    monkeypatch.setattr(cli, "REPO_ROOT", install)
    monkeypatch.setattr(cli, "EXPORTS_DIR", exports)
    monkeypatch.delenv("BACKLOT_PORT", raising=False)
    return root


@pytest.fixture(autouse=True)
def current_build(monkeypatch, tmp_path):
    build_id = "a" * 64
    monkeypatch.setattr(cli, "source_build_id", lambda root=None: build_id)
    monkeypatch.setattr(cli.tempfile, "gettempdir", lambda: str(tmp_path / "locks"))
    (tmp_path / "locks").mkdir()
    return build_id


@pytest.fixture
def opened(monkeypatch):
    urls = []
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: urls.append(url) or True)
    return urls


def _fake_ports(monkeypatch, health, available, ready=None):
    class SpawnList(list):
        pass

    spawns = SpawnList()
    cleanups = []
    states = {True: "current", False: "stale_build", None: "unreachable"}

    class FakeProcess:
        pass

    def probe(port, scope, build_id=None):
        value = health.get(port)
        return states.get(value, value)

    def spawn(port, scope=None):
        spawns.append(port)
        if ready is None:
            health[port] = "current"
        return FakeProcess(), {"instance": "child", "scope": scope}

    def wait(port, scope, build_id=None):
        if ready is not None:
            health[port] = ready
        return probe(port, scope, build_id)

    monkeypatch.setattr(cli, "_studio_health", probe, raising=False)
    monkeypatch.setattr(
        cli, "_port_available", lambda port: available.get(port, False), raising=False
    )
    monkeypatch.setattr(cli, "_spawn_server", spawn)
    monkeypatch.setattr(cli, "_wait_for_studio", wait, raising=False)
    monkeypatch.setattr(
        cli,
        "_cleanup_spawned",
        lambda process, record, scope: cleanups.append((process, record, scope)) or True,
    )
    spawns.cleanups = cleanups
    return spawns


def _scope(install, projects, exports):
    value = "\0".join(
        os.path.normcase(str(root.resolve())) for root in (install, projects, exports)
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
    exports = tmp_path / "exports"
    exports.mkdir()
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", projects)
    monkeypatch.setattr(server_mod, "REPO_ROOT", install)
    monkeypatch.setattr(server_mod, "EXPORTS_DIR", exports)
    monkeypatch.setattr(cli, "PROJECTS_DIR", projects)
    monkeypatch.setattr(cli, "REPO_ROOT", install)
    monkeypatch.setattr(cli, "EXPORTS_DIR", exports)

    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "app": "backlot"}
    assert response.headers["X-Backlot-Studio"] == "renderer-approval-v1"
    expected_scope = _scope(install, projects, exports)
    assert response.headers["X-Backlot-Scope"] == expected_scope
    assert cli._studio_scope() == expected_scope
    assert re.fullmatch(r"[0-9a-f]{64}", expected_scope)
    exposed = json.dumps(response.json()) + str(response.headers)
    assert str(projects) not in exposed
    assert str(install) not in exposed
    assert str(exports) not in exposed


@pytest.mark.parametrize("root_name", ["PROJECTS_DIR", "EXPORTS_DIR"])
def test_scope_changes_with_projects_or_exports_folder(tmp_path, monkeypatch, projects_root, root_name):
    original = cli._studio_scope()
    monkeypatch.setattr(cli, root_name, tmp_path / ("other-" + root_name.lower()))
    assert cli._studio_scope() != original


def test_server_identity_matches_cli_and_server_helpers(tmp_path):
    roots = [tmp_path / name for name in ("install", "projects", "exports")]
    expected = _scope(*roots)
    assert server_identity(*roots) == expected
    assert cli._studio_scope() == server_identity(cli.REPO_ROOT, cli.PROJECTS_DIR, cli.EXPORTS_DIR)


def test_health_requires_exact_capability_scope_and_backlot_payload(monkeypatch):
    scope = "a" * 64
    headers = {
        "X-Backlot-Studio": "renderer-approval-v1",
        "X-Backlot-Scope": scope,
        BUILD_HEADER: "a" * 64,
    }
    connections = _fake_health_response(
        monkeypatch, _FakeResponse(200, {"ok": True, "app": "backlot"}, headers)
    )

    assert cli._studio_health(4750, scope) == "current"
    assert connections[0]["host"] == "127.0.0.1"
    assert connections[0]["port"] == 4750
    assert connections[0]["request"][0:2] == ("GET", "/api/health")
    assert connections[0]["closed"] is True


@pytest.mark.parametrize(
    ("response", "scope", "expected"),
    [
        (_FakeResponse(200, {"ok": True, "app": "backlot"}), "a" * 64, "incompatible"),
        (
            _FakeResponse(
                200,
                {"ok": True, "app": "backlot"},
                {
                    "X-Backlot-Studio": "renderer-approval-v1",
                    "X-Backlot-Scope": "b" * 64,
                    BUILD_HEADER: "a" * 64,
                },
            ),
            "a" * 64,
            "wrong_scope",
        ),
        (
            _FakeResponse(
                200,
                {"ok": True, "app": "unrelated"},
                {"X-Backlot-Studio": "renderer-approval-v1", "X-Backlot-Scope": "a" * 64},
            ),
            "a" * 64,
            "incompatible",
        ),
        (
            _FakeResponse(302, {"ok": True, "app": "backlot"}, {"Location": "https://example.invalid"}),
            "a" * 64,
            "incompatible",
        ),
        (
            _FakeResponse(200, {"ok": True, "app": "other-service"}),
            "a" * 64,
            "unrelated",
        ),
    ],
)
def test_health_classifies_mismatched_unrelated_and_redirects_exactly(
    monkeypatch, response, scope, expected
):
    connections = _fake_health_response(monkeypatch, response)
    assert cli._studio_health(4750, scope) == expected
    assert len(connections) == 1


@pytest.mark.parametrize(
    "blocked_state",
    ["stale_build", "unidentified", "wrong_scope", "incompatible"],
)
def test_backlot_listener_blocks_fallback_without_spawn_or_browser(
    monkeypatch, projects_root, opened, capsys, blocked_state
):
    spawns = _fake_ports(
        monkeypatch,
        health={4750: blocked_state, 4751: "unreachable"},
        available={4750: False, 4751: True},
    )

    assert cli.cmd_studio("film") == 1
    assert spawns == []
    assert opened == []
    output = capsys.readouterr().out
    assert blocked_state in output
    assert "refusing to create another writer" in output
    assert "doctor" in output


def test_unrelated_http_service_allows_verified_free_alternate(
    monkeypatch, projects_root, opened
):
    spawns = _fake_ports(
        monkeypatch,
        health={4750: "unrelated", 4751: "unreachable"},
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
        cli,
        "_studio_health",
        lambda port, scope, build_id=None: {4750: "unrelated", 4751: "current"}[port],
        raising=False,
    )
    monkeypatch.setattr(
        cli, "_port_available", lambda port: port == 4750, raising=False
    )
    monkeypatch.setattr(cli, "_spawn_server", lambda port: pytest.fail("must reuse the running Studio"))

    assert cli.cmd_studio("film") == 0
    assert opened == ["http://127.0.0.1:4751/studio/film"]


def test_current_server_with_occupied_unidentified_alternate_fails_closed(
    monkeypatch, projects_root, opened, capsys
):
    spawns = _fake_ports(
        monkeypatch,
        health={4750: "current", 4751: "unreachable"},
        available={4750: False, 4751: False},
        ready="unreachable",
    )

    assert cli.cmd_studio("film") == 1
    assert spawns == []
    assert opened == []
    assert "occupied_unidentified" in capsys.readouterr().out


def test_compatible_default_still_checks_alternate_for_second_writer(monkeypatch, projects_root, opened):
    probes = []

    def health(port, scope, build_id=None):
        probes.append(port)
        return "current" if port == 4750 else "unreachable"

    monkeypatch.setattr(cli, "_studio_health", health, raising=False)
    monkeypatch.setattr(cli, "_port_available", lambda port: True, raising=False)
    monkeypatch.setattr(cli, "_spawn_server", lambda port: pytest.fail("must reuse default Studio"))

    assert cli.cmd_studio("film") == 0
    assert set(probes) == {4750, 4751}
    assert opened == ["http://127.0.0.1:4750/studio/film"]


def test_two_current_servers_fail_closed(monkeypatch, projects_root, opened, capsys):
    spawns = _fake_ports(
        monkeypatch,
        health={4750: "current", 4751: "current"},
        available={4750: False, 4751: False},
    )

    assert cli.cmd_studio("film") == 1
    assert spawns == []
    assert opened == []
    assert "multiple_current" in capsys.readouterr().out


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
    states = {4750: "unreachable", 4751: "unrelated"}

    def health(port, scope, build_id=None):
        return states[port]

    def wait(port, scope, build_id=None):
        states[port] = "current"
        return states[port]

    monkeypatch.setattr(cli, "_studio_health", health, raising=False)
    monkeypatch.setattr(cli, "_port_available", lambda port: False, raising=False)
    monkeypatch.setattr(cli, "_wait_for_studio", wait, raising=False)
    monkeypatch.setattr(cli, "_spawn_server", lambda port: pytest.fail("starting server must be reused"))

    assert cli.cmd_studio("film") == 0
    assert opened == ["http://127.0.0.1:4750/studio/film"]


def test_occupied_unidentified_port_is_not_bypassed_for_free_alternate(
    monkeypatch, projects_root, opened, capsys
):
    spawns = _fake_ports(
        monkeypatch,
        health={4750: "unreachable", 4751: "unreachable"},
        available={4750: False, 4751: True},
        ready="unreachable",
    )

    assert cli.cmd_studio("film") == 1
    assert spawns == []
    assert opened == []
    assert "occupied_unidentified" in capsys.readouterr().out


def test_port_that_becomes_occupied_is_awaited_before_spawn(
    monkeypatch, projects_root, opened
):
    states = {4750: "unreachable", 4751: "unreachable"}
    availability = {4750: True, 4751: True}
    checks = {4750: 0, 4751: 0}

    def health(port, scope, build_id=None):
        return states[port]

    def available(port):
        checks[port] += 1
        if port == 4750 and checks[port] > 1:
            availability[port] = False
        return availability[port]

    def wait(port, scope, build_id=None):
        states[port] = "current"
        return states[port]

    monkeypatch.setattr(cli, "_studio_health", health, raising=False)
    monkeypatch.setattr(cli, "_port_available", available, raising=False)
    monkeypatch.setattr(cli, "_wait_for_studio", wait, raising=False)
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
    monkeypatch.setattr(cli, "_studio_health", lambda port, scope, build_id=None: "unreachable", raising=False)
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
        health={4750: "unreachable", 4751: "unrelated"},
        available={4750: True, 4751: False},
        ready="unreachable",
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
    _fake_ports(
        monkeypatch,
        health={4750: "current", 4751: "unreachable"},
        available={4750: False, 4751: True},
    )

    assert cli.cmd_studio("film-1~draft") == 0
    assert opened == ["http://127.0.0.1:4750/studio/film-1~draft"]


def test_existing_open_command_keeps_board_url_convention(monkeypatch, projects_root, opened):
    _fake_ports(
        monkeypatch,
        health={4750: "current", 4751: "unreachable"},
        available={4750: False, 4751: True},
    )

    assert cli.cmd_open("film") == 0
    assert opened == ["http://127.0.0.1:4750/p/film"]


def test_open_also_refuses_to_create_second_writer(monkeypatch, projects_root, opened):
    spawns = _fake_ports(
        monkeypatch,
        health={4750: "stale_build", 4751: "unreachable"},
        available={4750: False, 4751: True},
    )

    assert cli.cmd_open("film") == 1
    assert spawns == []
    assert opened == []


@pytest.mark.parametrize("project_id", ["../film", "film?token=secret", "missing"])
def test_open_validates_project_before_probing(monkeypatch, projects_root, opened, project_id):
    monkeypatch.setattr(
        cli,
        "_studio_health",
        lambda *args, **kwargs: pytest.fail("invalid open project must fail before probing"),
        raising=False,
    )

    assert cli.cmd_open(project_id) in {1, 2}
    assert opened == []


def test_open_browser_refusal_returns_failure(monkeypatch, projects_root, capsys):
    _fake_ports(
        monkeypatch,
        health={4750: "current", 4751: "unreachable"},
        available={4750: False, 4751: True},
    )
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: False)

    assert cli.cmd_open("film") == 1
    assert "http://127.0.0.1:4750/p/film" in capsys.readouterr().out


def test_browser_refusal_returns_failure_with_safe_url(monkeypatch, projects_root, capsys):
    _fake_ports(
        monkeypatch,
        health={4750: "current", 4751: "unreachable"},
        available={4750: False, 4751: True},
    )
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: False)

    assert cli.cmd_studio("film") == 1
    output = capsys.readouterr().out
    assert "http://127.0.0.1:4750/studio/film" in output
    assert str(projects_root) not in output


def test_module_docstring_and_main_expose_studio_command(monkeypatch, projects_root):
    assert "python -m backlot studio <project-id>" in (cli.__doc__ or "")
    monkeypatch.setattr(cli, "cmd_studio", lambda project_id: 0 if project_id == "film" else 1, raising=False)
    assert cli.main(["studio", "film"]) == 0


def test_health_advertises_loaded_source_build(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", projects)

    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    with TestClient(
        server_mod.create_app(build_id="b" * 64), base_url="http://127.0.0.1:4750"
    ) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    assert response.headers[BUILD_HEADER] == "b" * 64


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        ("a" * 64, "current"),
        ("b" * 64, "stale_build"),
        (None, "unidentified"),
    ],
)
def test_health_distinguishes_current_stale_and_unknown_builds(monkeypatch, build, expected):
    headers = {
        "X-Backlot-Studio": "renderer-approval-v1",
        "X-Backlot-Scope": "c" * 64,
    }
    if build is not None:
        headers[BUILD_HEADER] = build
    _fake_health_response(
        monkeypatch, _FakeResponse(200, {"ok": True, "app": "backlot"}, headers)
    )

    detail = cli._studio_health_detail(4750, "c" * 64, "a" * 64)

    assert detail["state"] == expected
    health = cli._studio_health(4750, "c" * 64, "a" * 64)
    assert health == expected


@pytest.mark.parametrize("serving_build", ["b" * 64, None])
def test_stale_or_unknown_same_scope_build_blocks_another_writer(
    monkeypatch, projects_root, opened, current_build, serving_build
):
    scope = cli._studio_scope()
    headers = {
        "X-Backlot-Studio": cli.STUDIO_CAPABILITY,
        "X-Backlot-Scope": scope,
    }
    if serving_build is not None:
        headers[BUILD_HEADER] = serving_build

    response = _FakeResponse(200, {"ok": True, "app": "backlot"}, headers)
    _fake_health_response(monkeypatch, response)
    original_health = cli._studio_health

    def health(port, expected_scope, build_id):
        if port == 4751:
            return "unreachable"
        return original_health(port, expected_scope, build_id)

    monkeypatch.setattr(cli, "_studio_health", health)
    monkeypatch.setattr(cli, "_port_available", lambda port: port == 4751)
    spawns = []
    monkeypatch.setattr(cli, "_spawn_server", lambda port: spawns.append(port))

    assert cli.cmd_studio("film") == 1
    assert spawns == []
    assert opened == []


def test_backlot_marked_bad_payload_is_not_treated_as_unrelated(monkeypatch):
    headers = {
        "X-Backlot-Studio": cli.STUDIO_CAPABILITY,
        "X-Backlot-Scope": "c" * 64,
        BUILD_HEADER: "a" * 64,
    }
    _fake_health_response(
        monkeypatch,
        _FakeResponse(200, {"ok": True, "app": "backlot", "unexpected": True}, headers),
    )

    assert cli._studio_health(4750, "c" * 64, "a" * 64) == "incompatible"


def test_source_build_id_changes_with_runtime_source_and_ignores_projects(tmp_path):
    root = tmp_path / "install"
    for directory in ("backlot/ui", "schemas/artifacts", "pipeline_defs", "lib"):
        (root / directory).mkdir(parents=True)
    for relative in BUILD_FILES:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("initial", encoding="utf-8")
    (root / "backlot/server.py").write_text("initial", encoding="utf-8")
    (root / "backlot/ui/studio.js").write_text("initial", encoding="utf-8")
    (root / "schemas/artifacts/__init__.py").write_text("initial", encoding="utf-8")
    (root / "pipeline_defs/openmontage-studio.yaml").write_text("initial", encoding="utf-8")
    original = source_build_id(root)

    (root / "projects/film/checkpoint_script.json").parent.mkdir(parents=True)
    (root / "projects/film/checkpoint_script.json").write_text("pending", encoding="utf-8")
    assert source_build_id(root) == original

    (root / "backlot/server.py").write_text("changed", encoding="utf-8")
    assert source_build_id(root) != original


def test_windows_listener_parser_reports_pid_without_command_line(monkeypatch):
    output = (
        "  TCP    127.0.0.1:4750     0.0.0.0:0              LISTENING       1234\r\n"
        "  TCP    127.0.0.1:4751     0.0.0.0:0              LISTENING       5678\r\n"
        "  TCP    127.0.0.1:9999     127.0.0.1:4750         ESTABLISHED     9999\r\n"
    )
    monkeypatch.setattr(cli, "_run_read_only", lambda command, timeout=cli._DIAGNOSTIC_TIMEOUT_SECONDS, env=None: (0, output))

    assert cli._windows_listeners(4750) == [
        {
            "pid": 1234,
            "name": None,
            "executable": None,
            "backlot_command": None,
            "owner_error": None,
        }
    ]


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"Name": "python", "Id": 1234, "Path": None, "BacklotCommand": True, "CommandAvailable": True}, True),
        ({"Name": "python", "Id": 1234, "Path": None, "BacklotCommand": False, "CommandAvailable": True}, False),
        ({"Name": "python", "Id": 1234, "Path": None, "BacklotCommand": None, "CommandAvailable": False}, None),
    ],
)
def test_windows_owner_preserves_unknown_command_classification(monkeypatch, payload, expected):
    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(cli, "_windows_listeners", lambda port: [{
        "pid": 1234, "name": None, "executable": None, "backlot_command": None, "owner_error": None,
    }])
    calls = []

    def run(command, timeout=cli._DIAGNOSTIC_TIMEOUT_SECONDS, env=None):
        calls.append((command, env))
        return 0, json.dumps(payload)

    monkeypatch.setattr(cli, "_run_read_only", run)

    owners, note = cli._listener_owners(4750)

    assert owners[0]["backlot_command"] is expected
    assert note is None
    command, env = calls[0]
    assert "-Args" not in command
    assert "$args" not in command[4]
    assert "$env:BACKLOT_DIAGNOSTIC_PID" in command[4]
    assert env["BACKLOT_DIAGNOSTIC_PID"] == "1234"
    if payload["CommandAvailable"] is False:
        assert "not verified" in owners[0]["owner_error"]


def test_windows_owner_rejects_mismatched_returned_pid(monkeypatch):
    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(cli, "_windows_listeners", lambda port: [{
        "pid": 1234, "name": None, "executable": None, "backlot_command": None, "owner_error": None,
    }])
    monkeypatch.setattr(
        cli,
        "_run_read_only",
        lambda command, timeout=cli._DIAGNOSTIC_TIMEOUT_SECONDS, env=None: (
            0,
            json.dumps({"Name": "other", "Id": 9999, "Path": None, "BacklotCommand": True}),
        ),
    )

    owners, _ = cli._listener_owners(4750)

    assert owners[0]["name"] is None
    assert owners[0]["backlot_command"] is None
    assert "different PID" in owners[0]["owner_error"]


def test_diagnostic_timeout_is_bounded_above_observed_slow_windows_queries(monkeypatch):
    assert cli._DIAGNOSTIC_TIMEOUT_SECONDS == 10.0
    captured = {}

    def run(*args, **kwargs):
        captured.update(kwargs)
        return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(cli, "_read_only_executable", lambda command: "diagnostic")
    monkeypatch.setattr(cli.subprocess, "run", run)
    assert cli._run_read_only(["diagnostic"]) == (0, "")
    assert captured["timeout"] == 10.0


@pytest.mark.skipif(os.name != "nt", reason="requires Windows PowerShell")
def test_real_powershell_owner_query_binds_requested_pid(monkeypatch):
    monkeypatch.setattr(cli.os, "name", "nt")
    pid = os.getpid()
    monkeypatch.setattr(cli, "_windows_listeners", lambda port: [{
        "pid": pid, "name": None, "executable": None, "backlot_command": None, "owner_error": None,
    }])

    owners, note = cli._listener_owners(4750)

    assert note is None
    assert owners[0]["name"]
    assert owners[0]["owner_error"] is None
    assert owners[0]["backlot_command"] is False


def test_listener_query_failure_is_not_reported_as_no_listener(monkeypatch):
    monkeypatch.setattr(cli, "_windows_listeners", lambda port: None)
    monkeypatch.setattr(cli.os, "name", "nt")

    owners, note = cli._listener_owners(4750)

    assert owners == []
    assert "query unavailable" in note


def test_doctor_is_read_only_and_reports_stale_owner(monkeypatch, capsys, current_build):
    monkeypatch.setattr(cli, "_studio_ports", lambda: (4750,))
    monkeypatch.setattr(cli, "_studio_scope", lambda: "c" * 64)
    monkeypatch.setattr(
        cli,
        "_studio_health_detail",
        lambda port, scope, build_id: {
            "port": port,
            "state": "stale_build",
            "capability": cli.STUDIO_CAPABILITY,
            "scope": scope,
            "build": "b" * 64,
            "http_status": 200,
        },
    )
    monkeypatch.setattr(
        cli,
        "_listener_owners",
        lambda port: ([{
            "pid": 1234,
            "name": "python",
            "executable": str(Path("python.exe")),
            "backlot_command": True,
        }], None),
    )
    monkeypatch.setattr(cli, "_spawn_server", lambda port: pytest.fail("doctor must not spawn"))
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: pytest.fail("doctor must not open a browser"))
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("doctor must not spawn"))
    monkeypatch.setattr(cli.os, "kill", lambda *args: pytest.fail("doctor must not kill"), raising=False)

    assert cli.cmd_doctor() == 1
    output = capsys.readouterr().out
    assert "health=stale_build" in output
    assert "pid=1234" in output
    assert "bbbbbbbbbbbb" in output
    assert "aaaaaaaaaaaa" in output
    assert "preserve projects/" in output


def test_doctor_fails_when_current_server_has_stale_conflict(monkeypatch, capsys, current_build):
    monkeypatch.setattr(cli, "_studio_ports", lambda: (4750, 4751))
    monkeypatch.setattr(cli, "_studio_scope", lambda: "c" * 64)
    monkeypatch.setattr(
        cli,
        "_studio_health_detail",
        lambda port, scope, build_id: {
            "port": port,
            "state": "stale_build" if port == 4750 else "current",
            "capability": cli.STUDIO_CAPABILITY,
            "scope": scope,
            "build": "b" * 64 if port == 4750 else build_id,
            "http_status": 200,
        },
    )
    monkeypatch.setattr(cli, "_listener_owners", lambda port: ([], None))

    assert cli.cmd_doctor() == 1
    output = capsys.readouterr().out
    assert "health=current" in output
    assert "blocks launch" in output


def test_doctor_succeeds_with_one_current_server_and_free_alternate(monkeypatch, capsys, current_build):
    monkeypatch.setattr(cli, "_studio_ports", lambda: (4750, 4751))
    monkeypatch.setattr(cli, "_studio_scope", lambda: "c" * 64)
    monkeypatch.setattr(
        cli,
        "_studio_health_detail",
        lambda port, scope, build_id: {
            "port": port,
            "state": "current" if port == 4750 else "unreachable",
            "capability": cli.STUDIO_CAPABILITY if port == 4750 else None,
            "scope": scope if port == 4750 else None,
            "build": build_id if port == 4750 else None,
            "http_status": 200 if port == 4750 else None,
        },
    )
    monkeypatch.setattr(cli, "_listener_owners", lambda port: ([], None))
    monkeypatch.setattr(cli, "_port_available", lambda port: port == 4751)

    assert cli.cmd_doctor() == 0
    assert "health=current" in capsys.readouterr().out


def test_doctor_fails_for_current_server_and_unidentified_occupied_alternate(
    monkeypatch, capsys, current_build
):
    monkeypatch.setattr(cli, "_studio_ports", lambda: (4750, 4751))
    monkeypatch.setattr(cli, "_studio_scope", lambda: "c" * 64)
    monkeypatch.setattr(
        cli,
        "_studio_health_detail",
        lambda port, scope, build_id: {
            "port": port,
            "state": "current" if port == 4750 else "unreachable",
            "capability": cli.STUDIO_CAPABILITY if port == 4750 else None,
            "scope": scope if port == 4750 else None,
            "build": build_id if port == 4750 else None,
            "http_status": 200 if port == 4750 else None,
        },
    )
    monkeypatch.setattr(cli, "_listener_owners", lambda port: ([], None))
    monkeypatch.setattr(cli, "_port_available", lambda port: False)

    assert cli.cmd_doctor() == 1


def test_main_exposes_doctor_without_starting_server(monkeypatch):
    monkeypatch.setattr(cli, "cmd_doctor", lambda port: 0 if port == 4750 else 1)
    monkeypatch.setattr(cli, "_spawn_server", lambda port: pytest.fail("doctor must not spawn"))

    assert cli.main(["doctor", "--port", "4750"]) == 0


@pytest.mark.parametrize("value", ["", "abc", "0", "-1", "65536", "4750.5", "+4750"])
def test_invalid_environment_port_fails_without_probe_or_browser(
    monkeypatch, projects_root, opened, capsys, value
):
    monkeypatch.setenv("BACKLOT_PORT", value)
    monkeypatch.setattr(
        cli,
        "_studio_health",
        lambda *args, **kwargs: pytest.fail("invalid port must fail before probing"),
        raising=False,
    )
    monkeypatch.setattr(cli, "_spawn_server", lambda port: pytest.fail("invalid port must not spawn"))

    assert cli.cmd_studio("film") == 1
    assert opened == []
    assert "invalid BACKLOT_PORT" in capsys.readouterr().out


@pytest.mark.parametrize("port", [0, -1, 65536])
def test_invalid_serve_port_is_rejected_before_uvicorn(monkeypatch, capsys, port):
    class ForbiddenUvicorn:
        def run(self, *args, **kwargs):
            pytest.fail("uvicorn must not run")

    monkeypatch.setitem(sys.modules, "uvicorn", ForbiddenUvicorn())

    assert cli.cmd_serve(port) == 2
    assert "invalid serve port" in capsys.readouterr().out


def test_serve_loads_module_env_before_starting_uvicorn(monkeypatch, tmp_path):
    events = []
    env_root = tmp_path / "module"
    env_root.mkdir()
    (env_root / ".env").write_text(
        "A6_API=from-module-env\nAI33_API=from-module-env\nA6_API_PRESET=from-module-env\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "REPO_ROOT", env_root)
    monkeypatch.setenv("A6_API", "from-process")
    monkeypatch.delenv("AI33_API", raising=False)
    monkeypatch.delenv("A6_API_PRESET", raising=False)

    class FakeUvicorn:
        class Config:
            def __init__(self, app, **kwargs):
                self.app = app

        class Server:
            def __init__(self, config):
                self.config = config

            def run(self):
                events.append(("serve", os.environ.get("A6_API"), os.environ.get("AI33_API")))

    monkeypatch.setitem(sys.modules, "uvicorn", FakeUvicorn())

    assert cli.cmd_serve(4750) == 0
    assert events == [("serve", "from-process", "from-module-env")]
    assert os.environ["A6_API_PRESET"] == "from-module-env"


def test_main_rejects_invalid_serve_port(monkeypatch, capsys):
    monkeypatch.setattr(cli, "cmd_serve", lambda port: 0)

    assert cli.main(["serve", "--port", "70000"]) == 2
    assert "invalid serve port" in capsys.readouterr().out


def test_main_rejects_invalid_environment_serve_port(monkeypatch, capsys):
    monkeypatch.setenv("BACKLOT_PORT", "invalid")
    monkeypatch.setattr(cli, "cmd_serve", lambda port: pytest.fail("invalid environment port must not serve"))

    assert cli.main(["serve"]) == 2
    assert "invalid serve port" in capsys.readouterr().out


def test_launch_lock_contention_fails_without_probe_spawn_or_browser(
    monkeypatch, projects_root, opened, capsys
):
    @contextlib.contextmanager
    def busy_lock(scope):
        raise cli.LaunchLockUnavailable("busy")
        yield

    monkeypatch.setattr(cli, "_studio_launch_lock", busy_lock)
    monkeypatch.setattr(
        cli,
        "_studio_health",
        lambda *args, **kwargs: pytest.fail("contended launch must not probe"),
        raising=False,
    )
    monkeypatch.setattr(cli, "_spawn_server", lambda port: pytest.fail("contended launch must not spawn"))

    assert cli.cmd_studio("film") == 1
    assert opened == []
    assert "launch lock" in capsys.readouterr().out


def test_launch_lock_excludes_another_process(monkeypatch, tmp_path):
    lock_dir = tmp_path / "shared-locks"
    lock_dir.mkdir()
    monkeypatch.setattr(cli.tempfile, "gettempdir", lambda: str(lock_dir))
    scope = "d" * 64
    module_root = Path(cli.__file__).resolve().parent.parent
    script = textwrap.dedent(
        """
        import sys
        from backlot import __main__ as cli
        cli.tempfile.gettempdir = lambda: sys.argv[1]
        try:
            with cli._studio_launch_lock(sys.argv[2]):
                print("acquired")
        except cli.LaunchLockUnavailable:
            print("busy")
        """
    )
    with cli._studio_launch_lock(scope):
        result = subprocess.run(
            [sys.executable, "-c", script, str(lock_dir), scope],
            cwd=module_root,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "busy"
