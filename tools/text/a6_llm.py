"""Optional A6 OpenAI-compatible chat provider for scripts, prompts, and text.

The tool reads ``A6_API`` (bearer token) from the environment and calls
``POST {base}/v1/chat/completions`` on the A6 gateway. ``A6_CHAT_MODEL``
optionally overrides the chat model ID; when it is unset the tool uses
``DEFAULT_CHAT_MODEL``, an ID verified in A6's public model catalog with the
``openai`` endpoint type (the same type that routes to chat completions).
``A6_LLM_BASE`` optionally overrides the base URL; it must be an http(s) URL
with no embedded credentials.

Safety contract:

- one POST per call; ambiguous submissions are never retried
- redirects are refused so the bearer token cannot be forwarded to another host
- request headers and bodies are never logged or echoed
- provider error text is redacted before it reaches a ToolResult
- missing or invalid configuration fails closed before any request

This provider never touches image, speech, or video routing. Media requests
keep their explicit routes and existing providers.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

import jsonschema

from tools.base_tool import (
    BaseTool,
    Determinism,
    ExecutionMode,
    ResourceProfile,
    ResumeSupport,
    RetryPolicy,
    ToolResult,
    ToolRuntime,
    ToolStability,
    ToolTier,
    ToolStatus,
)
from tools.provider_pricing import PriceQuoteRequired
from lib.paid_outcomes import finish_paid_call, paid_post_finished, paid_post_response, paid_post_started

TOKEN_ENV = "A6_API"
MODEL_ENV = "A6_CHAT_MODEL"
BASE_ENV = "A6_LLM_BASE"

DEFAULT_BASE_URL = "https://api.a6api.vip"
DEFAULT_CHAT_MODEL = "gpt-6.3-astra"
ENDPOINT_PATH = "/v1/chat/completions"
MODELS_ENDPOINT_PATH = "/v1/models"
TRANSLATION_MODELS = (
    ("gemini-3.9-flash", "Gemini 3.9 Flash"),
    ("gemini-3.8-flash", "Gemini 3.8 Flash"),
    ("gemini-3.7-flash", "Gemini 3.7 Flash"),
    ("gemini-3.6-flash", "Gemini 3.6 Flash"),
    ("gemini-4-hydrogen", "Gemini 4 Hydrogen"),
    ("gemini-4-neon", "Gemini 4 Neon"),
    ("gemini-4-carbon", "Gemini 4 Carbon"),
    ("gemini-4-argon", "Gemini 4 Argon"),
    ("deepseek-v4.1-flash-1017", "DeepSeek V4.1 Flash"),
)
DEFAULT_TIMEOUT_SECONDS = 30
MAX_TIMEOUT_SECONDS = 60
_REDACTED = "[redacted]"


class A6LLM(BaseTool):
    name = "a6_llm"
    version = "0.1.0"
    tier = ToolTier.GENERATE
    capability = "text_generation"
    provider = "a6"
    stability = ToolStability.EXPERIMENTAL
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.STOCHASTIC
    runtime = ToolRuntime.API

    dependencies = [f"env:{TOKEN_ENV}"]
    install_instructions = (
        f"Set {TOKEN_ENV} to an A6 gateway token. {MODEL_ENV} is optional and\n"
        f"defaults to {DEFAULT_CHAT_MODEL}; set it to any chat model ID enabled\n"
        "for the account. The endpoint is the A6 OpenAI-compatible\n"
        "/v1/chat/completions route; no separate base URL is required."
    )
    fallback = None
    fallback_tools = []
    agent_skills = []

    capabilities = [
        "text_generation",
        "script_generation",
        "prompt_generation",
    ]
    supports = {
        "system_prompt": True,
        "usage_metadata": True,
        "streaming": False,
        "offline": False,
    }
    best_for = [
        "script drafts and revisions",
        "prompt and copy generation",
        "text transforms inside the configured A6 gateway",
    ]
    not_good_for = [
        "fully offline production",
        "streaming token output",
        "reproducible deterministic text",
    ]

    resource_profile = ResourceProfile(network_required=True)
    retry_policy = RetryPolicy(max_retries=0)
    resume_support = ResumeSupport.NONE
    side_effects = [
        "sends prompt text to the A6 gateway",
        "writes an optional text output file",
    ]
    idempotency_key_fields = [
        "prompt",
        "system_prompt",
        "model",
        "temperature",
        "max_tokens",
    ]

    input_schema = {
        "type": "object",
        "required": ["prompt"],
        "properties": {
            "prompt": {
                "type": "string",
                "minLength": 1,
                "description": "User message to send as the completion prompt.",
            },
            "system_prompt": {
                "type": "string",
                "description": "Optional system message that sets behavior and constraints.",
            },
            "model": {
                "type": "string",
                "description": (
                    f"Chat model ID. Defaults to {MODEL_ENV} when set, otherwise "
                    f"{DEFAULT_CHAT_MODEL}. The gateway must have the model "
                    "enabled for the account."
                ),
            },
            "temperature": {
                "type": "number",
                "minimum": 0,
                "maximum": 2,
                "description": "Sampling temperature.",
            },
            "max_tokens": {
                "type": "integer",
                "minimum": 1,
                "description": "Maximum completion tokens.",
            },
            "timeout_seconds": {
                "type": "number",
                "minimum": 1,
                "description": (
                    "Request timeout in seconds, clamped to "
                    f"{MAX_TIMEOUT_SECONDS}. Defaults to {DEFAULT_TIMEOUT_SECONDS}."
                ),
            },
            "output_path": {
                "type": "string",
                "description": "Optional path; successful text is written atomically.",
            },
        },
    }

    output_schema = {
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "model": {"type": "string"},
            "requested_model": {"type": "string"},
            "finish_reason": {"type": ["string", "null"]},
            "usage": {"type": "object"},
            "output": {"type": "string"},
        },
    }

    # ---- Configuration ----

    @staticmethod
    def _token() -> str:
        return os.environ.get(TOKEN_ENV, "").strip()

    @staticmethod
    def _model(inputs: dict) -> str:
        requested = inputs.get("model")
        if isinstance(requested, str) and requested.strip():
            return requested.strip()
        return os.environ.get(MODEL_ENV, "").strip() or DEFAULT_CHAT_MODEL

    @staticmethod
    def _base_url() -> str:
        """Validated A6 base URL; raises before any request when unusable."""
        raw = os.environ.get(BASE_ENV, "").strip() or DEFAULT_BASE_URL
        parts = urlsplit(raw)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"{BASE_ENV} must be an http(s) URL")
        if parts.username is not None or parts.password is not None:
            raise ValueError(f"{BASE_ENV} must not embed credentials")
        if parts.query or parts.fragment:
            raise ValueError(f"{BASE_ENV} must not include a query or fragment")
        return raw.rstrip("/")

    @staticmethod
    def _timeout(inputs: dict) -> int:
        raw = inputs.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = DEFAULT_TIMEOUT_SECONDS
        if value <= 0:
            value = DEFAULT_TIMEOUT_SECONDS
        return int(min(value, MAX_TIMEOUT_SECONDS))

    @staticmethod
    def _redact(message: str) -> str:
        token = A6LLM._token()
        text = str(message)
        if token:
            text = text.replace(token, _REDACTED)
        return text

    def get_status(self) -> ToolStatus:
        if not self._token():
            return ToolStatus.UNAVAILABLE
        try:
            self._base_url()
        except ValueError:
            return ToolStatus.UNAVAILABLE
        return ToolStatus.AVAILABLE

    def vouches_for_model(self, model: object) -> bool:
        """A6 accepts any gateway model ID the account has enabled."""
        return bool(str(model or "").strip())

    def estimate_cost(self, inputs: dict) -> float:
        raise PriceQuoteRequired(
            "A6 chat pricing depends on the account and model; obtain a current quote"
        )

    def list_models(self, *, translation_only: bool = False) -> list[dict]:
        import requests

        token = self._token()
        if not token:
            raise ValueError(self.install_instructions)
        response = requests.get(
            self._base_url() + MODELS_ENDPOINT_PATH,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=self._timeout({}),
            allow_redirects=False,
        )
        if response.status_code >= 300:
            raise RuntimeError(f"HTTP {response.status_code}")
        try:
            payload = response.json()
        except Exception as exc:
            raise ValueError("A6 gateway returned a non-JSON model catalog") from exc
        catalog = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(catalog, list):
            raise ValueError("A6 gateway returned an unexpected model catalog shape")
        available = set()
        models = []
        for item in catalog:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id")
            if not isinstance(model_id, str) or not model_id.strip():
                continue
            endpoint_types = item.get("supported_endpoint_types")
            if isinstance(endpoint_types, str):
                endpoint_types = [endpoint_types]
            if not isinstance(endpoint_types, list) or not {
                str(value).strip().lower() for value in endpoint_types
            }.intersection({"openai", "chat", "chat.completions"}):
                continue
            model_id = model_id.strip()
            available.add(model_id)
            name = item.get("name")
            models.append({
                "id": model_id,
                "name": name.strip() if isinstance(name, str) and name.strip() else model_id,
            })
        if translation_only:
            return [
                {"id": model_id, "name": name}
                for model_id, name in TRANSLATION_MODELS
                if model_id in available
            ]
        return models

    # ---- Execution ----

    def execute(self, inputs: dict) -> ToolResult:
        try:
            jsonschema.validate(inputs, self.input_schema)
            prompt = str(inputs.get("prompt") or "")
            if not prompt.strip():
                raise ValueError("prompt must be a non-empty string")
            token = self._token()
            if not token:
                raise ValueError(self.install_instructions)
            model = self._model(inputs)
            return self.generate(inputs, token, model)
        except Exception as exc:
            finish_paid_call()
            return ToolResult(
                success=False,
                error=f"{self.name}: {type(exc).__name__}: {self._redact(str(exc))}",
            )

    def generate(self, inputs: dict, token: str, model: str) -> ToolResult:
        import requests

        base = self._base_url()
        url = base + ENDPOINT_PATH
        timeout = self._timeout(inputs)
        messages = []
        system_prompt = inputs.get("system_prompt")
        if isinstance(system_prompt, str) and system_prompt.strip():
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": str(inputs["prompt"])})

        body: dict = {"model": model, "messages": messages}
        if inputs.get("temperature") is not None:
            body["temperature"] = inputs["temperature"]
        if inputs.get("max_tokens") is not None:
            body["max_tokens"] = inputs["max_tokens"]

        # One submission only. A failed or ambiguous POST is reported, never
        # replayed, and redirects are refused so the token stays on this host.
        paid_post_started(self.provider, "text_generation")
        try:
            response = requests.post(
                url,
                json=body,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                timeout=timeout,
                allow_redirects=False,
            )
        except Exception:
            paid_post_finished("unknown")
            raise
        paid_post_response(response.status_code)

        if response.status_code >= 300:
            detail = str(getattr(response, "text", "") or "")[:300]
            raise RuntimeError(f"HTTP {response.status_code}: {detail}".strip())

        try:
            payload = response.json()
        except Exception as exc:
            raise ValueError("A6 gateway returned a non-JSON response") from exc
        if not isinstance(payload, dict):
            raise ValueError("A6 gateway returned an unexpected response shape")

        choices = payload.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else None
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("A6 completion contained no text")
        paid_post_finished("resolved")

        returned_model = payload.get("model")
        returned_model = (
            returned_model if isinstance(returned_model, str) and returned_model else model
        )
        finish_reason = first.get("finish_reason") if isinstance(first, dict) else None

        artifacts: list[str] = []
        data: dict = {
            "text": content,
            "provider": self.provider,
            "model": returned_model,
            "requested_model": model,
            "finish_reason": finish_reason,
            "usage": self._usage(payload.get("usage")),
            "cost_status": "unquoted",
        }

        output_path = inputs.get("output_path")
        if isinstance(output_path, str) and output_path.strip():
            path = Path(output_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + ".part")
            temp.write_text(content, encoding="utf-8")
            temp.replace(path)
            artifacts.append(str(path))
            data["output"] = str(path)

        return ToolResult(
            success=True,
            data=data,
            artifacts=artifacts,
            model=returned_model,
            cost_usd=None,
        )

    @staticmethod
    def _usage(raw: object) -> dict:
        """Keep the token counters, dropping provider-specific extras."""
        usage: dict = {}
        if not isinstance(raw, dict):
            return usage
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = raw.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                usage[key] = value
        return usage
