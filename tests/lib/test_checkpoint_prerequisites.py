import json

import pytest
from tests.contracts.test_phase0_contracts import sample_artifact

from lib.checkpoint import (
    CheckpointValidationError,
    get_next_stage,
    init_project,
    validate_checkpoint,
    write_checkpoint,
)


def _script_artifact() -> dict:
    return {
        "version": "1.0",
        "title": "Smoke",
        "total_duration_seconds": 1,
        "sections": [
            {
                "id": "s1",
                "text": "One second.",
                "start_seconds": 0,
                "end_seconds": 1,
            }
        ],
    }


def test_later_stage_cannot_skip_a_missing_predecessor(tmp_path) -> None:
    init_project(
        "run",
        title="Run",
        pipeline_type="framework-smoke",
        pipeline_dir=tmp_path,
    )

    with pytest.raises(CheckpointValidationError, match="PREREQUISITE VIOLATION"):
        write_checkpoint(
            tmp_path,
            "run",
            "script",
            "completed",
            {"script": _script_artifact()},
            pipeline_type="framework-smoke",
            human_approved=True,
        )


def test_later_stage_rejects_unapproved_gated_predecessor(tmp_path) -> None:
    project_dir = init_project(
        "run",
        title="Run",
        pipeline_type="framework-smoke",
        pipeline_dir=tmp_path,
    )
    predecessor_path = write_checkpoint(
        tmp_path,
        "run",
        "research",
        "awaiting_human",
        {"research_brief": sample_artifact("research_brief")},
        pipeline_type="framework-smoke",
    )
    predecessor = json.loads(predecessor_path.read_text(encoding="utf-8"))
    predecessor["status"] = "completed"
    predecessor["human_approved"] = False
    predecessor_path.write_text(json.dumps(predecessor), encoding="utf-8")

    with pytest.raises(CheckpointValidationError, match="completed without required approval"):
        write_checkpoint(
            tmp_path,
            "run",
            "script",
            "completed",
            {"script": _script_artifact()},
            pipeline_type="framework-smoke",
            human_approved=True,
        )


def test_malformed_predecessor_cannot_forge_completion(tmp_path) -> None:
    project_dir = init_project(
        "run",
        title="Run",
        pipeline_type="framework-smoke",
        pipeline_dir=tmp_path,
    )
    (project_dir / "checkpoint_research.json").write_text(
        json.dumps({"status": "completed", "human_approved": True}),
        encoding="utf-8",
    )

    with pytest.raises(CheckpointValidationError, match="incomplete or missing"):
        write_checkpoint(
            tmp_path,
            "run",
            "script",
            "completed",
            {"script": _script_artifact()},
            pipeline_type="framework-smoke",
            human_approved=True,
        )


def test_in_progress_heartbeat_is_not_blocked_by_prerequisites(tmp_path) -> None:
    init_project(
        "run",
        title="Run",
        pipeline_type="framework-smoke",
        pipeline_dir=tmp_path,
    )

    path = write_checkpoint(
        tmp_path,
        "run",
        "script",
        "in_progress",
        {},
        pipeline_type="framework-smoke",
    )

    assert path.exists()


def test_unknown_style_playbook_fails_before_project_creation(tmp_path) -> None:
    with pytest.raises(CheckpointValidationError, match="style_playbook"):
        init_project(
            "run",
            title="Run",
            pipeline_type="framework-smoke",
            pipeline_dir=tmp_path,
            style_playbook="does-not-exist",
        )

    assert not (tmp_path / "run").exists()


def test_marker_derived_unknown_playbook_blocks_later_writes(tmp_path) -> None:
    project_dir = tmp_path / "run"
    project_dir.mkdir()
    (project_dir / "project.json").write_text(
        json.dumps({
            "version": "1.0",
            "project_id": "run",
            "pipeline_type": "framework-smoke",
            "style_playbook": "does-not-exist",
        }),
        encoding="utf-8",
    )

    with pytest.raises(CheckpointValidationError, match="style_playbook"):
        write_checkpoint(tmp_path, "run", "research", "in_progress", {})


def test_scene_plan_waits_for_approved_narration_checkpoint(tmp_path) -> None:
    init_project("run", title="Run", pipeline_type="openmontage-studio", pipeline_dir=tmp_path)
    with pytest.raises(CheckpointValidationError, match="PREREQUISITE VIOLATION"):
        write_checkpoint(
            tmp_path, "run", "scene_plan", "completed", {"scene_plan": sample_artifact("scene_plan")},
            pipeline_type="openmontage-studio",
            human_approved=True,
        )


def test_source_only_film_skips_unselected_optional_narration(tmp_path) -> None:
    project = init_project("run", title="Run", pipeline_type="openmontage-studio", pipeline_dir=tmp_path)
    write_checkpoint(
        tmp_path, "run", "research", "completed",
        {"research_brief": sample_artifact("research_brief")},
        pipeline_type="openmontage-studio",
    )
    proposal = sample_artifact("proposal_packet")
    proposal["approval"] = {"status": "approved"}
    proposal["production_plan"]["render_runtime"] = "hyperframes"
    write_checkpoint(
        tmp_path, "run", "proposal", "completed", {"proposal_packet": proposal},
        pipeline_type="openmontage-studio", human_approved=True,
    )
    write_checkpoint(
        tmp_path, "run", "script", "completed", {"script": _script_artifact()},
        pipeline_type="openmontage-studio", human_approved=True,
    )
    write_checkpoint(
        tmp_path, "run", "narration_lines", "completed", {},
        pipeline_type="openmontage-studio",
        metadata={"optional_branch": "not_selected"},
    )

    assert get_next_stage(tmp_path, "run", "openmontage-studio") == "scene_plan"
    write_checkpoint(
        tmp_path, "run", "scene_plan", "awaiting_human",
        {"scene_plan": sample_artifact("scene_plan")},
        pipeline_type="openmontage-studio",
    )


def test_selected_narration_still_requires_its_gate(tmp_path) -> None:
    init_project("run", title="Run", pipeline_type="openmontage-studio", pipeline_dir=tmp_path)
    with pytest.raises(CheckpointValidationError, match="GATE VIOLATION"):
        write_checkpoint(
            tmp_path, "run", "narration_lines", "completed",
            {"narration_lines": {"version": "1.0", "source_language": "en", "lines": []}},
            pipeline_type="openmontage-studio",
            metadata={"optional_branch": "selected"},
        )


def test_narration_checkpoint_requires_its_canonical_artifact(tmp_path) -> None:
    with pytest.raises(CheckpointValidationError, match="canonical artifact 'narration_lines'"):
        validate_checkpoint({
            "stage": "narration_lines", "status": "awaiting_human",
            "pipeline_type": "openmontage-studio", "artifacts": {},
        })
