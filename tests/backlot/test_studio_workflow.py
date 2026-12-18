from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import pytest

from backlot import studio
from lib.checkpoint import write_checkpoint
from tests.contracts.test_phase0_contracts import sample_artifact


REPO_ROOT = Path(__file__).resolve().parents[2]


def _script() -> dict:
    return {
        "version": "1.0",
        "title": "Readable script",
        "total_duration_seconds": 8,
        "sections": [{
            "id": "s01",
            "text": "A readable source line.",
            "start_seconds": 0,
            "end_seconds": 8,
            "source_ref": "dp_example",
        }],
    }


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _approve_stage_with_document(project: Path, stage: str, artifact_name: str, **kwargs) -> dict:
    checkpoint = studio._load_checkpoint_file(project, stage)
    artifact = checkpoint["artifacts"][artifact_name]
    studio.save_document(project, stage, {
        "content": studio._artifact_markdown(artifact_name, artifact),
        "title": stage.replace("_", " ").title(), "kind": stage, "artifact": artifact,
    })
    checkpoint = studio._load_checkpoint_file(project, stage)
    return studio.record_gate_decision(
        project, stage, "approve", kwargs.pop("feedback", ""),
        studio.checkpoint_fingerprint(checkpoint, project), **kwargs,
    )


def _openmontage_script_gate(project: Path) -> dict:
    _write_json(project / "project.json", {
        "project_id": project.name,
        "pipeline_type": "openmontage-studio",
        "title": "Film",
    })
    # research is not a gated stage (human_approval_default: false)
    write_checkpoint(
        project.parent, project.name, "research", "completed",
        {"research_brief": sample_artifact("research_brief")},
        pipeline_type="openmontage-studio",
    )

    proposal = sample_artifact("proposal_packet")
    proposal["approval"] = {"status": "pending"}
    proposal["production_plan"]["render_runtime"] = "hyperframes"
    write_checkpoint(
        project.parent, project.name, "proposal", "awaiting_human",
        {"proposal_packet": proposal}, pipeline_type="openmontage-studio",
    )
    _approve_stage_with_document(project, "proposal", "proposal_packet")

    script = _script()
    write_checkpoint(
        project.parent, project.name, "script", "awaiting_human",
        {"script": script}, pipeline_type="openmontage-studio",
    )
    return script


def test_completed_ungated_research_does_not_require_studio_approval(tmp_path):
    project = tmp_path / "film"
    _write_json(project / "project.json", {
        "project_id": project.name,
        "pipeline_type": "openmontage-studio",
        "title": "Film",
    })
    write_checkpoint(
        project.parent, project.name, "research", "completed",
        {"research_brief": sample_artifact("research_brief")},
        pipeline_type="openmontage-studio",
    )

    progress = studio.get_progress(project)
    research = next(stage for stage in progress["stages"] if stage["name"] == "research")

    assert research["gate"] is False
    assert research["completed"] is True
    assert research["approved"] is True
    assert research["approval_status"] == "not_required"
    assert research["awaiting_review"] is False
    assert progress["awaiting_human_stage"] is None
    assert progress["active_stage"] == "proposal"


