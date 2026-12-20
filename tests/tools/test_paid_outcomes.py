from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace

import pytest

from lib.paid_outcomes import (
    PaidOutcomeError,
    PaidOutcomeLedger,
    finish_paid_call,
    paid_post_response,
    paid_post_started,
    reset_current_ledger,
    set_current_ledger,
)
from tools.audio.ai33_tts import AI33TTS, EXPECTED_DEFAULT_VOICE_ID
from tools.graphics.a6_image import A6Image
from tools.text.a6_llm import A6LLM


@pytest.fixture
def outcome_ledger(tmp_path):
    ledger = PaidOutcomeLedger(tmp_path / "paid-outcomes.json")
    token = set_current_ledger(ledger)
    try:
        yield ledger
    finally:
        finish_paid_call()
        reset_current_ledger(token)


def _entries(ledger):
    payload = json.loads(ledger.path.read_text(encoding="utf-8"))
    return list(payload["operations"].values())


@pytest.mark.parametrize(
    ("status", "expected"),
    [(200, "pending"), (299, "pending"), (302, "unknown"), (400, "rejected"), (429, "rejected"), (500, "unknown")],
)
def test_paid_post_status_classification(outcome_ledger, status, expected):
    paid_post_started("a6", "image_generation")
    paid_post_response(status)
    assert _entries(outcome_ledger)[0]["outcome"] == expected
    finish_paid_call()


def test_asgi_to_thread_preserves_paid_outcome_context(outcome_ledger):
    async def exercise():
        def post():
            paid_post_started("a6", "image_generation")
            return outcome_ledger.has_unknown()

        assert await asyncio.to_thread(post) is True

    asyncio.run(exercise())
    assert [entry["outcome"] for entry in _entries(outcome_ledger)] == ["pending"]


def test_validation_and_missing_provider_token_do_not_create_paid_outcome(outcome_ledger, monkeypatch):
    monkeypatch.delenv("AI33_API", raising=False)
    result = AI33TTS().execute({"text": "hello", "voice_id": EXPECTED_DEFAULT_VOICE_ID})
    assert not result.success
    assert not outcome_ledger.path.exists()
    assert outcome_ledger.has_unknown() is False

    monkeypatch.setenv("AI33_API", "test-token")
    result = AI33TTS().execute({"text": "", "voice_id": EXPECTED_DEFAULT_VOICE_ID})
    assert not result.success
    assert not outcome_ledger.path.exists()
    assert outcome_ledger.has_unknown() is False


def test_a6_preflight_url_failure_does_not_create_paid_outcome(outcome_ledger, monkeypatch):
    monkeypatch.setenv("A6_API", "test-token")
    monkeypatch.setenv("A6_CHAT_MODEL", "test-model")
    monkeypatch.setenv("A6_LLM_BASE", "not-a-url")

    def unexpected_post(*args, **kwargs):
        raise AssertionError("preflight failure must not attempt a paid POST")

    monkeypatch.setattr("requests.post", unexpected_post)
    result = A6LLM().execute({"prompt": "hello"})
    assert not result.success
    assert not outcome_ledger.path.exists()
    assert outcome_ledger.has_unknown() is False


def test_ai33_definitive_rejection_does_not_block_restart(outcome_ledger, monkeypatch):
    monkeypatch.setenv("AI33_API", "test-token")

    def reject(*args, **kwargs):
        return SimpleNamespace(status_code=400, headers={}, content=b'{"error":"bad voice"}')

    monkeypatch.setattr("requests.request", reject)
    result = AI33TTS().execute({"text": "hello", "voice_id": EXPECTED_DEFAULT_VOICE_ID})
    assert not result.success
    assert [entry["outcome"] for entry in _entries(outcome_ledger)] == ["rejected"]
    restarted = PaidOutcomeLedger(outcome_ledger.path)
    assert restarted.has_unknown() is False


def test_ai33_redirect_is_unknown_and_durable(outcome_ledger, monkeypatch):
    monkeypatch.setenv("AI33_API", "test-token")
    monkeypatch.setattr(
        "requests.request",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=302, headers={"Location": "https://other.example"}, content=b""
        ),
    )
    result = AI33TTS().execute({"text": "hello", "voice_id": EXPECTED_DEFAULT_VOICE_ID})
    assert not result.success
    assert [entry["outcome"] for entry in _entries(outcome_ledger)] == ["unknown"]
    assert PaidOutcomeLedger(outcome_ledger.path).has_unknown() is True


def test_ai33_invalid_immediate_audio_url_remains_unknown(outcome_ledger, monkeypatch):
    monkeypatch.setenv("AI33_API", "test-token")
    monkeypatch.setattr(
        AI33TTS,
        "_resolve_voice",
        lambda self, inputs, token: ("clone_test", ""),
    )
    monkeypatch.setattr(
        "requests.request",
        lambda *args, **kwargs: SimpleNamespace(
            status_code=200,
            headers={},
            content=json.dumps({
                "success": True,
                "task_id": "task-1",
                "audio_url": "file:///tmp/audio.wav",
            }).encode(),
        ),
    )
    result = AI33TTS().execute({"text": "hello", "voice_id": "clone_test"})
    assert not result.success
    assert [entry["outcome"] for entry in _entries(outcome_ledger)] == ["unknown"]
    assert PaidOutcomeLedger(outcome_ledger.path).has_unknown() is True


