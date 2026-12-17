"""Offline contract tests for the AI33 cloned-voice TTS provider.

No network, no credentials: ``requests.request``/``requests.get`` are replaced
with a fake transport and polling sleeps are stubbed out. Coverage:

- discovery, TTS selector routing, provider pin, interface/status/cost
- catalog voice resolution and explicit ``clone_`` IDs only
- one paid POST per call, read-only polling, completed-audio download
- explicit-consent clone creation and refusal without consent
- redirects, rate limits, redaction, and no duplicate submission
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from tools.audio import ai33_tts
from tools.audio.ai33_tts import (
    BASE_URL,
    DEFAULT_VOICE_NAME,
    EXPECTED_DEFAULT_VOICE_ID,
    AI33TTS,
)
from tools.base_tool import ToolStatus
from tools.provider_pricing import PriceQuoteRequired
from tools.tool_registry import ToolRegistry

TOKEN = "ai33-test-token-51ab"
RIFF_BYTES = b"RIFF" + b"\x24\x00\x00\x00WAVEfmt " + b"openmontage-audio"
MP3_BYTES = b"ID3\x04\x00\x00\x00openmontage-audio"
AUDIO_URL = "https://api.ai33.pro/audio/task-1.wav"
CDN_URL = "https://cdn.ai33.pro/audio/task-1.wav"


class FakeResponse:
    def __init__(
        self,
        *,
        payload: Any = None,
        content: bytes | None = None,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.headers = headers or {}
        if content is None:
            content = json.dumps(payload if payload is not None else {}).encode("utf-8")
        self.content = content


class FakeTransport:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.queue: list[Any] = []

    def _next(self, method: str, url: str, kwargs: dict[str, Any]):
        self.calls.append({"method": method, "url": url, **kwargs})
        if not self.queue:
            raise AssertionError(f"unexpected {method} {url}")
        item = self.queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def request(self, method: str, url: str, **kwargs: Any):
        return self._next(method, url, kwargs)

    def get(self, url: str, **kwargs: Any):
        return self._next("GET", url, kwargs)

    def posts(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["method"] == "POST"]

    def gets(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["method"] == "GET"]


@pytest.fixture
def transport(monkeypatch) -> FakeTransport:
    import requests

    fake = FakeTransport()
    monkeypatch.setattr(requests, "request", fake.request)
    monkeypatch.setattr(requests, "get", fake.get)
    monkeypatch.setattr(ai33_tts.time, "sleep", lambda _seconds: None)
    return fake


@pytest.fixture(autouse=True)
def ai33_environment(monkeypatch):
    monkeypatch.setenv(ai33_tts.TOKEN_ENV, TOKEN)
    return monkeypatch


def _catalog(*voices: dict[str, str], has_more: bool = False) -> FakeResponse:
    return FakeResponse(
        payload={"data": list(voices), "has_more": has_more, "total": len(voices)}
    )


def _task_done(audio_url: str = AUDIO_URL) -> FakeResponse:
    return FakeResponse(
        payload={"status": "done", "metadata": {"audio_url": audio_url}}
    )


def _created_task() -> FakeResponse:
    return FakeResponse(
        payload={"success": True, "task_id": "task-1"},
        headers={"x-request-id": "req-ai33-1"},
    )


def _clone_voice(
    voice_id: str = EXPECTED_DEFAULT_VOICE_ID,
    name: str = DEFAULT_VOICE_NAME,
) -> FakeResponse:
    return _catalog({"name": name, "voice_id": voice_id})


class _OtherTTS:
    name = "other_tts"
    provider = "other"
    capability = "tts"
    input_schema = {"type": "object", "properties": {"text": {}, "voice_id": {}}}
    supports = {"voice_cloning": False}

    def get_status(self) -> ToolStatus:
        return ToolStatus.AVAILABLE

    def get_info(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "provider": self.provider,
            "capability": self.capability,
            "agent_skills": [],
            "best_for": ["a stub provider"],
            "supports": self.supports,
            "usage_location": None,
            "model_catalog": {},
        }

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        return 0.0

    def execute(self, inputs: dict[str, Any]):
        raise AssertionError("the stub provider must not execute")


# ---------------------------------------------------------------------------
# Discovery, selection, interface
# ---------------------------------------------------------------------------


class TestDiscoveryAndSelection:
    def test_list_voices_paginates_and_returns_only_safe_clone_entries(self, transport):
        transport.queue.extend([
            _catalog({"voice_id": "clone_1", "name": "Narrator"}, has_more=True),
            _catalog({"voice_id": "invalid", "name": "Skip"}, {"voice_id": "clone_2", "name": "Other"}),
        ])
        result = AI33TTS().execute({"operation": "list_voices"})
        assert result.success, result.error
        assert result.data["voices"] == [
            {"id": "clone_1", "name": "Narrator"}, {"id": "clone_2", "name": "Other"},
        ]
        assert len(transport.gets()) == 2
        assert not transport.posts()

    def test_registry_registers_ai33_tts(self) -> None:
        registry = ToolRegistry()
        assert registry.register_module(ai33_tts) == ["ai33_tts"]

        tool = registry.get("ai33_tts")
        assert tool.provider == "ai33"
        assert tool.capability == "tts"

    def test_full_registry_discovers_ai33_tts(self) -> None:
        from tools.tool_registry import registry

        registry.discover()
        names = {tool.name for tool in registry.get_by_capability("tts")}
        assert "ai33_tts" in names
        info = registry.get("ai33_tts").get_info()
        assert info["provider"] == "ai33"
        assert info["runtime"] == "api"

    def test_tts_selector_pin_routes_to_ai33(
        self, monkeypatch, transport, tmp_path
    ) -> None:
        from lib import provider_preferences as prefs
        from tools.audio.tts_selector import TTSSelector

        monkeypatch.setenv(prefs.TTS_ENV_VAR, "ai33")
        transport.queue.append(
            FakeResponse(
                payload={
                    "success": True,
                    "task_id": "task-1",
                    "metadata": {"audio_url": AUDIO_URL},
                }
            )
        )
        transport.queue.append(FakeResponse(content=RIFF_BYTES))
        selector = TTSSelector()
        monkeypatch.setattr(
            selector, "_providers", lambda: [AI33TTS(), _OtherTTS()]
        )
        out = tmp_path / "voice.wav"

        result = selector.execute(
            {
                "text": "Hello from the clone.",
                "voice_id": EXPECTED_DEFAULT_VOICE_ID,
                "output_path": str(out),
            }
        )

        assert result.success, result.error
        assert result.data["selected_tool"] == "ai33_tts"
        assert result.data["selected_provider"] == "ai33"
        assert prefs.TTS_ENV_VAR in result.data["selection_reason"]
        assert out.read_bytes() == RIFF_BYTES
        assert len(transport.posts()) == 1

    def test_selector_explicit_route_adapts_to_ai33_schema(
        self, monkeypatch, transport, ai33_environment, tmp_path
    ) -> None:
        from tools.audio.tts_selector import TTSSelector

        transport.queue.append(FakeResponse(payload={"success": True, "task_id": "task-1"}))
        transport.queue.append(FakeResponse(payload={"status": "done", "metadata": {"audio_url": AUDIO_URL}}))
        transport.queue.append(FakeResponse(content=RIFF_BYTES))
        selector = TTSSelector()
        monkeypatch.setattr(selector, "_providers", lambda: [AI33TTS()])

        result = selector.execute({
            "text": "Hello source.",
            "voice_id": EXPECTED_DEFAULT_VOICE_ID,
            "voice_name": DEFAULT_VOICE_NAME,
            "preferred_tool": "ai33_tts",
            "preferred_provider": "ai33",
            "allowed_providers": ["ai33"],
            "sample_mode": True,
            "speed": 1.1,
            "output_path": str(tmp_path / "voice.wav"),
            "task_context": {"intent": "test"},
        })

        assert result.success, result.error
        assert len(transport.posts()) == 1
        request = transport.posts()[0]
        body = request["data"].decode("utf-8")
        assert 'name="voice_id"' in body
        assert EXPECTED_DEFAULT_VOICE_ID in body
        assert 'name="text"' in body
        assert "Hello source." in body
        assert 'name="speed"' in body
        assert "1.1" in body
        assert "preferred_provider" not in body
        assert "sample_mode" not in body

    def test_fixed_https_base_and_status(self, ai33_environment) -> None:
        assert BASE_URL == "https://api.ai33.pro"
        assert AI33TTS().get_status() == ToolStatus.AVAILABLE

        ai33_environment.delenv(ai33_tts.TOKEN_ENV)
        assert AI33TTS().get_status() == ToolStatus.UNAVAILABLE

    def test_cost_is_quote_required(self) -> None:
        tool = AI33TTS()
        with pytest.raises(PriceQuoteRequired):
            tool.estimate_cost({"text": "hi"})
        dry = tool.dry_run({"text": "hi"})
        assert dry["cost_status"] == "quote_required"
        assert dry["estimated_cost_usd"] is None

    def test_missing_token_fails_closed(self, transport, ai33_environment) -> None:
        ai33_environment.delenv(ai33_tts.TOKEN_ENV)

        result = AI33TTS().execute({"text": "hi"})

        assert not result.success
        assert "AI33_API" in result.error
        assert transport.calls == []

    @pytest.mark.parametrize("speed", [0.4, 2.0])
    def test_out_of_range_speed_fails_before_any_request(
        self, transport, speed
    ) -> None:
        result = AI33TTS().execute(
            {"text": "hi", "voice_id": EXPECTED_DEFAULT_VOICE_ID, "speed": speed}
        )

        assert not result.success
        assert transport.calls == []

    def test_overlong_text_fails_before_any_request(self, transport) -> None:
        text = "x" * (ai33_tts.MAX_TEXT_CHARACTERS + 1)

        result = AI33TTS().execute(
            {"text": text, "voice_id": EXPECTED_DEFAULT_VOICE_ID}
        )

        assert not result.success
        assert transport.calls == []

    @pytest.mark.parametrize("field", ["model", "model_id", "model_name"])
    def test_model_ids_are_rejected(self, transport, field) -> None:
        result = AI33TTS().execute(
            {"text": "hi", "voice_id": EXPECTED_DEFAULT_VOICE_ID, field: "tts-1"}
        )

        assert not result.success
        assert "no separate TTS model ID" in result.error
        assert transport.calls == []

    def test_selector_voice_alias_accepts_a_clone_id(
        self, transport, tmp_path
    ) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(_task_done())
        transport.queue.append(FakeResponse(content=RIFF_BYTES))

        result = AI33TTS().execute(
            {"text": "Hi.", "voice": "clone_42",
             "output_path": str(tmp_path / "voice.wav")}
        )

        assert result.success, result.error
        assert result.data["voice_id"] == "clone_42"
        assert transport.gets()[0]["url"] == BASE_URL + "/v1/task/task-1"

    def test_selector_speaking_rate_alias_is_sent(
        self, transport, tmp_path
    ) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(_task_done())
        transport.queue.append(FakeResponse(content=RIFF_BYTES))

        result = AI33TTS().execute(
            {"text": "Hi.", "voice_id": "clone_42", "speaking_rate": 1.2,
             "output_path": str(tmp_path / "voice.wav")}
        )

        assert result.success, result.error
        assert b'name="speed"' in transport.posts()[0]["data"]
        assert b"\r\n\r\n1.2\r\n" in transport.posts()[0]["data"]


# ---------------------------------------------------------------------------
# Voice catalog resolution
# ---------------------------------------------------------------------------


class TestVoiceResolution:
    def test_default_voice_resolves_from_clone_catalog(
        self, transport, tmp_path
    ) -> None:
        transport.queue.append(_clone_voice())
        transport.queue.append(_created_task())
        transport.queue.append(_task_done())
        transport.queue.append(FakeResponse(content=RIFF_BYTES))
        out = tmp_path / "voice.wav"

        result = AI33TTS().execute(
            {"text": "Narration line.", "output_path": str(out)}
        )

        assert result.success, result.error
        first = transport.calls[0]
        assert first["method"] == "GET"
        parts = urlsplit(first["url"])
        assert first["url"].startswith(BASE_URL + "/v3/voices?")
        query = parse_qs(parts.query)
        assert query["provider"] == ["clone"]
        assert query["search"] == [DEFAULT_VOICE_NAME]
        assert first["allow_redirects"] is False
        assert first["headers"]["xi-api-key"] == TOKEN

        post = transport.posts()[0]
        assert post["url"] == BASE_URL + "/v3/text-to-speech"
        assert post["allow_redirects"] is False
        body = post["data"]
        assert b'name="voice_id"' in body
        assert EXPECTED_DEFAULT_VOICE_ID.encode() in body
        assert b'name="text"' in body and b"Narration line." in body
        assert b'name="speed"' in body
        assert b'name="with_transcript"' in body
        assert result.data["voice_id"] == EXPECTED_DEFAULT_VOICE_ID
        assert result.data["voice_name"] == DEFAULT_VOICE_NAME
        assert result.data["task_id"] == "task-1"
        assert result.data["request_id"] == "req-ai33-1"

    def test_explicit_clone_id_skips_catalog(self, transport, tmp_path) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(_task_done())
        transport.queue.append(FakeResponse(content=MP3_BYTES))
        out = tmp_path / "voice.mp3"

        result = AI33TTS().execute(
            {"text": "Hi.", "voice_id": "clone_42", "output_path": str(out)}
        )

        assert result.success, result.error
        assert len(transport.gets()) == 2  # poll + download
        assert transport.gets()[0]["url"] == BASE_URL + "/v1/task/task-1"
        assert b"clone_42" in transport.posts()[0]["data"]
        assert out.read_bytes() == MP3_BYTES

    def test_non_clone_voice_id_is_refused(self, transport) -> None:
        result = AI33TTS().execute(
            {"text": "Hi.", "voice_id": "elevenlabs_hpp4J3VqNfWAUOO0d1Us"}
        )

        assert not result.success
        assert "clone_" in result.error
        assert transport.calls == []

    def test_default_voice_with_unexpected_id_is_refused(self, transport) -> None:
        transport.queue.append(_clone_voice(voice_id="clone_9999999"))

        result = AI33TTS().execute({"text": "Hi."})

        assert not result.success
        assert EXPECTED_DEFAULT_VOICE_ID in result.error
        assert transport.posts() == []

    def test_ambiguous_voice_name_is_refused(self, transport) -> None:
        transport.queue.append(
            _catalog(
                {"name": "Sam", "voice_id": "clone_1"},
                {"name": "Sam", "voice_id": "clone_2"},
            )
        )

        result = AI33TTS().execute({"text": "Hi.", "voice_name": "Sam"})

        assert not result.success
        assert "exactly one" in result.error
        assert transport.posts() == []

    def test_missing_voice_name_is_refused(self, transport) -> None:
        transport.queue.append(_catalog({"name": "Someone else", "voice_id": "clone_1"}))

        result = AI33TTS().execute({"text": "Hi.", "voice_name": "Sam"})

        assert not result.success
        assert transport.posts() == []

    def test_resolved_id_without_clone_prefix_is_refused(self, transport) -> None:
        transport.queue.append(_catalog({"name": "Sam", "voice_id": "minimax_abc"}))

        result = AI33TTS().execute({"text": "Hi.", "voice_name": "Sam"})

        assert not result.success
        assert "clone_" in result.error
        assert transport.posts() == []

    def test_voice_resolution_never_creates_a_clone(self, transport) -> None:
        transport.queue.append(_catalog())

        result = AI33TTS().execute({"text": "Hi.", "voice_name": "Missing Person"})

        assert not result.success
        posts = transport.posts()
        assert posts == []
        assert all("voice-clone" not in call["url"] for call in transport.calls)


# ---------------------------------------------------------------------------
# Task lifecycle, download and file output
# ---------------------------------------------------------------------------


class TestTaskLifecycle:
    def test_polls_until_done_then_downloads(
        self, transport, tmp_path
    ) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(FakeResponse(payload={"status": "doing"}))
        transport.queue.append(_task_done())
        transport.queue.append(FakeResponse(content=RIFF_BYTES))
        out = tmp_path / "voice.wav"

        result = AI33TTS().execute(
            {"text": "Hi.", "voice_id": "clone_42", "output_path": str(out)}
        )

        assert result.success, result.error
        polls = transport.gets()
        assert [call["url"] for call in polls] == [
            BASE_URL + "/v1/task/task-1",
            BASE_URL + "/v1/task/task-1",
            AUDIO_URL,
        ]
        download = polls[-1]
        assert download["allow_redirects"] is False
        assert download["headers"]["xi-api-key"] == TOKEN
        assert out.read_bytes() == RIFF_BYTES
        assert result.data["cost_status"] == "unquoted"
        assert result.cost_usd is None

    def test_immediate_audio_url_skips_polling(self, transport, tmp_path) -> None:
        transport.queue.append(
            FakeResponse(
                payload={
                    "success": True,
                    "task_id": "task-1",
                    "audio_url": AUDIO_URL,
                }
            )
        )
        transport.queue.append(FakeResponse(content=RIFF_BYTES))

        result = AI33TTS().execute(
            {"text": "Hi.", "voice_id": "clone_42",
             "output_path": str(tmp_path / "voice.wav")}
        )

        assert result.success, result.error
        assert [call["url"] for call in transport.gets()] == [AUDIO_URL]

    def test_foreign_download_host_gets_no_token(self, transport, tmp_path) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(_task_done(CDN_URL))
        transport.queue.append(FakeResponse(content=MP3_BYTES))

        result = AI33TTS().execute(
            {"text": "Hi.", "voice_id": "clone_42",
             "output_path": str(tmp_path / "voice.mp3")}
        )

        assert result.success, result.error
        download = transport.gets()[-1]
        assert download["url"] == CDN_URL
        assert "xi-api-key" not in download["headers"]

    def test_http_audio_url_is_refused(self, transport) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(_task_done("http://cdn.example/voice.wav"))

        result = AI33TTS().execute({"text": "Hi.", "voice_id": "clone_42"})

        assert not result.success
        assert "https" in result.error
        assert len(transport.posts()) == 1

    def test_redirected_download_is_refused(self, transport) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(_task_done(CDN_URL))
        transport.queue.append(FakeResponse(status_code=302, content=b"moved"))

        result = AI33TTS().execute({"text": "Hi.", "voice_id": "clone_42"})

        assert not result.success
        assert "redirect refused" in result.error

    def test_output_path_suffix_follows_audio_bytes(self, transport, tmp_path) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(_task_done())
        transport.queue.append(FakeResponse(content=RIFF_BYTES))
        requested = tmp_path / "voice.mp3"

        result = AI33TTS().execute(
            {"text": "Hi.", "voice_id": "clone_42",
             "output_path": str(requested)}
        )

        assert result.success, result.error
        written = tmp_path / "voice.wav"
        assert result.data["output"] == str(written)
        assert written.read_bytes() == RIFF_BYTES
        assert not requested.exists()

    def test_atomic_write_leaves_no_part_file(self, transport, tmp_path) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(_task_done())
        transport.queue.append(FakeResponse(content=RIFF_BYTES))
        out = tmp_path / "voice.wav"

        result = AI33TTS().execute(
            {"text": "Hi.", "voice_id": "clone_42", "output_path": str(out)}
        )

        assert result.success, result.error
        assert not out.with_name(out.name + ".part").exists()

    def test_task_failure_reports_once_and_downloads_nothing(
        self, transport, tmp_path
    ) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(
            FakeResponse(payload={"status": "error", "message": "voice failed"})
        )

        result = AI33TTS().execute(
            {"text": "Hi.", "voice_id": "clone_42",
             "output_path": str(tmp_path / "voice.wav")}
        )

        assert not result.success
        assert "error" in result.error
        assert len(transport.posts()) == 1
        assert not (tmp_path / "voice.wav").exists()

    def test_completed_task_without_audio_url_fails(self, transport) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(FakeResponse(payload={"status": "done"}))

        result = AI33TTS().execute({"text": "Hi.", "voice_id": "clone_42"})

        assert not result.success
        assert "audio URL" in result.error

    def test_poll_rate_limit_is_retried(self, transport, tmp_path) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(
            FakeResponse(status_code=429, headers={"Retry-After": "0"})
        )
        transport.queue.append(_task_done())
        transport.queue.append(FakeResponse(content=RIFF_BYTES))

        result = AI33TTS().execute(
            {"text": "Hi.", "voice_id": "clone_42",
             "output_path": str(tmp_path / "voice.wav")}
        )

        assert result.success, result.error
        assert len(transport.gets()) == 3  # 429 poll, done poll, download
        assert len(transport.posts()) == 1

    def test_poll_server_error_is_retried(self, transport, tmp_path) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(FakeResponse(status_code=503))
        transport.queue.append(_task_done())
        transport.queue.append(FakeResponse(content=RIFF_BYTES))

        result = AI33TTS().execute(
            {"text": "Hi.", "voice_id": "clone_42",
             "output_path": str(tmp_path / "voice.wav")}
        )

        assert result.success, result.error
        assert len(transport.posts()) == 1

    def test_download_failure_does_not_resubmit(self, transport, tmp_path) -> None:
        transport.queue.append(_created_task())
        transport.queue.append(_task_done())
        transport.queue.append(FakeResponse(status_code=500, content=b"broken"))

        result = AI33TTS().execute(
            {"text": "Hi.", "voice_id": "clone_42",
             "output_path": str(tmp_path / "voice.wav")}
        )

        assert not result.success
        assert len(transport.posts()) == 1


# ---------------------------------------------------------------------------
# Explicit-consent clone creation
# ---------------------------------------------------------------------------


class TestCloneCreation:
    def _reference(self, tmp_path):
        reference = tmp_path / "sample.mp3"
        reference.write_bytes(MP3_BYTES)
        return reference

    def test_clone_requires_explicit_consent(self, transport, tmp_path) -> None:
        reference = self._reference(tmp_path)

        for confirm in (None, False):
            inputs = {
                "operation": "create_clone",
                "voice_name": "My Voice",
                "reference_audio_path": str(reference),
            }
            if confirm is not None:
                inputs["confirm_clone_creation"] = confirm
            result = AI33TTS().execute(inputs)

            assert not result.success
            assert "confirm_clone_creation" in result.error
        assert transport.calls == []

    def test_clone_posts_one_audio_file_and_returns_prefixed_id(
        self, transport, tmp_path
    ) -> None:
        reference = self._reference(tmp_path)
        transport.queue.append(
            FakeResponse(payload={"success": True, "data": {"voice_id": "123"}})
        )

        result = AI33TTS().execute(
            {
                "operation": "create_clone",
                "voice_name": "My Voice",
                "reference_audio_path": str(reference),
                "confirm_clone_creation": True,
            }
        )

        assert result.success, result.error
        assert len(transport.posts()) == 1
        post = transport.posts()[0]
        assert post["url"] == BASE_URL + "/v3/text-to-speech/voice-clone"
        assert post["allow_redirects"] is False
        assert post["headers"]["xi-api-key"] == TOKEN
        assert post["headers"]["Content-Type"].startswith(
            "multipart/form-data; boundary="
        )
        body = post["data"]
        assert body.count(b'name="audio_file"') == 1
        assert b'filename="sample.mp3"' in body
        assert MP3_BYTES in body
        assert b'name="voice_name"' in body and b"My Voice" in body
        assert result.data["voice_id"] == "clone_123"
        assert result.data["operation"] == "create_clone"
        assert result.data["cost_status"] == "unquoted"

    def test_clone_rejects_missing_or_invalid_reference(
        self, transport, tmp_path
    ) -> None:
        result = AI33TTS().execute(
            {
                "operation": "create_clone",
                "voice_name": "My Voice",
                "reference_audio_path": str(tmp_path / "missing.mp3"),
                "confirm_clone_creation": True,
            }
        )
        assert not result.success
        assert "not a readable file" in result.error

        bad = tmp_path / "sample.exe"
        bad.write_bytes(MP3_BYTES)
        result = AI33TTS().execute(
            {
                "operation": "create_clone",
                "voice_name": "My Voice",
                "reference_audio_path": str(bad),
                "confirm_clone_creation": True,
            }
        )
        assert not result.success
        assert "reference audio must be one of" in result.error
        assert transport.calls == []

    def test_clone_rejects_empty_reference(self, transport, tmp_path) -> None:
        empty = tmp_path / "sample.wav"
        empty.write_bytes(b"")

        result = AI33TTS().execute(
            {
                "operation": "create_clone",
                "voice_name": "My Voice",
                "reference_audio_path": str(empty),
                "confirm_clone_creation": True,
            }
        )

        assert not result.success
        assert "empty" in result.error
        assert transport.calls == []


# ---------------------------------------------------------------------------
# Listing, failures, redaction
# ---------------------------------------------------------------------------


class TestListingAndFailures:
    def test_list_voices_is_read_only(self, transport) -> None:
        transport.queue.append(
            _catalog({"name": "Sam", "voice_id": "clone_1"},
                     {"name": "Ada", "voice_id": "clone_2"})
        )

        result = AI33TTS().execute({"operation": "list_voices"})

        assert result.success, result.error
        assert result.data["count"] == 2
        assert result.data["voices"][1]["name"] == "Ada"
        assert transport.posts() == []
        assert transport.calls[0]["allow_redirects"] is False

    def test_generation_rate_limit_is_not_retried(self, transport) -> None:
        transport.queue.append(FakeResponse(status_code=429, content=b"slow down"))

        result = AI33TTS().execute({"text": "Hi.", "voice_id": "clone_42"})

        assert not result.success
        assert "429" in result.error
        assert len(transport.posts()) == 1

    def test_generation_redirect_is_refused(self, transport) -> None:
        transport.queue.append(FakeResponse(status_code=307, content=b"moved"))

        result = AI33TTS().execute({"text": "Hi.", "voice_id": "clone_42"})

        assert not result.success
        assert "redirect refused" in result.error
        assert len(transport.posts()) == 1

    def test_post_error_redacts_the_token(self, transport) -> None:
        transport.queue.append(
            FakeResponse(
                status_code=500,
                content=f"upstream rejected xi-api-key: {TOKEN}".encode("utf-8"),
            )
        )

        result = AI33TTS().execute({"text": "Hi.", "voice_id": "clone_42"})

        assert not result.success
        assert "[redacted]" in result.error
        assert TOKEN not in result.error
        assert len(transport.posts()) == 1

    def test_transport_error_is_reported_once(self, transport) -> None:
        transport.queue.append(ConnectionError(f"reset with {TOKEN}"))

        result = AI33TTS().execute({"text": "Hi.", "voice_id": "clone_42"})

        assert not result.success
        assert TOKEN not in result.error
        assert len(transport.posts()) == 1

    def test_rejected_task_reports_provider_message(self, transport) -> None:
        transport.queue.append(
            FakeResponse(
                payload={
                    "success": False,
                    "message": f"quota exceeded for {TOKEN}",
                }
            )
        )

        result = AI33TTS().execute({"text": "Hi.", "voice_id": "clone_42"})

        assert not result.success
        assert "quota exceeded" in result.error
        assert TOKEN not in result.error
        assert len(transport.posts()) == 1
