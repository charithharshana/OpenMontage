from __future__ import annotations

import json
from pathlib import Path

import pytest

from backlot import studio
from lib.checkpoint import write_checkpoint
from schemas.artifacts import validate_artifact
from tests.contracts.test_phase0_contracts import sample_artifact
from tests.backlot.test_simple_narration_backend import _materialize_confirmed_narration
from tools.publishers.export_bundle import ExportBundle


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _confirm_advanced_narration(project: Path, script: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_json(project / "artifacts" / "script.json", script)
    narration = studio.get_narration(project)
    if not narration["found"]:
        narration = studio.prepare_narration_from_script(project)
    line = narration["lines"][0]
    line_id = line["line_id"]
    take_path = project / "narration_takes" / line_id / "confirmed.wav"
    take_path.parent.mkdir(parents=True, exist_ok=True)
    take_path.write_bytes(b"confirmed narration audio")
    artifact_path = project / "artifacts" / "narration_lines.json"
    artifact = json.loads(artifact_path.read_text(encoding="utf-8"))
    digest = studio._sha256(artifact_path.read_bytes())
    _write_json(project / "narration_takes" / line_id / "index.json", {
        "line_id": line_id,
        "selected_take_id": "confirmed-take",
        "takes": [{
            "take_id": "confirmed-take", "file": "confirmed.wav", "kind": "synthetic",
            "sha256": studio._file_sha256(take_path), "language": "en",
            "provenance": {"provider": "ai33", "voice_id": "clone_test", "narration_digest": digest, "consent_decision_id": "test-consent"},
            "transcript": {
                "language": "en", "duration_seconds": 1,
                "segments": [{"start": 0, "end": 1, "text": line["source_text"], "words": [{"word": "confirmed", "start": 0, "end": 1}]}],
                "reviewed": True,
            },
        }],
    })
    consent_path = studio.studio_root(project) / "narration_voice_consents.jsonl"
    consent_path.parent.mkdir(parents=True, exist_ok=True)
    consent_path.write_text(json.dumps({
        "decision_id": "test-consent", "narration_digest": digest, "line_ids": [line_id],
    }) + "\n", encoding="utf-8")
    real_approval_is_current = studio.approval_is_current
    monkeypatch.setattr(
        studio, "approval_is_current",
        lambda project_dir, stage, checkpoint=None, *args, **kwargs: True
        if stage == "script" else real_approval_is_current(project_dir, stage, checkpoint, *args, **kwargs),
    )
    result = studio.complete_simple_narration(project, {"action": "done", "expected_digest": digest})
    assert result["decision"] == "completed"


def _finished_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, bytes]:
    project = tmp_path / "film"
    video = project / "renders" / "final.mp4"
    payload = b"finished-video-test-bytes"
    video.parent.mkdir(parents=True)
    video.write_bytes(payload)
    digest = studio._file_sha256(video)
    _write_json(project / "project.json", {
        "project_id": project.name,
        "pipeline_type": "openmontage-studio",
        "title": "Film",
    })
    render = {
        "version": "1.0",
        "outputs": [{
            "path": "renders/final.mp4", "format": "mp4", "resolution": "1920x1080",
            "duration_seconds": 8, "sha256": digest,
            "probe_evidence": {
                "valid_container": True, "duration_seconds": 8,
                "resolution": "1920x1080", "has_audio": True, "video_codec": "h264",
            },
        }],
    }
    final = {
        "version": "1.0", "output_path": "renders/final.mp4", "output_sha256": digest,
        "status": "pass",
        "checks": {
            "technical_probe": {
                "valid_container": True, "duration_seconds": 8,
                "resolution": "1920x1080", "has_audio": True, "codec": "h264",
            },
            "visual_spotcheck": {"frames_sampled": 4},
            "audio_spotcheck": {"mix_intelligible": True},
            "promise_preservation": {"delivery_promise_honored": True},
            "subtitle_check": {"subtitles_expected": False},
        },
    }
    write_checkpoint(
        project.parent, project.name, "research", "completed",
        {"research_brief": sample_artifact("research_brief")}, pipeline_type="openmontage-studio",
    )
    write_checkpoint(
        project.parent, project.name, "proposal", "completed",
        {"proposal_packet": sample_artifact("proposal_packet")}, pipeline_type="openmontage-studio",
    )
    script = sample_artifact("script")
    write_checkpoint(
        project.parent, project.name, "script", "awaiting_human", {"script": script},
        pipeline_type="openmontage-studio", human_approval_required=True,
    )
    studio.save_document(project, "script", {
        "content": studio._artifact_markdown("script", script),
        "title": "Script", "kind": "script", "artifact": script,
    })
    script_checkpoint = studio._load_checkpoint_file(project, "script")
    studio.record_gate_decision(
        project, "script", "approve", "", studio.checkpoint_fingerprint(script_checkpoint, project),
    )
    _confirm_advanced_narration(project, script, monkeypatch)
    for stage, artifact_name in (("scene_plan", "scene_plan"), ("assets", "asset_manifest"), ("edit", "edit_decisions")):
        artifact = _materialize_confirmed_narration(project) if stage == "assets" else sample_artifact(artifact_name)
        if stage == "edit":
            artifact["render_runtime"] = "remotion"
        write_checkpoint(
            project.parent, project.name, stage, "completed", {artifact_name: artifact},
            pipeline_type="openmontage-studio",
        )
    validate_artifact("render_report", render)
    validate_artifact("final_review", final)
    _write_json(project / "artifacts" / "render_report.json", render)
    _write_json(project / "artifacts" / "final_review.json", final)
    write_checkpoint(
        project.parent, project.name, "compose", "awaiting_human",
        {"render_report": render, "final_review": final},
        pipeline_type="openmontage-studio", human_approval_required=True,
        metadata={"studio_documents": ["render-report", "final-review"]},
    )
    for name, artifact in (("render_report", render), ("final_review", final)):
        doc_id = name.replace("_", "-")
        studio.save_document(project, doc_id, {
            "content": studio._artifact_markdown(name, artifact),
            "title": name.replace("_", " ").title(), "kind": name, "artifact": artifact,
        })
    monkeypatch.setattr(
        "tools.video._shared.probe_output",
        lambda path: {
            "valid_container": True, "duration_seconds": 8,
            "video_width": 1920, "video_height": 1080, "video_codec": "h264",
            "audio_streams": 1,
        },
    )
    return project, payload


