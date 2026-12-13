"""Environment provider pins for capability selectors.

``OPENMONTAGE_IMAGE_PROVIDER``, ``OPENMONTAGE_TTS_PROVIDER``, and
``OPENMONTAGE_LLM_PROVIDER`` pin applicable generated-image, narration, and
text-generation requests to a provider. The pin is read either from the process
environment or from a checkout-local preferences file — an ignored, non-secret
``preferences.env`` at the module root (override with
``OPENMONTAGE_PREFERENCES_FILE``, disable with an empty value).

The read-only overlay lets a checkout opt into the pins without changing a
tracked default or another installation. Only the pin keys are read from the
file; anything else in it is ignored and never copied into ``os.environ``.

Pins never fall back. A selector that finds its pinned provider missing or
unsuitable for the request fails with a user-facing error instead of selecting
another provider. Explicit routes are handled by the selectors before a pin is
applied.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

IMAGE_ENV_VAR = "OPENMONTAGE_IMAGE_PROVIDER"
TTS_ENV_VAR = "OPENMONTAGE_TTS_PROVIDER"
LLM_ENV_VAR = "OPENMONTAGE_LLM_PROVIDER"
OVERLAY_ENV_VAR = "OPENMONTAGE_PREFERENCES_FILE"
OVERLAY_FILENAME = "preferences.env"

_MAX_OVERLAY_BYTES = 64 * 1024
_INLINE_COMMENT = re.compile(r"\s+#")

_CAPABILITIES = {
    "image_generation": (IMAGE_ENV_VAR, "Image generation"),
    "tts": (TTS_ENV_VAR, "Narration (TTS)"),
    "text_generation": (LLM_ENV_VAR, "Text generation (LLM)"),
}
_GENERATION_OPERATIONS = {"generate", "edit", "precise_edit"}
_PIN_KEYS = tuple(env_var for env_var, _ in _CAPABILITIES.values())


@dataclass(frozen=True)
class ProviderPin:
    """One active provider pin and where it came from."""

    capability: str
    provider: str
    env_var: str
    label: str
    source: str


def repo_root() -> Path:
    """OpenMontage module root (the directory containing ``tools/``)."""
    return Path(__file__).resolve().parent.parent


def overlay_path() -> Path | None:
    """Checkout preferences file, or None when the overlay is disabled."""
    raw = os.environ.get(OVERLAY_ENV_VAR)
    if raw is None:
        return repo_root() / OVERLAY_FILENAME
    raw = raw.strip()
    if not raw:
        return None
    return Path(raw)


def _clean_value(value: object) -> str:
    """Strip surrounding whitespace, matching quotes, and inline comments."""
    text = str(value or "").strip()
    if text[:1] in ("'", '"'):
        quote = text[0]
        end = text.find(quote, 1)
        text = text[1:end] if end != -1 else text[1:]
    else:
        match = _INLINE_COMMENT.search(text)
        if match:
            text = text[: match.start()]
    return text.strip()


def _overlay_values(path: Path) -> dict[str, str]:
    """Read only the provider-pin keys from an overlay file.

    The file is never parsed into the process environment: unknown keys and
    anything that looks like a credential are ignored on purpose.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            chunk = handle.read(_MAX_OVERLAY_BYTES)
    except OSError:
        return {}

    allowed = set(_PIN_KEYS)
    values: dict[str, str] = {}
    for line in chunk.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, raw = line.partition("=")
        key = key.strip()
        if key not in allowed or key in values:
            continue
        value = _clean_value(raw)
        if value:
            values[key] = value
    return values


def _resolve(env_var: str) -> tuple[str, str]:
    """Resolve one pin value and its source.

    A key present in the process environment wins, including an explicitly
    empty value, which disables the overlay pin for that capability.
    """
    if env_var in os.environ:
        return _clean_value(os.environ.get(env_var, "")), "environment"
    path = overlay_path()
    if path is None:
        return "", ""
    value = _overlay_values(path).get(env_var, "")
    return value, "checkout preferences file" if value else ""


def pin_for(capability: str) -> ProviderPin | None:
    """Active pin for a capability, or None when nothing is pinned."""
    entry = _CAPABILITIES.get(capability)
    if entry is None:
        return None
    env_var, label = entry
    raw, source = _resolve(env_var)
    provider = raw.strip().lower()
    if not provider:
        return None
    return ProviderPin(capability, provider, env_var, label, source)


def image_pin() -> ProviderPin | None:
    return pin_for("image_generation")


def tts_pin() -> ProviderPin | None:
    return pin_for("tts")


def llm_pin() -> ProviderPin | None:
    return pin_for("text_generation")


def provider_matches(tool_or_provider: object, provider: str) -> bool:
    """Exact, case-insensitive provider match (never a substring match)."""
    name = getattr(tool_or_provider, "provider", tool_or_provider)
    return str(name).strip().casefold() == str(provider).strip().casefold()


def pinned_tools(tools, provider: str) -> list:
    """Tools whose provider matches the pin."""
    return [tool for tool in tools if provider_matches(tool, provider)]


def pinned_tool_names(tools, provider: str) -> list[str]:
    return [
        str(getattr(tool, "name", ""))
        for tool in pinned_tools(tools, provider)
        if getattr(tool, "name", "")
    ]


def pin_applies(capability: str, inputs: dict) -> bool:
    """Whether this request is the kind of request a pin governs.

    Image pins cover generated-image generate/edit requests only: a ``query``
    (stock search), a stock/search operation, or a caller-supplied ComfyUI
    workflow is routed exactly as before. TTS pins cover generation, not
    ``rank``.
    """
    if not isinstance(inputs, dict):
        return False

    if capability == "image_generation":
        operation = (
            inputs.get("generation_mode") or inputs.get("operation") or "generate"
        )
        if str(operation).strip().lower() not in _GENERATION_OPERATIONS:
            return False
        if _clean_value(inputs.get("query")):
            return False
        if inputs.get("workflow_json") or inputs.get("workflow_path"):
            return False
        return bool(_clean_value(inputs.get("prompt")))

    if capability == "tts":
        operation = inputs.get("operation") or "generate"
        return str(operation).strip().lower() == "generate"

    if capability == "text_generation":
        operation = inputs.get("operation") or "generate"
        if str(operation).strip().lower() != "generate":
            return False
        return bool(_clean_value(inputs.get("prompt")))

    return False


def pinned_unavailable_error(pin: ProviderPin, tool_names: list[str]) -> str:
    """User-facing failure for a pinned request; never suggests a fallback."""
    if tool_names:
        listing = ", ".join(f"'{name}'" for name in tool_names)
        reason = f"the installed tool {listing} is unavailable for this request"
    else:
        reason = "no installed tool provides it"
    return (
        f"{pin.label} is pinned to provider '{pin.provider}' by {pin.env_var} "
        f"({pin.source}), but {reason}. No fallback provider was used. "
        "Clear or change the pin to lift it."
    )
