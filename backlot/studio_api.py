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
import subprocess
import sys
import tempfile
import stat
import threading
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from backlot import local_guard, studio
from lib.paths import EXPORTS_DIR
from lib.paid_outcomes import finish_paid_call

router = APIRouter(prefix="/api/studio", tags=["studio"])
library_router = APIRouter(prefix="/api/studio-library", tags=["studio-library"])


def _asr_language(value: object) -> Optional[str]:
    """Normalize user-facing language labels to faster-whisper ISO-639-1."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip().lower()
    match = re.search(r"\(([a-z]{2})\)", raw)
    if match:
        return match.group(1)
    aliases = {
        "sinhala": "si", "english": "en", "tamil": "ta", "spanish": "es",
        "french": "fr", "german": "de", "hindi": "hi", "arabic": "ar",
        "japanese": "ja", "korean": "ko", "chinese": "zh", "portuguese": "pt",
        "italian": "it", "russian": "ru", "dutch": "nl", "swedish": "sv",
    }
    if raw in aliases:
        return aliases[raw]
    return raw if re.fullmatch(r"[a-z]{2}", raw) else None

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


def _resolve_export_dir(project_id: str, project_resolved: Path) -> Optional[Path]:
    """Return the matching export folder to remove, or None when absent.

    A missing exports root or export folder is not an error. Unsafe shapes
    (links, files, wrong parent) raise 409 before anything is deleted.
    """
    try:
        exports_root = Path(EXPORTS_DIR)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail="exports root is not usable") from exc
    root_is_link = _is_reparse_point(exports_root)
    if not exports_root.exists() and not root_is_link:
        return None
    if root_is_link:
        raise HTTPException(status_code=409, detail="exports root is a link or reparse point")
    try:
        exports_root_resolved = exports_root.resolve(strict=True)
    except OSError as exc:
        raise HTTPException(status_code=409, detail="exports root is not usable") from exc
    if not exports_root.is_dir():
        raise HTTPException(status_code=409, detail="exports root is not a directory")
    if _MODULE_ROOT.is_relative_to(exports_root_resolved):
        raise HTTPException(status_code=409, detail="exports root covers protected source")

    export_dir = exports_root / project_id
    export_is_link = _is_reparse_point(export_dir)
    if not export_dir.exists() and not export_is_link:
        return None
    if export_is_link:
        raise HTTPException(status_code=409, detail="export folder is a link or reparse point")
    if not export_dir.is_dir():
        raise HTTPException(status_code=409, detail="export folder is not a directory")
    try:
        candidate = export_dir.resolve(strict=True)
    except OSError as exc:
        raise HTTPException(status_code=409, detail="export folder is not usable") from exc
    if os.path.normcase(str(candidate.parent)) != os.path.normcase(str(exports_root_resolved)):
        raise HTTPException(status_code=409, detail="export folder is not a direct child of the exports root")
    if os.path.normcase(str(candidate)) != os.path.normcase(str(exports_root_resolved / project_id)):
        raise HTTPException(status_code=409, detail="export folder path does not match its id")
    if _protected_by_module_layout(candidate):
        raise HTTPException(status_code=409, detail="refusing to delete a protected directory")
    if os.path.normcase(str(candidate)) == os.path.normcase(str(project_resolved)):
        return None
    _validate_no_nested_links(export_dir)
    return export_dir


def _delete_project_sync(project_id: str, delete_exports: bool = False) -> dict:
    """Validate and permanently remove exactly one project directory.

    Refuses anything that is not a direct, real directory child of the resolved
    PROJECTS_DIR. The caller must have verified the request token and the exact
    confirmation payload; this function still re-checks the disk before
    ``shutil.rmtree`` so a retargeted link cannot be followed. When
    ``delete_exports`` is true, the matching direct child of EXPORTS_DIR is
    removed too when it exists.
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

        export_dir = _resolve_export_dir(project_id, candidate) if delete_exports else None
        export_deleted = False
        if export_dir is not None:
            try:
                shutil.rmtree(export_dir)
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise HTTPException(
                    status_code=409,
                    detail="export folder could not be deleted; files may be in use",
                ) from exc
            else:
                export_deleted = True

        try:
            shutil.rmtree(project_dir)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail=f"unknown project: {project_id}") from None
        except OSError as exc:
            detail = "project could not be deleted; files may be in use"
            if export_deleted:
                detail += " (export folder was already deleted)"
            raise HTTPException(status_code=409, detail=detail) from exc

    server_mod._invalidate_summary(project_id)
    try:
        server_mod.hub.publish(project_id)
    except Exception:
        pass
    return {"deleted": project_id, "deleted_exports": export_deleted}


def _project_dir(project_id: str) -> Path:
    from backlot.server import _safe_project_dir

    return _safe_project_dir(project_id)


def _guard(request: Request) -> None:
    local_guard.guard(request)


def _studio_error(exc: studio.StudioError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail)


def _run(fn, *args, **kwargs):
    return asyncio.to_thread(fn, *args, **kwargs)


async def _paid_call(request: Request, fn, *args, **kwargs):
    request.state.paid_outcome_pending = True

    def invoke():
        try:
            result = fn(*args, **kwargs)
        except Exception:
            if finish_paid_call() is not None:
                request.state.paid_outcome_unknown = True
            raise
        if finish_paid_call() is not None:
            request.state.paid_outcome_unknown = True
        else:
            request.state.paid_outcome_pending = False
        return result

    return await asyncio.to_thread(invoke)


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


@router.post("/{project_id}/documents/preview")
async def document_preview(project_id: str, request: Request) -> dict:
    _guard(request)
    _project_dir(project_id)
    payload = await _json_body(request, studio.MAX_DOC_BYTES + 4096)
    content = payload.get("content") if isinstance(payload, dict) else None
    if not isinstance(content, str):
        raise HTTPException(status_code=422, detail="content must be text")
    if len(content.encode("utf-8")) > studio.MAX_DOC_BYTES:
        raise HTTPException(status_code=413, detail="document preview is too large")
    return {"preview_html": studio.render_markdown(content)}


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