def _approve_compose(project: Path) -> str:
    checkpoint = studio._load_checkpoint_file(project, "compose")
    video = studio._finished_video_record(project)
    result = studio.record_gate_decision(
        project, "compose", "approve", "Finished video inspected",
        studio.checkpoint_fingerprint(checkpoint, project), finished_video_played=True,
        finished_video_sha256=video["sha256"],
    )
    return result["receipt"]["receipt_id"]


def test_compose_requires_playback_and_binds_exact_video_receipt(tmp_path, monkeypatch):
    project, payload = _finished_project(tmp_path, monkeypatch)
    checkpoint = studio._load_checkpoint_file(project, "compose")
    fingerprint = studio.checkpoint_fingerprint(checkpoint, project)

    with pytest.raises(studio.StudioError, match="Play the finished video"):
        studio.record_gate_decision(project, "compose", "approve", "", fingerprint)
    with pytest.raises(studio.StudioError, match="current finished video"):
        studio.record_gate_decision(
            project, "compose", "approve", "", fingerprint,
            finished_video_played=True, finished_video_sha256="0" * 64,
        )

    receipt_id = _approve_compose(project)
    receipt = studio._latest_approval_receipt(project, "compose")
    assert receipt["receipt_id"] == receipt_id
    assert receipt["finished_video"]["played"] is True
    assert receipt["finished_video"]["sha256"] == studio._file_sha256(project / "renders" / "final.mp4")
    assert studio.approval_receipt_is_current(project, "compose", receipt_id)
    assert not studio.approval_receipt_is_current(project, "publish", receipt_id)
    assert not studio.approval_receipt_is_current(project, "proposal", receipt_id)

    (project / "renders" / "final.mp4").write_bytes(payload + b"changed")
    assert not studio.approval_receipt_is_current(project, "compose", receipt_id)
    with pytest.raises(studio.StudioError, match="changed|current Compose approval"):
        studio.verify_compose_export_authorization(project, str(project / "renders" / "final.mp4"), receipt_id)


