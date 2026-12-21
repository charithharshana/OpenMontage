"""Local narration preparation keeps transcript evidence beside its take."""

import json

import pytest

from backlot import studio


def test_transcript_evidence_is_saved_on_take_and_does_not_edit_narration(tmp_path):
    take = studio.save_take(
        tmp_path, "s01-l001-en", b"audio-bytes", "audio/webm", 1.2, "browser recording"
    )["take"]

    result = studio.save_take_transcript(
        tmp_path,
        "s01-l001-en",
        take["take_id"],
        {
            "language": "en",
            "duration_seconds": 1.2,
            "segments": [{
                "start": 0,
                "end": 1.1,
                "text": "Light becomes electricity.",
                "words": [
                    {"word": "Light", "start": 0, "end": 0.25},
                    {"word": "becomes", "start": 0.26, "end": 0.6},
                    {"word": "electricity.", "start": 0.61, "end": 1.1},
                ],
            }],
        },
    )

    saved = result["takes"][0]
    assert saved["take_id"] == take["take_id"]
    assert saved["transcript"]["reviewed"] is False
    assert saved["transcript"]["segments"][0]["words"][1]["word"] == "becomes"
    index = json.loads((tmp_path / "narration_takes" / "s01-l001-en" / "index.json").read_text())
    assert index["selected_take_id"] == take["take_id"]
    assert "source_text" not in index


@pytest.mark.parametrize(
    "segments",
    [
        [{"start": 2, "end": 1, "text": "bad", "words": []}],
        [{"start": 0, "end": 1, "text": "bad", "words": [{"word": "x", "start": 2, "end": 1}]}],
    ],
)
def test_transcript_rejects_invalid_timing(tmp_path, segments):
    take = studio.save_take(tmp_path, "line-1", b"audio", "audio/wav", 1, "capture")["take"]
    with pytest.raises(studio.StudioError, match="timing is invalid"):
        studio.save_take_transcript(
            tmp_path, "line-1", take["take_id"], {"segments": segments}
        )


def test_transcript_error_preserves_audio_and_successful_retry_clears_it(tmp_path):
    take = studio.save_take(
        tmp_path, "line-1", b"audio", "audio/wav", 1, "AI33", "en", "synthetic",
        {"provider": "ai33"},
    )["take"]
    studio.select_take(tmp_path, "line-1", take["take_id"])

    failed = studio.save_take_transcript_error(
        tmp_path, "line-1", take["take_id"], "OSError: torch runtime unavailable"
    )
    saved = failed["takes"][0]
    assert saved["selected"] is True
    assert saved["media_path"]
    assert saved["transcript"] is None
    assert saved["transcript_error"] == "OSError: torch runtime unavailable"
    assert saved["needs_transcript_review"] is True
    assert (tmp_path / saved["media_path"]).is_file()

    retried = studio.save_take_transcript(tmp_path, "line-1", take["take_id"], {
        "language": "en", "duration_seconds": 1,
        "segments": [{"start": 0, "end": 1, "text": "Hello", "words": [
            {"word": "Hello", "start": 0, "end": 1},
        ]}],
    })
    assert retried["takes"][0]["transcript_error"] is None
    assert retried["takes"][0]["needs_transcript_review"] is True


