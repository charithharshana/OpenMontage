"""Offline contract tests for the A6 image provider.

The default route is GPT Image 2.5/2.6 on the A6 media host. The experimental
``nano-banana-3`` route uses the A6 chat-completions endpoint and normalizes only
the image result forms documented on the tool.

No network, no credentials: ``requests.post``/``requests.get`` are replaced
with a fake transport. Coverage follows the public boundaries:

- discovery through the registry and ``image_selector`` compatibility
- interface: strict model allowlist, quote-required pricing, status
- request: fixed HTTPS hosts, minimal JSON body, single-image edit multipart
- file: atomic output, base64 and URL parsing, HTTPS-only downloads
- failures: redirects refused, one POST only, token redaction, text-only replies
"""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest

from tools.base_tool import ToolStatus
from tools.graphics import a6_image
from tools.graphics.a6_image import (
    ALLOWED_MODELS,
    CHAT_BASE,
    CHAT_COMPLETIONS_PATH,
    DEFAULT_MODEL,
    GENERATIONS_PATH,
    EDITS_PATH,
    MEDIA_BASE,
    NANO_BANANA_MODEL,
    A6Image,
)
from tools.provider_pricing import PriceQuoteRequired
from tools.tool_registry import ToolRegistry

TOKEN = "a6-image-test-token-9f3c"
PNG_BYTES = b"\x89PNG\r\n\x1a\nopenmontage-test-image"
PNG_B64 = base64.b64encode(PNG_BYTES).decode("ascii")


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
    """A queue of responses shared by the generation POST and download GET."""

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

    def post(self, url: str, **kwargs: Any):
        return self._next("POST", url, kwargs)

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
    monkeypatch.setattr(requests, "post", fake.post)
    monkeypatch.setattr(requests, "get", fake.get)
    return fake


@pytest.fixture(autouse=True)
def a6_environment(monkeypatch):
    monkeypatch.setenv(a6_image.TOKEN_ENV, TOKEN)
    return monkeypatch


def _ok_generation(**extra: Any) -> FakeResponse:
    payload = {"data": [{"b64_json": PNG_B64}], **extra}
    return FakeResponse(
        payload=payload,
        headers={"X-Oneapi-Request-Id": "req-a6-image-1"},
    )


