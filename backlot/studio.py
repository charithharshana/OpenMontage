"""Backlot Studio — guarded, project-local workflow data.

Studio owns only collaboration data that Backlot itself writes:

    projects/<id>/studio/documents/<doc_id>/...   versioned source documents
    projects/<id>/studio/channel_profile.json      project channel snapshot
    projects/<id>/studio/competitors.json          project competitor profiles/snapshots
    projects/<id>/studio/gate_decisions.jsonl      local gate decision log
    projects/<id>/narration_takes/<line_id>/...    per-line AI33 generated takes
    projects/<id>/artifacts/narration_lines.json   canonical line text and
                                                   guarded per-line translation
                                                   edits (validated + atomic)

Reusable profile library (OpenMontage-wide, outside every project and beside
Backlot's existing ``.backlot/thumbs`` cache):

    .backlot/studio/channels.json                  reusable channel profiles
    .backlot/studio/competitors.json               reusable competitor profiles

Copying a library profile into a project writes a standalone project snapshot
with ``library_source`` provenance. The project file never reads the library
again, so later library edits cannot silently change a film's saved profile.
Project ``/channel`` and ``/competitors`` routes remain the snapshot routes
that the skills already use.

Canonical pipeline state stays canonical: gate decisions are written through
``lib.checkpoint.write_checkpoint`` so artifact schemas, gate enforcement, and
stage prerequisites remain the module's responsibility. Nothing here writes a
pipeline manifest, artifact schema, or measured pipeline output.
"""

from __future__ import annotations

import copy
import hashlib
import html
import json
import os
import re
import subprocess
import tempfile
import threading
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from backlot import STANDING_PAID_GENERATION_POLICY
from lib.paths import REPO_ROOT
from lib.checkpoint import validation_error_detail

STUDIO_DIRNAME = "studio"
DOCUMENTS_DIRNAME = "documents"
TAKES_DIRNAME = "narration_takes"
GATE_LOG_FILENAME = "gate_decisions.jsonl"
CHANNEL_FILENAME = "channel_profile.json"
COMPETITORS_FILENAME = "competitors.json"

LIBRARY_DIRNAME = "studio"
LIBRARY_CHANNELS_FILENAME = "channels.json"
LIBRARY_COMPETITORS_FILENAME = "competitors.json"

MAX_DOC_BYTES = 512 * 1024
MAX_CHANNEL_BYTES = 64 * 1024
MAX_COMPETITOR_BYTES = 128 * 1024
MAX_LIBRARY_CHANNEL_BYTES = 256 * 1024
MAX_LIBRARY_COMPETITOR_BYTES = 512 * 1024
MAX_LIBRARY_CHANNELS = 100
MAX_LIBRARY_COMPETITORS = 100
MAX_LIBRARY_SNAPSHOTS = 50
MAX_AUDIO_BYTES = 32 * 1024 * 1024
MAX_NOTE_CHARS = 2000
MAX_TAKES_PER_LINE = 32
MAX_TTS_BATCH_LINES = 200
MAX_NARRATION_TEXT_CHARS = 8000
MAX_NARRATION_LINE_UPDATES = 5000
MAX_NARRATION_ARTIFACT_BYTES = 8 * 1024 * 1024
MAX_LANGUAGE_CHARS = 40
MAX_TRANSCRIPT_ERROR_CHARS = 1000
MAX_FINGERPRINT_FILE_BYTES = 8 * 1024 * 1024
MAX_BOUND_DOCUMENTS = 50
MAX_CANONICAL_ARTIFACT_FILES = 50

NARRATION_STAGE = "narration_lines"
NARRATION_ARTIFACT_FILENAME = "narration_lines.json"
RENDER_RUNTIMES = ("remotion", "hyperframes", "ffmpeg")
FINGERPRINT_VERSION = "3"
MATERIALIZED_TAKES_DIRNAME = "backlot-takes"

AUDIO_TYPES = {
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
}

# --- Studio progress view bounds -------------------------------------------
# The progress aggregate is polled by the Studio page, so every part of it is
# bounded: stages, artifact names per stage, document refs, scanned artifact
# files, preview text, and the bytes of any standalone artifact JSON read only
# to build a small preview.
MAX_PROGRESS_STAGES = 40
MAX_STAGE_ARTIFACTS = 6
MAX_STAGE_DOCUMENTS = 4
MAX_SETUP_DOCUMENTS = 12
MAX_UNASSIGNED_ARTIFACTS = 6
MAX_ARTIFACT_FILES_SCAN = 40
MAX_ARTIFACT_PREVIEW_BYTES = 512 * 1024
MAX_PREVIEW_TITLE_CHARS = 140
MAX_PREVIEW_SUMMARY_CHARS = 320
MAX_PREVIEW_COUNTS = 4
MAX_STAGE_ERROR_CHARS = 300
MAX_DOC_REF_TITLE_CHARS = 160
MAX_KIND_CHARS = 40
MAX_TIME_CHARS = 40
MAX_CHECKPOINT_BYTES = 4 * 1024 * 1024
MAX_PROGRESS_DOC_SCAN = 60
MAX_PARTIAL_FIELDS = 6
MAX_PARTIAL_VALUE_CHARS = 120
MAX_ARTIFACT_MARKDOWN_CHARS = 20000
MAX_EXPORT_MEDIA_FILES = 12
MAX_EXPORT_MEDIA_SCAN = 200
EXPORT_VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov"}

STAGE_LABELS = {
    "research": "Research",
    "proposal": "Proposal",
    "script": "Script",
    "scene_plan": "Scene plan",
    "narration_lines": "Narration lines",
    "assets": "Assets",
    "edit": "Edit",
    "compose": "Finished video",
    "publish": "Local export",
}

ARTIFACT_LABELS = {
    "research_brief": "Research brief",
    "brief": "Brief",
    "proposal_packet": "Proposal packet",
    "decision_log": "Decision log",
    "script": "Script",
    "scene_plan": "Scene plan",
    "narration_lines": "Narration lines",
    "asset_manifest": "Asset manifest",
    "edit_decisions": "Edit decisions",
    "render_report": "Render report",
    "final_review": "Final review",
    "publish_log": "Publish log",
}

# Same fallback map the board uses when a manifest stage omits `produces`.
STAGE_ARTIFACTS = {
    "research": ["research_brief"],
    "proposal": ["proposal_packet", "decision_log"],
    "idea": ["brief"],
    "script": ["script"],
    "scene_plan": ["scene_plan"],
    "narration_lines": ["narration_lines"],
    "assets": ["asset_manifest"],
    "edit": ["edit_decisions"],
    "compose": ["render_report", "final_review"],
    "publish": ["publish_log"],
}

# Every artifact name this module can preview or fall back to.
STAGE_ARTIFACTS_ALL = sorted({
    name for names in STAGE_ARTIFACTS.values() for name in names
})

DOCUMENT_STAGE_ALIASES = {
    "research": "research", "research-brief": "research",
    "proposal": "proposal", "proposal-packet": "proposal",
    "decision-log": "proposal",
    "script": "script",
    "narration-lines": "narration_lines",
    "scene-plan": "scene_plan",
    "assets": "assets", "asset-manifest": "assets",
    "edit": "edit", "edit-decisions": "edit",
    "compose": "compose", "render-report": "compose",
    "final-review": "compose",
    "publish": "publish", "publish-log": "publish",
}

