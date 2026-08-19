from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from groq import Groq

from services.chat_config import (
    CHAT_GROQ_KEY_SPECS,
    CHAT_GROQ_MODEL,
    CHAT_GROQ_REASONING_EFFORT,
)


class ChatLLMError(RuntimeError):
    pass


class ChatToolValidationError(ChatLLMError):
    """Native tool output was rejected because its arguments violated the schema."""


@dataclass
class _ChatKeyState:
    label: str
    api_key: str
    client: Groq
    cooldown_until: float = 0.0
    disabled: bool = False


class _ChatGroqKeyPool:
    """
    Process-local chatbot key rotation.

    The successful key stays active until it becomes unavailable. Rate-limited
    keys are skipped until their cooldown expires. No state is written to disk,
    therefore every backend restart begins from the first configured key again.
    """

    def __init__(self, specs: tuple[tuple[str, str], ...]):
        self._states = [
            _ChatKeyState(label=label, api_key=key, client=Groq(api_key=key))
            for label, key in specs
            if key
        ]
        self._current_index = 0
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._states)

    def next_available(self, tried: set[int]) -> tuple[int, _ChatKeyState] | None:
        with self._lock:
            if not self._states:
                return None
            now = time.monotonic()
            total = len(self._states)
            for offset in range(total):
                index = (self._current_index + offset) % total
                if index in tried:
                    continue
                state = self._states[index]
                if state.disabled or state.cooldown_until > now:
                    continue
                return index, state
            return None

    def mark_success(self, index: int) -> None:
        with self._lock:
            if 0 <= index < len(self._states):
                self._current_index = index
                self._states[index].cooldown_until = 0.0

    def mark_rate_limited(self, index: int, seconds: float) -> None:
        with self._lock:
            if 0 <= index < len(self._states):
                self._states[index].cooldown_until = max(
                    self._states[index].cooldown_until,
                    time.monotonic() + max(float(seconds), 1.0),
                )
                if self._states:
                    self._current_index = (index + 1) % len(self._states)

    def mark_temporarily_unavailable(self, index: int, seconds: float = 2.0) -> None:
        self.mark_rate_limited(index, max(1.0, min(float(seconds), 10.0)))

    def disable(self, index: int) -> None:
        with self._lock:
            if 0 <= index < len(self._states):
                self._states[index].disabled = True
                if self._states:
                    self._current_index = (index + 1) % len(self._states)


_CHAT_KEY_POOL = _ChatGroqKeyPool(CHAT_GROQ_KEY_SPECS)


def _is_gpt_oss_model() -> bool:
    return CHAT_GROQ_MODEL.startswith("openai/gpt-oss-")