def test_studio_javascript_parses() -> None:
    source = (REPO_ROOT / "backlot" / "ui" / "studio.js").read_text(encoding="utf-8")
    result = subprocess.run(
        ["node", "--input-type=module", "--check"],
        input=source.encode("utf-8"),
        capture_output=True,
        cwd=REPO_ROOT,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")


def test_studio_mocked_vertical_slice_boots_and_renders_workspace() -> None:
    result = subprocess.run(
        ["node", str(REPO_ROOT / "tests" / "backlot" / "studio_ui_harness.mjs")],
        capture_output=True,
        cwd=REPO_ROOT,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")


def test_workflow_guidance_mocked_ui_removes_setup_panel_and_preserves_documents() -> None:
    result = subprocess.run(
        ["node", str(REPO_ROOT / "tests" / "backlot" / "workflow_guidance_ui_harness.mjs")],
        capture_output=True,
        cwd=REPO_ROOT,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")


def test_approved_fingerprint_is_reproducible_from_approved_state(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Script", "kind": "script", "artifact": script,
    })
    checkpoint = studio._load_checkpoint_file(project, "script")
    result = studio.record_gate_decision(
        project, "script", "approve", "", studio.checkpoint_fingerprint(checkpoint, project)
    )

    approved = studio._load_checkpoint_file(project, "script")
    assert result["receipt"]["approved_fingerprint"] == studio.checkpoint_fingerprint(approved, project)
    assert result["receipt"]["approved_fingerprint"] == studio.checkpoint_fingerprint(dict(approved), project)


def test_source_language_narration_can_be_approved_without_translation(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    _approve_stage_with_document(project, "script", "script")
    artifact = {"version": "1.0", "source_language": "en", "lines": [{
        "line_id": "s01-l001", "scene_id": "s01", "source_text": "A readable source line.",
    }]}
    _write_json(project / "artifacts" / "narration_lines.json", artifact)
    write_checkpoint(
        project.parent, project.name, "narration_lines", "awaiting_human",
        {"narration_lines": artifact}, pipeline_type="openmontage-studio",
        metadata={"optional_branch": "selected"},
    )
    checkpoint = studio._load_checkpoint_file(project, "narration_lines")
    take_path = project / "narration_takes" / "s01-l001" / "take-source.mp3"
    take_path.parent.mkdir(parents=True, exist_ok=True)
    take_path.write_bytes(b"mock source narration")
    take_digest = studio._file_sha256(take_path)
    _write_json(project / "narration_takes" / "s01-l001" / "index.json", {
        "line_id": "s01-l001", "selected_take_id": "take-source", "takes": [{
            "take_id": "take-source", "file": "take-source.mp3", "kind": "synthetic",
            "sha256": take_digest, "language": "en",
            "provenance": {"provider": "ai33", "voice_id": "clone_123", "narration_digest": studio._narration_artifact_state(project)["digest"]},
            "transcript": {"segments": [{"words": [{"word": "A", "start": 0, "end": 1}]}], "reviewed": True},
        }],
    })
    studio.save_document(project, "narration_lines", {
        "content": studio._artifact_markdown("narration_lines", artifact),
        "title": "Narration", "kind": "narration_lines", "artifact": artifact,
    })

    checkpoint = studio._load_checkpoint_file(project, "narration_lines")
    result = studio.record_gate_decision(
        project, "narration_lines", "approve", "", studio.checkpoint_fingerprint(checkpoint, project)
    )

    assert result["status"] == "completed"


def test_first_agent_authored_document_is_candidate_not_synchronized(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    failed = studio._load_checkpoint_file(project, "script")
    failed["status"] = "failed"
    failed["artifacts"] = {}
    _write_json(project / "checkpoint_script.json", failed)
    script = _script()

    document = studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Script", "kind": "script", "artifact": script,
    })

    assert document["projection_status"] == "draft"
    assert document["versions"][-1]["candidate_artifact_digest"] == studio._canonical_json_digest(script)
    assert document["artifact_digest"] is None


def test_translation_save_invalidates_stale_checkpoint_review(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    _approve_stage_with_document(project, "script", "script")
    artifact = {"version": "1.0", "source_language": "en", "lines": [{
        "line_id": "s01-l001", "scene_id": "s01", "source_text": "Original source.",
    }]}
    _write_json(project / "artifacts" / "narration_lines.json", artifact)
    write_checkpoint(
        project.parent, project.name, "narration_lines", "awaiting_human",
        {"narration_lines": artifact}, pipeline_type="openmontage-studio",
    )
    digest = studio._narration_artifact_state(project)["digest"]

    result = studio.save_narration_translations(project, {
        "expected_digest": digest, "target_language": "si",
        "lines": [{"line_id": "s01-l001", "translated_text": "Reviewed translation."}],
    })

    saved_checkpoint = studio._load_checkpoint_file(project, "narration_lines")
    assert saved_checkpoint["artifacts"]["narration_lines"]["lines"][0]["translated_text"] == "Reviewed translation."
    assert saved_checkpoint["status"] == "awaiting_human"
    assert saved_checkpoint["human_approved"] is False


def test_receipt_does_not_validate_a_different_completed_checkpoint(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Script", "kind": "script", "artifact": script,
    })
    checkpoint = studio._load_checkpoint_file(project, "script")
    result = studio.record_gate_decision(
        project, "script", "approve", "", studio.checkpoint_fingerprint(checkpoint, project)
    )
    replaced = dict(checkpoint, timestamp="2030-01-01T00:00:00+00:00", status="completed", human_approved=True)
    _write_json(project / "checkpoint_script.json", replaced)

    stage = next(stage for stage in studio.get_progress(project)["stages"] if stage["name"] == "script")

    assert result["receipt"]["approved_fingerprint"]
    assert stage["approved"] is False
    assert stage["approval_status"] == "stale"


def test_proposal_apply_preserves_pending_approval_and_render_runtime(tmp_path):
    project = tmp_path / "film"
    _write_json(project / "project.json", {
        "project_id": project.name,
        "pipeline_type": "openmontage-studio",
        "title": "Film",
    })
    write_checkpoint(
        project.parent, project.name, "research", "completed",
        {"research_brief": sample_artifact("research_brief")},
        pipeline_type="openmontage-studio",
    )
    proposal = sample_artifact("proposal_packet")
    proposal["approval"] = {"status": "pending"}
    proposal["production_plan"]["render_runtime"] = "hyperframes"
    write_checkpoint(
        project.parent, project.name, "proposal", "awaiting_human",
        {"proposal_packet": proposal}, pipeline_type="openmontage-studio",
    )
    # Write the standalone artifact file so the digest check passes.
    _write_json(project / "artifacts" / "proposal_packet.json", proposal)
    document = studio.save_document(project, "proposal", {
        "content": studio._artifact_markdown("proposal_packet", proposal),
        "title": "Proposal", "kind": "proposal", "artifact": proposal,
    })
    revised = json.loads(json.dumps(proposal))
    revised["approval"]["status"] = "approved"

    secret = "proposal-fixture-secret"
    original_runtime = revised["production_plan"]["render_runtime"]
    revised["production_plan"]["render_runtime"] = secret
    with pytest.raises(studio.StudioError, match="selected renderer is locked|render_runtime is locked") as raised:
        studio.apply_document_artifact(project, "proposal", {
            "expected_version": document["version"], "expected_sha256": document["sha256"],
            "expected_artifact_digest": studio._canonical_json_digest(proposal),
            "expected_candidate_digest": document["candidate_artifact"]["sha256"], "artifact": revised,
        })
    assert secret not in raised.value.detail
    assert "Failed validating" not in raised.value.detail
    assert "On instance" not in raised.value.detail
    assert "On schema" not in raised.value.detail
    assert len(raised.value.detail) <= 500
    assert studio._load_checkpoint_file(project, "proposal")["artifacts"]["proposal_packet"] == proposal

    revised["production_plan"]["render_runtime"] = original_runtime
    revised["concept_options"] = revised["concept_options"][:2]
    with pytest.raises(studio.StudioError) as raised:
        studio.apply_document_artifact(project, "proposal", {
            "expected_version": document["version"], "expected_sha256": document["sha256"],
            "expected_artifact_digest": studio._canonical_json_digest(proposal),
            "expected_candidate_digest": document["candidate_artifact"]["sha256"], "artifact": revised,
        })
    assert secret not in raised.value.detail
    assert "Failed validating" not in raised.value.detail
    assert "On instance" not in raised.value.detail
    assert "On schema" not in raised.value.detail
    assert len(raised.value.detail) <= 500
    assert studio._load_checkpoint_file(project, "proposal")["artifacts"]["proposal_packet"] == proposal

    revised["concept_options"] = proposal["concept_options"]
    result = studio.apply_document_artifact(project, "proposal", {
        "expected_version": document["version"], "expected_sha256": document["sha256"],
        "expected_artifact_digest": studio._canonical_json_digest(proposal),
        "expected_candidate_digest": document["candidate_artifact"]["sha256"], "artifact": revised,
    })

    applied = result["checkpoint"]["artifacts"]["proposal_packet"]
    assert applied["approval"]["status"] == "pending"
    # Finding 5: render_runtime must be preserved through canonical apply.
    assert applied["production_plan"]["render_runtime"] == "hyperframes"
    assert result["checkpoint"]["status"] == "awaiting_human"


@pytest.mark.parametrize("submitted_runtime", ["remotion", None])
def test_proposal_apply_rejects_render_runtime_change(tmp_path, submitted_runtime):
    """Finding 5: changing or removing a locked render_runtime through canonical apply
    must be rejected."""
    project = tmp_path / "film"
    _write_json(project / "project.json", {
        "project_id": project.name,
        "pipeline_type": "openmontage-studio",
        "title": "Film",
    })
    write_checkpoint(
        project.parent, project.name, "research", "completed",
        {"research_brief": sample_artifact("research_brief")},
        pipeline_type="openmontage-studio",
    )
    proposal = sample_artifact("proposal_packet")
    proposal["approval"] = {"status": "pending"}
    proposal["production_plan"]["render_runtime"] = "hyperframes"
    write_checkpoint(
        project.parent, project.name, "proposal", "awaiting_human",
        {"proposal_packet": proposal}, pipeline_type="openmontage-studio",
    )
    _write_json(project / "artifacts" / "proposal_packet.json", proposal)
    document = studio.save_document(project, "proposal", {
        "content": studio._artifact_markdown("proposal_packet", proposal),
        "title": "Proposal", "kind": "proposal", "artifact": proposal,
    })
    revised = json.loads(json.dumps(proposal))
    if submitted_runtime is None:
        revised["production_plan"].pop("render_runtime")
    else:
        revised["production_plan"]["render_runtime"] = submitted_runtime

    with pytest.raises(studio.StudioError, match="render_runtime is locked"):
        studio.apply_document_artifact(project, "proposal", {
            "expected_version": document["version"], "expected_sha256": document["sha256"],
            "expected_artifact_digest": studio._canonical_json_digest(proposal),
            "expected_candidate_digest": document["candidate_artifact"]["sha256"], "artifact": revised,
        })
    assert studio._load_checkpoint_file(project, "proposal")["artifacts"]["proposal_packet"] == proposal
    assert json.loads((project / "artifacts" / "proposal_packet.json").read_text(encoding="utf-8")) == proposal


def test_studio_approval_requires_synchronized_document_and_artifact_binding(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    checkpoint = studio._load_checkpoint_file(project, "script")

    with pytest.raises(studio.StudioError, match="versioned Studio document"):
        studio.record_gate_decision(
            project, "script", "approve", "", studio.checkpoint_fingerprint(checkpoint, project)
        )


def test_receipt_id_covers_final_approved_fields(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Script", "kind": "script", "artifact": script,
    })
    checkpoint = studio._load_checkpoint_file(project, "script")
    result = studio.record_gate_decision(
        project, "script", "approve", "", studio.checkpoint_fingerprint(checkpoint, project)
    )
    receipt = result["receipt"]
    unsigned = {key: value for key, value in receipt.items() if key != "receipt_id"}
    material = json.dumps(unsigned, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")

    assert receipt["receipt_id"] == studio._sha256(material)
    assert receipt["document"]["sha256"]
    assert receipt["artifact"]["sha256"]


def test_projection_edit_invalidates_legacy_approval_without_rewriting_checkpoint(tmp_path):
    from lib.checkpoint import get_next_stage

    project = tmp_path / "film"
    _openmontage_script_gate(project)
    proposal_checkpoint = studio._load_checkpoint_file(project, "proposal")
    proposal = proposal_checkpoint["artifacts"]["proposal_packet"]
    document = studio.save_document(project, "proposal", {
        "content": "# Existing readable proposal history\n",
        "title": "Proposal", "kind": "proposal", "artifact": proposal,
    })
    assert document["projection_status"] == "draft"
    before = (project / "checkpoint_proposal.json").read_bytes()

    studio.save_document(project, "proposal", {
        "content": "# New unapplied projection draft\n", "title": "Proposal", "kind": "proposal",
        "expected_version": document["version"], "expected_sha256": document["sha256"],
    })

    assert (project / "checkpoint_proposal.json").read_bytes() == before
    stage = next(stage for stage in studio.get_progress(project)["stages"] if stage["name"] == "proposal")
    assert stage["approval_status"] == "stale"
    assert stage["approved"] is False
    assert get_next_stage(project.parent, project.name, "openmontage-studio") == "proposal"


def test_projection_is_lossless_and_first_draft_retains_candidate_json(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    failed = studio._load_checkpoint_file(project, "script")
    failed["status"] = "failed"
    failed["artifacts"] = {}
    _write_json(project / "checkpoint_script.json", failed)
    script = _script()
    script["sections"][0]["delivery_cues"] = {"emphasis_words": ["readable"], "pause_after_seconds": 0.5}
    script["metadata"] = {"nested": {"preserved": True}}

    document = studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Script", "kind": "script", "artifact": script,
    })

    assert document["projection_status"] == "draft"
    assert document["candidate_artifact"]["artifact"] == script
    assert document["candidate_artifact"]["sha256"] == studio._canonical_json_digest(script)
    assert (project / "studio" / "documents" / "script" / document["candidate_artifact"]["file"]).is_file()


def test_markdown_edit_preserves_prior_candidate_for_explicit_apply(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    failed = studio._load_checkpoint_file(project, "script")
    failed["status"] = "failed"
    failed["artifacts"] = {}
    _write_json(project / "checkpoint_script.json", failed)
    script = _script()
    first = studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Script", "kind": "script", "artifact": script,
    })

    edited = studio.save_document(project, "script", {
        "content": "# Edited readable draft\n", "title": "Script", "kind": "script",
        "expected_version": first["version"], "expected_sha256": first["sha256"],
    })

    assert edited["candidate_artifact"]["artifact"] == script
    assert edited["candidate_artifact"]["sha256"] == studio._canonical_json_digest(script)
    result = studio.apply_document_artifact(project, "script", {
        "expected_version": edited["version"], "expected_sha256": edited["sha256"],
        "expected_artifact_digest": None,
        "expected_candidate_digest": edited["candidate_artifact"]["sha256"],
        "artifact": edited["candidate_artifact"]["artifact"],
    })
    assert result["checkpoint"]["artifacts"]["script"] == script


def test_large_artifact_projection_stays_bounded_with_lossless_sidecar(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    proposal = studio._load_checkpoint_file(project, "proposal")["artifacts"]["proposal_packet"]
    proposal = json.loads(json.dumps(proposal))
    proposal["production_plan"]["large_review_note"] = "x" * (studio.MAX_ARTIFACT_MARKDOWN_CHARS + 1000)

    projection = studio._artifact_markdown("proposal_packet", proposal)
    document = studio.save_document(project, "proposal", {
        "content": projection, "title": "Proposal", "kind": "proposal", "artifact": proposal,
    })

    assert len(projection.encode("utf-8")) <= studio.MAX_ARTIFACT_MARKDOWN_CHARS
    assert document["candidate_artifact"]["artifact"] == proposal


def test_historical_document_version_uses_its_own_candidate_file(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    first_artifact = dict(script, title="First candidate")
    first = studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", first_artifact),
        "title": "Script", "kind": "script", "artifact": first_artifact,
    })
    second_artifact = dict(script, title="Second candidate")
    studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", second_artifact),
        "title": "Script", "kind": "script", "artifact": second_artifact,
        "expected_version": first["version"], "expected_sha256": first["sha256"],
    })

    historical = studio.get_document(project, "script", version=first["version"])

    assert historical["candidate_artifact"]["artifact"] == first_artifact
    assert historical["candidate_artifact"]["file"] == first["candidate_artifact"]["file"]