_LOCK = threading.RLock()
_DOC_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_STAGE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_ARTIFACT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class StudioError(Exception):
    """A request error with an HTTP status the server can surface."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_json(path: Path) -> Any:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError, UnicodeError):
        return None


def _load_json_limited(path: Path, max_bytes: int) -> Any:
    """Read JSON only when the file is within a known bound.

    Library files are user-editable on disk; refusing an oversized file keeps
    a hand-written multi-hundred-MB JSON from being parsed into memory.
    """
    try:
        if path.stat().st_size > max_bytes:
            return None
    except OSError:
        return None
    return _load_json(path)



def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
    os.replace(tmp, path)


def _atomic_write_json(path: Path, payload: Any) -> None:
    _atomic_write_bytes(
        path, json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
    )


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _sanitize_library_source(value: Any) -> Optional[dict]:
    """Project files are local inputs, but the API/UI should only ever see the
    small, known provenance shape Backlot writes."""
    if not isinstance(value, dict):
        return None
    source_id = value.get("id")
    if not isinstance(source_id, str) or not source_id:
        return None
    out: dict[str, Any] = {
        "kind": value.get("kind") if isinstance(value.get("kind"), str) else "",
        "id": source_id[:120],
    }
    for key in ("updated_at", "copied_at"):
        item = value.get(key)
        if isinstance(item, str) and item:
            out[key] = item[:64]
    digest = value.get("sha256")
    if isinstance(digest, str) and _SHA256_RE.match(digest):
        out["sha256"] = digest
    if value.get("edited") is True:
        out["edited"] = True
    return out



def _clean_text(value: Any, field: str, limit: int, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise StudioError(422, f"{field} must be text")
    value = value.strip()
    if len(value) > limit:
        raise StudioError(422, f"{field} is too long (max {limit} characters)")
    if required and not value:
        raise StudioError(422, f"{field} is required")
    return value


def _clean_string_list(
    value: Any, field: str, *, max_items: int = 50, max_len: int = 200
) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",")]
    if not isinstance(value, list):
        raise StudioError(422, f"{field} must be a list of strings")
    out: list[str] = []
    for item in value:
        if item is None or item == "":
            continue
        if not isinstance(item, str):
            raise StudioError(422, f"{field} must be a list of strings")
        item = item.strip()
        if not item:
            continue
        if len(item) > max_len:
            raise StudioError(422, f"{field} entries are too long (max {max_len})")
        out.append(item)
        if len(out) >= max_items:
            break
    return out


def _as_number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _as_count(value: Any) -> Optional[int]:
    number = _as_number(value)
    if number is None or number < 0 or number != int(number):
        return None
    return int(number)


def _require_stage(stage: str) -> str:
    if not isinstance(stage, str) or not _STAGE_RE.match(stage):
        raise StudioError(400, "invalid stage name")
    return stage


def _require_doc_id(doc_id: str) -> str:
    if not isinstance(doc_id, str) or not _DOC_ID_RE.match(doc_id):
        raise StudioError(400, "invalid document id")
    return doc_id


def _require_id(value: str, field: str) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise StudioError(400, f"invalid {field}")
    return value


def _require_line_id(value: str) -> str:
    """Narration line ids come from the artifact, so accept any non-path text.

    Storage is derived with ``line_storage_id`` — the raw id never becomes a
    path component, so spaces or punctuation are safe here.
    """
    if not isinstance(value, str) or not value.strip() or len(value) > 120:
        raise StudioError(400, "invalid line id")
    if any(char in value for char in ("/", "\\", ":", "\x00")) or value in (".", ".."):
        raise StudioError(400, "invalid line id")
    return value.strip()


def _slug(text: str, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text).strip().lower()).strip("-")
    return (slug or fallback)[:64]


def line_storage_id(raw: Any) -> str:
    """Filesystem-safe per-line take folder name."""
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", str(raw or "").strip()).strip("-._")
    if not value:
        value = "line"
    return value[:80]


# ---------------------------------------------------------------------------
# Markdown preview (escape everything first, then decorate a small subset)
# ---------------------------------------------------------------------------

_MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
_MD_CODE = re.compile(r"`([^`\n]+)`")
_MD_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_MD_ITALIC = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_MD_UNDER = re.compile(r"(?<!\w)_([^_\n]+)_(?!\w)")
_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_MD_HR = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_MD_UL = re.compile(r"^\s*[-*+]\s+(.*)$")
_MD_OL = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_MD_FENCE = re.compile(r"^\s*```([A-Za-z0-9_+-]*)\s*$")


def _inline_md(text: str) -> str:
    out = html.escape(text, quote=False)
    out = _MD_CODE.sub(lambda match: f"<code>{match.group(1)}</code>", out)
    out = _MD_LINK.sub(
        lambda match: (
            f'<a href="{match.group(2)}" rel="noreferrer noopener">'
            f"{match.group(1)}</a>"
        ),
        out,
    )
    out = _MD_BOLD.sub(lambda match: f"<strong>{match.group(1)}</strong>", out)
    out = _MD_ITALIC.sub(lambda match: f"<em>{match.group(1)}</em>", out)
    out = _MD_UNDER.sub(lambda match: f"<em>{match.group(1)}</em>", out)
    return out


def render_markdown(source: str) -> str:
    """Render a safe, small markdown subset to HTML (no raw HTML passthrough)."""
    lines = str(source or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    index = 0
    list_open: Optional[str] = None

    def close_list() -> None:
        nonlocal list_open
        if list_open:
            out.append(f"</{list_open}>")
            list_open = None

    while index < len(lines):
        line = lines[index]
        fence = _MD_FENCE.match(line)
        if fence:
            close_list()
            code: list[str] = []
            index += 1
            while index < len(lines) and not _MD_FENCE.match(lines[index]):
                code.append(lines[index])
                index += 1
            index += 1
            language = fence.group(1) or ""
            attr = f' class="language-{html.escape(language)}"' if language else ""
            out.append(f"<pre><code{attr}>{html.escape(chr(10).join(code))}</code></pre>")
            continue

        if not line.strip():
            close_list()
            index += 1
            continue

        if _MD_HR.match(line):
            close_list()
            out.append("<hr>")
            index += 1
            continue

        heading = _MD_HEADING.match(line.strip())
        if heading:
            close_list()
            level = len(heading.group(1))
            out.append(f"<h{level}>{_inline_md(heading.group(2))}</h{level}>")
            index += 1
            continue

        if line.lstrip().startswith(">"):
            close_list()
            quote: list[str] = []
            while index < len(lines) and lines[index].lstrip().startswith(">"):
                quote.append(lines[index].lstrip()[1:].lstrip())
                index += 1
            out.append(f"<blockquote><p>{_inline_md(' '.join(quote))}</p></blockquote>")
            continue

        bullet = _MD_UL.match(line)
        ordered = _MD_OL.match(line)
        if bullet or ordered:
            tag = "ul" if bullet else "ol"
            if list_open != tag:
                close_list()
                out.append(f"<{tag}>")
                list_open = tag
            out.append(f"<li>{_inline_md((bullet or ordered).group(1))}</li>")
            index += 1
            continue

        close_list()
        paragraph = [line.strip()]
        index += 1
        while index < len(lines):
            nxt = lines[index]
            if (
                not nxt.strip()
                or _MD_FENCE.match(nxt)
                or _MD_HEADING.match(nxt.strip())
                or _MD_HR.match(nxt)
                or _MD_UL.match(nxt)
                or _MD_OL.match(nxt)
                or nxt.lstrip().startswith(">")
            ):
                break
            paragraph.append(nxt.strip())
            index += 1
        out.append(f"<p>{_inline_md(' '.join(paragraph))}</p>")

    close_list()
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Project roots
# ---------------------------------------------------------------------------

def studio_root(project_dir: Path) -> Path:
    return Path(project_dir) / STUDIO_DIRNAME


def _documents_root(project_dir: Path) -> Path:
    return studio_root(project_dir) / DOCUMENTS_DIRNAME


def _takes_root(project_dir: Path) -> Path:
    return Path(project_dir) / TAKES_DIRNAME


def read_gate_log(project_dir: Path, limit: int = 50) -> list[dict]:
    path = studio_root(project_dir) / GATE_LOG_FILENAME
    entries: list[dict] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    item = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    entries.append(item)
    except OSError:
        return []
    return entries[-max(1, limit):]


def _append_gate_log(project_dir: Path, entry: dict) -> None:
    path = studio_root(project_dir) / GATE_LOG_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Versioned documents
# ---------------------------------------------------------------------------

def _doc_dir(project_dir: Path, doc_id: str) -> Path:
    return _documents_root(project_dir) / _require_doc_id(doc_id)


def _read_doc_manifest(project_dir: Path, doc_id: str) -> Optional[dict]:
    manifest = _load_json(_doc_dir(project_dir, doc_id) / "manifest.json")
    return manifest if isinstance(manifest, dict) else None


def _public_doc(manifest: dict) -> dict:
    latest_version = manifest.get("latest_version") or 0
    latest = next(
        (v for v in (manifest.get("versions") or [])
         if isinstance(v, dict) and v.get("version") == latest_version),
        None,
    )
    return {
        "doc_id": manifest.get("doc_id"),
        "canonical_stage": _document_stage(str(manifest.get("doc_id") or ""), manifest),
        "title": manifest.get("title") or manifest.get("doc_id"),
        "kind": manifest.get("kind") or "doc",
        "created_at": manifest.get("created_at"),
        "updated_at": manifest.get("updated_at"),
        "latest_version": latest_version,
        "latest_sha256": (latest or {}).get("sha256"),
        "projection_status": (latest or {}).get("projection_status") or "draft",
        "artifact_digest": (latest or {}).get("artifact_digest"),
        "versions": [
            {
                "version": v.get("version"),
                "created_at": v.get("created_at"),
                "sha256": v.get("sha256"),
                "bytes": v.get("bytes"),
                "note": v.get("note") or "",
                "projection_status": v.get("projection_status") or "draft",
                "artifact_digest": v.get("artifact_digest"),
                "candidate_artifact_digest": v.get("candidate_artifact_digest"),
            }
            for v in (manifest.get("versions") or [])
            if isinstance(v, dict)
        ],
    }


def _projection_invalidations_path(project_dir: Path) -> Path:
    return studio_root(Path(project_dir)) / "projection_invalidations.jsonl"


def _append_projection_invalidation(project_dir: Path, entry: dict) -> None:
    path = _projection_invalidations_path(project_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


def read_projection_invalidations(project_dir: Path, limit: int = 200) -> list[dict]:
    path = _projection_invalidations_path(project_dir)
    entries: list[dict] = []
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for raw in handle:
                try:
                    value = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if isinstance(value, dict):
                    entries.append(value)
    except OSError:
        return []
    return entries[-max(1, limit):]


def _active_projection_invalidation(project_dir: Path, stage: str, checkpoint: dict) -> Optional[dict]:
    timestamp = checkpoint.get("timestamp")
    latest: Optional[dict] = None
    for entry in read_projection_invalidations(project_dir):
        if entry.get("stage") != stage:
            continue
        if timestamp and str(entry.get("checkpoint_timestamp") or "") != str(timestamp):
            continue
        if entry.get("kind") in {"approval_recorded", "canonical_artifact_applied"}:
            latest = None
        elif entry.get("kind") == "projection_draft_saved":
            latest = entry
    return latest


def _simple_project(project_dir: Path) -> bool:
    return _project_pipeline_type(Path(project_dir), _load_stage_checkpoints(Path(project_dir))) == "openmontage-simple"


def _canonical_artifact_value(project_dir: Path, stage: str, name: str, checkpoint: Optional[dict]) -> tuple[Optional[dict], Optional[Path]]:
    path = Path(project_dir) / "artifacts" / f"{name}.json"
    standalone = _load_json_limited(path, MAX_ARTIFACT_PREVIEW_BYTES)
    if isinstance(standalone, dict):
        return standalone, path
    value = ((checkpoint or {}).get("artifacts") or {}).get(name)
    if isinstance(value, dict):
        return value, None
    if isinstance(value, str) and value:
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = Path(project_dir) / candidate
        try:
            resolved = candidate.resolve()
            resolved.relative_to(Path(project_dir).resolve())
        except (ValueError, OSError):
            return None, None
        artifact = _load_json_limited(resolved, MAX_ARTIFACT_PREVIEW_BYTES)
        return (artifact, resolved) if isinstance(artifact, dict) else (None, None)
    if name == "decision_log":
        root_log = _load_json_limited(Path(project_dir) / "decision_log.json", MAX_ARTIFACT_PREVIEW_BYTES)
        if isinstance(root_log, dict):
            return root_log, Path(project_dir) / "decision_log.json"
    return None, None


def _canonical_document_descriptors(project_dir: Path) -> list[dict]:
    project_dir = Path(project_dir)
    from lib.pipeline_loader import load_pipeline_readonly
    try:
        manifest = load_pipeline_readonly("openmontage-simple")
    except Exception as exc:
        raise StudioError(409, "simple pipeline manifest is unavailable") from exc
    checkpoints = _load_stage_checkpoints(project_dir)
    descriptors = []
    for stage in manifest.get("stages") or []:
        if not isinstance(stage, dict) or not isinstance(stage.get("name"), str):
            continue
        stage_name = stage["name"]
        checkpoint = checkpoints.get(stage_name)
        metadata = (checkpoint or {}).get("metadata")
        for name in stage.get("produces") or []:
            if not isinstance(name, str) or not _ARTIFACT_NAME_RE.match(name):
                continue
            artifact, path = _canonical_artifact_value(project_dir, stage_name, name, checkpoint)
            if not isinstance(artifact, dict):
                continue
            digest = _canonical_json_digest(artifact)
            checkpoint_value = ((checkpoint or {}).get("artifacts") or {}).get(name)
            checkpoint_digest = _canonical_json_digest(checkpoint_value) if isinstance(checkpoint_value, dict) else None
            descriptors.append({
                "doc_id": name,
                "kind": name,
                "stage": stage_name,
                "artifact": artifact,
                "artifact_digest": digest,
                "checkpoint_digest": checkpoint_digest,
                "path": path,
                "checkpoint": checkpoint,
                "stale": bool(checkpoint_digest and checkpoint_digest != digest),
            })
    return descriptors


def _canonical_document_source(name: str, artifact: dict) -> str:
    projection = _artifact_markdown(name, artifact)
    if projection.strip():
        return projection
    return json.dumps(artifact, indent=2, ensure_ascii=False)


def _canonical_document_view(descriptor: dict, *, include_content: bool) -> dict:
    artifact = descriptor["artifact"]
    source = _canonical_document_source(descriptor["doc_id"], artifact)
    raw = source.encode("utf-8")
    timestamp = (descriptor.get("checkpoint") or {}).get("timestamp")
    if descriptor.get("path") is not None:
        try:
            timestamp = datetime.fromtimestamp(descriptor["path"].stat().st_mtime, timezone.utc).isoformat()
        except OSError:
            pass
    title = _first_text(artifact.get("title"), artifact.get("name")) or _artifact_label(descriptor["doc_id"])
    view = {
        "doc_id": descriptor["doc_id"],
        "title": title,
        "kind": descriptor["kind"],
        "created_at": timestamp,
        "updated_at": timestamp,
        "latest_version": 1,
        "latest_sha256": _sha256(raw),
        "projection_status": "canonical",
        "artifact_digest": descriptor["artifact_digest"],
        "canonical_stage": descriptor["stage"],
        "read_only": True,
        "document_source": "canonical",
        "stale": descriptor["stale"],
        "versions": [{
            "version": 1,
            "created_at": timestamp,
            "sha256": _sha256(raw),
            "bytes": len(raw),
            "note": "Derived read-only canonical artifact",
            "projection_status": "canonical",
            "artifact_digest": descriptor["artifact_digest"],
            "candidate_artifact_digest": None,
        }],
    }
    if include_content:
        view.update({
            "version": 1,
            "source": source,
            "preview_html": render_markdown(source),
            "sha256": _sha256(raw),
            "note": "Derived read-only canonical artifact",
            "canonical_artifact": {
                "name": descriptor["doc_id"],
                "artifact": artifact,
                "sha256": descriptor["artifact_digest"],
                "file_sha256": _file_sha256(descriptor["path"]) if descriptor.get("path") and descriptor["path"].is_file() else None,
            },
        })
    return view


def list_documents(project_dir: Path) -> list[dict]:
    if _simple_project(project_dir):
        documents = []
        for item in _canonical_document_descriptors(project_dir):
            manifest = _read_doc_manifest(project_dir, "script") if item["doc_id"] == "script" else None
            if isinstance(manifest, dict):
                view = _public_doc(manifest)
                view.update({"canonical_stage": "script", "document_source": "versioned"})
                documents.append(view)
            else:
                documents.append(_canonical_document_view(item, include_content=False))
        return documents
    root = _documents_root(project_dir)
    if not root.is_dir():
        return []
    docs = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.name.startswith((".", "_")):
            continue
        manifest = _load_json(entry / "manifest.json")
        if isinstance(manifest, dict):
            docs.append(_public_doc(manifest))
    docs.sort(key=lambda d: str(d.get("updated_at") or ""), reverse=True)
    return docs


def get_document(project_dir: Path, doc_id: str, version: Optional[int] = None) -> dict:
    simple = _simple_project(project_dir)
    if simple:
        _require_doc_id(doc_id)
        descriptor = next((item for item in _canonical_document_descriptors(project_dir) if item["doc_id"] == doc_id), None)
        if descriptor is None:
            raise StudioError(404, f"unknown document: {doc_id}")
        if doc_id != "script" or _read_doc_manifest(project_dir, "script") is None:
            if version not in (None, 1):
                raise StudioError(404, f"unknown version: {version}")
            return _canonical_document_view(descriptor, include_content=True)
    manifest = _read_doc_manifest(project_dir, doc_id)
    if manifest is None:
        raise StudioError(404, f"unknown document: {doc_id}")
    versions = [v for v in (manifest.get("versions") or []) if isinstance(v, dict)]
    if not versions:
        raise StudioError(404, "document has no versions")
    wanted = manifest.get("latest_version") if version is None else version
    entry = next((v for v in versions if v.get("version") == wanted), None)
    if entry is None:
        raise StudioError(404, f"unknown version: {version}")
    source_path = _doc_dir(project_dir, doc_id) / str(entry.get("file") or "")
    try:
        source = source_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        raise StudioError(404, "document version file missing")
    payload = _public_doc(manifest)
    payload.update({
        "version": entry.get("version"),
        "source": source,
        "preview_html": render_markdown(source),
        "sha256": entry.get("sha256"),
        "created_at": entry.get("created_at"),
        "note": entry.get("note") or "",
    })
    canonical = _canonical_document_artifact(project_dir, doc_id, manifest)
    payload["canonical_stage"] = _document_stage(doc_id, manifest)
    if canonical:
        payload["canonical_artifact"] = canonical
    candidate_path = _doc_dir(project_dir, doc_id) / str(
        entry.get("candidate_file") or f"v{int(entry.get('version') or 0):03d}.json"
    )
    candidate = _load_json_limited(candidate_path, MAX_ARTIFACT_PREVIEW_BYTES)
    if isinstance(candidate, dict):
        payload["candidate_artifact"] = {
            "file": candidate_path.name,
            "artifact": candidate,
            "sha256": _canonical_json_digest(candidate),
        }
        if version is not None and entry.get("candidate_artifact_digest") == _canonical_json_digest(candidate):
            payload["canonical_artifact"] = {
                "name": doc_id,
                "artifact": candidate,
                "sha256": _canonical_json_digest(candidate),
                "file_sha256": _file_sha256(candidate_path),
                "version": entry.get("version"),
            }
    return payload


def _canonical_json_digest(artifact: dict) -> str:
    encoded = json.dumps(
        artifact, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return _sha256(encoded)


def _document_artifact_digest(project_dir: Path, doc_id: str, manifest: dict, supplied: Any = None) -> Optional[str]:
    canonical = _canonical_document_artifact(project_dir, doc_id, manifest)
    if canonical:
        return canonical["sha256"]
    if isinstance(supplied, dict):
        return _canonical_json_digest(supplied)
    stage = _document_stage(doc_id, manifest)
    if stage:
        tokens = {_normalized_token(doc_id), _normalized_token(manifest.get("kind"))}
        names = list(STAGE_ARTIFACTS.get(stage, []))
        names.sort(key=lambda name: (0 if _normalized_token(name) in tokens else 1, name))
        for name in names:
            path = Path(project_dir) / "artifacts" / f"{name}.json"
            artifact = _load_json_limited(path, MAX_ARTIFACT_PREVIEW_BYTES)
            if isinstance(artifact, dict):
                return _canonical_json_digest(artifact)
            checkpoint = _load_checkpoint_file(Path(project_dir), stage)
            value = (checkpoint or {}).get("artifacts", {}).get(name)
            if isinstance(value, dict):
                return _canonical_json_digest(value)
    return None


def _canonical_document_artifact(project_dir: Path, doc_id: str, manifest: dict) -> Optional[dict]:
    stage = _document_stage(doc_id, manifest)
    if not stage:
        return None
    checkpoint = _load_checkpoint_file(Path(project_dir), stage)
    tokens = {_normalized_token(doc_id), _normalized_token(manifest.get("kind"))}
    names = list(STAGE_ARTIFACTS.get(stage, []))
    exact_names = [name for name in names if _normalized_token(name) in tokens]
    alias_names = [name for name in names if name not in exact_names and any(
        DOCUMENT_STAGE_ALIASES.get(token) == stage and _normalized_token(name) == token
        for token in tokens
    )]
    names = exact_names + alias_names + [name for name in names if name not in exact_names + alias_names]
    for name in names:
        path = Path(project_dir) / "artifacts" / f"{name}.json"
        artifact = _load_json_limited(path, MAX_ARTIFACT_PREVIEW_BYTES)
        if not isinstance(artifact, dict):
            artifact = ((checkpoint or {}).get("artifacts") or {}).get(name)
        if isinstance(artifact, dict):
            return {
                "name": name,
                "artifact": artifact,
                "sha256": _canonical_json_digest(artifact),
                "file_sha256": _file_sha256(path) if path.is_file() else None,
            }
    return None


def _document_stage(doc_id: str, manifest: dict) -> Optional[str]:
    tokens = {_normalized_token(doc_id), _normalized_token(manifest.get("kind"))}
    for token in tuple(tokens):
        stage = DOCUMENT_STAGE_ALIASES.get(token)
        if stage:
            return stage
    for stage, names in STAGE_ARTIFACTS.items():
        if tokens.intersection({_normalized_token(stage), *(_normalized_token(name) for name in names)}):
            return stage
    return None


def _checkpoint_artifact_digest(project_dir: Path, stage: str, checkpoint: Optional[dict]) -> Optional[str]:
    if not isinstance(checkpoint, dict):
        return None
    for name in STAGE_ARTIFACTS.get(stage, []):
        path = Path(project_dir) / "artifacts" / f"{name}.json"
        if path.is_file():
            artifact = _load_json_limited(path, MAX_ARTIFACT_PREVIEW_BYTES)
            if isinstance(artifact, dict):
                return _canonical_json_digest(artifact)
        value = (checkpoint.get("artifacts") or {}).get(name)
        if isinstance(value, dict):
            return _canonical_json_digest(value)
    return None


def _invalidate_downstream_checkpoints(project_dir: Path, stage: str, pipeline_type: str, cause: dict) -> list[str]:
    from lib.checkpoint import CheckpointValidationError, invalidate_checkpoint
    from lib.pipeline_loader import get_stage_order, load_pipeline_readonly

    order = get_stage_order(load_pipeline_readonly(pipeline_type))
    invalidated: list[str] = []
    for downstream in order[order.index(stage) + 1:]:
        path = Path(project_dir) / f"checkpoint_{downstream}.json"
        checkpoint = _load_json_limited(path, MAX_CHECKPOINT_BYTES)
        if not isinstance(checkpoint, dict) or checkpoint.get("status") != "completed":
            continue
        try:
            invalidate_checkpoint(
                Path(project_dir).parent, Path(project_dir).name, downstream,
                reason="upstream canonical revision changed", cause=cause,
            )
        except (CheckpointValidationError, OSError, ValueError) as exc:
            raise StudioError(409, f"could not invalidate downstream stage {downstream}: {exc}") from exc
        invalidated.append(downstream)
    return invalidated


def apply_document_artifact(project_dir: Path, doc_id: str, payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    artifact = payload.get("artifact")
    if not isinstance(artifact, dict):
        raise StudioError(422, "artifact must be the explicit structured JSON object to apply")
    project_dir = Path(project_dir)
    simple = _simple_project(project_dir)
    if simple and _normalized_token(doc_id) != "script":
        raise StudioError(409, "only canonical Script can be revised in simple projects")
    with _LOCK:
        if simple and _read_doc_manifest(project_dir, "script") is None:
            descriptor = next((item for item in _canonical_document_descriptors(project_dir) if item["doc_id"] == "script"), None)
            if descriptor is None:
                raise StudioError(404, "unknown document: script")
            save_document(project_dir, "script", {
                "content": _canonical_document_source("script", descriptor["artifact"]),
                "title": _first_text(descriptor["artifact"].get("title"), "Source Script"),
                "kind": "script", "artifact": descriptor["artifact"],
                "note": "canonical Script opened for Narration Studio revision",
            }, _system_rederivation=True, _allow_simple_script=True)
        manifest = _read_doc_manifest(project_dir, doc_id)
        if manifest is None:
            raise StudioError(404, f"unknown document: {doc_id}")
        stage = _document_stage(doc_id, manifest)
        if not stage:
            raise StudioError(409, "document is not bound to a canonical pipeline stage")
        checkpoint = _load_checkpoint_file(project_dir, stage)
        pipeline_type = (checkpoint or {}).get("pipeline_type") or _project_pipeline_type(project_dir, _load_stage_checkpoints(project_dir))
        if pipeline_type not in {"openmontage-studio", "openmontage-simple"}:
            raise StudioError(409, "canonical apply is unavailable for this pipeline")
        if simple and (stage != "script" or pipeline_type != "openmontage-simple"):
            raise StudioError(409, "only canonical Script can be revised in simple projects")
        versions = [v for v in (manifest.get("versions") or []) if isinstance(v, dict)]
        latest_version = max([int(v.get("version") or 0) for v in versions] or [0])
        latest = next((v for v in versions if v.get("version") == latest_version), None)
        if payload.get("expected_version") != latest_version or not latest or payload.get("expected_sha256") != latest.get("sha256"):
            raise StudioError(409, "document changed since it was loaded; reload before canonical apply")
        candidate_path = _doc_dir(project_dir, doc_id) / str(
            latest.get("candidate_file") or f"v{latest_version:03d}.json"
        )
        saved_candidate = _load_json_limited(candidate_path, MAX_ARTIFACT_PREVIEW_BYTES)
        if isinstance(saved_candidate, dict):
            candidate_digest = _canonical_json_digest(saved_candidate)
            if payload.get("expected_candidate_digest") != candidate_digest:
                raise StudioError(409, "structured JSON candidate changed since review; reload the saved candidate before apply")
        elif payload.get("expected_candidate_digest") is not None:
            raise StudioError(409, "document version has no structured JSON candidate; save one before apply")
        current_digest = _checkpoint_artifact_digest(project_dir, stage, checkpoint)
        first_revision = not current_digest and (checkpoint or {}).get("status") in {None, "failed", "pending", "in_progress"}
        if first_revision:
            if payload.get("expected_artifact_digest") is not None:
                raise StudioError(409, "this stage has no canonical artifact; submit expected_artifact_digest null for the first explicit apply")
        elif not current_digest or payload.get("expected_artifact_digest") != current_digest:
            raise StudioError(409, "canonical artifact changed since it was loaded; reload before apply")
        from schemas.artifacts import ARTIFACT_NAMES, validate_artifact
        canonical_document = _canonical_document_artifact(project_dir, doc_id, manifest)
        name = canonical_document["name"] if canonical_document else next(
            (item for item in STAGE_ARTIFACTS.get(stage) or [] if item in ARTIFACT_NAMES), None,
        )
        if not name:
            raise StudioError(409, f"stage {stage} has no registered canonical artifact")
        if stage == "proposal":
            previous = ((checkpoint or {}).get("artifacts") or {}).get("proposal_packet") or saved_candidate or {}
            previous_plan = previous.get("production_plan") if isinstance(previous, dict) else {}
            current_plan = artifact.get("production_plan") if isinstance(artifact.get("production_plan"), dict) else {}
            previous_runtime = previous_plan.get("render_runtime")
            submitted_runtime = current_plan.get("render_runtime")
            if not previous_runtime and not submitted_runtime:
                raise StudioError(422, "Choose a renderer in the production plan before applying the proposal.")

        try:
            validate_artifact(name, artifact)
        except Exception as exc:
            raise StudioError(422, f"The {name.replace('_', ' ')} is invalid: {validation_error_detail(exc)}") from exc
        updated_artifacts = dict((checkpoint or {}).get("artifacts") or {})
        updated_artifacts[name] = artifact
        metadata = dict((checkpoint or {}).get("metadata") or {})
        gated = _manifest_stage_gated(pipeline_type, stage)
        metadata["stale"] = gated
        metadata["stale_reason"] = "canonical revision applied; human re-approval required" if gated else "canonical revision applied; dependent work invalidated"
        metadata.pop("stale_cause", None)
        metadata["canonical_applied_via"] = "backlot-studio"
        metadata["studio_documents"] = [doc_id]
        metadata["canonical_artifact_digest"] = _canonical_json_digest(artifact)
        cause = {
            "stage": stage, "doc_id": doc_id,
            "document_version": latest_version,
            "artifact_digest": _canonical_json_digest(artifact),
            "applied_at": _now_iso(),
        }
        invalidated = _invalidate_downstream_checkpoints(project_dir, stage, pipeline_type, cause)
        from lib.checkpoint import CheckpointValidationError, revise_completed_ungated_checkpoint, write_checkpoint
        try:
            if simple:
                path = write_checkpoint(
                    project_dir.parent, project_dir.name, stage, "completed",
                    updated_artifacts, pipeline_type=pipeline_type,
                    style_playbook=(checkpoint or {}).get("style_playbook"),
                    checkpoint_policy=(checkpoint or {}).get("checkpoint_policy") or "guided",
                    human_approval_required=False, human_approved=False,
                    review=(checkpoint or {}).get("review"), cost_snapshot=(checkpoint or {}).get("cost_snapshot"),
                    error=None, metadata=metadata,
                )
            elif not gated and isinstance(checkpoint, dict):
                path = revise_completed_ungated_checkpoint(
                    project_dir.parent, project_dir.name, stage, updated_artifacts,
                    pipeline_type=pipeline_type, metadata=metadata,
                )
            else:
                path = write_checkpoint(
                    project_dir.parent, project_dir.name, stage,
                    "awaiting_human" if gated else "completed",
                    updated_artifacts, pipeline_type=pipeline_type,
                    style_playbook=(checkpoint or {}).get("style_playbook"),
                    checkpoint_policy=(checkpoint or {}).get("checkpoint_policy") or "guided",
                    human_approval_required=gated, human_approved=False,
                    review=(checkpoint or {}).get("review"),
                    cost_snapshot=(checkpoint or {}).get("cost_snapshot"),
                    error=None,
                    metadata=metadata,
                )
        except (CheckpointValidationError, OSError, ValueError) as exc:
            raise StudioError(409, str(exc)) from exc
        _atomic_write_json(project_dir / "artifacts" / f"{name}.json", artifact)
        projection = _artifact_markdown(name, artifact) or latest.get("file", "")
        if not projection:
            projection = f"# {doc_id}\n"
        saved = save_document(project_dir, doc_id, {
            "content": projection,
            "title": manifest.get("title"),
            "kind": manifest.get("kind"),
            "note": _clean_text(payload.get("note"), "note", 500) or "explicit canonical apply",
            "artifact": artifact,
            "expected_version": latest_version,
            "expected_sha256": latest.get("sha256"),
        }, _system_rederivation=True, _allow_simple_script=simple)
        applied_checkpoint = _load_checkpoint_file(project_dir, stage)
        _append_projection_invalidation(project_dir, {
            "kind": "canonical_artifact_applied", "project_id": Path(project_dir).name,
            "stage": stage, "doc_id": doc_id, "document_version": saved["version"],
            "checkpoint_timestamp": (applied_checkpoint or {}).get("timestamp"),
            "artifact_digest": _canonical_json_digest(artifact), "recorded_at": _now_iso(),
        })
        return {
            "document": saved,
            "artifact": {"name": name, "sha256": _canonical_json_digest(artifact)},
            "checkpoint": applied_checkpoint,
            "review_fingerprint": checkpoint_fingerprint(applied_checkpoint, project_dir),
            "invalidated_stages": invalidated,
        }


def save_document(project_dir: Path, doc_id: str, payload: dict, *, _system_rederivation: bool = False, _allow_simple_script: bool = False) -> dict:
    if _simple_project(project_dir) and not (_allow_simple_script and _system_rederivation and _normalized_token(doc_id) == "script"):
        raise StudioError(409, "simple project documents are read-only canonical projections; revise Script through structured apply or Narration Studio")
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    content = payload.get("content")
    if not isinstance(content, str):
        raise StudioError(422, "content must be text")
    raw = content.encode("utf-8")
    if len(raw) > MAX_DOC_BYTES:
        raise StudioError(413, f"document exceeds {MAX_DOC_BYTES} bytes")
    title = _clean_text(payload.get("title"), "title", 200)
    kind = _clean_text(payload.get("kind"), "kind", 40) or "doc"
    note = _clean_text(payload.get("note"), "note", 500)
    supplied_artifact = payload.get("artifact")
    if supplied_artifact is not None and not isinstance(supplied_artifact, dict):
        raise StudioError(422, "artifact must be a JSON object when supplied")

    with _LOCK:
        manifest = _read_doc_manifest(project_dir, doc_id)
        stage = _document_stage(doc_id, manifest or {}) or _document_stage(doc_id, {"kind": kind})
        doc_dir = _doc_dir(project_dir, doc_id)
        if manifest is None:
            if "expected_version" in payload or "expected_sha256" in payload:
                raise StudioError(409, "document changed or was created elsewhere; reload before saving")
            manifest = {
                "version": "1.0",
                "doc_id": doc_id,
                "title": title or doc_id.replace("-", " ").title(),
                "kind": kind,
                "created_at": _now_iso(),
                "versions": [],
            }
        versions = [v for v in (manifest.get("versions") or []) if isinstance(v, dict)]
        latest = max([int(v.get("version") or 0) for v in versions] or [0])
        latest_entry = next((v for v in versions if v.get("version") == latest), None)
        if "expected_version" in payload or "expected_sha256" in payload:
            expected_version = payload.get("expected_version")
            expected_sha256 = payload.get("expected_sha256")
            if (
                not isinstance(expected_version, int)
                or isinstance(expected_version, bool)
                or expected_version != latest
                or not isinstance(expected_sha256, str)
                or not latest_entry
                or expected_sha256 != latest_entry.get("sha256")
            ):
                raise StudioError(409, "document changed since it was loaded; reload and reapply your edits")
        next_version = latest + 1
        filename = f"v{next_version:03d}.md"
        artifact_digest = _document_artifact_digest(project_dir, doc_id, manifest)
        supplied_digest = _canonical_json_digest(supplied_artifact) if isinstance(supplied_artifact, dict) else None
        if not isinstance(supplied_artifact, dict) and latest_entry and latest_entry.get("candidate_file"):
            previous_candidate = _load_json_limited(
                doc_dir / str(latest_entry["candidate_file"]), MAX_ARTIFACT_PREVIEW_BYTES
            )
            if isinstance(previous_candidate, dict):
                supplied_artifact = previous_candidate
                supplied_digest = _canonical_json_digest(previous_candidate)
        canonical_document = _canonical_document_artifact(project_dir, doc_id, manifest) if stage else None
        artifact_name = canonical_document["name"] if canonical_document else None
        derived_projection = (
            _artifact_markdown(artifact_name, supplied_artifact)
            if artifact_name and isinstance(supplied_artifact, dict) else ""
        )
        projection_status = (
            "synchronized"
            if supplied_digest
            and artifact_digest == supplied_digest
            and derived_projection
            and content.strip() == derived_projection.strip()
            else "draft"
        )
        entry = {
            "version": next_version,
            "file": filename,
            "created_at": _now_iso(),
            "sha256": _sha256(raw),
            "bytes": len(raw),
            "note": note,
            "projection_status": projection_status,
            "artifact_digest": artifact_digest,
            "candidate_artifact_digest": supplied_digest,
        }
        if isinstance(supplied_artifact, dict):
            entry["candidate_file"] = f"v{next_version:03d}.json"
            _atomic_write_json(doc_dir / entry["candidate_file"], supplied_artifact)
        _atomic_write_bytes(doc_dir / filename, raw)
        versions.append(entry)
        if title:
            manifest["title"] = title
        manifest["kind"] = kind or manifest.get("kind") or "doc"
        manifest["latest_version"] = next_version
        manifest["updated_at"] = entry["created_at"]
        manifest["versions"] = versions[-200:]
        _atomic_write_json(doc_dir / "manifest.json", manifest)
        if stage and projection_status == "draft" and not _system_rederivation:
            checkpoint = _load_checkpoint_file(project_dir, stage)
            if isinstance(checkpoint, dict):
                _append_projection_invalidation(project_dir, {
                    "kind": "projection_draft_saved",
                    "project_id": Path(project_dir).name,
                    "stage": stage,
                    "doc_id": doc_id,
                    "document_version": next_version,
                    "document_sha256": entry["sha256"],
                    "artifact_digest": artifact_digest,
                    "checkpoint_timestamp": checkpoint.get("timestamp"),
                    "recorded_at": entry["created_at"],
                })
    return get_document(project_dir, doc_id)


# ---------------------------------------------------------------------------
# Channel profile
# ---------------------------------------------------------------------------

def _clean_channel_fields(payload: dict) -> dict:
    return {
        "name": _clean_text(payload.get("name"), "name", 120),
        "handle": _clean_text(payload.get("handle"), "handle", 120),
        "platform": _clean_text(payload.get("platform"), "platform", 60),
        "audience": _clean_text(payload.get("audience"), "audience", 400),
        "tone": _clean_text(payload.get("tone"), "tone", 200),
        "niche": _clean_text(payload.get("niche"), "niche", 200),
        "languages": _clean_string_list(payload.get("languages"), "languages", max_items=12, max_len=40),
        "cadence": _clean_text(payload.get("cadence"), "cadence", 80),
        "notes": _clean_text(payload.get("notes"), "notes", 2000),
    }


def get_channel_profile(project_dir: Path) -> dict:
    data = _load_json(studio_root(project_dir) / CHANNEL_FILENAME)
    if not isinstance(data, dict):
        data = {}
    source = data.get("library_source")
    return {
        "name": data.get("name") or "",
        "handle": data.get("handle") or "",
        "platform": data.get("platform") or "",
        "audience": data.get("audience") or "",
        "tone": data.get("tone") or "",
        "niche": data.get("niche") or "",
        "languages": data.get("languages") or [],
        "cadence": data.get("cadence") or "",
        "notes": data.get("notes") or "",
        "updated_at": data.get("updated_at"),
        "library_source": _sanitize_library_source(source),
    }


def _write_channel_snapshot(project_dir: Path, profile: dict) -> None:
    encoded = json.dumps(profile).encode("utf-8")
    if len(encoded) > MAX_CHANNEL_BYTES:
        raise StudioError(413, "channel profile too large")
    with _LOCK:
        _atomic_write_json(studio_root(project_dir) / CHANNEL_FILENAME, profile)


def save_channel_profile(project_dir: Path, payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    fields = _clean_channel_fields(payload)
    with _LOCK:
        profile = {"version": "1.0", **fields, "updated_at": _now_iso()}
        # Copy provenance is history, not a live link: the record keeps naming
        # the reusable origin and is flagged edited once its values differ from
        # the copied snapshot. Library edits never rewrite this project file.
        existing = _load_json(studio_root(project_dir) / CHANNEL_FILENAME)
        source = (existing or {}).get("library_source") if isinstance(existing, dict) else None
        if isinstance(source, dict):
            profile["library_source"] = source
        _record_snapshot_edit(profile, fields)
        _write_channel_snapshot(project_dir, profile)
    return get_channel_profile(project_dir)


# ---------------------------------------------------------------------------
# Competitors + snapshots
# ---------------------------------------------------------------------------

def _load_competitors(project_dir: Path) -> dict:

    data = _load_json(studio_root(project_dir) / COMPETITORS_FILENAME)
    if not isinstance(data, dict) or not isinstance(data.get("competitors"), list):
        data = {"version": "1.0", "competitors": []}
    data["competitors"] = [c for c in data["competitors"] if isinstance(c, dict) and c.get("id")]
    return data


def list_competitors(project_dir: Path) -> list[dict]:
    competitors = _load_competitors(project_dir)["competitors"]
    return sorted(
        (_public_competitor(item) for item in competitors),
        key=lambda c: str(c.get("name") or c.get("id") or "").lower(),
    )



def _clean_metrics(value: Any) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise StudioError(422, "metrics must be an object")
    clean: dict[str, Any] = {}
    for key, item in list(value.items())[:20]:
        name = _clean_text(key, "metric name", 40)
        if not name:
            continue
        if isinstance(item, bool) or item is None:
            if isinstance(item, bool):
                clean[name] = item
            continue
        number = _as_number(item)
        if number is not None:
            clean[name] = number
    return clean


def save_competitor(project_dir: Path, payload: dict, competitor_id: Optional[str] = None) -> dict:
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    with _LOCK:
        data = _load_competitors(project_dir)
        competitors = data["competitors"]
        target = None
        if competitor_id:
            target = next((c for c in competitors if c.get("id") == competitor_id), None)
            if target is None:
                raise StudioError(404, f"unknown competitor: {competitor_id}")
        name = _clean_text(payload.get("name"), "name", 120)
        if target is None:
            name = name or "Untitled competitor"
            base = _slug(name, "competitor")
            existing = {c.get("id") for c in competitors}
            new_id, suffix = base, 2
            while new_id in existing:
                new_id = f"{base}-{suffix}"
                suffix += 1
            target = {"id": new_id, "created_at": _now_iso(), "snapshots": []}
            competitors.append(target)
        target["name"] = name or target.get("name") or target["id"]
        target["url"] = _clean_text(payload.get("url"), "url", 500)
        target["notes"] = _clean_text(payload.get("notes"), "notes", 2000)
        target["tags"] = _clean_string_list(payload.get("tags"), "tags", max_items=20, max_len=60)
        target["updated_at"] = _now_iso()
        _record_competitor_snapshot_edit(target)
        data["competitors"] = competitors
        encoded = json.dumps(data).encode("utf-8")
        if len(encoded) > MAX_COMPETITOR_BYTES:
            raise StudioError(413, "competitor file too large")
        _atomic_write_json(studio_root(project_dir) / COMPETITORS_FILENAME, data)
    return _public_competitor(target)


def add_competitor_snapshot(project_dir: Path, competitor_id: str, payload: dict) -> dict:

    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    with _LOCK:
        data = _load_competitors(project_dir)
        target = next((c for c in data["competitors"] if c.get("id") == competitor_id), None)
        if target is None:
            raise StudioError(404, f"unknown competitor: {competitor_id}")
        snapshot = {
            "id": f"snap-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}",
            "taken_at": _clean_text(payload.get("taken_at"), "taken_at", 40) or _now_iso(),
            "source": _clean_text(payload.get("source"), "source", 200),
            "notes": _clean_text(payload.get("notes"), "notes", 2000),
            "metrics": _clean_metrics(payload.get("metrics")),
        }
        snapshots = target.get("snapshots") if isinstance(target.get("snapshots"), list) else []
        snapshots.append(snapshot)
        target["snapshots"] = snapshots[-50:]
        data["competitors"] = [c for c in data["competitors"]]
        encoded = json.dumps(data).encode("utf-8")
        if len(encoded) > MAX_COMPETITOR_BYTES:
            raise StudioError(413, "competitor file too large")
        _atomic_write_json(studio_root(project_dir) / COMPETITORS_FILENAME, data)
    return snapshot


def delete_competitor(project_dir: Path, competitor_id: str) -> list[dict]:
    with _LOCK:
        data = _load_competitors(project_dir)
        before = len(data["competitors"])
        data["competitors"] = [c for c in data["competitors"] if c.get("id") != competitor_id]
        if len(data["competitors"]) == before:
            raise StudioError(404, f"unknown competitor: {competitor_id}")
        _atomic_write_json(studio_root(project_dir) / COMPETITORS_FILENAME, data)
    return list_competitors(project_dir)


# ---------------------------------------------------------------------------
# Reusable profile library (OpenMontage-wide, outside every project)
#
# Live at .backlot/studio/ beside Backlot's .backlot/thumbs cache. Channel and
# competitor records here are the reusable source; copying one into a project
# writes a standalone project snapshot with library_source provenance. The
# project file is never read from the library afterwards, so editing a library
# profile cannot silently change a film that already copied it.
# ---------------------------------------------------------------------------

_LIBRARY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def library_root() -> Path:
    return Path(REPO_ROOT) / ".backlot" / LIBRARY_DIRNAME


def _require_library_id(value: str, field: str = "profile id") -> str:
    if not isinstance(value, str) or not _LIBRARY_ID_RE.match(value):
        raise StudioError(400, f"invalid {field}")
    return value


def _unique_library_id(base: str, existing: set[str]) -> str:
    """Pick a kebab id that keeps its suffix after the 64-char cut."""
    if base not in existing:
        return base
    stem = base[:56]
    suffix = 2
    while f"{stem}-{suffix}" in existing:
        suffix += 1
    return f"{stem}-{suffix}"


def _library_digest(payload: dict) -> str:
    material = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return _sha256(material.encode("utf-8"))


def _record_snapshot_edit(record: dict, fields: dict) -> None:
    """Keep copied-snapshot provenance honest after a project-local edit.

    Provenance is history, not a live link. When the saved values stop matching
    the values that were copied, the snapshot is marked ``edited`` so the UI
    never presents changed project data as an untouched library copy.
    """
    source = record.get("library_source")
    if not isinstance(source, dict):
        return
    copied_digest = source.get("sha256")
    if copied_digest and copied_digest != _library_digest(fields):
        source["edited"] = True


def _competitor_profile_fields(record: dict) -> dict:
    return {
        "name": record.get("name") or "",
        "url": record.get("url") or "",
        "tags": record.get("tags") if isinstance(record.get("tags"), list) else [],
        "notes": record.get("notes") or "",
    }


def _record_competitor_snapshot_edit(record: dict) -> None:
    _record_snapshot_edit(record, _competitor_profile_fields(record))


def _sanitize_metric_value(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return None


def _sanitize_snapshot_item(raw: Any) -> Optional[dict]:
    """Resilient read-side snapshot shape (never raises on hand-edited JSON)."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    snapshot_id = raw.get("id")
    if isinstance(snapshot_id, str) and _ID_RE.match(snapshot_id):
        out["id"] = snapshot_id
    taken_at = raw.get("taken_at")
    out["taken_at"] = taken_at[:40] if isinstance(taken_at, str) else ""
    for key in ("source", "notes"):
        item = raw.get(key)
        out[key] = item[:2000] if isinstance(item, str) else ""
    metrics = raw.get("metrics")
    if isinstance(metrics, dict):
        clean: dict[str, Any] = {}
        for key, value in list(metrics.items())[:20]:
            if not isinstance(key, str) or not key.strip():
                continue
            name = key.strip()[:40]
            if not name:
                continue
            number = _sanitize_metric_value(value)
            if number is not None:
                clean[name] = number
        out["metrics"] = clean
    else:
        out["metrics"] = {}
    return out


def _sanitize_snapshots(raw: Any) -> list[dict]:
    if not isinstance(raw, list):
        return []
    items = [item for item in (_sanitize_snapshot_item(entry) for entry in raw) if item]
    return items[-50:]


def _public_competitor(record: dict) -> dict:
    payload = dict(record)
    payload["snapshots"] = _sanitize_snapshots(record.get("snapshots"))
    payload["library_source"] = _sanitize_library_source(record.get("library_source"))
    return payload


def _load_library_channels() -> dict:
    data = _load_json_limited(library_root() / LIBRARY_CHANNELS_FILENAME, MAX_LIBRARY_CHANNEL_BYTES)
    if not isinstance(data, dict) or not isinstance(data.get("channels"), list):
        data = {"version": "1.0", "channels": []}
    data["channels"] = [
        entry for entry in data["channels"]
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    ]
    return data


def _public_library_channel(entry: dict) -> dict:
    fields = {
        "id": entry.get("id"),
        "name": entry.get("name") or "",
        "handle": entry.get("handle") or "",
        "platform": entry.get("platform") or "",
        "audience": entry.get("audience") or "",
        "tone": entry.get("tone") or "",
        "niche": entry.get("niche") or "",
        "languages": entry.get("languages") if isinstance(entry.get("languages"), list) else [],
        "cadence": entry.get("cadence") or "",
        "notes": entry.get("notes") or "",
        "created_at": entry.get("created_at"),
        "updated_at": entry.get("updated_at"),
    }
    return fields


def list_library_channels() -> list[dict]:
    channels = [_public_library_channel(entry) for entry in _load_library_channels()["channels"]]
    return sorted(channels, key=lambda c: str(c.get("name") or c.get("id") or "").lower())


def get_library_channel(channel_id: str) -> dict:
    channel_id = _require_library_id(channel_id, "channel id")
    entry = next(
        (item for item in _load_library_channels()["channels"] if item.get("id") == channel_id),
        None,
    )
    if entry is None:
        raise StudioError(404, f"unknown reusable channel profile: {channel_id}")
    return _public_library_channel(entry)


def save_library_channel(payload: dict, channel_id: Optional[str] = None) -> dict:
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    fields = _clean_channel_fields(payload)
    if not fields["name"]:
        raise StudioError(422, "name is required for a reusable channel profile")
    with _LOCK:
        data = _load_library_channels()
        channels = data["channels"]
        existing = {item.get("id") for item in channels}
        if channel_id:
            channel_id = _require_library_id(channel_id, "channel id")
            target = next((item for item in channels if item.get("id") == channel_id), None)
            if target is None:
                # PUT is strict: an update to a missing id must not create a
                # record at an address the caller did not see in the list.
                raise StudioError(404, f"unknown reusable channel profile: {channel_id}")
        else:
            base = _slug(payload.get("id") or fields["name"], "channel")
            channel_id = _unique_library_id(base, existing)
            target = {"id": channel_id, "created_at": _now_iso()}
            channels.append(target)
        if len(channels) > MAX_LIBRARY_CHANNELS:
            raise StudioError(409, "reusable channel profile limit reached")
        target.update(fields)
        target["updated_at"] = _now_iso()
        data["channels"] = channels
        encoded = json.dumps(data).encode("utf-8")
        if len(encoded) > MAX_LIBRARY_CHANNEL_BYTES:
            raise StudioError(413, "reusable channel library is too large")
        _atomic_write_json(library_root() / LIBRARY_CHANNELS_FILENAME, data)
    return get_library_channel(channel_id)


