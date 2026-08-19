from __future__ import annotations

import os
import re
import time
import uuid

import numpy as np
import requests
from dotenv import load_dotenv
from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    MatchValue,
    PayloadSchemaType,
    PointIdsList,
    PointStruct,
    VectorParams,
)

from services.ats_service import _strip_html
from services.chat_config import (
    CHAT_RAG_CHUNK_HITS,
    CHAT_RAG_SCORE_THRESHOLD,
    QDRANT_CHAT_COLLECTION,
)
from services.resume_segmenter import split_resume_into_chunks


load_dotenv()

QDRANT_URL = os.getenv(
    "QDRANT_URL",
    "https://a8a2c6e4-af85-463c-8eda-0b5b18a9b732.us-east-1-1.aws.cloud.qdrant.io",
).strip()
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY", "").strip()
HF_TOKEN = os.getenv("HUGGINGFACE_TOKEN", "").strip()

client = QdrantClient(url=QDRANT_URL, api_key=QDRANT_API_KEY, timeout=60)
qdrant_client = client

HF_API_URL = (
    "https://router.huggingface.co/hf-inference/models/"
    "BAAI/bge-large-en-v1.5/pipeline/feature-extraction"
)

JD_COLLECTION = "job_descriptions"
RESUME_COLLECTION = "resumes"
CHAT_RESUME_COLLECTION = QDRANT_CHAT_COLLECTION
VECTOR_SIZE = 1024
vector_config = VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE)
QDRANT_AVAILABLE = True
CHAT_QDRANT_AVAILABLE = True

_MAX_CHUNK_CHARS = 1500
_CHAT_POINT_NAMESPACE = uuid.UUID("f77f8c5d-035e-4e96-a1ac-90d54060a9e9")


def _collection_exists(collection_name: str) -> bool:
    try:
        client.get_collection(collection_name)
        return True
    except UnexpectedResponse as exc:
        if getattr(exc, "status_code", None) == 404:
            return False
        raise


def _ensure_collection(collection_name: str) -> None:
    if not _collection_exists(collection_name):
        client.create_collection(
            collection_name=collection_name,
            vectors_config=vector_config,
        )


def _ensure_chat_payload_index() -> None:
    if not _collection_exists(CHAT_RESUME_COLLECTION):
        return
    info = client.get_collection(CHAT_RESUME_COLLECTION)
    payload_schema = getattr(info, "payload_schema", None) or {}
    if "candidate_id" not in payload_schema:
        client.create_payload_index(
            collection_name=CHAT_RESUME_COLLECTION,
            field_name="candidate_id",
            field_schema=PayloadSchemaType.KEYWORD,
            wait=True,
        )


try:
    for _collection in (JD_COLLECTION, RESUME_COLLECTION):
        _ensure_collection(_collection)
except Exception as exc:
    QDRANT_AVAILABLE = False
    print(f"⚠️ Core Qdrant initialization warning: {exc}")

try:
    _ensure_collection(CHAT_RESUME_COLLECTION)
    _ensure_chat_payload_index()
except Exception as exc:
    CHAT_QDRANT_AVAILABLE = False
    print(f"⚠️ Chat Qdrant initialization warning: {exc}")


def _get_numeric_id(value):
    if isinstance(value, int):
        return value
    digits = re.sub(r"[^\d]", "", str(value))
    if not digits:
        raise ValueError(f"Cannot create a numeric Qdrant ID from: {value}")
    return int(digits)


def _canonical_candidate_id(value) -> str:
    if isinstance(value, int):
        return f"CND-{value}"
    text = str(value).strip().upper().replace(" ", "-")
    match = re.search(r"CND-?(\d+)", text)
    if match:
        return f"CND-{match.group(1)}"
    digits = re.sub(r"[^\d]", "", text)
    if digits:
        return f"CND-{digits}"
    raise ValueError(f"Invalid candidate ID: {value}")


def get_hf_embedding(text: str, max_retries: int = 5) -> list[float]:
    truncated_text = str(text or "")[:2048]
    headers = {"Authorization": f"Bearer {HF_TOKEN}"}
    payload = {"inputs": truncated_text, "options": {"wait_for_model": True}}

    for attempt in range(1, max_retries + 1):
        response = requests.post(
            HF_API_URL,
            headers=headers,
            json=payload,
            timeout=30,
        )
        if response.status_code == 200:
            embedding = response.json()
            if (
                isinstance(embedding, list)
                and embedding
                and isinstance(embedding[0], list)
            ):
                embedding = embedding[0]
            if not isinstance(embedding, list):
                raise RuntimeError("Unexpected Hugging Face embedding format.")
            return embedding
        if response.status_code == 503:
            time.sleep(20 * attempt)
            continue
        raise RuntimeError(
            f"Hugging Face error {response.status_code}: {response.text}"
        )
    raise RuntimeError("Hugging Face embedding failed after all retries.")