def test_publish_export_requires_current_compose_receipt_and_verifies_copy(tmp_path, monkeypatch):
    project, _ = _finished_project(tmp_path, monkeypatch)
    receipt_id = _approve_compose(project)
    output = tmp_path / "export"

    missing = ExportBundle().execute({
        "video_path": str(project / "renders" / "final.mp4"), "title": "Film",
        "studio_project_dir": str(project), "export_dir": str(output),
    })
    assert not missing.success
    assert not output.exists()

    result = ExportBundle().execute({
        "video_path": str(project / "renders" / "final.mp4"), "title": "Film",
        "studio_project_dir": str(project), "compose_approval_receipt_id": receipt_id,
        "export_dir": str(output), "timestamp": "2026-12-20T19:00:00+00:00",
    })
    assert result.success, result.error
    entry = result.data["publish_log"]["entries"][0]
    assert entry["status"] == "exported"
    assert entry["source_sha256"] == entry["export_sha256"]
    assert entry["probe_evidence"]["valid_container"] is True
    assert result.data["publish_log"]["metadata"]["compose_approval_receipt_id"] == receipt_id
    validate_artifact("publish_log", result.data["publish_log"])


def test_export_rejects_wrong_source_and_cleans_failed_probe(tmp_path, monkeypatch):
    project, _ = _finished_project(tmp_path, monkeypatch)
    receipt_id = _approve_compose(project)
    other = project / "renders" / "other.mp4"
    other.write_bytes(b"different-video")
    with pytest.raises(studio.StudioError, match="exact finished video"):
        studio.verify_compose_export_authorization(project, str(other), receipt_id)

    monkeypatch.setattr("tools.video._shared.probe_output", lambda path: {"valid_container": False})
    output = tmp_path / "failed-export"
    result = ExportBundle().execute({
        "video_path": str(project / "renders" / "final.mp4"), "title": "Film",
        "studio_project_dir": str(project), "compose_approval_receipt_id": receipt_id,
        "export_dir": str(output),
    })
    assert not result.success
    assert not output.exists()

    existing_output = tmp_path / "existing-export"
    existing_video = existing_output / "video" / "output.mp4"
    existing_video.parent.mkdir(parents=True)
    existing_video.write_bytes(b"pre-existing-video")
    result = ExportBundle().execute({
        "video_path": str(project / "renders" / "final.mp4"), "title": "Film",
        "studio_project_dir": str(project), "compose_approval_receipt_id": receipt_id,
        "export_dir": str(existing_output),
    })
    assert not result.success
    assert existing_video.read_bytes() == b"pre-existing-video"


def test_continuation_emits_only_script_and_compose(tmp_path, monkeypatch):
    from backlot import continuation

    calls = []
    monkeypatch.setattr(continuation, "read_registration", lambda: {
        "version": 1, "instance_id": "instance", "url": "http://127.0.0.1:4750",
        "token": "t" * 32, "directory": str(tmp_path),
    })
    monkeypatch.setattr(continuation, "_healthy", lambda registration: True)
    monkeypatch.setattr(continuation, "_request_json", lambda url, token, payload=None: (
        calls.append((url, payload)) or (
            {"version": 1, "binding": {"binding_id": "00000000-0000-4000-8000-000000000000", "project_id": "film"}}
            if payload is None else {"status": "continued"}
        )
    ))

    assert not continuation.notify_approval_committed(tmp_path / "film", "publish", "a" * 64, "http://127.0.0.1:4750")
    assert not continuation.notify_approval_committed(tmp_path / "film", "proposal", "a" * 64, "http://127.0.0.1:4750")
    assert calls == []
    assert continuation.notify_approval_committed(tmp_path / "film", "compose", "a" * 64, "http://127.0.0.1:4750")
    assert calls[-1][1]["stage"] == "compose"
    assert calls[-1][1]["receipt_id"] == "a" * 64
    assert calls[-1][1]["backlot_url"] == "http://127.0.0.1:4750"