def test_approved_script_can_be_prepared_before_narration_stage(tmp_path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    script = {
        "version": "1.0",
        "title": "Solar panels",
        "total_duration_seconds": 8,
        "sections": [{
            "id": "section-1", "text": "Sunlight reaches the panel.",
            "start_seconds": 0, "end_seconds": 8,
        }],
    }
    (artifacts / "script.json").write_text(json.dumps(script), encoding="utf-8")
    (tmp_path / "checkpoint_script.json").write_text(json.dumps({
        "stage": "script", "status": "completed", "human_approved": True,
        "artifacts": {"script": script},
    }), encoding="utf-8")
    narration = studio.prepare_narration_from_script(tmp_path)

    assert narration["found"] is True
    assert narration["editable"] is True
    assert narration["lines"][0]["script_section_id"] == "section-1"
    assert narration["lines"][0]["source_text"] == "Sunlight reaches the panel."
    assert narration["lines"][0]["line_id"] == "section-1-l001"
    assert narration["lines"][0]["scene_id"] == "section-1"


def test_written_script_can_be_prepared_before_acceptance(tmp_path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    script = {
        "version": "1.0", "title": "Solar panels", "total_duration_seconds": 8,
        "sections": [{"id": "section-1", "text": "Sunlight reaches the panel."}],
    }
    (artifacts / "script.json").write_text(json.dumps(script), encoding="utf-8")
    checkpoint_path = tmp_path / "checkpoint_script.json"
    checkpoint_path.write_text(json.dumps({
        "stage": "script", "status": "awaiting_human", "human_approved": False,
        "pipeline_type": "openmontage-studio", "artifacts": {"script": script},
    }), encoding="utf-8")
    checkpoint_before = checkpoint_path.read_bytes()

    narration = studio.prepare_narration_from_script(tmp_path)

    assert narration["found"] is True
    assert narration["editable"] is True
    assert narration["lines"][0]["source_text"] == "Sunlight reaches the panel."
    artifact = json.loads((artifacts / "narration_lines.json").read_text(encoding="utf-8"))
    assert artifact["metadata"]["prepared_before_script_acceptance"] is True
    assert checkpoint_path.read_bytes() == checkpoint_before
    assert studio.approval_is_current(tmp_path, "script") is False


def test_missing_written_script_cannot_be_prepared(tmp_path):
    (tmp_path / "checkpoint_script.json").write_text(json.dumps({
        "stage": "script", "status": "awaiting_human", "human_approved": False,
        "artifacts": {},
    }), encoding="utf-8")
    with pytest.raises(studio.StudioError, match="written script artifact is unavailable"):
        studio.prepare_narration_from_script(tmp_path)


def test_approved_script_can_be_prepared_before_scene_plan(tmp_path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    script = {"version": "1.0", "title": "Test", "total_duration_seconds": 2,
              "sections": [{"id": "s1", "text": "Hello there. How are you?", "start_seconds": 0, "end_seconds": 2}]}
    (artifacts / "script.json").write_text(json.dumps(script), encoding="utf-8")
    (tmp_path / "checkpoint_script.json").write_text(json.dumps({
        "stage": "script", "status": "completed", "human_approved": True,
        "artifacts": {"script": script},
    }), encoding="utf-8")
    narration = studio.prepare_narration_from_script(tmp_path)
    assert narration["lines"][0]["scene_id"] == "s1"
    assert len(narration["lines"]) == 2
    assert narration["lines"][0]["source_text"] == "Hello there."
    assert narration["lines"][0]["line_id"] != narration["lines"][1]["line_id"]


def test_synthetic_take_keeps_recording_selected_and_records_provenance(tmp_path):
    recorded = studio.save_take(tmp_path, "line-1", b"mic", "audio/wav", 1, "recording")["take"]
    audition = studio.save_take(
        tmp_path, "line-1", b"tts", "audio/wav", 1, "synthetic voice audition · Aria",
        "si", "synthetic", {"source_tool": "tts_selector", "provider": "ai33", "voice_id": "clone_1", "decision_id": "consent-1"},
    )["take"]
    listing = studio.list_line_takes(tmp_path, "line-1")
    assert listing["selected_take_id"] == recorded["take_id"]
    assert next(take for take in listing["takes"] if take["take_id"] == audition["take_id"])["provenance"]["decision_id"] == "consent-1"


def test_voice_batch_consent_records_exact_digest_voice_and_lines(tmp_path):
    digest = "a" * 64
    decision_id = studio.record_voice_batch_consent(tmp_path, {
        "voice_id": "clone_123", "voice_name": "Aria", "line_ids": ["s1-l1-si", "s2-l1-si"],
        "narration_digest": digest,
    })
    entries = (studio.studio_root(tmp_path) / "narration_voice_consents.jsonl").read_text(encoding="utf-8").splitlines()
    consent = json.loads(entries[0])
    assert consent["decision_id"] == decision_id
    assert consent["voice_name"] == "Aria"
    assert consent["voice_id"] == "clone_123"
    assert consent["line_ids"] == ["s1-l1-si", "s2-l1-si"]
    assert consent["narration_digest"] == digest
    assert consent["authorization_policy"] == "openmotion-paid-ai33-a6-2026-12-20"
    assert consent["cost_status"] == "not_required_under_standing_policy"
    assert "confirmed" not in consent


def test_voice_batch_consent_requires_ai33_clone_id(tmp_path):
    with pytest.raises(studio.StudioError, match="AI33 clone voice id"):
        studio.record_voice_batch_consent(tmp_path, {
            "voice_id": "not-a-clone", "voice_name": "Aria",
            "line_ids": ["s1-l1-si"], "narration_digest": "a" * 64,
        })


def test_legacy_voice_name_is_stale_and_exact_voice_save_is_canonical(tmp_path):
    artifact = {"version": "1.0", "source_language": "en", "lines": [{"line_id": "s01-l001", "scene_id": "s01", "source_text": "Hello."}]}
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "narration_lines.json").write_text(json.dumps(artifact), encoding="utf-8")
    legacy = {"version": "1.0", "project_id": tmp_path.name, "decisions": [{
        "decision_id": "d-007", "stage": "proposal", "category": "voice_selection", "subject": "Later production narration provider and delivery",
        "options_considered": [{"option_id": "ai33_batter_one", "label": "AI33 clone named Batter One", "score": 1, "reason": "Legacy"}],
        "selected": "ai33_batter_one", "reason": "Legacy", "user_approved": False,
    }]}
    for path in (tmp_path / "decision_log.json", tmp_path / "artifacts" / "decision_log.json"):
        path.write_text(json.dumps(legacy), encoding="utf-8")
    current = studio.get_narration(tmp_path)
    assert current["voice_selection"]["stale"] is True
    assert current["voice_selection"]["voice_name"] == "Batter One"
    assert current["voice_selection"]["voice_id"] == ""
    digest = current["artifact_digest"]
    saved = studio.save_narration_voice(tmp_path, {"expected_digest": digest, "voice_id": "clone_456", "voice_name": "Aaron Ralby"})
    assert saved["voice_selection"]["stale"] is False
    assert saved["voice_selection"]["voice_id"] == "clone_456"
    canonical = json.loads((tmp_path / "artifacts" / "narration_lines.json").read_text(encoding="utf-8"))
    assert canonical["metadata"]["voice_selection"]["voice_name"] == "Aaron Ralby"
    for path in (tmp_path / "decision_log.json", tmp_path / "artifacts" / "decision_log.json"):
        decisions = json.loads(path.read_text(encoding="utf-8"))["decisions"]
        assert decisions[-1]["selected"] == "clone_456"
        assert decisions[-1]["subject"] == legacy["decisions"][0]["subject"]


def test_reviewed_a6_translation_preserves_generated_and_edited_lineage(tmp_path):
    (tmp_path / "artifacts").mkdir()
    generated = "A6 draft"
    edited = "Human reviewed production text"
    artifact = {"version": "1.0", "source_language": "en", "lines": [{"line_id": "s01-l001", "scene_id": "s01", "source_text": "Hello."}]}
    (tmp_path / "artifacts" / "narration_lines.json").write_text(json.dumps(artifact), encoding="utf-8")
    digest = studio.get_narration(tmp_path)["artifact_digest"]
    result = studio.save_narration_translations(tmp_path, {
        "expected_digest": digest, "target_language": "si",
        "lines": [{"line_id": "s01-l001", "translated_text": edited}],
        "translation_provenance": {"provider": "a6", "model": "a6-test", "source_digest": digest, "target_language": "si", "lines": {
            "s01-l001": {"generated_text": generated, "generated_text_sha256": studio._sha256(generated.encode("utf-8")), "edited_in_backlot": True},
        }},
    })
    saved = json.loads((tmp_path / "artifacts" / "narration_lines.json").read_text(encoding="utf-8"))
    lineage = saved["metadata"]["production_translation"]["lines"]["s01-l001"]
    assert lineage["generated_text"] == generated and lineage["edited_in_backlot"] is True
    assert saved["metadata"]["production_translation"]["model"] == "a6-test"
    assert result["translation_provenance"]["model"] == "a6-test"
    assert result["lines"][0]["translated_text"] == edited


def test_a6_translation_provenance_requires_the_selected_model(tmp_path):
    (tmp_path / "artifacts").mkdir()
    artifact = {"version": "1.0", "source_language": "en", "lines": [{"line_id": "s01-l001", "scene_id": "s01", "source_text": "Hello."}]}
    (tmp_path / "artifacts" / "narration_lines.json").write_text(json.dumps(artifact), encoding="utf-8")
    digest = studio.get_narration(tmp_path)["artifact_digest"]
    generated = "A6 draft"
    payload = {
        "expected_digest": digest, "target_language": "si",
        "lines": [{"line_id": "s01-l001", "translated_text": generated}],
        "translation_provenance": {"provider": "a6", "model": "", "source_digest": digest, "target_language": "si", "lines": {
            "s01-l001": {"generated_text": generated, "generated_text_sha256": studio._sha256(generated.encode("utf-8")), "edited_in_backlot": False},
        }},
    }
    with pytest.raises(studio.StudioError, match="model"):
        studio.save_narration_translations(tmp_path, payload)


def test_narration_remains_editable_after_legacy_approval_checkpoint(tmp_path):
    artifact = {"version": "1.0", "source_language": "en", "lines": [{"line_id": "s01-l001", "scene_id": "s01", "source_text": "Hello."}]}
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "narration_lines.json").write_text(json.dumps(artifact), encoding="utf-8")

    unlocked = studio.get_narration(tmp_path)
    assert unlocked["editable"] is True
    assert unlocked["target_language"] == ""
    assert unlocked["default_target_language"] == "si"
    assert "target_language" not in artifact
    assert "setup_locked" not in unlocked
    assert unlocked["revision_document"] is None

    studio.save_document(tmp_path, "narration_lines", {
        "content": studio._artifact_markdown("narration_lines", artifact),
        "title": "Narration", "kind": "narration_lines", "artifact": artifact,
    })
    checkpoint = {
        "stage": "narration_lines", "status": "completed", "human_approved": True,
        "pipeline_type": "openmontage-studio", "human_approval_required": True,
        "timestamp": "2026-01-01T00:00:00Z", "artifacts": {"narration_lines": artifact},
        "metadata": {},
    }
    (tmp_path / "checkpoint_narration_lines.json").write_text(json.dumps(checkpoint), encoding="utf-8")

    current = studio.get_narration(tmp_path)
    assert current["editable"] is True
    assert "setup_locked" not in current
    assert current["revision_document"] == {"doc_id": "narration_lines", "latest_version": 1}
    updated = studio.save_narration_voice(tmp_path, {
        "expected_digest": current["artifact_digest"],
        "voice_id": "clone_123", "voice_name": "Narrator",
    })
    assert updated["voice_selection"]["voice_id"] == "clone_123"
    checkpoint = json.loads((tmp_path / "checkpoint_narration_lines.json").read_text(encoding="utf-8"))
    assert checkpoint["human_approval_required"] is False
    assert checkpoint["status"] == "in_progress"
    assert checkpoint["metadata"]["stale"] is True
    assert "narration_checkpoint_via" not in checkpoint["metadata"]


def test_generation_plan_does_not_require_confirmation_and_rejects_tampering(tmp_path):
    artifact = {"version": "1.0", "source_language": "en", "lines": [
        {"line_id": "s01-l001", "scene_id": "s01", "source_text": "Exact first line."},
        {"line_id": "s01-l002", "scene_id": "s01", "source_text": "Exact second line."},
    ]}
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "narration_lines.json").write_text(json.dumps(artifact), encoding="utf-8")
    digest = studio.get_narration(tmp_path)["artifact_digest"]
    digest = studio.save_narration_voice(tmp_path, {"expected_digest": digest, "voice_id": "clone_123", "voice_name": "Narrator"})["artifact_digest"]
    request = {"consent_scope": "batch", "voice_id": "clone_123", "voice_name": "Narrator", "line_ids": ["s01-l001", "s01-l002"], "expected_digest": digest, "generation_language": "source", "settings": {"speed": 1.0}, "output_locations": {"takes_root": "narration_takes", "format": "mp3"}, "confirmed": False}
    plan = studio.create_voice_consent_plan(tmp_path, request)
    assert plan["authorization_policy"] == "openmotion-paid-ai33-a6-2026-12-20"
    tampered = dict(request, **plan)
    tampered["lines"] = [dict(plan["lines"][0], output_path="narration_takes/other/output.mp3")]
    with pytest.raises(studio.StudioError, match="does not match the validated plan"):
        studio.validate_voice_consent_plan(tmp_path, tampered)
    consumed = studio.consume_voice_consent_plan(tmp_path, dict(request, **plan))
    assert consumed["lines"] == plan["lines"]