@router.post("/{project_id}/documents/{doc_id}/apply")
async def document_apply(project_id: str, doc_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    payload = await _json_body(request, studio.MAX_NARRATION_ARTIFACT_BYTES)
    try:
        return await _run(studio.apply_document_artifact, project_dir, doc_id, payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.post("/{project_id}/documents/script/translate")
async def script_translation_preview(project_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    payload = await _json_body(request, 4096)
    expected = payload.get("expected_artifact_digest")
    target = payload.get("target_language")
    if not isinstance(target, str) or not target.strip() or len(target) > studio.MAX_LANGUAGE_CHARS:
        raise HTTPException(status_code=422, detail="target_language is required for this explicit reading preview")
    if not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*|[A-Za-z][A-Za-z ]{1,31}(?: \([A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*\))?", target.strip()):
        raise HTTPException(status_code=422, detail="target_language must be a language tag or name")
    try:
        document = await _run(studio.get_document, project_dir, "script")
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc
    canonical = document.get("canonical_artifact") or {}
    artifact = canonical.get("artifact")
    digest = canonical.get("sha256")
    if not isinstance(artifact, dict) or not digest:
        raise HTTPException(status_code=409, detail="canonical source Script is unavailable")
    if expected != digest:
        raise HTTPException(status_code=409, detail="source Script changed; reload before translating")
    sections = artifact.get("sections")
    if not isinstance(sections, list) or not sections or len(sections) > 200:
        raise HTTPException(status_code=422, detail="translation requires 1–200 source Script sections")
    request_sections = []
    for section in sections:
        if not isinstance(section, dict):
            raise HTTPException(status_code=422, detail="source Script sections must be objects")
        section_id = section.get("id")
        text = section.get("text")
        if not isinstance(section_id, str) or not section_id.strip() or not isinstance(text, str) or not text.strip():
            raise HTTPException(status_code=422, detail="every source Script section needs an id and text")
        if len(text) > studio.MAX_NARRATION_TEXT_CHARS:
            raise HTTPException(status_code=422, detail="a source Script section exceeds the translation text limit")
        request_sections.append({"section_id": section_id, "text": text})
    section_ids = [section["section_id"] for section in request_sections]
    if len(section_ids) != len(set(section_ids)):
        raise HTTPException(status_code=409, detail="source Script section ids are not unique")
    from tools.text.a6_llm import A6LLM
    result = await _paid_call(request, A6LLM().execute, {
        "system_prompt": (
            "Translate the source Script into the requested language only as a personal reading aid. "
            "Preserve section IDs, proper names, quantities, and meaning. Do not add production directions, "
            "voice instructions, or approval claims. Return only a JSON object "
            "{\"translations\":[{\"section_id\":string,\"translated_text\":string}]} with one item per input section."
        ),
        "prompt": json.dumps({"target_language": target.strip(), "sections": request_sections}, ensure_ascii=False),
        "temperature": 0.2,
        "max_tokens": min(12000, max(1000, sum(len(section["text"]) for section in request_sections) * 3)),
    })
    if not result.success:
        raise HTTPException(status_code=503, detail=result.error or "A6 translation unavailable")
    try:
        raw_text = (result.data or {}).get("text") or ""
        raw_text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw_text, flags=re.IGNORECASE)
        decoded = json.loads(raw_text)
        translations = decoded["translations"]
        if not isinstance(translations, list) or len(translations) != len(request_sections):
            raise ValueError("translation count does not match source Script section count")
        by_id = {item["section_id"]: item["translated_text"] for item in translations}
    except (ValueError, TypeError, KeyError):
        raise HTTPException(status_code=502, detail="A6 returned an invalid translation response")
    if set(by_id) != set(section_ids) or not all(isinstance(value, str) and value.strip() for value in by_id.values()):
        raise HTTPException(status_code=502, detail="A6 translation did not return every source Script section")
    return {
        "ephemeral": True,
        "persistence": "page-session-only",
        "expected_artifact_digest": digest,
        "source_language": artifact.get("source_language") or artifact.get("language") or "en",
        "target_language": target.strip(),
        "model": (result.data or {}).get("model"),
        "sections": [{"section_id": section["section_id"], "translated_text": by_id[section["section_id"]]} for section in request_sections],
    }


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
    # Independently selected production narration write: per-line translated text
    # plus the artifact's production target_language, bound to the rendered digest.
    # Script reading previews never call this route.
    _guard(request)
    project_dir = _project_dir(project_id)
    payload = await _json_body(request, studio.MAX_NARRATION_ARTIFACT_BYTES)
    try:
        return await _run(studio.save_narration_translations, project_dir, payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.put("/{project_id}/narration/voice")
async def narration_voice_save(project_id: str, request: Request) -> dict:
    _guard(request)
    payload = await _json_body(request, 4096)
    try:
        return await _run(studio.save_narration_voice, _project_dir(project_id), payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.get("/{project_id}/narration/translation-models")
async def narration_translation_models(project_id: str, request: Request, refresh: bool = False) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    if studio._source_only_narration_selected(project_dir):
        raise HTTPException(status_code=409, detail="production narration is not selected for this source-only film")
    from tools.text.a6_llm import A6LLM, TOKEN_ENV

    if not os.environ.get(TOKEN_ENV, "").strip():
        raise HTTPException(
            status_code=503,
            detail=f"A6 model catalog is not configured: set {TOKEN_ENV} in {Path(__file__).resolve().parent.parent / '.env'} or the server environment, then restart Backlot",
        )
    try:
        models = await asyncio.to_thread(A6LLM().list_models, translation_only=True)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=f"A6 model catalog configuration error: {exc}") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=f"A6 model catalog unavailable: {exc}") from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"A6 model catalog unavailable: {type(exc).__name__}") from exc
    if not models:
        raise HTTPException(status_code=503, detail="No verified A6 translation model is available")
    return {
        "provider": "a6",
        "available": True,
        "models": models,
        "default_model": models[0]["id"],
        "default_language": "si",
        "default_language_name": "Sinhala",
        "refreshed": refresh,
    }


@router.post("/{project_id}/narration/translate")
async def narration_translation_preview(project_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    payload = await _json_body(request, 32 * 1024)
    expected = payload.get("expected_digest")
    target = payload.get("target_language")
    model = payload.get("model")
    consent = payload.get("paid_translation_consent")
    if not isinstance(consent, dict) or consent.get("confirmed") is not True:
        raise HTTPException(status_code=422, detail="explicit paid A6 translation consent is required")
    if consent.get("provider") != "a6" or consent.get("operation") != "narration_translation" or consent.get("cost_acknowledged") is not True:
        raise HTTPException(status_code=422, detail="consent must name A6 narration translation and acknowledge unquoted cost")
    if not isinstance(target, str) or not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*|[A-Za-z][A-Za-z ]{1,31}(?: \([A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*\))?", target.strip()):
        raise HTTPException(status_code=422, detail="target_language must be a language tag or name")
    target = target.strip()
    language_aliases = {"sinhala": "si", "english": "en"}
    target = language_aliases.get(target.lower(), target)
    if not isinstance(model, str) or not model.strip() or len(model.strip()) > 120 or re.search(r"[\x00-\x1f\x7f]", model):
        raise HTTPException(status_code=422, detail="model must be a selected A6 chat model id")
    model = model.strip()
    try:
        current = await _run(studio.get_narration, project_dir)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc
    if not current.get("editable"):
        raise HTTPException(status_code=409, detail="narration revision changed; reload an editable revision before translation")
    if expected != current.get("artifact_digest"):
        raise HTTPException(status_code=409, detail="narration revision changed; reload before translation")
    if consent.get("expected_digest") != expected or consent.get("target_language") != target or consent.get("model") != model:
        raise HTTPException(status_code=409, detail="translation consent does not match this narration revision, target language, and model")
    source_language = str(current.get("source_language") or "en")
    if source_language.lower() not in {"en", "en-us", "en-gb", "english"}:
        raise HTTPException(status_code=422, detail="one-click production translation currently requires English source text")
    if target.lower() in {"en", "en-us", "en-gb", "english"}:
        raise HTTPException(status_code=422, detail="target language must differ from English")
    selected_ids = payload.get("line_ids") or [line["line_id"] for line in current.get("lines", [])]
    if not isinstance(selected_ids, list) or not 1 <= len(selected_ids) <= studio.MAX_NARRATION_LINE_UPDATES:
        raise HTTPException(status_code=422, detail="select at least one narration line")
    selected = {line["line_id"]: line for line in current.get("lines", []) if line["line_id"] in selected_ids}
    if len(selected_ids) != len(set(selected_ids)) or len(selected) != len(selected_ids):
        raise HTTPException(status_code=422, detail="selected lines include an unknown or duplicate line id")
    request_lines = []
    for line_id in selected_ids:
        text = selected[line_id].get("source_text")
        if not isinstance(text, str) or not text.strip() or len(text) > studio.MAX_NARRATION_TEXT_CHARS:
            raise HTTPException(status_code=422, detail=f"source text is missing or too long for {line_id}")
        request_lines.append({"line_id": line_id, "source_text": text})
    from tools.text.a6_llm import A6LLM
    provider = A6LLM()
    try:
        catalog = await asyncio.to_thread(provider.list_models, translation_only=True)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="A6 model catalog unavailable; refresh models before translation") from exc
    if model not in {item["id"] for item in catalog}:
        raise HTTPException(status_code=422, detail="selected model is not in the live A6 chat catalog; refresh models")
    result = await _paid_call(request, provider.execute, {
        "model": model,
        "system_prompt": (
            "Translate production narration from English into the requested target language. "
            "Preserve line_id, proper names, quantities, meaning, and narration tone. Return only JSON "
            "{\"translations\":[{\"line_id\":string,\"translated_text\":string}]} with one item per input line."
        ),
        "prompt": json.dumps({"target_language": target, "lines": request_lines}, ensure_ascii=False),
        "temperature": 0.2,
        "max_tokens": min(12000, max(1000, sum(len(line["source_text"]) for line in request_lines) * 3)),
    })
    if not result.success:
        raise HTTPException(status_code=503, detail=result.error or "A6 translation unavailable")
    latest = await _run(studio.get_narration, project_dir)
    if latest.get("artifact_digest") != expected:
        raise HTTPException(status_code=409, detail="narration changed during A6 translation; discard this draft and reload")
    try:
        raw_text = (result.data or {}).get("text") or ""
        raw_text = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw_text, flags=re.IGNORECASE)
        decoded = json.loads(raw_text)
        translations = decoded["translations"]
        if not isinstance(translations, list) or len(translations) != len(request_lines):
            raise ValueError("translation count mismatch")
        by_id = {item["line_id"]: item["translated_text"] for item in translations}
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        raise HTTPException(status_code=502, detail="A6 returned an invalid translation response") from None
    if set(by_id) != set(selected_ids) or not all(isinstance(value, str) and value.strip() and len(value) <= studio.MAX_NARRATION_TEXT_CHARS for value in by_id.values()):
        raise HTTPException(status_code=502, detail="A6 translation did not return every narration line")
    return {
        "saved": False, "review_required": True, "expected_digest": expected,
        "source_language": "en", "target_language": target,
        "provider": "a6", "model": model,
        "returned_model": (result.data or {}).get("model") or model,
        "cost_status": "unquoted",
        "lines": [{"line_id": line["line_id"], "source_text": line["source_text"], "translated_text": by_id[line["line_id"]], "translated_text_sha256": studio._sha256(by_id[line["line_id"]].encode("utf-8"))} for line in request_lines],
    }


@router.post("/{project_id}/narration/branch")
async def narration_branch(project_id: str, request: Request) -> dict:
    _guard(request)
    payload = await _json_body(request, 4096)
    branch = payload.get("branch") if isinstance(payload, dict) else None
    actor = payload.get("actor") if isinstance(payload, dict) else ""
    try:
        return await _run(
            studio.select_narration_branch, _project_dir(project_id), branch,
            actor=actor if isinstance(actor, str) else "",
            expected_script_digest=payload.get("expected_script_digest"),
            expected_narration_digest=payload.get("expected_narration_digest"),
        )
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.post("/{project_id}/narration/complete")
async def narration_complete(project_id: str, request: Request) -> dict:
    _guard(request)
    payload = await _json_body(request, 4096)
    try:
        result = await _run(studio.complete_simple_narration, _project_dir(project_id), payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc
    from backlot.server import hub
    hub.publish(project_id)
    return result


@router.post("/{project_id}/narration/script-revision")
async def narration_script_revision(project_id: str, request: Request) -> dict:
    _guard(request)
    payload = await _json_body(request, studio.MAX_NARRATION_ARTIFACT_BYTES)
    try:
        result = await _run(studio.revise_script_from_narration, _project_dir(project_id), payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc
    from backlot.server import hub
    hub.publish(project_id)
    return result


@router.post("/{project_id}/narration/prepare")
async def narration_prepare(project_id: str, request: Request) -> dict:
    _guard(request)
    try:
        return await _run(studio.prepare_narration_from_script, _project_dir(project_id))
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.post("/{project_id}/narration/consent-plan")
async def narration_consent_plan(project_id: str, request: Request) -> dict:
    _guard(request)
    payload = await _json_body(request, 8192)
    try:
        return await _run(studio.create_voice_consent_plan, _project_dir(project_id), payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.post("/{project_id}/narration/voice-batch")
async def narration_voice_batch(project_id: str, request: Request) -> dict:
    """Generate an exact planned AI33 batch under standing authorization, without retries."""
    _guard(request)
    payload = await _json_body(request, 32 * 1024)
    project_dir = _project_dir(project_id)
    planned = None
    try:
        consent = studio.validate_voice_batch_consent(payload)
        if not payload.get("plan_id"):
            raise HTTPException(status_code=422, detail="prepare and validate an exact batch generation plan")
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc
    voice_id = payload.get("voice_id")
    voice = payload.get("voice_name")
    line_ids = payload.get("line_ids")
    if not isinstance(voice_id, str) or not re.fullmatch(r"clone_[A-Za-z0-9_-]{1,100}", voice_id):
        raise HTTPException(status_code=422, detail="AI33 clone voice_id is required")
    if not isinstance(voice, str) or not voice.strip() or len(voice) > 120:
        raise HTTPException(status_code=422, detail="AI33 voice name is required")
    if not isinstance(line_ids, list) or not line_ids or len(line_ids) > studio.MAX_TTS_BATCH_LINES:
        raise HTTPException(status_code=422, detail=f"select 1–{studio.MAX_TTS_BATCH_LINES} narration lines")
    current = await _run(studio.get_narration, project_dir)
    if not current.get("editable") or payload.get("expected_digest") != current.get("artifact_digest"):
        raise HTTPException(status_code=409, detail="narration revision changed; reload before generating audio")
    canonical_voice = current.get("voice_selection")
    if not isinstance(canonical_voice, dict) or canonical_voice.get("stale") or canonical_voice.get("voice_id") != voice_id or canonical_voice.get("voice_name") != voice.strip():
        raise HTTPException(status_code=409, detail="save the exact live-catalog voice as canonical before generation")
    selected = {line["line_id"]: line for line in current.get("lines", []) if line["line_id"] in line_ids}
    if len(line_ids) != len(set(line_ids)) or len(selected) != len(line_ids):
        raise HTTPException(status_code=422, detail="selected lines include an unknown or duplicate line id")
    language = consent["generation_language"]
    missing_text = [line_id for line_id, line in selected.items() if not str(line.get("source_text" if language == "source" else "translated_text") or "").strip()]
    if missing_text:
        raise HTTPException(status_code=409, detail=f"save reviewed {language} text before AI33 generation: " + ", ".join(missing_text[:8]))
    try:
        planned = await _run(studio.validate_voice_consent_plan, project_dir, payload)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc
    from tools.audio.ai33_tts import AI33TTS
    catalog = await asyncio.to_thread(AI33TTS().execute, {"operation": "list_voices"})
    if not catalog.success:
        raise HTTPException(status_code=503, detail=catalog.error or "AI33 voice catalog unavailable")
    matches = [item for item in ((catalog.data or {}).get("voices") or [])
               if item.get("id") == voice_id and item.get("name") == voice.strip()]
    if len(matches) != 1:
        raise HTTPException(status_code=422, detail="voice ID and name must match one live AI33 clone catalog entry")
    latest_voice_state = await _run(studio.get_narration, project_dir)
    latest_canonical = latest_voice_state.get("voice_selection")
    if latest_voice_state.get("artifact_digest") != current.get("artifact_digest") or not isinstance(latest_canonical, dict) or latest_canonical.get("stale") or latest_canonical.get("voice_id") != voice_id or latest_canonical.get("voice_name") != voice.strip():
        raise HTTPException(status_code=409, detail="canonical voice or narration revision changed; save and review the exact voice again")
    if payload.get("plan_id"):
        try:
            planned = await _run(studio.consume_voice_consent_plan, project_dir, payload)
        except studio.StudioError as exc:
            raise _studio_error(exc) from exc
    try:
        decision_id = await _run(studio.record_voice_batch_consent, project_dir, dict(
            payload, voice_id=voice_id, voice_name=voice.strip(), line_ids=line_ids,
            narration_digest=current["artifact_digest"], **consent,
        ))
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc
    from tools.audio.tts_selector import TTSSelector
    generated = []
    planned_lines = {line["line_id"]: line for line in (planned.get("lines") or [])} if payload.get("plan_id") else {}
    for line_id in line_ids:
        latest_before_call = await _run(studio.get_narration, project_dir)
        if latest_before_call.get("artifact_digest") != current["artifact_digest"]:
            return {"expected_digest": current["artifact_digest"], "voice_id": voice_id, "voice": voice.strip(),
                    "decision_id": decision_id, "generated": generated,
                    "failure": {"line_id": line_id, "detail": "narration changed before this AI33 request"},
                    "stopped_after_failure": True}
        line = selected[line_id]
        text = line.get("source_text") if language == "source" else line.get("translated_text")
        planned_line = planned_lines.get(line_id)
        if not planned_line or planned_line["text"] != text or planned_line["text_sha256"] != studio._sha256(text.encode("utf-8")):
            raise HTTPException(status_code=409, detail="line text changed after plan validation; generation stopped")
        extension = consent["output_locations"]["format"]
        voice_slug = re.sub(r"[^A-Za-z0-9_-]+", "-", voice.strip()).strip("-_")[:48] or "voice"
        with tempfile.TemporaryDirectory(prefix="backlot-voice-") as temp_dir:
            requested_path = Path(temp_dir) / f"audition_{voice_slug}.{extension}"
            result = await _paid_call(request, TTSSelector().execute, {
                "text": text, "voice_id": voice_id, "voice_name": voice.strip(), "preferred_tool": "ai33_tts",
                "preferred_provider": "ai33", "allowed_providers": ["ai33"],
                "output_path": str(requested_path), **consent["settings"],
                "task_context": {"intent": f"AI33 {language} narration; no automatic retry"},
            })
            output_value = (result.data or {}).get("output") if result.success else None
            output_path = Path(output_value) if output_value else requested_path
            if not result.success or not output_path.is_file():
                return {"expected_digest": current["artifact_digest"], "voice_id": voice_id, "voice": voice.strip(),
                        "decision_id": decision_id, "generated": generated,
                        "failure": {"line_id": line_id, "detail": result.error or "AI33 voice generation failed; acceptance is unknown, do not retry automatically"},
                        "stopped_after_failure": True}
            if planned_line and output_path.suffix.lower() != f".{extension}":
                return {"expected_digest": current["artifact_digest"], "voice_id": voice_id, "voice": voice.strip(),
                        "decision_id": decision_id, "generated": generated,
                        "failure": {"line_id": line_id, "detail": "AI33 output format differs from the exact planned path; no file was saved"},
                        "stopped_after_failure": True}
            audio_bytes = output_path.read_bytes()
            mime = "audio/wav" if output_path.suffix.lower() == ".wav" else "audio/mpeg"
        if len(audio_bytes) > studio.MAX_AUDIO_BYTES:
            return {"expected_digest": current["artifact_digest"], "voice_id": voice_id, "voice": voice.strip(),
                    "decision_id": decision_id, "generated": generated,
                    "failure": {"line_id": line_id, "detail": "generated voice file exceeds Backlot's audio limit"},
                    "stopped_after_failure": True}
        latest = await _run(studio.get_narration, project_dir)
        if latest.get("artifact_digest") != current["artifact_digest"]:
            return {"expected_digest": current["artifact_digest"], "voice_id": voice_id, "voice": voice.strip(),
                    "decision_id": decision_id, "generated": generated,
                    "failure": {"line_id": line_id, "detail": "narration changed during AI33 generation"},
                    "stopped_after_failure": True}
        saved = await _run(studio.save_take, project_dir, line_id, audio_bytes, mime,
                           None, f"AI33 {consent['consent_scope']} · {voice.strip()}",
                           line.get("target_language") if language == "translation" else line.get("source_language") or "", "synthetic", {
                               "source_tool": "tts_selector", "provider": "ai33",
                               "voice_name": (result.data or {}).get("voice_name") or voice.strip(),
                               "voice_id": (result.data or {}).get("voice_id") or voice_id,
                               "task_id": (result.data or {}).get("task_id") or "",
                               "request_id": (result.data or {}).get("request_id") or "",
                                "decision_id": decision_id, "narration_digest": current["artifact_digest"],
                                "settings": consent["settings"], "generation_language": language,
                                "generation_text": text, "generation_text_sha256": studio._sha256(text.encode("utf-8")),
                                "consent_output_path": planned_line["output_path"] if planned_line else "",
                             }, take_id=planned_line["take_id"] if planned_line else None)
        take = saved["take"]
        if take.get("media_path") != planned_line["output_path"]:
            await _run(studio.delete_take, project_dir, line_id, take["take_id"])
            raise HTTPException(status_code=409, detail="saved audio path differs from the exact planned output path; take rolled back")
        selected_takes = await _run(studio.select_take, project_dir, line_id, take["take_id"], expected_digest=current["artifact_digest"])
        take = next(item for item in selected_takes["takes"] if item["take_id"] == take["take_id"])
        try:
            transcribed = await _transcribe_take(project_dir, line_id, take["take_id"], take.get("language") or "en", expected_digest=current["artifact_digest"])
            take["transcript"] = transcribed["transcript_take"]["transcript"]
            take["transcript_error"] = None
            take["needs_transcript_review"] = take["transcript"].get("reviewed") is not True
        except HTTPException as exc:
            if exc.status_code == 404:
                raise
            take = await _record_transcript_error(project_dir, line_id, take["take_id"], exc)
        except Exception as exc:
            take = await _record_transcript_error(project_dir, line_id, take["take_id"], exc)
        generated.append({"line_id": line_id, "take": take, "voice": voice.strip(), "voice_id": voice_id})
        take["speech_mismatch"] = studio.speech_mismatch(take)
        if take["speech_mismatch"]:
            return {
                "expected_digest": current["artifact_digest"], "voice_id": voice_id, "voice": voice.strip(),
                "decision_id": decision_id, "generated": generated, "consent_scope": consent["consent_scope"],
                "failure": {"line_id": line_id, "detail": "The local transcript does not match the requested sentence. Listen to the saved take and check the voice and language before continuing."},
                "stopped_after_failure": True,
            }
    return {"expected_digest": current["artifact_digest"], "voice_id": voice_id, "voice": voice.strip(),
            "decision_id": decision_id, "generated": generated, "consent_scope": consent["consent_scope"]}



@router.get("/{project_id}/narration/voices")
async def narration_voices(project_id: str, request: Request) -> dict:
    """List the live AI33 clone catalog without generating paid audio."""
    _guard(request)
    project_dir = _project_dir(project_id)
    if studio._source_only_narration_selected(project_dir):
        raise HTTPException(status_code=409, detail="production narration is not selected for this source-only film")
    from tools.audio.ai33_tts import AI33TTS

    result = await asyncio.to_thread(AI33TTS().execute, {"operation": "list_voices"})
    if not result.success:
        raise HTTPException(status_code=503, detail=result.error or "AI33 voice catalog unavailable")
    return {
        "provider": "ai33",
        "default_voice_id": "clone_2698781",
        "default_voice_name": "Aaron Ralby",
        "voices": (result.data or {}).get("voices") or [],
    }


async def _record_transcript_error(project_dir: Path, line_id: str, take_id: str, exc: Exception, *, expected_digest=None) -> dict:
    detail = str(exc.detail) if isinstance(exc, HTTPException) else f"{type(exc).__name__}: {exc}"
    detail = (detail.strip() or type(exc).__name__)[:studio.MAX_TRANSCRIPT_ERROR_CHARS]
    try:
        failed = await _run(studio.save_take_transcript_error, project_dir, line_id, take_id, detail, expected_digest=expected_digest)
    except studio.StudioError as save_exc:
        raise _studio_error(save_exc) from save_exc
    return next(item for item in failed["takes"] if item["take_id"] == take_id)


def _local_take_transcript(inputs: dict) -> dict:
    """Use CTranslate2 even if an optional Windows PyTorch DLL cannot load."""
    from tools.analysis.transcriber import Transcriber

    try:
        outcome = Transcriber().execute(inputs)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 126 or "torch" not in str(exc).lower():
            raise
        # CTranslate2 imports torch for its model converters, not inference. Keep
        # the optional import disabled only in this child, never in the server.
        worker = (
            "import json,sys; sys.modules['torch']=None; "
            "from tools.analysis.transcriber import Transcriber; "
            "r=Transcriber().execute(json.load(sys.stdin)); "
            "print(json.dumps(r.data if r.success else None))"
        )
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", worker], cwd=studio.REPO_ROOT,
            input=json.dumps(inputs), capture_output=True, encoding="utf-8", timeout=120,
            env={**os.environ, "HF_HUB_OFFLINE": "1"},
        )
        data = json.loads(result.stdout) if result.returncode == 0 else None
        if not isinstance(data, dict):
            raise RuntimeError("Offline transcription failed. Check the local Whisper base model and PyTorch installation.") from exc
        return data
    if not outcome.success:
        raise RuntimeError(outcome.error or "Local transcription failed")
    return outcome.data or {}


async def _transcribe_take(project_dir: Path, line_id: str, take_id: str, language: str | None, *, expected_digest=None) -> dict:
    """Transcribe one existing take locally; failure never discards its audio."""
    line_id = studio._require_line_id(line_id)
    take_id = studio._require_id(take_id, "take id")
    try:
        await _run(studio._validate_simple_take_access, project_dir, line_id, take_id, expected_digest)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc
    with studio._LOCK:
        index = studio._load_line_index(project_dir, line_id)
        take = next((item for item in index["takes"] if item.get("take_id") == take_id), None)
        if take is None:
            raise HTTPException(status_code=404, detail="unknown take")
        take_path = (studio._takes_root(project_dir) / studio.line_storage_id(line_id) / str(take.get("file") or "")).resolve()
        try:
            take_path.relative_to(studio._takes_root(project_dir).resolve())
        except ValueError:
            raise HTTPException(status_code=409, detail="take path is invalid")
        digest = take.get("sha256")
    if not take_path.is_file() or await _run(studio._file_sha256, take_path) != digest:
        raise HTTPException(status_code=409, detail="take missing or changed; transcription cancelled")
    try:
        with tempfile.TemporaryDirectory(prefix="backlot-transcript-") as temp_dir:
            data = await asyncio.to_thread(_local_take_transcript, {
                "input_path": str(take_path), "language": _asr_language(language),
                "model_size": "base", "diarize": False, "output_dir": temp_dir,
            })
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Local transcription runtime failed: {type(exc).__name__}: {exc}") from exc
    transcript = {
        "language": data.get("language", ""),
        "segments": data.get("segments", []),
        "duration_seconds": data.get("duration_seconds"),
    }
    if await _run(studio._file_sha256, take_path) != digest:
        raise HTTPException(status_code=409, detail="take changed during transcription")
    try:
        await _run(studio.save_take_transcript, project_dir, line_id, take_id, transcript, expected_digest=expected_digest)
        aggregate = await _run(studio.get_narration, project_dir)
        aggregate["transcript_take"] = {"line_id": line_id, "take_id": take_id, "transcript": transcript}
        return aggregate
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
    if not studio._simple_project(project_dir):
        raise HTTPException(status_code=405, detail="Narration takes are generated through the approved AI33 voice batch")
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > studio.MAX_AUDIO_BYTES:
                raise HTTPException(status_code=413, detail="audio is too large")
            if int(declared) <= 0:
                raise HTTPException(status_code=422, detail="audio body is empty")
        except ValueError:
            raise HTTPException(status_code=400, detail="invalid content-length") from None
    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > studio.MAX_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail="audio is too large")
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise HTTPException(status_code=422, detail="audio body is empty")
    try:
        result = await _run(
            studio.save_recorded_take,
            project_dir,
            line_id,
            data,
            request.headers.get("content-type") or "",
            expected_digest=request.headers.get("x-narration-digest"),
            duration_seconds=request.headers.get("x-take-duration-seconds"),
            label=request.headers.get("x-take-label") or "Browser recording",
            language=request.headers.get("x-take-language") or "",
            expected_sha256=request.headers.get("x-take-sha256"),
        )
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc
    from backlot.server import hub
    hub.publish(project_id)
    return result


@router.post("/{project_id}/narration/{line_id}/takes/{take_id}/select")
async def narration_take_select(project_id: str, line_id: str, take_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        index = await _run(studio.list_line_takes, project_dir, line_id)
        take = next((item for item in index.get("takes", []) if item.get("take_id") == take_id), None)
        if not take:
            raise HTTPException(status_code=404, detail="unknown take")
        simple = studio._simple_project(project_dir)
        synthetic = take.get("kind") == "synthetic" and take.get("provenance", {}).get("provider") == "ai33"
        recorded = simple and take.get("kind") == "recorded" and take.get("provenance", {}).get("provider") == "local_recording"
        if not synthetic and not recorded:
            raise HTTPException(status_code=409, detail="Only validated AI33 or simple-project recorded takes can be selected")
        payload = await _json_body(request, 4096)
        expected = payload.get("expected_digest")
        current = await _run(studio.get_narration, project_dir)
        if not isinstance(expected, str) or expected != current.get("artifact_digest"):
            raise HTTPException(status_code=409, detail="narration revision changed; reload before selecting this take")
        if take.get("provenance", {}).get("narration_digest") != expected:
            raise HTTPException(status_code=409, detail="take belongs to a different narration revision")
        take_path = (project_dir / str(take.get("media_path") or "")).resolve()
        try:
            take_path.relative_to(project_dir.resolve())
        except ValueError:
            raise HTTPException(status_code=409, detail="take path is invalid") from None
        if not take_path.is_file() or await _run(studio._file_sha256, take_path) != take.get("sha256"):
            raise HTTPException(status_code=409, detail="take is missing or changed")
        return await _run(studio.select_take, project_dir, line_id, take_id, expected_digest=expected)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.post("/{project_id}/narration/{line_id}/takes/{take_id}/transcribe")
async def narration_take_transcribe(project_id: str, line_id: str, take_id: str, request: Request) -> dict:
    """Run local faster-whisper against one stored take and attach timing evidence."""
    _guard(request)
    payload = await _json_body(request, 16 * 1024)
    project_dir = _project_dir(project_id)
    line_id = studio._require_line_id(line_id)
    take_id = studio._require_id(take_id, "take id")
    expected_digest = payload.get("expected_digest")
    try:
        return await _transcribe_take(project_dir, line_id, take_id,
                                      payload.get("language") if isinstance(payload, dict) else None,
                                      expected_digest=expected_digest)
    except HTTPException as exc:
        if exc.status_code in {404, 409}:
            raise
        await _record_transcript_error(project_dir, line_id, take_id, exc, expected_digest=expected_digest)
        raise


@router.post("/{project_id}/narration/{line_id}/takes/{take_id}/review")
async def narration_take_review(project_id: str, line_id: str, take_id: str, request: Request) -> dict:
    """Explicitly mark a take's transcript evidence as reviewed by a human.

    Automatic ASR attaches word timings with reviewed=False; narration gate
    readiness requires this explicit review route.
    """
    _guard(request)
    payload = await _json_body(request, 4096)
    project_dir = _project_dir(project_id)
    reviewed = payload.get("reviewed") if isinstance(payload, dict) else None
    if not isinstance(reviewed, bool):
        raise HTTPException(status_code=422, detail="reviewed must be a boolean")
    actor = payload.get("actor") if isinstance(payload, dict) else ""
    try:
        return await _run(
            studio.review_take_transcript, project_dir, line_id, take_id,
            reviewed=reviewed, actor=actor if isinstance(actor, str) else "",
            expected_digest=payload.get("expected_digest"),
        )
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc


@router.delete("/{project_id}/narration/{line_id}/takes/{take_id}")
async def narration_take_delete(project_id: str, line_id: str, take_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    payload = await _json_body(request, 4096) if int(request.headers.get("content-length") or 0) > 0 else {}
    try:
        return await _run(studio.delete_take, project_dir, line_id, take_id, expected_digest=payload.get("expected_digest"))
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
        result = await _run(
            studio.record_gate_decision,
            project_dir,
            stage,
            payload.get("action"),
            payload.get("feedback") or "",
            payload.get("review_fingerprint"),
            render_runtime=payload.get("render_runtime"),
            finished_video_played=payload.get("finished_video_played") is True,
            finished_video_sha256=payload.get("finished_video_sha256"),
        )
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc
    from backlot.server import hub
    hub.publish(project_id)
    receipt = result.get("receipt") if isinstance(result, dict) else None
    pipeline_type = (studio._load_checkpoint_file(project_dir, stage) or {}).get("pipeline_type")
    if pipeline_type == "openmontage-studio" and stage in {"script", "compose"} and isinstance(receipt, dict) and result.get("action") == "approve":
        receipt_id = receipt.get("receipt_id")
        if isinstance(receipt_id, str) and studio.approval_receipt_is_current(project_dir, stage, receipt_id):
            from backlot.continuation import notify_approval_committed
            await _run(
                notify_approval_committed, project_dir, stage, receipt_id,
                f"http://127.0.0.1:{request.url.port}",
            )
    return result


@router.get("/{project_id}/stages/{stage}/approval/{receipt_id}")
async def approval_receipt_status(project_id: str, stage: str, receipt_id: str, request: Request) -> dict:
    if stage not in {"script", "compose"} or not re.fullmatch(r"[0-9a-f]{64}", receipt_id):
        raise HTTPException(status_code=404, detail="approval receipt not found")
    token = request.headers.get("X-Openmotion-Kilo-Token")
    if request.client is None or request.client.host not in {"127.0.0.1", "::1"} or not token:
        raise HTTPException(status_code=403, detail="loopback integration token required")
    if request.headers.get("origin") is not None or request.headers.get("referer") is not None:
        raise HTTPException(status_code=403, detail="browser integration requests are forbidden")
    from backlot.continuation import integration_token_is_current
    if not integration_token_is_current(token):
        raise HTTPException(status_code=403, detail="integration token is not current")
    project_dir = _project_dir(project_id)
    current = studio.approval_receipt_is_current(project_dir, stage, receipt_id)
    return {
        "version": 1, "current": current, "project_id": project_id,
        "stage": stage, "receipt_id": receipt_id,
    }


@router.post("/{project_id}/publish/export")
async def publish_local_export(project_id: str, request: Request) -> dict:
    _guard(request)
    project_dir = _project_dir(project_id)
    payload = await _json_body(request, 64 * 1024)
    title = payload.get("title")
    if not isinstance(title, str) or not title.strip():
        raise HTTPException(status_code=422, detail="A title is required for local export")
    export_path = None
    export_existed = False
    previous_export_files: dict[Path, Optional[bytes]] = {}
    checkpoint_path = project_dir / "checkpoint_publish.json"
    artifact_path = project_dir / "artifacts" / "publish_log.json"
    previous_records = {
        path: path.read_bytes() if path.is_file() else None
        for path in (checkpoint_path, artifact_path)
    }
    try:
        compose_receipt = await _run(studio._latest_approval_receipt, project_dir, "compose")
        receipt_id = (compose_receipt or {}).get("receipt_id")
        finished = await _run(studio._finished_video_record, project_dir)
        from tools.publishers.export_bundle import ExportBundle
        inputs = {
            key: value for key, value in payload.items()
            if key not in {"compose_approval_receipt_id", "studio_project_dir", "video_path"}
        }
        inputs.update({
            "title": title.strip(), "video_path": str(project_dir / finished["path"]),
            "project_name": project_id, "studio_project_dir": str(project_dir),
            "compose_approval_receipt_id": receipt_id,
        })
        requested_export = inputs.get("export_dir")
        if requested_export:
            export_path = Path(str(requested_export)).expanduser().resolve()
        else:
            export_path = ExportBundle._default_export_dir(
                Path(inputs["video_path"]), inputs["project_name"],
            ).expanduser().resolve()
        export_existed = export_path.exists()
        if export_existed and export_path.is_dir():
            for path in export_path.rglob("*"):
                if path.is_file():
                    previous_export_files[path] = path.read_bytes()
        result = await _run(ExportBundle().execute, inputs)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc
    if not result.success:
        raise HTTPException(status_code=409, detail=result.error or "Local export failed")
    data = result.data or {}
    publish_log = data.get("publish_log")
    if not isinstance(publish_log, dict):
        raise HTTPException(status_code=409, detail="Local export did not return a publish log")
    try:
        checkpoint = studio._load_checkpoint_file(project_dir, "publish")
        artifacts = dict((checkpoint or {}).get("artifacts") or {})
        artifacts["publish_log"] = publish_log
        from lib.checkpoint import write_checkpoint
        await _run(
            write_checkpoint, project_dir.parent, project_id, "publish", "completed",
            artifacts, pipeline_type="openmontage-studio",
            style_playbook=(checkpoint or {}).get("style_playbook"),
            checkpoint_policy=(checkpoint or {}).get("checkpoint_policy") or "guided",
            human_approval_required=False, human_approved=False,
            review=(checkpoint or {}).get("review"),
            cost_snapshot=(checkpoint or {}).get("cost_snapshot"),
            metadata={
                **((checkpoint or {}).get("metadata") or {}),
                "compose_approval_receipt_id": receipt_id,
                "compose_export_verified": True,
            },
        )
        await _run(studio._atomic_write_json, project_dir / "artifacts" / "publish_log.json", publish_log)
        document = await _run(studio.save_document, project_dir, "publish", {
            "content": studio._artifact_markdown("publish_log", publish_log),
            "title": "Local export", "kind": "publish", "artifact": publish_log,
            "note": "exported after finished-video approval",
        })
    except Exception as exc:
        if isinstance(exc, HTTPException):
            raise
        if export_path is not None and not export_existed and export_path.is_dir():
            allowed_roots = (project_dir.resolve(), EXPORTS_DIR.resolve())
            if any(export_path == root or root in export_path.parents for root in allowed_roots):
                shutil.rmtree(export_path, ignore_errors=True)
        for path, previous in previous_records.items():
            try:
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(previous)
            except OSError:
                pass
        if export_existed and export_path is not None and export_path.is_dir():
            for path in export_path.rglob("*"):
                if path.is_file() and path not in previous_export_files:
                    try:
                        path.unlink()
                    except OSError:
                        pass
            for path, previous in previous_export_files.items():
                try:
                    path.write_bytes(previous)
                except OSError:
                    pass
        raise HTTPException(status_code=409, detail=f"Export was created but its Studio record could not be saved: {exc}") from exc
    from backlot.server import hub
    hub.publish(project_id)
    return {"export": data, "publish_log": publish_log, "document": document}


@router.get("/{project_id}/finished-video")
async def finished_video_media(project_id: str, request: Request) -> FileResponse:
    # The UI fetches this with X-Backlot-Token and plays an object URL.
    _guard(request)
    project_dir = _project_dir(project_id)
    try:
        video = studio._finished_video_record(project_dir)
    except studio.StudioError as exc:
        raise _studio_error(exc) from exc
    target = (project_dir / video["path"]).resolve()
    media_types = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime"}
    return FileResponse(target, media_type=media_types.get(target.suffix.lower()))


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
    delete_exports = payload.get("delete_exports", False)
    if not isinstance(delete_exports, bool):
        raise HTTPException(
            status_code=422,
            detail="delete_exports must be a boolean",
        )
    return await _run(_delete_project_sync, project_id, delete_exports)
