import json

from backlot.state import _build_stage_rail, load_board_state, summarize_project
from backlot.studio import _first_applicable_incomplete_stage, _next_action_text


def _stage(name, status="pending", **extra):
    return {"name": name, "status": status, **extra}


def test_next_action_skips_completed_source_only_narration():
    stages = [
        _stage("script", "completed"),
        _stage("narration_lines", "completed", approval_status="not_selected"),
        _stage("scene_plan", "in_progress"),
    ]

    assert _next_action_text(stages, None) == (
        "Your agent is working on scene plan in the same conversation. This page updates as it finishes."
    )


def test_next_action_reopens_pending_narration_after_production_started():
    stages = [
        _stage("script", "completed"),
        _stage("narration_lines", "pending"),
        _stage("scene_plan", "completed"),
        _stage("assets", "in_progress"),
    ]

    assert _first_applicable_incomplete_stage(stages)["name"] == "narration_lines"
    assert _next_action_text(stages, None) == (
        "Open Narration Studio and explicitly confirm the current narration before scene planning, rendering, or export can continue."
    )


def test_pending_narration_remains_active_before_production_starts():
    stages = [
        _stage("script", "completed"),
        _stage("narration_lines", "pending"),
        _stage("scene_plan", "pending"),
    ]

    active = _first_applicable_incomplete_stage(stages)
    assert active["name"] == "narration_lines"
    assert _next_action_text(stages, None) == (
        "Open Narration Studio and explicitly confirm the current narration before scene planning, rendering, or export can continue."
    )


def test_explicit_source_only_marker_skips_narration_regardless_of_legacy_status():
    stages = [
        _stage("script", "completed"),
        _stage(
            "narration_lines",
            "awaiting_human",
            optional=True,
            optional_branch="not_selected",
            approval_status="not_selected",
        ),
        _stage("scene_plan", "pending"),
    ]

    assert _first_applicable_incomplete_stage(stages)["name"] == "scene_plan"
    assert "scene plan" in _next_action_text(stages, None)
    assert "narration" not in _next_action_text(stages, None)
    assert "scene plan" in _next_action_text(stages, stages[1])
    assert "narration" not in _next_action_text(stages, stages[1])


def test_source_only_failed_marker_does_not_mask_next_stage_failure():
    stages = [
        _stage("narration_lines", "failed", optional_branch="not_selected"),
        _stage("scene_plan", "failed"),
    ]

    assert "scene plan stage failed" in _next_action_text(stages, None)


def test_next_action_preserves_review_failure_and_completion_guidance():
    review = _stage("script", "awaiting_human")
    assert "review the script checkpoint" in _next_action_text([review], review)
    failed = _stage("assets", "failed")
    assert "assets stage failed" in _next_action_text([failed], None)
    complete = _stage("publish", "completed")
    assert _next_action_text([complete], None) == "Every stage is complete. Review the local export."


def test_board_projects_existing_optional_branch_without_exposing_other_metadata():
    pipeline = {
        "stages": [
            {"name": "narration_lines", "gated": True, "optional": True, "produces": ["narration_lines"]},
            {"name": "scene_plan", "gated": True, "produces": ["scene_plan"]},
        ]
    }
    checkpoints = {
        "narration_lines": {
            "status": "completed",
            "human_approved": False,
            "artifacts": {},
            "metadata": {
                "optional_branch": "not_selected",
                "selection_reason": "private working note",
                "partial_progress": {"step": "done"},
            },
        }
    }

    rail = _build_stage_rail(pipeline, checkpoints, {})
    narration = rail[0]
    assert narration["optional"] is True
    assert narration["optional_branch"] == "not_selected"
    assert narration["partial_progress"] == {"step": "done"}
    assert "selection_reason" not in narration
    assert rail[1]["optional_branch"] is None


def test_board_legacy_checkpoint_has_null_optional_branch():
    pipeline = {"stages": [{"name": "script", "gated": True, "produces": ["script"]}]}
    rail = _build_stage_rail(pipeline, {"script": {"status": "completed", "artifacts": {}}}, {})
    assert rail[0]["optional_branch"] is None


def test_real_checkpoint_shape_flows_into_board_state(tmp_path):
    project = tmp_path / "film"
    project.mkdir()
    (project / "project.json").write_text(json.dumps({
        "project_id": "film",
        "title": "Film",
        "pipeline_type": "openmontage-studio",
    }), encoding="utf-8")
    (project / "checkpoint_narration_lines.json").write_text(json.dumps({
        "version": "1.0",
        "project_id": "film",
        "pipeline_type": "openmontage-studio",
        "stage": "narration_lines",
        "status": "completed",
        "human_approved": False,
        "artifacts": {},
        "metadata": {"optional_branch": "not_selected"},
    }), encoding="utf-8")

    state = load_board_state(project)
    narration = next(stage for stage in state["stages"] if stage["name"] == "narration_lines")
    assert narration["optional_branch"] == "not_selected"

    (project / "checkpoint_narration_lines.json").write_text(json.dumps({
        "version": "1.0",
        "project_id": "film",
        "pipeline_type": "openmontage-studio",
        "stage": "narration_lines",
        "status": "awaiting_human",
        "human_approved": False,
        "artifacts": {},
        "metadata": {"optional_branch": "not_selected"},
    }), encoding="utf-8")
    summary = summarize_project(project)
    assert summary["active_stage"] != "narration_lines"
    assert summary["awaiting_human"] is False