def test_voice_consent_plan_is_exact_and_single_use(tmp_path):
    artifact = {"version": "1.0", "source_language": "en", "lines": [
        {"line_id": "s01-l001", "scene_id": "s01", "source_text": "Exact first line."},
        {"line_id": "s01-l002", "scene_id": "s01", "source_text": "Exact second line."},
    ]}
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "narration_lines.json").write_text(json.dumps(artifact), encoding="utf-8")
    digest = studio.get_narration(tmp_path)["artifact_digest"]
    digest = studio.save_narration_voice(tmp_path, {"expected_digest": digest, "voice_id": "clone_123", "voice_name": "Narrator"})["artifact_digest"]
    request = {"consent_scope": "batch", "voice_id": "clone_123", "voice_name": "Narrator", "line_ids": ["s01-l001", "s01-l002"], "expected_digest": digest, "generation_language": "source", "settings": {"speed": 1.0}, "output_locations": {"takes_root": "narration_takes", "format": "mp3"}}
    plan = studio.create_voice_consent_plan(tmp_path, request)
    assert [line["text"] for line in plan["lines"]] == ["Exact first line.", "Exact second line."]
    assert len({line["take_id"] for line in plan["lines"]}) == 2
    assert all(line["output_path"].endswith(".mp3") for line in plan["lines"])
    assert plan["consent_scope"] == "batch"
    consumed = studio.consume_voice_consent_plan(tmp_path, dict(request, **plan))
    assert consumed["lines"] == plan["lines"]
    with pytest.raises(studio.StudioError, match="unknown, expired, or already used"):
        studio.consume_voice_consent_plan(tmp_path, dict(request, **plan))


