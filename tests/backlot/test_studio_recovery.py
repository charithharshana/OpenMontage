import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backlot import __main__ as cli
from backlot import server as server_mod


SCOPE = "a" * 64
BUILD = "b" * 64
INSTANCE = "c" * 32
TOKEN = "t" * 43


def _record():
    return {
        "version": 1,
        "scope": SCOPE,
        "instance": INSTANCE,
        "recovery_token": TOKEN,
        "port": 4750,
        "pid": 1234,
        "start_identity": "start-1",
        "executable": str(Path(sys_executable()).resolve()),
        "command_line": f'"{sys_executable()}" -m backlot serve --port 4750',
    }


def sys_executable():
    return sys.executable


@pytest.fixture
def projects_root(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    exports = tmp_path / "exports"
    (projects / "film").mkdir(parents=True)
    exports.mkdir()
    monkeypatch.setattr(cli, "PROJECTS_DIR", projects)
    monkeypatch.setattr(cli, "EXPORTS_DIR", exports)
    monkeypatch.setattr(cli, "REPO_ROOT", tmp_path)
    return projects


@pytest.fixture
def opened(monkeypatch):
    urls = []
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: urls.append(url) or True)
    return urls


def _detail(**overrides):
    detail = {
        "state": "stale_build",
        "http_status": 200,
        "instance": INSTANCE,
        "launcher_owned": True,
        "active_operations": 0,
        "paid_unknown": False,
        "work_active": False,
    }
    detail.update(overrides)
    return detail


def _verified_recovery_mocks(monkeypatch, record=None, detail=None):
    record = record or _record()
    monkeypatch.setattr(cli, "_read_registry", lambda scope: record)
    monkeypatch.setattr(cli, "_record_matches_process", lambda candidate: True)
    monkeypatch.setattr(
        cli,
        "_listener_owners",
        lambda port: ([{"pid": record["pid"], "backlot_command": True}], None),
    )
    monkeypatch.setattr(
        cli,
        "_studio_health_detail",
        lambda port, scope, build_id: detail or _detail(),
    )
    return record


def test_exact_verified_idle_stale_server_is_recovered_and_launch_retries(monkeypatch):
    record = _verified_recovery_mocks(monkeypatch)
    requests = []

    class Response:
        status = 200

        def read(self, limit):
            return json.dumps({"ok": True, "instance": INSTANCE}).encode()

    class Connection:
        def __init__(self, host, port, timeout):
            requests.append((host, port, timeout))

        def request(self, method, path, headers):
            requests.append((method, path, headers))

        def getresponse(self):
            return Response()

        def close(self):
            pass

    monkeypatch.setattr(cli.http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(cli, "_process_identity", lambda pid: None)
    monkeypatch.setattr(cli, "_process_exists", lambda pid: False)
    listeners = iter([
        ([{"pid": record["pid"], "backlot_command": True}], None),
        ([], None),
    ])
    monkeypatch.setattr(cli, "_listener_owners", lambda port: next(listeners))
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)
    removed = []
    monkeypatch.setattr(cli, "_remove_registry", lambda scope, instance: removed.append((scope, instance)))

    assert cli._recover_owned_stale(4750, SCOPE, BUILD) == "recovered"
    assert requests[1][0:2] == ("POST", "/api/backlot/recovery")
    assert requests[1][2][cli.RECOVERY_HEADER] == TOKEN
    assert removed == [(SCOPE, INSTANCE)]
    assert record["pid"] == 1234


@pytest.mark.parametrize(
    "detail",
    [
        _detail(launcher_owned=False),
        _detail(instance="d" * 32),
        _detail(active_operations=1),
        _detail(paid_unknown=True),
        _detail(work_active=True),
        _detail(active_operations=None),
    ],
)
def test_busy_unknown_manual_or_mismatched_health_is_never_stopped(monkeypatch, detail):
    _verified_recovery_mocks(monkeypatch, detail=detail)

    def forbidden(*args, **kwargs):
        pytest.fail("unverified server must not receive a shutdown request")

    monkeypatch.setattr(cli.http.client, "HTTPConnection", forbidden)
    assert cli._request_studio_stop(4750, _record(), detail) is False