def _prepare_messages_for_model(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Use Groq's recommended GPT-OSS message shape without changing prompt content.

    GPT-OSS works best when instructions are carried in the user message rather than
    a separate system message. The router/RAG still supplies exactly the same system
    instructions and user payload; this function only repackages them at the provider
    boundary. Non-GPT-OSS models keep the original message list unchanged.
    """
    if not _is_gpt_oss_model():
        return messages

    instruction_parts: list[str] = []
    conversation_parts: list[str] = []
    for item in messages:
        role = str(item.get("role") or "user").lower().strip()
        content = str(item.get("content") or "")
        if role in {"system", "developer"}:
            if content:
                instruction_parts.append(content)
        else:
            conversation_parts.append(f"{role.upper()}:\n{content}")

    if not instruction_parts:
        return messages

    merged = (
        "INSTRUCTIONS:\n"
        + "\n\n".join(instruction_parts)
        + "\n\nINPUT:\n"
        + "\n\n".join(conversation_parts)
    )
    return [{"role": "user", "content": merged}]


def _safe_error_code(exc: Exception) -> str | None:
    """Extract a provider error code without logging credentials or request bodies."""
    response = getattr(exc, "response", None)
    try:
        payload = response.json() if response is not None else None
    except Exception:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            code = str(error.get("code") or error.get("type") or "").strip()
            return code or None
    return None


def _http_status(exc: Exception) -> int | None:
    direct = getattr(exc, "status_code", None)
    if isinstance(direct, int):
        return direct
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _looks_like_tool_validation_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return (
        "tool call validation failed" in text
        or "tool_use_failed" in text
        or ("parameters for tool" in text and "did not match schema" in text)
    )


def _looks_like_network_error(exc: Exception) -> bool:
    text = str(exc).lower()
    markers = (
        "timed out",
        "timeout",
        "connection reset",
        "connection aborted",
        "connection error",
        "temporarily unavailable",
        "remote protocol error",
    )
    return any(marker in text for marker in markers)


def _parse_duration_seconds(raw: object) -> float | None:
    text = str(raw or "").strip().lower()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass

    total = 0.0
    matched = False
    for value, unit in re.findall(
        r"([0-9]+(?:\.[0-9]+)?)\s*(ms|[dhms])",
        text,
        flags=re.IGNORECASE,
    ):
        matched = True
        number = float(value)
        if unit == "d":
            total += number * 86400
        elif unit == "h":
            total += number * 3600
        elif unit == "m":
            total += number * 60
        elif unit == "s":
            total += number
        elif unit == "ms":
            total += number / 1000
    return total if matched and total > 0 else None


def _retry_delay(exc: Exception) -> float:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers:
        for header_name in ("retry-after", "x-ratelimit-reset-tokens"):
            parsed = _parse_duration_seconds(headers.get(header_name))
            if parsed is not None:
                return max(parsed, 1.0)

    text = str(exc)
    for pattern in (
        r"try again in\s*([0-9]+(?:\.[0-9]+)?)\s*s",
        r"retry after\s*([0-9]+(?:\.[0-9]+)?)",
        r"please try again in\s*([0-9]+(?:\.[0-9]+)?)\s*s",
    ):
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return max(float(match.group(1)), 1.0)
    return 60.0


def _build_request_kwargs(
    *,
    messages: list[dict[str, Any]],
    max_tokens: int,
    temperature: float,
    tools: list[dict[str, Any]] | None,
    tool_choice: str | dict[str, Any] | None,
    response_format: dict[str, Any] | None,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "model": CHAT_GROQ_MODEL,
        "messages": _prepare_messages_for_model(messages),
        "temperature": temperature,
        "max_completion_tokens": max_tokens,
        # GPT-OSS reasoning is kept low to preserve the existing bounded-output
        # RAG behavior and avoid spending unnecessary completion tokens.
        "reasoning_effort": CHAT_GROQ_REASONING_EFFORT,
        "include_reasoning": False,
    }
    if tools is not None:
        kwargs["tools"] = tools
    if tool_choice is not None:
        kwargs["tool_choice"] = tool_choice
    if response_format is not None:
        kwargs["response_format"] = response_format
    return kwargs


def _completion_with_retry(
    *,
    messages: list[dict[str, Any]],
    max_tokens: int,
    temperature: float,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | dict[str, Any] | None = None,
    response_format: dict[str, Any] | None = None,
    progress_callback: Callable[[str], None] | None = None,
):
    if len(_CHAT_KEY_POOL) == 0:
        raise ChatLLMError("No Groq API key is configured for the chatbot.")

    kwargs = _build_request_kwargs(
        messages=messages,
        max_tokens=max_tokens,
        temperature=temperature,
        tools=tools,
        tool_choice=tool_choice,
        response_format=response_format,
    )

    tried: set[int] = set()
    last_error: Exception | None = None

    while len(tried) < len(_CHAT_KEY_POOL):
        selected = _CHAT_KEY_POOL.next_available(tried)
        if selected is None:
            break
        index, state = selected
        tried.add(index)

        try:
            completion = state.client.chat.completions.create(**kwargs)
            _CHAT_KEY_POOL.mark_success(index)
            return completion
        except Exception as exc:  # SDK exception classes vary between Groq versions.
            last_error = exc
            status = _http_status(exc)
            error_code = _safe_error_code(exc)
            print(
                "⚠️ Chat Groq request failed "
                f"key={state.label} model={CHAT_GROQ_MODEL} "
                f"status={status if status is not None else 'network'} "
                f"code={error_code or exc.__class__.__name__}"
            )

            # A malformed tool call is a request/schema problem, not a quota
            # problem. Do not rotate or sleep; let the router repair it immediately.
            if _looks_like_tool_validation_error(exc):
                raise ChatToolValidationError(
                    f"Native tool-call schema validation failed: {exc}"
                ) from exc

            if status == 429:
                delay = _retry_delay(exc)
                _CHAT_KEY_POOL.mark_rate_limited(index, delay)
                if progress_callback:
                    progress_callback(
                        "The current chat API key reached a temporary limit; "
                        "switching to another available key."
                    )
                continue

            if status in {401, 403}:
                _CHAT_KEY_POOL.disable(index)
                if progress_callback:
                    progress_callback(
                        "A chat API key is unavailable; switching to another configured key."
                    )
                continue

            if status in {408, 409} or (status is not None and 500 <= status <= 599):
                _CHAT_KEY_POOL.mark_temporarily_unavailable(index, 2.0)
                continue

            if status is None and _looks_like_network_error(exc):
                _CHAT_KEY_POOL.mark_temporarily_unavailable(index, 2.0)
                continue

            # 400/404/413/etc. are not repaired by changing API keys.
            prefix = f"HTTP {status}: " if status is not None else ""
            raise ChatLLMError(
                f"Non-retryable Chat Groq request failed: {prefix}{exc}"
            ) from exc

    if last_error is not None:
        raise ChatLLMError(
            "All configured chatbot Groq keys are currently unavailable or rate-limited."
        ) from last_error
    raise ChatLLMError(
        "All configured chatbot Groq keys are currently cooling down or disabled."
    )


def choose_tool_call(
    *,
    system_prompt: str,
    user_prompt: str,
    tools: list[dict[str, Any]],
    progress_callback: Callable[[str], None] | None = None,
) -> tuple[str, dict[str, Any]] | None:
    completion = _completion_with_retry(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        tools=tools,
        tool_choice="auto",
        max_tokens=800,
        temperature=0.0,
        progress_callback=progress_callback,
    )
    message = completion.choices[0].message
    tool_calls = getattr(message, "tool_calls", None) or []
    if not tool_calls:
        return None

    call = tool_calls[0]
    name = str(call.function.name)
    raw_arguments = call.function.arguments or "{}"
    try:
        arguments = json.loads(raw_arguments)
    except json.JSONDecodeError as exc:
        raise ChatToolValidationError(
            f"Router returned invalid tool arguments for {name}: {raw_arguments}"
        ) from exc
    if not isinstance(arguments, dict):
        raise ChatToolValidationError(
            f"Router arguments for {name} were not a JSON object."
        )
    return name, arguments


def call_chat_text(
    *,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 1600,
    temperature: float = 0.2,
    progress_callback: Callable[[str], None] | None = None,
) -> str:
    completion = _completion_with_retry(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=max_tokens,
        temperature=temperature,
        progress_callback=progress_callback,
    )
    return (completion.choices[0].message.content or "").strip()


def _extract_json_object(text: str) -> dict[str, Any]:
    text = (text or "").strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", text)
        if not match:
            raise ChatLLMError("Chat model did not return a JSON object.")
        try:
            parsed = json.loads(match.group())
        except json.JSONDecodeError as exc:
            raise ChatLLMError("Chat model returned malformed JSON.") from exc
    if not isinstance(parsed, dict):
        raise ChatLLMError("Chat model JSON root was not an object.")
    return parsed


def call_chat_json(
    *,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 1800,
    temperature: float = 0.0,
    progress_callback: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    completion = _completion_with_retry(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=max_tokens,
        temperature=temperature,
        response_format={"type": "json_object"},
        progress_callback=progress_callback,
    )
    return _extract_json_object(completion.choices[0].message.content or "")


def choose_tool_call_json_repair(
    *,
    system_prompt: str,
    user_prompt: str,
    tools: list[dict[str, Any]],
    progress_callback: Callable[[str], None] | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """Perform one immediate JSON-mode repair after a missing/invalid native tool call."""
    contracts = []
    for item in tools:
        function = item.get("function") or {}
        contracts.append(
            {
                "name": function.get("name"),
                "description": function.get("description"),
                "parameters": function.get("parameters"),
            }
        )

    parsed = call_chat_json(
        system_prompt=(
            system_prompt
            + "\n\nThe native tool call was missing or failed schema validation. "
            "Repair the routing decision as JSON instead of a native tool call. "
            "Return exactly one operation and its parameter object. Never return null "
            "for a role. If an operation has a role field and the request is not "
            "role-scoped, use the literal string ALL."
        ),
        user_prompt=json.dumps(
            {
                "original_router_input": user_prompt,
                "available_operations": contracts,
                "required_output": {
                    "operation": "one available operation name",
                    "parameters": {"example": "operation-specific parameters"},
                },
            },
            ensure_ascii=False,
        ),
        max_tokens=900,
        temperature=0.0,
        progress_callback=progress_callback,
    )
    operation = str(parsed.get("operation") or "").strip()
    parameters = parsed.get("parameters")
    if not operation or not isinstance(parameters, dict):
        return None
    return operation, parameters