def copy_channel_from_library(project_dir: Path, channel_id: str) -> dict:
    library = get_library_channel(channel_id)
    fields = {
        key: library[key]
        for key in ("name", "handle", "platform", "audience", "tone", "niche", "languages", "cadence", "notes")
    }
    profile = {
        "version": "1.0",
        **fields,
        "updated_at": _now_iso(),
        "library_source": {
            "kind": "channel",
            "id": library["id"],
            "updated_at": library.get("updated_at"),
            "copied_at": _now_iso(),
            "sha256": _library_digest(fields),
        },
    }
    _write_channel_snapshot(project_dir, profile)
    return get_channel_profile(project_dir)


def _load_library_competitors() -> dict:
    data = _load_json_limited(library_root() / LIBRARY_COMPETITORS_FILENAME, MAX_LIBRARY_COMPETITOR_BYTES)
    if not isinstance(data, dict) or not isinstance(data.get("competitors"), list):
        data = {"version": "1.0", "competitors": []}
    data["competitors"] = [
        entry for entry in data["competitors"]
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    ]
    return data


def _public_library_competitor(entry: dict) -> dict:
    return {
        "id": entry.get("id"),
        "name": entry.get("name") or "",
        "url": entry.get("url") or "",
        "tags": entry.get("tags") if isinstance(entry.get("tags"), list) else [],
        "notes": entry.get("notes") or "",
        "snapshots": _sanitize_snapshots(entry.get("snapshots")),
        "created_at": entry.get("created_at"),
        "updated_at": entry.get("updated_at"),
    }


def list_library_competitors() -> list[dict]:
    competitors = [
        _public_library_competitor(entry)
        for entry in _load_library_competitors()["competitors"]
    ]
    return sorted(competitors, key=lambda c: str(c.get("name") or c.get("id") or "").lower())


def get_library_competitor(competitor_id: str) -> dict:
    competitor_id = _require_library_id(competitor_id, "competitor id")
    entry = next(
        (item for item in _load_library_competitors()["competitors"] if item.get("id") == competitor_id),
        None,
    )
    if entry is None:
        raise StudioError(404, f"unknown reusable competitor profile: {competitor_id}")
    return _public_library_competitor(entry)


def _clean_snapshot_entries(value: Any) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise StudioError(422, "snapshots must be a list")
    cleaned: list[dict] = []
    used: set[str] = set()
    for position, raw in enumerate(value[-MAX_LIBRARY_SNAPSHOTS:]):
        if not isinstance(raw, dict):
            continue
        raw_id = raw.get("id")
        snapshot_id = (
            raw_id if isinstance(raw_id, str) and _ID_RE.match(raw_id) and raw_id not in used
            else f"snap-{position + 1:03d}"
        )
        used.add(snapshot_id)
        cleaned.append({
            "id": snapshot_id,
            "taken_at": _clean_text(raw.get("taken_at"), "taken_at", 40) or _now_iso(),
            "source": _clean_text(raw.get("source"), "source", 200),
            "notes": _clean_text(raw.get("notes"), "notes", 2000),
            "metrics": _clean_metrics(raw.get("metrics")),
        })
    return cleaned


def _clean_library_competitor_fields(payload: dict) -> dict:
    return {
        "name": _clean_text(payload.get("name"), "name", 120),
        "url": _clean_text(payload.get("url"), "url", 500),
        "tags": _clean_string_list(payload.get("tags"), "tags", max_items=20, max_len=60),
        "notes": _clean_text(payload.get("notes"), "notes", 2000),
        "snapshots": _clean_snapshot_entries(payload.get("snapshots")),
    }


def save_library_competitor(payload: dict, competitor_id: Optional[str] = None) -> dict:
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    fields = _clean_library_competitor_fields(payload)
    if not fields["name"]:
        raise StudioError(422, "name is required for a reusable competitor profile")
    with _LOCK:
        data = _load_library_competitors()
        competitors = data["competitors"]
        existing = {item.get("id") for item in competitors}
        if competitor_id:
            competitor_id = _require_library_id(competitor_id, "competitor id")
            target = next((item for item in competitors if item.get("id") == competitor_id), None)
            if target is None:
                # PUT is strict: no create at an address the caller never listed.
                raise StudioError(404, f"unknown reusable competitor profile: {competitor_id}")
        else:
            base = _slug(payload.get("id") or fields["name"], "competitor")
            competitor_id = _unique_library_id(base, existing)
            target = {"id": competitor_id, "created_at": _now_iso()}
            competitors.append(target)
        if len(competitors) > MAX_LIBRARY_COMPETITORS:
            raise StudioError(409, "reusable competitor profile limit reached")
        target.update(fields)
        target["updated_at"] = _now_iso()
        data["competitors"] = competitors
        encoded = json.dumps(data).encode("utf-8")
        if len(encoded) > MAX_LIBRARY_COMPETITOR_BYTES:
            raise StudioError(413, "reusable competitor library is too large")
        _atomic_write_json(library_root() / LIBRARY_COMPETITORS_FILENAME, data)
    return get_library_competitor(competitor_id)


def copy_competitor_from_library(project_dir: Path, competitor_id: str) -> dict:
    library = get_library_competitor(competitor_id)
    profile_fields = {
        "name": library["name"],
        "url": library["url"],
        "tags": library["tags"],
        "notes": library["notes"],
    }
    source = {
        "kind": "competitor",
        "id": library["id"],
        "updated_at": library.get("updated_at"),
        "copied_at": _now_iso(),
        # Digest covers copied profile fields, not later per-project snapshots.
        "sha256": _library_digest(profile_fields),
    }
    with _LOCK:
        data = _load_competitors(project_dir)
        target = next((c for c in data["competitors"] if c.get("id") == library["id"]), None)
        if target is not None and not isinstance(target.get("library_source"), dict):
            raise StudioError(
                409,
                f"project competitor '{library['id']}' already exists from a project-local edit; "
                "rename or delete it before copying the reusable profile",
            )
        if target is None:
            target = {"id": library["id"], "created_at": _now_iso(), "snapshots": []}
            # The first copy carries the reusable baseline observations.
            target["snapshots"] = json.loads(json.dumps(library["snapshots"]))
            data["competitors"].append(target)
        # Re-copy refreshes profile fields only: metric snapshots recorded in
        # this film are project observations and must survive a re-copy.
        target.update(profile_fields)
        target["library_source"] = source
        target["updated_at"] = _now_iso()
        encoded = json.dumps(data).encode("utf-8")
        if len(encoded) > MAX_COMPETITOR_BYTES:
            raise StudioError(413, "competitor file too large")
        _atomic_write_json(studio_root(project_dir) / COMPETITORS_FILENAME, data)
    return _public_competitor(target)


# ---------------------------------------------------------------------------
# Narration takes (local mic captures, stored beside the project artifacts)
# ---------------------------------------------------------------------------


def _line_index_path(project_dir: Path, line_id: str) -> Path:
    return _takes_root(project_dir) / line_storage_id(line_id) / "index.json"


def _load_line_index(project_dir: Path, line_id: str) -> dict:
    data = _load_json(_line_index_path(project_dir, line_id))
    if not isinstance(data, dict):
        data = {"version": "1.0", "line_id": line_id, "selected_take_id": None, "takes": []}
    data["takes"] = [t for t in data.get("takes") or [] if isinstance(t, dict) and t.get("take_id")]
    return data


def speech_mismatch(take: dict) -> bool:
    """Flag clearly unrelated ASR, not ordinary spelling or punctuation differences."""
    provenance = take.get("provenance") or {}
    transcript = take.get("transcript") or {}
    if provenance.get("provider") != "ai33" or not transcript:
        return False

    def letters(text):
        return "".join(c for c in unicodedata.normalize("NFC", text).casefold() if c.isalpha())

    expected = letters(provenance.get("generation_text") or "")
    heard = letters(" ".join(item.get("text") or "" for item in transcript.get("segments", [])))
    if not expected:
        return False
    if not heard or (len(expected) >= 3 and set(expected).isdisjoint(heard)):
        return True
    # Names, numbers and very short phrases can have multiple valid spellings.
    if min(len(expected), len(heard)) < 12:
        return False
    fragments = {expected[i:i+3] for i in range(len(expected) - 2)}
    return not any(heard[i:i+3] in fragments for i in range(len(heard) - 2))


def _public_take(index: dict, take: dict, project_dir: Path, line_id: str) -> dict:
    folder = line_storage_id(line_id)
    transcript = take.get("transcript")
    if take.get("take_id") != index.get("selected_take_id") and isinstance(transcript, dict):
        transcript = {
            "language": transcript.get("language", ""),
            "reviewed": transcript.get("reviewed") is True,
            "segment_count": len(transcript.get("segments") or []),
            "available": True,
        }
    return {
        "take_id": take.get("take_id"),
        "media_path": f"{TAKES_DIRNAME}/{folder}/{take.get('file')}",
        "created_at": take.get("created_at"),
        "duration_seconds": take.get("duration_seconds"),
        "mime": take.get("mime"),
        "bytes": take.get("bytes"),
        "sha256": take.get("sha256"),
        "label": take.get("label") or "",
        "language": take.get("language") or "",
        "kind": take.get("kind") or "recorded",
        "provenance": take.get("provenance") or {},
        "file": take.get("file"),
        "selected": take.get("take_id") == index.get("selected_take_id"),
        "transcript": transcript,
        "transcript_error": take.get("transcript_error") or None,
        "speech_mismatch": speech_mismatch(take),
        "needs_transcript_review": transcript is None or (
            isinstance(transcript, dict) and transcript.get("reviewed") is not True
        ),
    }


def _line_takes(index: dict, project_dir: Path, line_id: str) -> list[dict]:
    return [_public_take(index, take, project_dir, line_id) for take in index["takes"]]


def list_line_takes(project_dir: Path, line_id: str) -> dict:
    line_id = _require_line_id(line_id)
    index = _load_line_index(project_dir, line_id)
    state = _narration_artifact_state(project_dir)
    return {
        "line_id": line_id,
        "selected_take_id": index.get("selected_take_id"),
        "takes": _line_takes(index, project_dir, line_id),
        "artifact_digest": state.get("digest") or "",
    }


def save_take(
    project_dir: Path,
    line_id: str,
    data: bytes,
    content_type: str,
    duration_seconds: Optional[float],
    label: str = "",
    language: str = "",
    kind: str = "recorded",
    provenance: Optional[dict] = None,
    take_id: Optional[str] = None,
) -> dict:
    line_id = _require_line_id(line_id)
    if not data:
        raise StudioError(422, "audio body is empty")
    if len(data) > MAX_AUDIO_BYTES:
        raise StudioError(413, f"audio exceeds {MAX_AUDIO_BYTES} bytes")
    mime = (content_type or "").split(";")[0].strip().lower()
    extension = AUDIO_TYPES.get(mime)
    if extension is None:
        raise StudioError(415, f"unsupported audio type: {mime or 'unknown'}")
    duration = _as_number(duration_seconds)
    if duration is not None and (duration < 0 or duration > 3600):
        raise StudioError(422, "duration_seconds is out of range")
    label = _clean_text(label, "label", 120)
    language = _clean_text(language, "language", MAX_LANGUAGE_CHARS)
    if kind not in {"recorded", "imported", "synthetic"}:
        raise StudioError(422, "take kind must be recorded, imported, or synthetic")
    raw_provenance = provenance if isinstance(provenance, dict) else {}
    provenance = {
        str(key)[:64]: str(value)[:MAX_NARRATION_TEXT_CHARS if key == "generation_text" else 500]
        for key, value in raw_provenance.items() if key in {
            "source_tool", "provider", "voice_name", "voice_id", "task_id", "request_id", "decision_id", "narration_digest",
            "generation_text", "generation_text_sha256", "consent_output_path",
        }
    }
    if isinstance(raw_provenance.get("settings"), dict):
        provenance["settings"] = raw_provenance["settings"]
    if isinstance(raw_provenance.get("generation_language"), str):
        provenance["generation_language"] = raw_provenance["generation_language"][:40]

    with _LOCK:
        index = _load_line_index(project_dir, line_id)
        folder = _takes_root(project_dir) / line_storage_id(line_id)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        take_id = _require_id(take_id or f"take-{stamp}", "take id")
        filename = f"{take_id}{extension}"
        if (folder / filename).exists() or any(item.get("take_id") == take_id for item in index["takes"]):
            raise StudioError(409, "take output path already exists; prepare a new generation plan")
        _atomic_write_bytes(folder / filename, data)
        take = {
            "take_id": take_id,
            "file": filename,
            "created_at": _now_iso(),
            "duration_seconds": round(duration, 3) if duration is not None else None,
            "mime": mime,
            "bytes": len(data),
            "sha256": _sha256(data),
            "label": label,
            "language": language,
            "kind": kind,
            "provenance": provenance,
        }
        index["takes"].append(take)
        # Bound per-line disk usage; retakes keep the newest captures.
        while len(index["takes"]) > MAX_TAKES_PER_LINE:
            candidates = [item for item in index["takes"] if item.get("kind") != "synthetic" and not (item.get("provenance") or {}).get("consent_output_path")]
            if not candidates:
                raise StudioError(409, "take retention limit reached; planned synthetic takes are preserved and cannot be cleaned automatically")
            dropped = candidates[0]
            index["takes"].remove(dropped)
            try:
                (folder / str(dropped.get("file") or "")).unlink()
            except OSError:
                pass
            if index.get("selected_take_id") == dropped.get("take_id"):
                index["selected_take_id"] = None
        if index.get("selected_take_id") is None and kind != "synthetic":
            index["selected_take_id"] = take["take_id"]
        index["updated_at"] = _now_iso()
        _atomic_write_json(folder / "index.json", index)
        return {
            "take": _public_take(index, take, project_dir, line_id),
            "line": list_line_takes(project_dir, line_id),
        }


def select_take(project_dir: Path, line_id: str, take_id: str, *, expected_digest: Any = None) -> dict:
    line_id = _require_line_id(line_id)
    take_id = _require_id(take_id, "take id")
    with _LOCK:
        _validate_simple_take_access(project_dir, line_id, take_id, expected_digest)
        index = _load_line_index(project_dir, line_id)
        if not any(t.get("take_id") == take_id for t in index["takes"]):
            raise StudioError(404, f"unknown take: {take_id}")
        index["selected_take_id"] = take_id
        index["updated_at"] = _now_iso()
        _atomic_write_json(_line_index_path(project_dir, line_id), index)
        _reopen_simple_narration_for_take_change(project_dir, "selected narration take changed")
    return list_line_takes(project_dir, line_id)


def delete_take(project_dir: Path, line_id: str, take_id: str, *, expected_digest: Any = None) -> dict:
    line_id = _require_line_id(line_id)
    take_id = _require_id(take_id, "take id")
    with _LOCK:
        _validate_simple_take_access(project_dir, line_id, take_id, expected_digest)
        index = _load_line_index(project_dir, line_id)
        target = next((t for t in index["takes"] if t.get("take_id") == take_id), None)
        if target is None:
            raise StudioError(404, f"unknown take: {take_id}")
        folder = _takes_root(project_dir) / line_storage_id(line_id)
        try:
            (folder / str(target.get("file") or "")).unlink()
        except OSError:
            pass
        index["takes"] = [t for t in index["takes"] if t.get("take_id") != take_id]
        if index.get("selected_take_id") == take_id:
            index["selected_take_id"] = (index["takes"][0] or {}).get("take_id") if index["takes"] else None
        index["updated_at"] = _now_iso()
        _atomic_write_json(_line_index_path(project_dir, line_id), index)
        _reopen_simple_narration_for_take_change(project_dir, "narration take deleted")
    return list_line_takes(project_dir, line_id)


def _validate_simple_take_access(project_dir: Path, line_id: str, take_id: str, expected_digest: Any = None) -> dict:
    project_dir = Path(project_dir)
    pipeline_type = _project_pipeline_type(project_dir, _load_stage_checkpoints(project_dir))
    if pipeline_type not in {"openmontage-simple", "openmontage-studio"}:
        return {}
    if expected_digest is None:
        raise StudioError(422, "expected_digest is required when changing narration takes")
    current = _require_narration_revision(project_dir, expected_digest)
    index = _load_line_index(project_dir, line_id)
    take = next((item for item in index.get("takes") or [] if item.get("take_id") == take_id), None)
    if not isinstance(take, dict):
        raise StudioError(404, f"unknown take: {take_id}")
    if (take.get("provenance") or {}).get("narration_digest") not in {None, "", current["digest"]}:
        raise StudioError(409, "take belongs to a different narration revision")
    if take.get("kind") != "recorded" or (take.get("provenance") or {}).get("provider") != "local_recording":
        return take
    _validate_recorded_take_location(project_dir, line_id)
    folder = _takes_root(project_dir) / line_storage_id(line_id)
    target = (folder / str(take.get("file") or "")).resolve()
    try:
        target.relative_to(folder.resolve())
    except ValueError:
        raise StudioError(409, "take path is invalid") from None
    if target.is_symlink() or not target.is_file() or _file_sha256(target) != take.get("sha256"):
        raise StudioError(409, "recorded take is missing or changed")
    return take


def save_take_transcript_error(project_dir: Path, line_id: str, take_id: str, error: str, *, expected_digest: Any = None) -> dict:
    line_id = _require_line_id(line_id)
    take_id = _require_id(take_id, "take id")
    detail = _clean_text(error, "transcript error", MAX_TRANSCRIPT_ERROR_CHARS, required=True)
    with _LOCK:
        _validate_simple_take_access(project_dir, line_id, take_id, expected_digest)
        index = _load_line_index(project_dir, line_id)
        take = next((item for item in index["takes"] if item.get("take_id") == take_id), None)
        if take is None:
            raise StudioError(404, f"unknown take: {take_id}")
        take["transcript_error"] = detail
        index["updated_at"] = _now_iso()
        _atomic_write_json(_line_index_path(project_dir, line_id), index)
        _reopen_simple_narration_for_take_change(project_dir, "narration transcription failed")
    return list_line_takes(project_dir, line_id)


def save_take_transcript(project_dir: Path, line_id: str, take_id: str, transcript: dict, *, expected_digest: Any = None) -> dict:
    """Attach reviewed ASR evidence to a take without changing narration text."""
    line_id = _require_line_id(line_id)
    take_id = _require_id(take_id, "take id")
    if not isinstance(transcript, dict):
        raise StudioError(422, "transcript must be an object")
    segments = transcript.get("segments")
    if not isinstance(segments, list) or len(segments) > 2000:
        raise StudioError(422, "transcript segments must be a bounded list")
    clean_segments = []
    for item in segments:
        if not isinstance(item, dict):
            raise StudioError(422, "transcript segment must be an object")
        start, end = _as_number(item.get("start")), _as_number(item.get("end"))
        text = _clean_text(item.get("text"), "transcript text", 2000)
        if start is None or end is None or end < start:
            raise StudioError(422, "transcript segment timing is invalid")
        words = item.get("words") or []
        if not isinstance(words, list) or len(words) > 500:
            raise StudioError(422, "transcript words must be a bounded list")
        clean_words = []
        for word in words:
            if not isinstance(word, dict):
                raise StudioError(422, "transcript word must be an object")
            word_start, word_end = _as_number(word.get("start")), _as_number(word.get("end"))
            if word_start is None or word_end is None or word_end < word_start:
                raise StudioError(422, "transcript word timing is invalid")
            clean_words.append({
                "word": _clean_text(word.get("word"), "transcript word", 200),
                "start": round(word_start, 3), "end": round(word_end, 3),
            })
        clean_segments.append({"start": round(start, 3), "end": round(end, 3), "text": text, "words": clean_words})
    result = {
        "language": _clean_text(transcript.get("language") or "", "transcript language", MAX_LANGUAGE_CHARS),
        "segments": clean_segments,
        "duration_seconds": _as_number(transcript.get("duration_seconds")),
        "created_at": _now_iso(),
        "reviewed": False,
    }
    if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > 1024 * 1024:
        raise StudioError(413, "transcript exceeds 1 MiB")
    with _LOCK:
        _validate_simple_take_access(project_dir, line_id, take_id, expected_digest)
        index = _load_line_index(project_dir, line_id)
        take = next((item for item in index["takes"] if item.get("take_id") == take_id), None)
        if take is None:
            raise StudioError(404, f"unknown take: {take_id}")
        take["transcript"] = result
        take.pop("transcript_error", None)
        index["updated_at"] = _now_iso()
        _atomic_write_json(_line_index_path(project_dir, line_id), index)
        _reopen_simple_narration_for_take_change(project_dir, "narration transcript changed")
    return list_line_takes(project_dir, line_id)


def _voice_consent_plan_path(project_dir: Path) -> Path:
    return studio_root(Path(project_dir)) / "narration_consent_plans.json"


def _load_voice_consent_plans(project_dir: Path) -> dict[str, dict]:
    payload = _load_json_limited(_voice_consent_plan_path(project_dir), MAX_CHECKPOINT_BYTES)
    plans = payload.get("plans") if isinstance(payload, dict) else None
    return {key: value for key, value in plans.items() if isinstance(key, str) and isinstance(value, dict)} if isinstance(plans, dict) else {}


def _purge_voice_consent_plans(project_dir: Path, plans: dict[str, dict]) -> dict[str, dict]:
    now = datetime.now(timezone.utc)
    active = {}
    for plan_id, plan in plans.items():
        try:
            expires = datetime.fromisoformat(str(plan.get("expires_at") or ""))
        except ValueError:
            continue
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires > now and not plan.get("consumed_at"):
            active[plan_id] = plan
    if active != plans:
        _atomic_write_json(_voice_consent_plan_path(project_dir), {"version": "1.0", "plans": active})
    return active


def create_voice_consent_plan(project_dir: Path, payload: dict) -> dict:
    project_dir = Path(project_dir)
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    consent = validate_voice_batch_generation(payload)
    voice_id = _clean_text(payload.get("voice_id"), "voice_id", 120, required=True)
    voice_name = _clean_text(payload.get("voice_name"), "voice_name", 120, required=True)
    if not re.fullmatch(r"clone_[A-Za-z0-9_-]{1,100}", voice_id):
        raise StudioError(422, "voice_id must be an AI33 clone voice id")
    expected = _clean_text(payload.get("expected_digest"), "expected_digest", 64)
    if not _DIGEST_RE.match(expected):
        raise StudioError(422, "expected_digest must be the artifact sha256 digest")
    raw_line_ids = payload.get("line_ids")
    if not isinstance(raw_line_ids, list) or not 1 <= len(raw_line_ids) <= MAX_TTS_BATCH_LINES:
        raise StudioError(422, f"voice batch must contain 1–{MAX_TTS_BATCH_LINES} line ids")
    line_ids = [_require_line_id(item) for item in raw_line_ids]
    if len(line_ids) != len(set(line_ids)):
        raise StudioError(422, "voice batch line ids must be unique")
    with _LOCK:
        current = get_narration(project_dir)
        if not current.get("editable") or current.get("artifact_digest") != expected:
            raise StudioError(409, "narration revision changed; reload before preparing generation")
        canonical = current.get("voice_selection")
        if not isinstance(canonical, dict) or canonical.get("stale") or canonical.get("voice_id") != voice_id or canonical.get("voice_name") != voice_name:
            raise StudioError(409, "save the exact live-catalog voice as canonical before preparing generation")
        language = consent["generation_language"]
        selected_lines = []
        for line_id in line_ids:
            line = next((item for item in current.get("lines", []) if item["line_id"] == line_id), None)
            if line is None:
                raise StudioError(422, f"unknown narration line: {line_id}")
            text = line.get("source_text") if language == "source" else line.get("translated_text")
            if not isinstance(text, str) or not text.strip():
                raise StudioError(409, f"save reviewed {language} text before AI33 generation: {line_id}")
            selected_lines.append((line_id, text))
        plan_id = f"plan-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}-{_sha256(os.urandom(12))[:8]}"
        _require_id(plan_id, "consent plan id")
        extension = consent["output_locations"]["format"]
        created = datetime.now(timezone.utc)
        plan = {
            "plan_id": plan_id, "created_at": created.isoformat(),
            "expires_at": (created + timedelta(minutes=15)).isoformat(), "consumed_at": None,
            "provider": "ai33", "authorization_policy": STANDING_PAID_GENERATION_POLICY,
            "voice_id": voice_id, "voice_name": voice_name,
            "expected_digest": expected, "line_ids": line_ids,
            "generation_language": language, "settings": consent["settings"],
            "output_locations": consent["output_locations"], "consent_scope": "batch",
            "lines": [{
                "line_id": line_id,
                "take_id": f"take-{plan_id[5:]}-{index + 1}",
                "text": text,
                "text_sha256": _sha256(text.encode("utf-8")),
                "output_path": f"{TAKES_DIRNAME}/{line_storage_id(line_id)}/take-{plan_id[5:]}-{index + 1}.{extension}",
            } for index, (line_id, text) in enumerate(selected_lines)],
        }
        plans = _purge_voice_consent_plans(project_dir, _load_voice_consent_plans(project_dir))
        plans[plan_id] = plan
        _atomic_write_json(_voice_consent_plan_path(project_dir), {"version": "1.0", "plans": plans})
    return _public_voice_consent_plan(plan)


def _public_voice_consent_plan(plan: dict) -> dict:
    return {key: value for key, value in plan.items() if key not in {"consumed_at", "created_at"}}


def validate_voice_consent_plan(project_dir: Path, payload: dict) -> dict:
    project_dir = Path(project_dir)
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    plan_id = _clean_text(payload.get("plan_id"), "plan_id", 80, required=True)
    with _LOCK:
        plans = _purge_voice_consent_plans(project_dir, _load_voice_consent_plans(project_dir))
        plan = plans.get(plan_id)
        if plan is None:
            raise StudioError(409, "generation plan is unknown, expired, or already used; prepare a new one")
        expected_public = _public_voice_consent_plan(plan)
        for field in ("voice_id", "voice_name", "expected_digest", "line_ids", "generation_language", "settings", "output_locations", "consent_scope", "lines"):
            if payload.get(field) != expected_public.get(field):
                raise StudioError(409, f"generation {field} does not match the validated plan; prepare a new one")
        current = get_narration(project_dir)
        if current.get("artifact_digest") != plan["expected_digest"]:
            raise StudioError(409, "narration revision changed; prepare a new generation plan")
        return copy.deepcopy(plan)


def consume_voice_consent_plan(project_dir: Path, payload: dict) -> dict:
    plan_id = _clean_text(payload.get("plan_id"), "plan_id", 80, required=True)
    with _LOCK:
        plan = validate_voice_consent_plan(project_dir, payload)
        plans = _load_voice_consent_plans(project_dir)
        current = plans.get(plan_id)
        if current is None or current.get("consumed_at") or current != plan:
            raise StudioError(409, "generation plan changed before use; prepare and validate a new one")
        consumed = dict(plan, consumed_at=_now_iso())
        plans[plan_id] = consumed
        _atomic_write_json(_voice_consent_plan_path(project_dir), {"version": "1.0", "plans": plans})
    return consumed