def test_pid_start_identity_executable_or_command_mismatch_blocks_recovery(monkeypatch):
    record = _record()
    identity = dict(record)
    monkeypatch.setattr(cli, "_process_identity", lambda pid: identity)
    monkeypatch.setattr(
        cli.http.client,
        "HTTPConnection",
        lambda *args, **kwargs: pytest.fail("mismatched process must not be contacted"),
    )
    for field, value in [
        ("start_identity", "reused-pid"),
        ("executable", "C:\\other\\python.exe"),
        ("command_line", "python -m other serve --port 4750"),
    ]:
        changed = dict(record)
        changed[field] = value
        assert cli._record_matches_process(changed) is False


def test_listener_owner_mismatch_or_query_failure_blocks_recovery(monkeypatch):
    record = _verified_recovery_mocks(monkeypatch)
    monkeypatch.setattr(cli, "_listener_owners", lambda port: ([{"pid": 9999, "backlot_command": True}], None))
    assert cli._request_studio_stop(4750, record, _detail()) is False
    monkeypatch.setattr(cli, "_listener_owners", lambda port: ([], "owner query failed"))
    assert cli._request_studio_stop(4750, record, _detail()) is False


def test_graceful_window_covers_normal_sse_heartbeat_and_remains_bounded(monkeypatch):
    assert cli._UVICORN_GRACEFUL_TIMEOUT_SECONDS > server_mod.SSE_HEARTBEAT_SECONDS
    assert cli._UVICORN_GRACEFUL_TIMEOUT_SECONDS == 20.0
    assert cli._STOP_TIMEOUT_SECONDS == 25.0
    record = _record()
    monkeypatch.setattr(cli, "_read_registry", lambda scope: record)
    monkeypatch.setattr(cli, "_studio_health_detail", lambda *args: _detail())
    monkeypatch.setattr(cli, "_request_studio_stop", lambda *args: True)
    monkeypatch.setattr(cli, "_process_identity", lambda pid: {"pid": pid})
    monkeypatch.setattr(cli, "_process_exists", lambda pid: True)
    monkeypatch.setattr(cli, "_listener_owners", lambda port: ([], None))
    clock = iter([0.0, 24.9, 25.1])
    monkeypatch.setattr(cli.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)
    assert cli._recover_owned_stale(4750, SCOPE, BUILD) == "recovery_timeout"


def test_identity_query_failure_is_not_proof_of_process_exit(monkeypatch):
    record = _record()
    monkeypatch.setattr(cli, "_read_registry", lambda scope: record)
    monkeypatch.setattr(cli, "_studio_health_detail", lambda *args: _detail())
    monkeypatch.setattr(cli, "_request_studio_stop", lambda *args: True)
    monkeypatch.setattr(cli, "_process_identity", lambda pid: None)
    monkeypatch.setattr(cli, "_process_exists", lambda pid: None)
    monkeypatch.setattr(cli, "_listener_owners", lambda port: ([], None))
    monkeypatch.setattr(
        cli.time,
        "monotonic",
        iter([0.0, cli._STOP_TIMEOUT_SECONDS + 1.0]).__next__,
    )

    assert cli._recover_owned_stale(4750, SCOPE, BUILD) == "recovery_timeout"


def test_launch_recovers_verified_stale_then_spawns_current_server(monkeypatch):
    probes = iter([
        {4750: "stale_build", 4751: "unreachable"},
        {4750: "unreachable", 4751: "unreachable"},
    ])
    current = {"state": None}

    def health(port, scope, build_id):
        if port == 4750:
            current["state"] = next(probes)
        return current["state"][port]

    monkeypatch.setattr(cli, "_studio_health", health)
    monkeypatch.setattr(cli, "_recover_owned_stale", lambda port, scope, build_id: "recovered")
    monkeypatch.setattr(cli, "_port_available", lambda port: True)

    assert cli._select_studio_port(SCOPE, (4750, 4751), BUILD) == (4750, False, None)


def test_launch_preserves_active_stale_blocker(monkeypatch):
    monkeypatch.setattr(cli, "_studio_health", lambda *args: "stale_build")
    monkeypatch.setattr(cli, "_recover_owned_stale", lambda *args: "recovery_refused")
    monkeypatch.setattr(cli, "_port_available", lambda port: True)

    assert cli._select_studio_port(SCOPE, (4750,), BUILD) == (None, False, "recovery_refused")


def test_registry_rejects_wrong_scope_and_malformed_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.tempfile, "gettempdir", lambda: str(tmp_path))
    record = _record()
    cli._write_registry(SCOPE, record)
    assert cli._read_registry(SCOPE) == record
    assert cli._read_registry("b" * 64) is None
    changed = dict(record, start_identity=123)
    cli._write_registry(SCOPE, changed)
    assert cli._read_registry(SCOPE) is None