def _nb3_response(content: Any = None, **extra: Any) -> FakeResponse:
    """A chat-completions reply whose assistant message carries image data."""
    message = {
        "role": "assistant",
        "content": content,
        "images": [{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PNG_B64}"}}],
    }
    payload = {
        "id": "chatcmpl-nb3",
        "model": NANO_BANANA_MODEL,
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
        **extra,
    }
    return FakeResponse(
        payload=payload,
        headers={"X-Oneapi-Request-Id": "req-a6-nb3-1"},
    )


class _OtherImage:
    name = "other_image"
    provider = "other"
    capability = "image_generation"
    input_schema = {
        "type": "object",
        "properties": {"prompt": {}, "model": {"enum": ["other-model"]}},
    }
    supports = {"image_edit": True}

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
        return 0.01

    def execute(self, inputs: dict[str, Any]):
        raise AssertionError("the stub provider must not execute")


# ---------------------------------------------------------------------------
# Discovery and selection
# ---------------------------------------------------------------------------


class TestDiscovery:
    def test_register_module_registers_a6_image(self) -> None:
        registry = ToolRegistry()
        assert registry.register_module(a6_image) == ["a6_image"]

        tool = registry.get("a6_image")
        assert tool is not None
        assert tool.provider == "a6"
        assert tool.capability == "image_generation"

    def test_full_registry_discovers_a6_image(self) -> None:
        from tools.tool_registry import registry

        registry.discover()
        names = {tool.name for tool in registry.get_by_capability("image_generation")}
        assert "a6_image" in names

        info = registry.get("a6_image").get_info()
        assert info["provider"] == "a6"
        assert info["runtime"] == "api"

    def test_image_selector_route_selects_a6_and_writes_output(
        self, monkeypatch, transport, tmp_path
    ) -> None:
        from tools.graphics.image_selector import ImageSelector

        transport.queue.append(_ok_generation())
        selector = ImageSelector()
        monkeypatch.setattr(
            selector, "_providers", lambda: [A6Image(), _OtherImage()]
        )
        out = tmp_path / "shot.png"

        result = selector.execute(
            {"prompt": "a kite over the ocean", "preferred_provider": "a6",
             "output_path": str(out)}
        )

        assert result.success, result.error
        assert result.data["selected_tool"] == "a6_image"
        assert result.data["selected_provider"] == "a6"
        assert out.read_bytes() == PNG_BYTES
        assert len(transport.posts()) == 1

    def test_model_route_is_forwarded_and_filters_other_providers(
        self, monkeypatch, transport, tmp_path
    ) -> None:
        from tools.graphics.image_selector import ImageSelector

        transport.queue.append(_ok_generation())
        selector = ImageSelector()
        monkeypatch.setattr(
            selector, "_providers", lambda: [A6Image(), _OtherImage()]
        )

        result = selector.execute(
            {"prompt": "a kite", "model": "gpt-image-2.5",
             "output_path": str(tmp_path / "shot.png")}
        )

        assert result.success, result.error
        assert result.data["selected_tool"] == "a6_image"
        body = json.loads(transport.posts()[0]["data"].decode("utf-8"))
        assert body["model"] == "gpt-image-2.5"

    def test_nano_banana_model_route_selects_a6_chat_route(
        self, monkeypatch, transport, tmp_path
    ) -> None:
        from tools.graphics.image_selector import ImageSelector

        transport.queue.append(_nb3_response())
        selector = ImageSelector()
        monkeypatch.setattr(
            selector, "_providers", lambda: [A6Image(), _OtherImage()]
        )
        out = tmp_path / "shot.png"

        result = selector.execute(
            {"prompt": "a chrome banana", "model": NANO_BANANA_MODEL,
             "output_path": str(out)}
        )

        assert result.success, result.error
        assert result.data["selected_tool"] == "a6_image"
        call = transport.posts()[0]
        assert call["url"] == CHAT_BASE + CHAT_COMPLETIONS_PATH
        assert json.loads(call["data"].decode("utf-8")) == {
            "model": NANO_BANANA_MODEL,
            "messages": [{"role": "user", "content": "a chrome banana"}],
        }
        assert out.read_bytes() == PNG_BYTES

    def test_image_pin_routes_to_a6(self, monkeypatch, transport, tmp_path) -> None:
        from lib import provider_preferences as prefs
        from tools.graphics.image_selector import ImageSelector

        monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
        transport.queue.append(_ok_generation())
        selector = ImageSelector()
        monkeypatch.setattr(
            selector, "_providers", lambda: [A6Image(), _OtherImage()]
        )

        result = selector.execute(
            {"prompt": "a kite", "output_path": str(tmp_path / "shot.png")}
        )

        assert result.success, result.error
        assert result.data["selected_tool"] == "a6_image"
        assert prefs.IMAGE_ENV_VAR in result.data["selection_reason"]


# ---------------------------------------------------------------------------
# Interface
# ---------------------------------------------------------------------------


class TestInterface:
    def test_fixed_https_host_and_strict_model_ids(self) -> None:
        assert MEDIA_BASE == "https://media.a6api.net"
        assert CHAT_BASE == "https://api.a6api.vip"
        assert CHAT_COMPLETIONS_PATH == "/v1/chat/completions"
        assert ALLOWED_MODELS == [
            "gpt-image-2.5",
            "gpt-image-2.5-flare",
            "gpt-image-2.5-sunburst",
            "gpt-image-2.6-flare",
            "gpt-image-2.6-sunburst",
        ]
        assert NANO_BANANA_MODEL == "nano-banana-3"
        schema = A6Image().input_schema
        assert schema["properties"]["model"]["enum"] == [
            *ALLOWED_MODELS,
            NANO_BANANA_MODEL,
        ]
        assert schema["properties"]["model"]["default"] == DEFAULT_MODEL
        assert schema["required"] == ["prompt"]

    def test_status_requires_a6_api(self, a6_environment) -> None:
        assert A6Image().get_status() == ToolStatus.AVAILABLE
        a6_environment.delenv(a6_image.TOKEN_ENV)
        assert A6Image().get_status() == ToolStatus.UNAVAILABLE

    def test_cost_is_quote_required_and_never_invented(self) -> None:
        tool = A6Image()
        with pytest.raises(PriceQuoteRequired):
            tool.estimate_cost({"prompt": "x"})
        dry = tool.dry_run({"prompt": "x"})
        assert dry["cost_status"] == "quote_required"
        assert dry["estimated_cost_usd"] is None

    @pytest.mark.parametrize("model", ["gpt-image-2.6", "chat-model", "nano-banana-3-ultra"])
    def test_non_allowlisted_models_fail_before_any_request(
        self, transport, model, tmp_path
    ) -> None:
        result = A6Image().execute(
            {"prompt": "x", "model": model, "output_path": str(tmp_path / "x.png")}
        )

        assert not result.success
        assert transport.posts() == []

    def test_missing_token_fails_closed(self, transport, a6_environment, tmp_path) -> None:
        a6_environment.delenv(a6_image.TOKEN_ENV)

        result = A6Image().execute(
            {"prompt": "x", "output_path": str(tmp_path / "x.png")}
        )

        assert not result.success
        assert "A6_API" in result.error
        assert transport.calls == []

    def test_unsupported_reference_fields_are_refused(self, transport, tmp_path) -> None:
        result = A6Image().execute(
            {"prompt": "x", "image_urls": ["https://example.com/a.png"],
             "output_path": str(tmp_path / "x.png")}
        )

        assert not result.success
        assert "single local image_path" in result.error
        assert transport.calls == []


# ---------------------------------------------------------------------------
# Request and file handling
# ---------------------------------------------------------------------------


class TestRequest:
    def test_generation_posts_once_with_minimal_body(self, transport, tmp_path) -> None:
        transport.queue.append(_ok_generation())
        out = tmp_path / "shot.png"

        result = A6Image().execute({"prompt": "a red kite", "output_path": str(out)})

        assert result.success, result.error
        assert len(transport.posts()) == 1
        call = transport.posts()[0]
        assert call["url"] == MEDIA_BASE + GENERATIONS_PATH
        assert call["allow_redirects"] is False
        assert call["timeout"] == 300
        assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
        assert call["headers"]["Content-Type"] == "application/json"
        body = json.loads(call["data"].decode("utf-8"))
        assert body == {
            "model": DEFAULT_MODEL,
            "prompt": "a red kite",
            "size": "1280x720",
            "quality": "high",
            "n": 1,
        }
        assert result.data["mode"] == "generate"
        assert result.data["request_id"] == "req-a6-image-1"
        assert result.data["images_generated"] == 1

    def test_edit_posts_one_image_part_to_edits(self, transport, tmp_path) -> None:
        reference = tmp_path / "ref.png"
        reference.write_bytes(PNG_BYTES)
        transport.queue.append(_ok_generation())
        out = tmp_path / "edited.png"

        result = A6Image().execute(
            {
                "prompt": "make it dusk",
                "model": "gpt-image-2.5-flare",
                "image_path": str(reference),
                "output_path": str(out),
            }
        )

        assert result.success, result.error
        assert len(transport.posts()) == 1
        call = transport.posts()[0]
        assert call["url"] == MEDIA_BASE + EDITS_PATH
        assert call["allow_redirects"] is False
        assert call["headers"]["Content-Type"].startswith("multipart/form-data; boundary=")
        body = call["data"]
        assert body.count(b'name="image"') == 1
        assert b'name="model"' in body and b"gpt-image-2.5-flare" in body
        assert b'name="prompt"' in body and b"make it dusk" in body
        assert b'name="n"' in body
        assert b'name="size"' in body and b"1280x720" in body
        assert PNG_BYTES in body
        assert result.data["mode"] == "edit"
        assert out.read_bytes() == PNG_BYTES

    def test_output_reports_unquoted_cost(self, transport, tmp_path) -> None:
        transport.queue.append(_ok_generation())

        result = A6Image().execute(
            {"prompt": "x", "output_path": str(tmp_path / "x.png")}
        )

        assert result.success, result.error
        assert result.cost_usd is None
        assert result.data["cost_status"] == "unquoted"

    def test_url_response_downloads_over_https_without_token(
        self, transport, tmp_path
    ) -> None:
        url = "https://cdn.a6api.net/out/shot.png"
        transport.queue.append(FakeResponse(payload={"data": [{"url": url}]}))
        transport.queue.append(FakeResponse(content=PNG_BYTES))
        out = tmp_path / "shot.png"

        result = A6Image().execute({"prompt": "x", "output_path": str(out)})

        assert result.success, result.error
        download = transport.gets()[0]
        assert download["url"] == url
        assert download["allow_redirects"] is False
        assert "Authorization" not in download["headers"]
        assert out.read_bytes() == PNG_BYTES
        assert not out.with_name(out.name + ".part").exists()

    def test_http_download_url_is_refused_without_a_get(self, transport, tmp_path) -> None:
        transport.queue.append(
            FakeResponse(payload={"data": [{"url": "http://cdn.example/shot.png"}]})
        )

        result = A6Image().execute(
            {"prompt": "x", "output_path": str(tmp_path / "x.png")}
        )

        assert not result.success
        assert "https" in result.error
        assert transport.gets() == []
        assert len(transport.posts()) == 1

    def test_redirected_download_is_refused(self, transport, tmp_path) -> None:
        transport.queue.append(
            FakeResponse(payload={"data": [{"url": "https://cdn.example/shot.png"}]})
        )
        transport.queue.append(FakeResponse(status_code=302, content=b"moved"))

        result = A6Image().execute(
            {"prompt": "x", "output_path": str(tmp_path / "x.png")}
        )

        assert not result.success
        assert "redirect refused" in result.error
        assert len(transport.gets()) == 1


# ---------------------------------------------------------------------------
# Failures: no duplicate submission, redirects, redaction
# ---------------------------------------------------------------------------


class TestFailures:
    def test_server_error_is_not_retried_and_redacts_the_token(
        self, transport, tmp_path
    ) -> None:
        transport.queue.append(
            FakeResponse(
                status_code=500,
                content=f"upstream rejected Bearer {TOKEN}".encode("utf-8"),
            )
        )

        result = A6Image().execute(
            {"prompt": "x", "output_path": str(tmp_path / "x.png")}
        )

        assert not result.success
        assert "HTTP 500" in result.error
        assert "[redacted]" in result.error
        assert TOKEN not in result.error
        assert len(transport.posts()) == 1

    def test_redirect_is_not_followed_and_single_post(
        self, transport, tmp_path
    ) -> None:
        transport.queue.append(FakeResponse(status_code=302, content=b"moved"))

        result = A6Image().execute(
            {"prompt": "x", "output_path": str(tmp_path / "x.png")}
        )

        assert not result.success
        assert "HTTP 302" in result.error
        assert len(transport.posts()) == 1
        assert transport.posts()[0]["allow_redirects"] is False

    def test_transport_error_is_reported_once(self, transport, tmp_path) -> None:
        transport.queue.append(ConnectionError(f"reset with {TOKEN}"))

        result = A6Image().execute(
            {"prompt": "x", "output_path": str(tmp_path / "x.png")}
        )

        assert not result.success
        assert TOKEN not in result.error
        assert len(transport.posts()) == 1

    def test_malformed_response_fails_without_retry(self, transport, tmp_path) -> None:
        transport.queue.append(FakeResponse(content=b"<html>not json"))

        result = A6Image().execute(
            {"prompt": "x", "output_path": str(tmp_path / "x.png")}
        )

        assert not result.success
        assert len(transport.posts()) == 1
        assert not (tmp_path / "x.png").exists()

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"data": []},
            {"data": [{}]},
            {"data": [{"b64_json": "%%%not-base64%%%"}]},
            {"data": [{"b64_json": ""}]},
        ],
    )
    def test_response_without_image_bytes_fails_closed(
        self, transport, payload, tmp_path
    ) -> None:
        transport.queue.append(FakeResponse(payload=payload))

        result = A6Image().execute(
            {"prompt": "x", "output_path": str(tmp_path / "x.png")}
        )

        assert not result.success
        assert len(transport.posts()) == 1
        assert not (tmp_path / "x.png").exists()