def validate_voice_batch_generation(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    scope = payload.get("consent_scope")
    if scope != "batch":
        raise StudioError(422, "generation requires an explicit batch plan")
    settings = payload.get("settings")
    if not isinstance(settings, dict) or set(settings) != {"speed"}:
        raise StudioError(422, "exact AI33 settings are required; this provider supports settings.speed only")
    speed = settings.get("speed")
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not 0.5 <= speed <= 1.5:
        raise StudioError(422, "settings.speed must be between 0.5 and 1.5 for AI33")
    locations = payload.get("output_locations")
    if not isinstance(locations, dict):
        raise StudioError(422, "exact output_locations are required")
    takes_root = locations.get("takes_root")
    if takes_root != "narration_takes":
        raise StudioError(422, "output_locations.takes_root must be narration_takes")
    output_format = locations.get("format")
    if not isinstance(output_format, str) or not re.fullmatch(r"mp3|wav", output_format):
        raise StudioError(422, "output_locations.format must be mp3 or wav")
    language = payload.get("generation_language")
    if language not in {"source", "translation"}:
        raise StudioError(422, "generation_language must be source or translation")
    consent = {
        "authorization_policy": STANDING_PAID_GENERATION_POLICY,
        "consent_scope": scope,
        "settings": dict(settings),
        "output_locations": dict(locations),
        "generation_language": language,
    }
    line_ids = payload.get("line_ids")
    if not isinstance(line_ids, list) or not 1 <= len(line_ids) <= MAX_TTS_BATCH_LINES:
        raise StudioError(422, f"voice batch must contain 1–{MAX_TTS_BATCH_LINES} line ids")
    if len(line_ids) != len(set(line_ids)):
        raise StudioError(422, "voice batch line ids must be unique")
    if "sample_approval" in payload:
        raise StudioError(422, "sample approvals are not part of narration generation")
    return consent


validate_voice_batch_consent = validate_voice_batch_generation


def record_voice_batch_consent(project_dir: Path, payload: dict) -> str:
    """Persist the exact generation plan under the standing paid-generation policy."""
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    if isinstance(payload.get("lines"), list):
        for line in payload["lines"]:
            if not isinstance(line, dict):
                raise StudioError(422, "generation lines must include exact text and output paths")
            for field in ("line_id", "take_id", "text", "text_sha256", "output_path"):
                if not isinstance(line.get(field), str) or not line[field]:
                    raise StudioError(422, f"generation line is missing {field}")
    digest = _clean_text(payload.get("narration_digest"), "narration_digest", 64)
    if not _DIGEST_RE.match(digest):
        raise StudioError(422, "narration_digest must be an artifact sha256 digest")
    voice_id = _clean_text(payload.get("voice_id"), "voice_id", 120, required=True)
    voice = _clean_text(payload.get("voice_name"), "voice_name", 120, required=True)
    if not re.fullmatch(r"clone_[A-Za-z0-9_-]{1,100}", voice_id):
        raise StudioError(422, "voice_id must be an AI33 clone voice id")
    line_ids = payload.get("line_ids")
    if not isinstance(line_ids, list) or not 1 <= len(line_ids) <= MAX_TTS_BATCH_LINES:
        raise StudioError(422, f"voice batch must contain 1–{MAX_TTS_BATCH_LINES} line ids")
    clean_ids = [_require_line_id(item) for item in line_ids]
    if len(clean_ids) != len(set(clean_ids)):
        raise StudioError(422, "voice batch line ids must be unique")
    decision_id = f"voice-consent-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}-{_sha256(os.urandom(16))[:8]}"
    consent = {
        "decision_id": decision_id,
        "decided_at": _now_iso(),
        "provider": "ai33",
        "source_tool": "tts_selector",
        "authorization_policy": STANDING_PAID_GENERATION_POLICY,
        "authorization_scope": "user-standing-workflow-policy; no budget or cost confirmation required",
        "voice_id": voice_id,
        "voice_name": voice,
        "line_ids": clean_ids,
        "line_count": len(clean_ids),
        "narration_digest": digest,
        "narration_revision": digest,
        "narration_text_digest": digest,
        "consent_scope": payload.get("consent_scope"),
        "generation_language": payload.get("generation_language"),
        "settings": payload.get("settings"),
        "output_locations": payload.get("output_locations"),
        "lines": payload.get("lines"),
        "plan_id": payload.get("plan_id"),
        "cost_status": "not_required_under_standing_policy",
    }
    path = studio_root(Path(project_dir)) / "narration_voice_consents.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(consent, ensure_ascii=False, separators=(",", ":")) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return decision_id


# ---------------------------------------------------------------------------
# Narration lines (canonical artifact; resilient to schema shape)
#
# Reads stay tolerant because earlier projects may carry a checkpoint-inline
# artifact or a legacy key shape. Writes are strict: only the canonical
# artifacts/narration_lines.json file is edited, the whole updated artifact is
# validated against schemas/artifacts/narration_lines.schema.json, and the file
# is swapped atomically. A line edit never rewrites a checkpoint directly; the
# checkpoint fingerprint binds the canonical file digest, so an open narration
# review goes stale until it is reloaded and approved again.
# ---------------------------------------------------------------------------

def _narration_artifact_path(project_dir: Path) -> Path:
    return Path(project_dir) / "artifacts" / NARRATION_ARTIFACT_FILENAME


def _validate_narration_artifact(artifact: Any) -> Optional[str]:
    if not isinstance(artifact, dict):
        return "artifact root must be a JSON object"
    try:
        from schemas.artifacts import validate_artifact
        validate_artifact(NARRATION_STAGE, artifact)
    except Exception as exc:  # noqa: BLE001 - schema/jsonschema error text is the detail
        return str(exc)
    return None


def _narration_artifact_state(project_dir: Path) -> dict:
    """Describe the canonical narration file, without raising for a bad file."""
    path = _narration_artifact_path(project_dir)
    relative = f"artifacts/{NARRATION_ARTIFACT_FILENAME}"
    state: dict[str, Any] = {
        "path": relative,
        "present": False,
        "editable": False,
        "digest": "",
        "revision": "",
        "bytes": None,
        "updated_at": None,
        "schema_valid": False,
        "reason": "",
        "artifact": None,
    }
    try:
        stat = path.stat()
    except OSError:
        state["reason"] = (
            "canonical narration artifact is missing; the narration stage must "
            f"write {relative}"
        )
        return state
    state["present"] = True
    state["bytes"] = stat.st_size
    state["updated_at"] = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()
    if stat.st_size > MAX_NARRATION_ARTIFACT_BYTES:
        state["reason"] = (
            f"canonical narration artifact exceeds {MAX_NARRATION_ARTIFACT_BYTES} bytes"
        )
        return state
    try:
        raw = path.read_bytes()
    except OSError:
        state["reason"] = "canonical narration artifact is unreadable"
        return state
    digest = _sha256(raw)
    state["digest"] = digest
    state["revision"] = digest
    try:
        artifact = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        state["reason"] = "canonical narration artifact is not valid UTF-8 JSON"
        return state
    if isinstance(artifact, dict):
        state["artifact"] = artifact
    error = _validate_narration_artifact(artifact)
    if error:
        state["reason"] = f"canonical narration artifact fails narration_lines schema: {error}"
        return state
    state["schema_valid"] = True
    state["editable"] = True
    return state


def _find_narration_artifact(project_dir: Path) -> Optional[dict]:
    direct = _load_json(project_dir / "artifacts" / "narration_lines.json")
    if isinstance(direct, dict):
        return direct
    for path in sorted(project_dir.glob("checkpoint_*.json")):
        checkpoint = _load_json(path)
        if not isinstance(checkpoint, dict):
            continue
        artifacts = checkpoint.get("artifacts") or {}
        value = artifacts.get("narration_lines") if isinstance(artifacts, dict) else None
        if isinstance(value, dict):
            return value
        if isinstance(value, str) and value:
            candidate = Path(value)
            if not candidate.is_absolute():
                candidate = project_dir / value
            try:
                candidate.resolve().relative_to(Path(project_dir).resolve())
            except (ValueError, OSError):
                continue
            data = _load_json(candidate)
            if isinstance(data, dict):
                return data
    return None


def _first_text(*values: Any) -> str:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _line_texts(raw: dict, artifact: dict) -> tuple[str, str, str, str]:
    source = _first_text(
        raw.get("source_text"), raw.get("original_text"), raw.get("source"),
        raw.get("text_source"), raw.get("narration"),
    )
    target = _first_text(
        raw.get("translated_text"), raw.get("translation"), raw.get("target_text"),
        raw.get("text_target"), raw.get("localized_text"),
    )
    text = raw.get("text")
    if isinstance(text, dict):
        source = source or _first_text(
            text.get("source"), text.get("original"), text.get("primary"),
            text.get("script"), text.get("native"),
        )
        target = target or _first_text(
            text.get("translation"), text.get("target"), text.get("translated"),
            text.get("localized"), text.get("secondary"),
        )
    elif isinstance(text, str):
        source = source or text.strip()
    if not source:
        source = _first_text(raw.get("line"), raw.get("content"), raw.get("value"), raw.get("caption"))
    if not target:
        target = _first_text(raw.get("translated"), raw.get("target"), raw.get("subtitle"))
    source_language = _first_text(
        raw.get("language"), raw.get("source_language"), artifact.get("source_language"),
        artifact.get("language"),
    )
    target_language = _first_text(
        raw.get("target_language"), artifact.get("target_language"),
        artifact.get("translation_language"),
    )
    return source, target, source_language, target_language


def _extract_line_list(artifact: dict) -> list:
    key = _line_list_key(artifact)
    return artifact.get(key) if key else []


def _line_list_key(artifact: dict) -> str:
    for key in ("lines", "segments", "sections", "narration_lines", "items"):
        value = artifact.get(key)
        if isinstance(value, list):
            return key
    return ""


def _narration_line_key(raw: dict, position: int) -> str:
    """The same stable id ``get_narration`` shows for a raw line."""
    raw_id = raw.get("line_id") or raw.get("id") or raw.get("key")
    line_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else ""
    return line_id or f"line-{position + 1:03d}"


def _require_simple_project(project_dir: Path) -> None:
    if not _simple_project(project_dir):
        raise StudioError(409, "this workflow capability is available only for openmontage-simple projects")


def _require_narration_revision(project_dir: Path, expected: Any) -> dict:
    digest = _clean_text(expected, "expected_digest", 64)
    if not _DIGEST_RE.match(digest):
        raise StudioError(422, "expected_digest must be the canonical narration file sha256")
    state = _narration_artifact_state(project_dir)
    if not state["editable"] or not isinstance(state["artifact"], dict) or state["digest"] != digest:
        raise StudioError(409, "narration revision changed; reload before continuing")
    return state


def _narration_line_exists(project_dir: Path, line_id: str, expected_digest: str) -> None:
    state = _require_narration_revision(project_dir, expected_digest)
    artifact = state["artifact"]
    known = {
        _narration_line_key(raw, position)
        for position, raw in enumerate(_extract_line_list(artifact))
        if isinstance(raw, dict)
    }
    if line_id not in known:
        raise StudioError(404, "unknown narration line")


def _audio_signature_matches(mime: str, data: bytes) -> bool:
    if mime in {"audio/wav", "audio/x-wav", "audio/wave"}:
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    if mime in {"audio/ogg"}:
        return data.startswith(b"OggS")
    if mime in {"audio/flac"}:
        return data.startswith(b"fLaC")
    if mime in {"audio/mpeg"}:
        return data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0)
    if mime in {"audio/mp4", "audio/x-m4a"}:
        return len(data) >= 12 and data[4:8] == b"ftyp"
    if mime in {"audio/aac"}:
        return len(data) >= 2 and data[0] == 0xFF and data[1] & 0xF0 == 0xF0
    if mime in {"audio/webm"}:
        return data.startswith(b"\x1a\x45\xdf\xa3")
    return False


def _probe_recorded_audio(path: Path, mime: str) -> float:
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "a:0",
                "-show_entries", "stream=codec_type:format=duration",
                "-of", "json", str(path),
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=20,
            check=False,
        )
        payload = json.loads(result.stdout) if result.returncode == 0 else None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise StudioError(422, "recorded audio could not be validated") from exc
    streams = payload.get("streams") if isinstance(payload, dict) else None
    if (
        not isinstance(streams, list)
        or not streams
        or not all(isinstance(item, dict) and item.get("codec_type") == "audio" for item in streams)
    ):
        raise StudioError(422, "recorded file does not contain a valid audio stream")
    duration = _as_number((payload.get("format") or {}).get("duration"))
    if duration is None or not 0 < duration <= 3600:
        raise StudioError(422, "recorded audio duration is invalid")
    return duration


def _reopen_simple_narration_for_take_change(project_dir: Path, reason: str) -> None:
    project_dir = Path(project_dir)
    pipeline_type = _project_pipeline_type(project_dir, _load_stage_checkpoints(project_dir))
    if pipeline_type not in {"openmontage-simple", "openmontage-studio"}:
        return
    state = _narration_artifact_state(project_dir)
    if not state["present"]:
        return
    encoded = (project_dir / "artifacts" / "narration_lines.json").read_bytes()
    _synchronize_narration_checkpoint(project_dir, state["artifact"], encoded, reason)


def _validate_recorded_take_location(project_dir: Path, line_id: str) -> None:
    project_dir = Path(project_dir)
    if project_dir.is_symlink():
        raise StudioError(409, "project directory must not be a symbolic link")
    try:
        project_root = project_dir.resolve(strict=True)
    except OSError as exc:
        raise StudioError(409, "project directory is unavailable") from exc
    takes_root = _takes_root(project_dir)
    folder = takes_root / line_storage_id(line_id)
    for candidate, relative in ((takes_root, Path(TAKES_DIRNAME)), (folder, Path(TAKES_DIRNAME) / line_storage_id(line_id))):
        if not candidate.exists() and not candidate.is_symlink():
            continue
        if candidate.is_symlink():
            raise StudioError(409, "narration take storage must not contain symbolic links")
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise StudioError(409, "narration take storage is unavailable") from exc
        expected = project_root / relative
        if os.path.normcase(str(resolved)) != os.path.normcase(str(expected)):
            raise StudioError(409, "narration take storage escapes the project")


def save_recorded_take(
    project_dir: Path,
    line_id: str,
    data: bytes,
    content_type: str,
    *,
    expected_digest: str,
    duration_seconds: Any = None,
    label: Any = "Browser recording",
    language: Any = "",
    expected_sha256: Any = None,
) -> dict:
    project_dir = Path(project_dir)
    _require_simple_project(project_dir)
    line_id = _require_line_id(line_id)
    if not isinstance(data, bytes) or not data:
        raise StudioError(422, "recorded audio body is empty")
    if len(data) > MAX_AUDIO_BYTES:
        raise StudioError(413, "recorded audio exceeds 32 MiB")
    _validate_recorded_take_location(project_dir, line_id)
    with _LOCK:
        _narration_line_exists(project_dir, line_id, expected_digest)
        if expected_sha256 is not None:
            supplied_digest = _clean_text(expected_sha256, "expected_sha256", 64)
            if not _DIGEST_RE.match(supplied_digest) or supplied_digest != _sha256(data):
                raise StudioError(409, "recorded audio digest does not match the uploaded bytes")
        mime = (content_type or "").split(";")[0].strip().lower()
        if mime not in AUDIO_TYPES or not _audio_signature_matches(mime, data):
            raise StudioError(415, "recorded audio format does not match its declared content type")
        with tempfile.TemporaryDirectory(prefix="backlot-recording-") as temp_dir:
            suffix = AUDIO_TYPES[mime]
            candidate = Path(temp_dir) / f"recording{suffix}"
            candidate.write_bytes(data)
            try:
                resolved = candidate.resolve(strict=True)
                resolved.relative_to(Path(temp_dir).resolve())
                if resolved.is_symlink() or not resolved.is_file():
                    raise StudioError(409, "recorded audio path is invalid")
                detected_duration = _probe_recorded_audio(resolved, mime)
            finally:
                candidate.unlink(missing_ok=True)
        supplied_duration = _as_number(duration_seconds)
        if supplied_duration is not None and abs(supplied_duration - detected_duration) > 1.0:
            raise StudioError(422, "declared duration does not match the recorded audio")
        provenance = {
            "source_tool": "browser_recorder",
            "provider": "local_recording",
            "narration_digest": expected_digest,
        }
        _narration_line_exists(project_dir, line_id, expected_digest)
        _validate_recorded_take_location(project_dir, line_id)
        result = save_take(
            project_dir, line_id, data, mime, detected_duration,
            _clean_text(label, "label", 120) or "Browser recording",
            _clean_text(language, "language", MAX_LANGUAGE_CHARS),
            "recorded", provenance,
        )
        _reopen_simple_narration_for_take_change(project_dir, "recorded narration take added")
        return result


def _source_only_narration_selected(project_dir: Path) -> bool:
    """True only when the narration checkpoint explicitly marks the branch not_selected."""
    checkpoint = _load_checkpoint_file(Path(project_dir), NARRATION_STAGE)
    if not isinstance(checkpoint, dict):
        return False
    metadata = checkpoint.get("metadata")
    return isinstance(metadata, dict) and metadata.get("optional_branch") == "not_selected"


def _voice_decisions(project_dir: Path) -> list[dict]:
    paths = (Path(project_dir) / "decision_log.json", Path(project_dir) / "artifacts" / "decision_log.json")
    payload = _load_json_limited(paths[0], MAX_ARTIFACT_PREVIEW_BYTES)
    if not isinstance(payload, dict) or not isinstance(payload.get("decisions"), list):
        payload = _load_json_limited(paths[1], MAX_ARTIFACT_PREVIEW_BYTES)
    decisions = payload.get("decisions") if isinstance(payload, dict) else None
    return [item for item in reversed(decisions or []) if isinstance(item, dict) and item.get("category") == "voice_selection"] if isinstance(decisions, list) else []


def _narration_voice_selection(artifact: dict, project_dir: Path) -> Optional[dict]:
    metadata = artifact.get("metadata") if isinstance(artifact, dict) and isinstance(artifact.get("metadata"), dict) else {}
    saved = metadata.get("voice_selection") if isinstance(metadata.get("voice_selection"), dict) else {}
    latest = next(iter(_voice_decisions(project_dir)), None)
    voice_id = _first_text(saved.get("voice_id"))
    voice_name = _first_text(saved.get("voice_name"))
    if not voice_id and not voice_name and isinstance(latest, dict):
        selected = latest.get("selected")
        option = next((item for item in latest.get("options_considered") or [] if isinstance(item, dict) and item.get("option_id") == selected), None)
        voice_name = "Batter One" if selected == "ai33_batter_one" else _first_text((option or {}).get("label"), selected)
    if not voice_id and not voice_name:
        return None
    matches = isinstance(latest, dict) and latest.get("selected") == voice_id and latest.get("user_approved") is True
    stale = not matches
    return {
        "provider": "ai33", "voice_id": voice_id, "voice_name": voice_name,
        "status": "stale" if stale else "selected", "stale": stale,
        "stale_reason": "Saved voice is not the latest explicitly approved decision; choose a live-catalog voice and save it." if stale else "",
        "selected_at": _first_text(saved.get("selected_at")),
        "decision_id": latest.get("decision_id") if isinstance(latest, dict) else "",
        "catalog_verified": False, "paid_call_authorized": False,
    }


def _synchronize_narration_checkpoint(project_dir: Path, artifact: dict, encoded: bytes, reason: str) -> None:
    project_dir = Path(project_dir)
    checkpoint = _load_json_limited(project_dir / f"checkpoint_{NARRATION_STAGE}.json", MAX_CHECKPOINT_BYTES)
    if not isinstance(checkpoint, dict):
        return
    pipeline_type = checkpoint.get("pipeline_type") or _project_pipeline_type(project_dir, _load_stage_checkpoints(project_dir))
    if pipeline_type not in {"openmontage-studio", "openmontage-simple"}:
        return
    from lib.checkpoint import CheckpointValidationError, write_checkpoint
    checkpoint_artifacts = dict(checkpoint.get("artifacts") or {})
    checkpoint_artifacts[NARRATION_STAGE] = artifact
    metadata = dict(checkpoint.get("metadata") or {})
    metadata["stale"] = True
    metadata["stale_reason"] = f"{reason}; record and explicitly confirm the current narration again"
    metadata["optional_branch"] = "selected"
    for key in ("narration_checkpoint_via", "narration_artifact_digest", "narration_file_digest", "selected_take_evidence"):
        metadata.pop(key, None)
    try:
        write_checkpoint(
            project_dir.parent, project_dir.name, NARRATION_STAGE, "in_progress",
            checkpoint_artifacts, pipeline_type=pipeline_type,
            style_playbook=checkpoint.get("style_playbook"),
            checkpoint_policy=checkpoint.get("checkpoint_policy") or "guided",
            human_approval_required=False, human_approved=False,
            review=checkpoint.get("review"), cost_snapshot=checkpoint.get("cost_snapshot"),
            metadata=metadata,
        )
    except (CheckpointValidationError, OSError, ValueError) as exc:
        raise StudioError(409, f"narration changed but its checkpoint could not be reopened: {exc}") from exc
    _invalidate_downstream_checkpoints(project_dir, NARRATION_STAGE, pipeline_type, {
        "stage": NARRATION_STAGE,
        "reason": reason,
        "artifact_digest": _canonical_json_digest(artifact),
        "file_digest": _sha256(encoded),
        "recorded_at": _now_iso(),
    })
    _refresh_narration_projection(project_dir, artifact)


