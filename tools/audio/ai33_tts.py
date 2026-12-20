"""AI33 (OpenSpeaker) cloned-voice TTS with explicit-consent clone creation.

The tool reads ``AI33_API`` and talks only to the fixed HTTPS base
``https://api.ai33.pro``. It resolves voices from the clone catalog by exact
name (or accepts an explicit ``clone_`` voice ID), submits one paid POST per
call, polls the read-only task endpoint, and downloads the finished audio.

Safety contract:

- exactly one generation POST per call; failures are reported, never retried
- polling is read-only; 429/503 responses are retried with a bounded backoff
- redirects are refused on every request and download
- the token is sent as ``xi-api-key`` only to the AI33 origin
- provider error text is redacted before it reaches a ToolResult
- a clone is created only with ``confirm_clone_creation`` and never to satisfy
  a TTS request
- no pricing is invented: cost is a quote-required amount
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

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
    ToolStatus,
    ToolTier,
)
from tools.provider_pricing import PriceQuoteRequired
from lib.paid_outcomes import (
    finish_paid_call,
    paid_post_finished,
    paid_post_response,
    paid_post_started,
    paid_post_transport_error,
)

TOKEN_ENV = "AI33_API"
BASE_URL = "https://api.ai33.pro"

DEFAULT_VOICE_NAME = "Aaron Ralby"
EXPECTED_DEFAULT_VOICE_ID = "clone_2698781"
DEFAULT_SPEED = 1.0
MIN_SPEED = 0.5
MAX_SPEED = 1.5
MAX_TEXT_CHARACTERS = 1_000_000
MAX_CLONE_BYTES = 10 * 1024 * 1024
CLONE_AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".webm", ".flac", ".opus"}

PAGE_SIZE = 100
MAX_PAGES = 10
POLL_MAX_ATTEMPTS = 120
POLL_START_SECONDS = 1.0
POLL_MAX_SECONDS = 10.0
POLL_MAX_WAIT_SECONDS = 30.0

REQUEST_TIMEOUT = 60
GENERATION_TIMEOUT = 300
DOWNLOAD_TIMEOUT = 300
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024

SUCCESS_STATUSES = {"done", "completed", "success", "succeeded", "finished"}
FAILURE_STATUSES = {"failed", "error", "cancelled", "canceled", "rejected"}

_REDACTED = "[redacted]"


class AI33TTS(BaseTool):
    name = "ai33_tts"
    version = "0.1.0"
    tier = ToolTier.VOICE
    capability = "tts"
    provider = "ai33"
    stability = ToolStability.EXPERIMENTAL
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.STOCHASTIC
    runtime = ToolRuntime.API

    dependencies = [f"env:{TOKEN_ENV}"]
    install_instructions = (
        f"Set {TOKEN_ENV} to an AI33 (OpenSpeaker) token. Voices come from the "
        "clone catalog; AI33 has no separate TTS model ID."
    )
    agent_skills = ["text-to-speech"]

    capabilities = ["text_to_speech", "voice_selection", "voice_cloning"]
    supports = {
        "voice_cloning": True,
        "clone_voice_ids": True,
        "offline": False,
        "native_audio": True,
    }
    best_for = [
        "AI33 cloned-voice narration",
        "exact clone-catalog voice resolution",
    ]
    not_good_for = [
        "offline synthesis",
        "creating a clone to satisfy a TTS request",
        "voice cloning without explicit consent",
    ]

    input_schema = {
        "type": "object",
        "properties": {
            "operation": {
                "type": "string",
                "enum": ["generate", "list_voices", "create_clone"],
                "default": "generate",
                "description": "Read-only listing, standing-authorized voice generation, or separately approved clone creation.",
            },
            "text": {
                "type": "string",
                "description": "Text to synthesize, up to 1,000,000 characters.",
            },
            "voice_id": {
                "type": "string",
                "description": "Explicit clone voice ID such as clone_2698781.",
            },
            "voice_name": {
                "type": "string",
                "default": DEFAULT_VOICE_NAME,
                "description": "Exact clone-catalog name to resolve at runtime.",
            },
            "voice": {
                "type": "string",
                "description": "Selector alias: a clone_ ID or exact voice name.",
            },
            "speed": {
                "type": "number",
                "minimum": MIN_SPEED,
                "maximum": MAX_SPEED,
                "default": DEFAULT_SPEED,
                "description": "Speech speed multiplier.",
            },
            "speaking_rate": {
                "type": "number",
                "minimum": MIN_SPEED,
                "maximum": MAX_SPEED,
                "description": "Selector alias for speed.",
            },
            "reference_audio_path": {
                "type": "string",
                "description": "Local 3-30 second recording for create_clone.",
            },
            "confirm_clone_creation": {
                "type": "boolean",
                "default": False,
                "description": "Explicit consent required before creating a clone.",
            },
            "output_path": {
                "type": "string",
                "description": "Destination audio file. Defaults to ai33_tts.<suffix>.",
            },
        },
    }

    output_schema = {
        "type": "object",
        "properties": {
            "provider": {"type": "string"},
            "operation": {"type": "string"},
            "voice_id": {"type": "string"},
            "task_id": {"type": ["string", "null"]},
            "output": {"type": "string"},
            "cost_status": {"type": "string"},
        },
    }

    resource_profile = ResourceProfile(
        cpu_cores=1, ram_mb=256, vram_mb=0, disk_mb=50, network_required=True
    )
    retry_policy = RetryPolicy(max_retries=0)
    side_effects = [
        "calls the paid AI33 speech API",
        "writes one audio file to output_path",
        "optionally creates a reusable clone voice on explicit consent",
    ]
    idempotency_key_fields = [
        "text",
        "voice_id",
        "voice_name",
        "speed",
        "operation",
    ]
    user_visible_verification = [
        "Listen to the audio and check the expected clone voice spoke"
    ]

    # ---- Configuration ----

    @staticmethod
    def _token() -> str:
        return os.environ.get(TOKEN_ENV, "").strip()

    @staticmethod
    def _redact(message: str) -> str:
        token = AI33TTS._token()
        text = str(message)
        return text.replace(token, _REDACTED) if token else text

    def get_status(self) -> ToolStatus:
        return ToolStatus.AVAILABLE if self._token() else ToolStatus.UNAVAILABLE

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        raise PriceQuoteRequired(
            "AI33 speech pricing is account-specific; obtain a current quote"
        )

    # ---- Execution ----

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        try:
            jsonschema.validate(inputs, self.input_schema)
            token = self._token()
            if not token:
                raise ValueError(self.install_instructions)
            if any(inputs.get(field) for field in ("model", "model_id", "model_name")):
                raise ValueError(
                    "AI33 has no separate TTS model ID; remove model/model_id/model_name"
                )
            operation = str(inputs.get("operation") or "generate").strip()
            if operation == "list_voices":
                return self._list_voices(inputs, token)
            if operation == "create_clone":
                return self._create_clone(inputs, token)
            if operation != "generate":
                raise ValueError(f"unsupported operation {operation!r}")
            return self._generate(inputs, token)
        except Exception as exc:
            finish_paid_call()
            return ToolResult(
                success=False,
                error=f"{self.name}: {type(exc).__name__}: {self._redact(str(exc))}",
            )

    def _generate(self, inputs: dict[str, Any], token: str) -> ToolResult:
        text = str(inputs.get("text") or "")
        if not text.strip():
            raise ValueError("text must be a non-empty string")
        if len(text) > MAX_TEXT_CHARACTERS:
            raise ValueError("text exceeds AI33's 1,000,000 character task limit")
        speed = self._speed(inputs)
        voice_id, voice_name = self._resolve_voice(inputs, token)

        task_id, immediate_url, request_id = self._create_task(
            token, voice_id, text, speed
        )
        audio_url = immediate_url
        if audio_url is None:
            payload = self._poll_task(token, task_id)
            audio_url = self._audio_url(payload)
            if audio_url is None:
                raise ValueError(f"task {task_id} completed without an audio URL")

        content = self._download(audio_url)
        path = self._write_audio(inputs.get("output_path"), content)
        data = {
            "provider": self.provider,
            "operation": "generate",
            "voice_id": voice_id,
            "voice_name": voice_name,
            "task_id": task_id,
            "request_id": request_id,
            "output": str(path),
            "cost_status": "unquoted",
        }
        return ToolResult(
            success=True,
            data=data,
            artifacts=[str(path)],
            cost_usd=None,
        )

    def _list_voices(self, inputs: dict[str, Any], token: str) -> ToolResult:
        search = str(inputs.get("voice_name") or "").strip()
        if search == DEFAULT_VOICE_NAME:
            search = ""
        voices: list[dict[str, str]] = []
        seen: set[str] = set()
        page = 1
        while page <= MAX_PAGES:
            payload = self._catalog_page(token, search, page=page)
            items = self._catalog_entries(payload)
            for item in items:
                if not isinstance(item, dict):
                    continue
                voice_id = str(item.get("voice_id") or item.get("id") or "").strip()
                name = str(item.get("name") or item.get("voice_name") or "").strip()
                if (not re.fullmatch(r"clone_[A-Za-z0-9_-]{1,100}", voice_id)
                        or not name or len(name) > 300 or "\x00" in name or voice_id in seen):
                    continue
                seen.add(voice_id)
                voices.append({"id": voice_id, "name": name})
            total = payload.get("total")
            has_more = bool(payload.get("has_more"))
            if isinstance(total, int) and total > page * PAGE_SIZE:
                has_more = True
            if not items or not has_more:
                break
            page += 1
        if page > MAX_PAGES and has_more:
            raise ValueError("AI33 voice catalog exceeded the page limit")
        data = {
            "provider": self.provider,
            "operation": "list_voices",
            "voices": voices,
            "count": len(voices),
            "cost_status": "unquoted",
        }
        return ToolResult(success=True, data=data, cost_usd=None)

    def _create_clone(self, inputs: dict[str, Any], token: str) -> ToolResult:
        if inputs.get("confirm_clone_creation") is not True:
            raise ValueError(
                "clone creation requires confirm_clone_creation=true; AI33 makes "
                "reusable paid clone voices and never creates one for a TTS request"
            )
        voice_name = str(inputs.get("voice_name") or "").strip()
        if not voice_name:
            raise ValueError("voice_name is required to create a clone")
        raw_path = str(inputs.get("reference_audio_path") or "").strip()
        if not raw_path:
            raise ValueError("reference_audio_path is required to create a clone")
        reference = Path(raw_path)
        if not reference.is_file():
            raise ValueError(f"reference_audio_path {reference} is not a readable file")
        if reference.suffix.lower() not in CLONE_AUDIO_SUFFIXES:
            raise ValueError(
                "reference audio must be one of "
                + ", ".join(sorted(CLONE_AUDIO_SUFFIXES))
            )
        size = reference.stat().st_size
        if size == 0:
            raise ValueError("reference audio is empty")
        if size > MAX_CLONE_BYTES:
            raise ValueError("reference audio exceeds the 10 MB clone limit")

        body, content_type = self._multipart(
            {"voice_name": voice_name},
            file_field="audio_file",
            file_path=reference,
        )
        paid_post_started(self.provider, "clone_creation")
        try:
            status, _headers, content = self._request(
                "POST",
                BASE_URL + "/v3/text-to-speech/voice-clone",
                token,
                data=body,
                content_type=content_type,
                raise_for_status=False,
            )
        except Exception:
            paid_post_transport_error()
            raise
        paid_post_response(status)
        if status < 200 or status >= 300:
            detail = self._detail_body(content)
            suffix = f": {detail}" if detail else ""
            raise RuntimeError(f"HTTP {status}{suffix}")
        payload = self._json_object(content, "clone response")
        voice_id = self._created_voice_id(payload)
        if not voice_id:
            raise ValueError("clone response contained no voice ID")
        if not voice_id.startswith("clone_"):
            voice_id = "clone_" + voice_id
        paid_post_finished("resolved")
        data = {
            "provider": self.provider,
            "operation": "create_clone",
            "voice_name": voice_name,
            "voice_id": voice_id,
            "verification": "Confirm the voice appears under provider=clone before use.",
            "cost_status": "unquoted",
        }
        return ToolResult(success=True, data=data, cost_usd=None)

    # ---- Voice resolution ----

    @staticmethod
    def _requested_voice(inputs: dict[str, Any]) -> tuple[str, str]:
        """Explicit clone ID, or the exact catalog name, else the default name."""
        voice_id = str(inputs.get("voice_id") or "").strip()
        name = str(inputs.get("voice_name") or inputs.get("voice") or "").strip()
        if not voice_id and name.startswith("clone_"):
            voice_id, name = name, ""
        if not voice_id and not name:
            name = DEFAULT_VOICE_NAME
        return voice_id, name

    def _resolve_voice(
        self, inputs: dict[str, Any], token: str
    ) -> tuple[str, str]:
        voice_id, name = self._requested_voice(inputs)
        if voice_id:
            if not voice_id.startswith("clone_"):
                raise ValueError(
                    f"voice_id {voice_id!r} is not a clone ID; AI33 uses clone_ IDs only"
                )
            return voice_id, name
        if not name:
            raise ValueError("voice_name or voice_id is required")

        matches: dict[str, dict[str, Any]] = {}
        wanted = name.casefold()
        page = 1
        while page <= MAX_PAGES:
            payload = self._catalog_page(token, name, page=page)
            for index, item in enumerate(self._catalog_entries(payload)):
                if not isinstance(item, dict):
                    continue
                item_name = str(item.get("name") or item.get("voice_name") or "").strip()
                if not item_name or item_name.casefold() != wanted:
                    continue
                voice_id = str(item.get("voice_id") or item.get("id") or "").strip()
                matches[voice_id or f"missing-{index}"] = item
            total = payload.get("total")
            has_more = bool(payload.get("has_more"))
            if isinstance(total, int) and total > page * PAGE_SIZE:
                has_more = True
            if not has_more:
                break
            page += 1

        if len(matches) != 1:
            raise ValueError(
                f"expected exactly one clone voice named {name!r}, found "
                f"{len(matches)}; refusing to synthesize"
            )
        item = next(iter(matches.values()))
        voice_id = str(item.get("voice_id") or item.get("id") or "").strip()
        if not voice_id.startswith("clone_"):
            raise ValueError(
                f"resolved voice {name!r} has ID {voice_id!r} without the clone_ "
                "prefix; refusing to guess"
            )
        if wanted == DEFAULT_VOICE_NAME.casefold() and voice_id != EXPECTED_DEFAULT_VOICE_ID:
            raise ValueError(
                f"default voice {DEFAULT_VOICE_NAME!r} resolved to {voice_id!r}, "
                f"expected {EXPECTED_DEFAULT_VOICE_ID!r}; refusing to synthesize"
            )
        return voice_id, name

    def _catalog_page(
        self, token: str, search: str, *, page: int = 1
    ) -> dict[str, Any]:
        query = urlencode(
            {
                "provider": "clone",
                "search": search,
                "page": page,
                "page_size": PAGE_SIZE,
            }
        )
        _status, _headers, content = self._request(
            "GET", f"{BASE_URL}/v3/voices?{query}", token
        )
        return self._json_object(content, "voice catalog")

    @staticmethod
    def _catalog_entries(payload: dict[str, Any]) -> list[Any]:
        items = payload.get("data")
        if items is None:
            items = payload.get("voices")
        if items is None:
            items = payload.get("items")
        if isinstance(items, dict):
            items = items.get("items") or items.get("data") or items.get("voices")
        return items if isinstance(items, list) else []

    # ---- Task lifecycle ----

    def _create_task(
        self, token: str, voice_id: str, text: str, speed: float
    ) -> tuple[str, str | None, str | None]:
        body, content_type = self._multipart(
            {
                "voice_id": voice_id,
                "text": text,
                "speed": format(speed, "g"),
                "with_transcript": "false",
            }
        )
        paid_post_started(self.provider, "voice_generation")
        try:
            status, headers, content = self._request(
                "POST",
                BASE_URL + "/v3/text-to-speech",
                token,
                data=body,
                content_type=content_type,
                raise_for_status=False,
            )
        except Exception:
            paid_post_transport_error()
            raise
        paid_post_response(status)
        if status < 200 or status >= 300:
            detail = self._detail_body(content)
            suffix = f": {detail}" if detail else ""
            raise RuntimeError(f"HTTP {status}{suffix}")
        payload = self._json_object(content, "speech response")
        request_id = self._header(headers, "x-request-id") or self._header(
            headers, "x-oneapi-request-id"
        )
        if payload.get("success") is False:
            paid_post_finished("rejected")
            detail = self._detail(payload)
            raise RuntimeError(f"AI33 rejected the task{': ' + detail if detail else ''}")
        task_id = str(payload.get("task_id") or "").strip()
        if not task_id:
            raise ValueError("speech response contained no task_id")
        immediate = self._audio_url(payload)
        if immediate is not None:
            parts = urlsplit(immediate)
            if parts.scheme != "https" or not parts.netloc:
                raise ValueError("audio URL must be an https URL")
        paid_post_finished("resolved")
        return task_id, immediate, request_id

    def _poll_task(self, token: str, task_id: str) -> dict[str, Any]:
        delay = POLL_START_SECONDS
        for attempt in range(POLL_MAX_ATTEMPTS):
            status, headers, content = self._request(
                "GET",
                f"{BASE_URL}/v1/task/{task_id}",
                token,
                raise_for_status=False,
            )
            if status == 429:
                wait = self._retry_after(headers, delay)
                if attempt + 1 >= POLL_MAX_ATTEMPTS:
                    break
                time.sleep(wait)
                delay = min(POLL_MAX_SECONDS, max(delay * 2, wait))
                continue
            if status >= 500:
                if attempt + 1 >= POLL_MAX_ATTEMPTS:
                    break
                time.sleep(delay)
                delay = min(POLL_MAX_SECONDS, delay * 2)
                continue
            if status < 200 or status >= 300:
                detail = self._detail_body(content)
                suffix = f": {detail}" if detail else ""
                raise RuntimeError(f"HTTP {status}{suffix}")

            payload = self._json_object(content, "task response")
            state = self._task_status(payload)
            if state in SUCCESS_STATUSES:
                return payload
            if state in FAILURE_STATUSES:
                detail = self._detail(payload)
                raise RuntimeError(
                    f"task {task_id} ended with status {state!r}"
                    + (f": {detail}" if detail else "")
                )
            if attempt + 1 >= POLL_MAX_ATTEMPTS:
                break
            time.sleep(delay)
            delay = min(POLL_MAX_SECONDS, delay * 2)
        raise RuntimeError(f"task {task_id} did not reach a terminal status")

    @staticmethod
    def _task_status(payload: dict[str, Any]) -> str:
        for container in (payload, payload.get("data"), payload.get("result")):
            if isinstance(container, dict):
                state = container.get("status") or container.get("state")
                if state:
                    return str(state).strip().lower()
        return ""

    @staticmethod
    def _audio_url(payload: dict[str, Any]) -> str | None:
        def pick(container: Any) -> str | None:
            if isinstance(container, list) and container:
                container = container[0]
            if not isinstance(container, dict):
                return None
            for key in (
                "audio_url",
                "audioUrl",
                "audio",
                "download_url",
                "downloadUrl",
                "file_url",
                "fileUrl",
            ):
                value = container.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
                if isinstance(value, dict):
                    nested = value.get("url")
                    if isinstance(nested, str) and nested.strip():
                        return nested.strip()
            return None

        direct = pick(payload)
        if direct:
            return direct
        for key in ("metadata", "data", "result", "output"):
            nested = pick(payload.get(key))
            if nested:
                return nested
        return None

    @staticmethod
    def _created_voice_id(payload: dict[str, Any]) -> str:
        for container in (payload.get("data"), payload):
            if isinstance(container, dict):
                value = container.get("voice_id") or container.get("id")
                if value:
                    return str(value).strip()
        return ""

    # ---- HTTP ----

    def _request(
        self,
        method: str,
        url: str,
        token: str,
        *,
        data: bytes | None = None,
        content_type: str | None = None,
        raise_for_status: bool = True,
    ) -> tuple[int, Any, bytes]:
        import requests

        headers = {
            "xi-api-key": token,
            "Accept": "application/json",
            "User-Agent": "openmontage-ai33-tts/1",
        }
        if content_type:
            headers["Content-Type"] = content_type
        kwargs: dict[str, Any] = {
            "headers": headers,
            "timeout": GENERATION_TIMEOUT if method == "POST" else REQUEST_TIMEOUT,
            "allow_redirects": False,
        }
        if data is not None:
            kwargs["data"] = data
        try:
            response = requests.request(method, url, **kwargs)
        except Exception as exc:
            raise RuntimeError(f"network error: {type(exc).__name__}") from exc

        status = int(getattr(response, "status_code", 0))
        response_headers = getattr(response, "headers", {}) or {}
        content = getattr(response, "content", b"") or b""
        if not isinstance(content, (bytes, bytearray)):
            content = str(content).encode("utf-8", "replace")
        body = bytes(content)

        if 300 <= status < 400:
            raise RuntimeError(f"HTTP {status}: redirect refused")
        if not raise_for_status:
            return status, response_headers, body
        if status == 429:
            raise RuntimeError("HTTP 429: rate limited (no retry)")
        if status < 200 or status >= 300:
            detail = self._detail_body(body)
            suffix = f": {detail}" if detail else ""
            raise RuntimeError(f"HTTP {status}{suffix}")
        return status, response_headers, body

    def _download(self, url: str) -> bytes:
        import requests

        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.netloc:
            raise ValueError("audio URL must be an https URL")
        headers = {
            "Accept": "audio/*,application/octet-stream",
            "User-Agent": "openmontage-ai33-tts/1",
        }
        if self._same_origin(url):
            headers["xi-api-key"] = self._token()
        try:
            response = requests.get(
                url,
                headers=headers,
                timeout=DOWNLOAD_TIMEOUT,
                allow_redirects=False,
            )
        except Exception as exc:
            raise RuntimeError(f"audio download failed: {type(exc).__name__}") from exc

        status = int(getattr(response, "status_code", 0))
        if 300 <= status < 400:
            raise RuntimeError(f"audio download failed with HTTP {status}: redirect refused")
        if status < 200 or status >= 300:
            raise RuntimeError(f"audio download failed with HTTP {status}")
        content = getattr(response, "content", b"") or b""
        if not isinstance(content, (bytes, bytearray)):
            content = str(content).encode("utf-8", "replace")
        data = bytes(content)
        if not data:
            raise ValueError("audio download was empty")
        if len(data) > MAX_DOWNLOAD_BYTES:
            raise ValueError("audio download exceeded the size limit")
        return data

    @staticmethod
    def _same_origin(url: str) -> bool:
        def origin(value: str) -> tuple[str, str, int | None]:
            parts = urlsplit(value)
            return (
                (parts.scheme or "").lower(),
                (parts.hostname or "").lower(),
                parts.port,
            )

        return origin(url) == origin(BASE_URL)

    @staticmethod
    def _retry_after(headers: Any, fallback: float) -> float:
        value = AI33TTS._header(headers, "Retry-After")
        try:
            wait = float(value) if value is not None else fallback
        except (TypeError, ValueError):
            wait = fallback
        return max(0.0, min(wait, POLL_MAX_WAIT_SECONDS))

    # ---- Parsing, files, helpers ----

    @staticmethod
    def _speed(inputs: dict[str, Any]) -> float:
        raw = inputs.get("speed")
        if raw is None:
            raw = inputs.get("speaking_rate")
        if raw is None:
            raw = DEFAULT_SPEED
        try:
            speed = float(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("speed must be a number between 0.5 and 1.5") from exc
        if not MIN_SPEED <= speed <= MAX_SPEED:
            raise ValueError("speed must be between 0.5 and 1.5")
        return speed

    @staticmethod
    def _json_object(content: bytes, what: str) -> dict[str, Any]:
        try:
            payload = json.loads(content.decode("utf-8", "replace") or "{}")
        except ValueError as exc:
            raise ValueError(f"{what} was not JSON") from exc
        if not isinstance(payload, dict):
            raise ValueError(f"{what} was not a JSON object")
        return payload

    def _detail(self, payload: dict[str, Any]) -> str:
        text = json.dumps(payload, ensure_ascii=False)
        return self._redact(" ".join(text.split())[:300])

    def _detail_body(self, body: bytes) -> str:
        text = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
        return self._redact(" ".join(text.split())[:300])

    @staticmethod
    def _multipart(
        fields: dict[str, str],
        *,
        file_field: str | None = None,
        file_path: Path | None = None,
    ) -> tuple[bytes, str]:
        boundary = "----openmontage-ai33-" + uuid.uuid4().hex
        chunks: list[bytes] = []
        for name, value in fields.items():
            chunks.append(
                (
                    f'--{boundary}\r\nContent-Disposition: form-data; '
                    f'name="{name}"\r\n\r\n{value}\r\n'
                ).encode("utf-8")
            )
        if file_field and file_path is not None:
            content_type = (
                mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
            )
            safe_name = file_path.name.replace('"', "_")
            chunks.append(
                (
                    f'--{boundary}\r\nContent-Disposition: form-data; '
                    f'name="{file_field}"; filename="{safe_name}"\r\n'
                    f"Content-Type: {content_type}\r\n\r\n"
                ).encode("utf-8")
            )
            chunks.append(file_path.read_bytes())
            chunks.append(b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
        return b"".join(chunks), f"multipart/form-data; boundary={boundary}"

    @staticmethod
    def _write_audio(raw: Any, content: bytes) -> Path:
        suffix = ".wav" if content[:4] == b"RIFF" else ".mp3"
        path = Path(str(raw)) if raw else Path("ai33_tts" + suffix)
        if path.suffix.lower() != suffix:
            path = path.with_suffix(suffix)
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        try:
            part.write_bytes(content)
            part.replace(path)
        except BaseException:
            try:
                part.unlink()
            except OSError:
                pass
            raise
        return path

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
