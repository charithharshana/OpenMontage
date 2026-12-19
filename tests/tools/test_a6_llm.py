"""Offline contract tests for the optional A6 LLM provider and selector.

The transport is faked (no network, no credentials). Coverage is split at the
public boundaries the rest of the module uses:

- discovery/selection through the registry, ``llm_selector``, and provider pins
- request/result/model handling, including usage metadata and output files
- error redaction, no redirect forwarding, and no duplicate POST submission
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import pytest

from lib import provider_preferences as prefs
from lib.pipeline_loader import get_stage_tools, load_pipeline
from tools.base_tool import ToolResult, ToolStatus
from tools.text.a6_llm import (
    BASE_ENV,
    DEFAULT_CHAT_MODEL,
    ENDPOINT_PATH,
    MODELS_ENDPOINT_PATH,
    MAX_TIMEOUT_SECONDS,
    MODEL_ENV,
    TOKEN_ENV,
    A6LLM,
)
from tools.text.llm_selector import LLMSelector

TOKEN = "a6-test-token-123"
MODEL = "a6-chat-test"
ENDPOINT = "https://api.a6api.vip" + ENDPOINT_PATH

COMPLETION = {
    "id": "chatcmpl-test",
    "model": MODEL,
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "Hello from A6."},
            "finish_reason": "stop",
        }
    ],
    "usage": {
        "prompt_tokens": 5,
        "completion_tokens": 4,
        "total_tokens": 9,
        "prompt_tokens_details": {"cached_tokens": 0},
    },
}


class FakeResponse:
    def __init__(
        self,
        payload: Any = None,
        *,
        status_code: int = 200,
        text: str = "",
        json_error: Exception | None = None,
    ) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = text or ("response" if payload is not None else "")
        self._json_error = json_error

    def json(self) -> Any:
        if self._json_error is not None:
            raise self._json_error
        return self._payload


@pytest.fixture
def fake_requests(monkeypatch):
    calls: list[dict[str, Any]] = []
    queue: list[Any] = []

    def fake_request(method: str, url: str, **kwargs: Any):
        calls.append({"method": method, "url": url, **kwargs})
        if not queue:
            raise AssertionError(f"Unexpected {method} to {url}")
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    import requests

    monkeypatch.setattr(requests, "post", lambda url, **kwargs: fake_request("POST", url, **kwargs))
    monkeypatch.setattr(requests, "get", lambda url, **kwargs: fake_request("GET", url, **kwargs))
    return SimpleNamespace(calls=calls, queue=queue)


@pytest.fixture(autouse=True)
def a6_environment(monkeypatch):
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    monkeypatch.setenv(MODEL_ENV, MODEL)
    monkeypatch.delenv(BASE_ENV, raising=False)
    monkeypatch.delenv(prefs.LLM_ENV_VAR, raising=False)
    return monkeypatch


class _StubLLM:
    def __init__(
        self,
        name: str,
        provider: str,
        *,
        status: ToolStatus = ToolStatus.AVAILABLE,
    ) -> None:
        self.name = name
        self.provider = provider
        self.capability = "text_generation"
        self._status = status
        self.input_schema = {
            "type": "object",
            "properties": {"prompt": {}, "model": {}},
        }
        self.calls: list[dict[str, Any]] = []

    def get_status(self) -> ToolStatus:
        return self._status

    def get_info(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "provider": self.provider,
            "capability": self.capability,
            "agent_skills": [],
            "best_for": [],
            "supports": {},
            "usage_location": None,
        }

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        return 0.0

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        self.calls.append(dict(inputs))
        return ToolResult(
            success=True, data={"text": "stub", "selected_tool": self.name}
        )


class _Score:
    def __init__(self, tool: _StubLLM) -> None:
        self.provider = tool.provider
        self.tool_name = tool.name

    def explain(self) -> str:
        return f"{self.tool_name} ({self.provider})"

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool_name": self.tool_name,
            "provider": self.provider,
            "weighted_score": 1.0,
        }


def _selector(monkeypatch, tools):
    selector = LLMSelector()
    monkeypatch.setattr(selector, "_providers", lambda: list(tools))
    return selector


def _rank(monkeypatch, tools):
    scores = [_Score(tool) for tool in tools]
    monkeypatch.setattr(
        "lib.scoring.rank_providers", lambda candidates, ctx: scores
    )


# ---------------------------------------------------------------------------
# Discovery and selection
# ---------------------------------------------------------------------------


class TestDiscovery:
    def test_registry_discovers_the_llm_family(self):
        from tools.tool_registry import registry

        registry.discover()
        names = {tool.name for tool in registry.get_by_capability("text_generation")}

        assert {"a6_llm", "llm_selector"} <= names
        info = registry.get("a6_llm").get_info()
        assert info["capability"] == "text_generation"
        assert info["provider"] == "a6"
        assert info["runtime"] == "api"

    def test_script_stage_exposes_the_selector_to_preflight(self):
        manifest = load_pipeline("animated-explainer")
        assert "llm_selector" in get_stage_tools(manifest, "script")


class TestSelection:
    def test_selector_returns_provider_text_and_selected_tool(self, fake_requests):
        fake_requests.queue.append(FakeResponse(COMPLETION))

        result = LLMSelector().execute({"prompt": "Write a tagline."})

        assert result.success, result.error
        assert result.data["selected_tool"] == "a6_llm"
        assert result.data["selected_provider"] == "a6"
        assert result.data["text"] == "Hello from A6."

    def test_model_route_selects_a6_and_is_forwarded(self, fake_requests):
        fake_requests.queue.append(FakeResponse(COMPLETION))

        result = LLMSelector().execute(
            {"prompt": "Write a tagline.", "model": "caller-chosen-model"}
        )

        assert result.success, result.error
        assert result.data["selected_tool"] == "a6_llm"
        assert fake_requests.calls[0]["json"]["model"] == "caller-chosen-model"

    def test_llm_pin_wins_over_ranking(self, monkeypatch):
        monkeypatch.setenv(prefs.LLM_ENV_VAR, "a6")
        a6 = _StubLLM("a6_llm", "a6")
        other = _StubLLM("other_llm", "other")
        selector = _selector(monkeypatch, [a6, other])
        _rank(monkeypatch, [other, a6])

        result = selector.execute({"prompt": "Write a tagline."})

        assert result.success, result.error
        assert result.data["selected_tool"] == "a6_llm"
        assert other.calls == []
        assert prefs.LLM_ENV_VAR in result.data["selection_reason"]

    def test_llm_pin_fails_closed_when_provider_missing(self, monkeypatch):
        monkeypatch.setenv(prefs.LLM_ENV_VAR, "a6")
        other = _StubLLM("other_llm", "other")
        selector = _selector(monkeypatch, [other])
        _rank(monkeypatch, [other])

        result = selector.execute({"prompt": "Write a tagline."})

        assert not result.success
        assert "no installed tool provides it" in result.error
        assert "No fallback provider was used" in result.error
        assert other.calls == []

    def test_explicit_route_beats_llm_pin(self, monkeypatch):
        monkeypatch.setenv(prefs.LLM_ENV_VAR, "a6")
        a6 = _StubLLM("a6_llm", "a6")
        other = _StubLLM("other_llm", "other")
        selector = _selector(monkeypatch, [a6, other])
        _rank(monkeypatch, [a6, other])

        result = selector.execute(
            {"prompt": "Write a tagline.", "preferred_provider": "other"}
        )

        assert result.success, result.error
        assert result.data["selected_tool"] == "other_llm"
        assert a6.calls == []

    def test_rank_operation_ignores_llm_pin(self, monkeypatch):
        monkeypatch.setenv(prefs.LLM_ENV_VAR, "a6")
        other = _StubLLM("other_llm", "other")
        selector = _selector(monkeypatch, [other])
        _rank(monkeypatch, [other])

        result = selector.execute(
            {"prompt": "Write a tagline.", "operation": "rank"}
        )

        assert result.success, result.error
        assert [item["tool_name"] for item in result.data["rankings"]] == [
            "other_llm"
        ]


# ---------------------------------------------------------------------------
# Request, result, and model
# ---------------------------------------------------------------------------


class TestRequestAndResult:
    def test_lists_only_live_chat_models_without_exposing_the_token(self, fake_requests):
        fake_requests.queue.append(FakeResponse({"data": [
            {"id": "chat-one", "name": "Chat One", "supported_endpoint_types": ["openai"]},
            {"id": "image-only", "supported_endpoint_types": ["image-generation"]},
            {"id": "missing-endpoints"},
            {"id": "chat-two", "supported_endpoint_types": "chat.completions"},
        ]}))

        models = A6LLM().list_models()

        assert models == [{"id": "chat-one", "name": "Chat One"}, {"id": "chat-two", "name": "chat-two"}]
        assert len(fake_requests.calls) == 1
        call = fake_requests.calls[0]
        assert call["method"] == "GET"
        assert call["url"] == "https://api.a6api.vip" + MODELS_ENDPOINT_PATH
        assert call["allow_redirects"] is False
        assert TOKEN not in str(models)

    def test_translation_catalog_uses_the_ordered_allowlist(self, fake_requests):
        fake_requests.queue.append(FakeResponse({"data": [
            {"id": "deepseek-v4.1-flash-1017", "supported_endpoint_types": ["openai"]},
            {"id": "gemini-3.8-flash", "supported_endpoint_types": ["chat"]},
            {"id": "gemini-3.9-flash", "supported_endpoint_types": ["image-generation"]},
            {"id": "gemini-3.7-flash", "supported_endpoint_types": ["chat.completions"]},
            {"id": "not-allowed", "supported_endpoint_types": ["openai"]},
        ]}))

        models = A6LLM().list_models(translation_only=True)

        assert models == [
            {"id": "gemini-3.8-flash", "name": "Gemini 3.8 Flash"},
            {"id": "gemini-3.7-flash", "name": "Gemini 3.7 Flash"},
            {"id": "deepseek-v4.1-flash-1017", "name": "DeepSeek V4.1 Flash"},
        ]
        assert fake_requests.calls[0]["method"] == "GET"
        assert fake_requests.calls[0]["allow_redirects"] is False

    def test_translation_catalog_refuses_redirects(self, fake_requests):
        fake_requests.queue.append(FakeResponse(status_code=302, text="moved", payload={}))

        with pytest.raises(RuntimeError, match="HTTP 302"):
            A6LLM().list_models(translation_only=True)

        assert len(fake_requests.calls) == 1
        assert fake_requests.calls[0]["allow_redirects"] is False

    def test_posts_one_chat_completion_with_bounded_timeout(self, fake_requests):
        fake_requests.queue.append(FakeResponse(COMPLETION))

        result = A6LLM().execute(
            {
                "prompt": "Write a haiku.",
                "system_prompt": "You are a poet.",
                "temperature": 0.2,
                "max_tokens": 64,
                "timeout_seconds": 10_000,
            }
        )

        assert result.success, result.error
        assert len(fake_requests.calls) == 1
        call = fake_requests.calls[0]
        assert call["url"] == ENDPOINT
        assert call["allow_redirects"] is False
        assert call["timeout"] == MAX_TIMEOUT_SECONDS
        assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
        body = call["json"]
        assert body["model"] == MODEL
        assert body["temperature"] == 0.2
        assert body["max_tokens"] == 64
        assert body["messages"] == [
            {"role": "system", "content": "You are a poet."},
            {"role": "user", "content": "Write a haiku."},
        ]

    def test_result_carries_text_model_and_normalized_usage(self, fake_requests):
        fake_requests.queue.append(FakeResponse(COMPLETION))

        result = A6LLM().execute({"prompt": "Say hello."})

        assert result.success, result.error
        assert result.data["text"] == "Hello from A6."
        assert result.data["model"] == MODEL
        assert result.data["requested_model"] == MODEL
        assert result.data["finish_reason"] == "stop"
        assert result.data["usage"] == {
            "prompt_tokens": 5,
            "completion_tokens": 4,
            "total_tokens": 9,
        }
        assert result.model == MODEL

    def test_input_model_overrides_environment_default(self, fake_requests):
        fake_requests.queue.append(FakeResponse(COMPLETION))

        result = A6LLM().execute(
            {"prompt": "Say hello.", "model": "caller-model"}
        )

        assert result.success, result.error
        assert fake_requests.calls[0]["json"]["model"] == "caller-model"

    def test_default_chat_model_is_used_when_env_model_is_absent(
        self, fake_requests, a6_environment
    ):
        a6_environment.delenv(MODEL_ENV)
        fake_requests.queue.append(
            FakeResponse({**COMPLETION, "model": DEFAULT_CHAT_MODEL})
        )

        result = A6LLM().execute({"prompt": "Say hello."})

        assert result.success, result.error
        assert DEFAULT_CHAT_MODEL == "gpt-6.3-astra"
        assert fake_requests.calls[0]["json"]["model"] == DEFAULT_CHAT_MODEL
        assert result.data["requested_model"] == DEFAULT_CHAT_MODEL
        assert result.data["model"] == DEFAULT_CHAT_MODEL

    def test_default_chat_model_is_used_when_env_model_is_blank(
        self, fake_requests, a6_environment
    ):
        a6_environment.setenv(MODEL_ENV, "   ")
        fake_requests.queue.append(FakeResponse(COMPLETION))

        result = A6LLM().execute({"prompt": "Say hello."})

        assert result.success, result.error
        assert fake_requests.calls[0]["json"]["model"] == DEFAULT_CHAT_MODEL

    def test_environment_model_still_overrides_the_default(self, fake_requests):
        fake_requests.queue.append(FakeResponse(COMPLETION))

        result = A6LLM().execute({"prompt": "Say hello."})

        assert result.success, result.error
        assert fake_requests.calls[0]["json"]["model"] == MODEL

    def test_status_available_with_only_a_token(self, a6_environment):
        a6_environment.delenv(MODEL_ENV)

        assert A6LLM().get_status() == ToolStatus.AVAILABLE

    def test_output_path_writes_text_atomically(self, fake_requests, tmp_path):
        fake_requests.queue.append(FakeResponse(COMPLETION))
        out = tmp_path / "script.txt"

        result = A6LLM().execute(
            {"prompt": "Say hello.", "output_path": str(out)}
        )

        assert result.success, result.error
        assert out.read_text(encoding="utf-8") == "Hello from A6."
        assert result.artifacts == [str(out)]
        assert result.data["output"] == str(out)
        assert not out.with_name(out.name + ".part").exists()


# ---------------------------------------------------------------------------
# Failure, redaction, and no duplicate submission
# ---------------------------------------------------------------------------


class TestFailureHandling:
    def test_missing_token_fails_closed_without_a_request(self, fake_requests, a6_environment):
        a6_environment.delenv(TOKEN_ENV)

        result = A6LLM().execute({"prompt": "Say hello."})

        assert not result.success
        assert TOKEN_ENV in result.error
        assert fake_requests.calls == []
        assert A6LLM().get_status() == ToolStatus.UNAVAILABLE

    def test_missing_optional_model_never_blocks_execution(
        self, fake_requests, a6_environment
    ):
        a6_environment.delenv(MODEL_ENV)
        fake_requests.queue.append(FakeResponse(COMPLETION))

        result = A6LLM().execute({"prompt": "Say hello."})

        assert result.success, result.error
        assert MODEL_ENV not in (result.error or "")
        assert len(fake_requests.calls) == 1

    def test_invalid_base_url_fails_closed_without_a_request(self, fake_requests, a6_environment):
        a6_environment.setenv(BASE_ENV, "ftp://example.invalid")

        result = A6LLM().execute({"prompt": "Say hello."})

        assert not result.success
        assert "http" in result.error.lower()
        assert fake_requests.calls == []

    def test_base_url_with_credentials_is_rejected(self, fake_requests, a6_environment):
        a6_environment.setenv(BASE_ENV, "https://user:pass@example.invalid")

        result = A6LLM().execute({"prompt": "Say hello."})

        assert not result.success
        assert "credentials" in result.error
        assert "pass" not in result.error
        assert fake_requests.calls == []

    def test_redirect_is_not_followed(self, fake_requests):
        fake_requests.queue.append(
            FakeResponse(status_code=302, text="moved", payload={})
        )

        result = A6LLM().execute({"prompt": "Say hello."})

        assert not result.success
        assert "HTTP 302" in result.error
        assert len(fake_requests.calls) == 1
        assert fake_requests.calls[0]["allow_redirects"] is False

    def test_server_error_redacts_the_token_and_does_not_retry(self, fake_requests):
        fake_requests.queue.append(
            FakeResponse(
                status_code=500,
                text=f"upstream rejected Bearer {TOKEN}",
                payload={},
            )
        )

        result = A6LLM().execute({"prompt": "Say hello."})

        assert not result.success
        assert "[redacted]" in result.error
        assert TOKEN not in result.error
        assert len(fake_requests.calls) == 1

    def test_transport_error_redacts_the_token_and_does_not_retry(self, fake_requests):
        fake_requests.queue.append(
            RuntimeError(f"connection reset while sending {TOKEN}")
        )

        result = A6LLM().execute({"prompt": "Say hello."})

        assert not result.success
        assert "[redacted]" in result.error
        assert TOKEN not in result.error
        assert len(fake_requests.calls) == 1

    def test_non_json_response_fails_once(self, fake_requests):
        fake_requests.queue.append(
            FakeResponse(json_error=ValueError("not json"), text="<html>")
        )

        result = A6LLM().execute({"prompt": "Say hello."})

        assert not result.success
        assert len(fake_requests.calls) == 1

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"choices": []},
            {"choices": [{}]},
            {"choices": [{"message": {}}]},
            {"choices": [{"message": {"content": "   "}}]},
            {"choices": [{"message": {"content": 42}}]},
        ],
    )
    def test_malformed_completion_fails_closed(self, fake_requests, payload):
        fake_requests.queue.append(FakeResponse(payload))

        result = A6LLM().execute({"prompt": "Say hello."})

        assert not result.success
        assert len(fake_requests.calls) == 1


# ---------------------------------------------------------------------------
# Provider preference helper
# ---------------------------------------------------------------------------


class TestPreferenceHelper:
    def test_llm_pin_reads_environment(self, monkeypatch):
        monkeypatch.setenv(prefs.LLM_ENV_VAR, " A6 ")

        pin = prefs.llm_pin()

        assert pin is not None
        assert pin.provider == "a6"
        assert pin.env_var == prefs.LLM_ENV_VAR

    def test_llm_pin_reads_checkout_overlay(self, monkeypatch, tmp_path):
        overlay = tmp_path / "preferences.env"
        overlay.write_text(
            "OPENMONTAGE_LLM_PROVIDER=a6\n", encoding="utf-8"
        )
        monkeypatch.setenv(prefs.OVERLAY_ENV_VAR, str(overlay))

        assert prefs.llm_pin().provider == "a6"
        assert prefs.LLM_ENV_VAR not in os.environ

    def test_text_generation_pin_scope_excludes_rank(self):
        assert prefs.pin_applies("text_generation", {"prompt": "Write."})
        assert not prefs.pin_applies(
            "text_generation", {"prompt": "Write.", "operation": "rank"}
        )
        assert not prefs.pin_applies("text_generation", {"prompt": " "})