def test_continuation_rejects_non_loopback_and_browser_headers(tmp_path):
    from fastapi import HTTPException
    from backlot import studio_api

    request = type("Request", (), {
        "client": type("Client", (), {"host": "192.0.2.1"})(),
        "headers": {"X-Openmotion-Kilo-Token": "t" * 32},
    })()
    import asyncio
    with pytest.raises(HTTPException) as raised:
        asyncio.run(studio_api.approval_receipt_status("film", "compose", "a" * 64, request))
    assert raised.value.status_code == 403

    request.client.host = "127.0.0.1"
    request.headers["origin"] = "http://127.0.0.1:4750"
    with pytest.raises(HTTPException) as raised:
        asyncio.run(studio_api.approval_receipt_status("film", "compose", "a" * 64, request))
    assert raised.value.status_code == 403

    with pytest.raises(HTTPException) as raised:
        asyncio.run(studio_api.approval_receipt_status("film", "publish", "a" * 64, request))
    assert raised.value.status_code == 404


def test_publish_api_export_checkpoint_and_failure_cleanup(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backlot import local_guard, server as server_mod, state as state_mod

    root = tmp_path / "projects"
    project, _ = _finished_project(root, monkeypatch)
    _approve_compose(project)
    monkeypatch.setattr(state_mod, "PROJECTS_DIR", root)
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", root)
    monkeypatch.setattr(server_mod, "_PROJECTS_ROOT_STR", str(root.resolve()))
    async def no_watch():
        return None
    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    output = project / "exports" / "first"
    api_existing_video = output / "video" / "output.mp4"
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as client:
        response = client.post(
            "/api/studio/film/publish/export",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
            json={"title": "Film", "export_dir": str(output)},
        )
        assert response.status_code == 200, response.text
        checkpoint = studio._load_checkpoint_file(project, "publish")
        assert checkpoint["status"] == "completed"
        assert checkpoint["human_approval_required"] is False
        assert checkpoint["metadata"]["compose_export_verified"] is True
        assert api_existing_video.is_file()
        original_api_video = api_existing_video.read_bytes()

        second_output = project / "exports" / "failed"
        monkeypatch.setattr(studio, "save_document", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("disk full")))
        failed = client.post(
            "/api/studio/film/publish/export",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
            json={"title": "Film again", "export_dir": str(second_output)},
        )
        assert failed.status_code == 409
        assert not second_output.exists()

        existing_output = project / "exports" / "existing"
        existing_output.mkdir(parents=True)
        marker = existing_output / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        failed_existing = client.post(
            "/api/studio/film/publish/export",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
            json={"title": "Film existing", "export_dir": str(existing_output)},
        )
        assert failed_existing.status_code == 409
        assert marker.read_text(encoding="utf-8") == "keep"
        assert api_existing_video.read_bytes() == original_api_video

        from backlot import studio_api
        monkeypatch.setattr(studio_api, "EXPORTS_DIR", tmp_path / "exports")
        external_output = tmp_path / "exports" / "external-new"
        failed_external = client.post(
            "/api/studio/film/publish/export",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
            json={"title": "Film external", "export_dir": str(external_output)},
        )
        assert failed_external.status_code == 409
        assert not external_output.exists()

        unrelated_output = tmp_path / "unrelated"
        failed_unrelated = client.post(
            "/api/studio/film/publish/export",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
            json={"title": "Film unrelated", "export_dir": str(unrelated_output)},
        )
        assert failed_unrelated.status_code == 409
        assert (unrelated_output / "video" / "output.mp4").is_file()

        default_output = project / "exports"
        failed_default = client.post(
            "/api/studio/film/publish/export",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
            json={"title": "Film default"},
        )
        assert failed_default.status_code == 409
        assert api_existing_video.read_bytes() == original_api_video


