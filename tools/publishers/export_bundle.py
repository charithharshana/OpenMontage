"""Local export bundler — the first PUBLISH-tier tool.

Every pipeline ends in a `publish` stage that produces a `publish_log` artifact,
but `tools/publishers/` shipped empty, so the mechanical packaging (copying the
render, writing metadata files, laying out the export directory, and emitting a
schema-valid `publish_log`) had to be hand-rolled by the agent each time.

This tool does that packaging deterministically and locally — no external
account, no upload, no cost. It takes the final render path plus the SEO
metadata the publish-director skill prepares and writes a self-contained export
bundle a creator can hand to any platform, returning a validated `publish_log`
entry with `status: "exported"`.

A networked publisher (e.g. a YouTube uploader) can be added later as a separate
`provider` under the same `publish` capability.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from lib.paths import EXPORTS_DIR
from tools.base_tool import (
    BaseTool,
    Determinism,
    ExecutionMode,
    ResourceProfile,
    ToolResult,
    ToolRuntime,
    ToolStability,
    ToolStatus,
    ToolTier,
)


class ExportBundle(BaseTool):
    name = "export_bundle"
    version = "0.1.0"
    tier = ToolTier.PUBLISH
    capability = "publish"
    provider = "local"
    stability = ToolStability.BETA
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.DETERMINISTIC
    runtime = ToolRuntime.LOCAL

    dependencies = []  # pure filesystem packaging
    install_instructions = "No setup required — runs locally with the Python standard library."

    agent_skills = []

    capabilities = ["package_export", "write_publish_log"]
    supports = {
        "local_offline": True,
        "free": True,
        "uploads": False,
    }
    best_for = [
        "packaging a finished render for hand-off to any platform",
        "producing a schema-valid publish_log without an external account",
        "offline / no-API-key publishing",
    ]
    not_good_for = [
        "uploading directly to YouTube/TikTok/etc. (no network publish)",
        "generating SEO metadata or thumbnails (the publish-director prepares those)",
    ]

    input_schema = {
        "type": "object",
        "required": ["video_path", "title"],
        "properties": {
            "video_path": {
                "type": "string",
                "description": "Path to the final rendered video (from render_report.outputs[].path).",
            },
            "title": {"type": "string", "description": "Video title / SEO title."},
            "project_name": {
                "type": "string",
                "description": "Project name; used for the export folder. Defaults to the video's parent-of-parent dir name.",
            },
            "export_dir": {
                "type": "string",
                "description": "Override the export root. Defaults to 'exports/<project_name>'.",
            },
            "description": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "hashtags": {"type": "array", "items": {"type": "string"}},
            "chapters": {
                "type": "array",
                "items": {
                    "type": "object",
                    "description": "Either {start_seconds, title} or {time, label}.",
                },
            },
            "subtitles_path": {"type": "string"},
            "thumbnail_path": {"type": "string"},
            "thumbnail_concept": {
                "type": "object",
                "description": "Thumbnail concept JSON when no rendered thumbnail exists.",
            },
            "platform": {
                "type": "string",
                "description": "Target platform label for the publish_log entry. Defaults to 'local'.",
            },
            "visibility": {"type": "string", "enum": ["public", "private", "unlisted"]},
            "timestamp": {
                "type": "string",
                "description": "Override the ISO-8601 timestamp (mainly for deterministic tests).",
            },
            "studio_project_dir": {
                "type": "string",
                "description": "Project directory; Studio export requires its Compose receipt and simple export requires its passing final review.",
            },
            "compose_approval_receipt_id": {
                "type": "string",
                "description": "Durable Compose receipt authorizing this exact source file for local export.",
            },
        },
    }
    output_schema = {
        "type": "object",
        "properties": {
            "publish_log": {"type": "object"},
            "export_path": {"type": "string"},
            "files_written": {"type": "array", "items": {"type": "string"}},
        },
    }

    resource_profile = ResourceProfile(
        cpu_cores=1, ram_mb=128, vram_mb=0, disk_mb=0, network_required=False
    )
    side_effects = ["writes an export bundle directory to disk"]
    user_visible_verification = [
        "Open the export folder and confirm the video, metadata, and chapters are present and correct",
    ]

    # ---- Helpers ----

    @staticmethod
    def _format_chapter_time(seconds: float) -> str:
        seconds = int(round(seconds))
        h, rem = divmod(seconds, 3600)
        m, s = divmod(rem, 60)
        if h:
            return f"{h}:{m:02d}:{s:02d}"
        return f"{m}:{s:02d}"

    def _chapter_lines(self, chapters: list[dict[str, Any]]) -> list[str]:
        lines: list[str] = []
        for ch in chapters:
            label = ch.get("title") or ch.get("label") or ""
            if "start_seconds" in ch or "time_seconds" in ch:
                ts = self._format_chapter_time(ch.get("start_seconds", ch.get("time_seconds", 0)))
            elif "time" in ch:
                ts = str(ch["time"])
            else:
                ts = "0:00"
            lines.append(f"{ts} - {label}".rstrip(" -"))
        return lines

    # ---- Execution ----

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        video_path = Path(inputs["video_path"]).expanduser()
        if not video_path.is_file():
            return ToolResult(success=False, error=f"video_path not found: {video_path}")

        authorization = None
        receipt_id = inputs.get("compose_approval_receipt_id")
        try:
            from backlot.studio import StudioError, verify_compose_export_authorization
            from lib.paths import PROJECTS_DIR
            explicit_project = inputs.get("studio_project_dir")
            project_dir = Path(explicit_project).expanduser().resolve() if explicit_project else None
            video_resolved = video_path.resolve()
            discovered_project = None
            projects_root = PROJECTS_DIR.resolve()
            try:
                video_resolved.relative_to(projects_root)
            except ValueError:
                video_in_projects_root = False
            else:
                video_in_projects_root = True
            for parent in (video_resolved.parent, *video_resolved.parents):
                try:
                    relative = parent.relative_to(projects_root)
                except ValueError:
                    continue
                if not relative.parts:
                    continue
                candidate = projects_root / relative.parts[0]
                marker_path = candidate / "project.json"
                if not marker_path.exists():
                    continue
                try:
                    marker = json.loads(marker_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    if video_in_projects_root:
                        return ToolResult(success=False, error="the source project marker could not be validated")
                    continue
                if not isinstance(marker, dict):
                    if video_in_projects_root:
                        return ToolResult(success=False, error="the source project marker identity is invalid")
                    continue
                if marker.get("pipeline_type") in {"openmontage-studio", "openmontage-simple"}:
                    if marker.get("project_id") != candidate.name:
                        return ToolResult(success=False, error="the source project marker identity is invalid")
                    discovered_project = candidate
                    break
            if project_dir is None:
                project_dir = discovered_project
            else:
                try:
                    video_resolved.relative_to(project_dir)
                except ValueError:
                    return ToolResult(success=False, error="the selected project must contain the source video")
                if discovered_project is not None and project_dir != discovered_project.resolve():
                    return ToolResult(success=False, error="the selected project does not contain the source video")
            if project_dir is None and (explicit_project or receipt_id):
                return ToolResult(success=False, error="a valid project and its required Compose export authorization are required")
            if project_dir is not None:
                authorization = verify_compose_export_authorization(project_dir, str(video_path), receipt_id)
                if authorization.get("pipeline_type") == "openmontage-simple":
                    try:
                        project_dir.relative_to(PROJECTS_DIR.resolve())
                    except ValueError:
                        return ToolResult(success=False, error="a simple project must be under the configured project root")
                if not authorization.get("required"):
                    return ToolResult(success=False, error="the selected project does not support verified local export")
        except StudioError as exc:
            return ToolResult(success=False, error=exc.detail)
        except (OSError, TypeError, ValueError):
            return ToolResult(success=False, error="the project and Compose export authorization could not be validated")

        title = inputs["title"]
        project_name = inputs.get("project_name") or self._infer_project_name(video_path)

        source_sha256 = None
        if authorization and authorization.get("required"):
            import hashlib
            source_sha256 = hashlib.sha256(video_path.read_bytes()).hexdigest()
            if source_sha256 != authorization["source"]["sha256"]:
                return ToolResult(success=False, error="source video changed after Compose review")

        # Explicitly-provided optional assets must exist — silently dropping them
        # would ship a publish package missing part of an approved deliverable.
        for key in ("subtitles_path", "thumbnail_path"):
            val = inputs.get(key)
            if val and not Path(val).expanduser().is_file():
                return ToolResult(success=False, error=f"{key} provided but not found: {val}")

        export_root = (
            Path(inputs["export_dir"]).expanduser()
            if inputs.get("export_dir")
            else self._default_export_dir(video_path, project_name)
        )
        if authorization and authorization.get("pipeline_type") == "openmontage-simple":
            try:
                export_root.resolve().relative_to(project_dir.resolve())
            except (OSError, ValueError):
                return ToolResult(success=False, error="simple project export must stay inside the project directory")
            if export_root.is_symlink():
                return ToolResult(success=False, error="simple project export root must not be a symbolic link")

        video_dir = export_root / "video"
        meta_dir = export_root / "metadata"
        thumb_dir = export_root / "thumbnails"
        created_dirs: list[Path] = []
        for d in (export_root, video_dir, meta_dir, thumb_dir):
            if not d.exists():
                created_dirs.append(d)
            d.mkdir(parents=True, exist_ok=True)
        if authorization and authorization.get("pipeline_type") == "openmontage-simple":
            for directory in (export_root, video_dir, meta_dir, thumb_dir):
                if directory.is_symlink():
                    return ToolResult(success=False, error="simple project export directories must not be symbolic links")

        files_written: list[str] = []
        previous_files: dict[str, Optional[bytes]] = {}

        def write_bytes(path: Path, data: bytes) -> None:
            if str(path) not in previous_files:
                previous_files[str(path)] = path.read_bytes() if path.is_file() else None
            path.write_bytes(data)
            if str(path) not in files_written:
                files_written.append(str(path))

        def copy_file(source: Path, destination: Path) -> None:
            if str(destination) not in previous_files:
                previous_files[str(destination)] = destination.read_bytes() if destination.is_file() else None
            shutil.copy2(source, destination)
            if str(destination) not in files_written:
                files_written.append(str(destination))

        def fail_export(message: str) -> ToolResult:
            for filename, previous in previous_files.items():
                path = Path(filename)
                try:
                    if previous is None:
                        path.unlink(missing_ok=True)
                    else:
                        path.write_bytes(previous)
                except OSError:
                    pass
            for directory in sorted(set(created_dirs), key=lambda path: len(path.parts), reverse=True):
                try:
                    directory.rmdir()
                except OSError:
                    pass
            return ToolResult(success=False, error=message)

        # Video
        out_video = video_dir / f"output{video_path.suffix or '.mp4'}"
        copy_file(video_path, out_video)

        # Subtitles (optional)
        subs_in = inputs.get("subtitles_path")
        if subs_in:
            subs_in = Path(subs_in).expanduser()
            if subs_in.is_file():
                out_subs = video_dir / f"subtitles{subs_in.suffix or '.srt'}"
                copy_file(subs_in, out_subs)

        description = inputs.get("description", "")
        tags = inputs.get("tags", []) or []
        hashtags = inputs.get("hashtags", []) or []
        chapters = inputs.get("chapters", []) or []
        chapter_lines = self._chapter_lines(chapters)

        # metadata.json
        metadata = {
            "title": title,
            "description": description,
            "tags": tags,
            "hashtags": hashtags,
            "chapters": chapters,
        }
        meta_json = meta_dir / "metadata.json"
        write_bytes(meta_json, json.dumps(metadata, indent=2).encode("utf-8"))

        # description.txt (description + chapters appended, ready to paste)
        desc_parts = [description] if description else []
        if chapter_lines:
            desc_parts.append("\n".join(chapter_lines))
        desc_txt = meta_dir / "description.txt"
        write_bytes(desc_txt, ("\n\n".join(desc_parts) + ("\n" if desc_parts else "")).encode("utf-8"))

        # tags.txt (one per line)
        if tags:
            tags_txt = meta_dir / "tags.txt"
            write_bytes(tags_txt, ("\n".join(tags) + "\n").encode("utf-8"))

        # chapters.txt
        if chapter_lines:
            chapters_txt = meta_dir / "chapters.txt"
            write_bytes(chapters_txt, ("\n".join(chapter_lines) + "\n").encode("utf-8"))

        # Thumbnail: real image if given, else concept JSON
        thumb_in = inputs.get("thumbnail_path")
        if thumb_in and Path(thumb_in).expanduser().is_file():
            thumb_in = Path(thumb_in).expanduser()
            out_thumb = thumb_dir / f"thumbnail{thumb_in.suffix or '.png'}"
            copy_file(thumb_in, out_thumb)
        elif inputs.get("thumbnail_concept"):
            concept = thumb_dir / "concept.json"
            write_bytes(concept, json.dumps(inputs["thumbnail_concept"], indent=2).encode("utf-8"))

        timestamp = inputs.get("timestamp") or datetime.now(timezone.utc).isoformat()
        entry: dict[str, Any] = {
            "platform": inputs.get("platform", "local"),
            "status": "exported",
            "export_path": str(export_root),
            "timestamp": timestamp,
            "metadata_used": {
                "title": title,
                "description": description,
                "hashtags": hashtags,
                "chapters": chapters,
            },
        }
        if inputs.get("visibility"):
            entry["visibility"] = inputs["visibility"]

        if authorization and authorization.get("required"):
            import hashlib
            export_sha256 = hashlib.sha256(out_video.read_bytes()).hexdigest()
            from tools.video._shared import probe_output
            probe = probe_output(out_video)
            if export_sha256 != source_sha256 or probe.get("valid_container") is not True or not probe.get("video_codec"):
                return fail_export("exported video failed digest or media validation")
            entry["source_sha256"] = source_sha256
            entry["export_sha256"] = export_sha256
            evidence = {
                "valid_container": True,
                "duration_seconds": probe.get("duration_seconds"),
                "resolution": f"{probe['video_width']}x{probe['video_height']}" if probe.get("video_width") and probe.get("video_height") else None,
                "has_audio": bool(probe.get("audio_streams")) if "audio_streams" in probe else None,
            }
            entry["probe_evidence"] = {key: value for key, value in evidence.items() if value is not None}

        publish_log = {"version": "1.0", "entries": [entry]}
        if authorization and authorization.get("required"):
            publish_log["metadata"] = {
                "finished_video": authorization["finished_video"],
                "source_verified_at": authorization["source"]["verified_at"],
            }
            if authorization.get("receipt_id"):
                publish_log["metadata"]["compose_approval_receipt_id"] = authorization["receipt_id"]
            else:
                publish_log["metadata"]["authorization"] = "simple_final_review"

        # Validate against the canonical schema so a bad entry fails here, not at checkpoint.
        try:
            from schemas.artifacts import validate_artifact

            validate_artifact("publish_log", publish_log)
        except Exception as exc:  # pragma: no cover - defensive
            return fail_export(f"publish_log failed schema validation: {exc}")

        return ToolResult(
            success=True,
            data={
                "publish_log": publish_log,
                "export_path": str(export_root),
                "files_written": files_written,
            },
            artifacts=[str(out_video)],
        )

    @staticmethod
    def _default_export_dir(video_path: Path, project_name: str) -> Path:
        """Keep run output inside the project workspace.

        When the render lives at ``projects/<name>/renders/...`` (the OpenMontage
        convention), default the bundle to ``projects/<name>/exports/`` alongside
        ``artifacts/``, ``assets/`` and ``renders/``. Otherwise fall back to a
        top-level ``exports/<project_name>/``.
        """
        resolved = video_path.resolve()
        if resolved.parent.name == "renders":
            return resolved.parent.parent / "exports"
        return EXPORTS_DIR / project_name

    @staticmethod
    def _infer_project_name(video_path: Path) -> str:
        # projects/<name>/renders/final.mp4 -> <name>; fall back to the file stem.
        parents = video_path.resolve().parents
        if len(parents) >= 2:
            return parents[1].name
        return video_path.stem
