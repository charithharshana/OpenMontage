"""Durable paid-outcome state and provider submission tracking."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from contextlib import suppress
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Optional


class PaidOutcomeError(RuntimeError):
    pass


class PaidOutcomeLedger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._operations = self._load()

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, UnicodeError) as exc:
            raise PaidOutcomeError("paid-outcome state is unreadable; recovery stays blocked") from exc
        if not isinstance(payload, dict) or payload.get("version") != 1:
            raise PaidOutcomeError("paid-outcome state has an unsupported format; recovery stays blocked")
        operations = payload.get("operations")
        if not isinstance(operations, dict):
            raise PaidOutcomeError("paid-outcome state is invalid; recovery stays blocked")
        for operation_id, entry in operations.items():
            if (
                not isinstance(operation_id, str)
                or not isinstance(entry, dict)
                or entry.get("outcome") not in {"pending", "unknown", "resolved", "rejected"}
            ):
                raise PaidOutcomeError("paid-outcome state is invalid; recovery stays blocked")
        return {key: dict(value) for key, value in operations.items()}

    def _write_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(
                    {"version": 1, "operations": self._operations},
                    stream,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            with suppress(FileNotFoundError):
                temporary.unlink()

    def begin(self, provider: str, operation: str) -> str:
        operation_id = uuid.uuid4().hex
        with self._lock:
            self._operations[operation_id] = {
                "provider": provider,
                "operation": operation,
                "outcome": "pending",
                "started_at": time.time(),
            }
            try:
                self._write_locked()
            except Exception:
                self._operations.pop(operation_id, None)
                raise PaidOutcomeError("could not persist paid-outcome state; paid POST refused") from None
        return operation_id

    def finish(self, operation_id: str, outcome: str) -> None:
        if outcome not in {"resolved", "rejected", "unknown"}:
            raise ValueError("invalid paid outcome")
        with self._lock:
            entry = self._operations.get(operation_id)
            if entry is None or entry.get("outcome") != "pending":
                return
            previous = dict(entry)
            self._operations[operation_id] = dict(entry, outcome=outcome, finished_at=time.time())
            try:
                self._write_locked()
            except Exception:
                self._operations[operation_id] = dict(previous, outcome="unknown")
                with suppress(Exception):
                    self._write_locked()
                raise PaidOutcomeError(
                    "could not persist paid-outcome resolution; reconciliation required"
                ) from None

    def has_unknown_locked(self) -> bool:
        return any(
            entry.get("outcome") in {"pending", "unknown"}
            for entry in self._operations.values()
        )

    def has_unknown(self) -> bool:
        with self._lock:
            return self.has_unknown_locked()

    def paid_post_started(self, provider: str, operation: str) -> str:
        return self.begin(provider, operation)

    def paid_post_finished(self, operation_id: str, outcome: str) -> None:
        self.finish(operation_id, outcome)

    def mark_unknown(self, provider: str = "studio", operation: str = "paid_post") -> str:
        operation_id = self.begin(provider, operation)
        self.finish(operation_id, "unknown")
        return operation_id


_current_ledger: ContextVar[Optional[PaidOutcomeLedger]] = ContextVar(
    "paid_outcome_ledger", default=None
)
_current_operation: ContextVar[Optional[str]] = ContextVar(
    "paid_outcome_operation", default=None
)


def set_current_ledger(ledger: Optional[PaidOutcomeLedger]) -> Any:
    return _current_ledger.set(ledger)


def reset_current_ledger(token: Any) -> None:
    _current_ledger.reset(token)


def paid_post_started(provider: str, operation: str) -> None:
    ledger = _current_ledger.get()
    if ledger is None:
        return
    if _current_operation.get() is not None:
        raise PaidOutcomeError("a paid POST is already awaiting outcome classification")
    _current_operation.set(ledger.begin(provider, operation))


def paid_post_finished(outcome: str) -> None:
    operation_id = _current_operation.get()
    if operation_id is None:
        return
    ledger = _current_ledger.get()
    try:
        if ledger is not None:
            ledger.finish(operation_id, outcome)
    finally:
        _current_operation.set(None)


def paid_post_response(status: int) -> None:
    if 200 <= status < 300:
        return
    if 400 <= status < 500:
        paid_post_finished("rejected")
    else:
        paid_post_finished("unknown")


def paid_post_transport_error() -> None:
    paid_post_finished("unknown")


def finish_paid_call() -> str | None:
    if _current_operation.get() is None:
        return None
    paid_post_finished("unknown")
    return "unknown"