def test_studio_narration_is_ungated_but_take_evidence_remains_validatable(tmp_path):
    artifact = {"version": "1.0", "source_language": "en", "target_language": "si", "lines": [
        {"line_id": "s1-l001-en", "scene_id": "s1", "source_text": "Hello.", "translated_text": "හෙලෝ."},
    ]}
    stage_dir = tmp_path / "projects" / "film"
    stage_dir.mkdir(parents=True)
    artifacts_dir = stage_dir / "artifacts"
    artifacts_dir.mkdir()
    (artifacts_dir / "narration_lines.json").write_text(json.dumps(artifact), encoding="utf-8")
    checkpoint = {
        "status": "awaiting_human", "pipeline_type": "openmontage-studio",
        "artifacts": {"narration_lines": artifact}, "review": {},
        "metadata": {},
    }
    (stage_dir / "checkpoint_narration_lines.json").write_text(json.dumps(checkpoint), encoding="utf-8")
    from backlot.studio import _manifest_stage_gated
    assert _manifest_stage_gated("openmontage-studio", "narration_lines") is False
    assert checkpoint["pipeline_type"] == "openmontage-studio"

    payload = b"test audio bytes"
    saved = studio.save_take(stage_dir, "s1-l001-en", payload, "audio/wav", 1.0,
                             "AI33 · Narrator", "si", "synthetic", {
                                 "provider": "ai33", "voice_id": "clone_1",
                                 "narration_digest": studio._narration_artifact_state(stage_dir)["digest"],
                             })
    digest = studio.get_narration(stage_dir)["artifact_digest"]
    studio.save_take_transcript(stage_dir, "s1-l001-en", saved["take"]["take_id"], {
        "language": "si", "duration_seconds": 1.0,
        "segments": [{"start": 0, "end": 1, "text": "හෙලෝ", "words": [{"word": "හෙලෝ", "start": 0, "end": 1}]}],
    }, expected_digest=digest)
    studio.select_take(stage_dir, "s1-l001-en", saved["take"]["take_id"], expected_digest=studio.get_narration(stage_dir)["artifact_digest"])
    # Studio leaves playback/transcript review in Narration without a workflow gate.
    assert _manifest_stage_gated("openmontage-studio", "narration_lines") is False
    # The validator remains available to a manifest-gated Narration pipeline.
    with pytest.raises(studio.StudioError, match="reviewed transcript evidence"):
        studio._validate_narration_readiness(stage_dir, checkpoint)
    studio.review_take_transcript(stage_dir, "s1-l001-en", saved["take"]["take_id"], reviewed=True, expected_digest=studio.get_narration(stage_dir)["artifact_digest"])
    studio._validate_narration_readiness(stage_dir, checkpoint)


def test_narration_readiness_validation_still_rejects_missing_selected_take(tmp_path):
    artifact = {"version": "1.0", "source_language": "en", "lines": [{
        "line_id": "s1-l001", "scene_id": "s1", "source_text": "Hello.",
    }]}
    (tmp_path / "artifacts").mkdir()
    (tmp_path / "artifacts" / "narration_lines.json").write_text(json.dumps(artifact), encoding="utf-8")
    checkpoint = {"artifacts": {"narration_lines": artifact}}
    with pytest.raises(studio.StudioError, match="selected recorded or AI33 take"):
        studio._validate_narration_readiness(tmp_path, checkpoint)