def test_failed_readiness_cleans_up_only_the_new_child(monkeypatch, projects_root, opened, capsys):
    process = SimpleNamespace(pid=4321)
    record = _record()
    record["pid"] = process.pid
    cleanups = []
    monkeypatch.setattr(cli, "_studio_health", lambda *args: "unreachable")
    monkeypatch.setattr(cli, "_port_available", lambda port: True)
    monkeypatch.setattr(cli, "_spawn_server", lambda port, scope: (process, record))
    monkeypatch.setattr(cli, "_wait_for_studio", lambda *args: "unreachable")
    monkeypatch.setattr(cli, "_cleanup_spawned", lambda child, saved, scope: cleanups.append((child, saved, scope)) or True)

    assert cli.cmd_studio("film") == 1
    assert opened == []
    assert cleanups == [(process, record, cli._studio_scope())]
    assert "no browser opened" in capsys.readouterr().out


def test_verification_exception_also_cleans_up_new_child(monkeypatch, projects_root, opened):
    process = SimpleNamespace(pid=4321)
    record = _record()
    cleanups = []
    monkeypatch.setattr(cli, "_studio_health", lambda *args: "unreachable")
    monkeypatch.setattr(cli, "_port_available", lambda port: True)
    monkeypatch.setattr(cli, "_spawn_server", lambda port, scope: (process, record))
    monkeypatch.setattr(cli, "_wait_for_studio", lambda *args: (_ for _ in ()).throw(RuntimeError("probe failed")))
    monkeypatch.setattr(cli, "_cleanup_spawned", lambda child, saved, scope: cleanups.append(child) or True)

    assert cli.cmd_studio("film") == 1
    assert cleanups == [process]
    assert opened == []


@pytest.mark.parametrize(
    "detail",
    [
        _detail(state="current", active_operations=1),
        _detail(state="current", paid_unknown=True),
        _detail(state="current", work_active=True),
        _detail(state="current", launcher_owned=False),
        _detail(state="current", instance="d" * 32),
    ],
)
def test_failed_readiness_cleanup_does_not_stop_active_or_uncertain_responsive_child(monkeypatch, detail):
    process = SimpleNamespace(pid=1234, poll=lambda: None)
    monkeypatch.setattr(cli, "_studio_health_detail", lambda *args: detail)

    def forbidden(*args, **kwargs):
        pytest.fail("active or uncertain child must not receive a stop request")

    monkeypatch.setattr(cli, "_request_studio_stop", forbidden)
    assert cli._cleanup_spawned(process, _record(), SCOPE) is False


def test_failed_readiness_cleanup_uses_authenticated_idle_shutdown(monkeypatch):
    process = SimpleNamespace(pid=1234, poll=lambda: 0)
    record = _record()
    removed = []
    monkeypatch.setattr(cli, "_studio_health_detail", lambda *args: _detail(state="current"))
    monkeypatch.setattr(cli, "_request_studio_stop", lambda *args, **kwargs: True)
    monkeypatch.setattr(cli, "_remove_registry", lambda scope, instance: removed.append((scope, instance)))

    assert cli._cleanup_spawned(process, record, SCOPE) is True
    assert removed == [(SCOPE, INSTANCE)]


def test_unresponsive_new_child_cleanup_is_bounded_and_identity_checked(monkeypatch):
    events = []

    class Process:
        returncode = None

        def poll(self):
            return self.returncode

        def send_signal(self, signal):
            events.append(("signal", signal))

        def wait(self, timeout):
            events.append(("wait", timeout))
            raise subprocess.TimeoutExpired("child", timeout)

        def kill(self):
            events.append(("kill",))
            self.returncode = 1

    process = Process()
    record = _record()
    monkeypatch.setattr(
        cli,
        "_studio_health_detail",
        lambda *args: {"http_status": None, "state": "unreachable"},
    )
    monkeypatch.setattr(cli, "_record_matches_process", lambda candidate: True)
    monkeypatch.setattr(cli.os, "name", "nt")
    removed = []
    monkeypatch.setattr(cli, "_remove_registry", lambda scope, instance: removed.append((scope, instance)))

    assert cli._cleanup_spawned(process, record, SCOPE) is True
    assert events[0] == ("signal", cli.signal.CTRL_BREAK_EVENT)
    assert ("kill",) in events
    assert removed == [(SCOPE, INSTANCE)]


