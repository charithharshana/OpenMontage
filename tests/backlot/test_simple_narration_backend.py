from __future__ import annotations

import hashlib
import io
import json
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backlot import local_guard, server as server_mod, state as state_mod, studio
from lib.checkpoint import CheckpointValidationError, _simple_narration_completion_is_current, get_next_stage, init_project, write_checkpoint
from tests.contracts.test_phase0_contracts import sample_artifact


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _script() -> dict:
    return {
        "version": "1.0",
        "title": "Simple narration",
        "total_duration_seconds": 2,
        "sections": [{
            "id": "s01", "text": "Hello world.", "start_seconds": 0, "end_seconds": 2,
        }],
    }


def _project_through_script(tmp_path: Path) -> Path:
    project = init_project("film", title="Film", pipeline_type="openmontage-simple", pipeline_dir=tmp_path)
    root = project.parent
    write_checkpoint(root, project.name, "research", "completed", {"research_brief": sample_artifact("research_brief")}, pipeline_type="openmontage-simple")
    proposal = sample_artifact("proposal_packet")
    proposal["approval"]["status"] = "pending"
    write_checkpoint(root, project.name, "proposal", "completed", {"proposal_packet": proposal}, pipeline_type="openmontage-simple")
    script = _script()
    write_checkpoint(root, project.name, "script", "completed", {"script": script}, pipeline_type="openmontage-simple")
    _write_json(project / "artifacts" / "script.json", script)
    return project


def _prepare(project: Path) -> dict:
    result = studio.prepare_narration_from_script(project)
    assert result["found"] is True
    assert result["line_count"] == 1
    return result


def _wav_bytes() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b"\0\0" * 8000)
    return buffer.getvalue()


def _transcript() -> dict:
    return {
        "language": "en",
        "duration_seconds": 1.0,
        "segments": [{
            "start": 0, "end": 1, "text": "Hello world.",
            "words": [{"word": "Hello", "start": 0, "end": 1}],
        }],
    }


def _confirm_narration(project: Path, monkeypatch=None) -> dict:
    narration = studio.get_narration(project)
    if not narration["found"]:
        narration = _prepare(project)
    digest = narration["artifact_digest"]
    if monkeypatch is not None:
        monkeypatch.setattr(studio, "_probe_recorded_audio", lambda path, mime: 1.0)
    else:
        original = studio._probe_recorded_audio
        studio._probe_recorded_audio = lambda path, mime: 1.0
    try:
        line = narration["lines"][0]
        line_id = line["line_id"]
        saved = studio.save_recorded_take(
            project, line_id, _wav_bytes(), "audio/wav", expected_digest=digest,
        )
        take_id = saved["take"]["take_id"]
        current = studio.get_narration(project)["artifact_digest"]
        studio.select_take(project, line_id, take_id, expected_digest=current)
        current = studio.get_narration(project)["artifact_digest"]
        transcript = _transcript()
        transcript["segments"][0]["text"] = line.get("translated_text") or line["source_text"]
        studio.save_take_transcript(project, line_id, take_id, transcript, expected_digest=current)
        current = studio.get_narration(project)["artifact_digest"]
        studio.review_take_transcript(project, line_id, take_id, reviewed=True, expected_digest=current)
        return studio.complete_simple_narration(project, {
            "action": "done", "expected_digest": studio.get_narration(project)["artifact_digest"],
        })
    finally:
        if monkeypatch is None:
            studio._probe_recorded_audio = original


