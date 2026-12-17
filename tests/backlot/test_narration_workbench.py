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


def test_unapproved_script_cannot_be_prepared(tmp_path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "script.json").write_text("{}", encoding="utf-8")
    (tmp_path / "checkpoint_script.json").write_text(json.dumps({
        "stage": "script", "status": "awaiting_human", "human_approved": False,
        "artifacts": {},
    }), encoding="utf-8")
    with pytest.raises(studio.StudioError, match="must pass its approval gate"):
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
        "confirmed": True, "voice_id": "clone_123", "voice_name": "Aria", "line_ids": ["s1-l1-si", "s2-l1-si"],
        "narration_digest": digest,
    })
    entries = (studio.studio_root(tmp_path) / "narration_voice_consents.jsonl").read_text(encoding="utf-8").splitlines()
    consent = json.loads(entries[0])
    assert consent["decision_id"] == decision_id
    assert consent["voice_name"] == "Aria"
    assert consent["voice_id"] == "clone_123"
    assert consent["line_ids"] == ["s1-l1-si", "s2-l1-si"]
    assert consent["narration_digest"] == digest


def test_voice_batch_consent_requires_ai33_clone_id(tmp_path):
    with pytest.raises(studio.StudioError, match="AI33 clone voice id"):
        studio.record_voice_batch_consent(tmp_path, {
            "confirmed": True, "voice_id": "not-a-clone", "voice_name": "Aria",
            "line_ids": ["s1-l1-si"], "narration_digest": "a" * 64,
        })


def test_narration_gate_requires_selected_ai33_take_with_word_transcript(tmp_path):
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
    with pytest.raises(studio.StudioError, match="selected AI33 take"):
        studio._validate_narration_readiness(stage_dir, checkpoint)

    payload = b"test audio bytes"
    saved = studio.save_take(stage_dir, "s1-l001-en", payload, "audio/wav", 1.0,
                             "AI33 · Narrator", "si", "synthetic", {
                                 "provider": "ai33", "voice_id": "clone_1",
                                 "narration_digest": studio._narration_artifact_state(stage_dir)["digest"],
                             })
    studio.save_take_transcript(stage_dir, "s1-l001-en", saved["take"]["take_id"], {
        "language": "si", "duration_seconds": 1.0,
        "segments": [{"start": 0, "end": 1, "text": "හෙලෝ", "words": [{"word": "හෙලෝ", "start": 0, "end": 1}]}],
    })
    studio.select_take(stage_dir, "s1-l001-en", saved["take"]["take_id"])
    # Finding 7: automatic transcription alone is not enough — the transcript
    # must be explicitly reviewed before narration readiness passes.
    with pytest.raises(studio.StudioError, match="reviewed transcript evidence"):
        studio._validate_narration_readiness(stage_dir, checkpoint)
    studio.review_take_transcript(stage_dir, "s1-l001-en", saved["take"]["take_id"], reviewed=True)
    studio._validate_narration_readiness(stage_dir, checkpoint)
