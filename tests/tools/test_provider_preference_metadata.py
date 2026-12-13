"""Fallback metadata under an active provider pin.

An orchestrator can resolve ``fallback_tools`` from a selector's metadata
without calling the selector. Under a pin that list must not name a different
provider, or a pinned request could be rerouted behind the selector's back.
"""

from __future__ import annotations

import pytest

from lib import provider_preferences as prefs
from tools.audio.tts_selector import TTSSelector
from tools.base_tool import ToolStatus
from tools.graphics.image_selector import ImageSelector


class _StubTool:
    def __init__(self, name: str, provider: str, capability: str) -> None:
        self.name = name
        self.provider = provider
        self.capability = capability

    def get_status(self) -> ToolStatus:
        return ToolStatus.AVAILABLE


def _selector(cls, monkeypatch, tools):
    selector = cls()
    monkeypatch.setattr(selector, "_providers", lambda: list(tools))
    return selector


def test_image_pin_limits_fallback_tools_to_the_pinned_provider(monkeypatch):
    monkeypatch.setenv(prefs.IMAGE_ENV_VAR, "a6")
    a6 = _StubTool("a6_image", "a6", "image_generation")
    flux = _StubTool("flux_image", "flux", "image_generation")

    assert _selector(ImageSelector, monkeypatch, [a6, flux]).fallback_tools == [
        "a6_image"
    ]


def test_tts_pin_limits_fallback_tools_to_the_pinned_provider(monkeypatch):
    monkeypatch.setenv(prefs.TTS_ENV_VAR, "ai33")
    ai33 = _StubTool("ai33_tts", "ai33", "tts")
    openai = _StubTool("openai_tts", "openai", "tts")

    assert _selector(TTSSelector, monkeypatch, [ai33, openai]).fallback_tools == [
        "ai33_tts"
    ]


def test_unpinned_selectors_keep_every_fallback_tool(monkeypatch):
    a6 = _StubTool("a6_image", "a6", "image_generation")
    flux = _StubTool("flux_image", "flux", "image_generation")

    assert _selector(ImageSelector, monkeypatch, [a6, flux]).fallback_tools == [
        "a6_image",
        "flux_image",
    ]