def _materialize_confirmed_narration(project: Path) -> dict:
    narration = studio.get_narration(project)
    rows = []
    manifest_assets = []
    for position, line in enumerate(narration["lines"]):
        takes = studio.list_line_takes(project, line["line_id"])
        take = next(item for item in takes["takes"] if item["selected"])
        source = project / take["media_path"]
        asset = project / "assets" / "audio" / f"{line['line_id']}.wav"
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_bytes(source.read_bytes())
        digest = studio._file_sha256(asset)
        assert digest == take["sha256"]
        rows.append({
            "line_id": line["line_id"], "scene_id": line["scene_id"],
            "language": take.get("language") or narration["source_language"],
            "state": "synthetic_voice" if take["kind"] == "synthetic" else "recorded_audio",
            "take_id": take["take_id"], "take_source_path": take["media_path"],
            "take_sha256": take["sha256"], "asset_id": f"narration-{line['line_id']}",
            "asset_path": asset.relative_to(project).as_posix(), "copy_sha256": digest,
            "transcoded": False,
            "voice_id": take["provenance"].get("voice_id") or None,
            "decision_id": take["provenance"].get("consent_decision_id"),
            "transcript": {"language": take["language"], "take_id": take["take_id"]},
        })
        manifest_assets.append({
            "id": f"narration-{line['line_id']}", "type": "narration",
            "subtype": "synthetic_voice" if take["kind"] == "synthetic" else "recorded_audio",
            "path": asset.relative_to(project).as_posix(),
            "source_tool": "tts_selector" if take["kind"] == "synthetic" else "local_recording",
            "provider": take["provenance"].get("provider"), "scene_id": line["scene_id"],
            "format": "wav", "duration_seconds": take.get("duration_seconds") or 1,
            "cost_usd": 0, "license": "project-recorded",
            "generation_summary": f"Confirmed narration take {take['take_id']} for {line['line_id']}",
        })
    manifest = {
        "version": "1.0", "assets": manifest_assets,
        "metadata": {"narration_handoff": {
            "narration_artifact_digest": narration["artifact_digest"],
            "narration_artifact_path": "artifacts/narration_lines.json", "lines": rows,
        }},
    }
    validate = __import__("schemas.artifacts", fromlist=["validate_artifact"]).validate_artifact
    validate("asset_manifest", manifest)
    _write_json(project / "artifacts" / "asset_manifest.json", manifest)
    return manifest