def test_apply_rejects_json_that_differs_from_saved_candidate(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    failed = studio._load_checkpoint_file(project, "script")
    failed["status"] = "failed"
    failed["artifacts"] = {}
    _write_json(project / "checkpoint_script.json", failed)
    candidate = _script()
    document = studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", candidate),
        "title": "Script", "kind": "script", "artifact": candidate,
    })

    with pytest.raises(studio.StudioError, match="candidate"):
        studio.apply_document_artifact(project, "script", {
            "expected_version": document["version"], "expected_sha256": document["sha256"],
            "expected_artifact_digest": None,
            "artifact": dict(candidate, title="Unreviewed replacement"),
            "expected_candidate_digest": "0" * 64,
        })


def test_source_only_branch_can_be_selected_through_public_api(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    _approve_stage_with_document(project, "script", "script")

    result = studio.select_narration_branch(project, "not_selected", actor="reviewer")

    assert result["optional_branch"] == "not_selected"
    checkpoint = studio._load_checkpoint_file(project, "narration_lines")
    assert checkpoint["status"] == "completed"
    assert checkpoint["human_approved"] is False
    assert checkpoint["artifacts"] == {}
    from lib.checkpoint import get_next_stage
    assert get_next_stage(project.parent, project.name, "openmontage-studio") == "scene_plan"
    progress = studio.get_progress(project)
    stage = next(stage for stage in progress["stages"] if stage["name"] == "narration_lines")
    assert stage["optional_branch"] == "not_selected"
    assert stage["approval_status"] == "not_selected"
    assert stage["awaiting_review"] is False
    assert stage["awaiting_human"] is False
    assert progress["active_stage"] == "scene_plan"
    assert "scene plan" in progress["next_action"]
    assert "narration" not in progress["next_action"]


def test_source_only_marker_overrides_legacy_awaiting_checkpoint(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    _approve_stage_with_document(project, "script", "script")
    _write_json(project / "checkpoint_narration_lines.json", {
        "version": "1.0",
        "project_id": "film",
        "pipeline_type": "openmontage-studio",
        "stage": "narration_lines",
        "status": "awaiting_human",
        "human_approved": False,
        "artifacts": {},
        "metadata": {"optional_branch": "not_selected"},
    })

    progress = studio.get_progress(project)
    stage = next(stage for stage in progress["stages"] if stage["name"] == "narration_lines")
    assert stage["optional_branch"] == "not_selected"
    assert stage["approval_status"] == "not_selected"
    assert stage["awaiting_review"] is False
    assert stage["awaiting_human"] is False
    assert progress["active_stage"] == "scene_plan"
    assert progress["awaiting_human_stage"] is None
    assert studio.pending_review(project) is None


def test_source_only_branch_cannot_replace_existing_narration(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    _approve_stage_with_document(project, "script", "script")
    artifact = {"version": "1.0", "source_language": "en", "lines": [{
        "line_id": "s01-l001", "scene_id": "s01", "source_text": "A readable source line.",
    }]}
    _write_json(project / "artifacts" / "narration_lines.json", artifact)

    with pytest.raises(studio.StudioError, match="already exists"):
        studio.select_narration_branch(project, "not_selected", actor="reviewer")


def test_document_save_rejects_a_stale_base_version_without_writing(tmp_path):
    first = studio.save_document(tmp_path, "script", {
        "content": "# First\n", "title": "Script", "kind": "script",
    })
    studio.save_document(tmp_path, "script", {
        "content": "# Concurrent\n", "title": "Script", "kind": "script",
        "expected_version": first["version"], "expected_sha256": first["sha256"],
    })

    with pytest.raises(studio.StudioError) as caught:
        studio.save_document(tmp_path, "script", {
            "content": "# Lost update\n", "title": "Script", "kind": "script",
            "expected_version": first["version"], "expected_sha256": first["sha256"],
        })

    assert caught.value.status_code == 409
    current = studio.get_document(tmp_path, "script")
    assert current["version"] == 2
    assert current["source"] == "# Concurrent\n"


def test_progress_uses_current_standalone_artifact_and_exposes_readable_script(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    current = dict(script, title="Current standalone title")
    _write_json(project / "artifacts" / "script.json", current)
    studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", current),
        "title": "Readable script", "kind": "script",
        "artifact": current,
    })

    progress = studio.get_progress(project)
    stage = next(stage for stage in progress["stages"] if stage["name"] == "script")
    artifact = next(item for item in stage["artifacts"] if item["name"] == "script")

    assert artifact["available"] is True
    assert artifact["title"] == "Current standalone title"
    assert artifact["sha256"]
    assert artifact["markdown"]
    assert "A readable source line." in artifact["markdown"]
    assert stage["documents"][0]["projection_status"] == "synchronized"


def test_script_approval_receipt_persists_artifact_and_is_visible(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Readable script", "kind": "script", "artifact": script,
    })
    checkpoint = studio._load_checkpoint_file(project, "script")
    fingerprint = studio.checkpoint_fingerprint(checkpoint, project)

    result = studio.record_gate_decision(
        project, "script", "approve", "", fingerprint, actor="reviewer",
    )

    receipt = result["receipt"]
    assert receipt["project_id"] == "film"
    assert receipt["stage"] == "script"
    assert receipt["actor"] == "reviewer"
    assert receipt["document"]["doc_id"] == "script"
    assert receipt["document"]["version"] == 1
    assert receipt["document"]["sha256"]
    assert receipt["artifact"]["name"] == "script"
    assert receipt["artifact"]["sha256"]
    assert receipt["review_fingerprint"] == fingerprint
    assert receipt["receipt_id"]
    saved = studio._load_checkpoint_file(project, "script")
    assert saved["artifacts"]["script"] == script
    assert (project / "artifacts" / "script.json").is_file()
    progress = studio.get_progress(project)
    stage = next(stage for stage in progress["stages"] if stage["name"] == "script")
    assert stage["approval_receipt"]["receipt_id"] == receipt["receipt_id"]
    assert studio.read_gate_log(project)[-1]["receipt_id"] == receipt["receipt_id"]


def test_proposal_approval_receipt_matches_approved_artifact_and_projection(tmp_path):
    project = tmp_path / "film"
    _write_json(project / "project.json", {
        "project_id": project.name,
        "pipeline_type": "openmontage-studio",
        "title": "Film",
    })
    write_checkpoint(
        project.parent, project.name, "research", "completed",
        {"research_brief": sample_artifact("research_brief")},
        pipeline_type="openmontage-studio",
    )
    proposal = sample_artifact("proposal_packet")
    proposal["approval"] = {"status": "pending"}
    proposal["production_plan"]["render_runtime"] = "hyperframes"
    write_checkpoint(
        project.parent, project.name, "proposal", "awaiting_human",
        {"proposal_packet": proposal}, pipeline_type="openmontage-studio",
    )
    checkpoint = studio._load_checkpoint_file(project, "proposal")
    document = studio.save_document(project, "proposal", {
        "content": studio._artifact_markdown("proposal_packet", proposal),
        "title": "Proposal", "kind": "proposal", "artifact": proposal,
    })
    assert document["projection_status"] == "synchronized"

    result = studio.record_gate_decision(
        project, "proposal", "approve", "Use the selected concept",
        studio.checkpoint_fingerprint(checkpoint, project), actor="reviewer",
    )

    receipt = result["receipt"]
    approved = studio._load_checkpoint_file(project, "proposal")["artifacts"]["proposal_packet"]
    assert approved["approval"]["status"] == "approved_with_changes"
    assert receipt["artifact"]["sha256"] == studio._canonical_json_digest(approved)
    assert receipt["approved_fingerprint"] == studio.checkpoint_fingerprint(
        studio._load_checkpoint_file(project, "proposal"), project
    )
    assert receipt["review_fingerprint"] != receipt["approved_fingerprint"]
    current_doc = studio.get_document(project, "proposal")
    assert current_doc["version"] == document["version"] + 1
    assert current_doc["projection_status"] == "synchronized"
    assert current_doc["source"] == studio._artifact_markdown("proposal_packet", approved)
    assert receipt["document"]["sha256"] == current_doc["sha256"]
    stage = next(stage for stage in studio.get_progress(project)["stages"] if stage["name"] == "proposal")
    assert stage["approved"] is True
    assert stage["approval_status"] == "approved"


def test_translation_save_preserves_source_text_and_stable_line_id(tmp_path):
    artifact = {
        "version": "1.0",
        "source_language": "en",
        "lines": [{
            "line_id": "s01-l001",
            "scene_id": "s01",
            "script_section_id": "s01",
            "source_text": "Original source.",
        }],
    }
    _write_json(tmp_path / "artifacts" / "narration_lines.json", artifact)
    digest = studio._narration_artifact_state(tmp_path)["digest"]

    result = studio.save_narration_translations(tmp_path, {
        "expected_digest": digest,
        "target_language": "si",
        "lines": [{
            "line_id": "s01-l001",
            "translated_text": "Reviewed translation.",
        }],
    })

    assert result["lines"][0]["line_id"] == "s01-l001"
    assert result["lines"][0]["source_text"] == "Original source."
    assert result["lines"][0]["translated_text"] == "Reviewed translation."

    with pytest.raises(studio.StudioError, match="source_text is immutable"):
        studio.save_narration_translations(tmp_path, {
            "expected_digest": result["artifact_digest"],
            "target_language": "si",
            "lines": [{"line_id": "s01-l001", "source_text": "Changed source."}],
        })


def test_narration_preparation_uses_language_neutral_stable_ids(tmp_path):
    script = _script()
    _write_json(tmp_path / "artifacts" / "script.json", script)
    _write_json(tmp_path / "checkpoint_script.json", {
        "stage": "script", "status": "completed", "human_approved": True,
        "artifacts": {"script": script},
    })

    narration = studio.prepare_narration_from_script(tmp_path)

    assert narration["lines"][0]["line_id"] == "s01-l001"
    assert not narration["lines"][0]["line_id"].endswith("-en")


def test_document_edit_makes_current_approval_stale(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    saved = studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script), "title": "Script", "kind": "script", "artifact": script,
    })
    checkpoint = studio._load_checkpoint_file(project, "script")
    fingerprint = studio.checkpoint_fingerprint(checkpoint, project)
    studio.record_gate_decision(project, "script", "approve", "", fingerprint)

    studio.save_document(project, "script", {
        "content": "# Edited projection\n", "title": "Script", "kind": "script",
        "expected_version": saved["version"], "expected_sha256": saved["sha256"],
    })

    stage = next(stage for stage in studio.get_progress(project)["stages"] if stage["name"] == "script")
    assert stage["approved"] is False
    assert stage["approval_status"] == "stale"
    assert stage["approval_receipt"]["receipt_id"]