def _window_long_chunk(chunk: str, max_chars: int = _MAX_CHUNK_CHARS) -> list[str]:
    if len(chunk) <= max_chars:
        return [chunk]
    words, windows, current = chunk.split(), [], ""
    for word in words:
        proposed = f"{current} {word}".strip()
        if len(proposed) > max_chars:
            if current:
                windows.append(current)
            current = word
        else:
            current = proposed
    if current:
        windows.append(current)
    return windows


def get_document_chunks(text: str) -> list[str]:
    """Return the exact chunk sequence used by the chat vector collection."""
    plain_text = _strip_html(text or "")
    raw_chunks = split_resume_into_chunks(plain_text, verbose=False) or [plain_text]
    chunks: list[str] = []
    for raw_chunk in raw_chunks:
        chunks.extend(_window_long_chunk(raw_chunk))
    chunks = [chunk.strip() for chunk in chunks if chunk and chunk.strip()]
    if not chunks and plain_text.strip():
        chunks = [plain_text[:_MAX_CHUNK_CHARS].strip()]
    return chunks


def _embed_document(text: str) -> list[float]:
    if not text or not text.strip():
        return get_hf_embedding("")

    chunks = get_document_chunks(text)
    if not chunks:
        return get_hf_embedding("")

    vectors = [get_hf_embedding(chunk) for chunk in chunks]
    vectors_array = np.asarray(vectors, dtype=np.float32)
    if vectors_array.ndim == 1:
        vectors_array = vectors_array.reshape(1, -1)
    pooled = vectors_array.mean(axis=0)
    norm = np.linalg.norm(pooled)
    if norm > 0:
        pooled = pooled / norm
    return pooled.tolist()


def store_jd_embedding(role_id, jd_text):
    if not QDRANT_AVAILABLE:
        return "Qdrant unavailable; JD embedding skipped"
    point_id = _get_numeric_id(role_id)
    client.upsert(
        collection_name=JD_COLLECTION,
        wait=True,
        points=[
            PointStruct(
                id=point_id,
                vector=_embed_document(jd_text),
                payload={"role_id": str(role_id)},
            )
        ],
    )
    return "JD embedded in Qdrant"


def store_resume_embedding(candidate_id, resume_text, name, applied_role):
    """Backward-compatible pooled resume-vector write used by existing code."""
    if not QDRANT_AVAILABLE:
        return "Qdrant unavailable; resume embedding skipped"
    point_id = _get_numeric_id(candidate_id)
    client.upsert(
        collection_name=RESUME_COLLECTION,
        wait=True,
        points=[
            PointStruct(
                id=point_id,
                vector=_embed_document(resume_text),
                payload={
                    "candidate_id": _canonical_candidate_id(candidate_id),
                    "name": name,
                    "applied_role": applied_role,
                },
            )
        ],
    )
    return "Resume embedded in Qdrant"


def _chat_point_id(candidate_id: str, chunk_index: int) -> str:
    return str(uuid.uuid5(_CHAT_POINT_NAMESPACE, f"{candidate_id}:{chunk_index}"))


def _candidate_chunk_filter(candidate_id) -> Filter:
    return Filter(
        must=[
            FieldCondition(
                key="candidate_id",
                match=MatchValue(value=_canonical_candidate_id(candidate_id)),
            )
        ]
    )


def delete_chat_resume_vectors(candidate_id) -> None:
    if not CHAT_QDRANT_AVAILABLE or not _collection_exists(CHAT_RESUME_COLLECTION):
        return
    client.delete(
        collection_name=CHAT_RESUME_COLLECTION,
        wait=True,
        points_selector=FilterSelector(filter=_candidate_chunk_filter(candidate_id)),
    )


def store_chat_resume_chunks(candidate_id, resume_text, name, applied_role) -> str:
    if not CHAT_QDRANT_AVAILABLE:
        return "Chat Qdrant unavailable; chat resume chunks skipped"
    canonical_id = _canonical_candidate_id(candidate_id)
    chunks = get_document_chunks(resume_text)
    if not chunks:
        raise RuntimeError(f"No chatbot chunks could be produced for {canonical_id}.")

    delete_chat_resume_vectors(canonical_id)
    points = []
    for index, chunk in enumerate(chunks):
        points.append(
            PointStruct(
                id=_chat_point_id(canonical_id, index),
                vector=get_hf_embedding(chunk),
                payload={
                    "candidate_id": canonical_id,
                    "name": name,
                    "applied_role": applied_role,
                    "chunk_index": index,
                    "chunk_count": len(chunks),
                },
            )
        )
    client.upsert(
        collection_name=CHAT_RESUME_COLLECTION,
        wait=True,
        points=points,
    )
    return f"Stored {len(points)} chatbot resume chunks"


