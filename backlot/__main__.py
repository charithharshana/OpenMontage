"""Backlot CLI.

    python -m backlot open [project-id]   # start server if needed, open browser
    python -m backlot simple <project-id> [title] # create/resume without Studio or a server
    python -m backlot studio <project-id> # open the updated Studio for a project
    python -m backlot doctor [--port N]   # inspect listeners and builds; change nothing
    python -m backlot serve [--port N]    # run the server in the foreground

``open`` is idempotent and non-fatal by design: agents call it at pipeline
initialization and must continue non-Studio production even if it fails. It
uses the same verified capability, scope, and source-build checks as ``studio``.

``studio`` validates a URL-safe project id and opens ``/studio/<project-id>``.
It probes only loopback on the configured port (default 4750) and the next
candidate (default 4751). A server is reused only when its health response
identifies the renderer-approval capability, the same installation, projects
and exports scope, and the same source build. The scope and build markers are
SHA-256 hashes, not paths, tokens, or secrets. Any responsive Backlot listener
that is not an exact current match blocks launching, including unknown or
wrong-scope servers, so fallback cannot create two writers for one scope. One
stale server is stopped only when its launcher registry record, listener PID,
process start identity, executable, command, instance, and idle health all
match exactly. Only a positively unrelated HTTP service or a verified free port
can use the next candidate. If launch is blocked, no browser opens and no
process is killed.

``doctor`` performs the same loopback health probes, inspects listener owners
where the operating system permits, and prints recovery steps. It never starts
or stops a process, opens a browser, or writes project/checkpoint state.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path

from backlot import (
    ACTIVE_OPERATIONS_HEADER,
    BUILD_HEADER,
    DEFAULT_PORT,
    INSTANCE_HEADER,
    LAUNCHER_OWNED_HEADER,
    PAID_UNKNOWN_HEADER,
    RECOVERY_HEADER,
    WORK_ACTIVE_HEADER,
    server_identity,
    source_build_id,
)
from lib.paths import EXPORTS_DIR, PROJECTS_DIR, REPO_ROOT

STUDIO_CAPABILITY = "renderer-approval-v1"
STUDIO_HEADER = "X-Backlot-Studio"
SCOPE_HEADER = "X-Backlot-Scope"
_MAX_HEALTH_BYTES = 4096
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9._~-]+$")
_STUDIO_LAUNCH_LOCK = threading.Lock()
_BLOCKING_HEALTH_STATES = {
    "stale_build",
    "wrong_scope",
    "incompatible",
    "unidentified",
    "occupied_unidentified",
}
_REGISTRY_VERSION = 1
_DIAGNOSTIC_TIMEOUT_SECONDS = 10.0
_UVICORN_GRACEFUL_TIMEOUT_SECONDS = 20.0
_STOP_TIMEOUT_SECONDS = _UVICORN_GRACEFUL_TIMEOUT_SECONDS + 5.0


class LaunchLockUnavailable(RuntimeError):
    pass


class InvalidPort(ValueError):
    pass


def _valid_port(value: object) -> int:
    if isinstance(value, bool):
        raise InvalidPort("port must be an integer from 1 to 65535")
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise InvalidPort("port must be an integer from 1 to 65535") from exc
    if isinstance(value, float) and not value.is_integer():
        raise InvalidPort("port must be an integer from 1 to 65535")
    if isinstance(value, str) and not re.fullmatch(r"[0-9]+", value.strip()):
        raise InvalidPort("port must be an integer from 1 to 65535")
    if not 1 <= port <= 65535:
        raise InvalidPort("port must be an integer from 1 to 65535")
    return port


def _port() -> int:
    return _valid_port(os.environ.get("BACKLOT_PORT", DEFAULT_PORT))


def _studio_scope() -> str:
    return server_identity(REPO_ROOT, PROJECTS_DIR, EXPORTS_DIR)


def _recovery_identity_complete(detail: dict) -> bool:
    return (
        isinstance(detail.get("instance"), str)
        and bool(re.fullmatch(r"[0-9a-f]{32}", detail["instance"]))
        and detail.get("launcher_owned") in {True, False}
        and isinstance(detail.get("active_operations"), int)
        and detail.get("paid_unknown") in {True, False}
        and detail.get("work_active") in {True, False}
    )


def _health_count(value: str | None) -> int | None:
    if value is None or not re.fullmatch(r"[0-9]+", value):
        return None
    return int(value)


def _health_bool(value: str | None) -> bool | None:
    return {"1": True, "0": False}.get(value)


def _studio_health_detail(port: int, scope: str, build_id: str) -> dict:
    detail = {
        "port": port,
        "state": "unreachable",
        "capability": None,
        "scope": None,
        "build": None,
        "http_status": None,
        "instance": None,
        "launcher_owned": None,
        "active_operations": None,
        "paid_unknown": None,
        "work_active": None,
    }
    connection = None
    try:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=1.5)
        connection.request(
            "GET",
            "/api/health",
            headers={
                "Host": f"127.0.0.1:{port}",
                "Accept": "application/json",
                "Connection": "close",
            },
        )
        response = connection.getresponse()
        detail["http_status"] = response.status
        body = response.read(_MAX_HEALTH_BYTES + 1)
        detail["capability"] = response.getheader(STUDIO_HEADER)
        detail["scope"] = response.getheader(SCOPE_HEADER)
        detail["build"] = response.getheader(BUILD_HEADER)
        detail["instance"] = response.getheader(INSTANCE_HEADER)
        owned = response.getheader(LAUNCHER_OWNED_HEADER)
        detail["launcher_owned"] = {"1": True, "0": False}.get(owned)
        detail["active_operations"] = _health_count(response.getheader(ACTIVE_OPERATIONS_HEADER))
        detail["paid_unknown"] = _health_bool(response.getheader(PAID_UNKNOWN_HEADER))
        detail["work_active"] = _health_bool(response.getheader(WORK_ACTIVE_HEADER))
        if response.status != 200 or len(body) > _MAX_HEALTH_BYTES:
            detail["state"] = "incompatible"
            return detail
        payload = json.loads(body.decode("utf-8"))
        if payload != {"ok": True, "app": "backlot"}:
            backlot_marked = any((detail["capability"], detail["scope"], detail["build"]))
            different_app = (
                isinstance(payload, dict)
                and payload.get("app") not in (None, "backlot")
            )
            detail["state"] = (
                "unrelated"
                if different_app and not backlot_marked
                else "incompatible"
            )
        elif detail["capability"] != STUDIO_CAPABILITY:
            detail["state"] = "incompatible"
        elif not detail["scope"] or not detail["build"]:
            detail["state"] = "unidentified"
        elif detail["scope"] != scope:
            detail["state"] = "wrong_scope"
        elif detail["build"] != build_id:
            detail["state"] = "stale_build"
        else:
            detail["state"] = "current"
    except (OSError, http.client.HTTPException):
        pass
    except (ValueError, UnicodeError):
        detail["state"] = "incompatible"
    except Exception:
        detail["state"] = "incompatible"
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
    return detail


def _studio_health(port: int, scope: str, build_id: str | None = None) -> str:
    if build_id is None:
        build_id = source_build_id()
    return _studio_health_detail(port, scope, build_id)["state"]


def _request_studio_stop(
    port: int,
    record: dict,
    detail: dict,
    expected_states: tuple[str, ...] = ("stale_build",),
) -> bool:
    if not _record_matches_process(record):
        return False
    listeners, owner_error = _listener_owners(port)
    if (
        owner_error is not None
        or record.get("port") != port
        or len(listeners) != 1
        or listeners[0].get("pid") != record.get("pid")
        or listeners[0].get("backlot_command") is not True
        or listeners[0].get("owner_error") is not None
    ):
        return False
    if (
        detail.get("state") not in expected_states
        or not _recovery_identity_complete(detail)
        or detail.get("instance") != record.get("instance")
        or detail.get("launcher_owned") is not True
        or detail.get("active_operations") != 0
        or detail.get("paid_unknown") is not False
        or detail.get("work_active") is not False
    ):
        return False
    connection = None
    try:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        connection.request(
            "POST",
            "/api/backlot/recovery",
            headers={
                "Host": f"127.0.0.1:{port}",
                RECOVERY_HEADER: str(record["recovery_token"]),
                "Content-Length": "0",
                "Connection": "close",
            },
        )
        response = connection.getresponse()
        body = response.read(_MAX_HEALTH_BYTES + 1)
        payload = json.loads(body.decode("utf-8")) if len(body) <= _MAX_HEALTH_BYTES else None
        if response.status != 200 or not isinstance(payload, dict) or payload.get("instance") != record.get("instance"):
            return False
        return True
    except (OSError, http.client.HTTPException, ValueError, UnicodeError, KeyError, TypeError):
        return False
    finally:
        if connection is not None:
            with contextlib.suppress(Exception):
                connection.close()


def _recover_owned_stale(port: int, scope: str, build_id: str) -> str | None:
    record = _read_registry(scope)
    if record is None:
        return None
    detail = _studio_health_detail(port, scope, build_id)
    if detail.get("state") != "stale_build":
        return None
    if not _request_studio_stop(port, record, detail):
        return "recovery_refused"
    deadline = time.monotonic() + _STOP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        listeners, owner_error = _listener_owners(port)
        identity = _process_identity(int(record["pid"]))
        exists = _process_exists(int(record["pid"]))
        if (
            identity is None
            and exists is False
            and owner_error is None
            and all(item.get("pid") != record.get("pid") for item in listeners)
        ):
            _remove_registry(scope, str(record.get("instance")))
            return "recovered"
        time.sleep(0.1)
    return "recovery_timeout"


def _port_available(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", port))
        return True
    except (OSError, ValueError):
        return False


def _studio_ports() -> tuple[int, ...]:
    primary = _port()
    if primary == 65535:
        return (primary,)
    return (primary, primary + 1)


def _registry_path(scope: str) -> Path:
    return Path(tempfile.gettempdir()) / f"backlot-instance-{scope}.json"


def _read_registry(scope: str) -> dict | None:
    try:
        payload = json.loads(_registry_path(scope).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    if not isinstance(payload, dict) or payload.get("version") != _REGISTRY_VERSION:
        return None
    if payload.get("scope") != scope:
        return None
    if not re.fullmatch(r"[0-9a-f]{64}", scope):
        return None
    if not isinstance(payload.get("instance"), str) or not re.fullmatch(r"[0-9a-f]{32}", payload["instance"]):
        return None
    if not isinstance(payload.get("recovery_token"), str) or len(payload["recovery_token"]) < 32:
        return None
    if type(payload.get("pid")) is not int or payload["pid"] <= 0:
        return None
    if type(payload.get("port")) is not int or not 1 <= payload["port"] <= 65535:
        return None
    if any(not isinstance(payload.get(key), str) or not payload[key] for key in (
        "start_identity", "executable", "command_line"
    )):
        return None
    return payload


def _write_registry(scope: str, record: dict) -> None:
    path = _registry_path(scope)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(record))
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink()


def _remove_registry(scope: str, instance: str) -> None:
    record = _read_registry(scope)
    if record is not None and record.get("instance") == instance:
        with contextlib.suppress(OSError):
            _registry_path(scope).unlink()


def _process_identity(pid: int) -> dict | None:
    if os.name == "nt":
        command = (
            "$p = Get-Process -Id $env:BACKLOT_DIAGNOSTIC_PID -ErrorAction Stop; "
            "$c = Get-CimInstance Win32_Process -Filter \"ProcessId=$($p.Id)\" -ErrorAction Stop; "
            "[PSCustomObject]@{ Id = $p.Id; Path = $p.Path; StartTime = $p.StartTime.ToUniversalTime().Ticks; "
            "CommandLine = $c.CommandLine } | ConvertTo-Json -Compress"
        )
        result = _run_read_only(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            env={**os.environ, "BACKLOT_DIAGNOSTIC_PID": str(pid)},
        )
        if result is None or result[0] != 0 or not result[1]:
            return None
        try:
            payload = json.loads(result[1])
        except ValueError:
            return None
        if payload.get("Id") != pid:
            return None
        start = payload.get("StartTime")
        executable = payload.get("Path")
        command_line = payload.get("CommandLine")
        if not isinstance(start, (int, float)) or not isinstance(executable, str) or not isinstance(command_line, str):
            return None
        return {
            "pid": pid,
            "start_identity": str(int(start)),
            "executable": str(Path(executable).resolve()),
            "command_line": command_line,
        }
    result = _run_read_only(["ps", "-p", str(pid), "-o", "lstart=", "-o", "args="])
    if result is None or result[0] != 0 or not result[1]:
        return None
    executable = Path(sys.executable).resolve()
    proc_exe = Path(f"/proc/{pid}/exe")
    try:
        executable = proc_exe.resolve()
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        start_identity = stat.rsplit(") ", 1)[1].split()[19]
    except (OSError, ValueError, IndexError):
        return None
    return {
        "pid": pid,
        "start_identity": start_identity,
        "executable": str(executable),
        "command_line": result[1],
    }


def _process_exists(pid: int) -> bool | None:
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            error = ctypes.get_last_error()
            if error == 87:
                return False
            if error == 5:
                return None
            return None
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return None
            return code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return None


def _same_process(record: dict, identity: dict | None) -> bool:
    if identity is None:
        return False
    if any(record.get(key) != identity.get(key) for key in (
        "pid", "start_identity", "executable", "command_line"
    )):
        return False
    return True


def _launcher_command(record: dict) -> bool:
    command_line = record.get("command_line")
    if not isinstance(command_line, str):
        return False
    return bool(
        re.search(r"(?:^|[\s\"'])-m(?:[\s\"'])+backlot(?:[\s\"']|$)", command_line, re.I)
        and re.search(r"(?:^|[\s\"'])serve(?:[\s\"']|$)", command_line, re.I)
        and re.search(
            rf"(?:^|[\s\"'])--port(?:[\s\"']+|=){record.get('port')}(?:[\s\"']|$)",
            command_line,
            re.I,
        )
    )


def _record_matches_process(record: dict) -> bool:
    if not _launcher_command(record):
        return False
    pid = record.get("pid")
    if type(pid) is not int or pid <= 0:
        return False
    return _same_process(record, _process_identity(pid))


def _spawn_server(port: int, scope: str | None = None):
    if scope is None:
        scope = _studio_scope()
    instance = secrets.token_hex(16)
    recovery_token = secrets.token_urlsafe(32)
    cmd = [sys.executable, "-m", "backlot", "serve", "--port", str(port)]
    kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
        "cwd": str(Path(REPO_ROOT).resolve()),
        "env": {
            **os.environ,
            "BACKLOT_INSTANCE_ID": instance,
            "BACKLOT_LAUNCHER_OWNED": "1",
            "BACKLOT_RECOVERY_TOKEN": recovery_token,
        },
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    process = subprocess.Popen(cmd, **kwargs)
    record = {
        "version": _REGISTRY_VERSION,
        "scope": scope,
        "instance": instance,
        "recovery_token": recovery_token,
        "port": port,
        "pid": process.pid,
        "start_identity": "",
        "executable": "",
        "command_line": "",
    }
    try:
        identity = _process_identity(process.pid)
        if identity is None:
            raise RuntimeError("spawned process identity could not be verified")
        record.update(identity)
        _write_registry(scope, record)
        return process, record
    except Exception:
        _cleanup_spawned(process, record, scope)
        raise


def _terminate_new_child(process: subprocess.Popen, record: dict) -> bool:
    if process.poll() is not None:
        return True
    if not _record_matches_process(record):
        return False
    try:
        if os.name == "nt":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.terminate()
        process.wait(timeout=_STOP_TIMEOUT_SECONDS)
        return True
    except subprocess.TimeoutExpired:
        pass
    except (OSError, subprocess.SubprocessError):
        return process.poll() is not None
    if process.poll() is not None:
        return True
    if not _record_matches_process(record):
        return False
    try:
        process.kill()
        process.wait(timeout=_STOP_TIMEOUT_SECONDS)
        return True
    except (OSError, subprocess.SubprocessError):
        return process.poll() is not None


def _cleanup_spawned(process: subprocess.Popen, record: dict, scope: str) -> bool:
    if process.poll() is not None:
        _remove_registry(scope, record["instance"])
        return True
    detail = _studio_health_detail(record["port"], scope, source_build_id())
    responsive = detail.get("http_status") is not None
    if responsive:
        if (
            detail.get("instance") != record.get("instance")
            or detail.get("launcher_owned") is not True
            or not _recovery_identity_complete(detail)
            or detail.get("active_operations") != 0
            or detail.get("paid_unknown") is not False
            or detail.get("work_active") is not False
        ):
            return False
        if not _request_studio_stop(
            record["port"], record, detail, expected_states=("stale_build", "current")
        ):
            return False
        deadline = time.monotonic() + _STOP_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if process.poll() is not None:
                _remove_registry(scope, record["instance"])
                return True
            time.sleep(0.1)
        return False
    stopped = _terminate_new_child(process, record)
    if stopped:
        _remove_registry(scope, record["instance"])
    return stopped


def _wait_for_studio(port: int, scope: str, build_id: str | None = None) -> str:
    if build_id is None:
        build_id = source_build_id()
    deadline = time.monotonic() + 15
    state = "unreachable"
    while time.monotonic() < deadline:
        state = _studio_health(port, scope, build_id)
        if state != "unreachable":
            return state
        time.sleep(0.4)
    return state


def _valid_studio_project_id(project_id: str) -> bool:
    return (
        isinstance(project_id, str)
        and bool(_PROJECT_ID_RE.fullmatch(project_id))
        and project_id not in (".", "..")
        and not project_id.endswith(".")
    )


def _studio_project_exists(project_id: str) -> bool:
    try:
        root = Path(PROJECTS_DIR).resolve()
        project = (root / project_id).resolve()
        return project.parent == root and project.is_dir()
    except (OSError, ValueError):
        return False


@contextlib.contextmanager
def _studio_launch_lock(scope: str):
    with _STUDIO_LAUNCH_LOCK:
        lock_path = Path(tempfile.gettempdir()) / f"backlot-launch-{scope}.lock"
        handle = None
        try:
            handle = lock_path.open("a+b")
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                if not handle.read(1):
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if handle is not None:
                handle.close()
            raise LaunchLockUnavailable("Studio launch lock is busy or unavailable") from exc
        try:
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            handle.close()


def _current_or_blocked(states: dict[int, str]) -> tuple[int | None, bool, str | None]:
    current = [port for port, state in states.items() if state == "current"]
    if len(current) > 1:
        return None, False, "multiple_current"
    for port, state in states.items():
        if state in _BLOCKING_HEALTH_STATES:
            return None, False, state
    if current:
        return current[0], True, None
    return None, False, None


def _select_studio_port(
    scope: str, ports: tuple[int, ...], build_id: str | None = None
) -> tuple[int | None, bool, str | None]:
    if build_id is None:
        build_id = source_build_id()

    def probe() -> dict[int, str]:
        return {port: _studio_health(port, scope, build_id) for port in ports}

    for _ in range(4):
        states = probe()
        port, reused, blocked = _current_or_blocked(states)
        if blocked == "stale_build":
            stale_ports = [candidate for candidate in ports if states[candidate] == "stale_build"]
            other_blockers = [
                state for state in states.values()
                if state in _BLOCKING_HEALTH_STATES and state != "stale_build"
            ]
            alternate_safe = all(
                candidate == stale_ports[0]
                or states[candidate] == "unrelated"
                or (states[candidate] == "unreachable" and _port_available(candidate))
                for candidate in ports
            ) if len(stale_ports) == 1 else False
            if alternate_safe and not other_blockers and list(states.values()).count("current") == 0:
                recovery = _recover_owned_stale(stale_ports[0], scope, build_id)
                if recovery == "recovered":
                    continue
                if recovery is not None:
                    return None, False, recovery
                return None, False, blocked
            if any(
                states[candidate] == "unreachable" and not _port_available(candidate)
                for candidate in ports
            ):
                return None, False, "occupied_unidentified"
            return None, False, blocked
        if blocked is not None:
            return None, False, blocked
        availability = {candidate: _port_available(candidate) for candidate in ports}
        pending = [
            candidate
            for candidate in ports
            if states[candidate] == "unreachable" and not availability[candidate]
        ]
        if pending:
            for candidate in pending:
                _wait_for_studio(candidate, scope, build_id)
            states = probe()
            port, reused, blocked = _current_or_blocked(states)
            if blocked == "stale_build":
                return None, False, blocked
            if blocked is not None:
                return None, False, blocked
            if any(
                states[candidate] == "unreachable" and not _port_available(candidate)
                for candidate in ports
            ):
                return None, False, "occupied_unidentified"
            if port is not None:
                return port, reused, None
            continue
        if port is not None:
            unavailable = [
                candidate
                for candidate in ports
                if states[candidate] == "unreachable" and not availability[candidate]
            ]
            if unavailable:
                return None, False, "occupied_unidentified"
            return port, reused, None
        candidate = next(
            (
                candidate
                for candidate in ports
                if states[candidate] == "unreachable" and availability[candidate]
            ),
            None,
        )
        if candidate is None:
            return None, False, "no_port"
        if states[candidate] == "unreachable" and _port_available(candidate):
            return candidate, False, None
    return None, False, "launch_race"


def _launch_server(scope: str, ports: tuple[int, ...], build_id: str, label: str) -> int | None:
    try:
        with _studio_launch_lock(scope):
            port, reused, blocked = _select_studio_port(scope, ports, build_id)
            if port is None:
                port_list = ", ".join(str(candidate) for candidate in ports)
                if blocked in _BLOCKING_HEALTH_STATES or blocked == "multiple_current":
                    print(
                        f"backlot: {label} launch blocked by {blocked} listener on "
                        f"candidate port(s) {port_list}; refusing to create another writer; "
                        "no browser opened"
                    )
                else:
                    print(
                        f"backlot: no safe {label} port ({port_list}); "
                        f"reason={blocked or 'unknown'}; no browser opened"
                    )
                print("backlot: run `python -m backlot doctor` for owner evidence and safe recovery")
                return None
            if not reused:
                process = None
                record = None
                try:
                    process, record = _spawn_server(port, scope)
                except Exception:
                    print(
                        f"backlot: could not start {label} on 127.0.0.1:{port}; "
                        "no browser opened"
                    )
                    return None
                launch_error = None
                try:
                    state = _wait_for_studio(port, scope, build_id)
                    if state != "current":
                        launch_error = (
                            f"backlot: {label} on 127.0.0.1:{port} did not become current "
                            f"(health={state}); no browser opened"
                        )
                    else:
                        states = {
                            candidate: _studio_health(candidate, scope, build_id)
                            for candidate in ports
                        }
                        verified_port, verified_reused, blocked = _current_or_blocked(states)
                        if (
                            blocked is not None
                            or verified_port != port
                            or not verified_reused
                            or states.get(port) != "current"
                        ):
                            launch_error = (
                                f"backlot: {label} launch changed during startup "
                                f"(reason={blocked or 'selected server is no longer uniquely current'}); "
                                "no browser opened"
                            )
                except Exception as exc:
                    launch_error = (
                        f"backlot: {label} launch verification failed ({exc}); no browser opened"
                    )
                if launch_error is not None:
                    if not _cleanup_spawned(process, record, scope):
                        launch_error += "; spawned child cleanup requires manual attention"
                    print(launch_error)
                    return None
            return port
    except LaunchLockUnavailable:
        print(
            f"backlot: another {label} launcher holds this scope's launch lock or the "
            "lock is unavailable; no browser opened"
        )
        print("backlot: rerun `python -m backlot doctor` after the other launcher finishes")
        return None


def _open_browser(url: str) -> int:
    try:
        opened = webbrowser.open(url)
    except Exception:
        opened = False
    if not opened:
        print(f"backlot: could not open a browser; use {url}")
        return 1
    print(f"backlot: {url}")
    return 0


def _launch_details() -> tuple[str, tuple[int, ...], str] | None:
    try:
        scope = _studio_scope()
        ports = _studio_ports()
        build_id = source_build_id()
    except InvalidPort as exc:
        print(f"backlot: invalid BACKLOT_PORT: {exc}; no browser opened")
        return None
    except (OSError, ValueError):
        print("backlot: could not fingerprint this source tree; no browser opened")
        return None
    return scope, ports, build_id


def _simple_project(project_id: str, title: str | None = None) -> tuple[Path, dict | None, str | None]:
    from lib.checkpoint import CheckpointValidationError, get_next_stage, init_project

    if not _valid_studio_project_id(project_id):
        raise CheckpointValidationError("invalid project id; use only URL-safe letters, numbers, '.', '_', '~', and '-'")
    root = PROJECTS_DIR
    if root.is_symlink():
        raise CheckpointValidationError("project root must not be a symbolic link")
    root = root.resolve()
    project_dir = root / project_id
    if project_dir.is_symlink():
        raise CheckpointValidationError("project directory must not be a symbolic link")
    marker_path = project_dir / "project.json"
    if marker_path.is_symlink():
        raise CheckpointValidationError("project marker must not be a symbolic link")
    marker = None
    if marker_path.exists():
        try:
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CheckpointValidationError("existing project marker could not be read") from exc
        if not isinstance(marker, dict):
            raise CheckpointValidationError("existing project marker must be a JSON object")
        if marker.get("project_id") not in (None, project_id):
            raise CheckpointValidationError("existing project marker identifies a different project")
        if marker.get("pipeline_type") not in (None, "openmontage-simple"):
            raise CheckpointValidationError("project belongs to a different pipeline; simple mode will not change it")
    for relative in (
        "artifacts", "assets", "assets/images", "assets/video", "assets/audio",
        "assets/music", "renders", "exports",
    ):
        if (project_dir / relative).is_symlink():
            raise CheckpointValidationError(f"project path must not be a symbolic link: {relative}")
    project = init_project(
        project_id,
        title=(marker or {}).get("title") or title or project_id,
        pipeline_type="openmontage-simple",
        pipeline_dir=root,
    )
    (project / "exports").mkdir(exist_ok=True)
    try:
        project.resolve().relative_to(root)
    except (OSError, ValueError) as exc:
        raise CheckpointValidationError("project directory escapes the project root") from exc
    try:
        next_stage = get_next_stage(root, project_id, "openmontage-simple")
    except (OSError, ValueError, TypeError) as exc:
        raise CheckpointValidationError(f"existing project checkpoints could not be validated: {exc}") from exc
    return project, marker, next_stage


def cmd_simple(project_id: str, title: str | None = None) -> int:
    from lib.checkpoint import CheckpointValidationError

    try:
        project, marker, next_stage = _simple_project(project_id, title)
    except (CheckpointValidationError, OSError, ValueError) as exc:
        print(f"backlot: simple project initialization failed: {exc}")
        return 2 if not _valid_studio_project_id(project_id) else 1
    state = "resumed" if marker is not None else "created"
    print(f"{state}: {project}")
    print("pipeline: openmontage-simple")
    print(f"next_stage: {next_stage or 'complete'}")
    if next_stage == "narration_lines":
        print("narration: incomplete, stale, or unconfirmed; opening full Narration Studio")
        details = _launch_details()
        if details is None:
            return 1
        port = _launch_server(*details, "Studio")
        if port is None:
            return 1
        return _open_browser(f"http://127.0.0.1:{port}/studio/{project_id}#narration")
    return 0


def cmd_open(project_id: str | None) -> int:
    if project_id is not None:
        if not _valid_studio_project_id(project_id):
            print("backlot: invalid project id; no browser opened")
            return 2
        if not _studio_project_exists(project_id):
            print("backlot: project is not available in this installation; no browser opened")
            return 1
    details = _launch_details()
    if details is None:
        return 1
    port = _launch_server(*details, "Backlot")
    if port is None:
        return 1
    url = f"http://127.0.0.1:{port}/"
    if project_id:
        url = f"http://127.0.0.1:{port}/p/{project_id}"
    return _open_browser(url)


def cmd_studio(project_id: str) -> int:
    if not _valid_studio_project_id(project_id):
        print("backlot: invalid project id; use only URL-safe letters, numbers, '.', '_', '~', and '-'")
        return 2
    if not _studio_project_exists(project_id):
        print("backlot: project is not available in this installation; no browser opened")
        return 1
    details = _launch_details()
    if details is None:
        return 1
    port = _launch_server(*details, "Studio")
    if port is None:
        return 1
    return _open_browser(f"http://127.0.0.1:{port}/studio/{project_id}")


def _read_only_executable(command: str) -> str | None:
    if os.name != "nt":
        return shutil.which(command)
    system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    candidates = {
        "netstat": system_root / "System32" / "netstat.exe",
        "powershell": system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe",
    }
    executable = candidates.get(command)
    return str(executable) if executable is not None and executable.is_file() else None


def _run_read_only(
    command: list[str], timeout: float = _DIAGNOSTIC_TIMEOUT_SECONDS, env: dict[str, str] | None = None
) -> tuple[int, str] | None:
    executable = _read_only_executable(command[0])
    if not executable:
        return None
    try:
        result = subprocess.run(
            [executable, *command[1:]],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        output = (result.stdout or result.stderr or "").strip()
        return result.returncode, output
    except (OSError, subprocess.SubprocessError):
        return None


def _windows_listeners(port: int) -> list[dict] | None:
    result = _run_read_only(["netstat", "-ano", "-p", "tcp"])
    if result is None or result[0] != 0:
        return None
    listeners = []
    suffix = f":{port}"
    for line in result[1].splitlines():
        columns = line.split()
        if len(columns) < 5 or columns[0].upper() != "TCP" or columns[3].upper() != "LISTENING":
            continue
        local = columns[1]
        if not local.endswith(suffix) or local.rsplit(":", 1)[0].strip("[]") not in {
            "127.0.0.1", "0.0.0.0", "::", "[::]", "::1", "[::1]"
        }:
            continue
        try:
            pid = int(columns[4])
        except ValueError:
            continue
        listeners.append({
            "pid": pid,
            "name": None,
            "executable": None,
            "backlot_command": None,
            "owner_error": None,
        })
    return listeners


def _posix_listeners(port: int) -> list[dict] | None:
    result = _run_read_only(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"])
    if result is None or result[0] != 0:
        return None
    listeners = []
    for line in result[1].splitlines()[1:]:
        columns = line.split(None, 8)
        if len(columns) < 2:
            continue
        try:
            pid = int(columns[1])
        except ValueError:
            continue
        listeners.append({
            "pid": pid,
            "name": columns[0],
            "executable": None,
            "backlot_command": None,
            "owner_error": None,
        })
    return listeners


def _listener_owners(port: int) -> tuple[list[dict], str | None]:
    listeners = _windows_listeners(port) if os.name == "nt" else _posix_listeners(port)
    if listeners is None:
        return [], "Listener query unavailable; verify with your OS process tools."
    for listener in listeners:
        pid = listener["pid"]
        if os.name == "nt":
            details = _run_read_only(
                [
                    "powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "$processId = [int]$env:BACKLOT_DIAGNOSTIC_PID; "
                    "$diagnosticPort = [int]$env:BACKLOT_DIAGNOSTIC_PORT; "
                    "$p = Get-Process -Id $processId -ErrorAction SilentlyContinue; "
                    "if ($null -ne $p) { "
                    "$command = $null; "
                    "try { $command = (Get-CimInstance Win32_Process -Filter \"ProcessId=$($p.Id)\").CommandLine } catch {}; "
                    "$isBacklot = $null; "
                    "if ($null -ne $command) { "
                    "$isBacklot = ($command -match '(?i)(^|[\\s\"''])-m[\\s\"'']+backlot([\\s\"'']|$)') -and "
                    "($command -match '(?i)(^|[\\s\"''])serve([\\s\"'']|$)') -and "
                    "($command -match ('(?i)(^|[\\s\"''])--port([\\s\"'']+|=)' + $diagnosticPort + '([\\s\"'']|$)')); "
                    "} "
                    "[PSCustomObject]@{ Name = $p.ProcessName; Id = $p.Id; "
                    "Path = $p.Path; BacklotCommand = $isBacklot; "
                    "CommandAvailable = ($null -ne $command) } | ConvertTo-Json -Compress "
                    "}",
                ],
                env={
                    **os.environ,
                    "BACKLOT_DIAGNOSTIC_PID": str(pid),
                    "BACKLOT_DIAGNOSTIC_PORT": str(port),
                },
            )
            if details is not None and details[0] == 0 and details[1]:
                try:
                    payload = json.loads(details[1])
                    if payload.get("Id") != pid:
                        listener["owner_error"] = "owner query returned a different PID"
                        continue
                    listener["name"] = payload.get("Name")
                    path = payload.get("Path")
                    listener["executable"] = path if isinstance(path, str) else None
                    classified = payload.get("BacklotCommand")
                    listener["backlot_command"] = classified if isinstance(classified, bool) else None
                    if payload.get("CommandAvailable") is False:
                        listener["owner_error"] = "process command line unavailable; owner is not verified"
                except (ValueError, AttributeError):
                    listener["owner_error"] = "owner query returned invalid evidence"
            if details is None or details[0] != 0 or not details[1]:
                listener["owner_error"] = "owner query failed; owner is not verified"
        else:
            details = _run_read_only(["ps", "-p", str(pid), "-o", "comm=", "-o", "args="])
            if details is not None and details[0] == 0:
                lines = details[1].splitlines()
                if lines:
                    listener["name"] = lines[0].split(None, 1)[0]
                    listener["backlot_command"] = bool(
                        re.search(r"(?:^|\s)-m\s+backlot(?:\s|$)", details[1])
                        and re.search(r"(?:^|\s)serve(?:\s|$)", details[1])
                    )
    return listeners, None


def _short_hash(value: object) -> str:
    return value[:12] if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) else "unknown"


def cmd_doctor(port: int | None = None) -> int:
    try:
        ports = _studio_ports() if port is None else (_valid_port(port),)
    except InvalidPort as exc:
        print(f"backlot: invalid diagnostic port: {exc}; no processes or files changed")
        return 2
    try:
        scope = _studio_scope()
        build_id = source_build_id()
    except (OSError, ValueError):
        print("backlot: could not fingerprint this source tree; no processes or files changed")
        return 1
    print(f"backlot: current source build {_short_hash(build_id)}")
    print("backlot: read-only diagnostic; no server, browser, checkpoint, or approval changes")
    states = {}
    availability = {}
    for candidate in ports:
        detail = _studio_health_detail(candidate, scope, build_id)
        availability[candidate] = _port_available(candidate)
        owners, owner_note = _listener_owners(candidate)
        print(
            f"port {candidate}: health={detail['state']}; "
            f"serving_build={_short_hash(detail['build'])}; "
            f"scope_match={detail['scope'] == scope}; "
            f"capability_match={detail['capability'] == STUDIO_CAPABILITY}"
        )
        if owners:
            for owner in owners:
                print(
                    f"  listener pid={owner['pid']}; name={owner['name'] or 'unknown'}; "
                    f"executable={owner['executable'] or 'unavailable'}; "
                    f"backlot_serve_command={owner['backlot_command'] if owner['backlot_command'] is not None else 'unknown'}; "
                    f"owner_status={owner.get('owner_error') or 'query returned evidence'}"
                )
        elif owner_note:
            print(f"  listener: {owner_note}")
        elif detail["state"] == "unreachable" and availability[candidate]:
            print("  listener: none found; loopback port bind succeeded")
        elif detail["state"] == "unreachable":
            print("  listener: port is occupied but HTTP identity is unavailable; owner is not verified")
        else:
            print("  listener: no owner returned; verify with your OS process tools")
        states[candidate] = detail["state"]
    port, _, blocked = _current_or_blocked(states)
    ready = port is not None and blocked is None and all(
        state != "unreachable" or availability[candidate]
        for candidate, state in states.items()
    )
    print(
        "recovery: `python -m backlot studio <project-id>` reuses one exact current server "
        "or gracefully recovers one exactly verified launcher-owned idle stale server. "
        "Other stale, unknown, wrong-scope, busy, active, multiple, or unidentified listeners "
        "blocks launch; the next port is used only for a free port or unrelated HTTP service."
    )
    print(
        "If launch is blocked, show this evidence to the user. Unknown owner evidence is "
        "not proof that the process is Backlot. Manual processes, active operations, "
        "in-progress checkpoints, and unresolved paid outcomes are never stopped. Never "
        "kill by port alone; preserve projects/, exports/, checkpoints, history, receipts, "
        "and pending reviews. Doctor never stops processes or changes launch state."
    )
    return 0 if ready else 1


def cmd_serve(port: int) -> int:
    try:
        port = _valid_port(port)
    except InvalidPort as exc:
        print(f"backlot: invalid serve port: {exc}")
        return 2
    from lib.env_loader import load_env

    load_env(REPO_ROOT)
    import uvicorn

    from backlot.server import create_app

    app = create_app()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        timeout_graceful_shutdown=_UVICORN_GRACEFUL_TIMEOUT_SECONDS,
    )
    server = uvicorn.Server(config)
    app.state.uvicorn_server = server
    server.run()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backlot", description=__doc__)
    sub = parser.add_subparsers(dest="command")

    p_open = sub.add_parser("open", help="open the board in the browser (starts server if needed)")
    p_open.add_argument("project_id", nargs="?", default=None)

    p_simple = sub.add_parser(
        "simple", help="create or resume a local simple project; unresolved narration opens Studio"
    )
    p_simple.add_argument("project_id")
    p_simple.add_argument("title", nargs="?", default=None)

    p_studio = sub.add_parser(
        "studio", help="open the updated Studio for a project (starts a compatible server if needed)"
    )
    p_studio.add_argument("project_id")

    p_doctor = sub.add_parser(
        "doctor", help="inspect Studio health, listener owners, and source builds without changes"
    )
    p_doctor.add_argument("--port", type=int, default=None)

    p_serve = sub.add_parser("serve", help="run the Backlot server in the foreground")
    p_serve.add_argument("--port", type=int, default=None)

    args = parser.parse_args(argv)
    if args.command == "open":
        return cmd_open(args.project_id)
    if args.command == "simple":
        return cmd_simple(args.project_id, args.title)
    if args.command == "studio":
        return cmd_studio(args.project_id)
    if args.command == "doctor":
        return cmd_doctor(args.port)
    if args.command == "serve":
        try:
            port = _valid_port(_port() if args.port is None else args.port)
        except InvalidPort as exc:
            print(f"backlot: invalid serve port: {exc}")
            return 2
        return cmd_serve(port)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
