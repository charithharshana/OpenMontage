from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from lib.paths import REPO_ROOT

_REGISTRATION_PARTS = (".kilo", "plugins", "openmontage-continuation", ".runtime", "registration.json")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def workspace_root() -> Path:
    return Path(os.environ.get("OPENMOTION_KILO_WORKSPACE") or REPO_ROOT.parent.parent).expanduser().resolve()


def registration_path() -> Path:
    return workspace_root().joinpath(*_REGISTRATION_PARTS)


def _loopback_url(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("registration URL must be loopback HTTP with an explicit port")
    parts = urlsplit(value)
    if (
        parts.scheme != "http"
        or (parts.hostname or "").lower() not in _LOOPBACK_HOSTS
        or parts.port is None
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
        or parts.username
        or parts.password
    ):
        raise ValueError("registration URL must be loopback HTTP with an explicit port")
    return value.rstrip("/")


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(left)) == os.path.normcase(str(right))


def read_registration() -> dict[str, Any]:
    path = registration_path()
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 16 * 1024:
        raise ValueError("continuation registration is unavailable")
    with open(path, encoding="utf-8") as handle:
        registration = json.load(handle)
    if not isinstance(registration, dict) or registration.get("version") != 1:
        raise ValueError("continuation registration is invalid")
    instance_id = registration.get("instance_id")
    token = registration.get("token")
    directory = registration.get("directory")
    if not isinstance(instance_id, str) or not instance_id or not isinstance(token, str) or len(token) < 32:
        raise ValueError("continuation registration is invalid")
    if not isinstance(directory, str) or not _same_path(Path(directory).expanduser().resolve(), workspace_root()):
        raise ValueError("continuation registration belongs to another workspace")
    return {
        "version": 1,
        "instance_id": instance_id,
        "url": _loopback_url(registration.get("url")),
        "token": token,
        "directory": str(workspace_root()),
    }


def _request_json(url: str, token: str, *, payload: Optional[dict] = None) -> dict:
    data = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request = Request(
        url,
        data=data,
        headers={
            "X-Openmotion-Kilo-Token": token,
            "Accept": "application/json",
            **({"Content-Type": "application/json"} if data is not None else {}),
        },
        method="POST" if data is not None else "GET",
    )
    with urlopen(request, timeout=3) as response:
        if response.status != 200:
            raise ValueError("continuation endpoint rejected the request")
        raw = response.read(64 * 1024 + 1)
    if len(raw) > 64 * 1024:
        raise ValueError("continuation response is too large")
    result = json.loads(raw.decode("utf-8"))
    if not isinstance(result, dict):
        raise ValueError("continuation response must be an object")
    return result


def _healthy(registration: dict[str, Any]) -> bool:
    try:
        health = _request_json(f"{registration['url']}/v1/health", registration["token"])
    except Exception:
        return False
    return (
        health.get("version") == 1
        and health.get("type") == "openmontage.kilo-continuation.health"
        and health.get("instance_id") == registration["instance_id"]
        and isinstance(health.get("directory"), str)
        and _same_path(Path(health["directory"]).expanduser().resolve(), workspace_root())
    )


def integration_token_is_current(token: str) -> bool:
    try:
        registration = read_registration()
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    return secrets.compare_digest(token, registration["token"]) and _healthy(registration)


def notify_approval_committed(project_dir: Path, stage: str, receipt_id: str, backlot_url: str) -> bool:
    if stage not in {"script", "compose"}:
        return False
    try:
        registration = read_registration()
        if not _healthy(registration):
            return False
        project_id = Path(project_dir).name
        binding_response = _request_json(
            f"{registration['url']}/v1/bindings/{project_id}", registration["token"],
        )
        binding = binding_response.get("binding") if binding_response.get("version") == 1 else None
        if not isinstance(binding, dict) or binding.get("project_id") != project_id:
            return False
        binding_id = binding.get("binding_id")
        if not isinstance(binding_id, str) or not binding_id:
            return False
        _request_json(
            f"{registration['url']}/v1/approval-committed",
            registration["token"],
            payload={
                "version": 1,
                "type": "openmontage.approval.committed",
                "binding_id": binding_id,
                "project_id": project_id,
                "stage": stage,
                "receipt_id": receipt_id,
                "backlot_url": _loopback_url(backlot_url),
            },
        )
        return True
    except Exception:
        return False
