"""Backlot CLI.

    python -m backlot open [project-id]   # start server if needed, open browser
    python -m backlot studio <project-id> # open the updated Studio for a project
    python -m backlot serve [--port N]    # run the server in the foreground

``open`` is idempotent and non-fatal by design: agents call it at pipeline
initialization and must continue the production even if it fails.

``studio`` validates a URL-safe project id and opens ``/studio/<project-id>``.
It probes only loopback on the configured port (default 4750) and, when that
port is stale or occupied, the next port (default 4751). A server is reused only
when its health response identifies the renderer-approval capability and the
same installation/projects scope. The scope marker is a SHA-256 hash, not a
path, token, or secret. If neither port is usable, the command fails without
opening a browser; it never kills processes or changes user settings.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from backlot import DEFAULT_PORT
from lib.paths import PROJECTS_DIR, REPO_ROOT

STUDIO_CAPABILITY = "renderer-approval-v1"
STUDIO_HEADER = "X-Backlot-Studio"
SCOPE_HEADER = "X-Backlot-Scope"
_MAX_HEALTH_BYTES = 4096
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9._~-]+$")
_STUDIO_LAUNCH_LOCK = threading.Lock()


def _port() -> int:
    try:
        return int(os.environ.get("BACKLOT_PORT", DEFAULT_PORT))
    except ValueError:
        return DEFAULT_PORT


def _server_alive(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _studio_scope() -> str:
    install = os.path.normcase(str(Path(REPO_ROOT).resolve()))
    projects = os.path.normcase(str(Path(PROJECTS_DIR).resolve()))
    material = f"{install}\0{projects}".encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _studio_health(port: int, scope: str) -> bool | None:
    """Return True only for the exact Studio capability and installation scope."""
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
        if response.status != 200:
            return False
        body = response.read(_MAX_HEALTH_BYTES + 1)
        if len(body) > _MAX_HEALTH_BYTES:
            return False
        payload = json.loads(body.decode("utf-8"))
        if payload != {"ok": True, "app": "backlot"}:
            return False
        if response.getheader(STUDIO_HEADER) != STUDIO_CAPABILITY:
            return False
        if response.getheader(SCOPE_HEADER) != scope:
            return False
        return True
    except (OSError, http.client.HTTPException):
        return None
    except (ValueError, UnicodeError):
        return False
    except Exception:
        return None
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass


def _port_available(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", port))
        return True
    except (OSError, ValueError):
        return False


def _studio_ports() -> tuple[int, ...]:
    primary = _port()
    if not 1 <= primary <= 65535:
        return ()
    if primary == 65535:
        return (primary,)
    return (primary, primary + 1)


def _spawn_server(port: int) -> None:
    """Start the server as a detached background process."""
    cmd = [sys.executable, "-m", "backlot", "serve", "--port", str(port)]
    kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        )
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


def _wait_for_studio(port: int, scope: str) -> bool:
    deadline = time.time() + 15
    while time.time() < deadline:
        state = _studio_health(port, scope)
        if state is True:
            return True
        if state is False:
            return False
        time.sleep(0.4)
    return False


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


def _select_studio_port(scope: str, ports: tuple[int, ...]) -> tuple[int | None, bool]:
    states = {}
    for port in ports:
        states[port] = _studio_health(port, scope)
        if states[port] is True:
            return port, True
    for port in ports:
        available = _port_available(port)
        if states[port] is None and not available:
            if _wait_for_studio(port, scope):
                return port, True
            available = _port_available(port)
        if not available:
            continue
        for candidate in ports:
            if _studio_health(candidate, scope) is True:
                return candidate, True
        if not _port_available(port):
            if _wait_for_studio(port, scope):
                return port, True
            continue
        return port, False
    return None, False


def cmd_open(project_id: str | None) -> int:
    port = _port()
    if not _server_alive(port):
        try:
            _spawn_server(port)
        except Exception as exc:
            print(f"backlot: could not start server ({exc}) — continuing without the board")
            return 1
        deadline = time.time() + 15
        while time.time() < deadline:
            if _server_alive(port):
                break
            time.sleep(0.4)
        else:
            print("backlot: server did not come up in time — continuing without the board")
            return 1
    url = f"http://127.0.0.1:{port}/"
    if project_id:
        url = f"http://127.0.0.1:{port}/p/{project_id}"
    try:
        webbrowser.open(url)
    except Exception:
        pass
    print(f"backlot: {url}")
    return 0


def cmd_studio(project_id: str) -> int:
    if not _valid_studio_project_id(project_id):
        print("backlot: invalid project id; use only URL-safe letters, numbers, '.', '_', '~', and '-'")
        return 2
    if not _studio_project_exists(project_id):
        print("backlot: project is not available in this installation; no browser opened")
        return 1

    scope = _studio_scope()
    ports = _studio_ports()
    with _STUDIO_LAUNCH_LOCK:
        port, reused = _select_studio_port(scope, ports)
        if port is None:
            port_list = ", ".join(str(candidate) for candidate in ports)
            print(
                f"backlot: no compatible Studio or free loopback port ({port_list}); no browser opened"
            )
            return 1
        if not reused:
            try:
                _spawn_server(port)
            except Exception:
                print(f"backlot: could not start Studio on 127.0.0.1:{port}; no browser opened")
                return 1
            if not _wait_for_studio(port, scope):
                print(
                    f"backlot: Studio on 127.0.0.1:{port} did not become ready; no browser opened"
                )
                return 1

    url = f"http://127.0.0.1:{port}/studio/{project_id}"
    try:
        opened = webbrowser.open(url)
    except Exception:
        opened = False
    if not opened:
        print(f"backlot: could not open a browser; use {url}")
        return 1
    print(f"backlot: {url}")
    return 0


def cmd_serve(port: int) -> int:
    import uvicorn

    uvicorn.run("backlot.server:app", host="127.0.0.1", port=port, log_level="warning")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="backlot", description=__doc__)
    sub = parser.add_subparsers(dest="command")

    p_open = sub.add_parser("open", help="open the board in the browser (starts server if needed)")
    p_open.add_argument("project_id", nargs="?", default=None)

    p_studio = sub.add_parser(
        "studio", help="open the updated Studio for a project (starts a compatible server if needed)"
    )
    p_studio.add_argument("project_id")

    p_serve = sub.add_parser("serve", help="run the Backlot server in the foreground")
    p_serve.add_argument("--port", type=int, default=_port())

    args = parser.parse_args(argv)
    if args.command == "open":
        return cmd_open(args.project_id)
    if args.command == "studio":
        return cmd_studio(args.project_id)
    if args.command == "serve":
        return cmd_serve(args.port)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