def test_explicit_apply_validates_and_reopens_downstream_approvals(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    document = studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script), "title": "Script", "kind": "script", "artifact": script,
    })
    checkpoint = studio._load_checkpoint_file(project, "script")
    fingerprint = studio.checkpoint_fingerprint(checkpoint, project)
    studio.record_gate_decision(project, "script", "approve", "", fingerprint)
    revised = dict(script, title="Explicitly revised script")

    result = studio.apply_document_artifact(project, "script", {
        "expected_version": document["version"],
        "expected_sha256": document["sha256"],
        "expected_artifact_digest": studio._canonical_json_digest(script),
        "expected_candidate_digest": document["candidate_artifact"]["sha256"],
        "artifact": revised,
        "note": "reviewed canonical revision",
    })

    assert result["artifact"]["sha256"] == studio._canonical_json_digest(revised)
    assert result["checkpoint"]["status"] == "awaiting_human"
    assert result["checkpoint"]["human_approved"] is False
    assert json.loads((project / "artifacts" / "script.json").read_text(encoding="utf-8")) == revised
    assert studio.get_document(project, "script")["version"] == document["version"] + 1
    stage = next(stage for stage in studio.get_progress(project)["stages"] if stage["name"] == "script")
    assert stage["approval_status"] == "stale"


def test_first_agent_authored_script_can_be_applied_after_failed_generation(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    failed = studio._load_checkpoint_file(project, "script")
    failed["status"] = "failed"
    failed["artifacts"] = {}
    failed["error"] = "A6 source generation failed; superseded by agent-authored draft"
    _write_json(project / "checkpoint_script.json", failed)
    script = _script()
    draft = studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Agent-authored source Script",
        "kind": "script",
        "artifact": script,
        "note": "agent-authored from approved brief/research/proposal; no provider call",
    })
    assert draft["projection_status"] == "draft"
    assert draft["canonical_stage"] == "script"
    assert "canonical_artifact" not in draft

    result = studio.apply_document_artifact(project, "script", {
        "expected_version": draft["version"],
        "expected_sha256": draft["sha256"],
        "expected_artifact_digest": None,
        "expected_candidate_digest": draft["candidate_artifact"]["sha256"],
        "artifact": script,
    })

    assert result["checkpoint"]["status"] == "awaiting_human"
    assert result["checkpoint"]["artifacts"]["script"] == script
    assert "error" not in result["checkpoint"] or not result["checkpoint"]["error"]
    assert result["document"]["projection_status"] == "synchronized"
    assert json.loads((project / "artifacts" / "script.json").read_text(encoding="utf-8")) == script
    assert list((project / "history").glob("checkpoint_script_*.json"))


def test_explicit_apply_rejects_invalid_artifact_without_writing(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    document = studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script), "title": "Script", "kind": "script", "artifact": script,
    })
    before = (project / "artifacts" / "script.json")
    if before.exists():
        original = before.read_bytes()
    else:
        original = None

    with pytest.raises(studio.StudioError) as caught:
        studio.apply_document_artifact(project, "script", {
            "expected_version": document["version"],
            "expected_sha256": document["sha256"],
            "expected_artifact_digest": studio._canonical_json_digest(script),
            "expected_candidate_digest": document["candidate_artifact"]["sha256"],
            "artifact": {"title": "invalid"},
        })

    assert caught.value.status_code == 422
    assert (before.exists() and before.read_bytes() == original) or (original is None and not before.exists())
    assert studio._load_checkpoint_file(project, "script")["status"] == "awaiting_human"


def test_projection_edit_preserves_checkpoint_but_makes_receipt_stale(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    saved = studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Script", "kind": "script", "artifact": script,
    })
    checkpoint = studio._load_checkpoint_file(project, "script")
    fingerprint = studio.checkpoint_fingerprint(checkpoint, project)
    studio.record_gate_decision(project, "script", "approve", "", fingerprint)
    before = (project / "checkpoint_script.json").read_bytes()

    studio.save_document(project, "script", {
        "content": "# Unapplied readable draft\n",
        "title": "Script", "kind": "script",
        "expected_version": saved["version"], "expected_sha256": saved["sha256"],
    })

    assert (project / "checkpoint_script.json").read_bytes() == before
    current = studio._load_checkpoint_file(project, "script")
    assert current["status"] == "completed"
    assert current["human_approved"] is True
    stage = next(stage for stage in studio.get_progress(project)["stages"] if stage["name"] == "script")
    assert stage["approval_status"] == "stale"
    assert stage["approved"] is False
    with pytest.raises(Exception, match="PREREQUISITE VIOLATION"):
        write_checkpoint(
            project.parent, project.name, "narration_lines", "awaiting_human",
            {"narration_lines": {"version": "1.0", "source_language": "en", "lines": [{
                "line_id": "s01-l001", "scene_id": "s01", "source_text": "A readable source line.",
            }]}},
            pipeline_type="openmontage-studio",
        )


def test_reapproval_clears_stale_marker_and_allows_resume(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    saved = studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Script", "kind": "script", "artifact": script,
    })
    checkpoint = studio._load_checkpoint_file(project, "script")
    studio.record_gate_decision(
        project, "script", "approve", "", studio.checkpoint_fingerprint(checkpoint, project)
    )
    studio.save_document(project, "script", {
        "content": "# Draft revision\n", "title": "Script", "kind": "script",
        "expected_version": saved["version"], "expected_sha256": saved["sha256"],
    })
    stage = next(stage for stage in studio.get_progress(project)["stages"] if stage["name"] == "script")
    assert stage["approval_status"] == "stale"
    assert studio._load_checkpoint_file(project, "script")["status"] == "completed"
    reopened = studio._load_checkpoint_file(project, "script")
    with pytest.raises(studio.StudioError, match="not awaiting review"):
        studio.record_gate_decision(
            project, "script", "approve", "", studio.checkpoint_fingerprint(reopened, project)
        )

    revised = dict(script, title="Applied before reapproval")
    draft_document = studio.get_document(project, "script")
    studio.apply_document_artifact(project, "script", {
        "expected_version": draft_document["version"],
        "expected_sha256": draft_document["sha256"],
        "expected_artifact_digest": studio._canonical_json_digest(script),
        "expected_candidate_digest": draft_document["candidate_artifact"]["sha256"],
        "artifact": revised,
    })
    reopened = studio._load_checkpoint_file(project, "script")
    studio.record_gate_decision(
        project, "script", "approve", "", studio.checkpoint_fingerprint(reopened, project)
    )

    current = studio._load_checkpoint_file(project, "script")
    assert current["status"] == "completed"
    assert current["human_approved"] is True
    assert "stale" not in current.get("metadata", {})
    stage = next(stage for stage in studio.get_progress(project)["stages"] if stage["name"] == "script")
    assert stage["approved"] is True
    assert stage["approval_status"] == "approved"


