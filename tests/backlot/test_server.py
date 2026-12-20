"""Server/API tests for Backlot.

These cover the deterministic eval surface in internal/evals/BACKLOT_EVAL_PLAN.md:
API shape, path safety, media/thumb serving, range requests, and loose
performance budgets.
"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from backlot import server as server_mod
from backlot import state as state_mod
from backlot import local_guard


@pytest.fixture
def projects_root(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    root.mkdir()
    monkeypatch.setattr(state_mod, "PROJECTS_DIR", root)
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", root)
    monkeypatch.setattr(server_mod, "_summary_cache", {})
    monkeypatch.setattr(server_mod, "_PROJECTS_ROOT_STR", __import__("os").path.normcase(str(root.resolve())))
    monkeypatch.setattr(server_mod, "THUMB_CACHE_DIR", tmp_path / "thumbs")
    return root


@pytest.fixture
def client(projects_root, monkeypatch):
    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as c:
        yield c


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _make_project(root: Path, project_id: str = "film") -> Path:
    project = root / project_id
    (project / "artifacts").mkdir(parents=True)
    (project / "assets" / "images").mkdir(parents=True)
    (project / "assets" / "video").mkdir(parents=True)
    (project / "renders").mkdir(parents=True)
    _write_json(
        project / "project.json",
        {
            "project_id": project_id,
            "title": "Film",
            "pipeline_type": "cinematic",
            "created_at": "2026-07-02T00:00:00Z",
        },
    )
    _write_json(
        project / "checkpoint_script.json",
        {
            "version": "1.0",
            "project_id": project_id,
            "pipeline_type": "cinematic",
            "stage": "script",
            "status": "awaiting_human",
            "timestamp": "2026-07-02T00:01:00Z",
            "artifacts": {},
        },
    )
    return project


def _write_png(path: Path, color: tuple[int, int, int] = (200, 40, 80)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (24, 16), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    path.write_bytes(buf.getvalue())


class TestBacklotServerApi:
    def test_health(self, client):
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json() == {"ok": True, "app": "backlot"}

    def test_script_reading_translation_is_ephemeral_and_preserves_all_workflow_state(self, client, projects_root, monkeypatch):
        from tools.base_tool import ToolResult
        from tools.text.a6_llm import A6LLM
        from backlot import studio

        project = _make_project(projects_root, "film")
        script = {
            "version": "1.0", "title": "Solar", "total_duration_seconds": 8,
            "sections": [{
                "id": "s01", "text": "Light becomes electricity.",
                "start_seconds": 0, "end_seconds": 8, "source_ref": "dp_example",
            }],
        }
        narration = {
            "version": "1.0", "source_language": "en",
            "lines": [{"line_id": "s01-l001", "scene_id": "s01", "source_text": "Light becomes electricity."}],
        }
        _write_json(project / "artifacts" / "script.json", script)
        _write_json(project / "artifacts" / "narration_lines.json", narration)
        _write_json(project / "checkpoint_narration_lines.json", {
            "stage": "narration_lines", "status": "awaiting_human",
            "pipeline_type": "openmontage-studio", "artifacts": {"narration_lines": narration},
        })
        studio.save_document(project, "script", {
            "content": studio._artifact_markdown("script", script),
            "title": "Script", "kind": "script", "artifact": script,
        })
        document = studio.get_document(project, "script")
        digest = document["canonical_artifact"]["sha256"]
        before = {path.relative_to(project): path.read_bytes() for path in project.rglob("*") if path.is_file()}
        calls = []

        def fake_execute(self, payload):
            calls.append(payload)
            return ToolResult(success=True, data={
                "text": json.dumps({"translations": [{"section_id": "s01", "translated_text": "Reading aid only."}]}),
                "model": "test-model", "usage": {"total_tokens": 12},
            })

        monkeypatch.setattr(A6LLM, "execute", fake_execute)
        response = client.post(
            "/api/studio/film/documents/script/translate",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
            json={"expected_artifact_digest": digest, "target_language": "si"},
        )

        assert response.status_code == 200, response.text
        result = response.json()
        assert result["ephemeral"] is True
        assert result["persistence"] == "page-session-only"
        assert result["sections"] == [{"section_id": "s01", "translated_text": "Reading aid only."}]
        assert result["model"] == "test-model"
        assert len(calls) == 1
        assert "output_path" not in calls[0]
        prompt = json.loads(calls[0]["prompt"])
        assert prompt == {"target_language": "si", "sections": [{"section_id": "s01", "text": "Light becomes electricity."}]}
        assert "narration" not in calls[0]["system_prompt"].lower().replace("narration selection", "")
        after = {path.relative_to(project): path.read_bytes() for path in project.rglob("*") if path.is_file()}
        assert after == before
        assert json.loads((project / "artifacts" / "script.json").read_text(encoding="utf-8")) == script
        assert json.loads((project / "artifacts" / "narration_lines.json").read_text(encoding="utf-8")) == narration
        assert studio.get_document(project, "script")["version"] == document["version"]

    def test_script_reading_translation_refuses_stale_digest_without_calling_provider(self, client, projects_root, monkeypatch):
        from tools.text.a6_llm import A6LLM
        from backlot import studio

        project = _make_project(projects_root, "film")
        script = {
            "version": "1.0", "title": "Solar", "total_duration_seconds": 8,
            "sections": [{"id": "s01", "text": "Hello.", "start_seconds": 0, "end_seconds": 8}],
        }
        _write_json(project / "artifacts" / "script.json", script)
        studio.save_document(project, "script", {
            "content": studio._artifact_markdown("script", script),
            "title": "Script", "kind": "script", "artifact": script,
        })
        monkeypatch.setattr(A6LLM, "execute", lambda self, payload: pytest.fail("provider must not run for stale digest"))
        response = client.post(
            "/api/studio/film/documents/script/translate",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
            json={"expected_artifact_digest": "0" * 64, "target_language": "si"},
        )
        assert response.status_code == 409

    def test_narration_translation_requires_explicit_paid_consent(self, client, projects_root, monkeypatch):
        from tools.text.a6_llm import A6LLM

        _make_project(projects_root, "film")
        monkeypatch.setattr(A6LLM, "execute", lambda self, payload: pytest.fail("A6 must not run without exact paid consent"))
        response = client.post(
            "/api/studio/film/narration/translate",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
            json={"expected_digest": "0" * 64, "target_language": "si"},
        )
        assert response.status_code == 422
        assert "consent" in response.json()["detail"]

    def test_narration_translation_model_catalog_is_live_and_read_only(self, client, projects_root, monkeypatch):
        from tools.text.a6_llm import A6LLM

        project = _make_project(projects_root, "film")
        before = {path.relative_to(project): path.read_bytes() for path in project.rglob("*") if path.is_file()}
        catalog_calls = []

        def fake_catalog(self, *, translation_only=False):
            catalog_calls.append(translation_only)
            return [{"id": "gemini-3.8-flash", "name": "Gemini 3.8 Flash"}]

        monkeypatch.setattr(A6LLM, "list_models", fake_catalog)
        response = client.get("/api/studio/film/narration/translation-models?refresh=true", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN})
        assert response.status_code == 200, response.text
        assert response.json() == {
            "provider": "a6", "available": True,
            "models": [{"id": "gemini-3.8-flash", "name": "Gemini 3.8 Flash"}],
            "default_model": "gemini-3.8-flash", "default_language": "si",
            "default_language_name": "Sinhala", "refreshed": True,
        }
        assert catalog_calls == [True]
        after = {path.relative_to(project): path.read_bytes() for path in project.rglob("*") if path.is_file()}
        assert after == before

    def test_narration_translation_model_catalog_reports_missing_configuration(self, client, projects_root, monkeypatch):
        from tools.text.a6_llm import A6LLM, TOKEN_ENV

        _make_project(projects_root, "film")
        monkeypatch.delenv(TOKEN_ENV, raising=False)
        monkeypatch.setattr(A6LLM, "list_models", lambda self, **kwargs: pytest.fail("catalog request must not run without A6_API"))

        response = client.get(
            "/api/studio/film/narration/translation-models",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
        )

        assert response.status_code == 503
        detail = response.json()["detail"]
        assert TOKEN_ENV in detail
        assert ".env" in detail
        assert "restart Backlot" in detail

    def test_narration_translation_returns_unsaved_editable_draft(self, client, projects_root, monkeypatch):
        from tools.base_tool import ToolResult
        from tools.text.a6_llm import A6LLM

        project = _make_project(projects_root, "film")
        narration = {"version": "1.0", "source_language": "en", "lines": [
            {"line_id": "s01-l001", "scene_id": "s01", "source_text": "Hello world."},
        ]}
        _write_json(project / "artifacts" / "narration_lines.json", narration)
        before = (project / "artifacts" / "narration_lines.json").read_bytes()
        digest = client.get("/api/studio/film/narration", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}).json()["artifact_digest"]
        calls = []

        def fake_translate(self, payload):
            calls.append(payload)
            return ToolResult(success=True, data={"text": json.dumps({"translations": [{"line_id": "s01-l001", "translated_text": "ආයුබෝවන්"}]}), "model": "a6-test"})

        monkeypatch.setattr(A6LLM, "list_models", lambda self, *, translation_only=False: [{"id": "a6-test", "name": "A6 Test"}])
        monkeypatch.setattr(A6LLM, "execute", fake_translate)
        response = client.post("/api/studio/film/narration/translate", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}, json={
            "expected_digest": digest, "target_language": "si", "model": "a6-test", "line_ids": ["s01-l001"],
            "paid_translation_consent": {"confirmed": True, "provider": "a6", "operation": "narration_translation", "cost_acknowledged": True, "expected_digest": digest, "target_language": "si", "model": "a6-test"},
        })
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["saved"] is False and result["review_required"] is True
        assert result["lines"][0]["translated_text"] == "ආයුබෝවන්"
        assert result["model"] == "a6-test"
        assert len(calls) == 1
        assert calls[0]["model"] == "a6-test"
        assert (project / "artifacts" / "narration_lines.json").read_bytes() == before

    def test_narration_translation_accepts_display_language_name_as_canonical_tag(self, client, projects_root, monkeypatch):
        from tools.base_tool import ToolResult
        from tools.text.a6_llm import A6LLM

        project = _make_project(projects_root, "film")
        narration = {"version": "1.0", "source_language": "en", "lines": [
            {"line_id": "s01-l001", "scene_id": "s01", "source_text": "Hello world."},
        ]}
        _write_json(project / "artifacts" / "narration_lines.json", narration)
        digest = client.get("/api/studio/film/narration", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}).json()["artifact_digest"]
        calls = []

        def fake_translate(self, payload):
            calls.append(payload)
            return ToolResult(success=True, data={"text": json.dumps({"translations": [{"line_id": "s01-l001", "translated_text": "ආයුබෝවන්"}]}), "model": "a6-test"})

        monkeypatch.setattr(A6LLM, "list_models", lambda self, *, translation_only=False: [{"id": "a6-test", "name": "A6 Test"}])
        monkeypatch.setattr(A6LLM, "execute", fake_translate)
        response = client.post("/api/studio/film/narration/translate", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}, json={
            "expected_digest": digest, "target_language": "Sinhala", "model": "a6-test", "line_ids": ["s01-l001"],
            "paid_translation_consent": {"confirmed": True, "provider": "a6", "operation": "narration_translation", "cost_acknowledged": True, "expected_digest": digest, "target_language": "si", "model": "a6-test"},
        })

        assert response.status_code == 200, response.text
        assert response.json()["target_language"] == "si"
        assert json.loads(calls[0]["prompt"])["target_language"] == "si"

    def test_narration_translation_rejects_model_mismatch_before_paid_post(self, client, projects_root, monkeypatch):
        from tools.text.a6_llm import A6LLM

        project = _make_project(projects_root, "film")
        narration = {"version": "1.0", "source_language": "en", "lines": [
            {"line_id": "s01-l001", "scene_id": "s01", "source_text": "Hello world."},
        ]}
        _write_json(project / "artifacts" / "narration_lines.json", narration)
        digest = client.get("/api/studio/film/narration", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}).json()["artifact_digest"]
        monkeypatch.setattr(A6LLM, "list_models", lambda self, *, translation_only=False: [{"id": "live-model", "name": "Live Model"}])
        monkeypatch.setattr(A6LLM, "execute", lambda self, payload: pytest.fail("paid POST must not run for an unconsented or uncatalogued model"))
        base = {
            "expected_digest": digest, "target_language": "si", "model": "other-model", "line_ids": ["s01-l001"],
            "paid_translation_consent": {"confirmed": True, "provider": "a6", "operation": "narration_translation", "cost_acknowledged": True, "expected_digest": digest, "target_language": "si", "model": "other-model"},
        }
        mismatch = client.post("/api/studio/film/narration/translate", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}, json={
            **base, "paid_translation_consent": {**base["paid_translation_consent"], "model": "live-model"},
        })
        assert mismatch.status_code == 409
        uncatalogued = client.post("/api/studio/film/narration/translate", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}, json=base)
        assert uncatalogued.status_code == 422
        assert "live A6 chat catalog" in uncatalogued.json()["detail"]

    def test_local_transcription_attaches_word_timing_to_the_take(self, client, projects_root, monkeypatch):
        from tools.base_tool import ToolResult
        from tools.analysis.transcriber import Transcriber
        from backlot import studio

        project = _make_project(projects_root, "film")
        (project / "artifacts" / "narration_lines.json").write_text(json.dumps({
            "version": "1.0", "source_language": "en",
            "lines": [{"line_id": "s01-l001-en", "scene_id": "s01", "source_text": "Hello there."}],
        }), encoding="utf-8")
        take = studio.save_take(project, "s01-l001-en", b"local audio", "audio/wav", 1.0, "recording")["take"]
        monkeypatch.setattr(Transcriber, "execute", lambda self, payload: ToolResult(success=True, data={
            "language": "en", "duration_seconds": 1.0,
            "segments": [{"start": 0, "end": 1, "text": "Hello there.", "words": [
                {"word": "Hello", "start": 0, "end": .4}, {"word": "there.", "start": .41, "end": 1},
            ]}],
        }))
        response = client.post(
            f"/api/studio/film/narration/s01-l001-en/takes/{take['take_id']}/transcribe",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}, json={"language": "en"},
        )
        assert response.status_code == 200, response.text
        saved = response.json()["lines"][0]["takes"][0]["transcript"]
        assert saved["segments"][0]["words"][1]["word"] == "there."
        assert saved["reviewed"] is False

    def test_ai33_batch_requires_exact_generation_plan(self, client, projects_root, monkeypatch):
        project = _make_project(projects_root, "film")
        (project / "artifacts" / "narration_lines.json").write_text(json.dumps({
            "version": "1.0", "source_language": "en",
            "lines": [{"line_id": "s01-l001-en", "scene_id": "s01", "source_text": "Hello."}],
        }), encoding="utf-8")
        response = client.post(
            "/api/studio/film/narration/voice-batch",
            headers={"X-Backlot-Token": local_guard.SESSION_TOKEN},
            json={"voice_name": "Aaron Ralby", "voice_id": "clone_2698781", "line_ids": ["s01-l001-en"], "expected_digest": "0" * 64},
        )
        assert response.status_code == 422

    def test_manual_take_upload_is_disabled_for_ai33_only_narration(self, client, projects_root):
        _make_project(projects_root, "film")
        response = client.post("/api/studio/film/narration/s01-l001-en/takes", headers={
            "X-Backlot-Token": local_guard.SESSION_TOKEN,
            "Content-Type": "audio/wav",
        }, content=b"audio")
        assert response.status_code == 405

    def test_ai33_voice_catalog_is_read_only_and_returns_clone_ids(self, client, projects_root, monkeypatch):
        from tools.audio.ai33_tts import AI33TTS
        from tools.base_tool import ToolResult

        _make_project(projects_root, "film")
        monkeypatch.setattr(AI33TTS, "execute", lambda self, payload: ToolResult(success=True, data={
            "voices": [{"id": "clone_123", "name": "Narrator"}],
        }))
        response = client.get("/api/studio/film/narration/voices", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN})
        assert response.status_code == 200
        assert response.json()["voices"] == [{"id": "clone_123", "name": "Narrator"}]
        assert response.json()["default_voice_id"] == "clone_2698781"

    def test_ai33_voice_batch_requires_catalogued_voice_id(self, client, projects_root, monkeypatch):
        from tools.audio.ai33_tts import AI33TTS
        from tools.base_tool import ToolResult

        project = _make_project(projects_root, "film")
        (project / "artifacts" / "narration_lines.json").write_text(json.dumps({
            "version": "1.0", "source_language": "en",
            "target_language": "si",
            "lines": [{"line_id": "s01-l001-en", "scene_id": "s01", "source_text": "Hello.", "translated_text": "හෙලෝ."}],
        }), encoding="utf-8")
        digest = client.get("/api/studio/film/narration", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}).json()["artifact_digest"]
        monkeypatch.setattr(AI33TTS, "execute", lambda self, payload: ToolResult(success=True, data={
            "voices": [{"id": "clone_123", "name": "Narrator"}],
        }))
        response = client.post("/api/studio/film/narration/voice-batch", headers={
            "X-Backlot-Token": local_guard.SESSION_TOKEN,
        }, json={"voice_id": "clone_456", "voice_name": "Narrator",
                 "line_ids": ["s01-l001-en"], "expected_digest": digest})
        assert response.status_code == 422

    def test_ai33_translation_batch_transcribes_and_selects_generated_take(self, client, projects_root, monkeypatch, tmp_path):
        from tools.audio.ai33_tts import AI33TTS
        from tools.audio.tts_selector import TTSSelector
        from tools.analysis.transcriber import Transcriber
        from tools.base_tool import ToolResult
        from backlot import studio

        project = _make_project(projects_root, "film")
        artifact = {"version": "1.0", "source_language": "en", "target_language": "si", "lines": [
            {"line_id": "s01-l001-en", "scene_id": "s01", "source_text": "Hello.", "translated_text": "හෙලෝ."},
        ]}
        digest, settings, sample = self._mock_ai33_sample(
            client, project, monkeypatch, tmp_path, artifact, generation_language="translation"
        )
        audio_file = tmp_path / "voice.mp3"
        audio_file.write_bytes(b"mock AI33 bytes")
        calls = []
        def generate(self, payload):
            calls.append(payload)
            return ToolResult(success=True, data={
                "output": str(audio_file), "voice_id": "clone_123", "voice_name": "Narrator",
                "task_id": "task-1", "request_id": "request-1",
            })
        monkeypatch.setattr(TTSSelector, "execute", generate)
        monkeypatch.setattr(Transcriber, "execute", lambda self, payload: ToolResult(success=True, data={
            "language": "si", "duration_seconds": 1.0,
            "segments": [{"start": 0, "end": 1, "text": "හෙලෝ", "words": [{"word": "හෙලෝ", "start": 0, "end": 1}]}],
        }))
        response = client.post("/api/studio/film/narration/voice-batch", headers={
            "X-Backlot-Token": local_guard.SESSION_TOKEN,
        }, json={"consent_scope": "batch", "voice_id": "clone_123", "voice_name": "Narrator",
                 "line_ids": ["s01-l001-en"], "expected_digest": digest,
                 "generation_language": "translation", "sample_approval": sample, "settings": settings,
                 "output_locations": {"takes_root": "narration_takes", "format": "mp3"}})
        assert response.status_code == 200, response.text
        assert calls[-1]["text"] == "හෙලෝ."
        line = studio.get_narration(project)["lines"][0]
        selected = next(take for take in line["takes"] if take["take_id"] == line["selected_take_id"])
        assert selected["kind"] == "synthetic"
        assert selected["provenance"]["provider"] == "ai33"
        assert selected["transcript"]["segments"][0]["words"][0]["word"] == "හෙලෝ"

    @pytest.mark.parametrize("failure_kind", ["oserror", "failed_result"])
    def test_ai33_batch_selects_playable_take_when_transcription_fails(self, client, projects_root, monkeypatch, tmp_path, failure_kind):
        from tools.audio.tts_selector import TTSSelector
        from tools.analysis.transcriber import Transcriber
        from tools.base_tool import ToolResult
        from backlot import studio

        project = _make_project(projects_root, "film")
        artifact = {"version": "1.0", "source_language": "en", "lines": [
            {"line_id": "s01-l001", "scene_id": "s01", "source_text": "Hello."},
        ]}
        digest, settings, sample = self._mock_ai33_sample(client, project, monkeypatch, tmp_path, artifact)
        audio_file = tmp_path / f"voice-{failure_kind}.mp3"
        audio_file.write_bytes(b"mock AI33 bytes")
        monkeypatch.setattr(TTSSelector, "execute", lambda self, payload: ToolResult(success=True, data={
            "output": str(audio_file), "voice_id": "clone_123", "voice_name": "Narrator",
            "task_id": "task-1", "request_id": "request-1",
        }))

        def fail_transcription(self, payload):
            if failure_kind == "oserror":
                raise OSError("torch shared library could not be loaded")
            return ToolResult(success=False, error="faster-whisper runtime unavailable")

        monkeypatch.setattr(Transcriber, "execute", fail_transcription)
        response = client.post("/api/studio/film/narration/voice-batch", headers={
            "X-Backlot-Token": local_guard.SESSION_TOKEN,
        }, json={"consent_scope": "batch", "voice_id": "clone_123", "voice_name": "Narrator",
                 "line_ids": ["s01-l001"], "expected_digest": digest,
                 "generation_language": "source", "sample_approval": sample, "settings": settings,
                 "output_locations": {"takes_root": "narration_takes", "format": "mp3"}})

        assert response.status_code == 200, response.text
        result = response.json()
        assert "failure" not in result and "stopped_after_failure" not in result
        generated = result["generated"][0]["take"]
        assert generated["media_path"]
        assert generated["selected"] is True
        assert generated["transcript"] is None
        assert generated["needs_transcript_review"] is True
        assert generated["transcript_error"]
        assert (project / generated["media_path"]).is_file()

        line = studio.get_narration(project)["lines"][0]
        assert line["selected_take_id"] == generated["take_id"]
        selected = next(take for take in line["takes"] if take["take_id"] == generated["take_id"])
        assert selected["selected"] is True
        assert selected["media_path"] == generated["media_path"]
        assert selected["transcript_error"] == generated["transcript_error"]
        assert selected["needs_transcript_review"] is True

    def test_ai33_batch_requires_exact_sample_settings_and_output_plan_before_provider(self, client, projects_root, monkeypatch):
        from tools.audio.ai33_tts import AI33TTS

        project = _make_project(projects_root, "film")
        artifact = {"version": "1.0", "source_language": "en", "lines": [
            {"line_id": "s01-l001", "scene_id": "s01", "source_text": "Hello."},
        ]}
        (project / "artifacts" / "narration_lines.json").write_text(json.dumps(artifact), encoding="utf-8")
        digest = client.get("/api/studio/film/narration", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}).json()["artifact_digest"]
        monkeypatch.setattr(AI33TTS, "execute", lambda self, payload: pytest.fail("provider must not run without an exact generation plan"))

        response = client.post("/api/studio/film/narration/voice-batch", headers={
            "X-Backlot-Token": local_guard.SESSION_TOKEN,
        }, json={"voice_id": "clone_123", "voice_name": "Narrator",
                 "line_ids": ["s01-l001"], "expected_digest": digest})

        assert response.status_code == 422
        assert "sample" in response.json()["detail"]

    def _mock_ai33_sample(self, client, project, monkeypatch, tmp_path, artifact, settings=None, generation_language="source", transcription_fails: bool = False, confirmation=None):
        from tools.audio.ai33_tts import AI33TTS
        from tools.audio.tts_selector import TTSSelector
        from tools.analysis.transcriber import Transcriber
        from tools.base_tool import ToolResult

        artifact = dict(artifact, metadata={"voice_selection": {
            "provider": "ai33", "voice_id": "clone_123", "voice_name": "Narrator", "status": "selected",
        }})
        _write_json(project / "artifacts" / "decision_log.json", {
            "version": "1.0", "project_id": "film", "decisions": [{
                "decision_id": "voice-1", "stage": "narration_lines", "category": "voice_selection",
                "subject": "Production narration AI33 voice", "options_considered": [{
                    "option_id": "clone_123", "label": "Narrator", "score": 1, "reason": "Test canonical selection",
                }], "selected": "clone_123", "reason": "Test canonical selection", "user_approved": True,
            }],
        })
        (project / "artifacts" / "narration_lines.json").write_text(json.dumps(artifact), encoding="utf-8")
        digest = client.get("/api/studio/film/narration", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}).json()["artifact_digest"]
        audio_file = tmp_path / "sample.mp3"
        audio_file.write_bytes(b"mock AI33 sample bytes")
        monkeypatch.setattr(AI33TTS, "execute", lambda self, payload: ToolResult(success=True, data={
            "voices": [{"id": "clone_123", "name": "Narrator"}],
        }))
        monkeypatch.setattr(TTSSelector, "execute", lambda self, payload: ToolResult(success=True, data={
            "output": str(audio_file), "voice_id": "clone_123", "voice_name": "Narrator",
            "task_id": "sample-task", "request_id": "sample-request",
        }))
        if transcription_fails:
            monkeypatch.setattr(Transcriber, "execute", lambda self, payload: ToolResult(
                success=False, error="synthetic transcript unavailable",
            ))
        else:
            monkeypatch.setattr(Transcriber, "execute", lambda self, payload: ToolResult(success=True, data={
                "language": "en", "duration_seconds": 1.0,
                "segments": [{"start": 0, "end": 1, "text": artifact["lines"][0]["source_text" if generation_language == "source" else "translated_text"], "words": []}],
            }))
        settings = settings or {"speed": 1.0}
        request = {"consent_scope": "sample", "voice_id": "clone_123", "voice_name": "Narrator",
                   "line_ids": [artifact["lines"][0]["line_id"]], "expected_digest": digest,
                   "generation_language": generation_language, "settings": settings,
                   "output_locations": {"takes_root": "narration_takes", "format": "mp3"}}
        if confirmation is not None:
            request["confirmed"] = confirmation
        plan_response = client.post("/api/studio/film/narration/consent-plan", headers={
            "X-Backlot-Token": local_guard.SESSION_TOKEN,
        }, json=request)
        assert plan_response.status_code == 200, plan_response.text
        plan = plan_response.json()
        assert plan["lines"][0]["text"] == artifact["lines"][0]["source_text" if generation_language == "source" else "translated_text"]
        assert plan["lines"][0]["output_path"].startswith("narration_takes/")
        response = client.post("/api/studio/film/narration/voice-batch", headers={
            "X-Backlot-Token": local_guard.SESSION_TOKEN,
        }, json=dict(request, **plan))
        assert response.status_code == 200, response.text
        take = response.json()["generated"][0]["take"]
        assert take["media_path"] == plan["lines"][0]["output_path"]
        assert take["provenance"]["generation_text"] == plan["lines"][0]["text"]
        return digest, settings, {
            "line_id": artifact["lines"][0]["line_id"], "take_id": take["take_id"],
            "sha256": take["sha256"], "reviewed": True,
        }

    def test_ai33_batch_requires_translated_sample_transcript(self, client, projects_root, monkeypatch, tmp_path):
        from tools.audio.tts_selector import TTSSelector
        from backlot import studio

        project = _make_project(projects_root, "film")
        artifact = {"version": "1.0", "source_language": "en", "target_language": "si", "lines": [
            {"line_id": "s01-l001", "scene_id": "s01", "source_text": "First.", "translated_text": "පළමුව."},
            {"line_id": "s01-l002", "scene_id": "s01", "source_text": "Second.", "translated_text": "දෙවනුව."},
        ]}
        digest, settings, sample = self._mock_ai33_sample(
            client, project, monkeypatch, tmp_path, artifact,
            generation_language="translation", transcription_fails=True,
        )
        sample_take = studio.get_narration(project)["lines"][0]["takes"][0]
        assert sample_take["take_id"] == sample["take_id"]
        assert sample_take["transcript"] is None
        assert sample_take["transcript_error"] == "synthetic transcript unavailable"
        monkeypatch.setattr(TTSSelector, "execute", lambda self, payload: pytest.fail("TTS must not run without a translated sample transcript"))

        response = client.post("/api/studio/film/narration/voice-batch", headers={
            "X-Backlot-Token": local_guard.SESSION_TOKEN,
        }, json={"consent_scope": "batch", "voice_id": "clone_123", "voice_name": "Narrator",
                 "line_ids": ["s01-l002"], "expected_digest": digest,
                 "generation_language": "translation", "sample_approval": sample, "settings": settings,
                 "output_locations": {"takes_root": "narration_takes", "format": "mp3"}})

        assert response.status_code == 409
        detail = response.json()["detail"].lower()
        assert "speech" in detail or "transcript" in detail

    def test_ai33_batch_rejects_mismatched_sample_transcript(self, client, projects_root, monkeypatch, tmp_path):
        from tools.audio.tts_selector import TTSSelector
        from backlot import studio

        project = _make_project(projects_root, "film")
        artifact = {"version": "1.0", "source_language": "en", "target_language": "si", "lines": [
            {"line_id": "s01-l001", "scene_id": "s01", "source_text": "First.", "translated_text": "පළමුව."},
            {"line_id": "s01-l002", "scene_id": "s01", "source_text": "Second.", "translated_text": "දෙවනුව."},
        ]}
        digest, settings, sample = self._mock_ai33_sample(
            client, project, monkeypatch, tmp_path, artifact, generation_language="translation",
        )
        studio.save_take_transcript(project, sample["line_id"], sample["take_id"], {
            "language": "en", "duration_seconds": 1.0,
            "segments": [{"start": 0, "end": 1, "text": "Hmm, me, commercials.", "words": []}],
        })
        monkeypatch.setattr(TTSSelector, "execute", lambda self, payload: pytest.fail("TTS must not run for a mismatched sample transcript"))

        response = client.post("/api/studio/film/narration/voice-batch", headers={
            "X-Backlot-Token": local_guard.SESSION_TOKEN,
        }, json={"consent_scope": "batch", "voice_id": "clone_123", "voice_name": "Narrator",
                 "line_ids": ["s01-l002"], "expected_digest": digest,
                 "generation_language": "translation", "sample_approval": sample, "settings": settings,
                 "output_locations": {"takes_root": "narration_takes", "format": "mp3"}})

        assert response.status_code == 409
        assert "transcript" in response.json()["detail"].lower()

    @pytest.mark.parametrize("confirmation", [None, False])
    def test_ai33_generation_does_not_require_paid_confirmation(
        self, client, projects_root, monkeypatch, tmp_path, confirmation
    ):
        from backlot import STANDING_PAID_GENERATION_POLICY
        from backlot import studio

        project = _make_project(projects_root, "film")
        artifact = {"version": "1.0", "source_language": "en", "lines": [
            {"line_id": "s01-l001", "scene_id": "s01", "source_text": "Exact sample."},
        ]}
        digest, _, _ = self._mock_ai33_sample(
            client, project, monkeypatch, tmp_path, artifact,
            confirmation=confirmation,
        )
        entries = (studio.studio_root(project) / "narration_voice_consents.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
        receipt = json.loads(entries[-1])
        assert receipt["authorization_policy"] == STANDING_PAID_GENERATION_POLICY
        assert receipt["cost_status"] == "not_required_under_standing_policy"
        assert "confirmed" not in receipt
        assert digest

    def test_ai33_sample_plan_rejects_tampering_without_tts(self, client, projects_root, monkeypatch):
        from tools.audio.ai33_tts import AI33TTS
        from tools.audio.tts_selector import TTSSelector
        from tools.base_tool import ToolResult

        project = _make_project(projects_root, "film")
        narration = {"version": "1.0", "source_language": "en", "metadata": {"voice_selection": {"provider": "ai33", "voice_id": "clone_123", "voice_name": "Narrator"}}, "lines": [{"line_id": "s01-l001", "scene_id": "s01", "source_text": "Exact sample."}]}
        _write_json(project / "artifacts" / "narration_lines.json", narration)
        _write_json(project / "artifacts" / "decision_log.json", {"version": "1.0", "project_id": "film", "decisions": [{"decision_id": "voice-1", "stage": "narration_lines", "category": "voice_selection", "subject": "Production narration AI33 voice", "options_considered": [{"option_id": "clone_123", "label": "Narrator", "score": 1, "reason": "Test"}], "selected": "clone_123", "reason": "Test", "user_approved": True}]})
        digest = client.get("/api/studio/film/narration", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}).json()["artifact_digest"]
        request = {"consent_scope": "sample", "voice_id": "clone_123", "voice_name": "Narrator", "line_ids": ["s01-l001"], "expected_digest": digest, "generation_language": "source", "settings": {"speed": 1.0}, "output_locations": {"takes_root": "narration_takes", "format": "mp3"}}
        plan = client.post("/api/studio/film/narration/consent-plan", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}, json=request).json()
        monkeypatch.setattr(AI33TTS, "execute", lambda self, payload: pytest.fail("voice catalog must not run for an invalid generation plan"))
        monkeypatch.setattr(TTSSelector, "execute", lambda self, payload: pytest.fail("TTS must not run for an invalid generation plan"))
        tampered = dict(request, **plan)
        tampered["lines"] = [dict(plan["lines"][0], text="Different paid text")]
        response = client.post("/api/studio/film/narration/voice-batch", headers={"X-Backlot-Token": local_guard.SESSION_TOKEN}, json=tampered)
        assert response.status_code == 409

    @pytest.mark.parametrize("wrong_speech", [False, True])
    def test_ai33_translation_batch_checks_speech_before_next_line(self, client, projects_root, monkeypatch, tmp_path, wrong_speech):
        from tools.audio.ai33_tts import AI33TTS
        from tools.audio.tts_selector import TTSSelector
        from tools.analysis.transcriber import Transcriber
        from tools.base_tool import ToolResult
        from backlot import studio

        project = _make_project(projects_root, "film")
        artifact = {"version": "1.0", "source_language": "en", "target_language": "si", "lines": [
            {"line_id": "s01-l001", "scene_id": "s01", "source_text": "First.", "translated_text": "පළමුව."},
            {"line_id": "s01-l002", "scene_id": "s01", "source_text": "Second.", "translated_text": "දෙවනුව."},
            {"line_id": "s01-l003", "scene_id": "s01", "source_text": "Third.", "translated_text": "තෙවනුව."},
        ]}
        artifact["metadata"] = {"voice_selection": {
            "provider": "ai33", "voice_id": "clone_123", "voice_name": "Narrator", "status": "selected",
        }}
        _write_json(project / "artifacts" / "decision_log.json", {
            "version": "1.0", "project_id": "film", "decisions": [{
                "decision_id": "voice-1", "stage": "narration_lines", "category": "voice_selection",
                "subject": "Production narration AI33 voice", "options_considered": [{
                    "option_id": "clone_123", "label": "Narrator", "score": 1, "reason": "Test canonical selection",
                }], "selected": "clone_123", "reason": "Test canonical selection", "user_approved": True,
            }],
        })
        _write_json(project / "artifacts" / "narration_lines.json", artifact)
        headers = {"X-Backlot-Token": local_guard.SESSION_TOKEN}
        digest = client.get("/api/studio/film/narration", headers=headers).json()["artifact_digest"]
        settings = {"speed": 1.0}
        sample_request = {
            "consent_scope": "sample", "voice_id": "clone_123", "voice_name": "Narrator",
            "line_ids": ["s01-l001"], "expected_digest": digest, "generation_language": "translation",
            "settings": settings, "output_locations": {"takes_root": "narration_takes", "format": "mp3"},
        }
        monkeypatch.setattr(AI33TTS, "execute", lambda self, payload: ToolResult(success=True, data={
            "voices": [{"id": "clone_123", "name": "Narrator"}],
        }))
        generation_calls = []

        def generate(self, payload):
            generation_calls.append(payload)
            audio_file = tmp_path / f"voice-{len(generation_calls)}.mp3"
            audio_file.write_bytes(f"mock AI33 bytes {len(generation_calls)}".encode("utf-8"))
            return ToolResult(success=True, data={
                "output": str(audio_file), "voice_id": "clone_123", "voice_name": "Narrator",
                "task_id": f"task-{len(generation_calls)}", "request_id": f"request-{len(generation_calls)}",
            })

        monkeypatch.setattr(TTSSelector, "execute", generate)

        def transcribe(self, payload):
            text = next(line["translated_text"] for line in artifact["lines"] if line["source_text"] == "First.")
            return ToolResult(success=True, data={
                "language": "si", "duration_seconds": 1.0,
                "segments": [{"start": 0, "end": 1, "text": text, "words": [{"word": text, "start": 0, "end": 1}]}],
            })

        monkeypatch.setattr(Transcriber, "execute", transcribe)
        plan_response = client.post("/api/studio/film/narration/consent-plan", headers=headers, json=sample_request)
        assert plan_response.status_code == 200, plan_response.text
        sample_response = client.post("/api/studio/film/narration/voice-batch", headers=headers, json=dict(sample_request, **plan_response.json()))
        assert sample_response.status_code == 200, sample_response.text
        sample_take = sample_response.json()["generated"][0]["take"]
        review_response = client.post(
            f"/api/studio/film/narration/s01-l001/takes/{sample_take['take_id']}/review",
            headers=headers, json={"reviewed": True, "actor": "synthetic-reviewer"},
        )
        assert review_response.status_code == 200, review_response.text
        sample = {"line_id": "s01-l001", "take_id": sample_take["take_id"], "sha256": sample_take["sha256"], "reviewed": True}
        generation_calls.clear()
        if wrong_speech:
            monkeypatch.setattr(Transcriber, "execute", lambda self, payload: ToolResult(success=True, data={
                "language": "si", "duration_seconds": 1.0,
                "segments": [{"start": 0, "end": 1, "text": "Hello commercials.", "words": []}],
            }))
        else:
            monkeypatch.setattr(Transcriber, "execute", lambda self, payload: ToolResult(
                success=False, error="synthetic transcript unavailable",
            ))

        response = client.post("/api/studio/film/narration/voice-batch", headers=headers, json={
            "consent_scope": "batch", "voice_id": "clone_123", "voice_name": "Narrator",
            "line_ids": ["s01-l002", "s01-l003"], "expected_digest": digest,
            "generation_language": "translation", "sample_approval": sample, "settings": settings,
            "output_locations": {"takes_root": "narration_takes", "format": "mp3"},
        })

        assert response.status_code == 200, response.text
        result = response.json()
        if wrong_speech:
            assert [call["text"] for call in generation_calls] == ["දෙවනුව."]
            assert result["stopped_after_failure"] and result["failure"]["line_id"] == "s01-l002"
            assert result["generated"][0]["take"]["speech_mismatch"]
            assert studio.get_narration(project)["lines"][1]["takes"][0]["speech_mismatch"]
            return
        assert [call["text"] for call in generation_calls] == ["දෙවනුව.", "තෙවනුව."]
        assert all(call["sample_mode"] is False for call in generation_calls)
        assert [item["line_id"] for item in result["generated"]] == ["s01-l002", "s01-l003"]
        assert "failure" not in result and "stopped_after_failure" not in result
        for item in result["generated"]:
            take = item["take"]
            assert take["selected"] is True
            assert take["transcript"] is None
            assert take["transcript_error"] == "synthetic transcript unavailable"
            assert take["needs_transcript_review"] is True
            assert (project / take["media_path"]).is_file()
            line = next(line for line in studio.get_narration(project)["lines"] if line["line_id"] == item["line_id"])
            assert line["selected_take_id"] == take["take_id"]
        sample_line = next(line for line in studio.get_narration(project)["lines"] if line["line_id"] == "s01-l001")
        assert sample_line["selected_take_id"] == sample_take["take_id"]
        assert len(sample_line["takes"]) == 1

    def test_ai33_source_language_batch_uses_source_and_preserves_planned_settings(self, client, projects_root, monkeypatch, tmp_path):
        from tools.audio.ai33_tts import AI33TTS
        from tools.audio.tts_selector import TTSSelector
        from tools.analysis.transcriber import Transcriber
        from tools.base_tool import ToolResult
        from backlot import studio

        project = _make_project(projects_root, "film")
        artifact = {"version": "1.0", "source_language": "en", "lines": [
            {"line_id": "s01-l001", "scene_id": "s01", "source_text": "Hello source."},
        ]}
        settings = {"speed": 1.1}
        digest, settings, sample = self._mock_ai33_sample(client, project, monkeypatch, tmp_path, artifact, settings)
        audio_file = tmp_path / "voice.mp3"
        audio_file.write_bytes(b"mock AI33 bytes")
        calls = []
        def generate(self, payload):
            calls.append(payload)
            return ToolResult(success=True, data={
                "output": str(audio_file), "voice_id": "clone_123", "voice_name": "Narrator",
                "task_id": "task-1", "request_id": "request-1",
            })
        monkeypatch.setattr(TTSSelector, "execute", generate)
        monkeypatch.setattr(Transcriber, "execute", lambda self, payload: ToolResult(success=True, data={
            "language": "en", "duration_seconds": 1.0,
            "segments": [{"start": 0, "end": 1, "text": "Hello source.", "words": [{"word": "Hello", "start": 0, "end": 1}]}],
        }))
        response = client.post("/api/studio/film/narration/voice-batch", headers={
            "X-Backlot-Token": local_guard.SESSION_TOKEN,
        }, json={"consent_scope": "batch", "voice_id": "clone_123", "voice_name": "Narrator",
                 "line_ids": ["s01-l001"], "expected_digest": digest,
                 "generation_language": "source", "sample_approval": sample, "settings": settings,
                 "output_locations": {"takes_root": "narration_takes", "format": "mp3"}})

        assert response.status_code == 200, response.text
        assert calls[0]["text"] == "Hello source."
        assert calls[0]["speed"] == 1.1
        consent = json.loads((project / "studio" / "narration_voice_consents.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        assert consent["generation_language"] == "source"
        assert consent["sample_approval"]["take_id"] == sample["take_id"]
        assert consent["settings"] == settings
        assert consent["output_locations"] == {"takes_root": "narration_takes", "format": "mp3"}
        assert consent["narration_revision"] == digest

    def test_ai33_failure_stops_without_automatic_retry(self, client, projects_root, monkeypatch, tmp_path):
        from tools.audio.ai33_tts import AI33TTS
        from tools.audio.tts_selector import TTSSelector
        from tools.base_tool import ToolResult

        project = _make_project(projects_root, "film")
        artifact = {"version": "1.0", "source_language": "en", "lines": [
            {"line_id": "s01-l001", "scene_id": "s01", "source_text": "One."},
            {"line_id": "s01-l002", "scene_id": "s01", "source_text": "Two."},
        ]}
        digest, settings, sample = self._mock_ai33_sample(client, project, monkeypatch, tmp_path, artifact)
        calls = []
        def fail_once(self, payload):
            calls.append(payload)
            return ToolResult(success=False, error="timeout; acceptance unknown")
        monkeypatch.setattr(TTSSelector, "execute", fail_once)
        response = client.post("/api/studio/film/narration/voice-batch", headers={
            "X-Backlot-Token": local_guard.SESSION_TOKEN,
        }, json={"consent_scope": "batch", "voice_id": "clone_123", "voice_name": "Narrator",
                 "line_ids": ["s01-l001", "s01-l002"], "expected_digest": digest,
                 "generation_language": "source", "sample_approval": sample, "settings": settings,
                 "output_locations": {"takes_root": "narration_takes", "format": "mp3"}})

        assert response.status_code == 200, response.text
        assert len(calls) == 1
        assert response.json()["stopped_after_failure"] is True
        assert response.json()["generated"] == []

    def test_projects_shape_and_state(self, client, projects_root):
        _make_project(projects_root, "film")

        projects = client.get("/api/projects")
        assert projects.status_code == 200
        body = projects.json()
        assert len(body) == 1
        assert body[0]["project_id"] == "film"
        assert body[0]["awaiting_human"] is True
        assert "stage_states" in body[0]

        state = client.get("/api/project/film/state")
        assert state.status_code == 200
        state_body = state.json()
        assert state_body["project_id"] == "film"
        assert state_body["title"] == "Film"
        assert state_body["stages"]

    @pytest.mark.parametrize(
        ("url", "status"),
        [
            ("/api/project/../state", 404),
            ("/api/project/C:/state", 400),
            ("/api/project/nope/state", 404),
        ],
    )
    def test_project_id_rejects_bad_or_unknown_ids(self, client, url, status):
        response = client.get(url)
        assert response.status_code == status

    def test_media_rejects_path_traversal(self, client, projects_root):
        _make_project(projects_root, "film")
        response = client.get("/media/film/%2E%2E/project.json")
        assert response.status_code == 403

    def test_media_serves_range_requests(self, client, projects_root):
        project = _make_project(projects_root, "film")
        media = project / "renders" / "final.mp4"
        media.write_bytes(b"0123456789")

        response = client.get("/media/film/renders/final.mp4", headers={"Range": "bytes=2-5"})

        assert response.status_code == 206
        assert response.content == b"2345"
        assert response.headers["content-range"].startswith("bytes 2-5/10")

    def test_thumb_downscales_image_and_passes_through_non_media(self, client, projects_root):
        project = _make_project(projects_root, "film")
        _write_png(project / "assets" / "images" / "sc1.png")
        text = project / "artifacts" / "note.txt"
        text.write_text("hello", encoding="utf-8")

        image = client.get("/thumb/film/assets/images/sc1.png?w=320")
        assert image.status_code == 200
        assert image.headers["content-type"] == "image/jpeg"
        assert image.content.startswith(b"\xff\xd8")

        passthrough = client.get("/thumb/film/artifacts/note.txt")
        assert passthrough.status_code == 200
        assert passthrough.content == b"hello"


class TestLocalTakeTranscript:
    def test_windows_torch_winerror_fallback_uses_child_process(self, monkeypatch):
        import subprocess
        import sys

        from backlot import studio, studio_api
        from tools.analysis.transcriber import Transcriber

        torch_error = OSError("torch shared library shm.dll could not be loaded")
        torch_error.winerror = 126

        def fail_transcription(self, payload):
            raise torch_error

        monkeypatch.setattr(Transcriber, "execute", fail_transcription)
        calls = []

        def run_child(command, **kwargs):
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps({
                "language": "si",
                "segments": [{"start": 0, "end": 1, "text": "ok", "words": []}],
            }), stderr="")

        monkeypatch.setattr(studio_api.subprocess, "run", run_child)
        inputs = {"input_path": "x.mp3"}
        result = studio_api._local_take_transcript(inputs)

        assert result == {
            "language": "si",
            "segments": [{"start": 0, "end": 1, "text": "ok", "words": []}],
        }
        assert len(calls) == 1
        command, kwargs = calls[0]
        assert command[:4] == [sys.executable, "-X", "utf8", "-c"]
        assert len(command) == 5
        assert "sys.modules['torch']=None" in command[4]
        assert kwargs["cwd"] == studio.REPO_ROOT
        assert kwargs["env"]["HF_HUB_OFFLINE"] == "1"
        assert json.loads(kwargs["input"]) == inputs
        assert kwargs["capture_output"] is True
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["timeout"] == 120

        for winerror, message in [(5, "torch shm.dll could not be loaded"), (126, "shm.dll could not be loaded")]:
            error = OSError(message)
            error.winerror = winerror

            def raise_error(self, payload, error=error):
                raise error

            monkeypatch.setattr(Transcriber, "execute", raise_error)
            monkeypatch.setattr(studio_api.subprocess, "run", lambda *args, **kwargs: pytest.fail("unrelated OSError must not start a child process"))
            with pytest.raises(OSError) as caught:
                studio_api._local_take_transcript(inputs)
            assert caught.value is error


class TestBacklotHostValidation:
    @pytest.mark.parametrize(
        "host",
        ["127.0.0.1", "127.0.0.1:4750", "127.0.0.1:8080", "localhost", "localhost:4750"],
    )
    def test_accepts_local_hosts(self, client, host):
        response = client.get("/api/health", headers={"Host": host})
        assert response.status_code == 200
        assert response.json() == {"ok": True, "app": "backlot"}

    @pytest.mark.parametrize(
        "host",
        ["attacker.example", "attacker.example:4750", "127.0.0.1.attacker.example", "evil.localhost"],
    )
    def test_rejects_foreign_hosts(self, client, host):
        response = client.get("/api/health", headers={"Host": host})
        assert response.status_code == 400
        assert response.text == "Invalid host header"

    @pytest.mark.parametrize(
        "url",
        [
            "/",
            "/p/film",
            "/ui/board.js",
            "/api/projects",
            "/api/project/film/state",
            "/api/project/film/events",
            "/api/library/events",
            "/media/film/artifacts/note.txt",
            "/thumb/film/assets/images/sc1.png",
        ],
    )
    def test_rejects_foreign_host_across_routes(self, client, projects_root, url):
        project = _make_project(projects_root, "film")
        (project / "artifacts" / "note.txt").write_text("private", encoding="utf-8")
        _write_png(project / "assets" / "images" / "sc1.png")

        response = client.get(url, headers={"Host": "attacker.example:4750"})

        assert response.status_code == 400
        assert response.text == "Invalid host header"

    def test_forwarded_host_does_not_bypass_validation(self, client):
        response = client.get(
            "/api/health",
            headers={"Host": "attacker.example", "X-Forwarded-Host": "localhost"},
        )
        assert response.status_code == 400


class TestBacklotPerformanceBudgets:
    def test_projects_and_state_stay_within_loose_budgets(self, client, projects_root):
        for i in range(25):
            project = _make_project(projects_root, f"film-{i:02d}")
            _write_json(
                project / "artifacts" / "scene_plan.json",
                {"version": "1.0", "scenes": [{"id": "sc1", "start_seconds": 0, "end_seconds": 1}]},
            )

        t0 = time.perf_counter()
        cold = client.get("/api/projects")
        cold_s = time.perf_counter() - t0
        assert cold.status_code == 200
        assert cold_s < 2.0

        t1 = time.perf_counter()
        warm = client.get("/api/projects")
        warm_s = time.perf_counter() - t1
        assert warm.status_code == 200
        assert warm_s < 0.150

        t2 = time.perf_counter()
        state = client.get("/api/project/film-00/state")
        state_s = time.perf_counter() - t2
        assert state.status_code == 200
        assert state_s < 0.400

    def test_image_thumb_generation_stays_within_budget(self, client, projects_root):
        project = _make_project(projects_root, "film")
        _write_png(project / "assets" / "images" / "sc1.png")

        t0 = time.perf_counter()
        response = client.get("/thumb/film/assets/images/sc1.png?w=640")
        elapsed = time.perf_counter() - t0

        assert response.status_code == 200
        assert elapsed < 1.5


class TestFindingsFixes:
    """Regression tests for dogfood findings F-03 (thumb video fallback)."""

    def test_thumb_never_serves_raw_video_bytes(self, client, projects_root):
        p = _make_project(projects_root, "vid")
        fake_video = p / "renders" / "final.mp4"
        fake_video.parent.mkdir(parents=True, exist_ok=True)
        # Not a real video: ffmpeg poster extraction will fail.
        fake_video.write_bytes(b"\x00" * 4096)
        res = client.get("/thumb/vid/renders/final.mp4")
        assert res.status_code == 404  # never the raw video bytes (F-03)