def test_new_child_cleanup_never_kills_after_identity_changes(monkeypatch):
    class Process:
        returncode = None

        def poll(self):
            return self.returncode

        def send_signal(self, signal):
            pass

        def wait(self, timeout):
            raise subprocess.TimeoutExpired("child", timeout)

        def kill(self):
            raise AssertionError("reused PID must never be killed")

    checks = iter([True, False])
    monkeypatch.setattr(cli, "_record_matches_process", lambda record: next(checks))
    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(cli, "_studio_health_detail", lambda *args: {"http_status": None})
    assert cli._cleanup_spawned(Process(), _record(), SCOPE) is False


def test_spawn_registry_failure_attempts_authenticated_child_cleanup(monkeypatch):
    process = SimpleNamespace(pid=4321, poll=lambda: None)
    cleaned = []
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(cli, "_process_identity", lambda pid: {
        "pid": pid,
        "start_identity": "start",
        "executable": "python",
        "command_line": "python -m backlot serve --port 4750",
    })
    monkeypatch.setattr(cli, "_write_registry", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
    monkeypatch.setattr(cli, "_cleanup_spawned", lambda child, record, scope: cleaned.append((child, record, scope)) or False)

    with pytest.raises(OSError, match="disk full"):
        cli._spawn_server(4750, SCOPE)
    assert len(cleaned) == 1
    assert cleaned[0][0] is process
    assert cleaned[0][2] == SCOPE


def test_spawn_failure_preserves_registry_when_child_cleanup_fails(monkeypatch):
    process = SimpleNamespace(pid=4321, poll=lambda: None)
    removed = []
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(cli, "_process_identity", lambda pid: {
        "pid": pid,
        "start_identity": "start",
        "executable": "python",
        "command_line": "python -m backlot serve --port 4750",
    })
    monkeypatch.setattr(cli, "_write_registry", lambda *args: None)
    monkeypatch.setattr(cli, "_read_registry", lambda scope: _record())
    monkeypatch.setattr(cli, "_cleanup_spawned", lambda child, record, scope: False)
    monkeypatch.setattr(cli, "_remove_registry", lambda *args: removed.append(args))

    with pytest.raises(RuntimeError, match="registry failed"):
        def fail_write(scope, record):
            raise RuntimeError("registry failed")
        monkeypatch.setattr(cli, "_write_registry", fail_write)
        cli._spawn_server(4750, SCOPE)
    assert removed == []


def test_launch_does_not_recover_when_alternate_port_is_unknown(monkeypatch):
    states = {4750: "stale_build", 4751: "unreachable"}
    monkeypatch.setattr(cli, "_studio_health", lambda port, *args: states[port])
    monkeypatch.setattr(cli, "_port_available", lambda port: False)

    def forbidden(*args):
        pytest.fail("must not stop a server without a verified destination")

    monkeypatch.setattr(cli, "_recover_owned_stale", forbidden)
    assert cli._select_studio_port(SCOPE, (4750, 4751), BUILD) == (
        None,
        False,
        "occupied_unidentified",
    )


def test_paid_call_does_not_infer_outcome_from_generic_failure():
    from backlot.studio_api import _paid_call

    async def exercise():
        request = SimpleNamespace(state=SimpleNamespace())
        failed = await _paid_call(request, lambda: SimpleNamespace(success=False))
        assert failed.success is False
        assert not hasattr(request.state, "paid_outcome_unknown")

        with pytest.raises(RuntimeError, match="validation failed"):
            await _paid_call(request, lambda: (_ for _ in ()).throw(RuntimeError("validation failed")))
        assert not hasattr(request.state, "paid_outcome_unknown")

    asyncio.run(exercise())


def test_paid_call_marks_only_an_open_paid_post_unknown(tmp_path):
    from backlot.studio_api import _paid_call
    from lib.paid_outcomes import PaidOutcomeLedger, reset_current_ledger, set_current_ledger, paid_post_started

    async def exercise():
        ledger = PaidOutcomeLedger(tmp_path / "paid-outcomes.json")
        token = set_current_ledger(ledger)
        try:
            request = SimpleNamespace(state=SimpleNamespace())

            def ambiguous():
                paid_post_started("a6", "image_generation")
                return SimpleNamespace(success=False)

            result = await _paid_call(request, ambiguous)
            assert result.success is False
            assert request.state.paid_outcome_unknown is True
            assert ledger.has_unknown() is True
        finally:
            reset_current_ledger(token)

    asyncio.run(exercise())


def test_unexpected_endpoint_exception_finalizes_open_paid_post(tmp_path):
    from fastapi.testclient import TestClient
    from lib.paid_outcomes import paid_post_started

    app = server_mod.create_app(paid_outcome_path=tmp_path / "paid-outcomes.json")

    @app.post("/api/studio/test-ambiguous")
    async def ambiguous():
        paid_post_started("a6", "image_generation")
        raise RuntimeError("unexpected")

    with TestClient(app, base_url="http://127.0.0.1:4750", raise_server_exceptions=False) as client:
        response = client.post(
            "/api/studio/test-ambiguous",
            headers={"X-Backlot-Token": server_mod.local_guard.SESSION_TOKEN},
        )
    assert response.status_code == 500
    assert app.state.paid_outcomes.has_unknown() is True
    restarted = server_mod.create_app(paid_outcome_path=tmp_path / "paid-outcomes.json")
    assert restarted.state.activity.snapshot() == (0, True)
    assert restarted.state.activity.begin_recovery() is False


def test_only_actual_paid_post_creates_durable_unknown_and_survives_restart(tmp_path):
    from lib.paid_outcomes import PaidOutcomeLedger

    path = tmp_path / "paid-outcomes.json"
    ledger = PaidOutcomeLedger(path)
    tracker = server_mod.ActivityTracker(ledger)
    assert tracker.snapshot() == (0, False)
    assert tracker.begin_recovery() is True

    ledger = PaidOutcomeLedger(path)
    operation_id = ledger.begin("a6", "image_generation")
    ledger.finish(operation_id, "unknown")
    restarted = server_mod.ActivityTracker(PaidOutcomeLedger(path))
    assert restarted.snapshot() == (0, True)
    assert restarted.begin_recovery() is False
    assert path.is_file()


def test_duplicate_legacy_unknown_finish_does_not_create_duplicate_markers(tmp_path):
    from lib.paid_outcomes import PaidOutcomeLedger

    path = tmp_path / "paid-outcomes.json"
    ledger = PaidOutcomeLedger(path)
    tracker = server_mod.ActivityTracker(ledger)
    tracker.start()
    tracker.finish(paid_unknown=True)
    tracker.start()
    tracker.finish(paid_unknown=True)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert len(payload["operations"]) == 1
    assert server_mod.ActivityTracker(PaidOutcomeLedger(path)).snapshot() == (0, True)


def test_pending_paid_post_is_durable_and_definitive_results_do_not_block(tmp_path):
    from lib.paid_outcomes import PaidOutcomeLedger

    path = tmp_path / "paid-outcomes.json"
    ledger = PaidOutcomeLedger(path)
    pending = ledger.begin("ai33", "voice_generation")
    restarted = server_mod.ActivityTracker(PaidOutcomeLedger(path))
    assert restarted.snapshot() == (0, True)
    assert restarted.begin_recovery() is False

    ledger.finish(pending, "rejected")
    assert server_mod.ActivityTracker(PaidOutcomeLedger(path)).begin_recovery() is True

    tracker = server_mod.ActivityTracker(PaidOutcomeLedger(path))
    resolved = ledger.begin("a6", "image_generation")
    ledger.finish(resolved, "resolved")
    assert tracker.snapshot() == (0, False)


@pytest.mark.skipif(os.name != "nt", reason="Windows listener identity regression")
@pytest.mark.parametrize("hold_sse", [False, True], ids=["without-sse", "with-open-sse"])
def test_live_windows_spawn_and_graceful_recovery(tmp_path, monkeypatch, hold_sse):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    projects = tmp_path / "projects"
    exports = tmp_path / "exports"
    projects.mkdir()
    exports.mkdir()
    monkeypatch.setenv("OPENMONTAGE_PROJECTS_DIR", str(projects))
    monkeypatch.setenv("OPENMONTAGE_EXPORTS_DIR", str(exports))
    monkeypatch.setattr(cli, "PROJECTS_DIR", projects)
    monkeypatch.setattr(cli, "EXPORTS_DIR", exports)
    monkeypatch.setattr(cli, "REPO_ROOT", Path(cli.__file__).resolve().parent.parent)
    scope = cli._studio_scope()
    monkeypatch.setattr(
        cli,
        "_registry_path",
        lambda value: tmp_path / f"backlot-instance-{value}.json",
    )
    process = None
    record = None
    sse_response = []
    sse_ready = threading.Event()
    sse_errors = []

    def open_sse():
        try:
            response = urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/library/events", timeout=30
            )
            sse_response.append(response)
            response.readline()
            sse_ready.set()
            response.readline()
        except Exception as exc:
            sse_errors.append(exc)
            sse_ready.set()

    try:
        process, record = cli._spawn_server(port, scope)
        assert cli._wait_for_studio(port, scope) == "current"
        assert cli._record_matches_process(record)
        listeners, owner_error = cli._listener_owners(port)
        assert owner_error is None
        assert len(listeners) == 1
        assert listeners[0]["pid"] == process.pid
        assert listeners[0]["backlot_command"] is True
        sse_thread = None
        if hold_sse:
            sse_thread = threading.Thread(target=open_sse, daemon=True)
            sse_thread.start()
            assert sse_ready.wait(timeout=10), "SSE client did not connect"
            assert not sse_errors, sse_errors
            assert sse_response, "SSE response was not retained"
        detail = cli._studio_health_detail(port, scope, "0" * 64)
        assert detail["state"] == "stale_build"
        recovery = cli._recover_owned_stale(port, scope, "0" * 64)
        assert recovery == "recovered", {
            "detail": detail,
            "instance_matches": detail.get("instance") == record.get("instance"),
            "record_matches": cli._record_matches_process(record),
        }
        process.wait(timeout=10)
        assert process.returncode == 0
        assert not cli._registry_path(scope).exists()
    finally:
        for response in sse_response:
            response.close()
        if process is not None and process.poll() is None:
            assert cli._cleanup_spawned(process, record, scope)
        if record is not None:
            cli._remove_registry(scope, record["instance"])


