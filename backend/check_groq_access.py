"""Read-only Groq access check for the models/keys used by UIHS 3.

Run from the backend root:
    python3 check_groq_access.py

The script never prints API keys and does not modify MongoDB, Qdrant, or key-state files.
It sends one tiny request per unique configured key to distinguish working access from
401 authentication, 403 model-permission, 429 rate-limit, and other request failures.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from groq import Groq

BACKEND_FOLDER = Path(__file__).resolve().parent
load_dotenv(BACKEND_FOLDER / ".env", override=True)

MODEL = os.getenv("CHAT_GROQ_MODEL", "openai/gpt-oss-20b").strip() or "openai/gpt-oss-20b"


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]


def _status_code(exc: Exception) -> int | None:
    direct = getattr(exc, "status_code", None)
    if isinstance(direct, int):
        return direct
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _error_fields(exc: Exception) -> tuple[str, str]:
    response = getattr(exc, "response", None)
    try:
        payload: Any = response.json() if response is not None else None
    except Exception:
        payload = None
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        error = payload["error"]
        code = str(error.get("code") or error.get("type") or "").strip()
        message = re.sub(r"\s+", " ", str(error.get("message") or "")).strip()
        return code, message[:240]
    return exc.__class__.__name__, ""


def _configured_keys() -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    for label, env_name in (
        ("chat-primary", "CHAT_GROQ_API_KEY"),
        ("legacy-general", "GROQ_API_KEY"),
    ):
        value = os.getenv(env_name, "").strip()
        if value:
            items.append((label, value))

    fitment = os.getenv("FITMENT_GROQ_API_KEYS", "").strip()
    if fitment:
        for index, value in enumerate(re.split(r"[,;\s]+", fitment), 1):
            if value:
                items.append((f"fitment-{index}", value))
    else:
        value = os.getenv("FITMENT_GROQ_API_KEY", "").strip()
        if value:
            items.append(("fitment-1", value))

    seen: set[str] = set()
    output: list[tuple[str, str]] = []
    for label, key in items:
        if key not in seen:
            seen.add(key)
            output.append((label, key))
    return output


def main() -> None:
    keys = _configured_keys()
    print(f"Model: {MODEL}")
    print(f"Unique configured keys: {len(keys)}")
    if not keys:
        print("No Groq keys are configured.")
        return

    for label, key in keys:
        fingerprint = _fingerprint(key)
        try:
            client = Groq(api_key=key, max_retries=0, timeout=20)
            kwargs: dict[str, Any] = {
                "model": MODEL,
                "messages": [{"role": "user", "content": "Reply with OK only."}],
                "temperature": 0.0,
                "max_completion_tokens": 32,
            }
            if MODEL.startswith("openai/gpt-oss-"):
                kwargs["reasoning_effort"] = "low"
                kwargs["include_reasoning"] = False
            response = client.chat.completions.create(**kwargs)
            text = str(response.choices[0].message.content or "").strip()
            print(f"PASS  {label:<18} fingerprint={fingerprint} response={text[:30]!r}")
        except Exception as exc:
            status = _status_code(exc)
            code, message = _error_fields(exc)
            status_text = str(status) if status is not None else "network/client"
            suffix = f" message={message}" if message else ""
            print(
                f"FAIL  {label:<18} fingerprint={fingerprint} "
                f"status={status_text} code={code}{suffix}"
            )


if __name__ == "__main__":
    main()
