"""Checkpoint writer/reader for pipeline state persistence.

Each stage writes a checkpoint after completion. The orchestrator uses
checkpoints to resume pipelines and to present state at human checkpoints.
"""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import jsonschema

from schemas.artifacts import ARTIFACT_NAMES, validate_artifact

# All known stages across all pipelines (used only for artifact name lookup).
ALL_KNOWN_STAGES = frozenset([
    "research", "proposal", "idea", "script", "narration_lines", "scene_plan",
    "assets", "edit", "compose", "publish",
])

# Backward-compatible alias — existing code / tests that import STAGES still work.
# New code should use get_pipeline_stages(pipeline_type) instead.
STAGES = ["research", "proposal", "idea", "script", "narration_lines", "scene_plan",
          "assets", "edit", "compose", "publish"]

CANONICAL_STAGE_ARTIFACTS = {
    "research": "research_brief",
    "proposal": "proposal_packet",
    "idea": "brief",
    "script": "script",
    "narration_lines": "narration_lines",
    "scene_plan": "scene_plan",
    "assets": "asset_manifest",
    "edit": "edit_decisions",
    "compose": "render_report",
    "publish": "publish_log",
}

# Additional artifacts that may be produced alongside canonical ones.
# These are not stage-defining but are required by governance contracts.
SUPPLEMENTARY_ARTIFACTS = {
    "source_media_review",  # Required before first planning stage when user media exists
    "final_review",         # Required by compose stage before presenting to user
    "video_analysis_brief", # Reference-video grounding artifact carried alongside stages
}


def get_pipeline_stages(pipeline_type: str | None) -> list[str]:
    """Return the ordered stage list for a specific pipeline.

    Falls back to STAGES (deterministic canonical order) when pipeline_type
    is not provided or the manifest cannot be loaded.

    Previous versions used a set intersection here, which produced
    nondeterministic ordering. The fallback now uses a stable list.
    """
    if pipeline_type is None:
        # Deterministic canonical fallback — sorted to ensure stable ordering
        import logging
        logging.getLogger(__name__).warning(
            "get_pipeline_stages called without pipeline_type — "
            "using canonical fallback order. Pass pipeline_type for correctness."
        )
        return list(STAGES)

    try:
        from lib.pipeline_loader import load_pipeline_readonly, get_stage_order
        manifest = load_pipeline_readonly(pipeline_type)
        return get_stage_order(manifest)
    except (FileNotFoundError, Exception):
        # Graceful fallback: return all known stages in canonical order
        return list(STAGES)

CHECKPOINT_SCHEMA_PATH = (
    Path(__file__).resolve().parent.parent
    / "schemas"
    / "checkpoints"
    / "checkpoint.schema.json"
)

# Canonical project root. Checkpoints, artifacts, and the project marker all
# live under PROJECTS_DIR/<project_id>/ — this is the location the Backlot
# board watches. Callers may still pass a different pipeline_dir (tests do),
# but production runs should use the default.
from lib.paths import PROJECTS_DIR  # noqa: E402  (single source of truth)

PROJECT_MARKER_FILENAME = "project.json"
HISTORY_DIRNAME = "history"


class CheckpointValidationError(ValueError):
    """Raised when a checkpoint or its canonical artifacts are invalid."""


MAX_VALIDATION_ERROR_CHARS = 400


