"""A6 image generation and one-reference edits.

The tool reads ``A6_API`` (bearer token). GPT Image 2.5/2.6 models use A6's
OpenAI-compatible image routes on the fixed HTTPS media host. The experimental
``nano-banana-3`` route instead posts to the A6 chat-completions endpoint,
because the public catalog advertises that model with the ``openai`` endpoint
type rather than ``image-generation``; its account route output is unverified.
A chat model ID other than ``nano-banana-3`` is refused before any request.

Safety contract:

- one POST per call; failures are reported, never retried
- redirects are refused on every request and download
- the bearer token is only sent to the fixed A6 hosts, never to a returned
  image URL
- provider error text is redacted before it reaches a ToolResult
- no pricing is invented: cost is a quote-required amount
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import jsonschema

from tools.base_tool import (
    BaseTool,
    Determinism,
    ExecutionMode,
    ResourceProfile,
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
MEDIA_BASE = "https://media.a6api.net"
GENERATIONS_PATH = "/v1/images/generations"
EDITS_PATH = "/v1/images/edits"
CHAT_BASE = "https://api.a6api.vip"
CHAT_COMPLETIONS_PATH = "/v1/chat/completions"

DEFAULT_MODEL = "gpt-image-2.6-flare"
ALLOWED_MODELS = [
    "gpt-image-2.5",
    "gpt-image-2.5-flare",
    "gpt-image-2.5-sunburst",
    "gpt-image-2.6-flare",
    "gpt-image-2.6-sunburst",
]
NANO_BANANA_MODEL = "nano-banana-3"
INPUT_MODELS = [*ALLOWED_MODELS, NANO_BANANA_MODEL]
ALLOWED_QUALITIES = ["low", "medium", "high", "auto"]
DEFAULT_SIZE = "1280x720"
DEFAULT_QUALITY = "high"

REQUEST_TIMEOUT = 300
DOWNLOAD_TIMEOUT = 300
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
SIZE_RE = re.compile(r"^\d+x\d+$")
_REDACTED = "[redacted]"
_IMAGE_PART_TYPES = frozenset({"image_url", "image", "output_image"})


class A6Image(BaseTool):
    name = "a6_image"
    version = "0.2.0"
    tier = ToolTier.GENERATE
    capability = "image_generation"
    provider = "a6"
    stability = ToolStability.EXPERIMENTAL
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.STOCHASTIC
    runtime = ToolRuntime.API

    dependencies = [f"env:{TOKEN_ENV}"]
    install_instructions = (
        f"Set {TOKEN_ENV} to an A6 gateway token. The five GPT Image 2.5/2.6 "
        "image IDs use the A6 image routes; nano-banana-3 is an experimental "
        "chat-completions route."
    )
    agent_skills = ["visual-style"]

    capabilities = ["generate_image", "text_to_image", "image_edit"]
    supports = {
        "multiple_outputs": False,
        "single_reference_image": True,
        "image_edit": True,
        "sized_output": True,
        "quality": True,
        "offline": False,
    }
    best_for = [
        "GPT Image 2.5/2.6 stills through A6",
        "one-reference image edits",
        "experimental nano-banana-3 stills through the A6 chat route",
    ]
    not_good_for = [
        "nano-banana-3 edits or reference images",
        "multi-reference compositing",
        "offline generation",
    ]

    input_schema = {
        "type": "object",
        "required": ["prompt"],
        "properties": {
            "prompt": {
                "type": "string",
                "minLength": 1,
                "description": "Image description or edit instruction.",
            },
            "model": {
                "type": "string",
                "enum": list(INPUT_MODELS),
                "default": DEFAULT_MODEL,
                "description": (
                    "Approved GPT Image 2.5/2.6 image model ID, or the "
                    "experimental chat-routed nano-banana-3 ID."
                ),
            },
            "size": {
                "type": "string",
                "pattern": r"^\d+x\d+$",
                "default": DEFAULT_SIZE,
                "description": (
                    "Requested width x height; the provider decides dimensions. "
                    "Ignored on the nano-banana-3 chat route."
                ),
            },
            "quality": {
                "type": "string",
                "enum": list(ALLOWED_QUALITIES),
                "default": DEFAULT_QUALITY,
                "description": (
                    "Ignored on the nano-banana-3 chat route."
                ),
            },
            "image_path": {
                "type": "string",
                "description": "Local reference image for a single-image edit.",
            },
            "output_path": {
                "type": "string",
                "description": "Destination image file. Defaults to a6_image.png.",
            },
        },
    }

    output_schema = {
        "type": "object",
        "properties": {
            "provider": {"type": "string"},
            "model": {"type": "string"},
            "mode": {"type": "string"},
            "output": {"type": "string"},
            "images_generated": {"type": "integer"},
            "request_id": {"type": ["string", "null"]},
            "cost_status": {"type": "string"},
        },
    }

    resource_profile = ResourceProfile(
        cpu_cores=1, ram_mb=512, vram_mb=0, disk_mb=100, network_required=True
    )
    retry_policy = RetryPolicy(max_retries=0)
    side_effects = [
        "calls the paid A6 image API",
        "writes one image file to output_path",
    ]
    idempotency_key_fields = [
        "prompt",
        "model",
        "size",
        "quality",
        "image_path",
    ]
    user_visible_verification = [
        "Inspect the image and decode its dimensions before exact-size use"
    ]

    # ---- Configuration ----

    @staticmethod
    def _token() -> str:
        return os.environ.get(TOKEN_ENV, "").strip()

    @staticmethod
    def _redact(message: str) -> str:
        token = A6Image._token()
        text = str(message)
        return text.replace(token, _REDACTED) if token else text

    def get_status(self) -> ToolStatus:
        return ToolStatus.AVAILABLE if self._token() else ToolStatus.UNAVAILABLE

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        raise PriceQuoteRequired(
            "A6 image pricing is account-specific; obtain a current quote"
        )

    # ---- Execution ----

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        try:
            jsonschema.validate(inputs, self.input_schema)
            prompt = str(inputs.get("prompt") or "").strip()
            if not prompt:
                raise ValueError("prompt must be a non-empty string")
            model = str(inputs.get("model") or DEFAULT_MODEL).strip()
            if model not in INPUT_MODELS:
                raise ValueError(
                    f"model {model!r} is not an approved A6 image model; "
                    f"allowed ids: {', '.join(INPUT_MODELS)}"
                )
            token = self._token()
            if not token:
                raise ValueError(self.install_instructions)

            for key in ("image_url", "image_urls", "image_paths", "mask_path"):
                if inputs.get(key):
                    raise ValueError(
                        f"only a single local image_path reference is supported; "
                        f"{key} is not accepted"
                    )
            reference: Path | None = None
            image_path = inputs.get("image_path")
            if image_path:
                reference = Path(str(image_path))
                if not reference.is_file():
                    raise ValueError(f"image_path {reference} is not a readable file")
                if reference.stat().st_size == 0:
                    raise ValueError(f"image_path {reference} is empty")
            elif str(inputs.get("generation_mode") or "") == "edit":
                raise ValueError("edit requests require image_path")

            if model == NANO_BANANA_MODEL:
                if reference is not None:
                    raise ValueError(
                        "nano-banana-3 is text-to-image only on the chat route; "
                        "image_path is not accepted"
                    )
                return self._chat_generate(inputs, token=token, prompt=prompt)

            quality = str(inputs.get("quality") or DEFAULT_QUALITY).strip()
            if quality not in ALLOWED_QUALITIES:
                raise ValueError(f"unsupported quality {quality!r}")
            size = str(inputs.get("size") or DEFAULT_SIZE).strip()
            if not SIZE_RE.match(size):
                raise ValueError("size must use WIDTHxHEIGHT pixels")

            return self._generate(
                inputs,
                token=token,
                prompt=prompt,
                model=model,
                size=size,
                quality=quality,
                reference=reference,
            )
        except Exception as exc:
            finish_paid_call()
            return ToolResult(
                success=False,
                error=f"{self.name}: {type(exc).__name__}: {self._redact(str(exc))}",
            )

    def _generate(
        self,
        inputs: dict[str, Any],
        *,
        token: str,
        prompt: str,
        model: str,
        size: str,
        quality: str,
        reference: Path | None,
    ) -> ToolResult:
        if reference is not None:
            mode = "edit"
            fields = {
                "model": model,
                "prompt": prompt,
                "size": size,
                "quality": quality,
                "n": "1",
            }
            body, content_type = self._multipart(fields, reference)
            status, headers, content = self._post(
                MEDIA_BASE + EDITS_PATH,
                token,
                data=body,
                content_type=content_type,
                operation="image_generation",
            )
        else:
            mode = "generate"
            body = json.dumps(
                {
                    "model": model,
                    "prompt": prompt,
                    "size": size,
                    "quality": quality,
                    "n": 1,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
            status, headers, content = self._post(
                MEDIA_BASE + GENERATIONS_PATH,
                token,
                data=body,
                content_type="application/json",
                operation="image_generation",
            )

        payload = self._json_object(content, "image response")
        self._image_source(payload, token)
        paid_post_finished("resolved")
        image_bytes = self._image_bytes(payload, token)
        path = self._output_path(inputs.get("output_path"))
        self._write_atomic(path, image_bytes)

        returned_model = payload.get("model")
        returned_model = (
            returned_model
            if isinstance(returned_model, str) and returned_model
            else model
        )
        request_id = self._header(headers, "X-Oneapi-Request-Id")
        data = {
            "provider": self.provider,
            "model": returned_model,
            "requested_model": model,
            "mode": mode,
            "size": size,
            "quality": quality,
            "output": str(path),
            "images_generated": 1,
            "request_id": request_id,
            "cost_status": "unquoted",
        }
        return ToolResult(
            success=True,
            data=data,
            artifacts=[str(path)],
            model=returned_model,
            cost_usd=None,
        )

    def _chat_generate(
        self,
        inputs: dict[str, Any],
        *,
        token: str,
        prompt: str,
    ) -> ToolResult:
        """Experimental ``nano-banana-3`` route through chat completions.

        The catalog advertises this model with the ``openai`` endpoint type, not
        ``image-generation``, and the account route output is unverified. The
        request is a plain chat completion; only a reply that clearly carries
        image data is written to disk. One POST, no retry.
        """
        body = json.dumps(
            {
                "model": NANO_BANANA_MODEL,
                "messages": [{"role": "user", "content": prompt}],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        _status, headers, content = self._post(
            CHAT_BASE + CHAT_COMPLETIONS_PATH,
            token,
            data=body,
            content_type="application/json",
            operation="chat_image_generation",
        )

        payload = self._json_object(content, "chat image response")
        sources = self._chat_image_sources(payload)
        paid_post_finished("resolved")
        image_bytes = self._chat_image_bytes(sources)
        path = self._output_path(inputs.get("output_path"))
        self._write_atomic(path, image_bytes)

        returned_model = payload.get("model")
        returned_model = (
            returned_model
            if isinstance(returned_model, str) and returned_model
            else NANO_BANANA_MODEL
        )
        request_id = self._header(headers, "X-Oneapi-Request-Id")
        data = {
            "provider": self.provider,
            "model": returned_model,
            "requested_model": NANO_BANANA_MODEL,
            "mode": "chat_generate",
            "route": "chat_completions",
            "output": str(path),
            "images_generated": 1,
            "request_id": request_id,
            "cost_status": "unquoted",
        }
        return ToolResult(
            success=True,
            data=data,
            artifacts=[str(path)],
            model=returned_model,
            cost_usd=None,
        )

    # ---- Transport ----

    @staticmethod
    def _post(
        url: str,
        token: str,
        *,
        data: bytes,
        content_type: str,
        operation: str = "image_generation",
    ) -> tuple[int, Any, bytes]:
        import requests

        paid_post_started("a6", operation)
        try:
            response = requests.post(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": content_type,
                    "Accept": "application/json",
                    "User-Agent": "openmontage-a6-image/1",
                },
                data=data,
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
            )
        except Exception as exc:
            paid_post_finished("unknown")
            raise RuntimeError(f"network error: {type(exc).__name__}") from exc

        status = int(getattr(response, "status_code", 0))
        paid_post_response(status)
        headers = getattr(response, "headers", {}) or {}
        content = getattr(response, "content", b"") or b""
        if not isinstance(content, (bytes, bytearray)):
            content = str(content).encode("utf-8", "replace")
        body = bytes(content)

        if 300 <= status < 400:
            raise RuntimeError(f"HTTP {status}: redirect refused")
        if status < 200 or status >= 300:
            detail = A6Image._detail(body, token)
            suffix = f": {detail}" if detail else ""
            raise RuntimeError(f"HTTP {status}{suffix}")
        return status, headers, body

    @staticmethod
    def _download(url: str) -> bytes:
        import requests

        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.netloc:
            raise ValueError("image URL must be an https URL")
        try:
            response = requests.get(
                url,
                headers={
                    "Accept": "image/*,application/octet-stream",
                    "User-Agent": "openmontage-a6-image/1",
                },
                timeout=DOWNLOAD_TIMEOUT,
                allow_redirects=False,
            )
        except Exception as exc:
            raise RuntimeError(f"image download failed: {type(exc).__name__}") from exc

        status = int(getattr(response, "status_code", 0))
        if 300 <= status < 400:
            raise RuntimeError(f"image download failed with HTTP {status}: redirect refused")
        if status < 200 or status >= 300:
            raise RuntimeError(f"image download failed with HTTP {status}")
        content = getattr(response, "content", b"") or b""
        if not isinstance(content, (bytes, bytearray)):
            content = str(content).encode("utf-8", "replace")
        data = bytes(content)
        if not data:
            raise ValueError("image download was empty")
        if len(data) > MAX_DOWNLOAD_BYTES:
            raise ValueError("image download exceeded the size limit")
        return data

    # ---- Parsing and files ----

    @staticmethod
    def _json_object(content: bytes, what: str) -> dict[str, Any]:
        try:
            payload = json.loads(content.decode("utf-8", "replace") or "{}")
        except ValueError as exc:
            raise ValueError(f"{what} was not JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError(f"{what} was not a JSON object")
        return payload

    def _image_source(self, payload: dict[str, Any], token: str) -> tuple[str, str]:
        data = payload.get("data")
        if isinstance(data, list) and data:
            item = data[0] if isinstance(data[0], dict) else {}
        elif isinstance(data, dict):
            item = data
        else:
            item = {}
        encoded = item.get("b64_json") or item.get("b64") or payload.get("b64_json")
        url = item.get("url") or payload.get("url")
        if isinstance(encoded, str) and encoded.strip():
            self._image_payload_bytes(encoded)
            return "inline", encoded
        if isinstance(url, str) and url.strip():
            parts = urlsplit(url.strip())
            if parts.scheme != "https" or not parts.netloc:
                raise ValueError("image URL must be an https URL")
            return "url", url.strip()
        detail = self._detail(json.dumps(payload).encode("utf-8"), token)
        suffix = f" ({detail})" if detail else ""
        raise ValueError(f"image response contained neither b64_json nor url{suffix}")

    def _image_bytes(self, payload: dict[str, Any], token: str) -> bytes:
        kind, source = self._image_source(payload, token)
        if kind == "url":
            return self._download(source)
        return self._image_payload_bytes(source)

    def _chat_image_sources(self, payload: dict[str, Any]) -> list[tuple[str, Any]]:
        choices = payload.get("choices")
        first = choices[0] if isinstance(choices, list) and choices else None
        message = first.get("message") if isinstance(first, dict) else None
        if not isinstance(message, dict):
            raise ValueError("chat image response contained no assistant message")
        candidates = self._message_image_candidates(message)
        if not candidates:
            raise ValueError(
                "chat image response was text-only; no image data URL, inline "
                "image, or message.images entry was present"
            )
        sources: list[tuple[str, Any]] = []
        for candidate in candidates:
            kind, value = self._candidate_source(candidate)
            if kind == "inline":
                self._image_payload_bytes(value)
            sources.append((kind, value))
        return sources

    def _chat_image_bytes(self, sources: list[tuple[str, Any]]) -> bytes:
        images: list[bytes] = []
        for kind, value in sources:
            image = (
                self._download(value)
                if kind == "url"
                else self._image_payload_bytes(value)
            )
            if image not in images:
                images.append(image)
        if not images:
            raise ValueError("chat image response contained no image bytes")
        if len(images) > 1:
            raise ValueError(
                "chat image response contained multiple different images; "
                "refusing to choose one"
            )
        return images[0]

    def _candidate_source(self, candidate: Any) -> tuple[str, str]:
        if isinstance(candidate, str):
            return "inline", candidate.strip()
        if not isinstance(candidate, dict):
            raise ValueError("image candidate was not an object")
        source = candidate.get("image_url")
        if isinstance(source, dict):
            source = source.get("url")
        if isinstance(source, str) and source.strip():
            value = source.strip()
            if value.startswith("data:"):
                return "inline", value
            parts = urlsplit(value)
            if parts.scheme != "https" or not parts.netloc:
                raise ValueError("image URL must be an https URL")
            return "url", value
        for key in ("b64_json", "data"):
            value = candidate.get(key)
            if isinstance(value, str) and value.strip():
                return "inline", value.strip()
        raise ValueError("image candidate carried no image_url or image payload")

    @staticmethod
    def _message_image_candidates(message: dict[str, Any]) -> list[Any]:
        candidates: list[Any] = []
        images = message.get("images")
        if isinstance(images, list):
            candidates.extend(images)
        content = message.get("content")
        if isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") in _IMAGE_PART_TYPES or "image_url" in part:
                    candidates.append(part)
        elif isinstance(content, str) and content.strip().startswith("data:image/"):
            candidates.append(content.strip())
        return candidates

    def _candidate_bytes(self, candidate: Any) -> bytes:
        if isinstance(candidate, str):
            return self._image_payload_bytes(candidate.strip())
        if not isinstance(candidate, dict):
            raise ValueError("image candidate was not an object")

        source = candidate.get("image_url")
        if isinstance(source, dict):
            source = source.get("url")
        if isinstance(source, str) and source.strip():
            value = source.strip()
            if value.startswith("data:"):
                return self._image_payload_bytes(value)
            return self._download(value)
        for key in ("b64_json", "data"):
            value = candidate.get(key)
            if isinstance(value, str) and value.strip():
                return self._image_payload_bytes(value.strip())
        raise ValueError("image candidate carried no image_url or image payload")

    @staticmethod
    def _image_payload_bytes(value: str) -> bytes:
        """Decode an image data URL, or an inline base64 image payload."""
        if value.lower().startswith("data:"):
            header, separator, encoded = value.partition(",")
            if not separator or not header.lower().startswith("data:image/"):
                raise ValueError("image payload was not an image data URL")
            if ";base64" not in header.lower():
                raise ValueError("image data URL was not base64 encoded")
        else:
            encoded = value
        try:
            image = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("image payload contained invalid base64") from exc
        if not image:
            raise ValueError("image payload was empty")
        return image

    @staticmethod
    def _multipart(fields: dict[str, str], reference: Path) -> tuple[bytes, str]:
        import mimetypes
        import uuid

        boundary = "----openmontage-a6-" + uuid.uuid4().hex
        chunks: list[bytes] = []
        for name, value in fields.items():
            chunks.append(
                (
                    f'--{boundary}\r\nContent-Disposition: form-data; '
                    f'name="{name}"\r\n\r\n{value}\r\n'
                ).encode("utf-8")
            )
        content_type = mimetypes.guess_type(reference.name)[0] or "application/octet-stream"
        safe_name = reference.name.replace('"', "_")
        chunks.append(
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="image"; '
                f'filename="{safe_name}"\r\nContent-Type: {content_type}\r\n\r\n'
            ).encode("utf-8")
        )
        chunks.append(reference.read_bytes())
        chunks.append(b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
        return b"".join(chunks), f"multipart/form-data; boundary={boundary}"

    @staticmethod
    def _output_path(raw: Any) -> Path:
        path = Path(str(raw)) if raw else Path("a6_image.png")
        if not path.suffix:
            path = path.with_suffix(".png")
        return path

    @staticmethod
    def _write_atomic(path: Path, payload: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        try:
            part.write_bytes(payload)
            part.replace(path)
        except BaseException:
            try:
                part.unlink()
            except OSError:
                pass
            raise

    @staticmethod
    def _header(headers: Any, name: str) -> str | None:
        if headers is None:
            return None
        try:
            value = headers.get(name)
        except AttributeError:
            value = None
        if value:
            return str(value)
        try:
            for key, item in dict(headers).items():
                if str(key).lower() == name.lower():
                    return str(item)
        except (TypeError, ValueError):
            pass
        return None

    @staticmethod
    def _detail(body: bytes, token: str, limit: int = 300) -> str:
        text = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
        compact = " ".join(text.split())[:limit]
        return compact.replace(token, _REDACTED) if token else compact