def test_apply_invalidates_an_existing_downstream_approval(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    _approve_stage_with_document(project, "script", "script")
    write_checkpoint(
        project.parent, project.name, "narration_lines", "completed",
        {"narration_lines": {"version": "1.0", "source_language": "en", "lines": [{
            "line_id": "s01-l001", "scene_id": "s01", "source_text": "A readable source line.",
        }]}},
        pipeline_type="openmontage-studio", human_approved=True,
        metadata={"optional_branch": "selected"},
    )
    document = studio.get_document(project, "script") if (project / "studio" / "documents" / "script" / "manifest.json").exists() else studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Script", "kind": "script", "artifact": script,
    })
    revised = dict(script, title="Revision with downstream history")

    result = studio.apply_document_artifact(project, "script", {
        "expected_version": document["version"],
        "expected_sha256": document["sha256"],
        "expected_artifact_digest": studio._canonical_json_digest(script),
        "expected_candidate_digest": document["candidate_artifact"]["sha256"],
        "artifact": revised,
    })

    assert "narration_lines" in result["invalidated_stages"]
    downstream = studio._load_checkpoint_file(project, "narration_lines")
    assert downstream["status"] == "in_progress"
    assert downstream["human_approved"] is False
    assert downstream["metadata"]["stale"] is True
    assert list((project / "history").glob("checkpoint_narration_lines_*.json"))