def test_ai33_transport_timeout_is_unknown_and_durable(outcome_ledger, monkeypatch):
    monkeypatch.setenv("AI33_API", "test-token")

    def timeout(*args, **kwargs):
        raise TimeoutError("lost response")

    monkeypatch.setattr("requests.request", timeout)
    result = AI33TTS().execute({"text": "hello", "voice_id": EXPECTED_DEFAULT_VOICE_ID})
    assert not result.success
    assert [entry["outcome"] for entry in _entries(outcome_ledger)] == ["unknown"]
    restarted = PaidOutcomeLedger(outcome_ledger.path)
    assert restarted.has_unknown() is True
    restarted.begin("ai33", "voice_generation")


def test_a6_server_error_is_unknown_but_success_resolves(outcome_ledger, monkeypatch, tmp_path):
    monkeypatch.setenv("A6_API", "test-token")
    monkeypatch.setattr(
        "requests.post",
        lambda *args, **kwargs: SimpleNamespace(status_code=500, headers={}, content=b"lost"),
    )
    result = A6Image().execute({"prompt": "kite", "output_path": str(tmp_path / "x.png")})
    assert not result.success
    assert [entry["outcome"] for entry in _entries(outcome_ledger)] == ["unknown"]
    assert PaidOutcomeLedger(outcome_ledger.path).has_unknown() is True


def test_a6_chat_completion_tracks_actual_post_not_validation(outcome_ledger, monkeypatch):
    monkeypatch.setenv("A6_API", "test-token")
    monkeypatch.setenv("A6_CHAT_MODEL", "test-model")
    monkeypatch.delenv("A6_BASE_URL", raising=False)

    def lost(*args, **kwargs):
        raise TimeoutError("lost response")

    monkeypatch.setattr("requests.post", lost)
    result = A6LLM().execute({"prompt": "hello"})
    assert not result.success
    entries = _entries(outcome_ledger)
    assert [(entry["provider"], entry["operation"], entry["outcome"]) for entry in entries] == [
        ("a6", "text_generation", "unknown")
    ]
    assert PaidOutcomeLedger(outcome_ledger.path).has_unknown() is True


def test_accepted_image_download_failure_does_not_become_unknown(outcome_ledger, monkeypatch, tmp_path):
    monkeypatch.setenv("A6_API", "test-token")
    responses = iter([
        SimpleNamespace(
            status_code=200,
            headers={},
            content=json.dumps({"data": [{"url": "https://cdn.example/image.png"}]}).encode(),
        ),
        SimpleNamespace(status_code=503, headers={}, content=b"download failed"),
    ])
    monkeypatch.setattr("requests.post", lambda *args, **kwargs: next(responses))
    monkeypatch.setattr("requests.get", lambda *args, **kwargs: next(responses))
    result = A6Image().execute({"prompt": "kite", "output_path": str(tmp_path / "x.png")})
    assert not result.success
    assert "download failed" in result.error
    assert [entry["outcome"] for entry in _entries(outcome_ledger)] == ["resolved"]
    assert PaidOutcomeLedger(outcome_ledger.path).has_unknown() is False


def test_clone_creation_transport_failure_is_unknown_but_remains_separately_gated(outcome_ledger, monkeypatch, tmp_path):
    monkeypatch.setenv("AI33_API", "test-token")
    reference = tmp_path / "voice.mp3"
    reference.write_bytes(b"ID3\x04\x00\x00\x00openmontage-audio")

    def lost(*args, **kwargs):
        raise TimeoutError("lost clone response")

    monkeypatch.setattr("requests.request", lost)
    result = AI33TTS().execute({
        "operation": "create_clone",
        "confirm_clone_creation": True,
        "voice_name": "Test clone",
        "reference_audio_path": str(reference),
    })
    assert not result.success
    assert [entry["outcome"] for entry in _entries(outcome_ledger)] == ["unknown"]
    assert PaidOutcomeLedger(outcome_ledger.path).has_unknown() is True


def test_unreadable_ledger_fails_closed(tmp_path):
    path = tmp_path / "paid-outcomes.json"
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(PaidOutcomeError, match="unreadable"):
        PaidOutcomeLedger(path)


def test_pending_marker_is_written_before_transport(outcome_ledger, monkeypatch, tmp_path):
    monkeypatch.setenv("A6_API", "test-token")
    observed = []

    def inspect(*args, **kwargs):
        observed.extend(_entries(outcome_ledger))
        encoded = base64.b64encode(b"png").decode("ascii")
        return SimpleNamespace(
            status_code=200,
            headers={},
            content=json.dumps({"data": [{"b64_json": encoded}]}).encode(),
        )

    monkeypatch.setattr("requests.post", inspect)
    result = A6Image().execute({"prompt": "kite", "output_path": str(tmp_path / "x.png")})
    assert result.success, result.error
    assert observed[0]["outcome"] == "pending"
    assert _entries(outcome_ledger)[0]["outcome"] == "resolved"
    assert PaidOutcomeLedger(outcome_ledger.path).has_unknown() is False
