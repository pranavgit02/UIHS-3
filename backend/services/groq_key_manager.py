"""Round-robin Groq API-key failover for full-stack fitment scoring.

The state file stores only a short SHA-256 fingerprint of the last key that
completed a request successfully. It never stores an API key.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any, Callable, TypeVar


T = TypeVar("T")


class GroqKeyManagerError(RuntimeError):
    """Raised when no configured Groq key can complete the request safely."""


class GroqCooldownError(GroqKeyManagerError):
    """Raised when every usable key is currently cooling down."""

    def __init__(self, retry_after_seconds: float, message: str | None = None) -> None:
        self.retry_after_seconds = max(1, int(round(retry_after_seconds)))
        super().__init__(
            message
            or (
                "All fitment Groq API keys are temporarily rate-limited. "
                f"Try again in approximately {self.retry_after_seconds} seconds."
            )
        )


class NonRotatableGroqError(GroqKeyManagerError):
    """Raised for request errors that another API key cannot fix."""


@dataclass
class _ManagedKey:
    api_key: str
    fingerprint: str
    disabled: bool = False
    cooldown_until: float = 0.0
    transient_failures: int = 0


_DURATION_PART_RE = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>ms|s|m|h)",
    re.IGNORECASE,
)


def fingerprint_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]


def _parse_duration_seconds(value: str | None) -> float | None:
    if not value:
        return None
    raw = str(value).strip().lower()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass

    total = 0.0
    matched = False
    for match in _DURATION_PART_RE.finditer(raw):
        matched = True
        amount = float(match.group("value"))
        unit = match.group("unit").lower()
        total += {
            "ms": amount / 1000.0,
            "s": amount,
            "m": amount * 60.0,
            "h": amount * 3600.0,
        }[unit]
    return total if matched else None


def _response_headers(exc: BaseException) -> Any:
    response = getattr(exc, "response", None)
    return getattr(response, "headers", None)


def _header(headers: Any, name: str) -> str | None:
    if headers is None:
        return None
    try:
        value = headers.get(name)
    except Exception:
        return None
    return str(value) if value is not None else None


def _retry_after_seconds(exc: BaseException, default: float = 60.0) -> float:
    headers = _response_headers(exc)
    candidates = [
        _header(headers, "retry-after"),
        _header(headers, "x-ratelimit-reset-tokens"),
        _header(headers, "x-ratelimit-reset-requests"),
    ]
    parsed = [
        seconds
        for seconds in (_parse_duration_seconds(item) for item in candidates)
        if seconds is not None
    ]
    return max(1.0, max(parsed)) if parsed else default


def _status_code(exc: BaseException) -> int | None:
    value = getattr(exc, "status_code", None)
    if isinstance(value, int):
        return value
    response = getattr(exc, "response", None)
    value = getattr(response, "status_code", None)
    return value if isinstance(value, int) else None


def _error_kind(exc: BaseException) -> str:
    status = _status_code(exc)
    class_name = exc.__class__.__name__.lower()
    if status == 429 or "ratelimit" in class_name:
        return "rate_limit"
    if status in {401, 403} or "authentication" in class_name or "permissiondenied" in class_name:
        return "invalid_key"
    if status in {400, 404, 413, 422}:
        return "request_error"
    if status is not None and status >= 500:
        return "transient"
    if any(
        marker in class_name
        for marker in ("apiconnection", "apitimeout", "timeout", "connection", "internalserver")
    ):
        return "transient"
    return "unknown"


class GroqKeyManager:
    """Execute one logical request across configured Groq keys.

    Rotation rules:
    - 429: cool down that key and try the same request on the next key.
    - 401/403: disable that key for this process and try the next key.
    - network/timeout/5xx: apply a short cooldown and rotate.
    - 400/404/413/422: fail immediately; a different key cannot repair it.
    - all usable keys cooling down: wait only up to max_total_wait_seconds.
      The full-stack configuration sets this to zero, which produces an
      immediate structured HTTP 429 instead of holding the browser request.
    """

    def __init__(
        self,
        api_keys: list[str],
        state_file: Path,
        *,
        max_attempts: int | None = None,
        max_total_wait_seconds: float = 0.0,
    ) -> None:
        unique_keys = list(dict.fromkeys(key.strip() for key in api_keys if key.strip()))
        if not unique_keys:
            raise GroqKeyManagerError("No fitment Groq API keys were configured.")

        self._keys = [
            _ManagedKey(api_key=key, fingerprint=fingerprint_api_key(key))
            for key in unique_keys
        ]
        self._state_file = state_file
        self._max_attempts = max_attempts or max(8, len(self._keys) * 4)
        self._max_total_wait_seconds = max(0.0, max_total_wait_seconds)
        self._lock = Lock()
        self._call_log: list[dict[str, Any]] = []
        self._cursor = self._initial_cursor()

    @property
    def key_count(self) -> int:
        return len(self._keys)

    def reset_call_log(self) -> None:
        with self._lock:
            self._call_log = []

    def get_call_log(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._call_log]

    def _record(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._call_log.append(dict(event))

    def _initial_cursor(self) -> int:
        try:
            payload = json.loads(self._state_file.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return 0
        last = str(payload.get("last_successful_key_fingerprint", "")).strip()
        for index, managed in enumerate(self._keys):
            if managed.fingerprint == last:
                return (index + 1) % len(self._keys)
        return 0

    def _persist_success(self, fingerprint: str) -> None:
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._state_file.with_name(self._state_file.name + ".tmp")
        temporary.write_text(
            json.dumps({"last_successful_key_fingerprint": fingerprint}, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, self._state_file)

    def _next_available_index(self, now: float) -> int | None:
        for offset in range(len(self._keys)):
            index = (self._cursor + offset) % len(self._keys)
            managed = self._keys[index]
            if not managed.disabled and managed.cooldown_until <= now:
                return index
        return None

    def _earliest_cooldown(self) -> float | None:
        values = [item.cooldown_until for item in self._keys if not item.disabled]
        return min(values) if values else None

    def execute(self, request_fn: Callable[[str, str], tuple[T, dict[str, Any]]]) -> T:
        attempts = 0
        total_waited = 0.0
        last_error: BaseException | None = None

        while attempts < self._max_attempts:
            now = time.monotonic()
            index = self._next_available_index(now)

            if index is None:
                earliest = self._earliest_cooldown()
                if earliest is None:
                    raise GroqKeyManagerError(
                        "All configured fitment Groq API keys were rejected with 401/403."
                    ) from last_error

                wait_seconds = max(1.0, earliest - now)
                remaining_wait = self._max_total_wait_seconds - total_waited
                if wait_seconds > remaining_wait:
                    raise GroqCooldownError(wait_seconds) from last_error

                self._record({"event": "wait_all_keys", "wait_seconds": round(wait_seconds, 3)})
                time.sleep(wait_seconds)
                total_waited += wait_seconds
                continue

            managed = self._keys[index]
            self._cursor = (index + 1) % len(self._keys)
            attempts += 1

            try:
                result, metadata = request_fn(managed.api_key, managed.fingerprint)
            except Exception as exc:
                last_error = exc
                kind = _error_kind(exc)
                status = _status_code(exc)

                if kind == "rate_limit":
                    cooldown = _retry_after_seconds(exc)
                    managed.cooldown_until = time.monotonic() + cooldown
                    self._record({
                        "event": "rate_limited",
                        "key_fingerprint": managed.fingerprint,
                        "status_code": status,
                        "cooldown_seconds": round(cooldown, 3),
                    })
                    continue

                if kind == "invalid_key":
                    managed.disabled = True
                    self._record({
                        "event": "key_disabled",
                        "key_fingerprint": managed.fingerprint,
                        "status_code": status,
                    })
                    continue

                if kind == "transient":
                    managed.transient_failures += 1
                    cooldown = min(30.0, 2.0 ** min(managed.transient_failures, 4))
                    managed.cooldown_until = time.monotonic() + cooldown
                    self._record({
                        "event": "transient_failure",
                        "key_fingerprint": managed.fingerprint,
                        "status_code": status,
                        "cooldown_seconds": round(cooldown, 3),
                        "error_type": exc.__class__.__name__,
                    })
                    continue

                if kind == "request_error":
                    raise NonRotatableGroqError(
                        "Groq rejected the request itself. Rotating API keys cannot fix "
                        f"HTTP {status}: {exc}"
                    ) from exc

                raise GroqKeyManagerError(
                    "Groq request failed with an unclassified error; the scorer stopped "
                    f"without writing a fitment result: {exc}"
                ) from exc

            managed.transient_failures = 0
            managed.cooldown_until = 0.0
            self._persist_success(managed.fingerprint)
            self._record({
                "event": "success",
                "key_fingerprint": managed.fingerprint,
                **metadata,
            })
            return result

        earliest = self._earliest_cooldown()
        now = time.monotonic()
        if earliest is not None and earliest > now:
            raise GroqCooldownError(earliest - now) from last_error

        raise GroqKeyManagerError(
            f"The same Groq request failed after {attempts} key attempts. "
            "No fitment decision was produced for that request."
        ) from last_error