def store_resume_embeddings(candidate_id, resume_text, name, applied_role) -> str:
    """
    Embed resume chunks once, then store both:
    - the existing pooled resume vector, and
    - the new chunk-level vectors used only by chat semantic retrieval.
    """
    if not QDRANT_AVAILABLE:
        return "Core Qdrant unavailable; resume embeddings skipped"

    canonical_id = _canonical_candidate_id(candidate_id)
    chunks = get_document_chunks(resume_text)
    if not chunks:
        raise RuntimeError(f"No resume chunks could be produced for {canonical_id}.")

    vectors = [get_hf_embedding(chunk) for chunk in chunks]
    vectors_array = np.asarray(vectors, dtype=np.float32)
    if vectors_array.ndim == 1:
        vectors_array = vectors_array.reshape(1, -1)
    pooled = vectors_array.mean(axis=0)
    norm = np.linalg.norm(pooled)
    if norm > 0:
        pooled = pooled / norm

    client.upsert(
        collection_name=RESUME_COLLECTION,
        wait=True,
        points=[
            PointStruct(
                id=_get_numeric_id(candidate_id),
                vector=pooled.tolist(),
                payload={
                    "candidate_id": canonical_id,
                    "name": name,
                    "applied_role": applied_role,
                },
            )
        ],
    )

    if not CHAT_QDRANT_AVAILABLE:
        return "Stored pooled resume vector; chat Qdrant is unavailable"

    delete_chat_resume_vectors(canonical_id)
    chat_points = [
        PointStruct(
            id=_chat_point_id(canonical_id, index),
            vector=vector,
            payload={
                "candidate_id": canonical_id,
                "name": name,
                "applied_role": applied_role,
                "chunk_index": index,
                "chunk_count": len(chunks),
            },
        )
        for index, vector in enumerate(vectors)
    ]
    client.upsert(
        collection_name=CHAT_RESUME_COLLECTION,
        wait=True,
        points=chat_points,
    )
    return f"Stored pooled resume vector and {len(chat_points)} chatbot chunks"


def search_chat_resume_chunks(
    query: str,
    *,
    limit: int | None = None,
    score_threshold: float | None = None,
):
    """Return only chunk hits passing the configured minimum relevance score."""
    if not CHAT_QDRANT_AVAILABLE:
        raise RuntimeError("Chat Qdrant is unavailable.")
    query_vector = get_hf_embedding(query)
    response = client.query_points(
        collection_name=CHAT_RESUME_COLLECTION,
        query=query_vector,
        limit=limit or CHAT_RAG_CHUNK_HITS,
        score_threshold=(
            CHAT_RAG_SCORE_THRESHOLD
            if score_threshold is None
            else float(score_threshold)
        ),
        with_payload=True,
        with_vectors=False,
    )
    return list(response.points)


def rebuild_chat_resume_collection() -> None:
    """Rebuild only the dedicated chat chunk collection; pooled vectors stay untouched."""
    global CHAT_QDRANT_AVAILABLE
    if _collection_exists(CHAT_RESUME_COLLECTION):
        client.delete_collection(collection_name=CHAT_RESUME_COLLECTION)
    client.create_collection(
        collection_name=CHAT_RESUME_COLLECTION,
        vectors_config=vector_config,
    )
    _ensure_chat_payload_index()
    CHAT_QDRANT_AVAILABLE = True


def delete_resume_vector(candidate_id):
    if QDRANT_AVAILABLE:
        try:
            client.delete(
                collection_name=RESUME_COLLECTION,
                wait=True,
                points_selector=PointIdsList(points=[_get_numeric_id(candidate_id)]),
            )
        except Exception as exc:
            print("❌ Failed to delete pooled resume vector from Qdrant:", exc)
    if CHAT_QDRANT_AVAILABLE:
        try:
            delete_chat_resume_vectors(candidate_id)
        except Exception as exc:
            print("❌ Failed to delete chat resume vectors from Qdrant:", exc)


def delete_jd_vector(role_id):
    if not QDRANT_AVAILABLE:
        return
    client.delete(
        collection_name=JD_COLLECTION,
        wait=True,
        points_selector=PointIdsList(points=[_get_numeric_id(role_id)]),
    )