def test_legacy_completed_approval_is_visible_without_fabricating_a_receipt(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    proposal_checkpoint = studio._load_checkpoint_file(project, "proposal")
    # Simulate a legacy receiptless approval: strip the gate log so no receipt
    # exists, but keep human_approved=True on the checkpoint.
    gate_log = project / "studio" / "gate_decisions.jsonl"
    if gate_log.exists():
        gate_log.unlink()
    proposal_checkpoint["metadata"] = {"legacy_approval": True}
    _write_json(project / "checkpoint_proposal.json", proposal_checkpoint)

    stage = next(stage for stage in studio.get_progress(project)["stages"] if stage["name"] == "proposal")

    # Finding 1: legacy display is preserved but receiptless approval must not
    # authorize downstream advancement.
    assert stage["approved"] is False
    assert stage["approval_status"] == "legacy"
    assert stage["approval_receipt"] is None


def test_http_document_save_and_apply_use_public_guarded_routes(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backlot import local_guard
    from backlot import server as server_mod
    from backlot import state as state_mod

    root = tmp_path / "projects"
    project = root / "film"
    script = _openmontage_script_gate(project)
    monkeypatch.setattr(state_mod, "PROJECTS_DIR", root)
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", root)
    monkeypatch.setattr(server_mod, "_PROJECTS_ROOT_STR", str(root.resolve()))

    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as client:
        headers = {"X-Backlot-Token": local_guard.SESSION_TOKEN}
        saved_response = client.put("/api/studio/film/documents/script", headers=headers, json={
            "content": studio._artifact_markdown("script", script),
            "title": "Script", "kind": "script", "artifact": script,
        })
        assert saved_response.status_code == 200, saved_response.text
        saved = saved_response.json()
        stale_response = client.put("/api/studio/film/documents/script", headers=headers, json={
            "content": "# Lost update\n", "expected_version": 0, "expected_sha256": saved["sha256"],
        })
        assert stale_response.status_code == 409
        revised = dict(script, title="Applied through HTTP")
        applied_response = client.post("/api/studio/film/documents/script/apply", headers=headers, json={
            "expected_version": saved["version"],
            "expected_sha256": saved["sha256"],
            "expected_artifact_digest": studio._canonical_json_digest(script),
            "expected_candidate_digest": saved["candidate_artifact"]["sha256"],
            "artifact": revised,
        })
        assert applied_response.status_code == 200, applied_response.text
        assert applied_response.json()["checkpoint"]["status"] == "awaiting_human"
        assert applied_response.json()["document"]["projection_status"] == "synchronized"


def _pending_proposal_without_runtime(project: Path) -> dict:
    _write_json(project / "project.json", {
        "project_id": project.name,
        "pipeline_type": "openmontage-studio",
        "title": "Film",
    })
    write_checkpoint(
        project.parent, project.name, "research", "completed",
        {"research_brief": sample_artifact("research_brief")},
        pipeline_type="openmontage-studio",
    )
    proposal = sample_artifact("proposal_packet")
    proposal["approval"] = {"status": "pending"}
    proposal["production_plan"].pop("render_runtime")
    proposal["metadata"] = {"runtime_review": {
        "candidate_runtime": "hyperframes",
        "approved_runtime": None,
        "render_runtime_locked": False,
        "status": "candidate_presented_approved_value_unset_pending_backlot_studio",
        "presentation": {
            "hyperframes": {"available": True},
            "remotion": {"available": False},
            "ffmpeg": {"available": True},
        },
    }}
    write_checkpoint(
        project.parent, project.name, "proposal", "awaiting_human",
        {"proposal_packet": proposal}, pipeline_type="openmontage-studio",
    )
    studio.save_document(project, "proposal", {
        "content": studio._artifact_markdown("proposal_packet", proposal),
        "title": "Proposal", "kind": "proposal", "artifact": proposal,
    })
    _write_json(project / "artifacts" / "proposal_packet.json", proposal)
    return studio._load_checkpoint_file(project, "proposal")


def test_http_proposal_approval_requires_explicit_allowed_runtime(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backlot import local_guard
    from backlot import server as server_mod
    from backlot import state as state_mod

    root = tmp_path / "projects"
    project = root / "film"
    checkpoint = _pending_proposal_without_runtime(project)
    monkeypatch.setattr(state_mod, "PROJECTS_DIR", root)
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", root)
    monkeypatch.setattr(server_mod, "_PROJECTS_ROOT_STR", str(root.resolve()))

    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as client:
        headers = {"X-Backlot-Token": local_guard.SESSION_TOKEN}
        state_response = client.get("/api/studio/film", headers=headers)
        assert state_response.status_code == 200, state_response.text
        pending = state_response.json()["pending_review"]
        assert pending["render_runtime"] is None
        assert pending["candidate_runtime"] == "hyperframes"
        assert pending["runtime_options"] == ["hyperframes", "ffmpeg"]
        assert set(("render_runtime", "candidate_runtime", "runtime_options")) <= set(pending)
        fingerprint = pending["review_fingerprint"]
        assert fingerprint == studio.checkpoint_fingerprint(checkpoint, project)
        decision_url = "/api/studio/film/stages/proposal/decision"
        before = {
            path.relative_to(project): path.read_bytes()
            for path in project.rglob("*") if path.is_file()
        }

        missing = client.post(decision_url, headers=headers, json={
            "action": "approve", "review_fingerprint": fingerprint,
        })
        assert missing.status_code == 422
        assert "Choose an available renderer" in missing.json()["detail"]
        assert "render_runtime" not in missing.json()["detail"]
        assert len(missing.json()["detail"]) <= 300

        invalid = client.post(decision_url, headers=headers, json={
            "action": "approve", "review_fingerprint": fingerprint,
            "render_runtime": "remotion",
        })
        assert invalid.status_code == 422
        assert "Remotion is not available for this proposal" in invalid.json()["detail"]
        assert "HyperFrames" in invalid.json()["detail"]
        assert "FFmpeg" in invalid.json()["detail"]
        assert len(invalid.json()["detail"]) <= 300
        after_rejections = {
            path.relative_to(project): path.read_bytes()
            for path in project.rglob("*") if path.is_file()
        }
        assert after_rejections == before
        assert studio._load_checkpoint_file(project, "proposal")["status"] == "awaiting_human"

        changes = client.post(decision_url, headers=headers, json={
            "action": "request_changes", "feedback": "Revise the concept",
            "review_fingerprint": fingerprint,
        })
        assert changes.status_code == 200, changes.text
        assert studio._load_checkpoint_file(project, "proposal")["status"] == "awaiting_human"
        assert (project / "studio" / "gate_decisions.jsonl").is_file()

        approved = client.post(decision_url, headers=headers, json={
            "action": "approve", "feedback": "Use HyperFrames",
            "review_fingerprint": fingerprint, "render_runtime": "hyperframes",
        })
        assert approved.status_code == 200, approved.text
        receipt = approved.json()["receipt"]
        state = client.get("/api/studio/film", headers=headers).json()
        progress = state["progress"]
        assert progress["active_stage"] == "script"
        proposal_stage = next(stage for stage in state["stages"] if stage["name"] == "proposal")
        assert proposal_stage["approval_status"] == "approved"
        assert proposal_stage["approval_receipt"]["receipt_id"] == receipt["receipt_id"]

    from lib.checkpoint import get_next_stage
    assert get_next_stage(project.parent, project.name, "openmontage-studio") == "script"
    assert studio.approval_is_current(project, "proposal")
    saved = studio._load_checkpoint_file(project, "proposal")
    approved_proposal = saved["artifacts"]["proposal_packet"]
    assert saved["status"] == "completed"
    assert saved["metadata"]["runtime_review"]["candidate_runtime"] == "hyperframes"
    assert saved["metadata"]["runtime_review"]["approved_runtime"] == "hyperframes"
    assert saved["metadata"]["runtime_review"]["render_runtime_locked"] is True
    assert approved_proposal["production_plan"]["render_runtime"] == "hyperframes"
    assert approved_proposal["approval"]["status"] == "approved_with_changes"
    assert approved_proposal["metadata"]["runtime_review"]["approved_runtime"] == "hyperframes"
    assert approved_proposal["metadata"]["runtime_review"]["render_runtime_locked"] is True
    assert approved_proposal["metadata"]["runtime_review"]["status"] == "approved_backlot_studio"
    assert approved_proposal["metadata"]["runtime_review"]["candidate_runtime"] == "hyperframes"
    assert approved_proposal["metadata"]["runtime_review"]["presentation"]["remotion"]["available"] is False
    assert "Approved runtime: hyperframes" in approved_proposal["metadata"]["runtime_review"]["approved_value_statement"]
    assert json.loads((project / "artifacts" / "proposal_packet.json").read_text(encoding="utf-8")) == approved_proposal
    document = studio.get_document(project, "proposal")
    assert document["projection_status"] == "synchronized"
    assert document["source"] == studio._artifact_markdown("proposal_packet", approved_proposal)
    assert receipt["artifact"]["sha256"] == studio._canonical_json_digest(approved_proposal)
    assert receipt["document"]["sha256"] == document["sha256"]
    assert receipt["approved_fingerprint"] == studio.checkpoint_fingerprint(saved, project)
    assert studio.read_gate_log(project)[-1]["receipt_id"] == receipt["receipt_id"]


@pytest.mark.parametrize("selected_runtime", ["hyperframes", "ffmpeg"])
def test_proposal_approval_appends_runtime_decision_and_reload_is_current(tmp_path, selected_runtime):
    from backlot.state import load_board_state
    from lib.checkpoint import get_next_stage
    from schemas.artifacts import validate_artifact

    project = tmp_path / "one-storm-one-street"
    checkpoint = _pending_proposal_without_runtime(project)
    proposal = checkpoint["artifacts"]["proposal_packet"]
    proposal["concept_options"][1]["title"] = "The Street Is a Fast Lane"
    proposal["selected_concept"] = {
        "concept_id": "c2",
        "rationale": "The recommended concept remains independently pending.",
    }
    proposal["production_plan"]["pipeline"] = "openmontage-studio"
    proposal["metadata"]["selection_state"] = {
        "concept": "pending",
        "render_runtime": "unselected_human_choice_required_during_studio_approval",
    }
    proposal["approval"]["user_notes"] = "No approval or runtime selection has been recorded."
    proposal["metadata"]["runtime_review"]["presentation"] = {
        "hyperframes": {"available": True},
        "remotion": {
            "available": False,
            "rejected_because": "runtime not available on this machine: remotion-composer node_modules are NOT installed",
        },
        "ffmpeg": {"available": True},
    }
    decision_log = {
        "version": "1.0",
        "project_id": project.name,
        "decisions": [
            {
                "decision_id": "d-proposal-001",
                "stage": "proposal",
                "category": "concept_selection",
                "subject": "Proposal concept direction",
                "options_considered": [{
                    "option_id": "c2", "label": "The Street Is a Fast Lane",
                    "score": 0.94, "reason": "Matches the storm-drainage brief.",
                }],
                "selected": "pending",
                "reason": "The concept remains independently pending.",
                "user_visible": True,
                "user_approved": False,
                "confidence": 0.88,
            },
            {
                "decision_id": "d-proposal-002",
                "stage": "proposal",
                "category": "render_runtime_selection",
                "subject": "Composition render runtime",
                "options_considered": [
                    {
                        "option_id": "hyperframes", "label": "HyperFrames",
                        "score": 0.93, "reason": "Best fit for original SVG street diagrams.",
                    },
                    {
                        "option_id": "remotion", "label": "Remotion",
                        "score": 0.72, "reason": "React mechanics could fit after setup.",
                        "rejected_because": "runtime not available on this machine",
                    },
                    {
                        "option_id": "ffmpeg", "label": "FFmpeg",
                        "score": 0.42, "reason": "Available for local encoding and simple transitions.",
                        "rejected_because": "Not recommended as sole runtime without an explicitly approved reduced-motion scope; not rejected by the agent as a human option.",
                    },
                ],
                "selected": "pending",
                "reason": "HyperFrames is recommended, not selected; the person chooses during Studio approval.",
                "user_visible": True,
                "user_approved": False,
                "confidence": 0.86,
            },
        ],
    }
    write_checkpoint(
        project.parent, project.name, "proposal", "awaiting_human",
        {"proposal_packet": proposal, "decision_log": decision_log},
        pipeline_type="openmontage-studio",
        metadata={
            "selection_state": {
                "concept": "pending",
                "render_runtime": "unselected_human_choice_required_during_studio_approval",
            },
            "approved_runtime": None,
        },
    )
    _write_json(project / "artifacts" / "proposal_packet.json", proposal)
    _write_json(project / "artifacts" / "decision_log.json", decision_log)
    studio.save_document(project, "proposal", {
        "content": studio._artifact_markdown("proposal_packet", proposal),
        "title": "Proposal", "kind": "proposal", "artifact": proposal,
        "expected_version": 1,
        "expected_sha256": studio.get_document(project, "proposal")["sha256"],
    })
    checkpoint = studio._load_checkpoint_file(project, "proposal")
    original_decisions = json.loads(json.dumps(decision_log["decisions"]))
    original_concept = json.loads(json.dumps(original_decisions[0]))
    original_runtime = json.loads(json.dumps(original_decisions[1]))

    result = studio.record_gate_decision(
        project, "proposal", "approve", "", studio.checkpoint_fingerprint(checkpoint, project),
        render_runtime=selected_runtime,
    )

    saved = studio._load_checkpoint_file(project, "proposal")
    approved = saved["artifacts"]["proposal_packet"]
    inline_log = saved["artifacts"]["decision_log"]
    stored_log = json.loads((project / "decision_log.json").read_text(encoding="utf-8"))
    artifact_log = json.loads((project / "artifacts" / "decision_log.json").read_text(encoding="utf-8"))
    assert len(inline_log["decisions"]) == 3
    assert inline_log["decisions"][:2] == original_decisions
    assert stored_log == inline_log == artifact_log
    appended = inline_log["decisions"][-1]
    assert appended["decision_id"] not in {item["decision_id"] for item in original_decisions}
    assert appended["category"] == original_runtime["category"]
    assert appended["subject"] == original_runtime["subject"]
    assert appended["selected"] == selected_runtime
    appended_options = {option["option_id"]: option for option in appended["options_considered"]}
    assert set(appended_options) == {"hyperframes", "remotion", "ffmpeg"}
    for option_id, option in appended_options.items():
        original_option = next(item for item in original_runtime["options_considered"] if item["option_id"] == option_id)
        assert option["reason"] == original_option["reason"]
        if option_id == selected_runtime:
            assert "rejected_because" not in option
        else:
            assert option["rejected_because"]
            if option_id == "remotion":
                assert option["rejected_because"] == proposal["metadata"]["runtime_review"]["presentation"]["remotion"]["rejected_because"]
            else:
                assert "superseded by explicitly approved" in option["rejected_because"].lower()
    assert appended["user_approved"] is True
    assert appended["reason"]
    assert inline_log["decisions"][0] == original_concept
    assert inline_log["decisions"][1] == original_runtime
    validate_artifact("decision_log", inline_log)
    assert approved["production_plan"]["render_runtime"] == selected_runtime
    assert approved["metadata"]["runtime_review"]["approved_runtime"] == selected_runtime
    assert approved["metadata"]["selection_state"]["render_runtime"] == selected_runtime
    assert approved["metadata"]["selection_state"]["concept"] == "pending"
    assert saved["metadata"]["selection_state"]["render_runtime"] == selected_runtime
    assert saved["metadata"]["approved_runtime"] == selected_runtime
    assert approved["approval"]["user_notes"] == f"Render runtime {selected_runtime} approved through Backlot Studio; other proposal choices are unchanged."

    reloaded = studio._load_checkpoint_file(project, "proposal")
    assert reloaded == saved
    assert studio.pending_review(project) is None
    assert studio.approval_is_current(project, "proposal", reloaded)
    assert get_next_stage(project.parent, project.name, "openmontage-studio") == "script"
    progress = studio.get_progress(project)
    proposal_stage = next(stage for stage in progress["stages"] if stage["name"] == "proposal")
    assert proposal_stage["approved"] is True
    assert proposal_stage["approval_receipt"]["receipt_id"] == result["receipt"]["receipt_id"]
    assert result["receipt"]["approved_fingerprint"] == studio.checkpoint_fingerprint(reloaded, project)
    assert result["receipt"]["artifact"]["name"] == "proposal_packet"
    assert result["receipt"]["artifact"]["sha256"] == studio._canonical_json_digest(approved)
    document = studio.get_document(project, "proposal")
    assert document["projection_status"] == "synchronized"
    assert document["source"] == studio._artifact_markdown("proposal_packet", approved)
    board = load_board_state(project)
    board_runtime_decisions = [
        item for item in board["artifacts"]["decision_log"]["decisions"]
        if item["category"] == "render_runtime_selection"
    ]
    assert board_runtime_decisions[-1] == appended
    assert board_runtime_decisions[0]["selected"] == "pending"


def test_runtime_approval_ignores_later_same_category_different_subject(tmp_path):
    project = tmp_path / "one-storm-one-street"
    checkpoint = _pending_proposal_without_runtime(project)
    proposal = checkpoint["artifacts"]["proposal_packet"]
    proposal["production_plan"]["pipeline"] = "openmontage-studio"
    proposal["metadata"]["runtime_review"]["presentation"] = {
        "hyperframes": {"available": True},
        "remotion": {
            "available": False,
            "rejected_because": "runtime not available on this machine",
        },
        "ffmpeg": {"available": True},
    }
    runtime_decision = {
        "decision_id": "d-runtime-original",
        "stage": "proposal",
        "category": "render_runtime_selection",
        "subject": "Composition render runtime",
        "options_considered": [
            {"option_id": "hyperframes", "label": "HyperFrames", "score": 0.9, "reason": "Matches the brief."},
            {"option_id": "remotion", "label": "Remotion", "score": 0.7, "reason": "Requires setup.", "rejected_because": "runtime not available on this machine"},
            {"option_id": "ffmpeg", "label": "FFmpeg", "score": 0.4, "reason": "Available for assembly."},
        ],
        "selected": "pending",
        "reason": "The person chooses during Studio approval.",
        "user_visible": True,
        "user_approved": False,
        "confidence": 0.86,
    }
    unrelated_decision = {
        "decision_id": "d-render-report-runtime",
        "stage": "proposal",
        "category": "render_runtime_selection",
        "subject": "Final report runtime",
        "options_considered": [
            {"option_id": "hyperframes", "label": "HyperFrames", "score": 1.0, "reason": "Used for the completed render."},
        ],
        "selected": "hyperframes",
        "reason": "Records a different proposal runtime fact, not the pending composition choice.",
        "user_visible": True,
        "user_approved": True,
        "confidence": 0.9,
    }
    original_decisions = [runtime_decision, unrelated_decision]
    write_checkpoint(
        project.parent, project.name, "proposal", "awaiting_human",
        {"proposal_packet": proposal, "decision_log": {
            "version": "1.0", "project_id": project.name,
            "decisions": copy.deepcopy(original_decisions),
        }},
        pipeline_type="openmontage-studio",
    )
    _write_json(project / "artifacts" / "proposal_packet.json", proposal)
    _write_json(project / "artifacts" / "decision_log.json", {
        "version": "1.0", "project_id": project.name,
        "decisions": copy.deepcopy(original_decisions),
    })
    studio.save_document(project, "proposal", {
        "content": studio._artifact_markdown("proposal_packet", proposal),
        "title": "Proposal", "kind": "proposal", "artifact": proposal,
    })
    checkpoint = studio._load_checkpoint_file(project, "proposal")

    studio.record_gate_decision(
        project, "proposal", "approve", "", studio.checkpoint_fingerprint(checkpoint, project),
        render_runtime="ffmpeg",
    )

    decisions = studio._load_checkpoint_file(project, "proposal")["artifacts"]["decision_log"]["decisions"]
    assert len(decisions) == 3
    assert decisions[:2] == original_decisions
    appended = decisions[-1]
    assert appended["subject"] == "Composition render runtime"
    assert appended["selected"] == "ffmpeg"
    assert appended["decision_id"] != unrelated_decision["decision_id"]
    assert {option["option_id"] for option in appended["options_considered"]} == {"hyperframes", "remotion", "ffmpeg"}
    assert decisions[1] == unrelated_decision


def test_runtime_approval_uses_latest_options_for_identified_pair():
    proposal = sample_artifact("proposal_packet")
    proposal["production_plan"].pop("render_runtime", None)
    proposal["metadata"] = {"runtime_review": {"presentation": {
        "hyperframes": {"available": True},
        "ffmpeg": {"available": True},
    }}}
    old = {
        "decision_id": "d-old", "stage": "proposal",
        "category": "render_runtime_selection", "subject": "Target runtime",
        "options_considered": [
            {"option_id": "hyperframes", "label": "Old HyperFrames", "score": 0.9, "reason": "Old rationale."},
        ],
        "selected": "hyperframes", "reason": "Old choice.",
    }
    pending = {
        "decision_id": "d-pending", "stage": "proposal",
        "category": "render_runtime_selection", "subject": "Target runtime",
        "options_considered": [
            {"option_id": "hyperframes", "label": "Current HyperFrames", "score": 0.9, "reason": "Current rationale.", "rejected_because": "stale rejection"},
            {"option_id": "ffmpeg", "label": "Current FFmpeg", "score": 0.4, "reason": "Current alternative."},
        ],
        "selected": "pending", "reason": "Current pending choice.",
    }
    updated = {
        "proposal_packet": proposal,
        "decision_log": {"version": "1.0", "project_id": "film", "decisions": [old, pending]},
    }
    original = copy.deepcopy(updated)

    studio._append_runtime_decision(updated, "ffmpeg", "review-fingerprint")

    decisions = updated["decision_log"]["decisions"]
    assert decisions[:2] == original["decision_log"]["decisions"]
    assert len(decisions) == 3
    assert decisions[-1]["subject"] == "Target runtime"
    assert decisions[-1]["options_considered"][0]["label"] == "Current HyperFrames"
    assert decisions[-1]["options_considered"][0]["rejected_because"]
    assert "rejected_because" not in decisions[-1]["options_considered"][1]


@pytest.mark.parametrize("ambiguous", [False, True])
def test_runtime_approval_does_not_fabricate_missing_or_ambiguous_subject_history(ambiguous):
    proposal = sample_artifact("proposal_packet")
    proposal["production_plan"].pop("render_runtime", None)
    proposal["metadata"] = {"runtime_review": {"presentation": {
        "hyperframes": {"available": True},
        "remotion": {"available": False},
        "ffmpeg": {"available": True},
    }}}
    def pending_decision(decision_id, subject):
        return {
            "decision_id": decision_id,
            "stage": "proposal",
            "category": "render_runtime_selection",
            "subject": subject,
            "options_considered": [
                {"option_id": "hyperframes", "label": "HyperFrames", "score": 0.9, "reason": "Matches."},
                {"option_id": "remotion", "label": "Remotion", "score": 0.7, "reason": "Unavailable.", "rejected_because": "runtime not available on this machine"},
                {"option_id": "ffmpeg", "label": "FFmpeg", "score": 0.4, "reason": "Available."},
            ],
            "selected": "pending",
            "reason": "Awaiting the person.",
        }
    decisions = []
    if ambiguous:
        decisions = [
            pending_decision("d-first", "First runtime subject"),
            pending_decision("d-second", "Second runtime subject"),
        ]
    else:
        decisions = [{
            "decision_id": "d-other-subject",
            "stage": "compose",
            "category": "render_runtime_selection",
            "subject": "Final report runtime",
            "options_considered": [
                {"option_id": "hyperframes", "label": "HyperFrames", "score": 1.0, "reason": "Used for the completed render."},
            ],
            "selected": "hyperframes",
            "reason": "A distinct decision.",
        }]
    updated = {
        "proposal_packet": proposal,
        "decision_log": {"version": "1.0", "project_id": "film", "decisions": decisions},
    }
    original = copy.deepcopy(updated)

    studio._append_runtime_decision(updated, "ffmpeg", "review-fingerprint")

    assert updated == original


def test_runtime_decision_scope_preserves_legacy_and_prefilled_approvals(tmp_path):
    project = tmp_path / "film"
    checkpoint = _pending_proposal_without_runtime(project)
    proposal = json.loads(json.dumps(checkpoint["artifacts"]["proposal_packet"]))
    proposal["metadata"] = {}
    proposal["production_plan"]["render_runtime"] = "remotion"
    _write_json(project / "artifacts" / "proposal_packet.json", proposal)
    _write_json(project / "checkpoint_proposal.json", dict(checkpoint, artifacts={"proposal_packet": proposal}))
    studio.save_document(project, "proposal", {
        "content": studio._artifact_markdown("proposal_packet", proposal),
        "title": "Proposal", "kind": "proposal", "artifact": proposal,
        "expected_version": 1,
        "expected_sha256": studio.get_document(project, "proposal")["sha256"],
    })
    checkpoint = studio._load_checkpoint_file(project, "proposal")
    fingerprint = studio.checkpoint_fingerprint(checkpoint, project)
    pending = studio.pending_review(project)
    assert pending["render_runtime"] == "remotion"
    assert pending["candidate_runtime"] is None
    assert pending["runtime_options"] == []
    assert set(("render_runtime", "candidate_runtime", "runtime_options")) <= set(pending)

    with pytest.raises(studio.StudioError, match="already has a locked renderer"):
        studio.record_gate_decision(
            project, "proposal", "approve", "", fingerprint, render_runtime="remotion",
        )
    result = studio.record_gate_decision(project, "proposal", "approve", "", fingerprint)
    approved = studio._load_checkpoint_file(project, "proposal")["artifacts"]["proposal_packet"]
    assert approved["production_plan"]["render_runtime"] == "remotion"
    assert approved["metadata"] == {}
    assert result["receipt"]["review_fingerprint"] == fingerprint

    script_project = tmp_path / "script-film"
    script = _openmontage_script_gate(script_project)
    studio.save_document(script_project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Script", "kind": "script", "artifact": script,
    })
    script_checkpoint = studio._load_checkpoint_file(script_project, "script")
    assert "render_runtime" not in studio.pending_review(script_project)
    with pytest.raises(studio.StudioError, match="only when approving"):
        studio.record_gate_decision(
            script_project, "script", "approve", "",
            studio.checkpoint_fingerprint(script_checkpoint, script_project),
            render_runtime="hyperframes",
        )


def test_missing_runtime_without_applicable_options_fails_closed(tmp_path):
    project = tmp_path / "film"
    checkpoint = _pending_proposal_without_runtime(project)
    proposal = json.loads(json.dumps(checkpoint["artifacts"]["proposal_packet"]))
    proposal["metadata"]["runtime_review"]["presentation"] = {}
    _write_json(project / "artifacts" / "proposal_packet.json", proposal)
    _write_json(project / "checkpoint_proposal.json", dict(checkpoint, artifacts={"proposal_packet": proposal}))
    studio.save_document(project, "proposal", {
        "content": studio._artifact_markdown("proposal_packet", proposal),
        "title": "Proposal", "kind": "proposal", "artifact": proposal,
        "expected_version": 1,
        "expected_sha256": studio.get_document(project, "proposal")["sha256"],
    })
    checkpoint = studio._load_checkpoint_file(project, "proposal")
    fingerprint = studio.checkpoint_fingerprint(checkpoint, project)
    assert studio.pending_review(project)["runtime_options"] == []

    with pytest.raises(studio.StudioError, match="no renderer has been recorded as available"):
        studio.record_gate_decision(
            project, "proposal", "approve", "", fingerprint, render_runtime="hyperframes",
        )
    with pytest.raises(studio.StudioError, match="only when approving a proposal"):
        studio.record_gate_decision(
            project, "proposal", "request_changes", "Revise", fingerprint,
            render_runtime="hyperframes",
        )
    assert studio._load_checkpoint_file(project, "proposal")["status"] == "awaiting_human"
    assert studio.read_gate_log(project) == []


def test_document_get_exposes_canonical_artifact_and_markdown_edit_is_draft(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    saved = studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Script", "kind": "script", "artifact": script,
    })
    assert saved["projection_status"] == "synchronized"
    assert saved["canonical_artifact"]["artifact"] == script
    assert saved["canonical_artifact"]["sha256"] == studio._canonical_json_digest(script)

    edited = studio.save_document(project, "script", {
        "content": "# Edited Markdown only\n",
        "title": "Script", "kind": "script", "artifact": script,
        "expected_version": saved["version"], "expected_sha256": saved["sha256"],
    })
    assert edited["projection_status"] == "draft"
    assert json.loads((project / "checkpoint_script.json").read_text(encoding="utf-8"))["artifacts"]["script"] == script


def test_approval_refuses_newer_standalone_artifact_without_overwriting_it(tmp_path):
    project = tmp_path / "film"
    script = _openmontage_script_gate(project)
    studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script), "title": "Script", "kind": "script", "artifact": script,
    })
    checkpoint = studio._load_checkpoint_file(project, "script")
    fingerprint = studio.checkpoint_fingerprint(checkpoint, project)
    newer = dict(script, title="Newer standalone revision")
    _write_json(project / "artifacts" / "script.json", newer)

    with pytest.raises(studio.StudioError) as caught:
        studio.record_gate_decision(project, "script", "approve", "", fingerprint)

    assert caught.value.status_code == 409
    assert json.loads((project / "artifacts" / "script.json").read_text(encoding="utf-8")) == newer
    assert studio._load_checkpoint_file(project, "script")["status"] == "awaiting_human"


