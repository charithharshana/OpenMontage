"""Environment provider preferences pinned by capability selectors.

``OPENMONTAGE_IMAGE_PROVIDER`` and ``OPENMONTAGE_TTS_PROVIDER`` pin applicable
generated-image and narration requests to one provider. Explicit routes
(``preferred_tool``, ``hosting_provider``, ``preferred_provider``,
``allowed_providers``, any model field), stock/search requests, and ``rank``
operations keep the existing routing.

A pin never falls back: when the pinned provider is missing or unavailable the
selector fails with a user-facing error and does not call another provider.

Stub providers are injected through ``_providers`` and rankings are patched, so
these tests do not touch the live registry, a checkout overlay, or the network.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

from lib import provider_preferences as prefs
from tools.audio.tts_selector import TTSSelector
from tools.base_tool import ToolResult, ToolStatus
from tools.graphics.image_selector import ImageSelector
from tools.provider_routing import has_explicit_route


class _StubTool:
    """Minimal provider satisfying what both selectors read."""

    def __init__(
        self,
        name: str,
        provider: str,
        *,
        capability: str,
        status: ToolStatus = ToolStatus.AVAILABLE,
        schema: tuple[str, ...] = ("prompt",),
        supports: dict[str, Any] | None = None,
    ) -> None:
        self.name = name
        self.provider = provider
        self.capability = capability
        self._status = status
        self.supports = dict(supports or {})
        self.input_schema = {
            "type": "object",
            "properties": {key: {} for key in schema},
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
            "supports": self.supports,
            "usage_location": None,
        }

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        return 0.0

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        self.calls.append(dict(inputs))
        return ToolResult(success=True, data={})


class _Score:
    def __init__(self, tool: _StubTool) -> None:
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


def _selector(cls, monkeypatch, tools):
    selector = cls()
    monkeypatch.setattr(selector, "_providers", lambda: list(tools))
    return selector


def _rank(monkeypatch, tools):
    scores = [_Score(tool) for tool in tools]
    monkeypatch.setattr(
        "lib.scoring.rank_providers", lambda candidates, ctx: scores
    )


def _image(name="a6_image", provider="a6", **kwargs):
    return _StubTool(name, provider, capability="image_generation", **kwargs)


def _tts(name="ai33_tts", provider="ai33", **kwargs):
    return _StubTool(name, provider, capability="tts", schema=("text",), **kwargs)


def _stock(name="pexels_image", provider="pexels"):
    return _StubTool(
        name, provider, capability="image_generation", schema=("query",)
    )


# ---------------------------------------------------------------------------
# Preference helper
# ---------------------------------------------------------------------------


def test_no_preferences_are_inactive():
    assert prefs.image_pin() is None
    assert prefs.tts_pin() is None
    assert prefs.pin_for("image_generation") is None
    assert prefs.pin_for("tts") is None


def test_environment_pins_are_normalized(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "  A6 ")
    monkeypatch.setenv(prefs.TTS_ENV_VAR, " AI33 ")

    image = prefs.image_pin()
    tts = prefs.tts_pin()
    assert image is not None and image.provider == "a6"
    assert image.env_var == prefs.IMAGE_ENV_VAR
    assert tts is not None and tts.provider == "ai33"
    assert tts.env_var == prefs.TTS_ENV_VAR


def test_overlay_file_supplies_pins_without_touching_environment(
    monkeypatch, tmp_path
):
    overlay = tmp_path / "preferences.env"
    overlay.write_text(
        "# checkout-local, non-secret\n"
        "OPENMONTAGE_IMAGE_PROVIDER=a6\n"
        "OPENMONTAGE_TTS_PROVIDER=ai33\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(prefs.OVERLAY_ENV_VAR, str(overlay))

    assert prefs.image_pin().provider == "a6"
    assert prefs.tts_pin().provider == "ai33"
    assert prefs.IMAGE_ENV_VAR not in os.environ
    assert prefs.TTS_ENV_VAR not in os.environ


def test_environment_value_wins_over_overlay(monkeypatch, tmp_path):
    overlay = tmp_path / "preferences.env"
    overlay.write_text("OPENMONTAGE_IMAGE_PROVIDER=a6\n", encoding="utf-8")
    monkeypatch.setenv(prefs.OVERLAY_ENV_VAR, str(overlay))
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "flux")

    assert prefs.image_pin().provider == "flux"


def test_empty_environment_value_disables_overlay_pin(monkeypatch, tmp_path):
    overlay = tmp_path / "preferences.env"
    overlay.write_text("OPENMONTAGE_IMAGE_PROVIDER=a6\n", encoding="utf-8")
    monkeypatch.setenv(prefs.OVERLAY_ENV_VAR, str(overlay))
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "")

    assert prefs.image_pin() is None


def test_empty_overlay_path_disables_checkout_overlay(monkeypatch):
    monkeypatch.setenv(prefs.OVERLAY_ENV_VAR, "")
    assert prefs.overlay_path() is None
    assert prefs.image_pin() is None


def test_overlay_ignores_unknown_and_credential_looking_keys(
    monkeypatch, tmp_path
):
    overlay = tmp_path / "preferences.env"
    overlay.write_text(
        "OPENMONTAGE_IMAGE_PROVIDER=a6\n"
        "OPENMONTAGE_TEST_FIXTURE_API_KEY=never-loaded\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(prefs.OVERLAY_ENV_VAR, str(overlay))

    assert prefs.image_pin().provider == "a6"
    assert "OPENMONTAGE_TEST_FIXTURE_API_KEY" not in os.environ


def test_pinned_error_is_user_facing_and_offers_no_fallback(monkeypatch):
    monkeypatch.setenv(prefs.TTS_ENV_VAR, "ai33")
    error = prefs.pinned_unavailable_error(prefs.tts_pin(), ["ai33_tts"])

    assert "Narration (TTS)" in error
    assert "'ai33'" in error
    assert prefs.TTS_ENV_VAR in error
    assert "ai33_tts" in error
    assert "No fallback provider was used" in error
    lowered = error.lower()
    assert "try " not in lowered
    assert "instead" not in lowered


def test_pinned_error_names_no_installed_tool(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    error = prefs.pinned_unavailable_error(prefs.image_pin(), [])

    assert "Image generation" in error
    assert "no installed tool provides it" in error
    assert "No fallback provider was used" in error


def test_provider_matches_is_case_insensitive_and_exact(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    pin = prefs.image_pin()
    assert prefs.provider_matches(_image(provider="A6"), pin.provider)
    assert not prefs.provider_matches(_image(provider="a6_cloud"), pin.provider)
    assert prefs.provider_matches("a6", pin.provider)


@pytest.mark.parametrize(
    "inputs",
    [
        {"preferred_tool": "openai_image"},
        {"hosting_provider": "fal.ai"},
        {"preferred_provider": "pexels"},
        {"allowed_providers": ["pexels"]},
        {"model": "some-model"},
        {"model_id": "some-model"},
        {"model_name": "some-model"},
    ],
)
def test_has_explicit_route_true(inputs):
    assert has_explicit_route(inputs)


@pytest.mark.parametrize(
    "inputs",
    [
        {},
        {"preferred_provider": "auto"},
        {"preferred_provider": " AUTO "},
        {"allowed_providers": []},
        {"preferred_tool": ""},
        {"hosting_provider": ""},
        {"model": ""},
    ],
)
def test_has_explicit_route_false(inputs):
    assert not has_explicit_route(inputs)


# ---------------------------------------------------------------------------
# Image selector
# ---------------------------------------------------------------------------


def test_image_pin_wins_over_ranking(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    a6, flux = _image(), _image("flux_image", "flux")
    selector = _selector(ImageSelector, monkeypatch, [a6, flux])
    _rank(monkeypatch, [flux, a6])  # ranking alone would pick flux

    result = selector.execute({"prompt": "a lighthouse at dusk"})

    assert result.success, result.error
    assert result.data["selected_tool"] == "a6_image"
    assert flux.calls == []
    assert prefs.IMAGE_ENV_VAR in result.data["selection_reason"]


def test_image_pin_fails_closed_when_pinned_provider_unavailable(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    a6 = _image(status=ToolStatus.UNAVAILABLE)
    flux = _image("flux_image", "flux")
    selector = _selector(ImageSelector, monkeypatch, [a6, flux])
    _rank(monkeypatch, [flux])

    result = selector.execute({"prompt": "a lighthouse at dusk"})

    assert not result.success
    assert "'a6'" in result.error
    assert prefs.IMAGE_ENV_VAR in result.error
    assert "a6_image" in result.error
    assert "No fallback provider was used" in result.error
    assert "flux" not in result.error
    assert flux.calls == []


def test_image_pin_fails_closed_when_pinned_provider_missing(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    flux = _image("flux_image", "flux")
    selector = _selector(ImageSelector, monkeypatch, [flux])
    _rank(monkeypatch, [flux])

    result = selector.execute({"prompt": "a lighthouse at dusk"})

    assert not result.success
    assert "no installed tool provides it" in result.error
    assert "No fallback provider was used" in result.error
    assert flux.calls == []


def test_image_pin_leaves_stock_search_requests_alone(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    a6 = _image()
    pexels = _stock()
    selector = _selector(ImageSelector, monkeypatch, [a6, pexels])
    _rank(monkeypatch, [pexels, a6])

    result = selector.execute({"query": "city skyline at sunset"})

    assert result.success, result.error
    assert result.data["selected_tool"] == "pexels_image"
    assert a6.calls == []


def test_image_pin_skips_search_operation(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    a6 = _image()
    pexels = _stock()
    selector = _selector(ImageSelector, monkeypatch, [a6, pexels])
    _rank(monkeypatch, [pexels, a6])

    result = selector.execute({"prompt": "city skyline", "operation": "search"})

    assert result.success, result.error
    assert result.data["selected_tool"] == "pexels_image"
    assert a6.calls == []


def test_image_pin_leaves_rank_mode_alone(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    flux = _image("flux_image", "flux")
    selector = _selector(ImageSelector, monkeypatch, [flux])
    _rank(monkeypatch, [flux])

    result = selector.execute({"prompt": "a lighthouse", "operation": "rank"})

    assert result.success, result.error
    assert [item["tool_name"] for item in result.data["rankings"]] == ["flux_image"]


def test_image_pin_leaves_custom_workflow_route_alone(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    a6 = _image()
    comfy = _image(
        "comfyui_image",
        "comfyui",
        status=ToolStatus.DEGRADED,
        supports={"custom_workflow": True},
    )
    selector = _selector(ImageSelector, monkeypatch, [a6, comfy])
    _rank(monkeypatch, [comfy, a6])

    result = selector.execute(
        {
            "prompt": "a lighthouse",
            "workflow_json": "{}",
            "output_node": "9",
        }
    )

    assert result.success, result.error
    assert result.data["selected_tool"] == "comfyui_image"
    assert a6.calls == []


def test_image_explicit_preferred_provider_beats_pin(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    a6, flux = _image(), _image("flux_image", "flux")
    selector = _selector(ImageSelector, monkeypatch, [a6, flux])
    _rank(monkeypatch, [a6, flux])

    result = selector.execute(
        {"prompt": "a lighthouse", "preferred_provider": "flux"}
    )

    assert result.success, result.error
    assert result.data["selected_tool"] == "flux_image"
    assert a6.calls == []


def test_image_explicit_preferred_tool_beats_pin(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    a6, flux = _image(), _image("flux_image", "flux")
    selector = _selector(ImageSelector, monkeypatch, [a6, flux])
    _rank(monkeypatch, [a6, flux])

    result = selector.execute(
        {"prompt": "a lighthouse", "preferred_tool": "flux_image"}
    )

    assert result.success, result.error
    assert result.data["selected_tool"] == "flux_image"
    assert a6.calls == []


def test_image_explicit_allowed_stock_beats_pin(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    a6 = _image()
    pixabay = _stock("pixabay_image", "pixabay")
    selector = _selector(ImageSelector, monkeypatch, [a6, pixabay])
    _rank(monkeypatch, [pixabay, a6])

    result = selector.execute(
        {"prompt": "city skyline", "allowed_providers": ["pixabay"]}
    )

    assert result.success, result.error
    assert result.data["selected_tool"] == "pixabay_image"
    assert a6.calls == []


def test_image_pin_fails_closed_when_pinned_provider_cannot_serve_edit(
    monkeypatch,
):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    a6 = _image()  # no reference-image schema
    editor = _image("flux_image", "flux", schema=("prompt", "image_path"))
    selector = _selector(ImageSelector, monkeypatch, [a6, editor])
    _rank(monkeypatch, [editor])

    result = selector.execute(
        {
            "prompt": "repaint this frame",
            "generation_mode": "edit",
            "image_path": "frame.png",
        }
    )

    assert not result.success
    assert "a6_image" in result.error
    assert "No fallback provider was used" in result.error
    assert editor.calls == []


def test_image_pin_fails_closed_even_when_request_names_the_pinned_tool(
    monkeypatch,
):
    """Naming the pinned tool does not loosen its fail-closed guarantee.

    The pinned tool cannot serve an edit request, so the correct outcome is a
    user-facing failure — not a quiet reroute to the edit-capable tool.
    """
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    a6 = _image()  # cannot serve edits
    editor = _image("flux_image", "flux", schema=("prompt", "image_path"))
    selector = _selector(ImageSelector, monkeypatch, [a6, editor])
    _rank(monkeypatch, [editor])

    result = selector.execute(
        {
            "prompt": "repaint this frame",
            "preferred_tool": "a6_image",
            "generation_mode": "edit",
            "image_path": "frame.png",
        }
    )

    assert not result.success
    assert "a6_image" in result.error
    assert "No fallback provider was used" in result.error
    assert editor.calls == []


def test_image_status_follows_pin(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    a6 = _image(status=ToolStatus.UNAVAILABLE)
    flux = _image("flux_image", "flux")
    selector = _selector(ImageSelector, monkeypatch, [a6, flux])

    assert selector.get_status() == ToolStatus.UNAVAILABLE
    a6._status = ToolStatus.AVAILABLE
    assert selector.get_status() == ToolStatus.AVAILABLE


def test_image_without_pin_keeps_scored_selection(monkeypatch):
    a6, flux = _image(), _image("flux_image", "flux")
    selector = _selector(ImageSelector, monkeypatch, [a6, flux])
    _rank(monkeypatch, [flux, a6])

    result = selector.execute({"prompt": "a lighthouse"})

    assert result.success, result.error
    assert result.data["selected_tool"] == "flux_image"
    assert "pinned" not in result.data["selection_reason"].lower()


# ---------------------------------------------------------------------------
# TTS selector
# ---------------------------------------------------------------------------


def test_tts_pin_wins_over_ranking(monkeypatch):
    monkeypatch.setenv(prefs.TTS_ENV_VAR, "ai33")
    ai33, openai = _tts(), _tts("openai_tts", "openai")
    selector = _selector(TTSSelector, monkeypatch, [ai33, openai])
    _rank(monkeypatch, [openai, ai33])

    result = selector.execute({"text": "Narration line."})

    assert result.success, result.error
    assert result.data["selected_tool"] == "ai33_tts"
    assert ai33.calls and ai33.calls[0]["text"] == "Narration line."
    assert openai.calls == []
    assert prefs.TTS_ENV_VAR in result.data["selection_reason"]


def test_tts_pin_fails_closed_when_pinned_provider_unavailable(monkeypatch):
    monkeypatch.setenv(prefs.TTS_ENV_VAR, "ai33")
    ai33 = _tts(status=ToolStatus.UNAVAILABLE)
    openai = _tts("openai_tts", "openai")
    selector = _selector(TTSSelector, monkeypatch, [ai33, openai])
    _rank(monkeypatch, [openai])

    result = selector.execute({"text": "Narration line."})

    assert not result.success
    assert "'ai33'" in result.error
    assert prefs.TTS_ENV_VAR in result.error
    assert "ai33_tts" in result.error
    assert "No fallback provider was used" in result.error
    assert openai.calls == []


def test_tts_pin_fails_closed_when_pinned_provider_missing(monkeypatch):
    monkeypatch.setenv(prefs.TTS_ENV_VAR, "ai33")
    openai = _tts("openai_tts", "openai")
    selector = _selector(TTSSelector, monkeypatch, [openai])
    _rank(monkeypatch, [openai])

    result = selector.execute({"text": "Narration line."})

    assert not result.success
    assert "no installed tool provides it" in result.error
    assert openai.calls == []


def test_tts_explicit_preferred_provider_beats_pin(monkeypatch):
    monkeypatch.setenv(prefs.TTS_ENV_VAR, "ai33")
    ai33, openai = _tts(), _tts("openai_tts", "openai")
    selector = _selector(TTSSelector, monkeypatch, [ai33, openai])
    _rank(monkeypatch, [ai33, openai])

    result = selector.execute(
        {"text": "Narration line.", "preferred_provider": "openai"}
    )

    assert result.success, result.error
    assert result.data["selected_tool"] == "openai_tts"
    assert ai33.calls == []


def test_tts_explicit_preferred_tool_beats_pin(monkeypatch):
    monkeypatch.setenv(prefs.TTS_ENV_VAR, "ai33")
    ai33, openai = _tts(), _tts("openai_tts", "openai")
    selector = _selector(TTSSelector, monkeypatch, [ai33, openai])
    _rank(monkeypatch, [ai33, openai])

    result = selector.execute(
        {"text": "Narration line.", "preferred_tool": "openai_tts"}
    )

    assert result.success, result.error
    assert result.data["selected_tool"] == "openai_tts"
    assert ai33.calls == []


def test_tts_pin_leaves_rank_mode_alone(monkeypatch):
    monkeypatch.setenv(prefs.TTS_ENV_VAR, "ai33")
    openai = _tts("openai_tts", "openai")
    selector = _selector(TTSSelector, monkeypatch, [openai])
    _rank(monkeypatch, [openai])

    result = selector.execute({"text": "Narration line.", "operation": "rank"})

    assert result.success, result.error
    assert [item["tool_name"] for item in result.data["rankings"]] == [
        "openai_tts"
    ]


def test_tts_status_follows_pin(monkeypatch):
    monkeypatch.setenv(prefs.TTS_ENV_VAR, "ai33")
    ai33 = _tts(status=ToolStatus.UNAVAILABLE)
    openai = _tts("openai_tts", "openai")
    selector = _selector(TTSSelector, monkeypatch, [ai33, openai])

    assert selector.get_status() == ToolStatus.UNAVAILABLE
    ai33._status = ToolStatus.AVAILABLE
    assert selector.get_status() == ToolStatus.AVAILABLE


def test_tts_without_pin_keeps_scored_selection(monkeypatch):
    ai33, openai = _tts(), _tts("openai_tts", "openai")
    selector = _selector(TTSSelector, monkeypatch, [ai33, openai])
    _rank(monkeypatch, [openai, ai33])

    result = selector.execute({"text": "Narration line."})

    assert result.success, result.error
    assert result.data["selected_tool"] == "openai_tts"
    assert "pinned" not in result.data["selection_reason"].lower()