def _client(monkeypatch, tmp_path, status="awaiting_human", owned=True):
    projects = tmp_path / "projects"
    project = projects / "film"
    project.mkdir(parents=True, exist_ok=True)
    (project / "checkpoint_script.json").write_text(json.dumps({"status": status}))
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", projects)
    monkeypatch.setattr(server_mod, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(server_mod, "EXPORTS_DIR", tmp_path / "exports")

    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    app = server_mod.create_app(
        build_id=BUILD,
        instance_id=INSTANCE,
        launcher_owned=owned,
        recovery_token=TOKEN,
    )
    app.state.uvicorn_server = SimpleNamespace(should_exit=False)
    return TestClient(app, base_url="http://127.0.0.1:4750"), app


def test_health_reports_instance_ownership_and_idle_review_state(monkeypatch, tmp_path):
    client, app = _client(monkeypatch, tmp_path)
    with client:
        response = client.get("/api/health")
        assert response.headers[cli.INSTANCE_HEADER] == INSTANCE
        assert response.headers[cli.LAUNCHER_OWNED_HEADER] == "1"
        assert response.headers[cli.ACTIVE_OPERATIONS_HEADER] == "0"
        assert response.headers[cli.PAID_UNKNOWN_HEADER] == "0"
        assert response.headers[cli.WORK_ACTIVE_HEADER] == "0"
        shutdown = client.post("/api/backlot/recovery", headers={cli.RECOVERY_HEADER: TOKEN})
        assert shutdown.status_code == 200
        assert app.state.uvicorn_server.should_exit is True


def test_active_checkpoint_and_unknown_paid_outcome_block_recovery(monkeypatch, tmp_path):
    client, app = _client(monkeypatch, tmp_path, status="in_progress")
    with client:
        assert client.get("/api/health").headers[cli.WORK_ACTIVE_HEADER] == "1"
        assert client.post("/api/backlot/recovery", headers={cli.RECOVERY_HEADER: TOKEN}).status_code == 409
    operation_id = app.state.activity.paid_post_started()
    app.state.activity.paid_post_finished(operation_id, "unknown")
    with client:
        assert client.get("/api/health").headers[cli.PAID_UNKNOWN_HEADER] == "1"
        assert client.post("/api/backlot/recovery", headers={cli.RECOVERY_HEADER: TOKEN}).status_code == 409
        assert app.state.uvicorn_server.should_exit is False


def test_manual_server_and_bad_recovery_token_are_rejected(monkeypatch, tmp_path):
    client, app = _client(monkeypatch, tmp_path, owned=False)
    with client:
        assert client.post("/api/backlot/recovery", headers={cli.RECOVERY_HEADER: TOKEN}).status_code == 404
    client, app = _client(monkeypatch, tmp_path)
    with client:
        assert client.post("/api/backlot/recovery", headers={cli.RECOVERY_HEADER: "wrong"}).status_code == 404
        assert app.state.uvicorn_server.should_exit is False