def validation_error_detail(exc: Exception) -> str:
    if not isinstance(exc, jsonschema.ValidationError):
        return "The submitted value does not match the required format."
    schema_path = list(exc.absolute_schema_path)
    labels = []
    path_index = 0
    index = 0
    while index < len(schema_path) - 1:
        marker = schema_path[index]
        if marker == "properties":
            name = schema_path[index + 1]
            if (path_index < len(exc.absolute_path)
                    and exc.absolute_path[path_index] == name
                    and isinstance(name, str)
                    and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", name)):
                labels.append(name.replace("_", " "))
                path_index += 1
            index += 2
            continue
        if marker in {"items", "prefixItems"}:
            if (path_index < len(exc.absolute_path)
                    and isinstance(exc.absolute_path[path_index], int)
                    and 0 <= exc.absolute_path[path_index] < 1000):
                labels.append(f"item {exc.absolute_path[path_index] + 1}")
                path_index += 1
        index += 1
    field = labels[-1] if labels else "value"
    validator = exc.validator
    if validator == "required" and isinstance(exc.validator_value, list) and isinstance(exc.instance, dict):
        missing = next(
            (
                name for name in exc.validator_value
                if isinstance(name, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", name)
                and name not in exc.instance
            ),
            None,
        )
        detail = (
            f"Missing {missing.replace('_', ' ')} ({missing})."
            if missing else "Missing required field."
        )
    elif validator == "enum":
        detail = f"Choose a supported {field}."
    elif validator == "type":
        detail = f"Enter {field} in the required format."
    elif validator in {"minLength", "maxLength", "minimum", "maximum", "minItems", "maxItems", "pattern"}:
        detail = f"Check {field}; it does not meet the required limit or format."
    elif validator == "additionalProperties":
        detail = "Remove unexpected fields and try again."
    else:
        detail = f"Check {field}; it does not match the required schema."
    location_parts = labels if validator in {"required", "additionalProperties"} else labels[:-1]
    location = " > ".join(location_parts)
    return f"{location} {detail}".strip()[:MAX_VALIDATION_ERROR_CHARS]


def _validate_style_playbook(style_playbook: str | None) -> None:
    """Fail closed when a checkpoint names a visual identity that cannot load."""

    if style_playbook is None:
        return
    try:
        from styles.playbook_loader import list_playbooks, load_playbook

        load_playbook(style_playbook)
    except Exception as exc:
        try:
            available = list_playbooks()
        except Exception:
            available = []
        raise CheckpointValidationError(
            f"Unknown or invalid style_playbook {style_playbook!r}. "
            f"Available playbooks: {available}. Underlying error: {exc}"
        ) from exc


@lru_cache(maxsize=1)
def _load_checkpoint_schema() -> dict[str, Any]:
    with open(CHECKPOINT_SCHEMA_PATH, encoding="utf-8") as f:
        return json.load(f)


def _optional_stage_not_selected(
    pipeline_type: Optional[str],
    stage: str,
    status: str,
    artifacts: dict[str, Any],
    metadata: Any,
) -> bool:
    if (
        status != "completed"
        or not isinstance(metadata, dict)
        or metadata.get("optional_branch") != "not_selected"
        or (artifacts and pipeline_type != "openmontage-simple")
    ):
        return False
    if pipeline_type == "openmontage-simple" and metadata.get("preserved_unselected_draft") is not True and any(artifacts.values()):
        return False
    if not pipeline_type or pipeline_type == "unknown":
        return False
    from lib.pipeline_loader import load_pipeline_readonly
    try:
        manifest = load_pipeline_readonly(pipeline_type)
    except Exception:
        return False
    return any(
        item.get("name") == stage and item.get("optional") is True
        for item in manifest.get("stages", [])
        if isinstance(item, dict)
    )


def _optional_branch_selection_is_authorized(
    pipeline_type: Optional[str],
    stage: str,
    status: str,
    artifacts: dict[str, Any],
    metadata: Any,
) -> bool:
    if not _optional_stage_not_selected(pipeline_type, stage, status, artifacts, metadata):
        return True
    if pipeline_type not in {"openmontage-studio", "openmontage-simple"}:
        return False
    if not isinstance(metadata, dict):
        return False
    if metadata.get("optional_branch_selection_via") != "backlot-studio":
        return False
    if pipeline_type == "openmontage-simple":
        script_digest = metadata.get("script_artifact_digest")
        if not isinstance(script_digest, str) or re.fullmatch(r"[0-9a-f]{64}", script_digest) is None:
            return False
        if metadata.get("preserved_unselected_draft") is True:
            narration_digest = metadata.get("narration_artifact_digest")
            file_digest = metadata.get("narration_file_digest")
            artifact = artifacts.get("narration_lines")
            if not isinstance(artifact, dict) or not isinstance(narration_digest, str) or not isinstance(file_digest, str):
                return False
            import hashlib
            encoded = json.dumps(artifact, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            return narration_digest == hashlib.sha256(encoded).hexdigest() and re.fullmatch(r"[0-9a-f]{64}", file_digest) is not None
        return not any(artifacts.values())
    return True


def _simple_narration_completion_is_authorized(
    pipeline_type: Optional[str],
    stage: str,
    status: str,
    artifacts: dict[str, Any],
    metadata: Any,
) -> bool:
    if pipeline_type != "openmontage-simple" or stage != "narration_lines" or status != "completed":
        return True
    if isinstance(metadata, dict) and metadata.get("optional_branch") == "not_selected":
        if not _optional_stage_not_selected(pipeline_type, stage, status, artifacts, metadata):
            return False
        return _optional_branch_selection_is_authorized(
            pipeline_type, stage, status, artifacts, metadata
        )
    if not isinstance(metadata, dict) or metadata.get("narration_checkpoint_via") != "backlot-studio":
        return False
    if metadata.get("optional_branch") != "selected":
        return False
    artifact = artifacts.get("narration_lines")
    digest = metadata.get("narration_artifact_digest")
    if not isinstance(artifact, dict) or not isinstance(digest, str):
        return False
    import hashlib
    encoded = json.dumps(artifact, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return digest in {
        hashlib.sha256(encoded).hexdigest(),
        hashlib.sha256(json.dumps(artifact, indent=2, ensure_ascii=False).encode("utf-8")).hexdigest(),
    }


def _simple_narration_completion_is_current(project_dir: Path, checkpoint: dict[str, Any]) -> bool:
    if checkpoint.get("pipeline_type") != "openmontage-simple" or checkpoint.get("stage") != "narration_lines":
        return True
    metadata = checkpoint.get("metadata")
    if not isinstance(metadata, dict):
        return False
    if metadata.get("optional_branch") == "not_selected":
        script_checkpoint_path = project_dir / "checkpoint_script.json"
        script_path = project_dir / "artifacts" / "script.json"
        try:
            script_checkpoint = json.loads(script_checkpoint_path.read_text(encoding="utf-8"))
            if not isinstance(script_checkpoint, dict) or script_checkpoint.get("status") != "completed":
                return False
            value = (script_checkpoint.get("artifacts") or {}).get("script")
            if isinstance(value, dict):
                script = value
            else:
                if script_path.stat().st_size > 8 * 1024 * 1024:
                    return False
                script = json.loads(script_path.read_text(encoding="utf-8"))
            if not isinstance(script, dict):
                return False
        except (OSError, ValueError, TypeError):
            return False
        import hashlib
        encoded_script = json.dumps(script, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if not (
            metadata.get("optional_branch_selection_via") == "backlot-studio"
            and metadata.get("script_artifact_digest") == hashlib.sha256(encoded_script).hexdigest()
        ):
            return False
        preserved_digest = metadata.get("narration_artifact_digest")
        if preserved_digest is None:
            return checkpoint.get("artifacts") == {}
        artifact = (checkpoint.get("artifacts") or {}).get("narration_lines")
        if not isinstance(artifact, dict):
            return False
        if metadata.get("preserved_unselected_draft") is not True:
            return False
        encoded_narration = json.dumps(artifact, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if hashlib.sha256(encoded_narration).hexdigest() != preserved_digest:
            return False
        narration_path = project_dir / "artifacts" / "narration_lines.json"
        try:
            if narration_path.stat().st_size > 8 * 1024 * 1024:
                return False
            current_narration = json.loads(narration_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return False
        current_encoded = json.dumps(current_narration, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        canonical_match = hashlib.sha256(current_encoded).hexdigest() == preserved_digest
        file_match = hashlib.sha256(narration_path.read_bytes()).hexdigest() == metadata.get("narration_file_digest")
        return canonical_match and file_match
    path = project_dir / "artifacts" / "narration_lines.json"
    try:
        if path.stat().st_size > 8 * 1024 * 1024:
            return False
        artifact = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return False
    if not isinstance(artifact, dict):
        return False
    import hashlib
    encoded = json.dumps(artifact, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    canonical_digest = hashlib.sha256(encoded).hexdigest()
    file_digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if not (
        metadata.get("narration_checkpoint_via") == "backlot-studio"
        and metadata.get("narration_artifact_digest") == canonical_digest
        and metadata.get("narration_file_digest") == file_digest
        and (checkpoint.get("artifacts") or {}).get("narration_lines") == artifact
    ):
        return False
    bound_evidence = metadata.get("selected_take_evidence")
    if not isinstance(bound_evidence, dict):
        return False
    takes_root = project_dir / "narration_takes"
    if takes_root.is_symlink():
        return False
    evidence = {}
    for raw_line in artifact.get("lines") or []:
        if not isinstance(raw_line, dict) or not isinstance(raw_line.get("line_id"), str):
            continue
        line_id = raw_line["line_id"]
        storage_id = re.sub(r"[^A-Za-z0-9._-]+", "-", line_id.strip()).strip("-._")[:80] or "line"
        line_root = takes_root / storage_id
        if line_root.is_symlink():
            return False
        try:
            index_path = line_root / "index.json"
            if index_path.stat().st_size > 8 * 1024 * 1024 or index_path.is_symlink():
                return False
            index = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return False
        if not isinstance(index, dict):
            return False
        selected_id = index.get("selected_take_id")
        selected = next((take for take in index.get("takes") or [] if isinstance(take, dict) and take.get("take_id") == selected_id), None)
        if not isinstance(selected, dict):
            return False
        evidence[line_id] = {
            "take_id": selected.get("take_id"),
            "kind": selected.get("kind"),
            "sha256": selected.get("sha256"),
            "file": selected.get("file"),
            "provider": (selected.get("provenance") or {}).get("provider"),
            "narration_digest": (selected.get("provenance") or {}).get("narration_digest"),
            "transcript": selected.get("transcript"),
        }
        filename = selected.get("file")
        if not isinstance(filename, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", filename):
            return False
        take_path = line_root / filename
        try:
            if take_path.is_symlink() or not take_path.is_file() or take_path.stat().st_size > 32 * 1024 * 1024:
                return False
            import hashlib
            digest_file = hashlib.sha256()
            with take_path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest_file.update(chunk)
            if digest_file.hexdigest() != selected.get("sha256"):
                return False
        except OSError:
            return False
    return evidence == bound_evidence


def _validate_artifacts_for_stage(
    stage: str,
    status: str,
    artifacts: dict[str, Any],
    *,
    optional_not_selected: bool = False,
    pipeline_type: Optional[str] = None,
) -> None:
    # Valid stages come from the pipeline manifest (get_pipeline_stages), which
    # can declare stages beyond the 9 canonical ones (e.g. character-animation's
    # `character_design`/`rig_plan`, screen-demo's `real_capture`). Those have no
    # canonical artifact, so look it up defensively — a missing entry means the
    # stage simply has no required artifact, not a crash.
    required_artifact = CANONICAL_STAGE_ARTIFACTS.get(stage)
    if (
        required_artifact is not None
        and not optional_not_selected
        and status in {"completed", "awaiting_human"}
        and required_artifact not in artifacts
    ):
        raise CheckpointValidationError(
            f"Stage {stage!r} with status {status!r} must include "
            f"canonical artifact {required_artifact!r}"
        )

    # The proposal packet's schema keeps render_runtime optional while its
    # approval is pending, then requires it for approved packets. A proposal
    # checkpoint can only complete after the human approval gate, so keep the
    # checkpoint state and the embedded approval decision in sync as well.
    if stage == "proposal" and status == "completed" and pipeline_type not in {"openmontage-studio", "openmontage-simple"}:
        proposal = artifacts.get("proposal_packet")
        approval = proposal.get("approval") if isinstance(proposal, dict) else None
        approval_status = approval.get("status") if isinstance(approval, dict) else None
        if approval_status not in {"approved", "approved_with_changes"}:
            raise CheckpointValidationError(
                "A completed proposal checkpoint must include a proposal_packet "
                "with approval.status 'approved' or 'approved_with_changes'"
            )

    for artifact_name, artifact_data in artifacts.items():
        if artifact_name not in ARTIFACT_NAMES:
            continue
        if not isinstance(artifact_data, dict):
            raise CheckpointValidationError(
                f"Artifact {artifact_name!r} must be a JSON object matching its schema"
            )
        try:
            validate_artifact(artifact_name, artifact_data)
        except Exception as exc:
            raise CheckpointValidationError(
                f"Artifact {artifact_name!r} is invalid: {validation_error_detail(exc)}"
            ) from exc


def validate_checkpoint(checkpoint: dict[str, Any], *, optional_not_selected: bool = False) -> None:
    """Validate checkpoint structure and canonical artifact payloads.

    Uses pipeline_type (if present) to resolve the valid stage list.
    Falls back to ALL_KNOWN_STAGES when pipeline_type is absent.
    """
    stage = checkpoint.get("stage")
    status = checkpoint.get("status")
    artifacts = checkpoint.get("artifacts")
    pipeline_type = checkpoint.get("pipeline_type")

    valid_stages = (
        set(get_pipeline_stages(pipeline_type)) if pipeline_type
        else ALL_KNOWN_STAGES
    )

    if not isinstance(stage, str) or stage not in valid_stages:
        raise CheckpointValidationError(
            f"Invalid stage: {stage!r} for pipeline {pipeline_type!r}. "
            f"Valid stages: {sorted(valid_stages)}"
        )
    if not isinstance(status, str):
        raise CheckpointValidationError(f"Invalid status: {status!r}")
    if not isinstance(artifacts, dict):
        raise CheckpointValidationError("Checkpoint artifacts must be a dictionary")

    optional_not_selected = optional_not_selected or _optional_stage_not_selected(
        pipeline_type, stage, status, artifacts, checkpoint.get("metadata")
    )
    if optional_not_selected and not _optional_branch_selection_is_authorized(
        pipeline_type, stage, status, artifacts, checkpoint.get("metadata")
    ):
        raise CheckpointValidationError(
            f"Optional branch {stage!r} marked 'not_selected' without Studio route "
            f"authorization. Use backlot.studio.select_narration_branch instead of "
            f"writing the checkpoint directly."
        )
    if not _simple_narration_completion_is_authorized(
        pipeline_type, stage, status, artifacts, checkpoint.get("metadata")
    ):
        raise CheckpointValidationError(
            "Simple narration completion requires the digest-bound Backlot Done route"
        )
    _validate_artifacts_for_stage(
        stage, status, artifacts, optional_not_selected=optional_not_selected,
        pipeline_type=pipeline_type,
    )

    try:
        jsonschema.validate(instance=checkpoint, schema=_load_checkpoint_schema())
    except jsonschema.ValidationError as exc:
        raise CheckpointValidationError(
            f"Checkpoint is invalid: {validation_error_detail(exc)}"
        ) from exc


def _checkpoint_path(pipeline_dir: Path, project_id: str, stage: str) -> Path:
    return pipeline_dir / project_id / f"checkpoint_{stage}.json"


def init_project(
    project_id: str,
    *,
    title: str,
    pipeline_type: str,
    pipeline_dir: Optional[Path] = None,
    style_playbook: Optional[str] = None,
    series: Optional[str] = None,
) -> Path:
    """Initialize a project workspace with the canonical layout + marker file.

    Creates projects/<project_id>/ with the standard subdirectories and writes
    project.json — the marker the Backlot board uses to render a project's
    identity and stage rail before the first checkpoint exists.

    ``series`` optionally groups several projects (episodes of one show) into
    a single section of the Backlot library. Projects stay flat on disk.

    Idempotent: re-running preserves the original created_at and merges fields.
    Returns the project directory.
    """
    _validate_style_playbook(style_playbook)
    base = pipeline_dir or PROJECTS_DIR
    project_dir = base / project_id
    for sub in (
        "artifacts",
        "assets/images",
        "assets/video",
        "assets/audio",
        "assets/music",
        "renders",
    ):
        (project_dir / sub).mkdir(parents=True, exist_ok=True)

    marker_path = project_dir / PROJECT_MARKER_FILENAME
    marker: dict[str, Any] = {}
    if marker_path.exists():
        try:
            with open(marker_path, encoding="utf-8") as f:
                marker = json.load(f)
        except (json.JSONDecodeError, OSError):
            marker = {}

    marker.setdefault("version", "1.0")
    marker.setdefault("created_at", datetime.now(timezone.utc).isoformat())
    marker["project_id"] = project_id
    marker["title"] = title
    marker["pipeline_type"] = pipeline_type
    if style_playbook is not None:
        marker["style_playbook"] = style_playbook
    if series is not None:
        marker["series"] = series

    with open(marker_path, "w", encoding="utf-8") as f:
        json.dump(marker, f, indent=2)

    return project_dir


def _stage_requires_approval(pipeline_type: Optional[str], stage: str) -> Optional[bool]:
    """Read human_approval_default for a stage from its pipeline manifest.

    Returns None when the stage isn't declared in the manifest or no
    pipeline_type was given — the caller then falls back to the value the
    agent passed in.

    A *provided but unknown* pipeline_type raises: a typo must not silently
    disable gate enforcement (fail-closed, not fail-open). Other manifest
    load failures are logged and fall back — a corrupt manifest shouldn't
    strand an otherwise-valid run, but the degradation must be visible.
    """
    if not pipeline_type or pipeline_type == "unknown":
        return None
    from lib.pipeline_loader import get_stage_human_approval_default, load_pipeline_readonly
    try:
        manifest = load_pipeline_readonly(pipeline_type)
    except FileNotFoundError:
        raise CheckpointValidationError(
            f"Unknown pipeline_type {pipeline_type!r} — cannot resolve gate "
            f"policy for stage {stage!r}. Check the spelling against "
            f"pipeline_defs/*.yaml."
        )
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning(
            "Gate policy unavailable for pipeline %r (%s) — falling back to "
            "the caller's human_approval_required flag.", pipeline_type, exc,
        )
        return None
    return get_stage_human_approval_default(manifest, stage)


def _studio_prerequisite_is_stale(
    pipeline_dir: Path,
    project_id: str,
    predecessor: str,
    checkpoint: dict[str, Any],
) -> bool:
    if checkpoint.get("pipeline_type") != "openmontage-studio":
        return False
    try:
        from backlot.studio import approval_is_current
    except ImportError:
        # Fail closed: if the Studio approval module cannot be imported, a
        # Studio pipeline prerequisite cannot be verified and must not
        # authorize downstream advancement.
        return True
    return not approval_is_current(
        pipeline_dir / project_id, predecessor, checkpoint
    )


def _enforce_stage_prerequisites(
    pipeline_dir: Path,
    project_id: str,
    pipeline_type: str | None,
    stage: str,
    status: str,
) -> None:
    """Require completed, approved predecessors before advancing a stage.

    ``in_progress`` and failure heartbeats remain writable so an operator can
    inspect or resume a broken run. Only lifecycle advancement
    (``awaiting_human``/``completed``) is gated.
    """

    if status not in {"awaiting_human", "completed"}:
        return
    if not pipeline_type or pipeline_type == "unknown":
        return

    stages = get_pipeline_stages(pipeline_type)
    if stage not in stages:
        return

    incomplete: list[str] = []
    unapproved: list[str] = []
    for predecessor in stages[: stages.index(stage)]:
        path = _checkpoint_path(pipeline_dir, project_id, predecessor)
        if not path.exists():
            incomplete.append(predecessor)
            continue
        try:
            with open(path, encoding="utf-8") as handle:
                checkpoint = json.load(handle)
            validate_checkpoint(checkpoint)
        except (OSError, json.JSONDecodeError, CheckpointValidationError):
            incomplete.append(predecessor)
            continue
        if (
            checkpoint.get("project_id") != project_id
            or checkpoint.get("pipeline_type") != pipeline_type
            or checkpoint.get("stage") != predecessor
        ):
            incomplete.append(predecessor)
            continue
        legacy_ungated = False
        if (
            checkpoint.get("pipeline_type") == "openmontage-studio"
            and checkpoint.get("status") == "awaiting_human"
            and predecessor != "publish"
            and not _stage_requires_approval(pipeline_type, predecessor)
        ):
            candidate = dict(
                checkpoint, status="completed",
                human_approval_required=False, human_approved=False,
            )
            try:
                validate_checkpoint(candidate)
            except CheckpointValidationError:
                pass
            else:
                legacy_ungated = True
        if checkpoint.get("status") != "completed" and not legacy_ungated:
            incomplete.append(predecessor)
            continue
        if not _simple_narration_completion_is_current(pipeline_dir / project_id, checkpoint):
            incomplete.append(predecessor)
            continue
        metadata = checkpoint.get("metadata")
        if isinstance(metadata, dict) and metadata.get("stale") is True:
            unapproved.append(predecessor)
            continue
        predecessor_artifacts = checkpoint.get("artifacts")
        predecessor_artifacts = predecessor_artifacts if isinstance(predecessor_artifacts, dict) else {}
        predecessor_status = "completed" if checkpoint.get("status") == "completed" or legacy_ungated else checkpoint.get("status")
        if _optional_stage_not_selected(
            pipeline_type, predecessor, predecessor_status, predecessor_artifacts, checkpoint.get("metadata")
        ):
            if not _optional_branch_selection_is_authorized(
                pipeline_type, predecessor, predecessor_status, predecessor_artifacts, checkpoint.get("metadata")
            ):
                unapproved.append(predecessor)
                continue
            continue
        if _stage_requires_approval(pipeline_type, predecessor) and not checkpoint.get(
            "human_approved"
        ):
            unapproved.append(predecessor)
            continue
        if _stage_requires_approval(pipeline_type, predecessor) and _studio_prerequisite_is_stale(
            pipeline_dir, project_id, predecessor, checkpoint
        ):
            unapproved.append(predecessor)

    if incomplete or unapproved:
        details = []
        if incomplete:
            details.append(f"incomplete or missing: {incomplete}")
        if unapproved:
            details.append(f"completed without required approval: {unapproved}")
        raise CheckpointValidationError(
            f"PREREQUISITE VIOLATION: stage {stage!r} cannot advance; "
            + "; ".join(details)
            + f". Pipeline order: {stages}."
        )


def _archive_superseded_checkpoint(path: Path, stage: str) -> None:
    """Copy an existing checkpoint into history/ before it is overwritten.

    Preserves the full run record: stage re-runs (script v1 → v2) and gate
    transitions (awaiting_human → completed) remain reconstructable. Repeated
    in_progress refreshes are NOT archived — they are partial-progress
    heartbeats, not versions.

    Archiving is best-effort and must never crash a checkpoint write: the
    Backlot watcher may hold the file open (Windows denies renames of open
    files), so we copy rather than move, and swallow archival I/O failures.
    """
    if not path.exists():
        return
    try:
        with open(path, encoding="utf-8") as f:
            existing = json.load(f)
    except (json.JSONDecodeError, OSError):
        existing = {}
    if existing.get("status") == "in_progress":
        return

    try:
        import shutil
        stamp = str(existing.get("timestamp", ""))
        safe_stamp = "".join(c for c in stamp if c.isalnum()) or f"{path.stat().st_mtime_ns}"
        history_dir = path.parent / HISTORY_DIRNAME
        history_dir.mkdir(parents=True, exist_ok=True)
        target = history_dir / f"checkpoint_{stage}_{safe_stamp}.json"
        if target.exists():
            target = history_dir / f"checkpoint_{stage}_{safe_stamp}_{path.stat().st_mtime_ns}.json"
        shutil.copyfile(path, target)
    except OSError:
        import logging
        logging.getLogger(__name__).warning(
            "Could not archive superseded checkpoint %s to history/", path
        )


def _decision_log_path(pipeline_dir: Path, project_id: str) -> Path:
    return pipeline_dir / project_id / "decision_log.json"


def _merge_decision_log(
    pipeline_dir: Path, project_id: str, new_log: dict[str, Any]
) -> None:
    """Append new decisions to the project-level decision log.

    Each stage may produce decisions. This function merges them into a
    single cumulative file so reviewers and the bench can inspect the
    full audit trail.
    """
    path = _decision_log_path(pipeline_dir, project_id)
    if path.exists():
        with open(path, encoding="utf-8") as f:
            existing = json.load(f)
    else:
        existing = {
            "version": "1.0",
            "project_id": project_id,
            "decisions": [],
        }

    existing_ids = {d["decision_id"] for d in existing.get("decisions", [])}
    for decision in new_log.get("decisions", []):
        if decision.get("decision_id") not in existing_ids:
            existing["decisions"].append(decision)

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(existing, f, indent=2)


def invalidate_checkpoint(
    pipeline_dir: Path,
    project_id: str,
    stage: str,
    *,
    status: str = "in_progress",
    reason: str,
    cause: dict[str, Any],
) -> Path:
    """Archive and mark an existing downstream approval stale without advancing it."""
    path = _checkpoint_path(pipeline_dir, project_id, stage)
    with open(path, encoding="utf-8") as handle:
        current = json.load(handle)
    validate_checkpoint(current)
    if current.get("status") != "completed":
        raise CheckpointValidationError(f"Stage {stage!r} has no completed approval to invalidate")
    metadata = dict(current.get("metadata") or {})
    metadata["stale"] = True
    metadata["stale_reason"] = reason
    metadata["stale_cause"] = cause
    updated = dict(current)
    updated["status"] = status
    updated["human_approved"] = False
    updated["timestamp"] = datetime.now(timezone.utc).isoformat()
    updated["metadata"] = metadata
    validate_checkpoint(updated)
    tmp_path = path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(updated, handle, indent=2)
    _archive_superseded_checkpoint(path, stage)
    os.replace(tmp_path, path)
    return path


def revise_completed_ungated_checkpoint(
    pipeline_dir: Path,
    project_id: str,
    stage: str,
    artifacts: dict[str, Any],
    *,
    pipeline_type: Optional[str] = None,
    metadata: Optional[dict] = None,
) -> Path:
    path = _checkpoint_path(pipeline_dir, project_id, stage)
    with open(path, encoding="utf-8") as handle:
        current = json.load(handle)
    if current.get("stage") != stage:
        raise CheckpointValidationError(f"Checkpoint stage mismatch for {stage!r}")
    if _stage_requires_approval(current.get("pipeline_type") or pipeline_type, stage):
        raise CheckpointValidationError(f"Stage {stage!r} requires the normal approval route")
    updated = dict(current)
    updated.setdefault("version", "1.0")
    updated.setdefault("project_id", project_id)
    updated.setdefault("checkpoint_policy", "guided")
    updated["pipeline_type"] = current.get("pipeline_type") or pipeline_type
    updated["status"] = "completed"
    updated["human_approval_required"] = False
    updated["human_approved"] = False
    updated["artifacts"] = artifacts
    updated["timestamp"] = datetime.now(timezone.utc).isoformat()
    if metadata is not None:
        updated["metadata"] = metadata
    validate_checkpoint(updated)
    tmp_path = path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(updated, handle, indent=2)
    _archive_superseded_checkpoint(path, stage)
    os.replace(tmp_path, path)
    return path


def write_checkpoint(
    pipeline_dir: Path,
    project_id: str,
    stage: str,
    status: str,
    artifacts: dict[str, Any],
    *,
    pipeline_type: Optional[str] = None,
    style_playbook: Optional[str] = None,
    checkpoint_policy: str = "guided",
    human_approval_required: bool = False,
    human_approved: bool = False,
    review: Optional[dict] = None,
    cost_snapshot: Optional[dict] = None,
    error: Optional[str] = None,
    metadata: Optional[dict] = None,
) -> Path:
    """Write a checkpoint file for a pipeline stage."""
    # Backfill identity fields from the project marker so omitted kwargs
    # cannot bypass either gate enforcement or style validation.
    marker = None
    marker_path = pipeline_dir / project_id / PROJECT_MARKER_FILENAME
    if marker_path.exists() and (not pipeline_type or not style_playbook):
        try:
            with open(marker_path, encoding="utf-8") as f:
                marker = json.load(f)
        except (json.JSONDecodeError, OSError):
            marker = None
    if isinstance(marker, dict):
        if not pipeline_type and marker.get("pipeline_type"):
            pipeline_type = marker["pipeline_type"]
        if not style_playbook and marker.get("style_playbook"):
            style_playbook = marker["style_playbook"]
    _validate_style_playbook(style_playbook)

    valid_stages = (
        set(get_pipeline_stages(pipeline_type)) if pipeline_type
        else ALL_KNOWN_STAGES
    )
    if stage not in valid_stages:
        raise ValueError(
            f"Invalid stage: {stage!r} for pipeline {pipeline_type!r}. "
            f"Valid stages: {sorted(valid_stages)}"
        )

    # --- Gate enforcement (GI-4) ---
    # The pipeline manifest is the binding source of truth for whether a stage
    # gates on human approval; a caller may gate MORE strictly (e.g. a
    # manual_all checkpoint policy) but never less. A gated stage can only be
    # written "completed" with explicit evidence of approval
    # (human_approved=True). Skipping a gate is a hard error.
    #
    # Enforcement happens at write time only: pre-existing checkpoints written
    # before gating (or by hand) still read as completed — deliberate
    # back-compat so in-flight and legacy projects keep resuming.
    manifest_gate = _stage_requires_approval(pipeline_type, stage)
    gated = bool(manifest_gate) or human_approval_required
    optional_not_selected = _optional_stage_not_selected(
        pipeline_type, stage, status, artifacts, metadata
    )
    if optional_not_selected and not _optional_branch_selection_is_authorized(
        pipeline_type, stage, status, artifacts, metadata
    ):
        raise CheckpointValidationError(
            f"Optional branch {stage!r} marked 'not_selected' without Studio route "
            f"authorization. Use backlot.studio.select_narration_branch instead of "
            f"writing the checkpoint directly."
        )
    if not _simple_narration_completion_is_authorized(
        pipeline_type, stage, status, artifacts, metadata
    ):
        raise CheckpointValidationError(
            "Simple narration completion requires the digest-bound Backlot Done route"
        )
    if gated:
        human_approval_required = True
        if status == "completed" and not human_approved and not optional_not_selected:
            gate_source = (
                f"human_approval_default: true in the {pipeline_type!r} manifest"
                if manifest_gate
                else "human_approval_required=True was passed by the caller"
            )
            raise CheckpointValidationError(
                f"GATE VIOLATION: stage {stage!r} requires human approval "
                f"({gate_source}) but status='completed' was written without "
                f"human_approved=True. Correct protocol: write "
                f"status='awaiting_human', present the artifact summary to the "
                f"user, END YOUR TURN, and only after the user approves "
                f"re-write with status='completed', human_approved=True."
            )

    _enforce_stage_prerequisites(
        pipeline_dir,
        project_id,
        pipeline_type,
        stage,
        status,
    )

    checkpoint = {
        "version": "1.0",
        "project_id": project_id,
        "pipeline_type": pipeline_type or "unknown",
        "stage": stage,
        "status": status,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "checkpoint_policy": checkpoint_policy,
        "human_approval_required": human_approval_required,
        "human_approved": human_approved,
        "artifacts": artifacts,
    }
    if style_playbook is not None:
        checkpoint["style_playbook"] = style_playbook
    if review is not None:
        checkpoint["review"] = review
    if cost_snapshot is not None:
        checkpoint["cost_snapshot"] = cost_snapshot
    if error is not None:
        checkpoint["error"] = error
    if metadata is not None:
        checkpoint["metadata"] = metadata

    # Merge decision_log: if this checkpoint carries new decisions,
    # append them to the project-level decision log file, then write the
    # reference back into relevant artifacts so downstream consumers can find it.
    if "decision_log" in artifacts and isinstance(artifacts["decision_log"], dict):
        log_ref = str(_decision_log_path(pipeline_dir, project_id))

        # Write decision_log_ref into proposal_packet and render_report
        # artifacts if they are present in this checkpoint.
        for artifact_key in ("proposal_packet", "render_report"):
            if artifact_key in artifacts and isinstance(artifacts[artifact_key], dict):
                plan_or_top = artifacts[artifact_key]
                # proposal_packet stores it under production_plan
                if artifact_key == "proposal_packet":
                    plan = plan_or_top.get("production_plan")
                    if isinstance(plan, dict):
                        plan["decision_log_ref"] = log_ref
                else:
                    plan_or_top["decision_log_ref"] = log_ref

    validate_checkpoint(checkpoint, optional_not_selected=optional_not_selected)

    # Reject invalid stage/artifact payloads before persisting their decisions.
    if "decision_log" in artifacts and isinstance(artifacts["decision_log"], dict):
        _merge_decision_log(pipeline_dir, project_id, artifacts["decision_log"])

    path = _checkpoint_path(pipeline_dir, project_id, stage)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Serialize to a temp file first so a mid-write failure (disk full,
    # unserializable metadata) can never leave the stage with a truncated
    # current checkpoint; then archive the superseded file and swap in the
    # new one atomically.
    tmp_path = path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(checkpoint, f, indent=2)
    # Preserve run history: a superseded completed/awaiting_human checkpoint
    # is copied to history/ (stage versioning, gate audit trail, replay).
    _archive_superseded_checkpoint(path, stage)
    os.replace(tmp_path, path)

    return path


def read_checkpoint(
    pipeline_dir: Path, project_id: str, stage: str
) -> Optional[dict[str, Any]]:
    """Read a checkpoint file. Returns None if not found."""
    path = _checkpoint_path(pipeline_dir, project_id, stage)
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as f:
        checkpoint = json.load(f)
    validate_checkpoint(checkpoint)
    return checkpoint


def get_latest_checkpoint(
    pipeline_dir: Path, project_id: str
) -> Optional[dict[str, Any]]:
    """Find the most recent checkpoint for a project (by file mtime)."""
    project_dir = pipeline_dir / project_id
    if not project_dir.exists():
        return None

    checkpoints = sorted(
        project_dir.glob("checkpoint_*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not checkpoints:
        return None

    with open(checkpoints[0], encoding="utf-8") as f:
        checkpoint = json.load(f)
    validate_checkpoint(checkpoint)
    return checkpoint


def get_completed_stages(
    pipeline_dir: Path, project_id: str, pipeline_type: str | None = None
) -> list[str]:
    """Return list of stages that have a completed checkpoint.

    When pipeline_type is provided, only checks stages defined in that
    pipeline's manifest and requires their recorded pipeline_type to match —
    preventing false positives from a previous pipeline's shared stages.
    """
    stages_to_check = get_pipeline_stages(pipeline_type)
    completed = []
    for stage in stages_to_check:
        cp = read_checkpoint(pipeline_dir, project_id, stage)
        metadata = cp.get("metadata") if cp else None
        legacy_ungated = False
        if (
            cp
            and cp.get("pipeline_type") == "openmontage-studio"
            and cp.get("status") == "awaiting_human"
            and stage != "publish"
            and not _stage_requires_approval(pipeline_type, stage)
            and not (isinstance(metadata, dict) and metadata.get("stale") is True)
        ):
            candidate = dict(cp, status="completed", human_approval_required=False, human_approved=False)
            try:
                validate_checkpoint(candidate)
            except CheckpointValidationError:
                pass
            else:
                legacy_ungated = True
        if (
            cp
            and (cp.get("status") == "completed" or legacy_ungated)
            and not (isinstance(metadata, dict) and metadata.get("stale") is True)
            and (pipeline_type is None or cp.get("pipeline_type") == pipeline_type)
            and _simple_narration_completion_is_current(pipeline_dir / project_id, cp)
        ):
            artifacts = cp.get("artifacts") if isinstance(cp.get("artifacts"), dict) else {}
            if _optional_stage_not_selected(
                pipeline_type, stage, "completed" if not legacy_ungated else cp.get("status"), artifacts, metadata
            ):
                if _optional_branch_selection_is_authorized(
                    pipeline_type, stage, "completed", artifacts, metadata
                ):
                    completed.append(stage)
                continue
            if (
                cp.get("pipeline_type") == "openmontage-studio"
                and _stage_requires_approval(pipeline_type, stage)
                and _studio_prerequisite_is_stale(pipeline_dir, project_id, stage, cp)
            ):
                continue
            completed.append(stage)
    return completed


def get_next_stage(
    pipeline_dir: Path, project_id: str, pipeline_type: str | None = None
) -> Optional[str]:
    """Determine the next stage to run based on completed checkpoints.

    Uses pipeline-specific stage order so that pipelines with different
    stage sequences (e.g. cinematic vs explainer) progress correctly.
    """
    stages = get_pipeline_stages(pipeline_type) if pipeline_type else STAGES
    completed = set(get_completed_stages(pipeline_dir, project_id, pipeline_type))
    for stage in stages:
        if stage not in completed:
            return stage
    return None
