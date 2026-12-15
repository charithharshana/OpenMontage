"""Backlot Studio API router.

Every write in Backlot lives here, behind ``local_guard.guard``. Reads that
Backlot already served (state, projects, media) are untouched; these routes
add the workflow surface (documents, profiles, gate decisions, narration
takes) plus a Studio-page state aggregate.

Reusable profile library routes live under ``/api/studio-library`` — a prefix
no project id can shadow. Project ``/channel`` and ``/competitors`` routes stay
the snapshot routes: skills write them, and copying from the library writes a
standalone project snapshot with provenance instead of linking live data.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import stat
import threading
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from backlot import local_guard, studio

router = APIRouter(prefix="/api/studio", tags=["studio"])
library_router = APIRouter(prefix="/api/studio-library", tags=["studio-library"])

# Permanent project deletion is the one destructive operation Backlot offers.
# It is deliberately narrow: one existing direct child of PROJECTS_DIR, named
# exactly as the request body confirms, never a link or reparse point, removed
# with shutil.rmtree only after the checks below and never with ignore_errors.
_DELETE_LOCK = threading.Lock()
_DELETE_RESERVED_IDS = {"exports", "projects", ".backlot"}
_DELETE_INVALID_CHARS = re.compile(r'[<>"|?*\x00-\x1f]')
# Windows device names are never real project folders; refuse them before any
# stat/rrmtree touches a device path.
_DELETE_DEVICE_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
# Safety net for a misconfigured OPENMONTAGE_PROJECTS_DIR pointing at the
# module or repository root: source and module directories are never projects.
_MODULE_ROOT = Path(__file__).resolve().parent.parent
_PROTECTED_MODULE_DIRS = {
    "backlot", "lib", "tools", "skills", "schemas", "scripts",
    "tests", "pipeline_defs", "styles", "assets", "exports",
}


def _protected_by_module_layout(candidate: Path) -> bool:
    """True when the candidate is module/repo source rather than a project."""
    try:
        if candidate == _MODULE_ROOT or _MODULE_ROOT.is_relative_to(candidate):
            return True
    except ValueError:
        return True
    if candidate.parent == _MODULE_ROOT and candidate.name.lower() in _PROTECTED_MODULE_DIRS:
        return True
    return False


def _is_reparse_point(path: Path) -> bool:
    """True for symlinks and Windows junctions/other reparse points."""
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _validate_delete_id_shape(project_id: str) -> None:
    if not isinstance(project_id, str) or not project_id:
        raise HTTPException(status_code=422, detail="invalid project id")
    if project_id in (".", ".."):
        raise HTTPException(status_code=422, detail="invalid project id")
    if any(c in project_id for c in "/\\:"):
        raise HTTPException(status_code=422, detail="invalid project id")
    if _DELETE_INVALID_CHARS.search(project_id):
        raise HTTPException(status_code=422, detail="invalid project id")
    if project_id != project_id.strip() or project_id.endswith("."):
        raise HTTPException(status_code=422, detail="invalid project id")
    if project_id.startswith((".", "_")):
        raise HTTPException(status_code=422, detail="reserved project id")
    if project_id.lower() in _DELETE_RESERVED_IDS:
        raise HTTPException(status_code=422, detail="reserved project id")
    if project_id.split(".")[0].lower() in _DELETE_DEVICE_NAMES:
        raise HTTPException(status_code=422, detail="reserved project id")


def _validate_no_nested_links(project_dir: Path) -> None:
    """Refuse a project tree that contains a symlink or reparse point.

    ``shutil.rmtree`` would unlink a nested symlink rather than follow it, but
    refusing outright keeps the operation's blast radius obvious and avoids
    Windows junction edge cases around read-only targets.
    """
    try:
        entries = list(os.scandir(project_dir))
    except OSError as exc:
        raise HTTPException(status_code=409, detail="project could not be inspected") from exc
    stack = [Path(entry.path) for entry in entries]
    while stack:
        current = stack.pop()
        if _is_reparse_point(current):
            raise HTTPException(
                status_code=409,
                detail="project contains a link or reparse point; refusing to delete",
            )
        try:
            if current.is_dir():
                stack.extend(Path(entry.path) for entry in os.scandir(current))
        except OSError as exc:
            raise HTTPException(status_code=409, detail="project could not be inspected") from exc


def _delete_project_sync(project_id: str) -> dict:
    """Validate and permanently remove exactly one project directory.

    Refuses anything that is not a direct, real directory child of the resolved
    PROJECTS_DIR. The caller must have verified the request token and the exact
    confirmation payload; this function still re-checks the disk before
    ``shutil.rmtree`` so a retargeted link cannot be followed.
    """
    from backlot import server as server_mod

    projects_dir = server_mod.PROJECTS_DIR
    try:
        root = Path(projects_dir)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail="projects root is not usable") from exc
    if _is_reparse_point(root):
        raise HTTPException(status_code=409, detail="projects root is a link or reparse point")
    try:
        root_resolved = root.resolve(strict=True)
    except OSError as exc:
        raise HTTPException(status_code=409, detail="projects root is not usable") from exc
    if not root.is_dir():
        raise HTTPException(status_code=409, detail="projects root is not a directory")
    # A root at/above the module or inside exports would put source next to
    # projects; refuse before any candidate is considered.
    if _MODULE_ROOT.is_relative_to(root_resolved):
        raise HTTPException(status_code=409, detail="projects root covers protected source")
    if root_resolved.is_relative_to(_MODULE_ROOT / "exports"):
        raise HTTPException(status_code=409, detail="projects root is inside exports")

    with _DELETE_LOCK:
        try:
            project_dir = server_mod._safe_project_dir(project_id)
        except HTTPException:
            raise
        # Re-check missing after acquiring the lock (a concurrent delete wins).
        if not project_dir.exists():
            raise HTTPException(status_code=404, detail=f"unknown project: {project_id}")
        if _is_reparse_point(project_dir):
            raise HTTPException(status_code=409, detail="project is a link or reparse point")
        if not project_dir.is_dir():
            raise HTTPException(status_code=409, detail="project is not a directory")
        try:
            candidate = project_dir.resolve(strict=True)
        except OSError as exc:
            raise HTTPException(status_code=409, detail="project is not usable") from exc
        if os.path.normcase(str(candidate.parent)) != os.path.normcase(str(root_resolved)):
            raise HTTPException(status_code=409, detail="project is not a direct child of the projects root")
        if os.path.normcase(str(candidate)) != os.path.normcase(str(root_resolved / project_id)):
            raise HTTPException(status_code=409, detail="project path does not match its id")
        if candidate == root_resolved:
            raise HTTPException(status_code=409, detail="refusing to delete the projects root")
        if _protected_by_module_layout(candidate):
            raise HTTPException(status_code=409, detail="refusing to delete a protected directory")
        if project_dir.name != project_id:
            raise HTTPException(status_code=409, detail="project path does not match its id")
        _validate_no_nested_links(project_dir)

        try:
            shutil.rmtree(project_dir)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail=f"unknown project: {project_id}") from None
        except OSError as exc:
            raise HTTPException(
                status_code=409,
                detail="project could not be deleted; files may be in use",
            ) from exc

    server_mod._invalidate_summary(project_id)
    try:
        server_mod.hub.publish(project_id)
    except Exception:
        pass
    return {"deleted": project_id}


def _project_dir(project_id: str) -> Path:
    from backlot.server import _safe_project_dir

    return _safe_project_dir(project_id)


def _guard(request: Request) -> None:
    local_guard.guard(request)


def _studio_error(exc: studio.StudioError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _run(fn, *args, **kwargs):
    return asyncio.to_thread(fn, *args, **kwargs)


@router.get("/{project_id}")
async def studio_state(project_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)

    def build() -> dict:
        documents = studio.list_documents(project_dir)
        competitors = studio.list_competitors(project_dir)
        gate_log = studio.read_gate_log(project_dir, limit=50)
        narration = studio.get_narration(project_dir)
        progress = studio.get_progress(project_dir)
        return {
            "project_id": project_id,
            "documents": documents,
            "channel_profile": studio.get_channel_profile(project_dir),
            "competitors": competitors,
            "gate_log": gate_log,
            "narration": narration,
            "pending_review": studio.pending_review(project_dir),
            # Manifest-derived step tracker. ``stages`` is the ordered list and
            # ``progress`` carries the summary fields; the list is not repeated
            # inside ``progress`` so one aggregate stays small.
            "stages": progress["stages"],
            "progress": {
                key: value for key, value in progress.items() if key != "stages"
            },
        }

    try:
        return await _run(build)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


# ---- Documents -----------------------------------------------------------

@router.get("/{project_id}/documents")
async def documents(project_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        return {"documents": await _run(studio.list_documents, project_dir)}
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.get("/{project_id}/documents/{doc_id}")
async def document(project_id: str, doc_id: str, request: Request, version: Optional[int] = None) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        return await _run(studio.get_document, project_dir, doc_id, version)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.put("/{project_id}/documents/{doc_id}")
async def document_save(project_id: str, doc_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001 - malformed body is a client error
        raise HTTPException(status_code=400, detail="body must be JSON") from exc
    try:
        return await _run(studio.save_document, project_dir, doc_id, payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


# ---- Channel profile -----------------------------------------------------

@router.get("/{project_id}/channel")
async def channel(project_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        return await _run(studio.get_channel_profile, project_dir)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.put("/{project_id}/channel")
async def channel_save(project_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="body must be JSON") from exc
    try:
        return await _run(studio.save_channel_profile, project_dir, payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


# ---- Competitors ---------------------------------------------------------

@router.get("/{project_id}/competitors")
async def competitors(project_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        return {"competitors": await _run(studio.list_competitors, project_dir)}
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.post("/{project_id}/competitors")
async def competitor_create(project_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="body must be JSON") from exc
    try:
        return await _run(studio.save_competitor, project_dir, payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.put("/{project_id}/competitors/{competitor_id}")
async def competitor_update(project_id: str, competitor_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="body must be JSON") from exc
    try:
        return await _run(studio.save_competitor, project_dir, payload, competitor_id)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.delete("/{project_id}/competitors/{competitor_id}")
async def competitor_delete(project_id: str, competitor_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        return {"competitors": await _run(studio.delete_competitor, project_dir, competitor_id)}
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.post("/{project_id}/competitors/{competitor_id}/snapshots")
async def competitor_snapshot(project_id: str, competitor_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="body must be JSON") from exc
    try:
        return await _run(studio.add_competitor_snapshot, project_dir, competitor_id, payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


# ---- Reusable profile library (OpenMontage-wide, outside every project) ---
#
# Stored under .backlot/studio/ beside Backlot's .backlot/thumbs cache. These
# records are reusable across films; copying one into a project goes through
# the project snapshot routes above/at /channel and never links live data.

async def _json_body(request: Request, max_bytes: int) -> dict:
    """Parse a JSON body only when its declared size is within the bound.

    Library writes are the largest profile records Backlot accepts; refusing
    an oversized body before parsing keeps a hand-rolled request from making
    the loopback server materialize an unbounded payload.
    """
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > max_bytes:
                raise HTTPException(status_code=413, detail="body too large")
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid content-length") from None
    raw = await request.body()
    if len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail="body too large")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail="body must be JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="body must be a JSON object")
    return payload


@library_router.get("/channels")
async def library_channels(request: Request) -> dict:
    _guard(request)
    try:
        return {"channels": await _run(studio.list_library_channels)}
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@library_router.post("/channels")
async def library_channel_create(request: Request) -> dict:
    _guard(request)
    payload = await _json_body(request, 600 * 1024)
    try:
        return await _run(studio.save_library_channel, payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@library_router.get("/channels/{channel_id}")
async def library_channel(channel_id: str, request: Request) -> dict:
    _guard(request)
    try:
        return await _run(studio.get_library_channel, channel_id)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@library_router.put("/channels/{channel_id}")
async def library_channel_save(channel_id: str, request: Request) -> dict:
    _guard(request)
    payload = await _json_body(request, 600 * 1024)
    try:
        return await _run(studio.save_library_channel, payload, channel_id)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@library_router.get("/competitors")
async def library_competitors(request: Request) -> dict:
    _guard(request)
    try:
        return {"competitors": await _run(studio.list_library_competitors)}
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@library_router.post("/competitors")
async def library_competitor_create(request: Request) -> dict:
    _guard(request)
    payload = await _json_body(request, 600 * 1024)
    try:
        return await _run(studio.save_library_competitor, payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@library_router.get("/competitors/{competitor_id}")
async def library_competitor(competitor_id: str, request: Request) -> dict:
    _guard(request)
    try:
        return await _run(studio.get_library_competitor, competitor_id)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@library_router.put("/competitors/{competitor_id}")
async def library_competitor_save(competitor_id: str, request: Request) -> dict:
    _guard(request)
    payload = await _json_body(request, 600 * 1024)
    try:
        return await _run(studio.save_library_competitor, payload, competitor_id)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


# ---- Copy a reusable profile into the current project --------------------
#
# The project file is written once as an independent snapshot with
# library_source provenance; later library edits never propagate. Copy routes
# sit under /{project_id}/library/ so no project competitor or snapshot route
# can shadow a library id.

@router.put("/{project_id}/library/channel/{channel_id}")
async def channel_copy_from_library(project_id: str, channel_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        return await _run(studio.copy_channel_from_library, project_dir, channel_id)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.post("/{project_id}/library/competitors/{competitor_id}")
async def competitor_copy_from_library(project_id: str, competitor_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        return await _run(studio.copy_competitor_from_library, project_dir, competitor_id)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


# ---- Narration lines -----------------------------------------------------

@router.get("/{project_id}/narration")
async def narration(project_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        return await _run(studio.get_narration, project_dir)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.put("/{project_id}/narration")
async def narration_translations_save(project_id: str, request: Request) -> dict:
    # Guarded write: per-line translated text plus the artifact's single
    # target_language, bound to the digest of the artifact the UI rendered.
    _guard(request)
    project_dir = _project_dir(project_id)
    payload = await _json_body(request, studio.MAX_NARRATION_ARTIFACT_BYTES)
    try:
        return await _run(studio.save_narration_translations, project_dir, payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.get("/{project_id}/narration/{line_id}/takes")
async def narration_takes(project_id: str, line_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        return await _run(studio.list_line_takes, project_dir, line_id)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.post("/{project_id}/narration/{line_id}/takes")
async def narration_take_upload(project_id: str, line_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    data = await request.body()
    duration_header = request.headers.get("x-take-duration-seconds")
    try:
        duration = float(duration_header) if duration_header else None
    except ValueError:
        duration = None
    label = request.headers.get("x-take-label") or ""
    try:
        return await _run(
            studio.save_take,
            project_dir,
            line_id,
            data,
            request.headers.get("content-type") or "",
            duration,
            label,
        )
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.post("/{project_id}/narration/{line_id}/takes/{take_id}/select")
async def narration_take_select(project_id: str, line_id: str, take_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        return await _run(studio.select_take, project_dir, line_id, take_id)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.delete("/{project_id}/narration/{line_id}/takes/{take_id}")
async def narration_take_delete(project_id: str, line_id: str, take_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        return await _run(studio.delete_take, project_dir, line_id, take_id)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


# ---- Gate decisions ------------------------------------------------------

@router.post("/{project_id}/stages/{stage}/decision")
async def stage_decision(project_id: str, stage: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="body must be JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="body must be a JSON object")
    try:
        return await _run(
            studio.record_gate_decision,
            project_dir,
            stage,
            payload.get("action"),
            payload.get("feedback") or "",
            payload.get("review_fingerprint"),
        )
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


# ---- Take audio (read-only media, loopback only) -------------------------

_AUDIO_MEDIA_TYPES = {
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
}


@router.get("/{project_id}/takes/{line_id}/{filename}")
async def take_media(project_id: str, line_id: str, filename: str, request: Request) -> FileResponse:
    # <audio src> cannot send a custom header, so the Studio UI fetches this
    # with the token header and plays an object URL. Tokens never go in URLs.
    _guard(request)
    project_dir = _project_dir(project_id)
    folder = project_dir / studio.TAKES_DIRNAME / studio.line_storage_id(line_id)
    target = (folder / filename).resolve()
    try:
        target.relative_to(folder.resolve())
    except ValueError:
        raise HTTPException(status_code=403, detail="path escapes takes") from None
    if not target.is_file():
        raise HTTPException(status_code=404, detail="take not found")
    # FileResponse would guess video/webm from the extension; declare audio so
    # <audio> elements accept the stream.
    media_type = _AUDIO_MEDIA_TYPES.get(target.suffix.lower())
    return FileResponse(target, media_type=media_type)


# ---- Permanent project deletion ------------------------------------------
#
# Two independent confirmations in one JSON body: the exact project id and an
# explicit permanent-delete acknowledgement. Anything less is a 422 and no
# filesystem work happens. The URL project id must equal the body id; that
# keeps a mismatched/replayed body from deleting a different project.

@router.delete("/{project_id}")
async def project_delete(project_id: str, request: Request) -> dict:
    _guard(request)
    _validate_delete_id_shape(project_id)
    payload = await _json_body(request, 4 * 1024)
    confirm_id = payload.get("confirm_project_id")
    acknowledge = payload.get("acknowledge_permanent_delete")
    if not isinstance(confirm_id, str) or confirm_id != project_id:
        raise HTTPException(
            status_code=422,
            detail="confirm_project_id must exactly match the project id",
        )
    if acknowledge is not True:
        raise HTTPException(
            status_code=422,
            detail="acknowledge_permanent_delete must be true",
        )
    return await _run(_delete_project_sync, project_id)