def _http_project(tmp_path: Path, monkeypatch, project_id: str = "film") -> tuple[Path, TestClient]:
    project = _project_through_script(tmp_path)
    if project.name != project_id:
        project.rename(project.with_name(project_id))
        project = project.with_name(project_id)
        marker_path = project / "project.json"
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        marker["project_id"] = project_id
        _write_json(marker_path, marker)
        for checkpoint_path in project.glob("checkpoint_*.json"):
            checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            checkpoint["project_id"] = project_id
            _write_json(checkpoint_path, checkpoint)
    monkeypatch.setattr(state_mod, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(server_mod, "_summary_cache", {})
    monkeypatch.setattr(server_mod, "_PROJECTS_ROOT_STR", str(tmp_path.resolve()).lower())
    monkeypatch.setattr(server_mod, "THUMB_CACHE_DIR", tmp_path / "http-thumbs")

    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    return project, TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750")


def _http_headers() -> dict:
    return {"X-Backlot-Token": local_guard.SESSION_TOKEN}


def test_simple_http_documents_completion_and_recorded_upload_contract(tmp_path, monkeypatch):
    project = _project_through_script(tmp_path)
    http_root = tmp_path / "http-projects"
    http_root.mkdir()
    project.rename(http_root / project.name)
    project = http_root / project.name
    monkeypatch.setattr(state_mod, "PROJECTS_DIR", http_root)
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", http_root)
    monkeypatch.setattr(server_mod, "_summary_cache", {})
    monkeypatch.setattr(server_mod, "_PROJECTS_ROOT_STR", str(http_root.resolve()).lower())
    monkeypatch.setattr(server_mod, "THUMB_CACHE_DIR", tmp_path / "http-thumbs")

    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    headers = {"X-Backlot-Token": local_guard.SESSION_TOKEN}
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as client:
        documents = client.get("/api/studio/film/documents", headers=headers)
        assert documents.status_code == 200, documents.text
        assert {item["doc_id"] for item in documents.json()["documents"]} == {"research_brief", "proposal_packet", "script"}
        skipped = client.post("/api/studio/film/narration/complete", headers=headers, json={"action": "skip"})
        assert skipped.status_code == 409, skipped.text
        assert "source-only Skip is disabled" in skipped.text
        assert get_next_stage(project.parent, project.name, "openmontage-simple") == "narration_lines"

    (tmp_path / "other").mkdir()
    other = _project_through_script(tmp_path / "other")
    other.rename(http_root / "other")
    other = http_root / "other"
    narration = _prepare(other)
    digest = narration["artifact_digest"]
    monkeypatch.setattr(studio, "_probe_recorded_audio", lambda path, mime: 1.0)
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as client:
        upload = client.post(
            "/api/studio/other/narration/s01-l001/takes",
            headers={**headers, "Content-Type": "audio/wav", "X-Narration-Digest": digest},
            content=_wav_bytes(),
        )
        assert upload.status_code == 200, upload.text
        take_id = upload.json()["take"]["take_id"]
        selected = client.post(
            f"/api/studio/other/narration/s01-l001/takes/{take_id}/select",
            headers=headers,
            json={"expected_digest": digest},
        )
        assert selected.status_code == 200, selected.text
        assert selected.json()["selected_take_id"] == take_id


def test_simple_http_done_rejects_skip_and_matches_exact_ui_contract(tmp_path, monkeypatch):
    (tmp_path / "skip").mkdir()
    skip_project, client = _http_project(tmp_path / "skip", monkeypatch, "skip-film")
    with client:
        response = client.post(
            "/api/studio/skip-film/narration/complete", headers=_http_headers(), json={"action": "skip"},
        )
    assert response.status_code == 409, response.text
    assert not (skip_project / "artifacts" / "narration_lines.json").exists()
    assert get_next_stage(skip_project.parent, skip_project.name, "openmontage-simple") == "narration_lines"

    done_root = tmp_path / "done"
    done_root.mkdir()
    done_project, client = _http_project(done_root, monkeypatch)
    narration = _prepare(done_project)
    digest = narration["artifact_digest"]
    with client:
        missing_audio = client.post(
            "/api/studio/film/narration/complete", headers=_http_headers(),
            json={"action": "done", "expected_digest": digest},
        )
        assert missing_audio.status_code == 409, missing_audio.text
        assert not (done_project / "checkpoint_narration_lines.json").exists() or json.loads(
            (done_project / "checkpoint_narration_lines.json").read_text(encoding="utf-8")
        )["status"] == "in_progress"

        monkeypatch.setattr(studio, "_probe_recorded_audio", lambda path, mime: 1.0)
        saved = studio.save_recorded_take(
            done_project, "s01-l001", _wav_bytes(), "audio/wav", expected_digest=digest,
        )
        take_id = saved["take"]["take_id"]
        studio.save_take_transcript(done_project, "s01-l001", take_id, _transcript(), expected_digest=studio.get_narration(done_project)["artifact_digest"])
        studio.review_take_transcript(done_project, "s01-l001", take_id, reviewed=True, expected_digest=studio.get_narration(done_project)["artifact_digest"])
        stale = client.post(
            "/api/studio/film/narration/complete", headers=_http_headers(),
            json={"action": "done", "expected_digest": "0" * 64},
        )
        assert stale.status_code == 409, stale.text
        done = client.post(
            "/api/studio/film/narration/complete", headers=_http_headers(),
            json={"action": "done", "expected_digest": studio.get_narration(done_project)["artifact_digest"]},
        )

    assert done.status_code == 200, done.text
    payload = done.json()
    assert payload["decision"] == "completed"
    assert payload["optional_branch"] == "selected"
    assert payload["next_stage"] == "scene_plan"
    checkpoint = json.loads((done_project / "checkpoint_narration_lines.json").read_text(encoding="utf-8"))
    assert checkpoint["status"] == "completed"
    assert checkpoint["metadata"]["optional_branch"] == "selected"
    assert checkpoint["human_approval_required"] is False
    assert checkpoint["human_approved"] is False
    assert get_next_stage(done_project.parent, done_project.name, "openmontage-simple") == "scene_plan"


def test_simple_script_revision_creates_canonical_version_and_reopens_narration(tmp_path):
    project = _project_through_script(tmp_path)
    narration = _prepare(project)
    write_checkpoint(
        tmp_path, "film", "scene_plan", "in_progress", {"scene_plan": sample_artifact("scene_plan")},
        pipeline_type="openmontage-simple",
    )
    documents = studio.list_documents(project)
    assert [item["doc_id"] for item in documents] == ["research_brief", "proposal_packet", "script", "narration_lines", "scene_plan"]
    assert all(item["read_only"] is True for item in documents)
    assert all(item["canonical_stage"] for item in documents)
    with pytest.raises(studio.StudioError) as error:
        studio.save_document(project, "script", {"content": "replacement"})
    assert error.value.status_code == 409

    revised = _script()
    revised["sections"][0]["text"] = "Hello revised world."
    result = studio.revise_script_from_narration(project, {
        "script": revised,
        "expected_script_digest": studio._canonical_json_digest(_script()),
        "expected_narration_digest": narration["artifact_digest"],
    })
    assert result["document"]["version"] == 2
    assert result["narration"]["lines"][0]["source_text"] == "Hello revised world."
    assert result["confirmation_required"] is True
    assert studio.get_document(project, "script")["version"] == 2
    assert studio.get_document(project, "script", 1)["canonical_artifact"]["artifact"] == _script()
    assert json.loads((project / "checkpoint_narration_lines.json").read_text(encoding="utf-8"))["status"] == "in_progress"
    assert get_next_stage(tmp_path, "film", "openmontage-simple") == "narration_lines"


def test_simple_resume_blocks_at_narration_until_real_confirmation(tmp_path, monkeypatch):
    project = _project_through_script(tmp_path)
    assert get_next_stage(tmp_path, "film", "openmontage-simple") == "narration_lines"
    with pytest.raises(CheckpointValidationError):
        write_checkpoint(tmp_path, "film", "scene_plan", "completed", {"scene_plan": sample_artifact("scene_plan")}, pipeline_type="openmontage-simple")
    with pytest.raises(studio.StudioError, match="source-only Skip is disabled"):
        studio.complete_simple_narration(project, {"action": "skip"})

    result = _confirm_narration(project, monkeypatch)
    assert result["decision"] == "completed"
    assert result["next_stage"] == "scene_plan"
    assert get_next_stage(tmp_path, "film", "openmontage-simple") == "scene_plan"
    checkpoint = json.loads((project / "checkpoint_narration_lines.json").read_text(encoding="utf-8"))
    assert checkpoint["human_approval_required"] is False
    assert checkpoint["human_approved"] is False
    assert checkpoint["metadata"]["optional_branch"] == "selected"
    assert not (project / ".backlot" / "studio" / "approvals").exists()


def test_legacy_skip_and_later_completed_files_resume_at_narration(tmp_path, monkeypatch):
    project = _project_through_script(tmp_path)
    _prepare(project)
    legacy_path = project / "checkpoint_narration_lines.json"
    legacy = {
        "version": "1.0", "project_id": "film", "pipeline_type": "openmontage-simple",
        "stage": "narration_lines", "status": "completed", "timestamp": "2026-01-01T00:00:00Z",
        "artifacts": {}, "human_approval_required": False, "human_approved": False,
        "metadata": {"optional_branch": "not_selected", "optional_branch_selection_via": "backlot-studio"},
        "review": {}, "cost_snapshot": {"total_spent_usd": 0},
    }
    _write_json(legacy_path, legacy)
    later_path = project / "checkpoint_scene_plan.json"
    later = dict(legacy, stage="scene_plan", artifacts={"scene_plan": sample_artifact("scene_plan")}, metadata={})
    _write_json(later_path, later)
    assert get_next_stage(tmp_path, "film", "openmontage-simple") == "narration_lines"
    progress = studio.get_progress(project)
    assert progress["active_stage"] == "narration_lines"
    assert "Open Narration Studio" in progress["next_action"]
    result = _confirm_narration(project, monkeypatch)
    assert result["next_stage"] == "scene_plan"
    assert json.loads(later_path.read_text(encoding="utf-8"))["status"] == "in_progress"


def test_simple_checkpoint_rejects_unauthorized_done_or_skip(tmp_path):
    project = _project_through_script(tmp_path)
    narration = _prepare(project)
    artifact = json.loads((project / "artifacts" / "narration_lines.json").read_text(encoding="utf-8"))
    for metadata in (
        {"optional_branch": "selected"},
        {"optional_branch": "not_selected", "optional_branch_selection_via": "backlot-studio", "script_artifact_digest": "0" * 64},
        {"optional_branch": "not_selected", "optional_branch_selection_via": "backlot-studio", "script_artifact_digest": "0" * 64, "preserved_unselected_draft": True},
    ):
        with pytest.raises(CheckpointValidationError):
            write_checkpoint(
                tmp_path, "film", "narration_lines", "completed",
                {"narration_lines": artifact}, pipeline_type="openmontage-simple",
                human_approval_required=False, human_approved=False, metadata=metadata,
            )
    with pytest.raises(CheckpointValidationError):
        write_checkpoint(
            tmp_path, "film", "narration_lines", "completed", {"narration_lines": artifact},
            pipeline_type="openmontage-simple", human_approval_required=False,
            human_approved=False,
            metadata={"optional_branch": "not_selected", "optional_branch_selection_via": "backlot-studio", "script_artifact_digest": "0" * 64},
        )
    forged = {
        "version": "1.0", "project_id": "film", "pipeline_type": "openmontage-simple",
        "stage": "narration_lines", "status": "completed", "artifacts": {},
        "metadata": {"optional_branch": "not_selected", "optional_branch_selection_via": "backlot-studio", "script_artifact_digest": "0" * 64},
    }
    assert _simple_narration_completion_is_current(project, forged) is False
    assert get_next_stage(tmp_path, "film", "openmontage-simple") == "narration_lines"


def test_simple_done_requires_current_narration_and_reviewed_take(tmp_path, monkeypatch):
    project = _project_through_script(tmp_path)
    narration = _prepare(project)
    digest = narration["artifact_digest"]
    with pytest.raises(studio.StudioError) as error:
        studio.complete_simple_narration(project, {"action": "done", "expected_digest": digest})
    assert error.value.status_code == 409

    monkeypatch.setattr(studio, "_probe_recorded_audio", lambda path, mime: 1.0)
    saved = studio.save_recorded_take(
        project, "s01-l001", _wav_bytes(), "audio/wav", expected_digest=digest,
    )
    take_id = saved["take"]["take_id"]
    studio.select_take(project, "s01-l001", take_id, expected_digest=studio.get_narration(project)["artifact_digest"])
    studio.save_take_transcript(project, "s01-l001", take_id, _transcript(), expected_digest=studio.get_narration(project)["artifact_digest"])
    studio.review_take_transcript(project, "s01-l001", take_id, reviewed=True, expected_digest=studio.get_narration(project)["artifact_digest"])

    result = studio.complete_simple_narration(project, {"action": "done", "expected_digest": studio.get_narration(project)["artifact_digest"]})

    assert result["decision"] == "completed"
    assert result["next_stage"] == "scene_plan"
    assert get_next_stage(tmp_path, "film", "openmontage-simple") == "scene_plan"
    checkpoint = json.loads((project / "checkpoint_narration_lines.json").read_text(encoding="utf-8"))
    assert checkpoint["human_approval_required"] is False
    assert checkpoint["human_approved"] is False
    assert checkpoint["metadata"]["narration_artifact_digest"] == studio._canonical_json_digest(json.loads((project / "artifacts" / "narration_lines.json").read_text(encoding="utf-8")))


def test_simple_done_rejects_stale_digest_and_changed_take(tmp_path, monkeypatch):
    project = _project_through_script(tmp_path)
    narration = _prepare(project)
    digest = narration["artifact_digest"]
    monkeypatch.setattr(studio, "_probe_recorded_audio", lambda path, mime: 1.0)
    saved = studio.save_recorded_take(project, "s01-l001", _wav_bytes(), "audio/wav", expected_digest=digest)
    take_id = saved["take"]["take_id"]
    studio.select_take(project, "s01-l001", take_id, expected_digest=studio.get_narration(project)["artifact_digest"])
    studio.save_take_transcript(project, "s01-l001", take_id, _transcript(), expected_digest=studio.get_narration(project)["artifact_digest"])
    studio.review_take_transcript(project, "s01-l001", take_id, reviewed=True, expected_digest=studio.get_narration(project)["artifact_digest"])

    with pytest.raises(studio.StudioError) as error:
        studio.complete_simple_narration(project, {"action": "done", "expected_digest": "0" * 64})
    assert error.value.status_code == 409
    with pytest.raises(studio.StudioError, match="expected_digest is required"):
        studio.select_take(project, "s01-l001", take_id)

    studio.complete_simple_narration(project, {"action": "done", "expected_digest": studio.get_narration(project)["artifact_digest"]})
    take_path = project / saved["take"]["media_path"]
    take_path.write_bytes(_wav_bytes() + b"changed")
    assert get_next_stage(tmp_path, "film", "openmontage-simple") == "narration_lines"


def test_recorded_upload_validates_digest_format_size_and_project_containment(tmp_path, monkeypatch):
    project = _project_through_script(tmp_path)
    narration = _prepare(project)
    digest = narration["artifact_digest"]
    monkeypatch.setattr(studio, "_probe_recorded_audio", lambda path, mime: 1.0)

    with pytest.raises(studio.StudioError) as stale:
        studio.save_recorded_take(project, "s01-l001", _wav_bytes(), "audio/wav", expected_digest="0" * 64)
    assert stale.value.status_code == 409
    with pytest.raises(studio.StudioError) as wrong_type:
        studio.save_recorded_take(project, "s01-l001", b"not audio", "audio/wav", expected_digest=digest)
    assert wrong_type.value.status_code == 415
    with pytest.raises(studio.StudioError) as unknown_line:
        studio.save_recorded_take(project, "missing", _wav_bytes(), "audio/wav", expected_digest=digest)
    assert unknown_line.value.status_code == 404
    with pytest.raises(studio.StudioError) as too_large:
        studio.save_recorded_take(project, "s01-l001", b"x" * (studio.MAX_AUDIO_BYTES + 1), "audio/wav", expected_digest=digest)
    assert too_large.value.status_code == 413

    saved = studio.save_recorded_take(project, "s01-l001", _wav_bytes(), "audio/wav", expected_digest=digest)
    take_path = project / saved["take"]["media_path"]
    assert take_path.is_file()
    assert take_path.resolve().is_relative_to(project.resolve())
    assert hashlib.sha256(take_path.read_bytes()).hexdigest() == saved["take"]["sha256"]
    assert saved["take"]["kind"] == "recorded"
    assert saved["take"]["selected"] is True


def test_recorded_upload_is_simple_only_and_advanced_receipts_are_untouched(tmp_path, monkeypatch):
    project = _project_through_script(tmp_path)
    narration = _prepare(project)
    digest = narration["artifact_digest"]
    marker = json.loads((project / "project.json").read_text(encoding="utf-8"))
    marker["pipeline_type"] = "openmontage-studio"
    _write_json(project / "project.json", marker)
    monkeypatch.setattr(studio, "_probe_recorded_audio", lambda path, mime: pytest.fail("advanced upload must not probe local recording"))

    with pytest.raises(studio.StudioError) as error:
        studio.save_recorded_take(project, "s01-l001", _wav_bytes(), "audio/wav", expected_digest=digest)
    assert error.value.status_code == 409
    assert not (project / "narration_takes").exists()