def test_http_live_preview_is_safe_and_does_not_save(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backlot import local_guard
    from backlot import server as server_mod
    from backlot import state as state_mod

    root = tmp_path / "projects"
    project = root / "film"
    _openmontage_script_gate(project)
    monkeypatch.setattr(state_mod, "PROJECTS_DIR", root)
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", root)
    monkeypatch.setattr(server_mod, "_PROJECTS_ROOT_STR", str(root.resolve()))

    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    docs_before = set()
    docs_dir = project / "studio" / "documents"
    if docs_dir.exists():
        docs_before = {p.name for p in docs_dir.iterdir() if p.is_dir()}
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as client:
        response = client.post(
            "/api/studio/film/documents/preview",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
            json={"content": "# Live <script>alert(1)</script>\n\n**Preview**"},
        )
        assert response.status_code == 200, response.text
        assert "<h1>Live &lt;script&gt;alert(1)&lt;/script&gt;</h1>" in response.json()["preview_html"]
        assert "<strong>Preview</strong>" in response.json()["preview_html"]
        # Preview must not create or modify any documents.
        docs_after = set()
        if docs_dir.exists():
            docs_after = {p.name for p in docs_dir.iterdir() if p.is_dir()}
        assert docs_after == docs_before


def _source_only_checkpoint(project: Path) -> None:
    _write_json(project / "checkpoint_narration_lines.json", {
        "version": "1.0",
        "project_id": project.name,
        "pipeline_type": "openmontage-studio",
        "stage": "narration_lines",
        "status": "completed",
        "human_approved": False,
        "artifacts": {},
        "metadata": {"optional_branch": "not_selected"},
    })


def _orphan_narration_artifact() -> dict:
    return {
        "version": "1.0",
        "title": "Orphaned narration",
        "source_language": "en",
        "lines": [{
            "line_id": "s01-l001", "scene_id": "s01",
            "source_text": "A readable source line.",
        }],
        "metadata": {"prepared_in_backlot": True},
    }


def test_source_only_checkpoint_suppresses_orphan_narration_artifact(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    _approve_stage_with_document(project, "script", "script")
    _source_only_checkpoint(project)
    _write_json(project / "artifacts" / "narration_lines.json", _orphan_narration_artifact())

    narration = studio.get_narration(project)

    assert narration["found"] is False
    assert narration["editable"] is False
    assert narration["lines"] == []
    assert narration["line_count"] == 0
    for line in narration["lines"]:
        assert line["takes"] == []


def test_source_only_progress_suppresses_orphan_narration_projections(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    _approve_stage_with_document(project, "script", "script")
    _source_only_checkpoint(project)
    _write_json(project / "artifacts" / "narration_lines.json", _orphan_narration_artifact())
    studio.save_document(project, "narration_lines", {
        "content": "# Orphaned narration\n",
        "title": "Orphaned narration", "kind": "narration_lines",
        "artifact": _orphan_narration_artifact(),
    })

    progress = studio.get_progress(project)
    stage = next(item for item in progress["stages"] if item["name"] == "narration_lines")

    assert stage["optional_branch"] == "not_selected"
    assert all(not artifact["available"] for artifact in stage["artifacts"])
    assert stage["documents"] == []
    assert all(item["name"] != "narration_lines" for item in progress["unassigned_artifacts"])


def test_source_only_rejects_narration_prepare_and_translation_save(tmp_path):
    project = tmp_path / "film"
    _openmontage_script_gate(project)
    _approve_stage_with_document(project, "script", "script")
    _source_only_checkpoint(project)

    with pytest.raises(studio.StudioError) as prepare_error:
        studio.prepare_narration_from_script(project)
    assert prepare_error.value.status_code == 409
    assert not (project / "artifacts" / "narration_lines.json").exists()

    orphan = _orphan_narration_artifact()
    orphan_path = project / "artifacts" / "narration_lines.json"
    _write_json(orphan_path, orphan)
    digest = studio._sha256(orphan_path.read_bytes())

    with pytest.raises(studio.StudioError) as save_error:
        studio.save_narration_translations(project, {
            "expected_digest": digest,
            "target_language": "si",
            "lines": [{"line_id": "s01-l001", "translated_text": "පරිවර්තනය"}],
        })
    assert save_error.value.status_code == 409
    assert json.loads(orphan_path.read_text(encoding="utf-8")) == orphan


def test_source_only_take_routes_fail_closed(tmp_path):
    project = tmp_path / "film"
    _source_only_checkpoint(project)

    with pytest.raises(studio.StudioError) as list_error:
        studio.list_line_takes(project, "s01-l001")
    assert list_error.value.status_code == 409

    with pytest.raises(studio.StudioError) as save_error:
        studio.save_take(project, "s01-l001", b"audio", "audio/mpeg", 1.0)
    assert save_error.value.status_code == 409
    assert not (project / studio.TAKES_DIRNAME).exists()

    with pytest.raises(studio.StudioError) as select_error:
        studio.select_take(project, "s01-l001", "take-1")
    assert select_error.value.status_code == 409

    with pytest.raises(studio.StudioError) as delete_error:
        studio.delete_take(project, "s01-l001", "take-1")
    assert delete_error.value.status_code == 409

    with pytest.raises(studio.StudioError) as transcript_error:
        studio.save_take_transcript(project, "s01-l001", "take-1", {"segments": []})
    assert transcript_error.value.status_code == 409

    with pytest.raises(studio.StudioError) as review_error:
        studio.review_take_transcript(project, "s01-l001", "take-1", reviewed=True)
    assert review_error.value.status_code == 409


def test_selected_narration_behavior_is_unchanged_without_source_only_marker(tmp_path):
    project = tmp_path / "film"
    script = _script()
    _write_json(project / "artifacts" / "script.json", script)
    _write_json(project / "checkpoint_script.json", {
        "stage": "script", "status": "completed", "human_approved": True,
        "artifacts": {"script": script},
    })

    narration = studio.prepare_narration_from_script(project)

    assert narration["found"] is True
    assert narration["editable"] is True
    assert narration["lines"][0]["line_id"] == "s01-l001"
    assert studio.list_line_takes(project, "s01-l001")["takes"] == []