def save_narration_voice(project_dir: Path, payload: dict) -> dict:
    project_dir = Path(project_dir)
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    expected = _clean_text(payload.get("expected_digest"), "expected_digest", 64)
    if not _DIGEST_RE.match(expected):
        raise StudioError(422, "expected_digest must be the artifact sha256 digest")
    voice_id = _clean_text(payload.get("voice_id"), "voice_id", 120, required=True)
    voice_name = _clean_text(payload.get("voice_name"), "voice_name", 120, required=True)
    if not re.fullmatch(r"clone_[A-Za-z0-9_-]{1,100}", voice_id):
        raise StudioError(422, "voice_id must be an AI33 clone voice id")
    with _LOCK:
        state = _narration_artifact_state(project_dir)
        if not state["editable"] or state["digest"] != expected or not isinstance(state["artifact"], dict):
            raise StudioError(409, "narration revision changed; reload before saving voice")
        artifact = copy.deepcopy(state["artifact"])
        previous = next(iter(_voice_decisions(project_dir)), None)
        current_metadata = artifact.get("metadata") if isinstance(artifact.get("metadata"), dict) else {}
        current_voice = current_metadata.get("voice_selection") if isinstance(current_metadata.get("voice_selection"), dict) else {}
        current_selection = _narration_voice_selection(artifact, project_dir)
        if current_voice.get("voice_id") == voice_id and current_voice.get("voice_name") == voice_name and current_selection and not current_selection.get("stale"):
            return get_narration(project_dir)
        selected_at = _now_iso()
        decision_id = f"studio-voice-{_sha256((expected + voice_id + selected_at).encode('utf-8'))[:16]}"
        metadata = dict(artifact.get("metadata") or {})
        metadata["voice_selection"] = {
            "provider": "ai33", "voice_id": voice_id, "voice_name": voice_name,
            "status": "selected", "selected_at": selected_at, "decision_id": decision_id,
            "paid_call_authorized": False,
        }
        artifact["metadata"] = metadata
        error = _validate_narration_artifact(artifact)
        if error:
            raise StudioError(422, f"voice selection makes narration_lines invalid: {error}")
        subject = previous.get("subject") if isinstance(previous, dict) and isinstance(previous.get("subject"), str) else "Production narration AI33 voice"
        options = [{
            "option_id": voice_id, "label": f"AI33 clone {voice_name} — {voice_id}", "score": 1,
            "reason": "Explicitly selected from the AI33 catalog response displayed in Backlot; this save makes no provider call.",
        }]
        if isinstance(previous, dict) and previous.get("selected") != voice_id:
            previous_selected = previous.get("selected")
            previous_option = next((item for item in previous.get("options_considered") or [] if isinstance(item, dict) and item.get("option_id") == previous_selected), None)
            superseded = copy.deepcopy(previous_option) if isinstance(previous_option, dict) else {"option_id": str(previous_selected or "unknown"), "label": str(previous_selected or "Previous voice")}
            superseded["rejected_because"] = f"Superseded by explicit Backlot voice selection {voice_name} ({voice_id}) in decision {decision_id}."
            superseded["score"] = 0
            options.append(superseded)
        decision = {
            "decision_id": decision_id, "stage": NARRATION_STAGE, "category": "voice_selection", "subject": subject,
            "options_considered": options,
            "selected": voice_id,
            "reason": f"Saved exact live-catalog voice {voice_name} ({voice_id}) for narration revision {expected}. Generation uses standing AI33/A6 authorization; dependent finished-video review must use the new revision.",
            "user_visible": True, "user_approved": True, "confidence": 1.0,
        }
        updated_logs = []
        for log_path in (project_dir / "decision_log.json", project_dir / "artifacts" / "decision_log.json"):
            log = _load_json_limited(log_path, MAX_ARTIFACT_PREVIEW_BYTES)
            if not isinstance(log, dict) or not isinstance(log.get("decisions"), list):
                log = {"version": "1.0", "project_id": project_dir.name, "decisions": []}
            log = copy.deepcopy(log)
            if not any(isinstance(item, dict) and item.get("decision_id") == decision_id for item in log["decisions"]):
                log["decisions"].append(decision)
            try:
                from schemas.artifacts import validate_artifact
                validate_artifact("decision_log", log)
            except Exception as exc:
                raise StudioError(422, f"voice decision is invalid: {exc}") from exc
            updated_logs.append((log_path, log))
        encoded = json.dumps(artifact, indent=2, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_NARRATION_ARTIFACT_BYTES:
            raise StudioError(413, "updated narration artifact is too large")
        _atomic_write_bytes(_narration_artifact_path(project_dir), encoded)
        for log_path, current_log in updated_logs:
            _atomic_write_json(log_path, current_log)
        checkpoint = _load_json_limited(project_dir / f"checkpoint_{NARRATION_STAGE}.json", MAX_CHECKPOINT_BYTES)
        if isinstance(checkpoint, dict):
            _synchronize_narration_checkpoint(project_dir, artifact, encoded, "AI33 voice selection saved")
    result = get_narration(project_dir)
    result["voice_decision_id"] = decision_id
    result["review_notice"] = "Narration revision and decision log changed. Reload affected documents; dependent finished-video approvals are not carried forward."
    return result


def _narration_revision_document(project_dir: Path) -> Optional[dict]:
    if _simple_project(project_dir):
        if not _narration_artifact_state(project_dir)["present"]:
            return None
        manifest = _read_doc_manifest(project_dir, "script")
        return {"doc_id": "script", "latest_version": int((manifest or {}).get("latest_version") or 1)}
    checkpoint = _load_checkpoint_file(Path(project_dir), NARRATION_STAGE)
    references = _documents_for_stage(
        NARRATION_STAGE, checkpoint, _document_index(Path(project_dir))
    )
    if not references:
        return None
    latest = references[0]
    return {
        "doc_id": latest["doc_id"],
        "latest_version": latest["latest_version"],
    }


def get_narration(project_dir: Path) -> dict:
    artifact = _find_narration_artifact(project_dir)
    canonical = _narration_artifact_state(project_dir)
    checkpoint = _load_checkpoint_file(project_dir, NARRATION_STAGE)
    meta = {
        "artifact_path": canonical["path"],
        "artifact_present": canonical["present"],
        "artifact_digest": canonical["digest"],
        "artifact_revision": canonical["revision"],
        "default_target_language": "si",
        "editable": canonical["editable"],
        "edit_blocked_reason": canonical["reason"],
        "revision_document": _narration_revision_document(project_dir),
    }
    if artifact is None:
        return {
            "found": False,
            "title": "",
            "source_language": "",
            "target_language": "",
            "updated_at": None,
            "line_count": 0,
            "lines": [],
            "voice_selection": None,
            **meta,
        }
    path = project_dir / "artifacts" / "narration_lines.json"
    updated_at = None
    try:
        if path.is_file():
            updated_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    except OSError:
        pass
    raw_lines = _extract_line_list(artifact)
    lines: list[dict] = []
    for position, raw in enumerate(raw_lines):
        if not isinstance(raw, dict):
            continue
        source, target, source_language, target_language = _line_texts(raw, artifact)
        raw_id = raw.get("line_id") or raw.get("id") or raw.get("key")
        line_id = str(raw_id).strip() if raw_id is not None and str(raw_id).strip() else f"line-{position + 1:03d}"
        index = _load_line_index(project_dir, line_id)
        take_views = _line_takes(index, project_dir, line_id)
        selected_take_id = index.get("selected_take_id")
        selected_take = next((item for item in take_views if item.get("take_id") == selected_take_id), None)
        lines.append({
            "line_id": line_id,
            "scene_id": raw.get("scene_id") or raw.get("scene"),
            "script_section_id": raw.get("script_section_id") or raw.get("section_id"),
            "speaker": _first_text(raw.get("speaker"), raw.get("character"), raw.get("role")),
            "label": _first_text(raw.get("label"), raw.get("title")),
            "source_text": source,
            "translated_text": target,
            "source_language": source_language or _first_text(artifact.get("source_language"), artifact.get("language")),
            "target_language": target_language or _first_text(artifact.get("target_language")),
            "start_seconds": _as_number(raw.get("start_seconds") or raw.get("start")),
            "end_seconds": _as_number(raw.get("end_seconds") or raw.get("end")),
            "duration_seconds": _as_number((selected_take or {}).get("duration_seconds") or ((selected_take or {}).get("transcript") or {}).get("duration_seconds")),
            "direction": _first_text(
                raw.get("voice_direction"), raw.get("direction"), raw.get("delivery"),
                raw.get("speaker_directions"),
            ),
            "notes": _first_text(raw.get("notes"), raw.get("note")),
            "takes": take_views,
            "selected_take_id": selected_take_id,
            "follow_transcript": (selected_take or {}).get("transcript"),
        })
    return {
        "found": True,
        "title": _first_text(artifact.get("title")),
        "source_language": _first_text(artifact.get("source_language"), artifact.get("language")),
        "target_language": _first_text(artifact.get("target_language"), artifact.get("translation_language")),
        "translation_provenance": (artifact.get("metadata") or {}).get("production_translation") if isinstance(artifact.get("metadata"), dict) else None,
        "updated_at": updated_at,
        "line_count": len(lines),
        "lines": lines,
        "voice_selection": _narration_voice_selection(artifact, project_dir),
        **meta,
    }


def prepare_narration_from_script(project_dir: Path) -> dict:
    """Create editable narration lines from the written script before acceptance."""
    project_dir = Path(project_dir)
    with _LOCK:
        pipeline_type = _project_pipeline_type(project_dir, _load_stage_checkpoints(project_dir))
        if pipeline_type == "openmontage-simple":
            _script_revision(project_dir)
        existing = _narration_artifact_state(project_dir)
        if existing["present"]:
            raise StudioError(409, "narration_lines already exists; reload it instead")
        checkpoint = _load_json(project_dir / "checkpoint_script.json")
        artifacts = checkpoint.get("artifacts") if isinstance(checkpoint, dict) else None
        script = artifacts.get("script") if isinstance(artifacts, dict) else None
        if not isinstance(script, dict):
            script = _load_json(project_dir / "artifacts" / "script.json")
        if not isinstance(script, dict):
            raise StudioError(404, "written script artifact is unavailable")
        prepared_before_acceptance = not approval_is_current(project_dir, "script", checkpoint)
        scene_checkpoint = _load_json(project_dir / "checkpoint_scene_plan.json")
        scene_plan = None
        if isinstance(scene_checkpoint, dict) and scene_checkpoint.get("status") == "completed":
            scene_artifacts = scene_checkpoint.get("artifacts") or {}
            scene_plan = scene_artifacts.get("scene_plan") if isinstance(scene_artifacts, dict) else None
            if not isinstance(scene_plan, dict):
                scene_plan = _load_json(project_dir / "artifacts" / "scene_plan.json")
        scenes_by_section: dict[str, list[str]] = {}
        for scene in (scene_plan or {}).get("scenes") or []:
            if not isinstance(scene, dict) or not scene.get("id") or not scene.get("script_section_id"):
                continue
            scenes_by_section.setdefault(str(scene["script_section_id"]), []).append(str(scene["id"]))
        sections = script.get("sections")
        if not isinstance(sections, list) or not sections:
            raise StudioError(422, "written script has no sections to prepare")
        source_language = _first_text(script.get("source_language"), script.get("language"), "en")
        lines = []
        for index, section in enumerate(sections, 1):
            if not isinstance(section, dict):
                continue
            text = _first_text(section.get("text"), section.get("narration"), section.get("spoken_text"))
            if not text:
                continue
            section_id = _first_text(section.get("id"), section.get("section_id"), f"s{index:02d}")
            safe_id = re.sub(r"[^a-z0-9-]+", "-", section_id.lower()).strip("-") or f"s{index:02d}"
            mapped_scenes = scenes_by_section.get(section_id, [])
            # Freeze recordable units before scene planning. Keep punctuation
            # with each utterance and use deterministic section-local IDs.
            utterances = [part.strip() for part in re.split(r"(?<=[.!?])\s+", text.strip()) if part.strip()]
            if not utterances:
                utterances = [text.strip()]
            for utterance_index, utterance in enumerate(utterances, 1):
                line_id = f"{safe_id}-l{utterance_index:03d}"[:80]
                row = {
                    "line_id": line_id,
                    # Until the scene plan exists, the section id is a stable
                    # provisional join and is reconciled by the scene director.
                    "scene_id": mapped_scenes[0] if mapped_scenes else section_id,
                    "script_section_id": section_id,
                    "source_text": utterance,
                }
                if section.get("start_seconds") is not None:
                    row["start_seconds"] = section["start_seconds"]
                if section.get("end_seconds") is not None:
                    row["end_seconds"] = section["end_seconds"]
                delivery_cues = section.get("delivery_cues") if isinstance(section.get("delivery_cues"), dict) else {}
                direction = _first_text(section.get("speaker_directions"), section.get("direction"), section.get("delivery"), delivery_cues.get("delivery_note"))
                if direction:
                    row["direction"] = direction
                lines.append(row)
        if not lines:
            raise StudioError(422, "written script has no spoken text")
        ids = [line["line_id"] for line in lines]
        if len(ids) != len(set(ids)):
            raise StudioError(422, "script sections do not produce unique narration line ids")
        artifact = {
            "version": "1.0",
            "title": _first_text(script.get("title"), "Narration lines"),
            "source_language": source_language,
            "script_revision": _canonical_json_digest(script),
            "lines": lines,
            "metadata": {
                "prepared_in_backlot": True,
                "prepared_before_script_acceptance": prepared_before_acceptance,
                "scene_mapping_pending": not bool(scene_plan),
                **({"scene_plan_revision": _sha256(json.dumps(scene_plan, sort_keys=True, ensure_ascii=False).encode("utf-8"))} if scene_plan else {}),
            },
        }
        error = _validate_narration_artifact(artifact)
        if error:
            raise StudioError(422, f"prepared narration_lines fails schema: {error}")
        encoded = json.dumps(artifact, indent=2, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_NARRATION_ARTIFACT_BYTES:
            raise StudioError(413, "prepared narration_lines artifact is too large")
        path = _narration_artifact_path(project_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(path, encoded)
        if pipeline_type == "openmontage-simple":
            from lib.checkpoint import CheckpointValidationError, write_checkpoint
            try:
                write_checkpoint(
                    project_dir.parent, project_dir.name, NARRATION_STAGE, "in_progress",
                    {NARRATION_STAGE: artifact}, pipeline_type=pipeline_type,
                    human_approval_required=False, human_approved=False,
                    metadata={"optional_branch": "selected", "prepared_in_backlot": True},
                )
            except (CheckpointValidationError, OSError, ValueError) as exc:
                path.unlink(missing_ok=True)
                raise StudioError(409, f"narration prepared but its checkpoint could not be opened: {exc}") from exc
    return get_narration(project_dir)


def revise_script_from_narration(project_dir: Path, payload: dict) -> dict:
    project_dir = Path(project_dir)
    if not isinstance(payload, dict) or not isinstance(payload.get("script"), dict):
        raise StudioError(422, "script must be the complete canonical Script object")
    script = payload["script"]
    from schemas.artifacts import validate_artifact
    try:
        validate_artifact("script", script)
    except Exception as exc:
        raise StudioError(422, f"The script is invalid: {validation_error_detail(exc)}") from exc
    with _LOCK:
        pipeline_type = _project_pipeline_type(project_dir, _load_stage_checkpoints(project_dir))
        if pipeline_type not in {"openmontage-simple", "openmontage-studio"}:
            raise StudioError(409, "Script revision is available only for OpenMontage pipelines")
        _, expected_script_digest = _script_revision(project_dir)
        if payload.get("expected_script_digest") != expected_script_digest:
            raise StudioError(409, "source Script changed; reload before saving")
        previous = _require_narration_revision(project_dir, payload.get("expected_narration_digest"))
        previous_artifact = copy.deepcopy(previous["artifact"])
        if _simple_project(project_dir) and _read_doc_manifest(project_dir, "script") is None:
            descriptor = next((item for item in _canonical_document_descriptors(project_dir) if item["doc_id"] == "script"), None)
            if descriptor is None:
                raise StudioError(404, "unknown document: script")
            save_document(project_dir, "script", {
                "content": _canonical_document_source("script", descriptor["artifact"]),
                "title": _first_text(descriptor["artifact"].get("title"), "Source Script"),
                "kind": "script", "artifact": descriptor["artifact"],
                "note": "canonical Script opened for Narration Studio revision",
            }, _system_rederivation=True, _allow_simple_script=True)
        document = get_document(project_dir, "script")
        candidate = document.get("candidate_artifact") or document.get("canonical_artifact") or {}
        applied = apply_document_artifact(project_dir, "script", {
            "artifact": script,
            "expected_version": document.get("version", 1),
            "expected_sha256": document.get("sha256"),
            "expected_artifact_digest": expected_script_digest,
            "expected_candidate_digest": candidate.get("sha256"),
            "note": "canonical Script revision edited in Narration Studio",
        })
        narration_path = _narration_artifact_path(project_dir)
        narration_path.unlink(missing_ok=True)
        try:
            prepare_narration_from_script(project_dir)
            rebuilt = _narration_artifact_state(project_dir)
            artifact = copy.deepcopy(rebuilt["artifact"])
            previous_by_id = {
                str(raw.get("line_id")): raw for raw in previous_artifact.get("lines") or []
                if isinstance(raw, dict) and raw.get("line_id")
            }
            preserve_translation = False
            for raw in artifact.get("lines") or []:
                old = previous_by_id.get(str(raw.get("line_id")))
                if not isinstance(old, dict) or old.get("source_text") != raw.get("source_text"):
                    continue
                if old.get("translated_text"):
                    raw["translated_text"] = old["translated_text"]
                    preserve_translation = True
                for key in ("direction", "pronunciation_guides", "caption_direction", "notes"):
                    if key in old:
                        raw[key] = copy.deepcopy(old[key])
            if preserve_translation and previous_artifact.get("target_language"):
                artifact["target_language"] = previous_artifact["target_language"]
            artifact["script_revision"] = applied["artifact"]["sha256"]
            error = _validate_narration_artifact(artifact)
            if error:
                raise StudioError(422, f"rebuilt narration is invalid: {error}")
            encoded = json.dumps(artifact, indent=2, ensure_ascii=False).encode("utf-8")
            _atomic_write_bytes(narration_path, encoded)
            _synchronize_narration_checkpoint(project_dir, artifact, encoded, "canonical Script revised in Narration Studio")
        except Exception:
            if not narration_path.exists() and previous["present"]:
                _atomic_write_bytes(narration_path, json.dumps(previous_artifact, indent=2, ensure_ascii=False).encode("utf-8"))
            raise
        return {
            "document": applied["document"],
            "script": applied["artifact"],
            "narration": get_narration(project_dir),
            "invalidated_stages": applied["invalidated_stages"],
            "confirmation_required": True,
        }



def _script_revision(project_dir: Path) -> tuple[dict, str]:
    checkpoint = _load_checkpoint_file(project_dir, "script")
    if not isinstance(checkpoint, dict) or checkpoint.get("status") != "completed":
        raise StudioError(409, "the source Script checkpoint must be complete before narration is decided")
    script, path = _canonical_artifact_value(project_dir, "script", "script", checkpoint)
    if not isinstance(script, dict):
        raise StudioError(409, "the canonical source Script is unavailable")
    return script, _canonical_json_digest(script)



def select_narration_branch(
    project_dir: Path,
    branch: str,
    *,
    actor: str = "",
    expected_script_digest: Any = None,
    expected_narration_digest: Any = None,
) -> dict:
    raise StudioError(409, "source-only Skip is disabled; record and explicitly confirm narration in Narration Studio")


def complete_simple_narration(project_dir: Path, payload: dict) -> dict:
    project_dir = Path(project_dir)
    pipeline_type = _project_pipeline_type(project_dir, _load_stage_checkpoints(project_dir))
    if pipeline_type not in {"openmontage-simple", "openmontage-studio"}:
        raise StudioError(409, "narration confirmation is available only for OpenMontage pipelines")
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    action = payload.get("action", "done")
    if action != "done":
        raise StudioError(409, "source-only Skip is disabled; record and explicitly confirm narration in Narration Studio")
    actor = _clean_text(payload.get("actor"), "actor", 120) or "local-user"
    with _LOCK:
        script_checkpoint = _load_checkpoint_file(project_dir, "script") or {}
        if pipeline_type == "openmontage-studio" and not approval_is_current(project_dir, "script", script_checkpoint):
            raise StudioError(409, "the source Script needs current approval before narration confirmation")
        _, script_digest = _script_revision(project_dir)
        state = _require_narration_revision(project_dir, payload.get("expected_digest"))
        artifact = copy.deepcopy(state["artifact"])
        candidate = {"artifacts": {NARRATION_STAGE: artifact}}
        _validate_narration_readiness(project_dir, candidate)
        from lib.checkpoint import CheckpointValidationError, get_next_stage, write_checkpoint
        metadata = {
            "optional_branch": "selected",
            "narration_checkpoint_via": "backlot-studio",
            "narration_artifact_digest": _canonical_json_digest(artifact),
            "narration_file_digest": state["digest"],
            "selected_take_evidence": _selected_narration_evidence(project_dir, artifact),
            "script_artifact_digest": script_digest,
            "decision_actor": actor,
            "decided_at": _now_iso(),
            "decision": "done",
            "stale": False,
        }
        previous_metadata = (_load_checkpoint_file(project_dir, NARRATION_STAGE) or {}).get("metadata") or {}
        from lib.checkpoint import narration_confirmation_is_current
        downstream_needs_rebuild = not narration_confirmation_is_current(project_dir, pipeline_type)
        try:
            write_checkpoint(
                project_dir.parent, project_dir.name, NARRATION_STAGE, "completed",
                {NARRATION_STAGE: artifact}, pipeline_type=pipeline_type,
                human_approval_required=False, human_approved=False, metadata=metadata,
            )
        except (CheckpointValidationError, OSError, ValueError) as exc:
            raise StudioError(409, str(exc)) from exc
        if downstream_needs_rebuild:
            _invalidate_downstream_checkpoints(project_dir, NARRATION_STAGE, pipeline_type, {
                "stage": NARRATION_STAGE, "reason": "current narration confirmation replaces missing, stale, or source-only state",
                "artifact_digest": _canonical_json_digest(artifact), "file_digest": state["digest"],
            })
        checkpoint = _load_checkpoint_file(project_dir, NARRATION_STAGE)
        return {
            "decision": "completed",
            "optional_branch": "selected",
            "checkpoint": checkpoint,
            "next_stage": get_next_stage(project_dir.parent, project_dir.name, pipeline_type),
            "narration": get_narration(project_dir),
        }


def _line_update_text(value: Any, line_id: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise StudioError(422, f"translated_text for {line_id} must be text")
    if len(value) > MAX_NARRATION_TEXT_CHARS:
        raise StudioError(
            413, f"translated_text for {line_id} exceeds {MAX_NARRATION_TEXT_CHARS} characters"
        )
    return value if value.strip() else ""


def save_narration_translations(project_dir: Path, payload: dict) -> dict:
    """Save reviewed target-language text without changing source script lines.

    The canonical ``artifacts/narration_lines.json`` is the only write target.
    ``expected_digest`` binds the edit to the exact artifact revision rendered.
    Source text and stable line identity are immutable through this route.
    """
    if not isinstance(payload, dict):
        raise StudioError(422, "body must be a JSON object")
    expected = _clean_text(payload.get("expected_digest"), "expected_digest", 64)
    if not _DIGEST_RE.match(expected):
        raise StudioError(422, "expected_digest must be the artifact sha256 digest")
    target_language = _clean_text(
        payload.get("target_language"), "target_language", MAX_LANGUAGE_CHARS
    )
    updates = payload.get("lines")
    if not isinstance(updates, list):
        raise StudioError(422, "lines must be a list of line updates")
    if len(updates) > MAX_NARRATION_LINE_UPDATES:
        raise StudioError(413, f"too many line updates (max {MAX_NARRATION_LINE_UPDATES})")

    changes: dict[str, str] = {}
    for item in updates:
        if not isinstance(item, dict):
            raise StudioError(422, "each line update must be an object")
        line_id = _require_line_id(item.get("line_id"))
        if line_id in changes:
            raise StudioError(422, f"duplicate line update: {line_id}")
        if "source_text" in item:
            raise StudioError(422, "source_text is immutable; revise the source script through canonical apply")
        changes[line_id] = _line_update_text(item.get("translated_text"), line_id)

    path = _narration_artifact_path(project_dir)
    with _LOCK:
        state = _narration_artifact_state(project_dir)
        if not state["present"]:
            raise StudioError(409, state["reason"] or "canonical narration artifact is missing")
        if not state["editable"] or not isinstance(state["artifact"], dict):
            raise StudioError(
                409,
                state["reason"] or "canonical narration artifact is not editable",
            )
        if expected != state["digest"]:
            raise StudioError(
                409,
                "narration_lines changed since it was loaded — reload the narration "
                "tab and reapply the translation edits",
            )
        artifact = state["artifact"]
        list_key = _line_list_key(artifact)
        raw_lines = artifact.get(list_key) if list_key else []
        raw_lines = raw_lines if isinstance(raw_lines, list) else []

        known: dict[str, dict] = {}
        for position, raw in enumerate(raw_lines):
            if isinstance(raw, dict):
                known[_narration_line_key(raw, position)] = raw
        unknown = sorted(set(changes) - set(known))
        if unknown:
            raise StudioError(422, f"unknown narration line: {unknown[0]}")

        previous_target = _first_text(artifact.get("target_language"))
        if target_language and previous_target and target_language != previous_target:
            # The artifact carries exactly one delivered language. Retargeting
            # while untouched lines still hold the old translation would label
            # those lines with the wrong language.
            for line_id, raw in known.items():
                if line_id in changes:
                    continue
                if _line_texts(raw, artifact)[1]:
                    raise StudioError(
                        409,
                        f"line {line_id} still carries a {previous_target} translation; "
                        f"update or clear it before switching target_language to "
                        f"{target_language}",
                    )

        remaining_translation = any(
            _line_texts(raw, artifact)[1]
            for line_id, raw in known.items()
            if line_id not in changes
        ) or any(bool(target) for target in changes.values())
        if not target_language and remaining_translation:
            raise StudioError(
                422,
                "target_language is required while any line carries a translation",
            )

        translation_provenance = payload.get("translation_provenance")
        provenance_lines = {}
        if translation_provenance is not None:
            if not isinstance(translation_provenance, dict) or translation_provenance.get("provider") != "a6" or translation_provenance.get("source_digest") != expected:
                raise StudioError(422, "A6 translation provenance must match the rendered source revision")
            if translation_provenance.get("target_language") != target_language:
                raise StudioError(422, "A6 translation provenance target language does not match the saved lines")
            provenance_model = _clean_text(translation_provenance.get("model"), "model", 120, required=True)
            if re.search(r"[\x00-\x1f\x7f]", provenance_model):
                raise StudioError(422, "A6 translation provenance model is invalid")
            raw_provenance_lines = translation_provenance.get("lines")
            changed_translation_ids = {line_id for line_id, text in changes.items() if text}
            if not isinstance(raw_provenance_lines, dict) or set(raw_provenance_lines) != changed_translation_ids:
                raise StudioError(422, "A6 provenance must cover every changed non-empty saved translation line")
            for line_id, item in raw_provenance_lines.items():
                if line_id not in changes or not isinstance(item, dict):
                    raise StudioError(422, "A6 provenance contains an unknown line")
                generated_text = item.get("generated_text")
                generated_hash = item.get("generated_text_sha256")
                if not isinstance(generated_text, str) or not isinstance(generated_hash, str) or not _DIGEST_RE.match(generated_hash) or _sha256(generated_text.encode("utf-8")) != generated_hash:
                    raise StudioError(422, f"A6 provenance hash does not match generated text for {line_id}")
                edited = item.get("edited_in_backlot")
                if not isinstance(edited, bool) or edited != (changes[line_id] != generated_text):
                    raise StudioError(422, f"A6 provenance edit state does not match saved text for {line_id}")
                provenance_lines[line_id] = {
                    "generated_text": generated_text, "generated_text_sha256": generated_hash,
                    "edited_in_backlot": edited,
                }
        for line_id, translated_text in changes.items():
            raw = known[line_id]
            if translated_text:
                raw["translated_text"] = translated_text
            else:
                raw.pop("translated_text", None)
        if isinstance(translation_provenance, dict):
            metadata = dict(artifact.get("metadata") or {})
            metadata["production_translation"] = {
                "provider": "a6", "model": provenance_model,
                "source_digest": expected, "target_language": target_language,
                "reviewed_in_backlot": True, "saved_at": _now_iso(),
                "line_ids": sorted(changes), "lines": provenance_lines,
            }
            artifact["metadata"] = metadata
        if target_language:
            artifact["target_language"] = target_language
        else:
            artifact.pop("target_language", None)

        error = _validate_narration_artifact(artifact)
        if error:
            raise StudioError(
                422,
                f"updated narration artifact fails narration_lines schema: {error}",
            )
        encoded = json.dumps(artifact, indent=2, ensure_ascii=False).encode("utf-8")
        if len(encoded) > MAX_NARRATION_ARTIFACT_BYTES:
            raise StudioError(413, "updated narration artifact is too large")
        checkpoint_path = Path(project_dir) / "checkpoint_narration_lines.json"
        checkpoint = _load_json_limited(checkpoint_path, MAX_CHECKPOINT_BYTES)
        _atomic_write_bytes(path, encoded)
        if isinstance(checkpoint, dict):
            _synchronize_narration_checkpoint(Path(project_dir), artifact, encoded, "reviewed translation saved")
        result = get_narration(project_dir)
    result["saved_line_ids"] = sorted(changes)
    return result


def _refresh_narration_projection(project_dir: Path, artifact: dict) -> None:
    """Re-derive the readable narration projection after a translation save.

    If a bound narration document exists, save a new system-derived version so
    the projection reflects the current canonical artifact. The save marks the
    projection as draft (not synchronized) because the human has not reviewed
    the new revision yet.
    """
    project_dir = Path(project_dir)
    docs_root = _documents_root(project_dir)
    if not docs_root.is_dir():
        return
    tokens = _stage_document_tokens(NARRATION_STAGE)
    for entry_dir in sorted(docs_root.iterdir()):
        if not entry_dir.is_dir() or entry_dir.name.startswith((".", "_")):
            continue
        manifest = _load_json(entry_dir / "manifest.json")
        if not isinstance(manifest, dict):
            continue
        doc_id = entry_dir.name
        if _normalized_token(doc_id) not in tokens and _normalized_token(manifest.get("kind")) not in tokens:
            continue
        projection = _artifact_markdown("narration_lines", artifact)
        if not projection:
            continue
        versions = [v for v in (manifest.get("versions") or []) if isinstance(v, dict)]
        latest_version = max([int(v.get("version") or 0) for v in versions] or [0])
        latest = next((v for v in versions if v.get("version") == latest_version), None)
        try:
            save_document(project_dir, doc_id, {
                "content": projection,
                "title": manifest.get("title"),
                "kind": manifest.get("kind"),
                "note": "projection re-derived after reviewed translation save; review required",
                "artifact": artifact,
                "expected_version": latest_version,
                "expected_sha256": (latest or {}).get("sha256"),
            }, _system_rederivation=True)
        except StudioError:
            # If the document changed concurrently, append an invalidation
            # marker instead so the UI surfaces the stale projection.
            _append_projection_invalidation(project_dir, {
                "kind": "projection_draft_saved",
                "project_id": project_dir.name,
                "stage": NARRATION_STAGE,
                "doc_id": doc_id,
                "reason": "translation save could not re-derive projection; reload required",
                "recorded_at": _now_iso(),
            })


# ---------------------------------------------------------------------------
# Gate decisions (validated by lib.checkpoint, never a raw artifact write)
# ---------------------------------------------------------------------------

def _load_checkpoint_file(project_dir: Path, stage: str) -> Optional[dict]:
    data = _load_json(Path(project_dir) / f"checkpoint_{stage}.json")
    return data if isinstance(data, dict) else None


def _manifest_stage_gated(pipeline_type: Optional[str], stage: str) -> bool:
    if not pipeline_type or pipeline_type == "unknown":
        return False
    try:
        from lib.pipeline_loader import get_stage_human_approval_default, load_pipeline_readonly
        manifest = load_pipeline_readonly(pipeline_type)
        return bool(get_stage_human_approval_default(manifest, stage))
    except Exception:
        return False


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _selected_narration_evidence(project_dir: Path, artifact: dict) -> dict:
    project_dir = Path(project_dir)
    evidence = {}
    for position, raw in enumerate(artifact.get("lines") or []):
        if not isinstance(raw, dict):
            continue
        line_id = _narration_line_key(raw, position)
        index = _load_line_index(project_dir, line_id)
        selected_id = index.get("selected_take_id")
        selected = next((take for take in index.get("takes") or [] if take.get("take_id") == selected_id), None)
        if not isinstance(selected, dict):
            continue
        evidence[line_id] = {
            "take_id": selected.get("take_id"),
            "kind": selected.get("kind"),
            "sha256": selected.get("sha256"),
            "file": selected.get("file"),
            "provider": (selected.get("provenance") or {}).get("provider"),
            "narration_digest": (selected.get("provenance") or {}).get("narration_digest"),
            "transcript": selected.get("transcript"),
        }
    return evidence


def _validate_narration_readiness(project_dir: Path, checkpoint: dict) -> None:
    project_dir = Path(project_dir)
    simple = _simple_project(project_dir)
    artifact = (checkpoint.get("artifacts") or {}).get(NARRATION_STAGE)
    if not isinstance(artifact, dict):
        raise StudioError(409, "narration_lines checkpoint has no canonical artifact")
    state = _narration_artifact_state(project_dir)
    digest = state.get("digest") or ""
    if artifact != state.get("artifact"):
        raise StudioError(409, "narration artifact changed; reload before completing")
    missing: list[str] = []
    for raw in artifact.get("lines", []):
        if not isinstance(raw, dict):
            continue
        line_id = str(raw.get("line_id") or "")
        index = _load_line_index(project_dir, line_id)
        take_id = index.get("selected_take_id")
        selected = next((take for take in index.get("takes", []) if take.get("take_id") == take_id), None)
        transcript = selected.get("transcript") if isinstance(selected, dict) else None
        has_words = isinstance(transcript, dict) and any(
            isinstance(segment, dict) and isinstance(segment.get("words"), list) and segment["words"]
            for segment in transcript.get("segments", [])
        )
        recorded = isinstance(selected, dict) and selected.get("kind") == "recorded"
        synthetic = isinstance(selected, dict) and selected.get("kind") == "synthetic"
        if not selected or not (recorded or synthetic):
            missing.append(f"{line_id}: selected recorded or AI33 take")
            continue
        provenance = selected.get("provenance") if isinstance(selected.get("provenance"), dict) else {}
        generation_language = provenance.get("generation_language") or (
            "translation" if selected.get("language") and selected.get("language") != (raw.get("source_language") or artifact.get("source_language")) else "source"
        )
        selected_text = raw.get("source_text") if generation_language == "source" else raw.get("translated_text")
        if not str(selected_text or "").strip():
            missing.append(f"{line_id}: reviewed {generation_language} text")
            continue
        if generation_language == "translation":
            line_language = str(raw.get("language") or artifact.get("target_language") or selected.get("language") or "").strip()
            artifact_target = str(artifact.get("target_language") or "").strip()
            if not line_language or (artifact_target and line_language.lower() != artifact_target.lower()):
                missing.append(f"{line_id}: reviewed target narration language must match the selected target_language")
                continue
        if not has_words:
            missing.append(f"{line_id}: word-timed transcript")
        elif not isinstance(transcript, dict) or transcript.get("reviewed") is not True:
            missing.append(f"{line_id}: reviewed transcript evidence")
        elif recorded:
            if provenance.get("provider") != "local_recording":
                missing.append(f"{line_id}: local recording provenance")
            elif provenance.get("narration_digest") != digest:
                missing.append(f"{line_id}: take matches the current narration revision")
        elif selected.get("provenance", {}).get("provider") != "ai33":
            missing.append(f"{line_id}: AI33 provenance")
        elif selected.get("provenance", {}).get("narration_digest") != digest:
            missing.append(f"{line_id}: take matches the current narration revision")
        if isinstance(selected, dict):
            take_path = (_takes_root(project_dir) / line_storage_id(line_id) / str(selected.get("file") or "")).resolve()
            try:
                take_path.relative_to(_takes_root(project_dir).resolve())
                valid_file = take_path.is_file() and _file_sha256(take_path) == selected.get("sha256")
            except (ValueError, OSError):
                valid_file = False
            if not valid_file:
                missing.append(f"{line_id}: selected take file matches its digest")
    if missing:
        raise StudioError(409, "narration is not ready: " + "; ".join(missing[:8]))


def review_take_transcript(project_dir: Path, line_id: str, take_id: str, *, reviewed: bool = True, actor: str = "", expected_digest: Any = None) -> dict:
    """Explicitly mark a take's transcript evidence as reviewed.

    Automatic ASR transcription attaches word timings but leaves
    ``reviewed=False``. Narration readiness requires this explicit human
    review route before the gate can approve.
    """
    line_id = _require_line_id(line_id)
    take_id = _require_id(take_id, "take id")
    with _LOCK:
        _validate_simple_take_access(Path(project_dir), line_id, take_id, expected_digest)
        index = _load_line_index(Path(project_dir), line_id)
        take = next((item for item in index["takes"] if item.get("take_id") == take_id), None)
        if take is None:
            raise StudioError(404, f"unknown take: {take_id}")
        transcript = take.get("transcript")
        if not isinstance(transcript, dict):
            raise StudioError(409, "take has no transcript to review; transcribe it first")
        has_words = any(
            isinstance(segment, dict) and isinstance(segment.get("words"), list) and segment["words"]
            for segment in transcript.get("segments", [])
        )
        if reviewed and not has_words:
            raise StudioError(409, "transcript has no word timings to review")
        transcript["reviewed"] = bool(reviewed)
        transcript["reviewed_at"] = _now_iso()
        transcript["reviewed_by"] = _clean_text(actor, "actor", 120) or "local-user"
        index["updated_at"] = _now_iso()
        _atomic_write_json(_line_index_path(project_dir, line_id), index)
        _reopen_simple_narration_for_take_change(Path(project_dir), "narration transcript review changed")
    return list_line_takes(Path(project_dir), line_id)


def validate_narration_asset_handoff(project_dir: Path, handoff: dict) -> dict:
    """Validate a narration asset handoff against current Studio state.

    Production must reject missing or stale handoff evidence: the take must
    exist, match its recorded digest, belong to the current narration
    revision, carry reviewed transcript evidence, and reference a real
    consent decision.
    """
    project_dir = Path(project_dir)
    from lib.checkpoint import narration_confirmation_is_current
    pipeline_type = _project_pipeline_type(project_dir, _load_stage_checkpoints(project_dir))
    if not narration_confirmation_is_current(project_dir, pipeline_type):
        raise StudioError(409, "current explicit narration confirmation is required before narration audio enters production")
    if not isinstance(handoff, dict):
        raise StudioError(422, "narration_handoff must be an object")
    line_id = _require_line_id(handoff.get("line_id"))
    take_id = _require_id(handoff.get("take_id"), "take id")
    voice_id = _clean_text(handoff.get("voice_id"), "voice_id", 120)
    consent_id = _clean_text(handoff.get("consent_decision_id"), "consent_decision_id", 200)
    source_path = _clean_text(handoff.get("source_path"), "source_path", 500, required=True)
    expected_sha = _clean_text(handoff.get("sha256"), "sha256", 64, required=True)
    if not _DIGEST_RE.match(expected_sha):
        raise StudioError(422, "narration_handoff.sha256 must be a file digest")

    index = _load_line_index(project_dir, line_id)
    take = next((t for t in index.get("takes", []) if t.get("take_id") == take_id), None)
    if not isinstance(take, dict):
        raise StudioError(409, f"handoff references unknown take {take_id} for line {line_id}")
    kind = take.get("kind")
    if kind not in {"synthetic", "recorded"}:
        raise StudioError(409, f"handoff take {take_id} is not a supported narration take")
    provenance = take.get("provenance") if isinstance(take.get("provenance"), dict) else {}
    provider = provenance.get("provider")
    if kind == "synthetic" and provider != "ai33":
        raise StudioError(409, f"handoff take {take_id} lacks AI33 provenance")
    if kind == "recorded" and provider != "local_recording":
        raise StudioError(409, f"handoff take {take_id} lacks local recording provenance")
    if voice_id and provenance.get("voice_id") != voice_id:
        raise StudioError(409, f"handoff voice_id does not match take {take_id} provenance")
    voice_id = voice_id or _clean_text(provenance.get("voice_id"), "voice_id", 120) or "local-recording"
    if take.get("sha256") != expected_sha:
        raise StudioError(409, f"handoff sha256 does not match take {take_id} on disk")

    # Verify the file still exists and matches its digest.
    take_file = _takes_root(project_dir) / line_storage_id(line_id) / str(take.get("file") or "")
    if not take_file.is_file():
        raise StudioError(409, f"handoff take file is missing: {take_file.name}")
    if _file_sha256(take_file) != expected_sha:
        raise StudioError(409, f"handoff take file changed on disk: {take_file.name}")

    if index.get("selected_take_id") != take_id:
        raise StudioError(409, f"handoff take {take_id} is not selected for line {line_id}")

    # Verify the take belongs to the current narration revision.
    narration_state = _narration_artifact_state(project_dir)
    current_digest = narration_state.get("digest") or ""
    if provenance.get("narration_digest") != current_digest:
        raise StudioError(409, f"handoff take {take_id} was generated from a stale narration revision")

    # Verify transcript evidence was explicitly reviewed.
    transcript = take.get("transcript")
    if not isinstance(transcript, dict) or transcript.get("reviewed") is not True:
        raise StudioError(409, f"handoff take {take_id} transcript evidence is not reviewed")

    # AI33 takes require their exact consent decision; local recordings do not.
    if kind == "synthetic":
        if not consent_id:
            raise StudioError(422, "AI33 narration_handoff requires consent_decision_id")
        consent_path = studio_root(project_dir) / "narration_voice_consents.jsonl"
        consent_found = False
        try:
            with open(consent_path, encoding="utf-8", errors="replace") as handle:
                for raw in handle:
                    try:
                        entry = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(entry, dict) and entry.get("decision_id") == consent_id:
                        consent_found = True
                        if entry.get("narration_digest") != current_digest:
                            raise StudioError(409, f"handoff consent {consent_id} was recorded for a stale narration revision")
                        if line_id not in (entry.get("line_ids") or []):
                            raise StudioError(409, f"handoff consent {consent_id} does not cover line {line_id}")
                        break
        except OSError:
            pass
        if not consent_found:
            raise StudioError(409, f"handoff consent decision {consent_id} not found")

    return {
        "valid": True,
        "line_id": line_id,
        "take_id": take_id,
        "voice_id": voice_id,
        "consent_decision_id": consent_id,
        "sha256": expected_sha,
        "narration_digest": current_digest,
    }


def _project_relative_file(project_dir: Path, raw_path: Any) -> Path:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise StudioError(409, "the finished video path is missing")
    candidate = Path(raw_path).expanduser()
    if not candidate.is_absolute():
        candidate = Path(project_dir) / candidate
    try:
        resolved = candidate.resolve()
        resolved.relative_to(Path(project_dir).resolve())
    except (ValueError, OSError):
        raise StudioError(403, "the finished video path escapes the project directory")
    if not resolved.is_file():
        raise StudioError(409, "the finished video file is missing")
    if resolved.suffix.lower() not in EXPORT_VIDEO_EXTENSIONS:
        raise StudioError(409, "the finished review output is not a supported video")
    return resolved


def _finished_video_record(project_dir: Path) -> dict:
    project_dir = Path(project_dir)
    compose = _load_checkpoint_file(project_dir, "compose")
    if not isinstance(compose, dict) or compose.get("status") not in {"awaiting_human", "completed"}:
        raise StudioError(409, "compose must produce a finished-video review before it can be inspected")
    metadata = compose.get("metadata") if isinstance(compose.get("metadata"), dict) else {}
    if metadata.get("stale") is True:
        raise StudioError(409, "compose is stale; render and review the finished video again")
    artifacts = compose.get("artifacts") if isinstance(compose.get("artifacts"), dict) else {}
    render = artifacts.get("render_report")
    final = artifacts.get("final_review")
    if not isinstance(render, dict):
        render = _load_json_limited(project_dir / "artifacts" / "render_report.json", MAX_ARTIFACT_PREVIEW_BYTES)
    if not isinstance(final, dict):
        final = _load_json_limited(project_dir / "artifacts" / "final_review.json", MAX_ARTIFACT_PREVIEW_BYTES)
    if not isinstance(render, dict) or not isinstance(final, dict):
        raise StudioError(409, "compose must include its render report and final review")
    if final.get("status") != "pass":
        raise StudioError(409, "the final review must pass before finished-video export")
    video = _project_relative_file(project_dir, final.get("output_path"))
    actual = _file_sha256(video)
    declared = final.get("output_sha256")
    if not isinstance(declared, str) or not _DIGEST_RE.match(declared) or declared != actual:
        raise StudioError(409, "the finished video changed since its final review; render and review it again")
    outputs = render.get("outputs") if isinstance(render.get("outputs"), list) else []
    matching = []
    for output in outputs:
        if not isinstance(output, dict):
            continue
        try:
            candidate = _project_relative_file(project_dir, output.get("path"))
        except StudioError:
            continue
        if candidate == video:
            matching.append(output)
    if len(matching) != 1:
        raise StudioError(409, "the final review must reference exactly one render report output")
    output = matching[0]
    if output.get("sha256") not in (None, "", actual):
        raise StudioError(409, "the render report and final review identify different video bytes")
    probe = final.get("checks") if isinstance(final.get("checks"), dict) else {}
    technical = probe.get("technical_probe") if isinstance(probe.get("technical_probe"), dict) else {}
    output_probe = output.get("probe_evidence") if isinstance(output.get("probe_evidence"), dict) else {}
    from tools.video._shared import probe_output
    measured = probe_output(video)
    duration = output.get("duration_seconds") or technical.get("duration_seconds") or output_probe.get("duration_seconds") or measured.get("duration_seconds")
    resolution = output.get("resolution") or technical.get("resolution") or output_probe.get("resolution")
    if not resolution and measured.get("video_width") and measured.get("video_height"):
        resolution = f"{measured['video_width']}x{measured['video_height']}"
    has_audio = technical.get("has_audio")
    if has_audio is None:
        has_audio = output_probe.get("has_audio")
    if has_audio is None:
        has_audio = bool(output.get("audio_codec")) or None
    return {
        "path": video.relative_to(project_dir.resolve()).as_posix(),
        "name": video.name,
        "sha256": actual,
        "bytes": video.stat().st_size,
        "duration_seconds": duration,
        "resolution": resolution,
        "has_audio": has_audio,
        "render_report_sha256": _canonical_json_digest(render),
        "final_review_sha256": _canonical_json_digest(final),
    }


def _finished_video_fingerprint_records(project_dir: Path, stage: str) -> list[dict]:
    if stage != "compose" or (_load_checkpoint_file(Path(project_dir), stage) or {}).get("pipeline_type") != "openmontage-studio":
        return []
    try:
        return [_finished_video_record(Path(project_dir))]
    except StudioError as exc:
        return [{"error": exc.detail}]


def _verified_confirmed_narration_handoff(project_dir: Path) -> dict:
    project_dir = Path(project_dir)
    state = _narration_artifact_state(project_dir)
    if not state["present"]:
        raise StudioError(409, "confirmed narration artifact is missing")
    artifact = state["artifact"]
    digest = state["digest"]
    assets = _load_json_limited(project_dir / "artifacts" / "asset_manifest.json", MAX_ARTIFACT_PREVIEW_BYTES)
    assets_checkpoint = _load_checkpoint_file(project_dir, "assets") or {}
    if not isinstance(assets, dict):
        assets = (assets_checkpoint.get("artifacts") or {}).get("asset_manifest")
    if not isinstance(assets, dict):
        raise StudioError(409, "confirmed narration requires a current asset manifest handoff")
    metadata = assets.get("metadata") if isinstance(assets.get("metadata"), dict) else {}
    handoff = metadata.get("narration_handoff") if isinstance(metadata.get("narration_handoff"), dict) else {}
    if handoff.get("narration_artifact_digest") != digest:
        raise StudioError(409, "asset narration handoff is stale; materialize the confirmed narration again")
    rows = handoff.get("lines") if isinstance(handoff.get("lines"), list) else []
    by_line = {str(row.get("line_id")): row for row in rows if isinstance(row, dict)}
    evidence = []
    for position, line in enumerate(artifact.get("lines") or []):
        if not isinstance(line, dict):
            continue
        line_id = _narration_line_key(line, position)
        row = by_line.get(line_id)
        if not isinstance(row, dict):
            raise StudioError(409, f"confirmed narration line {line_id} has no asset handoff")
        index = _load_line_index(project_dir, line_id)
        take_id = index.get("selected_take_id")
        take = next((item for item in index.get("takes", []) if item.get("take_id") == take_id), None)
        if not isinstance(take, dict) or row.get("take_id") != take_id:
            raise StudioError(409, f"confirmed narration line {line_id} does not reference its selected take")
        validation = validate_narration_asset_handoff(project_dir, {
            "line_id": line_id,
            "take_id": take_id,
            "voice_id": row.get("voice_id"),
            "consent_decision_id": row.get("consent_decision_id") or row.get("decision_id"),
            "source_path": row.get("take_source_path") or row.get("source_path"),
            "sha256": row.get("take_sha256") or take.get("sha256"),
        })
        raw_asset_path = row.get("asset_path")
        if not isinstance(raw_asset_path, str) or not raw_asset_path.strip():
            raise StudioError(409, f"confirmed narration asset path is missing for line {line_id}")
        asset_path = (project_dir / raw_asset_path).resolve()
        try:
            asset_path.relative_to(project_dir.resolve())
        except ValueError:
            raise StudioError(403, f"confirmed narration asset escapes the project: {line_id}") from None
        if not asset_path.is_file():
            raise StudioError(409, f"confirmed narration asset is missing for line {line_id}")
        copy_sha = _clean_text(row.get("copy_sha256"), "copy_sha256", 64, required=True)
        if _file_sha256(asset_path) != copy_sha:
            raise StudioError(409, f"confirmed narration asset changed for line {line_id}")
        evidence.append({**validation, "asset_path": asset_path.relative_to(project_dir.resolve()).as_posix(), "asset_sha256": copy_sha})
    if not evidence:
        raise StudioError(409, "confirmed narration has no production audio evidence")
    return {"narration_artifact_digest": digest, "lines": evidence}


def verify_compose_export_authorization(project_dir: Path, video_path: str, receipt_id: Optional[str] = None) -> dict:
    project_dir = Path(project_dir)
    from lib.checkpoint import narration_confirmation_is_current
    pipeline_type = _project_pipeline_type(project_dir, _load_stage_checkpoints(project_dir))
    if not narration_confirmation_is_current(project_dir, pipeline_type):
        raise StudioError(409, "current explicit narration confirmation is required in Narration Studio before render or export")
    checkpoint = _load_checkpoint_file(project_dir, "compose")
    if not isinstance(checkpoint, dict):
        raise StudioError(409, "a Compose checkpoint is required before local export")
    if checkpoint.get("pipeline_type") == "openmontage-simple":
        from lib.checkpoint import CheckpointValidationError, validate_checkpoint

        try:
            validate_checkpoint(checkpoint)
        except CheckpointValidationError as exc:
            raise StudioError(409, f"the simple Compose checkpoint is invalid: {exc}") from exc
        if receipt_id is not None:
            raise StudioError(409, "simple local export uses its final review, not a Compose approval receipt")
        if (
            checkpoint.get("status") != "completed"
            or checkpoint.get("human_approval_required") is not False
            or checkpoint.get("human_approved") is not False
        ):
            raise StudioError(409, "the simple Compose stage must complete without approval before local export")
        metadata = checkpoint.get("metadata") if isinstance(checkpoint.get("metadata"), dict) else {}
        if metadata.get("stale") is True:
            raise StudioError(409, "the simple Compose review is stale; render and review the video again")
        artifacts = checkpoint.get("artifacts") if isinstance(checkpoint.get("artifacts"), dict) else {}
        for name in ("render_report", "final_review"):
            inline = artifacts.get(name)
            if not isinstance(inline, dict):
                raise StudioError(409, f"the simple Compose checkpoint must include {name}")
            standalone = _load_json_limited(project_dir / "artifacts" / f"{name}.json", MAX_ARTIFACT_PREVIEW_BYTES)
            if not isinstance(standalone, dict):
                raise StudioError(409, f"the standalone {name} is missing or invalid")
            if _canonical_json_digest(standalone) != _canonical_json_digest(inline):
                raise StudioError(409, f"the standalone {name} differs from the completed Compose checkpoint")
        expected = _finished_video_record(project_dir)
        video = _project_relative_file(project_dir, video_path)
        if video.relative_to(project_dir.resolve()).as_posix() != expected["path"]:
            raise StudioError(409, "local export must use the exact finally reviewed video")
        verification = verify_reviewed_export_digest(project_dir, str(video), expected["sha256"])
        narration_handoff = _verified_confirmed_narration_handoff(project_dir)
        return {
            "required": True,
            "pipeline_type": "openmontage-simple",
            "stage": "compose",
            "finished_video": expected,
            "source": verification,
            "narration_handoff": narration_handoff,
        }
    if checkpoint.get("pipeline_type") != "openmontage-studio":
        return {"required": False}
    receipt = _latest_approval_receipt(project_dir, "compose")
    if not isinstance(receipt_id, str) or not _DIGEST_RE.match(receipt_id) or not receipt or receipt.get("receipt_id") != receipt_id:
        raise StudioError(409, "the current Compose approval receipt id is required before local export")
    if not approval_is_current(project_dir, "compose", checkpoint):
        raise StudioError(409, "the finished video needs a current Compose approval before local export")
    expected = _finished_video_record(project_dir)
    video = _project_relative_file(project_dir, video_path)
    if video.relative_to(project_dir.resolve()).as_posix() != expected["path"]:
        raise StudioError(409, "local export must use the exact finished video that was inspected")
    verification = verify_reviewed_export_digest(project_dir, str(video), expected["sha256"])
    narration_handoff = _verified_confirmed_narration_handoff(project_dir)
    return {
        "required": True,
        "pipeline_type": "openmontage-studio",
        "receipt_id": (receipt or {}).get("receipt_id"),
        "stage": "compose",
        "finished_video": expected,
        "source": verification,
        "narration_handoff": narration_handoff,
    }


def verify_reviewed_export_digest(project_dir: Path, export_path: str, expected_sha256: str) -> dict:
    """Verify a file matches the reviewed digest before local export.

    Rejects changed or replaced reviewed files. Returns probe evidence on
    success.
    """
    project_dir = Path(project_dir)
    if not _DIGEST_RE.match(expected_sha256 or ""):
        raise StudioError(422, "expected_sha256 must be a file digest")
    candidate = Path(export_path)
    if not candidate.is_absolute():
        candidate = project_dir / export_path
    try:
        resolved = candidate.resolve()
        resolved.relative_to(project_dir.resolve())
    except (ValueError, OSError):
        raise StudioError(403, "export path escapes the project directory")
    if not resolved.is_file():
        raise StudioError(409, "reviewed export file is missing")
    actual = _file_sha256(resolved)
    if actual != expected_sha256:
        raise StudioError(409, "reviewed file changed since approval; re-review before export")
    return {
        "path": str(resolved.relative_to(project_dir.resolve())),
        "sha256": actual,
        "bytes": resolved.stat().st_size,
        "verified_at": _now_iso(),
    }


def _normalized_token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(value or "").strip().lower()).strip("-")


def _stage_document_tokens(stage: str) -> set[str]:
    """Canonical and public aliases accepted for a stage document."""
    tokens = {_normalized_token(stage)}
    for name in STAGE_ARTIFACTS.get(stage, []):
        tokens.add(_normalized_token(name))
    tokens.update(
        token for token, alias_stage in DOCUMENT_STAGE_ALIASES.items()
        if alias_stage == stage
    )
    tokens.discard("")
    return tokens


def _bound_documents(project_dir: Path, stage: str, checkpoint: dict) -> list[dict]:
    """Digest the versioned Backlot documents that belong to this stage.

    The checkpoint's artifact map only covers what the agent embedded (or the
    path string it wrote, which names no content). A gate reviewer also reads
    the versioned document Backlot renders, so bind its latest version bytes —
    content, version number, and digest — into the review fingerprint.

    Mapping is by document ``kind`` or ``doc_id`` against the stage name and
    its declared artifact names (``script``, ``scene_plan``,
    ``narration_lines``, ``research_brief``, ...). A checkpoint may instead
    name the exact documents in ``metadata.studio_documents`` when a pipeline
    uses an unusual id or kind.
    """
    metadata = checkpoint.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    explicit = metadata.get("studio_documents")
    explicit_ids: Optional[set[str]] = None
    if isinstance(explicit, list):
        explicit_ids = {
            item.strip()
            for item in explicit
            if isinstance(item, str) and item.strip()
        }

    tokens = _stage_document_tokens(stage)
    root = _documents_root(project_dir)
    if not root.is_dir():
        return []

    bound: list[dict] = []
    for entry_dir in sorted(root.iterdir()):
        if not entry_dir.is_dir() or entry_dir.name.startswith((".", "_")):
            continue
        doc_id = entry_dir.name
        manifest = _load_json(entry_dir / "manifest.json")
        if not isinstance(manifest, dict):
            continue
        matched = (
            doc_id in explicit_ids
            if explicit_ids is not None
            else (
                _normalized_token(doc_id) in tokens
                or _normalized_token(manifest.get("kind")) in tokens
            )
        )
        if not matched:
            continue
        versions = [v for v in (manifest.get("versions") or []) if isinstance(v, dict)]
        latest_version = manifest.get("latest_version")
        entry = next((v for v in versions if v.get("version") == latest_version), None)
        if entry is None and versions:
            entry = versions[-1]
        record: dict[str, Any] = {
            "doc_id": doc_id,
            "kind": manifest.get("kind") or "doc",
            "latest_version": entry.get("version") if entry else latest_version,
            "declared_sha256": entry.get("sha256") if entry else None,
            "bytes": entry.get("bytes") if entry else None,
        }
        version_file = entry_dir / str((entry or {}).get("file") or "")
        try:
            if version_file.is_file() and entry is not None:
                record["sha256"] = _file_sha256(version_file)
            else:
                record["missing"] = True
        except OSError:
            record["unreadable"] = True
        bound.append(record)
        if len(bound) >= MAX_BOUND_DOCUMENTS:
            break
    return bound


def _artifact_file_digests(project_dir: Path, artifacts: Any) -> list[dict]:
    """Digest artifact values stored as paths, since a path string is not content."""
    if not isinstance(artifacts, dict):
        return []
    project_root = Path(project_dir).resolve()
    bound: list[dict] = []
    for name in sorted(artifacts.keys()):
        value = artifacts.get(name)
        if not isinstance(value, str) or not value.strip():
            continue
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = Path(project_dir) / value
        try:
            resolved = candidate.resolve()
            resolved.relative_to(project_root)
        except (ValueError, OSError):
            continue
        record: dict[str, Any] = {"artifact": name, "path": value}
        try:
            if resolved.is_file() and resolved.stat().st_size <= MAX_FINGERPRINT_FILE_BYTES:
                record["sha256"] = _file_sha256(resolved)
            elif resolved.is_file():
                record["oversize"] = True
            else:
                record["missing"] = True
        except OSError:
            record["unreadable"] = True
        bound.append(record)
    return bound


def _canonical_stage_artifact_digests(project_dir: Path, stage: str, artifacts: Any) -> list[dict]:
    """Digest canonical artifact files the stage gate is actually reviewing.

    ``narration_lines`` may reach a checkpoint only as a path string or not at
    all, so the gate must bind the canonical file Backlot edits directly. An
    in-Studio translation save then invalidates that review fingerprint.
    """
    bound: list[dict] = []
    names = set(STAGE_ARTIFACTS.get(stage, []))
    if isinstance(artifacts, dict):
        names.update(artifacts.keys())
    for name in sorted(names):
        path = Path(project_dir) / "artifacts" / f"{name}.json"
        record: dict[str, Any] = {
            "artifact": name,
            "path": f"artifacts/{name}.json",
        }
        try:
            if path.is_file() and path.stat().st_size <= MAX_FINGERPRINT_FILE_BYTES:
                record["sha256"] = _file_sha256(path)
            elif path.is_file():
                record["oversize"] = True
            elif name in (artifacts or {}):
                record["missing"] = True
            else:
                continue
        except OSError:
            record["unreadable"] = True
        bound.append(record)
    return bound


def checkpoint_fingerprint(checkpoint: Optional[dict], project_dir: Optional[Path] = None) -> str:
    """Stable identity for the exact review a decision is answering.

    Binds an approval to the checkpoint revision on screen — timestamp plus a
    canonical hash of the artifact map — and, when a project directory is
    given, to the Backlot document versions, path-string artifact files, and
    canonical narration_lines file that belong to that stage. If the agent
    rewrites the checkpoint, a bound document, or the narration lines between
    render and click, the fingerprint changes and the write is rejected as
    stale.
    """
    if not isinstance(checkpoint, dict):
        return ""
    material: dict[str, Any] = {
        "stage": checkpoint.get("stage"),
        "status": checkpoint.get("status"),
        "timestamp": checkpoint.get("timestamp"),
        "artifacts": checkpoint.get("artifacts"),
    }
    if project_dir is not None:
        stage = str(checkpoint.get("stage") or "")
        binding: dict[str, Any] = {
            "fingerprint_version": FINGERPRINT_VERSION,
            "stage": stage,
            "status": checkpoint.get("status"),
            "timestamp": checkpoint.get("timestamp"),
            "artifacts": checkpoint.get("artifacts"),
            "documents": _bound_documents(project_dir, stage, checkpoint),
            "artifact_files": _artifact_file_digests(project_dir, checkpoint.get("artifacts")),
            "canonical_artifacts": _canonical_stage_artifact_digests(
                project_dir, stage, checkpoint.get("artifacts")
            ),
            "finished_video": _finished_video_fingerprint_records(project_dir, stage),
        }
        checkpoint_path = Path(project_dir) / f"checkpoint_{stage}.json"
        try:
            if checkpoint_path.is_file():
                binding["checkpoint_file_sha256"] = _file_sha256(checkpoint_path)
        except OSError:
            binding["checkpoint_file_unreadable"] = True
        material = binding
    encoded = json.dumps(
        material,
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return _sha256(encoded.encode("utf-8"))


def _proposal_runtime_review(proposal: Any) -> dict:
    if not isinstance(proposal, dict):
        return {"render_runtime": None, "candidate_runtime": None, "runtime_options": []}
    plan = proposal.get("production_plan")
    plan = plan if isinstance(plan, dict) else {}
    runtime = plan.get("render_runtime")
    metadata = proposal.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    review = metadata.get("runtime_review")
    review = review if isinstance(review, dict) else {}
    candidate = review.get("candidate_runtime")
    presentation = review.get("presentation")
    presentation = presentation if isinstance(presentation, dict) else {}
    options = [
        runtime_name for runtime_name in RENDER_RUNTIMES
        if isinstance(presentation.get(runtime_name), dict)
        and presentation[runtime_name].get("available") is True
    ]
    return {
        "render_runtime": runtime if isinstance(runtime, str) and runtime else None,
        "candidate_runtime": candidate if isinstance(candidate, str) and candidate else None,
        "runtime_options": options,
    }


def _append_runtime_decision(updated: dict, selected_runtime: str, review_fingerprint: str) -> None:
    current = updated.get("decision_log")
    if not isinstance(current, dict) or not isinstance(current.get("decisions"), list):
        return
    pending = []
    for decision in current["decisions"]:
        if not isinstance(decision, dict):
            continue
        if (
            decision.get("category") != "render_runtime_selection"
            or decision.get("stage") != "proposal"
            or decision.get("selected") != "pending"
            or not isinstance(decision.get("subject"), str)
            or not decision.get("subject")
        ):
            continue
        options = decision.get("options_considered")
        if isinstance(options, list) and any(
            isinstance(option, dict) and option.get("option_id") == selected_runtime
            for option in options
        ):
            pending.append(decision)
    subjects = {decision["subject"] for decision in pending}
    if len(subjects) != 1:
        return
    subject = subjects.pop()
    previous = next(
        decision for decision in reversed(current["decisions"])
        if isinstance(decision, dict)
        and decision.get("category") == "render_runtime_selection"
        and decision.get("subject") == subject
    )
    if previous.get("selected") == selected_runtime and previous.get("user_approved") is True:
        return
    options = previous.get("options_considered")
    if not isinstance(options, list) or not any(
        isinstance(option, dict) and option.get("option_id") == selected_runtime
        for option in options
    ):
        return
    proposal = updated.get("proposal_packet")
    proposal_metadata = proposal.get("metadata") if isinstance(proposal, dict) else None
    runtime_review = proposal_metadata.get("runtime_review") if isinstance(proposal_metadata, dict) else None
    presentation = runtime_review.get("presentation") if isinstance(runtime_review, dict) else None
    presentation = presentation if isinstance(presentation, dict) else {}
    revised_options = []
    for original in options:
        if not isinstance(original, dict) or not isinstance(original.get("option_id"), str):
            return
        option = copy.deepcopy(original)
        option_id = option["option_id"]
        if option_id == selected_runtime:
            option.pop("rejected_because", None)
        else:
            runtime_presentation = presentation.get(option_id)
            unavailable = isinstance(runtime_presentation, dict) and runtime_presentation.get("available") is False
            unavailable_reason = runtime_presentation.get("rejected_because") if unavailable else None
            existing_reason = option.get("rejected_because")
            stale_human_option = isinstance(existing_reason, str) and "not rejected by the agent as a human option" in existing_reason.lower()
            if unavailable and isinstance(unavailable_reason, str) and unavailable_reason:
                option["rejected_because"] = unavailable_reason
            elif not isinstance(existing_reason, str) or not existing_reason or stale_human_option:
                option["rejected_because"] = (
                    "runtime not available on this machine" if unavailable else
                    f"Superseded by explicitly approved {selected_runtime} through Backlot Studio proposal approval."
                )
        revised_options.append(option)
    decision_id = f"studio-runtime-{review_fingerprint}"
    if any(isinstance(item, dict) and item.get("decision_id") == decision_id for item in current["decisions"]):
        return
    decision = {
        "decision_id": decision_id,
        "stage": "proposal",
        "category": previous.get("category"),
        "subject": subject,
        "options_considered": revised_options,
        "selected": selected_runtime,
        "reason": f"Explicitly selected and approved as {selected_runtime} through Backlot Studio proposal approval for review {review_fingerprint}; other proposal choices are unchanged.",
        "user_visible": True,
        "user_approved": True,
        "confidence": 1.0,
    }
    updated["decision_log"] = dict(current, decisions=[*current["decisions"], decision])


def pending_review(project_dir: Path, stage: Optional[str] = None) -> Optional[dict]:
    """The gate awaiting human review, with the fingerprint of that revision.

    ``stage`` binds the answer to the stage the board is actually showing, so
    two awaiting checkpoints cannot disagree between board and Studio. Empty
    when no gated checkpoint is in ``awaiting_human`` state.
    """
    for path in sorted(Path(project_dir).glob("checkpoint_*.json")):
        checkpoint = _load_json(path)
        if not isinstance(checkpoint, dict) or checkpoint.get("status") != "awaiting_human":
            continue
        checkpoint_stage = checkpoint.get("stage") or path.stem[len("checkpoint_"):]
        if stage and checkpoint_stage != stage:
            continue
        metadata = checkpoint.get("metadata") if isinstance(checkpoint.get("metadata"), dict) else {}
        if metadata.get("optional_branch") == "not_selected":
            continue
        if not _manifest_stage_gated(checkpoint.get("pipeline_type"), checkpoint_stage):
            continue
        artifacts = checkpoint.get("artifacts") if isinstance(checkpoint.get("artifacts"), dict) else {}
        review = {
            "stage": checkpoint_stage,
            "pipeline_type": checkpoint.get("pipeline_type"),
            "timestamp": checkpoint.get("timestamp"),
            "artifacts": list(artifacts.keys()),
            "documents": _bound_documents(project_dir, checkpoint_stage, checkpoint),
            "fingerprint_version": FINGERPRINT_VERSION,
            "review_fingerprint": checkpoint_fingerprint(checkpoint, project_dir),
        }
        if checkpoint_stage == "proposal" and checkpoint.get("pipeline_type") != "openmontage-studio":
            review.update(_proposal_runtime_review(artifacts.get("proposal_packet")))
        return review
    return None



def _gate_log_entry(
    stage: str,
    action: str,
    status: str,
    feedback: str,
    actor: str,
    fingerprint: str,
    *,
    project_id: str = "",
    documents: Optional[list[dict]] = None,
    artifacts: Optional[list[dict]] = None,
) -> dict:
    entry = {
        "decided_at": _now_iso(),
        "project_id": project_id,
        "stage": stage,
        "action": action,
        "checkpoint_status": status,
        "feedback": feedback,
        "actor": actor,
        "review_fingerprint": fingerprint,
        "documents": documents or [],
        "artifacts": artifacts or [],
    }
    if action == "approve":
        entry["receipt_type"] = "backlot-studio-approval-v1"
    return entry


def _approved_artifact_records(project_dir: Path, stage: str, artifacts: dict) -> list[dict]:
    records: list[dict] = []
    for name, value in artifacts.items():
        if not isinstance(value, dict):
            continue
        record = {"name": name, "sha256": _canonical_json_digest(value)}
        path = Path(project_dir) / "artifacts" / f"{name}.json"
        if path.is_file():
            current = _load_json_limited(path, MAX_ARTIFACT_PREVIEW_BYTES)
            if isinstance(current, dict):
                record["sha256"] = _canonical_json_digest(current)
                record["file_sha256"] = _file_sha256(path)
        records.append(record)
    return records


def record_gate_decision(
    project_dir: Path,
    stage: str,
    action: str,
    feedback: str,
    expected_fingerprint: Optional[str] = None,
    *,
    actor: str = "local-user",
    render_runtime: Any = None,
    finished_video_played: bool = False,
    finished_video_sha256: Optional[str] = None,
) -> dict:
    stage = _require_stage(stage)
    if action not in ("approve", "request_changes"):
        raise StudioError(422, "action must be 'approve' or 'request_changes'")
    if render_runtime is not None and not (stage == "proposal" and action == "approve"):
        raise StudioError(422, "A renderer can be selected only when approving a proposal")
    if (finished_video_played or finished_video_sha256 is not None) and not (stage == "compose" and action == "approve"):
        raise StudioError(422, "Finished-video playback is recorded only with Compose approval")
    if finished_video_sha256 is not None and (not isinstance(finished_video_sha256, str) or not _DIGEST_RE.match(finished_video_sha256)):
        raise StudioError(422, "finished_video_sha256 must be the digest of the video that finished playing")
    feedback = _clean_text(feedback, "feedback", MAX_NOTE_CHARS)
    if action == "request_changes" and not feedback:
        raise StudioError(422, "feedback is required when requesting changes")

    with _LOCK:
        checkpoint = _load_checkpoint_file(project_dir, stage)
        if checkpoint is None:
            raise StudioError(404, f"no checkpoint for stage: {stage}")
        status = checkpoint.get("status")
        if status != "awaiting_human":
            raise StudioError(409, f"stage is not awaiting review (status: {status})")
        pipeline_type = checkpoint.get("pipeline_type")
        if not _manifest_stage_gated(pipeline_type, stage):
            raise StudioError(409, f"stage {stage} is not a human approval gate in pipeline {pipeline_type}")
        if stage == "compose" and pipeline_type == "openmontage-studio" and action == "approve" and finished_video_played is not True:
            raise StudioError(409, "Play the finished video before approving it for local export")

        # Bind the decision to the review the UI actually rendered. A missing
        # fingerprint is refused rather than trusted: approving blind is the
        # exact stale-review defect this guard exists to prevent. The
        # fingerprint covers the checkpoint revision, the stage's bound Backlot
        # document versions, and any artifact stored by path.
        fingerprint = checkpoint_fingerprint(checkpoint, project_dir)
        expected = (expected_fingerprint or "").strip()
        if not expected:
            raise StudioError(422, "review_fingerprint is required")
        if expected != fingerprint:
            raise StudioError(
                409,
                "this review is stale — the checkpoint or a bound document changed "
                "since the page loaded; reload and review again",
            )

        bound_documents = _bound_documents(project_dir, stage, checkpoint)
        if action == "approve" and pipeline_type == "openmontage-studio":
            required_documents = [item for item in bound_documents if item.get("doc_id")]
            if stage == "compose":
                document_tokens = set()
                for item in required_documents:
                    document_tokens.add(_normalized_token(item.get("doc_id")))
                    document_tokens.add(_normalized_token(item.get("kind")))
                if not {"render-report", "final-review"}.issubset(document_tokens):
                    raise StudioError(409, "open and review both the render report and final review documents before finished-video approval")
            if not required_documents:
                raise StudioError(409, "a versioned Studio document must be loaded and reviewed before approval")
            for bound_document in required_documents:
                manifest = _read_doc_manifest(project_dir, str(bound_document["doc_id"]))
                latest = next((item for item in (manifest or {}).get("versions", []) if item.get("version") == bound_document.get("latest_version")), None)
                if not latest:
                    raise StudioError(409, "the reviewed document version is unavailable; reload before approval")
                canonical_now = _canonical_document_artifact(project_dir, str(bound_document["doc_id"]), manifest or {})
                if canonical_now:
                    derived = _artifact_markdown(canonical_now["name"], canonical_now["artifact"])
                    version_file = _doc_dir(project_dir, str(bound_document["doc_id"])) / str(latest.get("file") or "")
                    try:
                        reviewed_source = version_file.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        raise StudioError(409, "the reviewed document file is unreadable; reload before approval")
                    if derived and reviewed_source.strip() != derived.strip():
                        raise StudioError(409, "the readable projection no longer matches the current canonical artifact; re-derive and review again before approval")
                    if latest.get("projection_status") != "synchronized":
                        raise StudioError(409, "the reviewed document projection must be synchronized with canonical JSON before approval")
            for name, value in (checkpoint.get("artifacts") or {}).items():
                if not isinstance(value, dict):
                    continue
                path = Path(project_dir) / "artifacts" / f"{name}.json"
                standalone = _load_json_limited(path, MAX_ARTIFACT_PREVIEW_BYTES)
                if isinstance(standalone, dict) and standalone != value:
                    raise StudioError(
                        409,
                        f"canonical artifact {name} changed since review; reload the latest revision before approval",
                    )
        if action == "request_changes":
            entry = _gate_log_entry(
                stage, action, "awaiting_human", feedback, actor, fingerprint,
                project_id=Path(project_dir).name, documents=bound_documents,
                artifacts=_approved_artifact_records(Path(project_dir), stage, checkpoint.get("artifacts") or {}),
            )
            _append_gate_log(project_dir, entry)
            return {
                "stage": stage,
                "action": action,
                "status": "awaiting_human",
                "human_approved": False,
                "timestamp": checkpoint.get("timestamp"),
                "review_fingerprint": fingerprint,
                "gate_log": entry,
            }

        studio_finished_video = stage == "compose" and checkpoint.get("pipeline_type") == "openmontage-studio"
        finished_video = _finished_video_record(Path(project_dir)) if studio_finished_video and action == "approve" else None
        if studio_finished_video and finished_video_played is not True:
            raise StudioError(409, "Play the finished video before approving it for local export")
        if finished_video is not None:
            if not isinstance(finished_video_sha256, str) or finished_video_sha256 != finished_video["sha256"]:
                raise StudioError(409, "Play the current finished video through to the end before approving it for local export")
            finished_video["played"] = True
            finished_video["played_sha256"] = finished_video_sha256
            finished_video["played_at"] = _now_iso()

        if stage == NARRATION_STAGE and _manifest_stage_gated(pipeline_type, stage):
            _validate_narration_readiness(Path(project_dir), checkpoint)

        artifacts = checkpoint.get("artifacts")
        if not isinstance(artifacts, dict):
            raise StudioError(409, "checkpoint has no artifact map to approve")
        updated = {name: value for name, value in artifacts.items()}
        selected_runtime = None
        if stage == "proposal" and pipeline_type != "openmontage-studio":
            proposal = updated.get("proposal_packet")
            if not isinstance(proposal, dict):
                raise StudioError(409, "proposal packet is not inline JSON; approve it in chat")
            proposal = json.loads(json.dumps(proposal))
            runtime_review = _proposal_runtime_review(proposal)
            existing_runtime = runtime_review["render_runtime"]
            if existing_runtime:
                if render_runtime is not None:
                    raise StudioError(422, "This proposal already has a locked renderer")
                selected_runtime = existing_runtime
            else:
                options = runtime_review["runtime_options"]
                labels = {"remotion": "Remotion", "hyperframes": "HyperFrames", "ffmpeg": "FFmpeg"}
                available = ", ".join(labels[name] for name in options)
                if not isinstance(render_runtime, str) or not render_runtime:
                    if available:
                        raise StudioError(422, f"Choose an available renderer: {available}.")
                    raise StudioError(422, "Choose a renderer after recording an available option for this proposal.")
                if render_runtime not in options:
                    selected = labels.get(render_runtime, "That renderer")
                    if available:
                        raise StudioError(422, f"{selected} is not available for this proposal. Choose: {available}.")
                    raise StudioError(422, f"{selected} is not available for this proposal; no renderer has been recorded as available.")
                selected_runtime = render_runtime
                plan = proposal.get("production_plan")
                if not isinstance(plan, dict):
                    raise StudioError(409, "proposal packet has no production_plan")
                plan["render_runtime"] = selected_runtime
            artifact_metadata = proposal.get("metadata")
            artifact_metadata = dict(artifact_metadata) if isinstance(artifact_metadata, dict) else {}
            recorded_review = artifact_metadata.get("runtime_review")
            if isinstance(recorded_review, dict):
                recorded_review = dict(recorded_review)
                recorded_review["approved_runtime"] = selected_runtime
                recorded_review["render_runtime_locked"] = True
                recorded_review["status"] = "approved_backlot_studio"
                recorded_review["approved_value_statement"] = f"Approved runtime: {selected_runtime}; locked by Backlot Studio proposal approval."
                artifact_metadata["runtime_review"] = recorded_review
            selection_state = artifact_metadata.get("selection_state")
            if isinstance(selection_state, dict):
                artifact_metadata["selection_state"] = dict(selection_state, render_runtime=selected_runtime)
            if artifact_metadata:
                proposal["metadata"] = artifact_metadata
            approval = proposal.get("approval")
            if not isinstance(approval, dict):
                approval = {}
            approval["status"] = "approved_with_changes" if feedback else "approved"
            if feedback:
                approval["user_notes"] = feedback
            else:
                notes = approval.get("user_notes")
                if isinstance(notes, str):
                    approval["user_notes"] = notes.replace(
                        "No approval or runtime selection has been recorded.",
                        f"Render runtime {selected_runtime} approved through Backlot Studio; other proposal choices are unchanged.",
                    )
            proposal["approval"] = approval
            updated["proposal_packet"] = proposal

        from lib.checkpoint import CheckpointValidationError, write_checkpoint
        metadata = checkpoint.get("metadata")
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        if stage == "proposal" and pipeline_type != "openmontage-studio":
            proposal_metadata = updated["proposal_packet"].get("metadata") or {}
            recorded_review = proposal_metadata.get("runtime_review")
            if isinstance(recorded_review, dict):
                metadata["runtime_review"] = dict(recorded_review)
                metadata["candidate_runtime"] = recorded_review.get("candidate_runtime")
                metadata["approved_runtime"] = selected_runtime
                metadata["render_runtime_unset"] = False
                metadata["approval_status"] = updated["proposal_packet"]["approval"]["status"]
                metadata.pop("known_approval_route_conflict", None)
            if "approved_runtime" in metadata:
                metadata["approved_runtime"] = selected_runtime
            selection_state = metadata.get("selection_state")
            if isinstance(selection_state, dict):
                metadata["selection_state"] = dict(selection_state, render_runtime=selected_runtime)
            _append_runtime_decision(updated, selected_runtime, fingerprint)
        metadata["approval_recorded_via"] = "backlot-studio gate decision"
        for key in ("stale", "stale_reason", "stale_cause", "stale_document"):
            metadata.pop(key, None)
        try:
            path = write_checkpoint(
                Path(project_dir).parent,
                Path(project_dir).name,
                stage,
                "completed",
                updated,
                pipeline_type=pipeline_type,
                style_playbook=checkpoint.get("style_playbook"),
                checkpoint_policy=checkpoint.get("checkpoint_policy") or "guided",
                human_approval_required=True,
                human_approved=True,
                review=checkpoint.get("review"),
                cost_snapshot=checkpoint.get("cost_snapshot"),
                metadata=metadata,
            )
        except CheckpointValidationError as exc:
            raise StudioError(409, str(exc)) from exc
        except (OSError, ValueError) as exc:
            raise StudioError(500, f"checkpoint write failed: {exc}") from exc

        for name, value in updated.items():
            if isinstance(value, dict):
                _atomic_write_json(Path(project_dir) / "artifacts" / f"{name}.json", value)
        approved_documents = bound_documents
        if stage == "proposal" and pipeline_type != "openmontage-studio":
            proposal_name = next((name for name in STAGE_ARTIFACTS.get(stage, []) if name in updated), "proposal_packet")
            projection = _artifact_markdown(proposal_name, updated[proposal_name])
            bound = next((item for item in bound_documents if item.get("doc_id")), None)
            if bound and projection:
                saved_proposal = save_document(project_dir, str(bound["doc_id"]), {
                    "content": projection,
                    "title": "Proposal",
                    "kind": "proposal",
                    "note": "readable projection re-derived after Studio approval",
                    "artifact": updated[proposal_name],
                    "expected_version": bound.get("latest_version"),
                    "expected_sha256": bound.get("sha256"),
                }, _system_rederivation=True)
                approved_documents = _bound_documents(project_dir, stage, _load_checkpoint_file(project_dir, stage))
                bound_document = next((item for item in approved_documents if item.get("doc_id") == bound["doc_id"]), None)
                if bound_document:
                    approved_documents = [dict(item, latest_version=saved_proposal["version"], sha256=saved_proposal["sha256"]) if item.get("doc_id") == bound["doc_id"] else item for item in approved_documents]
        artifact_records = _approved_artifact_records(Path(project_dir), stage, updated)
        entry = _gate_log_entry(
            stage, action, "completed", feedback, actor, fingerprint,
            project_id=Path(project_dir).name, documents=approved_documents,
            artifacts=artifact_records,
        )
        entry["checkpoint_file"] = Path(path).name
        entry["approved_fingerprint"] = checkpoint_fingerprint(_load_checkpoint_file(project_dir, stage), project_dir)
        if finished_video is not None:
            entry["finished_video"] = finished_video
        bound_document = next((item for item in approved_documents if item.get("doc_id")), None)
        document = None
        if bound_document:
            document = dict(bound_document)
            document["version"] = bound_document.get("latest_version")
        artifact = next((item for item in artifact_records if item.get("name") == "proposal_packet"), None) if stage == "proposal" else next((item for item in artifact_records if item.get("name")), None)
        receipt = dict(entry)
        receipt["document"] = document
        receipt["artifact"] = artifact
        material = json.dumps(receipt, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
        receipt["receipt_id"] = _sha256(material)
        entry["receipt_id"] = receipt["receipt_id"]
        entry["document"] = document
        entry["artifact"] = artifact
        _append_gate_log(project_dir, entry)
        _append_projection_invalidation(project_dir, {
            "kind": "approval_recorded", "project_id": Path(project_dir).name,
            "stage": stage, "receipt_id": receipt["receipt_id"],
            "checkpoint_timestamp": (_load_checkpoint_file(project_dir, stage) or {}).get("timestamp"),
            "recorded_at": entry["decided_at"],
        })
        return {
            "stage": stage,
            "action": action,
            "status": "completed",
            "human_approved": True,
            "timestamp": entry["decided_at"],
            "review_fingerprint": fingerprint,
            "gate_log": entry,
            "receipt": receipt,
        }

# ---------------------------------------------------------------------------
# Progress: manifest-derived step tracker for the Studio Progress tab
#
# The board already derives a stage rail (backlot.state). Studio uses the same
# truth plus small, read-only artifact previews. This reads the project
# manifest via lib.pipeline_loader, the per-stage checkpoint files, and
# artifacts/*.json; it writes nothing and never changes a manifest or schema.
# ---------------------------------------------------------------------------

def _pipeline_label(pipeline_type: str) -> str:
    labels = {
        "openmontage-studio": "OpenMontage Studio",
        "openmontage-simple": "OpenMontage Simple",
    }
    return labels.get(pipeline_type) or pipeline_type or "unknown"


def _stage_label(stage: str) -> str:
    return STAGE_LABELS.get(stage) or str(stage).replace("_", " ").title()


def _artifact_label(name: str) -> str:
    return ARTIFACT_LABELS.get(name) or str(name).replace("_", " ").title()


def _clip_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _progress_document_ref(doc_id: str, manifest: Optional[dict]) -> dict:
    """Small, tokenless reference to one versioned Studio document.

    The Studio page opens a document by hitting the guarded API with its
    header token; the reference carries no URL and no token, so it is safe in
    the aggregate payload.
    """
    if not isinstance(manifest, dict):
        return {
            "doc_id": doc_id,
            "title": doc_id.replace("-", " ").title()[:MAX_DOC_REF_TITLE_CHARS],
            "kind": "doc",
            "latest_version": 0,
            "updated_at": None,
            "available": False,
        }
    title = _clip_text(manifest.get("title") or doc_id, MAX_DOC_REF_TITLE_CHARS)
    latest = manifest.get("latest_version") or 0
    version = int(latest) if isinstance(latest, int) and not isinstance(latest, bool) else 0
    updated = manifest.get("updated_at")
    latest_entry = next(
        (v for v in (manifest.get("versions") or [])
         if isinstance(v, dict) and v.get("version") == version),
        {},
    )
    return {
        "doc_id": doc_id,
        "title": title,
        "kind": _clip_text(manifest.get("kind") or "doc", MAX_KIND_CHARS),
        "canonical_stage": _document_stage(doc_id, manifest),
        "latest_version": max(0, version),
        "latest_sha256": latest_entry.get("sha256"),
        "projection_status": latest_entry.get("projection_status") or "draft",
        "artifact_digest": latest_entry.get("artifact_digest"),
        "updated_at": _clip_text(updated, MAX_TIME_CHARS) or None,
        "available": version > 0,
    }


def _document_index(project_dir: Path) -> list[tuple[str, dict]]:
    """Every readable document manifest, loaded once per aggregate call."""
    root = _documents_root(project_dir)
    if not root.is_dir():
        return []
    out: list[tuple[str, dict]] = []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return []
    for entry_dir in entries[:MAX_PROGRESS_DOC_SCAN]:
        if not entry_dir.is_dir() or entry_dir.name.startswith((".", "_")):
            continue
        if not _DOC_ID_RE.match(entry_dir.name):
            continue
        manifest = _load_json_limited(entry_dir / "manifest.json", MAX_DOC_BYTES)
        if isinstance(manifest, dict):
            out.append((entry_dir.name, manifest))
    return out


def _documents_for_stage(
    stage: str,
    checkpoint: Optional[dict],
    document_index: list[tuple[str, dict]],
) -> list[dict]:
    """Versioned Studio documents this stage produced (bounded)."""
    explicit_ids: Optional[set[str]] = None
    if isinstance(checkpoint, dict):
        metadata = checkpoint.get("metadata")
        explicit = (metadata or {}).get("studio_documents") if isinstance(metadata, dict) else None
        if isinstance(explicit, list):
            ids = {
                item.strip()
                for item in explicit
                if isinstance(item, str) and item.strip()
            }
            # An empty list means "not declared", not "bind nothing".
            if ids:
                explicit_ids = ids
    tokens = _stage_document_tokens(stage)
    found: list[dict] = []
    for doc_id, manifest in document_index:
        matched = (
            doc_id in explicit_ids
            if explicit_ids is not None
            else (
                _normalized_token(doc_id) in tokens
                or _normalized_token(manifest.get("kind")) in tokens
            )
        )
        if not matched:
            continue
        ref = _progress_document_ref(doc_id, manifest)
        if ref["available"]:
            found.append(ref)
        if len(found) >= MAX_STAGE_DOCUMENTS:
            break
    found.sort(key=lambda d: str(d.get("updated_at") or ""), reverse=True)
    return found


def _resolve_checkpoint_artifact(project_dir: Path, value: Any) -> tuple[Any, bool]:
    """Resolve an inline artifact or a bounded path reference.

    Older checkpoints may store a project-relative path instead of inline JSON.
    Paths are followed only inside the project (same rule as
    ``backlot.state._resolve_artifact``) and only under a size cap, so the
    progress aggregate cannot be made to read arbitrary or huge files.
    """
    if isinstance(value, str) and value:
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = Path(project_dir) / value
        try:
            candidate.resolve().relative_to(Path(project_dir).resolve())
        except (ValueError, OSError):
            return None, True
        return _load_json_limited(candidate, MAX_ARTIFACT_PREVIEW_BYTES), True
    return value, False


def _artifact_markdown(name: str, artifact: dict) -> str:
    lines: list[str] = []
    title = artifact.get("title")
    if isinstance(title, str) and title.strip():
        lines.extend([f"# {title.strip()}", ""])
    if name == "research_brief":
        summary = artifact.get("research_summary")
        if isinstance(summary, str) and summary.strip():
            lines.extend([summary.strip(), ""])
        sources = artifact.get("sources")
        if isinstance(sources, list) and sources:
            lines.extend(["## Sources", ""])
            for src in sources[:20]:
                if isinstance(src, dict):
                    label = src.get("title") or src.get("url") or src.get("name") or "Source"
                    lines.extend([f"- {label}", ""])
                elif isinstance(src, str):
                    lines.extend([f"- {src}", ""])
        angles = artifact.get("angles_discovered")
        if isinstance(angles, list) and angles:
            lines.extend(["## Angles discovered", ""])
            for angle in angles[:20]:
                if isinstance(angle, str):
                    lines.extend([f"- {angle}", ""])
                elif isinstance(angle, dict):
                    lines.extend([f"- {angle.get('title') or angle.get('angle') or json.dumps(angle)}", ""])
    elif name == "script":
        total = artifact.get("total_duration_seconds")
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            lines.extend([f"**Duration:** {total} seconds", ""])
        for section in artifact.get("sections") or []:
            if not isinstance(section, dict):
                continue
            label = section.get("label") or section.get("id") or "Section"
            lines.extend([f"## {label}", ""])
            text = section.get("text")
            if isinstance(text, str) and text.strip():
                lines.extend([text.strip(), ""])
            source_ref = section.get("source_ref")
            if isinstance(source_ref, str) and source_ref.strip():
                lines.extend([f"**Source:** `{source_ref.strip()}`", ""])
    elif name == "narration_lines":
        source_language = artifact.get("source_language")
        target_language = artifact.get("target_language")
        lines.extend([f"**Source language:** {source_language or 'en'}", ""])
        if target_language:
            lines.extend([f"**Translation language:** {target_language}", ""])
        for line in artifact.get("lines") or []:
            if not isinstance(line, dict):
                continue
            line_id = line.get("line_id") or "line"
            lines.extend([f"## `{line_id}`", ""])
            source_text = line.get("source_text")
            if isinstance(source_text, str) and source_text.strip():
                lines.extend([f"**Source (read-only):** {source_text.strip()}", ""])
            translated_text = line.get("translated_text")
            if isinstance(translated_text, str) and translated_text.strip():
                lines.extend([f"**Reviewed translation:** {translated_text.strip()}", ""])
    elif name == "scene_plan":
        scenes = artifact.get("scenes")
        if isinstance(scenes, list):
            lines.extend([f"**Scenes:** {len(scenes)}", ""])
            for scene in scenes:
                if not isinstance(scene, dict):
                    continue
                scene_id = scene.get("id") or "scene"
                scene_type = scene.get("type") or ""
                lines.extend([f"## {scene_id} ({scene_type})", ""])
                desc = scene.get("description")
                if isinstance(desc, str) and desc.strip():
                    lines.extend([desc.strip(), ""])
                start = scene.get("start_seconds")
                end = scene.get("end_seconds")
                if isinstance(start, (int, float)) and isinstance(end, (int, float)):
                    lines.extend([f"**Timing:** {start}s – {end}s", ""])
                line_ids = scene.get("narration_line_ids")
                if isinstance(line_ids, list) and line_ids:
                    lines.extend([f"**Narration lines:** {', '.join(f'`{lid}`' for lid in line_ids)}", ""])
    elif name == "asset_manifest":
        assets = artifact.get("assets")
        if isinstance(assets, list):
            lines.extend([f"**Assets:** {len(assets)}", ""])
            for asset in assets[:50]:
                if not isinstance(asset, dict):
                    continue
                asset_id = asset.get("id") or "asset"
                asset_type = asset.get("type") or ""
                scene_id = asset.get("scene_id") or ""
                lines.extend([f"- `{asset_id}` ({asset_type})" + (f" → scene `{scene_id}`" if scene_id else ""), ""])
        total_cost = artifact.get("total_cost_usd")
        if isinstance(total_cost, (int, float)):
            lines.extend([f"**Total cost:** ${total_cost:.2f}", ""])
    elif name == "edit_decisions":
        cuts = artifact.get("cuts")
        if isinstance(cuts, list):
            lines.extend([f"**Cuts:** {len(cuts)}", ""])
            for cut in cuts[:50]:
                if isinstance(cut, dict):
                    desc = cut.get("description") or cut.get("id") or "cut"
                    lines.extend([f"- {desc}", ""])
        runtime = artifact.get("render_runtime")
        if isinstance(runtime, str) and runtime:
            lines.extend([f"**Render runtime:** {runtime}", ""])
    elif name == "render_report":
        outputs = artifact.get("outputs")
        if isinstance(outputs, list):
            for output in outputs:
                if not isinstance(output, dict):
                    continue
                path = output.get("path") or "output"
                lines.extend([f"## {path}", ""])
                fmt = output.get("format")
                resolution = output.get("resolution")
                duration = output.get("duration_seconds")
                sha = output.get("sha256")
                if fmt:
                    lines.extend([f"**Format:** {fmt}", ""])
                if resolution:
                    lines.extend([f"**Resolution:** {resolution}", ""])
                if isinstance(duration, (int, float)):
                    lines.extend([f"**Duration:** {duration}s", ""])
                if isinstance(sha, str):
                    lines.extend([f"**SHA-256:** `{sha}`", ""])
        warnings = artifact.get("warnings")
        if isinstance(warnings, list) and warnings:
            lines.extend(["## Warnings", ""])
            for warning in warnings:
                lines.extend([f"- {warning}", ""])
    elif name == "final_review":
        status = artifact.get("status")
        if isinstance(status, str):
            lines.extend([f"**Status:** {status}", ""])
        output_path = artifact.get("output_path")
        if isinstance(output_path, str):
            lines.extend([f"**Output:** `{output_path}`", ""])
        output_sha = artifact.get("output_sha256")
        if isinstance(output_sha, str):
            lines.extend([f"**SHA-256:** `{output_sha}`", ""])
        issues = artifact.get("issues_found")
        if isinstance(issues, list) and issues:
            lines.extend(["## Issues found", ""])
            for issue in issues:
                lines.extend([f"- {issue}", ""])
    elif name == "publish_log":
        entries = artifact.get("entries")
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                platform = entry.get("platform") or "unknown"
                status = entry.get("status") or ""
                lines.extend([f"## {platform} — {status}", ""])
                export_path = entry.get("export_path")
                if isinstance(export_path, str):
                    lines.extend([f"**Export:** `{export_path}`", ""])
                source_sha = entry.get("source_sha256")
                if isinstance(source_sha, str):
                    lines.extend([f"**Source SHA-256:** `{source_sha}`", ""])
    elif name == "proposal_packet":
        selected = artifact.get("selected_concept")
        selected_id = selected.get("concept_id") if isinstance(selected, dict) else None
        for concept in artifact.get("concept_options") or []:
            if not isinstance(concept, dict):
                continue
            suffix = " — selected" if concept.get("id") == selected_id else ""
            lines.extend([f"## {concept.get('title') or concept.get('id')}{suffix}", ""])
            for key, label in (("hook", "Hook"), ("core_message", "Core message"), ("visual_approach", "Visual approach")):
                value = concept.get(key)
                if isinstance(value, str) and value.strip():
                    lines.extend([f"**{label}:** {value.strip()}", ""])
        plan = artifact.get("production_plan")
        if isinstance(plan, dict):
            runtime = plan.get("render_runtime")
            if isinstance(runtime, str) and runtime:
                lines.extend([f"**Render runtime:** {runtime}", ""])
        approval = artifact.get("approval")
        if isinstance(approval, dict) and approval.get("status"):
            lines.extend([f"**Approval:** {approval['status']}", ""])
    projection = "\n".join(lines).strip()
    encoded = projection.encode("utf-8")
    if len(encoded) > MAX_ARTIFACT_MARKDOWN_CHARS:
        projection = encoded[:MAX_ARTIFACT_MARKDOWN_CHARS].decode("utf-8", errors="ignore")
        projection += "\n\n[Projection truncated for display. The complete canonical JSON is preserved in this version's JSON sidecar.]"
    return projection


def _export_media(project_dir: Path, artifact: dict) -> list[dict]:
    """Discover playable files only inside export paths recorded by publish_log."""
    project_root = Path(project_dir).resolve()
    entries = artifact.get("entries")
    if not isinstance(entries, list):
        return []
    media: dict[str, dict] = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("status") != "exported":
            continue
        export_path = entry.get("export_path")
        if not isinstance(export_path, str) or not export_path.strip():
            continue
        candidate = Path(export_path).expanduser()
        if not candidate.is_absolute():
            candidate = project_root / candidate
        try:
            resolved = candidate.resolve()
            resolved.relative_to(project_root)
        except (ValueError, OSError):
            continue
        if resolved.is_file():
            files = [resolved] if resolved.suffix.lower() in EXPORT_VIDEO_EXTENSIONS else []
        elif resolved.is_dir():
            try:
                files = []
                scanned = 0
                for path in resolved.rglob("*"):
                    scanned += 1
                    if scanned > MAX_EXPORT_MEDIA_SCAN:
                        break
                    try:
                        if path.is_file() and path.suffix.lower() in EXPORT_VIDEO_EXTENSIONS:
                            files.append(path)
                    except OSError:
                        continue
                    if len(files) >= MAX_EXPORT_MEDIA_FILES:
                        break
                files.sort(key=lambda path: path.as_posix())
            except OSError:
                continue
        else:
            continue
        for path in files:
            try:
                relative = path.resolve().relative_to(project_root).as_posix()
                stat = path.stat()
            except (ValueError, OSError):
                continue
            if relative not in media and len(media) < MAX_EXPORT_MEDIA_FILES:
                media[relative] = {
                    "path": relative,
                    "name": path.name,
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                }
    return sorted(media.values(), key=lambda item: item["path"])


def _artifact_preview(name: str, artifact: Any, project_dir: Optional[Path] = None) -> dict:
    """A bounded title/summary/counts/readable view of one artifact."""
    preview: dict[str, Any] = {"name": name, "label": _artifact_label(name)}
    if isinstance(artifact, str):
        preview["source"] = "path"
        return preview
    if not isinstance(artifact, dict):
        preview["source"] = "unknown"
        return preview

    title = ""
    for key in ("title", "topic", "name"):
        value = artifact.get(key)
        if isinstance(value, str) and value.strip():
            title = value
            break
    if not title and name == "proposal_packet":
        selected = artifact.get("selected_concept")
        if isinstance(selected, dict):
            concept_id = selected.get("concept_id")
            if isinstance(concept_id, str) and concept_id:
                title = f"Concept {concept_id}"
                for option in artifact.get("concept_options") or []:
                    if isinstance(option, dict) and option.get("id") == concept_id:
                        option_title = option.get("title")
                        if isinstance(option_title, str) and option_title.strip():
                            title = option_title
                        break
    if title:
        preview["title"] = _clip_text(title, MAX_PREVIEW_TITLE_CHARS)

    summary = ""
    if name == "research_brief":
        summary = _clip_text(artifact.get("research_summary") or "", MAX_PREVIEW_SUMMARY_CHARS)
        if not summary:
            landscape = artifact.get("landscape")
            if isinstance(landscape, dict):
                existing = landscape.get("existing_content")
                if isinstance(existing, list):
                    summary = f"{len(existing)} existing pieces mapped"
    elif name == "proposal_packet":
        selected = artifact.get("selected_concept")
        if isinstance(selected, dict):
            summary = _clip_text(selected.get("rationale") or "", MAX_PREVIEW_SUMMARY_CHARS)
        if not summary:
            plan = artifact.get("production_plan")
            if isinstance(plan, dict):
                runtime = plan.get("render_runtime")
                if isinstance(runtime, str) and runtime:
                    summary = f"Selected runtime: {runtime}"
    elif name == "script":
        title_value = artifact.get("title")
        title_text = _clip_text(title_value, MAX_PREVIEW_SUMMARY_CHARS) if isinstance(title_value, str) else ""
        total = _as_number(artifact.get("total_duration_seconds"))
        duration = f"{round(total, 1)}s target" if total is not None else ""
        summary = " · ".join(part for part in (title_text, duration) if part)
    elif name == "decision_log":
        decisions = artifact.get("decisions")
        if isinstance(decisions, list) and decisions:
            latest = decisions[-1]
            if isinstance(latest, dict):
                summary = _clip_text(
                    str(latest.get("subject") or latest.get("category") or ""),
                    MAX_PREVIEW_SUMMARY_CHARS,
                )
    elif name == "final_review":
        status = artifact.get("status")
        if isinstance(status, str) and status:
            summary = f"Status: {status}"
    if summary:
        preview["summary"] = summary

    counts: dict[str, int] = {}
    def add_count(key: str, value: Any) -> None:
        if len(counts) >= MAX_PREVIEW_COUNTS:
            return
        if isinstance(value, list):
            counts[key] = len(value)
        elif isinstance(value, dict):
            counts[key] = len(value)

    if name == "research_brief":
        add_count("data_points", artifact.get("data_points"))
        add_count("angles", artifact.get("angles_discovered"))
        add_count("sources", artifact.get("sources"))
    elif name == "proposal_packet":
        add_count("concepts", artifact.get("concept_options"))
        cost = artifact.get("cost_estimate")
        if isinstance(cost, dict):
            total = _as_number(cost.get("total_estimated_usd"))
            if total is not None:
                preview["estimated_usd"] = round(total, 2)
            add_count("cost_items", cost.get("line_items"))
    elif name == "script":
        add_count("sections", artifact.get("sections"))
    elif name == "scene_plan":
        add_count("scenes", artifact.get("scenes"))
    elif name == "narration_lines":
        add_count("lines", artifact.get("lines"))
        source_language = artifact.get("source_language")
        if isinstance(source_language, str) and source_language:
            preview["source_language"] = source_language[:40]
        target_language = artifact.get("target_language")
        if isinstance(target_language, str) and target_language:
            preview["target_language"] = target_language[:40]
    elif name == "asset_manifest":
        add_count("assets", artifact.get("assets"))
        total = _as_number(artifact.get("total_cost_usd"))
        if total is not None:
            preview["estimated_usd"] = round(total, 2)
    elif name == "edit_decisions":
        add_count("cuts", artifact.get("cuts"))
    elif name == "decision_log":
        add_count("decisions", artifact.get("decisions"))
    elif name == "publish_log":
        add_count("entries", artifact.get("entries"))
    if counts:
        preview["counts"] = counts
    markdown = _artifact_markdown(name, artifact)
    if markdown:
        preview["markdown"] = markdown
    if name == "publish_log" and project_dir is not None:
        preview["export_media"] = _export_media(Path(project_dir), artifact)
    preview["sha256"] = _canonical_json_digest(artifact)
    return preview


def _load_standalone_artifacts(project_dir: Path) -> dict[str, Any]:
    """artifacts/*.json keyed by artifact name (bounded, defensive).

    Only files whose stem matches a registered artifact name are read, so a
    hand-dropped file cannot inject an arbitrary key or an unbounded payload.
    """
    out: dict[str, Any] = {}
    art_dir = Path(project_dir) / "artifacts"
    if not art_dir.is_dir():
        return out
    try:
        entries = sorted(art_dir.glob("*.json"))
    except OSError:
        return out
    allowed = set(STAGE_ARTIFACTS_ALL)
    for path in entries[:MAX_ARTIFACT_FILES_SCAN]:
        name = path.stem
        if name not in allowed:
            continue
        try:
            if not path.is_file() or path.stat().st_size > MAX_ARTIFACT_PREVIEW_BYTES:
                continue
        except OSError:
            continue
        data = _load_json(path)
        if isinstance(data, dict):
            out[name] = data
    return out


def _load_stage_checkpoints(project_dir: Path) -> dict[str, dict]:
    """checkpoint_<stage>.json per stage (bounded; malformed files skipped)."""
    out: dict[str, dict] = {}
    try:
        paths = sorted(Path(project_dir).glob("checkpoint_*.json"))
    except OSError:
        return out
    for path in paths[:MAX_PROGRESS_STAGES]:
        stage = path.stem[len("checkpoint_"):]
        if not _STAGE_RE.match(stage):
            continue
        data = _load_json_limited(path, MAX_CHECKPOINT_BYTES)
        if isinstance(data, dict):
            out[stage] = data
    return out


def _manifest_stages(pipeline_type: str) -> list[dict]:
    """Ordered stage defs (name/gated/produces) from the manifest, or fallback.

    Reuses ``backlot.state``'s manifest cache so the board rail and the Studio
    tracker read the same fields from the same parse.
    """
    if pipeline_type and pipeline_type != "unknown":
        try:
            from backlot.state import _load_pipeline_meta
            meta = _load_pipeline_meta(pipeline_type)
            stages = [
                {
                    "name": stage["name"],
                    "gated": bool(stage.get("gated")),
                    "optional": bool(stage.get("optional")),
                    "produces": [
                        str(name) for name in (stage.get("produces") or [])
                        if isinstance(name, str) and name
                    ],
                }
                for stage in meta.get("stages", [])
                if isinstance(stage, dict) and stage.get("name")
            ]
            if stages:
                return stages
        except Exception:
            pass
    # Same fallback rail the board uses, so an unknown pipeline still shows a
    # familiar step list instead of nothing.
    try:
        from backlot.state import FALLBACK_STAGES
        names = list(FALLBACK_STAGES)
    except Exception:
        names = list(STAGE_ARTIFACTS)
    return [
        {"name": name, "gated": False, "optional": False, "produces": []}
        for name in names
    ]


def _project_pipeline_type(project_dir: Path, checkpoints: dict[str, dict]) -> str:
    marker = _load_json_limited(Path(project_dir) / "project.json", 64 * 1024)
    pipeline_type = marker.get("pipeline_type") if isinstance(marker, dict) else None
    if isinstance(pipeline_type, str) and pipeline_type:
        return pipeline_type
    for checkpoint in checkpoints.values():
        value = checkpoint.get("pipeline_type")
        if isinstance(value, str) and value and value != "unknown":
            return value
    return "unknown"


def _stage_status(checkpoint: Optional[dict]) -> str:
    if not isinstance(checkpoint, dict):
        return "pending"
    status = checkpoint.get("status")
    return status if isinstance(status, str) and status else "pending"


def _bounded_partial_progress(partial: Any) -> Optional[dict]:
    """Flatten heartbeat metadata into a few short scalar fields.

    The setup skill writes ``metadata.partial_progress`` (step + updated_at and
    occasionally counters). Only scalars survive, clipped, so a hand-written
    checkpoint cannot inflate the polled aggregate.
    """
    if not isinstance(partial, dict):
        return None
    out: dict[str, Any] = {}
    for key, value in list(partial.items())[:MAX_PARTIAL_FIELDS]:
        if not isinstance(key, str) or not key or len(key) > 40:
            continue
        if isinstance(value, bool) or isinstance(value, (int, float)):
            out[key] = value
        elif isinstance(value, str):
            out[key] = _clip_text(value, MAX_PARTIAL_VALUE_CHARS)
        elif isinstance(value, (list, dict)):
            # Aggregate detail (scene ids, counters) becomes a count.
            out[f"{key}_count"] = len(value)
    return out or None


def _first_applicable_incomplete_stage(stages: list[dict]) -> Optional[dict]:
    return next((
        stage for stage in stages
        if stage["status"] != "completed"
        and not (stage.get("optional_branch") == "not_selected" and stage["name"] != NARRATION_STAGE)
        and stage.get("approval_status") != "not_selected"
    ), None)


def _next_action_text(stages: list[dict], awaiting: Optional[dict]) -> str:
    if (awaiting is not None
            and awaiting.get("optional_branch") != "not_selected"
            and awaiting.get("approval_status") != "not_selected"):
        label = _stage_label(awaiting["name"])
        return (
            f"Waiting for you: review the {label.lower()} checkpoint in "
            "the panel above, then approve it or request changes."
        )
    for stage in stages:
        if (stage["status"] == "failed"
                and stage.get("optional_branch") != "not_selected"
                and stage.get("approval_status") != "not_selected"):
            return (
                f"The {_stage_label(stage['name']).lower()} stage failed. "
                "Check the error, then ask your agent to retry the stage."
            )
    active = _first_applicable_incomplete_stage(stages)
    if active is None:
        return "Every stage is complete. Review the local export."
    name = active["name"]
    label = _stage_label(name)
    if name == NARRATION_STAGE:
        return "Open Narration Studio and explicitly confirm the current narration before scene planning, rendering, or export can continue."
    if active["status"] == "in_progress":
        return f"Your agent is working on {label.lower()} in the same conversation. This page updates as it finishes."
    return (
        f"Next step: continue at {label.lower()} in the same `/openmontage-video` conversation; "
        "this page updates as each stage finishes."
    )


def _latest_approval_receipt(project_dir: Path, stage: str) -> Optional[dict]:
    entries = [
        entry for entry in read_gate_log(project_dir, limit=200)
        if entry.get("stage") == stage and entry.get("action") == "approve" and entry.get("receipt_id")
    ]
    return entries[-1] if entries else None


def _receipt_is_current(
    project_dir: Path,
    stage: str,
    checkpoint: Optional[dict],
    receipt: Optional[dict],
    standalone: dict[str, Any],
) -> bool:
    if not isinstance(receipt, dict) or not isinstance(checkpoint, dict):
        return False
    if checkpoint.get("status") != "completed" or checkpoint.get("human_approved") is not True:
        return False
    approved_fingerprint = receipt.get("approved_fingerprint")
    if not approved_fingerprint or checkpoint_fingerprint(checkpoint, project_dir) != approved_fingerprint:
        return False
    current_documents = {
        item.get("doc_id"): item for item in _bound_documents(project_dir, stage, checkpoint)
    }
    for bound in receipt.get("documents") or []:
        if not isinstance(bound, dict):
            return False
        current = current_documents.get(bound.get("doc_id"))
        if not current or current.get("latest_version") != bound.get("latest_version") or current.get("sha256") != bound.get("sha256"):
            return False
    artifacts = checkpoint.get("artifacts") if isinstance(checkpoint.get("artifacts"), dict) else {}
    for bound in receipt.get("artifacts") or []:
        if not isinstance(bound, dict):
            return False
        name = bound.get("name")
        current = standalone.get(name) or artifacts.get(name)
        if not isinstance(current, dict) or _canonical_json_digest(current) != bound.get("sha256"):
            return False
    if stage == "compose" and (_load_checkpoint_file(project_dir, stage) or {}).get("pipeline_type") == "openmontage-studio":
        approved_video = receipt.get("finished_video")
        if not isinstance(approved_video, dict) or not approved_video.get("played") is True:
            return False
        try:
            current_video = _finished_video_record(project_dir)
        except StudioError:
            return False
        for key in ("path", "sha256", "render_report_sha256", "final_review_sha256"):
            if current_video.get(key) != approved_video.get(key):
                return False
    return True


def approval_receipt_is_current(project_dir: Path, stage: str, receipt_id: str) -> bool:
    if stage not in {"script", "compose"} or not isinstance(receipt_id, str) or not _DIGEST_RE.match(receipt_id):
        return False
    receipt = _latest_approval_receipt(Path(project_dir), stage)
    return bool(
        receipt
        and receipt.get("receipt_id") == receipt_id
        and approval_is_current(Path(project_dir), stage)
    )


def approval_is_current(project_dir: Path, stage: str, checkpoint: Optional[dict] = None) -> bool:
    """Authorization check: a completed Studio gate authorizes downstream work
    only when a current immutable receipt binds the exact reviewed revision.

    Receiptless legacy checkpoints (``human_approved=True`` with no Studio
    receipt) remain visible in the UI as ``legacy`` display state but must not
    authorize downstream advancement — they fail closed here.
    """
    project_dir = Path(project_dir)
    checkpoint = checkpoint or _load_checkpoint_file(project_dir, stage)
    if not isinstance(checkpoint, dict) or checkpoint.get("status") != "completed" or checkpoint.get("human_approved") is not True:
        return False
    metadata = checkpoint.get("metadata") if isinstance(checkpoint.get("metadata"), dict) else {}
    if metadata.get("stale") is True or _active_projection_invalidation(project_dir, stage, checkpoint):
        return False
    if checkpoint.get("pipeline_type") == "openmontage-studio":
        receipt = _latest_approval_receipt(project_dir, stage)
        if not receipt:
            return False
        standalone: dict[str, Any] = {}
        for name in STAGE_ARTIFACTS.get(stage, []):
            artifact = _load_json_limited(project_dir / "artifacts" / f"{name}.json", MAX_ARTIFACT_PREVIEW_BYTES)
            if isinstance(artifact, dict):
                standalone[name] = artifact
        return _receipt_is_current(project_dir, stage, checkpoint, receipt, standalone)
    receipt = _latest_approval_receipt(project_dir, stage)
    if not receipt:
        return True
    standalone: dict[str, Any] = {}
    for name in STAGE_ARTIFACTS.get(stage, []):
        artifact = _load_json_limited(project_dir / "artifacts" / f"{name}.json", MAX_ARTIFACT_PREVIEW_BYTES)
        if isinstance(artifact, dict):
            standalone[name] = artifact
    return _receipt_is_current(project_dir, stage, checkpoint, receipt, standalone)


def get_progress(project_dir: Path) -> dict:
    """Manifest-derived step tracker with small artifact/document summaries.

    Reads the project manifest, checkpoint files, standalone artifacts, and the
    versioned Studio documents. Writes nothing; every list and preview is bound
    so a polled aggregate cannot grow without limit.
    """
    project_dir = Path(project_dir)
    checkpoints = _load_stage_checkpoints(project_dir)
    pipeline_type = _project_pipeline_type(project_dir, checkpoints)
    stage_defs = _manifest_stages(pipeline_type)[:MAX_PROGRESS_STAGES]
    standalone = _load_standalone_artifacts(project_dir)
    simple = pipeline_type == "openmontage-simple"
    canonical_documents = _canonical_document_descriptors(project_dir) if simple else []
    simple_document_views = list_documents(project_dir) if simple else []
    document_index = _document_index(project_dir)

    awaiting_stage: Optional[str] = None
    stage_views: list[dict] = []
    from lib.checkpoint import narration_confirmation_is_current
    narration_current = narration_confirmation_is_current(project_dir, pipeline_type)
    stage_names = [stage.get("name") for stage in stage_defs]
    narration_index = stage_names.index(NARRATION_STAGE) if NARRATION_STAGE in stage_names else -1

    for stage_index, stage_def in enumerate(stage_defs):
        name = stage_def["name"]
        downstream_of_unconfirmed_narration = narration_index >= 0 and stage_index > narration_index and not narration_current
        checkpoint = checkpoints.get(name)
        status = _stage_status(checkpoint)
        stage_gated = bool(stage_def.get("gated"))
        legacy_ungated = False
        if (
            pipeline_type == "openmontage-studio"
            and status == "awaiting_human"
            and not stage_gated
            and name != "publish"
        ):
            from lib.checkpoint import CheckpointValidationError, validate_checkpoint
            try:
                legacy_candidate = dict(checkpoint or {})
                legacy_candidate["status"] = "completed"
                legacy_candidate["human_approval_required"] = False
                legacy_candidate["human_approved"] = False
                validate_checkpoint(legacy_candidate)
            except (CheckpointValidationError, OSError, ValueError):
                legacy_ungated = False
            else:
                legacy_ungated = True
                status = "completed"
        artifacts_map = (
            checkpoint.get("artifacts") if isinstance(checkpoint, dict)
            and isinstance(checkpoint.get("artifacts"), dict) else {}
        )
        produces = list(stage_def.get("produces") or [])
        if not produces and name in STAGE_ARTIFACTS:
            produces = list(STAGE_ARTIFACTS[name])
        completed = status == "completed" and not downstream_of_unconfirmed_narration and not (
            pipeline_type == "openmontage-studio" and status == "awaiting_human" and not stage_gated and not legacy_ungated
        )
        if name == NARRATION_STAGE and not narration_current:
            completed = False
            status = "in_progress"
            legacy_ungated = False
        if downstream_of_unconfirmed_narration:
            completed = False
            status = "in_progress"
            legacy_ungated = False
        receipt = _latest_approval_receipt(project_dir, name) if pipeline_type == "openmontage-studio" else None
        receipt_current = _receipt_is_current(project_dir, name, checkpoint, receipt, standalone)
        checkpoint_metadata = checkpoint.get("metadata") if isinstance(checkpoint, dict) and isinstance(checkpoint.get("metadata"), dict) else {}
        projection_invalidation = _active_projection_invalidation(project_dir, name, checkpoint) if isinstance(checkpoint, dict) else None
        checkpoint_stale = checkpoint_metadata.get("stale") is True or bool(projection_invalidation)
        legacy_approval = (
            pipeline_type == "openmontage-studio"
            and completed
            and isinstance(checkpoint, dict)
            and checkpoint.get("human_approved") is True
            and not receipt
            and not checkpoint_stale
        )
        # Authorization: only a current receipt authorizes downstream work.
        # Legacy receiptless approvals are displayed but do not authorize.
        approved = completed and (
            approval_is_current(project_dir, name, checkpoint)
            if pipeline_type == "openmontage-studio" and stage_gated
            else not stage_gated if pipeline_type == "openmontage-studio"
            else not stage_gated
        )
        optional_not_selected = False
        if checkpoint_metadata.get("optional_branch") == "not_selected":
            approval_status = "stale"
        elif not stage_gated and (completed or legacy_ungated):
            approval_status = "not_required"
        elif approved:
            approval_status = "approved" if receipt_current else "legacy"
        elif legacy_approval:
            # Display-only: preserve legacy visibility without authorizing.
            approval_status = "legacy"
        elif receipt or checkpoint_stale:
            approval_status = "stale"
        else:
            approval_status = "pending"
        awaiting_review = not optional_not_selected and stage_gated and (
            status == "awaiting_human"
            or (pipeline_type == "openmontage-studio" and completed and not approved)
        )
        if awaiting_review and awaiting_stage is None:
            awaiting_stage = name
        artifact_previews: list[dict] = []
        for artifact_name in produces:
            if len(artifact_previews) >= MAX_STAGE_ARTIFACTS:
                break
            resolved = None
            if optional_not_selected and name == NARRATION_STAGE and simple:
                preview = _artifact_preview(artifact_name, None, project_dir)
                preview["available"] = False
                artifact_previews.append(preview)
                continue
            if optional_not_selected and name == NARRATION_STAGE:
                pass
            elif artifact_name in standalone:
                resolved = standalone[artifact_name]
            elif artifact_name in artifacts_map:
                raw = artifacts_map[artifact_name]
                resolved, _ = _resolve_checkpoint_artifact(project_dir, raw)
            if isinstance(resolved, dict):
                preview = _artifact_preview(artifact_name, resolved, project_dir)
                preview["available"] = True
                preview["source"] = "standalone" if artifact_name in standalone else "checkpoint"
            elif (not (optional_not_selected and name == NARRATION_STAGE)
                  and artifact_name in artifacts_map and isinstance(artifacts_map[artifact_name], str)):
                preview = {
                    "name": artifact_name,
                    "label": _artifact_label(artifact_name),
                    "source": "path",
                    "available": False,
                }
            else:
                preview = _artifact_preview(artifact_name, resolved, project_dir)
                preview["available"] = False
            artifact_previews.append(preview)

        finished_video = None
        if name == "compose" and pipeline_type == "openmontage-studio":
            try:
                finished_video = _finished_video_record(project_dir)
            except StudioError as exc:
                finished_video = {"error": exc.detail}
        stage_documents = _documents_for_stage(name, checkpoint, document_index)
        if simple:
            stage_documents = []
            for item, view in zip(canonical_documents, simple_document_views):
                if item["stage"] != name:
                    continue
                stage_documents.append({
                    "doc_id": view["doc_id"],
                    "title": view["title"],
                    "kind": view["kind"],
                    "canonical_stage": name,
                    "latest_version": view.get("latest_version", view.get("version", 1)),
                    "latest_sha256": view.get("latest_sha256", view.get("sha256")),
                    "projection_status": view.get("projection_status", "canonical"),
                    "artifact_digest": view.get("artifact_digest"),
                    "updated_at": view.get("updated_at"),
                    "available": True,
                    "read_only": view.get("read_only", True),
                    "document_source": view.get("document_source", "canonical"),
                })
        stage_view: dict[str, Any] = {
            "name": name,
            "label": _stage_label(name),
            "pipeline_type": pipeline_type,
            "review_fingerprint": checkpoint_fingerprint(checkpoint, project_dir) if awaiting_review and isinstance(checkpoint, dict) else None,
            # ``gate`` is the manifest's human_approval_default; ``gated`` is
            # kept as the field name the board's stage rail already uses.
            "gate": stage_gated,
            "gated": stage_gated,
            "status": status,
            "completed": completed,
            "narration_confirmation_current": narration_current if name == NARRATION_STAGE else None,
            "optional": bool(stage_def.get("optional")),
            "optional_branch": checkpoint_metadata.get("optional_branch"),
            "approved": approved,
            "approval_status": approval_status,
            "approval_receipt": receipt,
            "awaiting_review": awaiting_review,
            "awaiting_human": status == "awaiting_human" and stage_gated and not optional_not_selected,
            "produces": produces,
            "artifacts": artifact_previews,
            "documents": stage_documents,
            "finished_video": finished_video,
            "timestamp": checkpoint.get("timestamp") if isinstance(checkpoint, dict) else None,
        }
        if isinstance(checkpoint, dict):
            if checkpoint.get("human_approved") is False:
                stage_view["human_approved"] = False
            partial = (checkpoint.get("metadata") or {}).get("partial_progress") \
                if isinstance(checkpoint.get("metadata"), dict) else None
            if partial is not None:
                stage_view["partial_progress"] = _bounded_partial_progress(partial)
            error = checkpoint.get("error")
            if error:
                stage_view["error"] = _clip_text(str(error), MAX_STAGE_ERROR_CHARS)
        stage_views.append(stage_view)

    # Setup artifacts + versioned docs beyond the per-stage list (durable
    # visibility in the Progress and Documents tabs).
    setup_documents: list[dict] = []
    seen_docs: set[str] = set()
    setup_roles = {
        "research", "research-brief", "brief", "proposal", "proposal-packet",
        "script", "channel", "competitors",
    }
    for doc_id, manifest in document_index:
        if len(setup_documents) >= MAX_SETUP_DOCUMENTS:
            break
        ref = _progress_document_ref(doc_id, manifest)
        if not ref["available"]:
            continue
        kind = _normalized_token(ref["kind"])
        if kind not in setup_roles or ref["doc_id"] in seen_docs:
            continue
        seen_docs.add(ref["doc_id"])
        ref["role"] = kind
        setup_documents.append(ref)
    role_order = {
        "research": 0, "research-brief": 0, "brief": 1,
        "proposal": 2, "proposal-packet": 2, "script": 3,
        "channel": 4, "competitors": 5,
    }
    setup_documents.sort(
        key=lambda d: (role_order.get(d["role"], len(role_order)), str(d.get("updated_at") or ""))
    )

    assigned_names = {
        name for stage in stage_views for name in stage["produces"]
    }
    unassigned_artifacts = []
    for name in standalone:
        if name in assigned_names:
            continue
        preview = _artifact_preview(name, standalone[name], project_dir)
        preview["available"] = True
        unassigned_artifacts.append(preview)
        if len(unassigned_artifacts) >= MAX_UNASSIGNED_ARTIFACTS:
            break

    awaiting_view = next(
        (stage for stage in stage_views if stage["name"] == awaiting_stage),
        None,
    )
    active_view = _first_applicable_incomplete_stage(stage_views)
    active_stage = active_view["name"] if active_view else None
    return {
        "pipeline_type": pipeline_type,
        "pipeline_label": _pipeline_label(pipeline_type),
        "stages": stage_views,
        "active_stage": active_stage,
        "awaiting_human_stage": awaiting_stage,
        "active_stage_label": _stage_label(active_stage) if active_stage else None,
        "next_action": _next_action_text(stage_views, awaiting_view),
        "setup_documents": setup_documents,
        "unassigned_artifacts": unassigned_artifacts,
        "generated_at": _now_iso(),
    }