# ---------------------------------------------------------------------------
# Experimental nano-banana-3 chat route
# ---------------------------------------------------------------------------


class TestNanoBananaChatRoute:
    def test_chat_route_posts_one_minimal_completion(self, transport, tmp_path) -> None:
        transport.queue.append(_nb3_response("Here is your image."))
        out = tmp_path / "nb3.png"

        result = A6Image().execute(
            {"prompt": "a chrome banana", "model": NANO_BANANA_MODEL,
             "output_path": str(out)}
        )

        assert result.success, result.error
        assert len(transport.posts()) == 1
        call = transport.posts()[0]
        assert call["url"] == CHAT_BASE + CHAT_COMPLETIONS_PATH
        assert call["url"] != MEDIA_BASE + GENERATIONS_PATH
        assert call["allow_redirects"] is False
        assert call["timeout"] == 300
        assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
        assert call["headers"]["Content-Type"] == "application/json"
        assert json.loads(call["data"].decode("utf-8")) == {
            "model": NANO_BANANA_MODEL,
            "messages": [{"role": "user", "content": "a chrome banana"}],
        }
        assert out.read_bytes() == PNG_BYTES
        assert result.data["mode"] == "chat_generate"
        assert result.data["route"] == "chat_completions"
        assert result.data["requested_model"] == NANO_BANANA_MODEL
        assert result.data["request_id"] == "req-a6-nb3-1"
        assert result.data["cost_status"] == "unquoted"

    def test_message_images_url_is_downloaded_without_auth(
        self, transport, tmp_path
    ) -> None:
        url = "https://cdn.a6api.net/out/nb3.png"
        payload = {
            "model": NANO_BANANA_MODEL,
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "done",
                        "images": [{"type": "image_url", "image_url": {"url": url}}],
                    }
                }
            ],
        }
        transport.queue.append(FakeResponse(payload=payload))
        transport.queue.append(FakeResponse(content=PNG_BYTES))
        out = tmp_path / "nb3.png"

        result = A6Image().execute(
            {"prompt": "x", "model": NANO_BANANA_MODEL, "output_path": str(out)}
        )

        assert result.success, result.error
        download = transport.gets()[0]
        assert download["url"] == url
        assert download["allow_redirects"] is False
        assert "Authorization" not in download["headers"]
        assert out.read_bytes() == PNG_BYTES

    def test_inline_content_image_part_is_accepted(self, transport, tmp_path) -> None:
        payload = {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "text", "text": "here"},
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/png;base64,{PNG_B64}"
                                },
                            },
                        ],
                    }
                }
            ]
        }
        transport.queue.append(FakeResponse(payload=payload))
        out = tmp_path / "nb3.png"

        result = A6Image().execute(
            {"prompt": "x", "model": NANO_BANANA_MODEL, "output_path": str(out)}
        )

        assert result.success, result.error
        assert out.read_bytes() == PNG_BYTES
        assert transport.gets() == []

    def test_message_content_data_url_is_accepted(self, transport, tmp_path) -> None:
        data_url = f"data:image/png;base64,{PNG_B64}"
        payload = {
            "choices": [{"message": {"role": "assistant", "content": data_url}}]
        }
        transport.queue.append(FakeResponse(payload=payload))
        out = tmp_path / "nb3.png"

        result = A6Image().execute(
            {"prompt": "x", "model": NANO_BANANA_MODEL, "output_path": str(out)}
        )

        assert result.success, result.error
        assert out.read_bytes() == PNG_BYTES

    @pytest.mark.parametrize(
        "payload",
        [
            {"choices": []},
            {"choices": [{}]},
            {"choices": [{"message": {"role": "assistant", "content": "no image here"}}]},
            {"choices": [{"message": {"role": "assistant", "content": None}}]},
            {"choices": [{"message": {"role": "assistant"}}]},
            {"choices": [{"message": {"content": [{"type": "text", "text": "hi"}]}}]},
            {
                "choices": [
                    {
                        "message": {
                            "content": [
                                {"type": "image_url", "image_url": {"url": "data:text/plain;base64,aGk="}}
                            ]
                        }
                    }
                ]
            },
            {"id": "chatcmpl-nb3", "model": NANO_BANANA_MODEL},
        ],
    )
    def test_text_only_or_malformed_reply_fails_before_file_output(
        self, transport, payload, tmp_path
    ) -> None:
        transport.queue.append(FakeResponse(payload=payload))
        out = tmp_path / "nb3.png"

        result = A6Image().execute(
            {"prompt": "x", "model": NANO_BANANA_MODEL, "output_path": str(out)}
        )

        assert not result.success
        assert out.exists() is False
        assert len(transport.posts()) == 1
        assert transport.gets() == []

    def test_text_only_reply_names_the_text_only_failure(self, transport, tmp_path) -> None:
        transport.queue.append(
            FakeResponse(
                payload={
                    "choices": [
                        {"message": {"role": "assistant", "content": "I cannot draw that."}}
                    ]
                }
            )
        )

        result = A6Image().execute(
            {"prompt": "x", "model": NANO_BANANA_MODEL,
             "output_path": str(tmp_path / "nb3.png")}
        )

        assert not result.success
        assert "text-only" in result.error

    def test_multiple_different_images_fail_closed(self, transport, tmp_path) -> None:
        other = base64.b64encode(b"\x89PNG\r\n\x1a\nother").decode("ascii")
        payload = {
            "choices": [
                {
                    "message": {
                        "images": [
                            {"image_url": {"url": f"data:image/png;base64,{PNG_B64}"}},
                            {"image_url": {"url": f"data:image/png;base64,{other}"}},
                        ]
                    }
                }
            ]
        }
        transport.queue.append(FakeResponse(payload=payload))

        result = A6Image().execute(
            {"prompt": "x", "model": NANO_BANANA_MODEL,
             "output_path": str(tmp_path / "nb3.png")}
        )

        assert not result.success
        assert "multiple" in result.error

    def test_reference_images_are_refused_on_the_chat_route(
        self, transport, tmp_path
    ) -> None:
        reference = tmp_path / "ref.png"
        reference.write_bytes(PNG_BYTES)

        result = A6Image().execute(
            {
                "prompt": "x",
                "model": NANO_BANANA_MODEL,
                "image_path": str(reference),
                "output_path": str(tmp_path / "nb3.png"),
            }
        )

        assert not result.success
        assert "text-to-image only" in result.error
        assert transport.posts() == []

    def test_chat_route_ignores_size_and_quality_inputs(
        self, transport, tmp_path
    ) -> None:
        transport.queue.append(_nb3_response())
        out = tmp_path / "nb3.png"

        result = A6Image().execute(
            {
                "prompt": "x",
                "model": NANO_BANANA_MODEL,
                "size": "1920x1080",
                "quality": "low",
                "output_path": str(out),
            }
        )

        assert result.success, result.error
        body = json.loads(transport.posts()[0]["data"].decode("utf-8"))
        assert "size" not in body and "quality" not in body
        assert "size" not in result.data and "quality" not in result.data

    def test_chat_server_error_redacts_and_does_not_retry(
        self, transport, tmp_path
    ) -> None:
        transport.queue.append(
            FakeResponse(
                status_code=500,
                content=f"gateway rejected Bearer {TOKEN}".encode("utf-8"),
            )
        )

        result = A6Image().execute(
            {"prompt": "x", "model": NANO_BANANA_MODEL,
             "output_path": str(tmp_path / "nb3.png")}
        )

        assert not result.success
        assert "HTTP 500" in result.error
        assert "[redacted]" in result.error
        assert TOKEN not in result.error
        assert len(transport.posts()) == 1

    def test_chat_redirect_is_not_followed(self, transport, tmp_path) -> None:
        transport.queue.append(FakeResponse(status_code=302, content=b"moved"))

        result = A6Image().execute(
            {"prompt": "x", "model": NANO_BANANA_MODEL,
             "output_path": str(tmp_path / "nb3.png")}
        )

        assert not result.success
        assert "HTTP 302" in result.error
        assert len(transport.posts()) == 1
        assert transport.posts()[0]["allow_redirects"] is False

    def test_chat_does_not_send_the_token_to_a_returned_url(
        self, transport, tmp_path
    ) -> None:
        url = "https://third-party.example/nb3.png"
        payload = {"choices": [{"message": {"images": [{"image_url": {"url": url}}]}}]}
        transport.queue.append(FakeResponse(payload=payload))
        transport.queue.append(FakeResponse(content=PNG_BYTES))

        result = A6Image().execute(
            {"prompt": "x", "model": NANO_BANANA_MODEL,
             "output_path": str(tmp_path / "nb3.png")}
        )

        assert result.success, result.error
        download = transport.gets()[0]
        assert download["url"] == url
        assert "Authorization" not in download["headers"]
        assert TOKEN not in json.dumps(download)

    def test_chat_http_image_url_is_refused_without_a_get(
        self, transport, tmp_path
    ) -> None:
        payload = {
            "choices": [
                {
                    "message": {
                        "images": [{"image_url": {"url": "http://cdn.example/nb3.png"}}]
                    }
                }
            ]
        }
        transport.queue.append(FakeResponse(payload=payload))

        result = A6Image().execute(
            {"prompt": "x", "model": NANO_BANANA_MODEL,
             "output_path": str(tmp_path / "nb3.png")}
        )

        assert not result.success
        assert transport.gets() == []
        assert len(transport.posts()) == 1
