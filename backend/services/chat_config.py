from __future__ import annotations

import os

from dotenv import load_dotenv


load_dotenv()

# Model used by the full-stack RAG chatbot. Keep this provider choice in .env
# so the RAG routing/retrieval/grounding logic stays unchanged when models change.
CHAT_GROQ_MODEL = os.getenv("CHAT_GROQ_MODEL", "openai/gpt-oss-20b").strip()
CHAT_GROQ_REASONING_EFFORT = os.getenv(
    "CHAT_GROQ_REASONING_EFFORT", "low"
).strip().lower()

CHAT_GROQ_API_KEY = os.getenv("CHAT_GROQ_API_KEY", "").strip()
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
FITMENT_GROQ_API_KEYS = [
    value.strip()
    for value in os.getenv("FITMENT_GROQ_API_KEYS", "").split(",")
    if value.strip()
]


def _build_chat_key_specs() -> tuple[tuple[str, str], ...]:
    """
    Build the in-memory chatbot key order.

    Priority:
    1. dedicated CHAT_GROQ_API_KEY
    2. legacy/full-stack GROQ_API_KEY
    3. FITMENT_GROQ_API_KEYS as emergency chatbot fallbacks

    Duplicate key strings are removed without changing priority. No key-usage
    state is persisted; every backend restart starts again from the first key.
    """
    raw_specs: list[tuple[str, str]] = []
    if CHAT_GROQ_API_KEY:
        raw_specs.append(("chat-primary", CHAT_GROQ_API_KEY))
    if GROQ_API_KEY:
        raw_specs.append(("chat-secondary", GROQ_API_KEY))
    raw_specs.extend(
        (f"fitment-emergency-{index}", key)
        for index, key in enumerate(FITMENT_GROQ_API_KEYS, 1)
    )

    seen: set[str] = set()
    ordered: list[tuple[str, str]] = []
    for label, key in raw_specs:
        if key and key not in seen:
            seen.add(key)
            ordered.append((label, key))
    return tuple(ordered)


CHAT_GROQ_KEY_SPECS = _build_chat_key_specs()

QDRANT_CHAT_COLLECTION = os.getenv("QDRANT_CHAT_COLLECTION", "resume_chunks").strip()

CHAT_DETAIL_BATCH_SIZE = max(1, int(os.getenv("CHAT_DETAIL_BATCH_SIZE", "4")))
CHAT_MAX_RESUME_CHARS = max(1000, int(os.getenv("CHAT_MAX_RESUME_CHARS", "6500")))
CHAT_HISTORY_MESSAGES = max(0, int(os.getenv("CHAT_HISTORY_MESSAGES", "8")))
CHAT_HISTORY_CHARS = max(500, int(os.getenv("CHAT_HISTORY_CHARS", "3500")))
CHAT_RAG_SCORE_THRESHOLD = float(os.getenv("CHAT_RAG_SCORE_THRESHOLD", "0.62"))
CHAT_RAG_CHUNK_HITS = max(1, int(os.getenv("CHAT_RAG_CHUNK_HITS", "24")))
CHAT_RAG_CANDIDATE_LIMIT = max(1, int(os.getenv("CHAT_RAG_CANDIDATE_LIMIT", "8")))
CHAT_MAX_RANK_LIMIT = max(1, int(os.getenv("CHAT_MAX_RANK_LIMIT", "100")))
CHAT_MAX_DETAIL_CANDIDATES = max(1, int(os.getenv("CHAT_MAX_DETAIL_CANDIDATES", "200")))
CHAT_LLM_MAX_RETRIES = max(1, int(os.getenv("CHAT_LLM_MAX_RETRIES", "4")))
CHAT_EXACT_TERM_RESULT_LIMIT = max(
    1, int(os.getenv("CHAT_EXACT_TERM_RESULT_LIMIT", "40"))
)


def validate_chat_environment() -> None:
    missing = []
    if not CHAT_GROQ_KEY_SPECS:
        missing.append(
            "CHAT_GROQ_API_KEY/GROQ_API_KEY/FITMENT_GROQ_API_KEYS"
        )
    if missing:
        raise RuntimeError("Missing chat configuration: " + ", ".join(missing))