def test_legacy_publish_does_not_resume_without_verified_export(tmp_path, monkeypatch):
    from lib.checkpoint import get_next_stage

    project, _ = _finished_project(tmp_path, monkeypatch)
    _approve_compose(project)
    publish_log = {"version": "1.0", "entries": [{
        "platform": "local", "status": "exported", "timestamp": "2026-01-01T00:00:00Z",
        "export_path": "exports/old",
    }]}
    from schemas.artifacts import validate_artifact
    validate_artifact("publish_log", publish_log)
    write_checkpoint(
        project.parent, project.name, "publish", "awaiting_human", {"publish_log": publish_log},
        pipeline_type="openmontage-studio",
    )
    assert get_next_stage(project.parent, project.name, "openmontage-studio") == "publish"
    stage = next(stage for stage in studio.get_progress(project)["stages"] if stage["name"] == "publish")
    assert stage["approved"] is False


def test_non_studio_proposal_approval_still_requires_runtime(tmp_path):
    project = tmp_path / "film"
    _write_json(project / "project.json", {
        "project_id": project.name, "pipeline_type": "animated-explainer", "title": "Film",
    })
    write_checkpoint(
        project.parent, project.name, "research", "completed",
        {"research_brief": sample_artifact("research_brief")}, pipeline_type="animated-explainer",
    )
    proposal = sample_artifact("proposal_packet")
    proposal["approval"] = {"status": "pending"}
    proposal["production_plan"].pop("render_runtime", None)
    proposal["metadata"] = {"runtime_review": {
        "candidate_runtime": "hyperframes",
        "presentation": {"hyperframes": {"available": True}, "ffmpeg": {"available": True}},
    }}
    write_checkpoint(
        project.parent, project.name, "proposal", "awaiting_human", {"proposal_packet": proposal},
        pipeline_type="animated-explainer",
    )
    studio.save_document(project, "proposal", {
        "content": studio._artifact_markdown("proposal_packet", proposal),
        "title": "Proposal", "kind": "proposal", "artifact": proposal,
    })
    checkpoint = studio._load_checkpoint_file(project, "proposal")
    fingerprint = studio.checkpoint_fingerprint(checkpoint, project)

    with pytest.raises(studio.StudioError, match="Choose an available renderer"):
        studio.record_gate_decision(project, "proposal", "approve", "", fingerprint)
    result = studio.record_gate_decision(
        project, "proposal", "approve", "", fingerprint, render_runtime="hyperframes",
    )
    saved = studio._load_checkpoint_file(project, "proposal")
    assert saved["artifacts"]["proposal_packet"]["production_plan"]["render_runtime"] == "hyperframes"
    assert result["receipt"]["stage"] == "proposal"


def test_non_studio_decision_does_not_emit_continuation(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from backlot import continuation, local_guard, server as server_mod, state as state_mod

    project = tmp_path / "film"
    _write_json(project / "project.json", {
        "project_id": project.name, "pipeline_type": "animated-explainer", "title": "Film",
    })
    write_checkpoint(
        project.parent, project.name, "research", "completed",
        {"research_brief": sample_artifact("research_brief")}, pipeline_type="animated-explainer",
    )
    proposal = sample_artifact("proposal_packet")
    proposal["approval"] = {"status": "pending"}
    proposal["production_plan"]["render_runtime"] = "hyperframes"
    write_checkpoint(
        project.parent, project.name, "proposal", "awaiting_human", {"proposal_packet": proposal},
        pipeline_type="animated-explainer",
    )
    studio.save_document(project, "proposal", {
        "content": studio._artifact_markdown("proposal_packet", proposal),
        "title": "Proposal", "kind": "proposal", "artifact": proposal,
    })
    checkpoint = studio._load_checkpoint_file(project, "proposal")
    monkeypatch.setattr(state_mod, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(server_mod, "_PROJECTS_ROOT_STR", str(tmp_path.resolve()))
    async def no_watch():
        return None
    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    notified = []
    monkeypatch.setattr(continuation, "notify_approval_committed", lambda *args: notified.append(args))
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as client:
        response = client.post(
            "/api/studio/film/stages/proposal/decision",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
            json={"action": "approve", "review_fingerprint": studio.checkpoint_fingerprint(checkpoint, project)},
        )
        assert response.status_code == 200, response.text
    assert notified == []
